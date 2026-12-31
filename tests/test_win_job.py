# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Windows Job Object helper (vaf/core/win_job.py), against a recording kernel32.

Two callers share it: the model server and the workbook reader. The model server had a
hand-written copy of the structures before; its call sequence was recorded against this same
fake from the code as it was, and is pinned here literally, so the Windows start of the
server cannot change without a red test. (The web interface's server process was the third
caller; the backend serves the web interface itself now.)
"""
import ast
import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import job_times
from vaf.core import win_job

REPO = Path(__file__).resolve().parent.parent
_64_BIT = ctypes.sizeof(ctypes.c_void_p) == 8


class _Kernel32:
    """Records every call; a structure passed by reference is recorded as its size and its
    bytes."""

    def __init__(self, results=None):
        self.calls = []
        self.results = {"CreateJobObjectW": 77, "OpenProcess": 55}
        self.results.update(results or {})

    def __getattr__(self, name):
        def call(*args):
            recorded = []
            for arg in args:
                obj = getattr(arg, "_obj", None)
                if isinstance(obj, ctypes.Structure):
                    recorded.append(("struct", ctypes.sizeof(obj),
                                     ctypes.string_at(ctypes.addressof(obj),
                                                      ctypes.sizeof(obj)).hex()))
                else:
                    recorded.append(arg)
            self.calls.append((name, tuple(recorded)))
            return self.results.get(name, 1)
        return call


@pytest.fixture
def kernel32(monkeypatch):
    fake = _Kernel32()
    monkeypatch.setattr(win_job, "_kernel32", lambda: fake)
    return fake


def _limit_bytes(flags: int, *, memory: int = 0, ticks: int = 0) -> str:
    info = win_job.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = flags
    info.BasicLimitInformation.PerProcessUserTimeLimit = ticks
    info.ProcessMemoryLimit = memory
    return ctypes.string_at(ctypes.addressof(info), ctypes.sizeof(info)).hex()


@pytest.mark.skipif(not _64_BIT, reason="the sizes are the 64-bit SDK layout")
def test_the_structures_have_the_sdk_sizes():
    """64 / 48 / 144 bytes on 64-bit, with the limit flags at offset 16 and the process memory
    limit at 112. MUTATION: declare the I/O counters as 32 bytes (the old hand copy) - red."""
    assert ctypes.sizeof(win_job.JOBOBJECT_BASIC_LIMIT_INFORMATION) == 64
    assert ctypes.sizeof(win_job.IO_COUNTERS) == 48
    assert ctypes.sizeof(win_job.JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == 144
    assert win_job.JOBOBJECT_BASIC_LIMIT_INFORMATION.LimitFlags.offset == 16
    assert win_job.JOBOBJECT_EXTENDED_LIMIT_INFORMATION.ProcessMemoryLimit.offset == 112


def test_the_flags_are_the_sdk_values():
    """MUTATION: swap two limit-flag constants - red."""
    assert win_job.JOB_OBJECT_LIMIT_PROCESS_TIME == 0x2
    assert win_job.JOB_OBJECT_LIMIT_PROCESS_MEMORY == 0x100
    assert win_job.JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION == 0x400
    assert win_job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE == 0x2000


@pytest.mark.skipif(not _64_BIT, reason="the recorded bytes are the 64-bit layout")
def test_every_limit_lands_in_its_field(kernel32):
    """A worker's limits: all four flags, the memory limit in bytes and the time limit in
    100-nanosecond ticks. MUTATION: put the time limit in seconds - red."""
    job = win_job.create_job(kill_on_close=True, die_on_unhandled_exception=True,
                             process_memory_bytes=300 << 20, process_time_s=60)
    assert job == 77
    flags = 0x100 | 0x2 | 0x400 | 0x2000
    assert kernel32.calls == [
        ("CreateJobObjectW", (None, None)),
        ("SetInformationJobObject", (77, 9, ("struct", 144, _limit_bytes(
            flags, memory=300 << 20, ticks=60 * 10_000_000)), 144)),
    ]


def test_a_job_whose_limits_are_refused_is_closed(kernel32):
    """A caller never holds a job that does less than it asked for."""
    kernel32.results["SetInformationJobObject"] = 0
    assert win_job.create_job(kill_on_close=True) is None
    assert kernel32.calls[-1] == ("CloseHandle", (77,))
    kernel32.calls.clear()
    kernel32.results["CreateJobObjectW"] = 0
    assert win_job.create_job(kill_on_close=True) is None
    assert [name for name, _ in kernel32.calls] == ["CreateJobObjectW"]


def test_the_accounting_structure_has_the_sdk_size():
    """JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: four 64-bit times, then four DWORDs, 48 bytes
    with no pointer-sized field, so the same on 32-bit and 64-bit; the counter of processes
    the limits ended is the last one. MUTATION: declare the counter at another position -
    red."""
    assert ctypes.sizeof(win_job.JOBOBJECT_BASIC_ACCOUNTING_INFORMATION) == 48
    assert win_job.JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.TotalTerminatedProcesses.offset == 44
    assert win_job.JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION_CLASS == 1


class _Accounting(_Kernel32):
    """Answers the basic accounting query with ``terminated`` in its counter, or fails it."""

    def __init__(self, terminated, answer=1):
        super().__init__({"QueryInformationJobObject": answer})
        self.terminated = terminated

    def __getattr__(self, name):
        call = super().__getattr__(name)
        if name != "QueryInformationJobObject":
            return call

        def query(*args):
            info = getattr(args[2], "_obj", None)
            if args[1] == 1 and args[3] == 48 and isinstance(
                    info, win_job.JOBOBJECT_BASIC_ACCOUNTING_INFORMATION):
                info.TotalTerminatedProcesses = self.terminated
            return call(*args)
        return query


def test_limit_terminations_reads_the_counter(monkeypatch):
    """One QueryInformationJobObject with the basic accounting class and its 48-byte
    structure; the counter comes back, None when the call fails. MUTATION: ask class 9 - red;
    hand back the field when the call failed - red."""
    fake = _Accounting(2)
    monkeypatch.setattr(win_job, "_kernel32", lambda: fake)
    assert win_job.limit_terminations(77) == 2
    assert len(fake.calls) == 1
    name, (job, klass, struct, size, out) = fake.calls[0]
    assert (name, job, klass, struct[:2], size, out) == (
        "QueryInformationJobObject", 77, 1, ("struct", 48), 48, None)
    failed = _Accounting(2, answer=0)
    monkeypatch.setattr(win_job, "_kernel32", lambda: failed)
    assert win_job.limit_terminations(77) is None


def test_terminate_assign_and_close(kernel32):
    class _Popen:
        _handle = 4242
        pid = 999

    assert win_job.assign(77, _Popen()) is True
    assert win_job.terminate(77, 1) is True
    win_job.close(77)
    assert kernel32.calls == [("AssignProcessToJobObject", (77, 4242)),
                              ("TerminateJobObject", (77, 1)),
                              ("CloseHandle", (77,))]


# ---- the old site, call for call ---------------------------------------------------------

class _BareServer:
    def __new__(cls):
        from vaf.core.backend import ServerManager

        class Bare(ServerManager):
            def __del__(self):
                pass

        bare = object.__new__(Bare)
        bare.system = "Windows"
        bare._job_handle = None
        return bare


def _old_backend_create_job_object(self):
    """The server's job object as vaf/core/backend.py built it before win_job existed, word
    for word in its calls: run through the fake, it records what the server sent then."""
    import ctypes
    from ctypes import wintypes
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    self._job_handle = ctypes.windll.kernel32.CreateJobObjectW(None, None)
    if not self._job_handle:
        return

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", ctypes.c_byte * 64),
            ("IoInfo", ctypes.c_byte * 32),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    job_info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    ctypes.memmove(ctypes.addressof(job_info) + 16,
                   ctypes.byref(wintypes.DWORD(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)),
                   ctypes.sizeof(wintypes.DWORD))
    ctypes.windll.kernel32.SetInformationJobObject(self._job_handle, 9, ctypes.byref(job_info),
                                                   ctypes.sizeof(job_info))


# Recorded against this fake from the code above (64-bit): an anonymous job, then the limits
# in a 128-byte structure with kill-on-close at offset 16, which Windows' documented length
# check refuses for the 144-byte extended limit information.
_BACKEND_BEFORE = [
    ("CreateJobObjectW", (None, None)),
    ("SetInformationJobObject", (77, 9, ("struct", 128, "0" * 32 + "00200000" + "0" * 216),
                                 128)),
]


@pytest.mark.skipif(not _64_BIT, reason="the recorded bytes and the refused length are 64-bit")
def test_the_server_keeps_a_job_without_limits(kernel32, monkeypatch):
    """The server before the move, executed through the fake, sent a 128-byte structure
    (`_BACKEND_BEFORE`), which SetInformationJobObject refuses by its documented length check
    (not measured on Windows), so on 64-bit its kill-on-close never took effect and a healthy
    server outlived the process that started it, to be reused by the next one. The move keeps
    exactly that effect: the same anonymous job, the refused call left out, the process by
    its Popen handle, the handle closed on drop. 32-bit Python on Windows is not supported
    there. MUTATION: ask for kill_on_close in backend.py - red."""
    import ctypes
    import types
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=kernel32),
                        raising=False)
    before = _BareServer()
    _old_backend_create_job_object(before)
    assert kernel32.calls == _BACKEND_BEFORE
    kernel32.calls.clear()
    server = _BareServer()
    server._create_job_object()
    assert server._job_handle == 77
    assert kernel32.calls == _BACKEND_BEFORE[:1]
    # The process by its Popen handle, then the handle closed when the manager goes.
    from vaf.core.backend import ServerManager
    win_job.assign(server._job_handle, type("P", (), {"_handle": 4242})())
    ServerManager.__del__(server)
    assert kernel32.calls[1:] == [("AssignProcessToJobObject", (77, 4242)),
                                  ("CloseHandle", (77,))]
    source = (REPO / "vaf" / "core" / "backend.py").read_text(encoding="utf-8")
    assert "win_job.assign(self._job_handle, self.process)" in source
    server._job_handle = None


def test_a_launched_reader_is_asked_for_and_put_in_the_job(kernel32):
    """Behind a launcher the reader is the launcher's child: it is checked with
    IsProcessInJob and, when it is not inside, assigned through a handle opened for it; a
    refusal fails closed. MUTATION: skip the assignment - red."""
    assert win_job.contains_pid(77, 999) is False      # the fake leaves the answer at 0
    kernel32.calls.clear()
    assert win_job.assign_pid(77, 999) is True
    assert [name for name, _ in kernel32.calls] == ["OpenProcess", "AssignProcessToJobObject",
                                                    "CloseHandle"]


def test_no_hand_built_job_object_outside_win_job():
    """One copy of the structures: no other module of vaf/ calls the Job Object API itself.
    MUTATION: restore the backend's hand copy - red; query the job's accounting directly in
    workbook_pool - red."""
    offenders = []
    for path in sorted((REPO / "vaf").rglob("*.py")):
        if path.name == "win_job.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in (
                    "CreateJobObjectW", "SetInformationJobObject", "AssignProcessToJobObject",
                    "TerminateJobObject", "QueryInformationJobObject"):
                offenders.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
    assert offenders == [], offenders


def test_the_report_names_each_time_for_what_it_is(monkeypatch):
    """GetProcessTimes gives creation, exit, kernel and user time in that order, in ticks of
    100 nanoseconds, and a job's limits come back in the structure they were set with.
    MUTATION: swap the user and the kernel time - red."""
    asked = []

    class Library:
        @staticmethod
        def GetProcessTimes(handle, *times):
            asked.append(handle)
            for time_, seconds in zip(times, (9, 8, 0.25, 4.5)):
                time_._obj.value = int(seconds * 10_000_000)
            return 1

        @staticmethod
        def QueryInformationJobObject(job, klass, info, size, out):
            asked.append((job, klass, size, out))
            info._obj.BasicLimitInformation.LimitFlags = 0x2
            info._obj.BasicLimitInformation.PerProcessUserTimeLimit = 10_000_000
            return 1

    times = job_times.process_times(Library, 55)
    basic = job_times.job_limits(Library, 77).BasicLimitInformation
    size = ctypes.sizeof(win_job.JOBOBJECT_EXTENDED_LIMIT_INFORMATION)
    assert asked == [55, (77, 9, size, None)]
    assert (basic.LimitFlags, basic.PerProcessUserTimeLimit) == (0x2, 10_000_000)
    assert job_times.report("a load", wall_s=5.125, times=times, limit_s=1.0, ended=0,
                            behind_a_launcher=True, outcome="the workbook") == (
        "[a load] wall 5.12 s, user 4.50 s, kernel 0.25 s, job limit 1.00 s of user time, "
        "ended by a limit: 0, behind a launcher: True, outcome: the workbook")


@pytest.mark.skipif(os.name != "nt", reason="the real kernel32 exists on Windows only")
def test_a_real_job_on_windows():
    """On the Windows runner: a real job takes a real worker's limits."""
    job = win_job.create_job(kill_on_close=True, die_on_unhandled_exception=True,
                             process_memory_bytes=512 << 20, process_time_s=30)
    assert job
    win_job.close(job)


# The child is started from the base interpreter: behind a venv launcher, ``python.exe``
# starts the interpreter as its child, which would run outside the job until assigned.
_BASE_PYTHON = getattr(sys, "_base_executable", None) or sys.executable

# What each child does once released: it first waits for one line on its input, which the
# test writes only after the child is in the job, so no child acts (burns CPU, sleeps,
# aborts) before the job's limit applies to it. One line each, no newline in the command
# line: ``any(iter(int, 1))`` spins forever without allocating.
_GATE = "import sys; sys.stdin.readline(); "
_CHILDREN = {"time": _GATE + "any(iter(int, 1))",
             "terminate": _GATE + "import time; time.sleep(600)",
             "abort": _GATE + "import os; os.abort()"}


@pytest.mark.skipif(os.name != "nt", reason="the real kernel32 exists on Windows only")
@pytest.mark.parametrize("ending", ["time", "terminate", "abort"])
def test_a_real_job_counts_only_its_time_limit_end(ending, capsys):
    """On the Windows runner, the measurement behind the documentation: a process ended by
    the job's per-process time counts as one limit end; one ended by TerminateJobObject, and
    one that aborts, count none. An end by an unhandled structured exception is not provoked
    here: ctypes turns an access violation into OSError, so there is no honest way to cause
    one from Python. Each child waits on its input until it is in the job (`_CHILDREN`).
    For the time end it prints how long after its release the child was ended and what CPU time
    it had by then; Windows documents only that it checks the limit periodically, so no
    duration is asserted. MUTATION (runs on Windows only): count every ended process - red."""
    job = win_job.create_job(kill_on_close=True, die_on_unhandled_exception=True,
                             process_time_s=0.5)
    assert job
    proc = None
    try:
        proc = subprocess.Popen([_BASE_PYTHON, "-I", "-c", _CHILDREN[ending]],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        assert win_job.assign(job, proc)
        released = time.monotonic()
        proc.stdin.write(b"\n")
        proc.stdin.flush()
        if ending == "terminate":
            assert win_job.terminate(job, 1)
        proc.wait(timeout=60)
        wall = time.monotonic() - released
        ended = win_job.limit_terminations(job)
        if ending == "time":
            times = job_times.process_times(job_times.kernel32(), int(proc._handle))
            with capsys.disabled():
                print("\n" + job_times.report("a spinning child in a job", wall_s=wall,
                                              times=times, limit_s=0.5, ended=ended))
        assert ended == (1 if ending == "time" else 0)
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            try:
                proc.stdin.close()
            except OSError:
                pass
        win_job.close(job)
