# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A Ctrl+C in the main thread leaves no lock of the queues held.

`threading.Condition.__enter__` and `__exit__` are Python functions around the C lock. An
interrupt taken on entry to `__exit__` ends it before the release, and the lock stays held for
good: the interrupted thread goes on (the lock is reentrant), every other thread that asks the
queue waits forever. Reached by an application on the facade, whose main thread runs `run()`
under Python's own SIGINT handler. The queues therefore enter the bare RLock, which is entered
and left in C, and use the condition only to wait and notify.

MEASURED with a timer signal that raises, 60,000 draws per operation (Python 3.13), lock held
afterwards, before and after: `task_done` 1,328 of 28,667 interrupts and 0 of 29,086;
`ResourceQueue.metrics` 3,286 of 17,093 and 0 of 13,285.

Three parts: an interrupt at each entry to those two functions, a seeded timer probe, and a
guard that no file of vaf/ enters a condition. Each test names its mutation.
"""
import ast
import os
import random
import signal
import sys
import threading
from pathlib import Path

import pytest

from vaf.core.fair_queue import QueueBusy, ResourceQueue

from test_stop_flag_lifetime import tq  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parents[1]
CHAT = "chat-a"


def _answers(lock, seconds) -> bool:
    """Whether ANOTHER thread gets the lock: the interrupted one would, it is reentrant."""
    got = []

    def _ask():
        if lock.acquire(timeout=seconds):
            lock.release()
            got.append(True)
    asking = threading.Thread(target=_ask, daemon=True)
    asking.start()
    asking.join(seconds + 5)
    return bool(got)


# ── an interrupt at each entry to Condition.__enter__ and __exit__ ──────────────────

def _interrupted_entering(condition, call, nth) -> bool:
    """Run `call` with a KeyboardInterrupt at the `nth` call of the condition's own
    `__enter__` or `__exit__`; whether it got that far. Only there: a real signal lands at the
    start of a Python function, while a trace of the lines also fires on the closing line of a
    `with`, where the interpreter takes none, and would report a leak that cannot happen."""
    left = [nth]
    codes = (threading.Condition.__enter__.__code__, threading.Condition.__exit__.__code__)

    def _trace(frame, event, _arg):
        if (event == "call" and frame.f_code in codes
                and frame.f_locals.get("self") is condition):
            left[0] -= 1
            if left[0] == 0:
                raise KeyboardInterrupt
        return None
    before = sys.gettrace()
    sys.settrace(_trace)
    try:
        call()
    except KeyboardInterrupt:
        return True
    finally:
        sys.settrace(before)
    return False


def _held_after(condition, lock, call, seconds=5) -> list:
    """The interrupts after which another thread gets no answer, by their number."""
    held, nth = [], 0
    while True:
        nth += 1
        hit = _interrupted_entering(condition, call, nth)
        if not _answers(lock, seconds):
            held.append(nth)
            while lock._is_owned():
                lock.release()
        if not hit:
            return held


def _queue_operations(queue):
    """One call of every method of the queue that takes its lock."""
    def _turn():
        with queue.turn_running(CHAT):
            pass

    def _worked():
        queue.add(CHAT, "a turn")
        queue.get(timeout=0, worker_id="w1")
        queue.task_done(worker_id="w1")

    def _missed():
        queue.add(CHAT, "a turn")
        queue.get(timeout=0, worker_id="w1")
        queue.get(timeout=0, worker_id="w1")

    def _dropped():
        queue.add(CHAT, "a turn")
        queue.drop_queued_tasks_for_session(CHAT)

    def _claimed():
        if queue.try_claim_session(CHAT):
            queue.release_session_claim(CHAT)
    return [
        _turn, _worked, _missed, _dropped, _claimed,
        lambda: queue.get(timeout=0.001, worker_id="w1"),
        lambda: queue.request_stop(CHAT), lambda: queue.should_stop(CHAT),
        lambda: queue.clear_stop(CHAT), lambda: queue.stop_chat(CHAT),
        lambda: queue.set_workers(1), lambda: queue.reset_runtime_state(include_queued=True),
        lambda: queue.stalled_tasks(1.0), queue.get_queue_size, queue.is_busy,
        lambda: queue.sessions_for_scope("ab12cd34"),
        lambda: queue.is_busy_for_scope("ab12cd34", str),
        lambda: queue.is_busy_for_session(CHAT), lambda: queue.pending_for_session(CHAT),
        lambda: queue.has_queued(CHAT), queue.get_queue_stats,
        lambda: queue.wait_for_session(CHAT), queue.metrics]


def test_an_interrupt_leaves_the_task_queue_answering(tq):  # noqa: F811
    """Whatever the queue is asked while the interrupt comes, another thread gets its answer.
    MUTATION: enter `_cv` instead of `_mutex` in one method - red."""
    for call in _queue_operations(tq):
        assert _held_after(tq._cv, tq._mutex, call) == []
        tq.reset_runtime_state(include_queued=True)


def test_an_interrupt_leaves_a_resource_queue_answering():
    """The same for `vaf.ResourceQueue`, which an application uses directly. MUTATION: enter
    `_cond` instead of `_mutex` in one method - red."""
    queue = ResourceQueue("probe", slots=1)

    def _slot():
        with queue.slot("a"):
            pass
    waiting = ResourceQueue("full", slots=1)

    def _refused():
        with pytest.raises(QueueBusy):
            waiting.lease("b", deadline_s=0.0, poll_s=0.001)
    held = waiting.lease("a")
    for resource, call in ((queue, _slot), (queue, lambda: queue.lease("a").release()),
                           (queue, queue.estimate), (queue, queue.metrics),
                           (waiting, _refused)):
        assert _held_after(resource._cond, resource._mutex, call) == []
    held.release()


def test_the_probe_sees_a_lock_that_stays_held():
    """The anchor of the two tests above: entering the condition itself is caught, at its
    `__exit__` alone. MUTATION: raise nowhere - red."""
    condition = threading.Condition(threading.RLock())

    def _enters_the_condition():
        with condition:
            pass
    assert _held_after(condition, condition._lock, _enters_the_condition,
                       seconds=0.2) == [2]


# ── the timer probe ─────────────────────────────────────────────────────────────────

def _timed_interrupts(call, lock, draws, seed) -> tuple:
    """`draws` times: a signal that raises after a seeded delay, while `call` repeats. Returns
    how many interrupts came and after how many the lock was still held."""
    rng, armed = random.Random(seed), [False]
    hits = held = 0

    def _ring(*_):
        if armed[0]:
            armed[0] = False
            raise KeyboardInterrupt
    before = signal.signal(signal.SIGALRM, _ring)
    try:
        for _ in range(draws):
            try:
                armed[0] = True
                signal.setitimer(signal.ITIMER_REAL, rng.uniform(1e-6, 1e-4))
                for _ in range(20000):
                    call()
                armed[0] = False
            except KeyboardInterrupt:
                hits += 1
            signal.setitimer(signal.ITIMER_REAL, 0)
            if lock._is_owned():                # by this thread, which called and has returned
                held += 1
                while lock._is_owned():
                    lock.release()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
    return hits, held


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="no timer signal on this system")
def test_no_timed_interrupt_leaves_the_lock_held(tq):  # noqa: F811
    """A seeded signal somewhere in `should_stop`, which every streamed chunk asks: 1,000 draws
    here, CONDITION_LOCK_FUZZ=<n> for a larger run outside the suite. The old way of taking
    the lock runs through the same probe and must leave it held. MUTATION: enter `_cv` in
    `should_stop` - red."""
    draws = int(os.environ.get("CONDITION_LOCK_FUZZ", "1000"))

    def _the_old_way():
        with tq._cv:
            return CHAT in tq._stop_requests
    hits, held = _timed_interrupts(lambda: tq.should_stop(CHAT), tq._mutex, draws, seed=7831)
    old_hits, old_held = _timed_interrupts(_the_old_way, tq._mutex, draws, seed=7831)
    print(f"{hits} of {draws} hit, {held} held; the old way {old_hits} hit, {old_held} held")
    assert hits > draws // 2 and held == 0
    assert old_held > 0, "the probe no longer finds the defect"


# ── nothing in vaf/ enters a condition ──────────────────────────────────────────────

def _conditions_and_entries(source: str) -> tuple:
    """The names and attributes a file assigns a `threading.Condition` to, and every name or
    attribute it enters with `with`, as (name, line)."""
    tree = ast.parse(source)
    modules, classes = {"threading"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == "threading" and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "threading":
            classes |= {a.asname or a.name for a in node.names if a.name == "Condition"}

    def _builds(value) -> bool:
        func = value.func if isinstance(value, ast.Call) else None
        if isinstance(func, ast.Attribute):
            return (func.attr == "Condition" and isinstance(func.value, ast.Name)
                    and func.value.id in modules)
        return isinstance(func, ast.Name) and func.id in classes

    def _name(node):
        return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
    built, entered = [], []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and _builds(node.value):
            built += [_name(t) for t in getattr(node, "targets", None) or [node.target]]
        elif isinstance(node, ast.With):
            entered += [("Condition()" if _builds(item.context_expr) else
                         _name(item.context_expr), node.lineno) for item in node.items]
    return built, entered


def _entered_conditions(files: dict) -> tuple:
    """Over `files` (path: source): the conditions they build, as (path, name), and every place
    that enters one: in the file that built it, or an attribute of that name in any other
    (`with queue._cv:`). A name is enough: an attribute called like one of them is one."""
    read = {file: _conditions_and_entries(source) for file, source in files.items()
            if "Condition(" in source}
    built = {(file, name) for file, (names, _) in read.items() for name in names}
    known = {name for _, name in built if name}
    read.update({file: _conditions_and_entries(source) for file, source in files.items()
                 if file not in read and any(name in source for name in known)})
    return built, [f"{file}:{line} enters {name}" for file, (_, entered) in read.items()
                   for name, line in entered if name in known or name == "Condition()"]


def test_no_file_enters_a_condition():
    """`with self._cond:`, in the file that built it or on somebody else's object. MUTATIONS:
    enter `_cv`, `_cond` of the resource queue or of the workbook store in one place - red;
    `with tq._cv:` in the runner - red; find no construction any more (rename `threading` in
    one file) - red."""
    built, wrong = _entered_conditions({
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "vaf").rglob("*.py"))})
    assert wrong == [], ("enter the lock the condition was built on: "
                         "`with self._lock:`, and wait and notify on the condition")
    assert built >= {("vaf/core/task_queue.py", "_cv"), ("vaf/core/fair_queue.py", "_cond"),
                     ("vaf/core/workbook_calc_cache.py", "_cond"),
                     ("vaf/core/browser_interactive.py", "_xfers_idle"),
                     ("vaf/tools/mcp_client.py", "_state_changed")}


def test_the_guard_reads_every_spelling():
    """MUTATION: read `threading.Condition` alone - red."""
    names, entered = _conditions_and_entries(
        "import threading as th\nfrom threading import Condition as C\n"
        "class Q:\n"
        "    def __init__(self):\n"
        "        self._a = th.Condition()\n"
        "        self._b: object = C()\n"
        "        self._lock = th.RLock()\n"
        "    def go(self):\n"
        "        with self._a, self._lock:\n"
        "            pass\n"
        "        with C():\n"
        "            pass\n")
    assert names == ["_a", "_b"]
    assert entered == [("_a", 9), ("_lock", 9), ("Condition()", 11)]
    # Another file's object. Not found: a condition behind a local name (`c = q._cv`).
    _, wrong = _entered_conditions({
        "a.py": "import threading\nclass Q:\n    _cv = threading.Condition()\n",
        "b.py": "def go(q):\n    with q._cv:\n        pass\n"})
    assert wrong == ["b.py:2 enters _cv"]


def test_nothing_raises_inside_a_hold():
    """Python 3.10 takes an interrupt also between an exception that leaves a `with` body and
    the release. MEASURED there: a bare lock stayed held after 1,932 of 3,000 interrupts of a
    body that raises, 11 of 3,000 of a refused caller, 0 on 3.12 and 3.13. So the queues raise
    what they refuse after the hold. MUTATION: raise the timeout inside it again - red."""
    for file in ("task_queue.py", "fair_queue.py"):
        tree = ast.parse((ROOT / "vaf" / "core" / file).read_text(encoding="utf-8"))
        holds = [node for node in ast.walk(tree) if isinstance(node, ast.With) and any(
            isinstance(item.context_expr, ast.Attribute) and item.context_expr.attr == "_mutex"
            for item in node.items)]
        assert len(holds) > 8, f"anchor lost: {file} takes its lock {len(holds)} times"
        raising = [n.lineno for hold in holds for n in ast.walk(hold) if isinstance(n, ast.Raise)]
        assert raising == [], f"{file} raises while it holds its lock: lines {raising}"
