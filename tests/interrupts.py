# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A Ctrl+C at a chosen line of a call, for the tests of what an interrupt leaves behind."""
import contextvars
import sys


def interrupted_at(call, step, files):
    """Run `call` with a KeyboardInterrupt at the `step`-th line of the code in `files` (file
    name endings): where a Ctrl+C can land. Returns whether the call got that far. The call
    runs in a context of its own: an interrupt between setting a context variable and resetting
    it must not leave the value to the tests after this one.

    The trace also stops at the closing line of a `with`, where the interpreter takes no
    signal, so a lock entered in C can look held afterwards: let it go before asking (what a
    real interrupt does to the locks is pinned in tests/test_condition_locks.py)."""
    left = [step]

    def _trace(frame, event, _arg):
        if not frame.f_code.co_filename.endswith(files):
            return None
        if event == "line":
            left[0] -= 1
            if left[0] == 0:
                raise KeyboardInterrupt
        return _trace
    before = sys.gettrace()
    sys.settrace(_trace)
    try:
        contextvars.copy_context().run(call)
    except KeyboardInterrupt:
        return True
    finally:
        sys.settrace(before)
    return False
