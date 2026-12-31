# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Windows Job Objects: one process tree that ends together, and limits the kernel enforces.

Two places start a child that must not outlive its owner or must stay within limits: the
local model server (vaf/core/backend.py) and the workbook reader (vaf/core/workbook_pool.py,
a memory and CPU limit per worker). They share this module instead of hand-written copies of
the structures. (The web interface had a server process of its own once; the backend serves
it now, so it has no child to hold.)

- `create_job(name=None, **limits)`: ``CreateJobObjectW``, then `set_limits` when any limit
  is asked for. A job whose limits cannot be set is closed and None comes back, so a caller
  never holds a job that does less than it asked for. None as well when the job cannot be
  created.
- `set_limits(job, *, kill_on_close, die_on_unhandled_exception, process_memory_bytes,
  process_time_s)`: one ``SetInformationJobObject`` with the extended limit information.
  ``kill_on_close`` ends every process of the job when its last handle closes (the owner
  exiting closes it too); ``die_on_unhandled_exception`` lets a crashing process end
  instead of showing an error-report dialog that would hold it alive; the memory limit is
  per process, in bytes of committed private memory; the time limit is user-mode CPU time
  per process.
- `assign(job, process)`: a `subprocess.Popen` into the job, by its own process handle.
- `CREATE_SUSPENDED` and `resume(process)`: a child started with that creation flag runs
  nothing until it is resumed. Assigned in between, it is in the job before its first
  instruction, and so is every process it starts. A process that is already in a job of its
  own cannot be added later to a job that holds other processes (Windows nests jobs only from
  the outside in), and a venv's ``python.exe`` puts the interpreter it starts into one.
- `assign_pid(job, pid)`: a process by its id, through a handle opened for the job
  (``PROCESS_SET_QUOTA | PROCESS_TERMINATE``).
- `contains_pid(job, pid)`: whether the process ``pid`` is in the job (``IsProcessInJob``);
  False when it cannot be asked.
- `limit_terminations(job)`: the processes the job's limits ended
  (``TotalTerminatedProcesses`` of the basic accounting information, one
  ``QueryInformationJobObject``), or None when it cannot be asked. A process ended by a
  per-process limit has no documented exit status of its own; this counter is what Windows
  documents for that end.
- `terminate(job, exit_code)` ends every process of the job; `close(job)` closes the handle.

Every call goes through `_kernel32()`, which the tests replace with a recording fake, so the
structure sizes, the flags and the order of calls are pinned on every platform. The
structures are laid out as the Windows SDK declares them: on 64-bit the basic limit
information is 64 bytes, the I/O counters 48 and the extended limit information 144; the
basic accounting information is 48 bytes on 32-bit and 64-bit alike (no pointer-sized field).
"""
from __future__ import annotations

import ctypes
from typing import Optional

__all__ = ["JOBOBJECT_BASIC_ACCOUNTING_INFORMATION", "JOBOBJECT_BASIC_LIMIT_INFORMATION",
           "JOBOBJECT_EXTENDED_LIMIT_INFORMATION", "IO_COUNTERS", "assign", "assign_pid",
           "close", "contains_pid", "create_job", "limit_terminations", "set_limits",
           "resume", "terminate", "CREATE_SUSPENDED"]

JOB_OBJECT_LIMIT_PROCESS_TIME = 0x0002
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x0100
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x0400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS = 1
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
CREATE_SUSPENDED = 0x00000004
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
# A job's time limit is counted in 100-nanosecond ticks.
_TICKS_PER_SECOND = 10_000_000


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", ctypes.c_uint32),
        ("TotalProcesses", ctypes.c_uint32),
        ("ActiveProcesses", ctypes.c_uint32),
        ("TotalTerminatedProcesses", ctypes.c_uint32),
    ]


def _kernel32():
    """The kernel32 the calls go to; the seam the tests replace."""
    return ctypes.windll.kernel32


def set_limits(job, *, kill_on_close: bool = False, die_on_unhandled_exception: bool = False,
               process_memory_bytes: int = 0, process_time_s: float = 0.0) -> bool:
    """Set the job's extended limits; True when the kernel accepted them."""
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    flags = 0
    if kill_on_close:
        flags |= JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if die_on_unhandled_exception:
        flags |= JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
    if process_memory_bytes > 0:
        flags |= JOB_OBJECT_LIMIT_PROCESS_MEMORY
        info.ProcessMemoryLimit = int(process_memory_bytes)
    if process_time_s > 0:
        flags |= JOB_OBJECT_LIMIT_PROCESS_TIME
        info.BasicLimitInformation.PerProcessUserTimeLimit = int(
            process_time_s * _TICKS_PER_SECOND)
    info.BasicLimitInformation.LimitFlags = flags
    result = _kernel32().SetInformationJobObject(
        job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(info),
        ctypes.sizeof(info))
    return bool(result)


def create_job(name: Optional[str] = None, *, kill_on_close: bool = False,
               die_on_unhandled_exception: bool = False, process_memory_bytes: int = 0,
               process_time_s: float = 0.0):
    """A new job object (named, or anonymous for None) with the limits asked for, or None
    when it cannot be created or its limits cannot be set."""
    kernel32 = _kernel32()
    job = kernel32.CreateJobObjectW(None, name)
    if not job:
        return None
    if not (kill_on_close or die_on_unhandled_exception or process_memory_bytes > 0
            or process_time_s > 0):
        return job
    if set_limits(job, kill_on_close=kill_on_close,
                  die_on_unhandled_exception=die_on_unhandled_exception,
                  process_memory_bytes=process_memory_bytes, process_time_s=process_time_s):
        return job
    kernel32.CloseHandle(job)
    return None


def assign(job, process) -> bool:
    """Put a started `subprocess.Popen` into the job, by the handle Popen holds for it."""
    return bool(_kernel32().AssignProcessToJobObject(job, int(process._handle)))


def resume(process) -> None:
    """Let a `subprocess.Popen` started with `CREATE_SUSPENDED` run. Through psutil: Popen
    closes the handle of the first thread, which ``ResumeThread`` would need."""
    import psutil
    psutil.Process(process.pid).resume()


def assign_pid(job, pid: int) -> bool:
    """Put the process ``pid`` into the job, through a handle opened for exactly that."""
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
    if not handle:
        return False
    result = kernel32.AssignProcessToJobObject(job, handle)
    kernel32.CloseHandle(handle)
    return bool(result)


def contains_pid(job, pid: int) -> bool:
    """Whether the process ``pid`` is in the job; False when it cannot be asked."""
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    inside = ctypes.c_int(0)
    try:
        if not kernel32.IsProcessInJob(handle, job, ctypes.byref(inside)):
            return False
        return bool(inside.value)
    finally:
        kernel32.CloseHandle(handle)


def limit_terminations(job) -> Optional[int]:
    """How many processes of the job its limits ended (``TotalTerminatedProcesses``, "the
    total number of processes terminated because of a limit violation"); None when the
    kernel does not answer. A `terminate` is not a limit violation; the Windows suite checks
    both on a real job."""
    info = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    if not _kernel32().QueryInformationJobObject(
            job, JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS, ctypes.byref(info),
            ctypes.sizeof(info), None):
        return None
    return int(info.TotalTerminatedProcesses)


def terminate(job, exit_code: int = 1) -> bool:
    """End every process of the job."""
    return bool(_kernel32().TerminateJobObject(job, exit_code))


def close(job) -> None:
    """Close the job's handle; with ``kill_on_close`` that ends its processes."""
    _kernel32().CloseHandle(job)
