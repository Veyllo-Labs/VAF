# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Windows Job Object helper (vaf/core/win_job.py), against a recording kernel32.

Three callers share it: the model server, the web frontend and the workbook reader. The
first two had hand-written copies of the structures before; their call sequences were
recorded against this same fake from the code as it was, and are pinned here literally, so
the Windows start of the server and the frontend cannot change without a red test.
"""
import ast
import ctypes
import os
from pathlib import Path

import pytest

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


# ---- the two old sites, call for call -----------------------------------------------------

# Recorded against this fake from vaf/core/frontend_manager.py before it moved onto win_job:
# a named job, kill-on-close in a 144-byte structure, then the process by a handle opened
# for it, which is closed again.
_FRONTEND_BEFORE = [
    ("CreateJobObjectW", (None, "VAFFrontendJob_4321")),
    ("SetInformationJobObject", (77, 9, ("struct", 144, "0" * 32 + "00200000" + "0" * 248),
                                 144)),
    ("OpenProcess", (257, False, 999)),
    ("AssignProcessToJobObject", (77, 55)),
    ("CloseHandle", (55,)),
]


class _BareFrontend:
    """A FrontendManager without its singleton and without the destructor that would stop a
    frontend."""

    def __new__(cls):
        from vaf.core.frontend_manager import FrontendManager

        class Bare(FrontendManager):
            def __new__(inner):
                return object.__new__(inner)

            def __del__(self):
                pass

        return Bare()


@pytest.mark.skipif(not _64_BIT, reason="the recorded bytes are the 64-bit layout")
def test_the_frontend_calls_what_it_called_before(kernel32, monkeypatch):
    """MUTATION: drop kill_on_close in frontend_manager - red; assign by the Popen handle
    instead of the opened one - red."""
    from vaf.core import frontend_manager

    monkeypatch.setattr(frontend_manager.platform, "system", lambda: "Windows")
    monkeypatch.setattr(frontend_manager.os, "getpid", lambda: 4321)
    manager = _BareFrontend()
    manager._job_handle = manager._create_job_object()
    assert manager._job_handle == 77
    assert manager._assign_process_to_job(type("P", (), {"pid": 999, "_handle": 1})()) is True
    assert kernel32.calls == _FRONTEND_BEFORE
    manager._job_handle = None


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


def test_the_server_keeps_a_job_without_limits(kernel32):
    """Before the move the server's hand-built structure was 128 bytes (recorded against this
    fake: ``SetInformationJobObject(77, 9, <128 bytes, flags 0x2000>, 128)``), which Windows
    refuses for the 144-byte extended limit information, so its kill-on-close never took
    effect and a healthy server outlived the process that started it, to be reused by the
    next one. The move keeps exactly that: an anonymous job, no limit set, the process by its
    Popen handle, the handle closed on stop. MUTATION: ask for kill_on_close in backend.py
    - red."""
    server = _BareServer()
    server._create_job_object()
    assert server._job_handle == 77
    assert kernel32.calls == [("CreateJobObjectW", (None, None))]
    source = (REPO / "vaf" / "core" / "backend.py").read_text(encoding="utf-8")
    assert "win_job.assign(self._job_handle, self.process)" in source
    assert source.count("win_job.close(self._job_handle)") == 2
    server._job_handle = None


def test_no_hand_built_job_object_outside_win_job():
    """One copy of the structures: no other module of vaf/ calls the Job Object API itself.
    MUTATION: restore the backend's hand copy - red."""
    offenders = []
    for path in sorted((REPO / "vaf").rglob("*.py")):
        if path.name == "win_job.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in (
                    "CreateJobObjectW", "SetInformationJobObject", "AssignProcessToJobObject",
                    "TerminateJobObject"):
                offenders.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
    assert offenders == [], offenders


@pytest.mark.skipif(os.name != "nt", reason="the real kernel32 exists on Windows only")
def test_a_real_job_on_windows():
    """On the Windows runner: a real job takes a real worker's limits."""
    job = win_job.create_job(kill_on_close=True, die_on_unhandled_exception=True,
                             process_memory_bytes=512 << 20, process_time_s=30)
    assert job
    win_job.close(job)
