# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What one command check costs, split into VAF's own CPU time and shlex's work.

A timing gate on a command check whose text holds one long word times VAF's own CPU time and
counts shlex's work; it never times shlex. The longest token that
tests/test_command_grammar_reading.py times whole, 40,003 characters in "a name in pieces" at
120 K, spent 0.09 to 0.13 s of that check inside shlex with and without the pinned threshold
described below (about 0.09 s without it), so that row stays timed whole.
`shlex.shlex.read_token` builds a token one character at a time (`self.token += nextchar`), so
each character allocates a new string while the old one is still alive, and the cost of one
long word depends on how much contiguous free room the heap has at that moment, not on VAF.
With glibc's mmap threshold pinned at 32 KiB (the LARGE ALLOCS axis of scripts/hostile_env.py)
one shlex pass over the same 60 K word measured 0.054, 0.158 or 0.307 s CPU depending on the
heap state, and repeated within 2 % in that state, so neither a best-of-N nor a re-measure
escapes it. The whole check of a 128 K one-word text at the length cap measured 7.4 to 8.6 s
CPU under that axis (about 1.05 s without it) and 11.8 s wall on a shared 4-vCPU runner, while
the CPU time outside shlex was 0.133 s in every regime.

So `measure_check` reports, for one run of the check:
- `total`: the CPU time (`time.process_time`) of the whole check;
- `own`: `total` minus the CPU time spent inside `shlex.split`, never below zero;
- `calls`: how often the check called `shlex.split`;
- `chars`: how many characters it handed to `shlex.split`, summed over those calls.

`own` is what a gate times; `calls` and `chars` are deterministic and judge shlex's work, so a
change that reads a text through shlex once more is still caught. `total` is for the message.

Named boundary: shlex's time is never judged, only its call count and its character count. A
change that made shlex's tokens longer without handing it more characters (joining words into
one token) would raise its cost and pass. shlex's cost on one long word is the length-capped
exception of vaf.core.command_policy, and the token is the user's own word.
"""
import shlex
import time
from typing import NamedTuple


class CheckCost(NamedTuple):
    total: float
    own: float
    calls: int
    chars: int


def _clock() -> float:
    """This module's process-time clock, a seam of its own: a test replaces it here, never on
    the shared `time` module."""
    return time.process_time()


def best_cpu_time(run, *, runs=3, bound=None) -> float:
    """The least process time (`time.process_time`, so neither a busy runner nor sleeping
    counts) of up to `runs` calls of `run()`, stopping as soon as one is within `bound`, since
    the remaining runs could only lower it.

    The house form of a cost gate pins the cost by its GROWTH, never by wall time against a
    constant: a short and a long input in one process, each timed by this best of three, the
    short one floored at `4 * cpu_clock_step()` (a tick-counted clock reads a short run as
    zero), and the long one asserted at most a factor of the short one that lies between the
    linear ratio of their sizes and the quadratic one. A slower runner slows both runs alike;
    a quadratic algorithm still multiplies. A wall-clock bound measures the runner at any
    magnitude (a parse that took 0.17 s here took 1.07 s on a CI runner, a fuzz of 2.1 s
    took 32.9 s on a Windows runner and failed its 30 s bound).

    tests/test_workbook_edit.py keeps a loop of its own: it repeats the work inside one run,
    to lift a short text above the clock's step, and stops a run in the middle once it is
    over the bound, so a quadratic case is not waited out; neither fits one call of `run()`.
    """
    best = None
    for _ in range(runs):
        started = _clock()
        run()
        spent = _clock() - started
        best = spent if best is None else min(best, spent)
        if bound is not None and best <= bound:
            break
    return best


def cpu_clock_step() -> float:
    """The largest of five consecutive steps `time.process_time()` takes on this host: about
    a microsecond on Linux, one scheduler tick on a host that counts process time per tick
    (Windows' GetProcessTimes, about 15.6 ms). A growth-pinned cost test sets its shorter
    run to at least a few of these, so a tick-counted clock cannot read it as zero."""
    steps, last = [], time.process_time()
    deadline = time.perf_counter() + 1.0
    while len(steps) < 5 and time.perf_counter() < deadline:
        now = time.process_time()
        if now != last:
            steps.append(now - last)
            last = now
    return max(steps, default=0.0)


def measure_check(text, classify, profile="host_unattended"):
    """One run of `classify(text, profile=profile)` as a CheckCost. For the length of the run
    `shlex.split` on the shlex module is a wrapper that adds up its CPU time, its calls and the
    length of the text it was handed; the command check looks it up on the module at every
    call, and the original is back on every exit, an exception from `classify` included.
    The swap is process-wide and not thread-safe: a check another thread ran meanwhile would
    be counted, and its CPU time would land in `own`, since `process_time` counts the whole
    process; the suite measures one check at a time.
    `classify` is passed in, so a caller hands over its module's global at call time and a
    test that monkeypatches that global measures the fake."""
    original = shlex.split
    inside = [0.0, 0, 0]

    def counted(s, *args, **kwargs):
        inside[1] += 1
        inside[2] += len(s) if isinstance(s, str) else 0
        start = time.process_time()
        try:
            return original(s, *args, **kwargs)
        finally:
            inside[0] += time.process_time() - start
    shlex.split = counted
    try:
        start = time.process_time()
        classify(text, profile=profile)
        total = time.process_time() - start
    finally:
        shlex.split = original
    return CheckCost(total, max(total - inside[0], 0.0), inside[1], inside[2])
