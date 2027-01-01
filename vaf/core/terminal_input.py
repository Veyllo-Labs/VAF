# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Whether a person can type into this process: the one answer for every place that is about to ask.

`isatty()` alone does not say it on Windows. There it is true for every character device, `NUL`
included, so a start without input (a service, a scheduled task, `vaf < NUL`) looked like a person at
a console, and a password prompt, which reads the console itself, waited for ever. A console answers
`GetConsoleMode`, `NUL` does not. On Linux and macOS `/dev/null` is no terminal and `isatty()` is
enough.

Only the standard library: `vaf/main.py` asks before the dependencies are known to be there.

Named boundary: not on the public facade. Everybody who asks is a program of VAF's own; no tool does,
and an application built on `vaf` has its own way to its people.
"""
from __future__ import annotations

import os
import sys
from typing import Optional


def _is_console(fd: int) -> bool:
    """Windows: whether this file is a console. Raises when it cannot be asked."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetConsoleMode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetConsoleMode.restype = wintypes.BOOL
    mode = wintypes.DWORD()
    return bool(kernel32.GetConsoleMode(msvcrt.get_osfhandle(fd), ctypes.byref(mode)))


def person_can_type(windows: Optional[bool] = None) -> bool:
    """Whether stdin is a terminal a person answers at. Stdin alone decides: redirected output stops
    nobody from answering."""
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False
    except Exception:  # noqa: BLE001 - closed, or a stand-in without the method
        return False
    if not (os.name == "nt" if windows is None else windows):
        return True
    try:
        return _is_console(sys.stdin.fileno())
    except Exception:  # noqa: BLE001 - a stand-in without a file number, or no answer: isatty stands
        return True
