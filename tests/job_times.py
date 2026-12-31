# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What Windows says about a process in a job: its CPU times and the job's limits, for the
measurements test_win_job and test_workbook_worker print on a Windows host. Calls of their
own, declared in full; the product's job calls stay in vaf/core/win_job.py."""
import ctypes

from vaf.core import win_job

_TICKS_PER_SECOND = 10_000_000
_HANDLE, _DWORD, _TIME = ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint64)
_FUNCTIONS = {
    "OpenProcess": (_HANDLE, (_DWORD, ctypes.c_int, _DWORD)),
    "CloseHandle": (ctypes.c_int, (_HANDLE,)),
    # A FILETIME is 64 bits; the order is creation, exit, kernel, user.
    "GetProcessTimes": (ctypes.c_int, (_HANDLE, _TIME, _TIME, _TIME, _TIME)),
    "QueryInformationJobObject": (ctypes.c_int, (_HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                 _DWORD, ctypes.c_void_p)),
}


def kernel32():
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, (result, arguments) in _FUNCTIONS.items():
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return library


def open_for_times(library, pid: int):
    """A handle that answers `process_times`, also after the process ended."""
    handle = library.OpenProcess(win_job.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    assert handle, ctypes.get_last_error()
    return handle


def process_times(library, handle) -> tuple:
    """User and kernel seconds of a process, running or ended."""
    created, ended, kernel, user = (ctypes.c_uint64() for _ in range(4))
    assert library.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended),
                                   ctypes.byref(kernel), ctypes.byref(user))
    return user.value / _TICKS_PER_SECOND, kernel.value / _TICKS_PER_SECOND


def job_limits(library, job) -> win_job.JOBOBJECT_EXTENDED_LIMIT_INFORMATION:
    """The limits in force, as the kernel gives them back."""
    info = win_job.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    assert library.QueryInformationJobObject(
        job, win_job.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(info),
        ctypes.sizeof(info), None)
    return info


def report(what: str, *, wall_s: float, times: tuple, limit_s: float, ended, **more) -> str:
    """One line for the log. ``ended`` is the job's count of processes its limits ended."""
    user, kernel = times
    told = [f"wall {wall_s:.2f} s", f"user {user:.2f} s", f"kernel {kernel:.2f} s",
            f"job limit {limit_s:.2f} s of user time", f"ended by a limit: {ended}",
            *(f"{name.replace('_', ' ')}: {value}" for name, value in more.items())]
    return f"[{what}] " + ", ".join(told)
