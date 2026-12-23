# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A Ctrl+C at a chosen place of a call, for the tests of what an interrupt leaves behind."""
import contextvars
import os
import sys


def assert_nothing_left(handled=None) -> None:
    """No exception is being handled any more but `handled`: one that stayed would become the
    `__context__` of every exception that later tests of the process raise."""
    assert sys.exc_info()[1] is handled, f"still being handled: {sys.exc_info()[1]!r}"
    try:
        raise ValueError
    except ValueError as fresh:
        assert fresh.__context__ is handled


def interrupted(call, trace) -> bool:
    """Run `call` under `trace`, which raises the KeyboardInterrupt; whether one came.

    In a context of its own: an interrupt between setting a context variable and resetting it
    must not leave the value to the tests after this one. And in a generator, which keeps the
    exception it is handling to itself: a trace can raise where the interpreter takes no
    signal, on the closing line of a `with` that has just swallowed an exception, and then the
    step that ends the handling is skipped."""
    def _alone():
        call()
        return
        yield
    handled, before = sys.exc_info()[1], sys.gettrace()
    sys.settrace(trace)
    try:
        contextvars.copy_context().run(list, _alone())
        came = False
    except KeyboardInterrupt:
        came = True
    finally:
        sys.settrace(before)
    assert_nothing_left(handled)
    return came


def interrupted_at(call, step, files) -> bool:
    """Run `call` with a KeyboardInterrupt at the `step`-th line of the code in `files` (file
    names, the whole name: a test of `x.py` is itself in `test_x.py`): where a Ctrl+C can land.
    Returns whether the call got that far.

    The trace also stops at the closing line of a `with`, where the interpreter takes no
    signal, so a lock entered in C can look held afterwards: let it go before asking (what a
    real interrupt does to the locks is pinned in tests/test_condition_locks.py)."""
    left = [step]

    def _trace(frame, event, _arg):
        if os.path.basename(frame.f_code.co_filename) not in files:
            return None
        if event == "line":
            left[0] -= 1
            if left[0] == 0:
                raise KeyboardInterrupt
        return _trace
    return interrupted(call, _trace)
