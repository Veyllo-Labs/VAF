# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Waiting on a condition instead of on the clock.

A test that orders its steps by a fixed sleep (``time.sleep(0.05)`` "so the worker has run")
or a fixed number of event-loop yields measures the runner: a loaded or slower runner
stretches every interval by an integer factor (measured: 15.4x on a Windows runner's file
I/O, 6.3x on a macOS runner's CPU), and the step the sleep was sized for has not happened
yet. `wait_until` and `async_wait_until` return as soon as the condition holds, so a fast
runner does not wait and a slow one waits as long as it needs.

- The deadline is a bound on FAILURE, never a measurement: it only decides how long a broken
  build hangs before the assert names it. Assert the returned bool, never the time it took.
- A COST is timed with `command_cost.best_cpu_time` (process time, judged by growth), not
  here.
- `settle` / `settle_async` are the one sanctioned fixed wait, and only before asserting that
  something did NOT happen (no second request, no reconnect): an absence has no condition to
  wait on. Never use them to order a presence.

The clocks and sleeps are captured at import, during collection, before any test patches
``time.sleep``, ``time.monotonic`` or ``asyncio.sleep`` process-wide (tests/fake_clock.py
does the same): a test that fakes the shared clock does not make these helpers spin or
return early. `async_wait_until` and `settle_async` need an event loop whose own clock
advances. The standard asyncio loop times ``asyncio.sleep`` by the shared
``time.monotonic``, so in a test that freezes it the sleep never ends and the deadline is
never checked again; a loop with a clock of its own (uvloop reads libuv's) is not stalled.

Named boundary: about two dozen test files keep a local ``_wait``/``_wait_until`` of the same
shape (25 at the time this module was written). They predate it and are not converted here;
a new test imports this one.
"""
import asyncio
import time

# Captured at import: a process-wide patch of the shared modules does not reach these.
_monotonic = time.monotonic
_sleep = time.sleep
_async_sleep = asyncio.sleep


def wait_until(predicate, timeout: float = 10.0, interval: float = 0.01) -> bool:
    """True as soon as ``predicate()`` is true (checked once before any sleep), False once
    ``timeout`` seconds have passed without it. The caller asserts the result."""
    deadline = _monotonic() + timeout
    while True:
        if predicate():
            return True
        if _monotonic() >= deadline:
            return False
        _sleep(interval)


async def async_wait_until(predicate, timeout: float = 10.0, interval: float = 0.005) -> bool:
    """`wait_until` for a coroutine: sleeps on the running loop, so the tasks the condition
    waits for keep running."""
    deadline = _monotonic() + timeout
    while True:
        if predicate():
            return True
        if _monotonic() >= deadline:
            return False
        await _async_sleep(interval)


async def pilot_wait_until(pilot, predicate, timeout: float = 30.0) -> bool:
    """`async_wait_until` for a Textual app under test, with the window on top built as well.

    `push_screen` puts a window on the stack at once and builds it with a later message, so
    ``isinstance(app.screen, X)`` is true while its rows are still empty. A slow runner shows a
    test that moment, a fast one never does."""
    async def met() -> bool:
        await pilot.pause()
        stack = pilot.app.screen_stack
        return bool(predicate()) and (not stack or stack[-1].is_mounted)

    deadline = _monotonic() + timeout
    while not await met():
        if _monotonic() >= deadline:
            return False
        await _async_sleep(0.05)
    return True


def settle(seconds: float) -> None:
    """A fixed wait before asserting an ABSENCE (nothing more was sent). Never to order a
    presence: that is `wait_until`."""
    _sleep(seconds)


async def settle_async(seconds: float) -> None:
    """`settle` on the running loop."""
    await _async_sleep(seconds)
