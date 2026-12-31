# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every Excel, Word and PowerPoint file from outside is read in an isolated worker process
with a hard memory and time limit.

If a file explodes there, only the worker dies, the file is refused with
`OfficeFileUnreadable` (reason ``too_large``), and the VAF process keeps running. Several
workers run side by side, as many as free memory allows. The package inspection in
vaf/core/office_package.py stays in front as a fast pre-filter, run in the worker too; it
gives cheap, clear refusals and is no longer the guarantee.

A worker is started for one kind of file: ``workbook``, ``word`` or ``powerpoint``. The
process, the limits, the queue, the settings and the protocol are the same, and so is the
admission: a queue of their own for Word and PowerPoint would not see the
workbooks running and would hand out the same memory twice. That is why the names here and
the ``workbook_*`` settings say workbook. What differs by kind is what the worker imports,
what its handshake must name, the word a refusal calls the file by, and the operations: a
document has ``convert`` (`convert_package`) and, for Word, ``patch`` (`patch_package`), both
called by vaf/core/office_convert.py.

What runs where:

- In this process: the mode check, the openpyxl ``ImportError``, the file's size, the
  admission, then reading at most ``max_bytes`` of the file (the path never leaves this
  process) and the OLE2 check, the deadline, the watchdog, the kill and the mapping of a
  refusal. The bytes are read only once the lease is held: a request that waits, or is
  refused as busy, holds no copy of the file.
- In the worker (vaf/core/workbook_worker.py): the zip, the unpacked checks, the
  inspection, openpyxl's discovery and load, the model, the cached-value pass and every
  row a stream gives.
- ``read_workbook`` runs entirely in the worker and its model comes back as JSON, checked
  field by field; ``workbook_text`` runs there too and only its text comes back, with one
  bool saying whether a window it read held a formula without a value.
  ``edit_workbook`` runs there whole (the ``edit`` load, the operations, the save, the
  recalculation and the readback, one request): its fields come back checked field by field
  and the saved workbook as one raw frame of at most ``max_bytes``, so this process holds
  the input and the output bytes and parses neither. ``recalculate_workbook`` is one
  request of its own the same way. A recalculation's LibreOffice (or the docker client that
  runs it) is the worker's child: the worker's kill ends it, and a container run whose
  worker never answered is removed from here (``docker rm -f``; the time limit inside the
  container is the bound). The admission counts the worker, not that child (457 MB
  measured on the host, the container under its own ``--memory``): at most two such
  children run at once per process (`workbook_recalc.soffice_slot`). ``stream`` is a
  `WorkbookStream` whose rows come from the worker in batches. ``read`` and ``edit``
  return a live openpyxl workbook, which cannot cross a process boundary: the worker
  makes the very load first under the limits (same code, same bytes, same arguments,
  measured the same to within 1 %), and only once it survived is that load made here,
  the inspection skipped. That costs about 60 % more time (the
  120,000-row LibreOffice sheet: 9.7 s against 6.0 s), the same memory.
- A Word or PowerPoint file is converted entirely in the worker, one request: the counts and
  loss codes come back as one checked frame, and the text, HTML or model as one raw frame of
  a bounded size, checked for its shape and not parsed. An edited Word document is saved there
  too: its opened bytes and the model go in, the loss codes and the saved bytes come back.

The worker starts as ``sys.executable -I -c <boot>``, a fresh interpreter: not a fork,
which would copy the server's thread locks, and not ``multiprocessing``, whose spawn
re-imports the server's ``__main__``. ``-I`` keeps ``PYTHONPATH`` and the user site out; the
boot code takes this process's ``sys.path`` from its first input frame, every entry made
absolute against this process's working directory (`_worker_path`: an empty entry would
mean the worker's own directory). Its environment is an allowlist (`_worker_env`) plus
openpyxl's two parser switches set to this process's state, so no secret of the server
reaches a process that parses hostile bytes; its working directory is a private, empty,
owner-only ``vaf-workbook-*`` directory, removed after it; on POSIX it leads a session of
its own, and its core-file limit is 0 (POSIX). Before any byte of the file goes out, its handshake must
name the same ``office_package`` and openpyxl files, the same openpyxl version and the same
parser flags as this process. Measured start: 0.23 to 0.26 s and 50 MB. For a document it
names the ``office_package`` file and python-docx's or python-pptx's file and version, and
openpyxl is not imported on either side (0.1 s and 30 to 40 MB).

The limits, per platform (`_guard`):

| Platform | Memory | CPU and time | Kill |
|---|---|---|---|
| Linux | ``RLIMIT_DATA`` set by the worker at its data size at ready plus the cap; ``oom_score_adj`` 1000 | ``RLIMIT_CPU``, the worker's alarm, the deadline here | the process group, SIGKILL |
| macOS | the watchdog here (``setrlimit`` on data is not enforced there) | ``RLIMIT_CPU``, the deadline here | the process group |
| Windows | a job object (vaf/core/win_job.py): ``ProcessMemoryLimit`` at its private bytes at ready plus the cap, set before the bytes go out, kill-on-close, no error-report dialog | the job's per-process time, the deadline here | ``TerminateJobObject`` |

Either CPU limit (``RLIMIT_CPU``, the job's per-process time) counts the worker's whole
life, its start included (0.38 to 0.44 s of user time at ready, measured on Linux, under
1 % of the default 60 s), so at a short timeout the CPU end can come before the deadline
here; either end is the time refusal. Excluding the start is not built: the job checks its
limit periodically and the watch samples every 20 ms, so the two clocks would still race,
and POSIX counts the start alike. A worker the job ended for its time is told apart by the
job's accounting (`win_job.limit_terminations`): Windows documents no exit status for that
end, and the time is the only limit of this job that ends a process (past the memory limit
a commit fails instead). On Windows the deadline is the bound of a request, not the job's
time. It is armed once for each phase: the start, each request and its answer (`ask`), and
each raw frame after it (`raw_frame`), so an ``edit_workbook`` can run for about two timeouts
once its worker has started.
The job counts user-mode time only and checks it periodically, at an interval Windows does not
document. Measured on the Windows CI runner with the deadline off at a 1 s timeout, a read came
back whole on four of four legs and an edit on one of four, after 4.4 to 6.3 s; the other three
edits were presumably ended by the job, the only other bound there. Presumably the loads that
came back whole were done before the next check. The run time of `tests/test_win_job.py` on
that runner fits: its process with a 0.5 s limit seems to end seconds late too (inferred from
the whole file, no process was timed). That file and `tests/test_workbook_worker.py` print the
times of one such process and one such load on every Windows run. A load the job does not end
is ended by the deadline, with the same refusal.

The watchdog runs on every platform: it reads the worker's resident size every 20 ms and
ends it past its size at ready plus the cap (measured overshoot at 3 GB/s: 9 to 61 MB). On
Linux and Windows it is the backstop, on macOS the guard. Its poll waits on a timer the
kernel does not defer (`_watch_pause`): with a plain sleep the macOS CI runner measured 122
to 124 ms between samples, and Linux with a 100 ms timer slack 120.0 ms and a 126 MB
overshoot, against 20.1 ms with the request. The cap is memory a load may add
above the worker's ready state, the package bytes included. A request (a load, a model, a
batch of rows) may take the timeout; a stream worker has four times the timeout of CPU in
all, and ends itself after a timeout without a request.

Admission: one registration, the ``workbook`` queue (eight slots, 12 waiting, 3 of them per
person, a 15 s wait) with an ``admit`` that applies the shared memory rule
(vaf/core/memory_admission.py): ``auto`` admits one load while free memory is above the
floor and more while ``free - floor`` holds the cap plus 64 MB for every running load and
the new one, at most eight; an integer N admits at most N (and at most the eight slots)
behind the floor; 0 runs every load in this process with the pre-filter as its only bound,
which removes the guarantee. A running load is a live worker, an in-process load inside its
lease, or an open stream. Settings are read on every admission: the config keys
``workbook_workers``, ``workbook_worker_memory_mb``, ``workbook_worker_timeout_s`` and
``workbook_min_free_mb`` (admin-only), each with a ``VAF_WORKBOOK_*`` override, and the
module defaults below for an embedder with no config file.

NAMED BOUNDARIES: one pool per process (the server, a ``vaf run`` session and every sub-agent
admit up to their own count; the floor is the margin); macOS's resident size leaves out
compressed pages; a host whose meminfo is not limit-aware (an LXC container without lxcfs)
over-admits, though every worker stays capped and is the OOM killer's first choice; a frozen
bundle whose ``sys.executable`` is no Python fails closed ("could not start here", set
``workbook_workers`` to 0); and in ``read`` and ``edit`` the cap bounds the load, not what
the caller does with the live workbook afterwards (``ws.iter_rows()`` without bounds makes a
cell for every position of the used range; ``wb.save()`` is the caller's).
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from typing import Callable, Optional

from vaf.core import memory_admission
from vaf.core.office_convert import KINDS, LOSS_CODES, RESULT_LIMITS, UNREADABLE, import_library
from vaf.core.office_package import (OFFICE_MAX_MARKUP, OFFICE_OPEN_MAX_BYTES,
                                     OfficeFileUnreadable)
from vaf.core.workbook_worker import (FRAME_MAX, IDLE_EXIT, MODEL_FRAME_MAX, ROWS_PER_FRAME,
                                      ProtocolError, ReaderGone, allowlist_env, decode_value,
                                      parse_message, read_frame, write_frame)

__all__ = ["DEFAULT_MIN_FREE_MB", "DEFAULT_WORKERS", "DEFAULT_WORKER_MEMORY_MB",
           "DEFAULT_WORKER_TIMEOUT_S", "ReaderUnavailable", "WORKBOOK_WAIT_S", "WorkbookStream",
           "convert_package", "edit_package", "isolated", "open_stream", "patch_package", "probe_then",
           "read_model", "read_text", "recalc_package"]

# The defaults live here as well as in Config.DEFAULTS, for an embedder without a config
# file; a guard test pins the two copies together.
DEFAULT_WORKERS = "auto"
# The pre-filter's own ceilings, measured, sit at 75 % (read, edit) and 95 % (stream) of
# it, and the largest honest load measured at 25 %.
DEFAULT_WORKER_MEMORY_MB = 1024
# The largest honest request measured took 7.35 s at nice 19.
DEFAULT_WORKER_TIMEOUT_S = 60
DEFAULT_MIN_FREE_MB = 512
# The smallest values a setting takes; a lower one counts as this.
MIN_WORKER_MEMORY_MB = 256
MIN_WORKER_TIMEOUT_S = 5
# auto: one load always while free memory is above the floor, at most eight; each running
# load reserves its cap and this much more (the worker itself, about 50 MB).
AUTO_BASELINE = 1
AUTO_CEILING = 8
RESERVE_EXTRA_MB = 64
WORKBOOK_SLOTS = 8
WORKBOOK_MAX_WAITING = 12
WORKBOOK_MAX_WAITING_PER_KEY = 3
WORKBOOK_WAIT_S = 15.0
# The watchdog's poll: at 3 GB/s a worker overshot its threshold by 9 to 61 MB at 20 ms, by
# 51 to 155 MB at 50 ms. It waits on a timer the kernel does not defer (`_watch_pause`): a
# deferred one was measured at 120 ms between samples (the macOS runner 122 to 124 ms;
# Linux with a 100 ms timer slack 120.0 ms, overshoot 126 MB), against 20.1 ms with it.
WATCH_INTERVAL_S = 0.02
# Darwin <sys/event.h>, for the watch's timer: NOTE_USECONDS (data is microseconds) and
# NOTE_CRITICAL (no leeway; without it the leeway follows the thread's class). FreeBSD's
# kqueue gives these bits other meanings, so they are used on "darwin" only.
_NOTE_USECONDS = 0x2
_NOTE_CRITICAL = 0x20
# Linux <linux/prctl.h>: the calling thread's timer slack in ns (0 means the default).
_PR_SET_TIMERSLACK = 29
# A whole sheet at the stream cap is about 31 s of CPU here, served over many requests.
STREAM_CPU_FACTOR = 4
# How the memory limit is held; None chooses by platform. The tests force a branch.
_GUARD: Optional[str] = None

_BOOT = ("import sys, json\n"
         "stream = sys.stdin.buffer\n"
         "size = int.from_bytes(stream.read(4), 'big')\n"
         "sys.path[:] = json.loads(stream.read(size))\n"
         "from vaf.core.workbook_worker import main\n"
         "main()\n")
_MESSAGE_MAX = 300
_GENERIC = {
    "invalid": "not a valid Excel file",
    "xls": "an Excel 97-2003 file (.xls), which cannot be opened here; save it as .xlsx",
    "encrypted": ("a password-protected workbook, which cannot be opened here; save a copy "
                  "without a password"),
    "too_large": "too large to open here",
    "too_many_cells": "too large to open here (over its cell limit)",
}
_NOT_STARTED = ("the workbook reader could not start here (restart VAF; if it stays, an "
                "administrator can check the installation)")
_OUT_OF_PROTOCOL = "the workbook reader answered out of protocol"


def _words(text: str, kind: str) -> str:
    """One of the sentences above for a worker of ``kind``."""
    return text if kind == "workbook" else text.replace("the workbook reader",
                                                        "the document reader")


def _generic(reason: str, kind: str) -> str:
    """The words of a refusal the worker gave no printable words for."""
    if kind == "workbook":
        return _GENERIC[reason]
    label = KINDS[kind][0]
    if reason == "encrypted":
        return (f"a password-protected {label} file, which cannot be opened here; save a copy "
                "without a password")
    return _GENERIC["too_large"] if reason.startswith("too_") else f"not a valid {label} file"


class ReaderUnavailable(RuntimeError):
    """No worker could read the file: none could start, or it answered out of protocol.
    Says nothing about the file; a caller that tells "the file" from "the reader" (the
    grid editor's save) lets it through as a temporary failure."""
_CLOSED = "the streamed workbook was closed"


# ---- settings and admission ------------------------------------------------------------------

def _number(env_var: str, key: str, default, least):
    """One numeric setting: unreadable or not finite ("inf", "nan", 1e309) is the default,
    and a finite value below ``least`` counts as ``least``."""
    try:
        raw = memory_admission.setting(env_var, key)
        value = default if raw is None else float(raw)
    except Exception:
        value = default
    if not math.isfinite(value):
        value = default
    return max(least, value)


def _settings() -> dict:
    try:
        raw = memory_admission.setting("VAF_WORKBOOK_WORKERS", "workbook_workers")
    except Exception:
        raw = None
    mode, ceiling = memory_admission.parse_count(raw, AUTO_CEILING)
    timeout = _number("VAF_WORKBOOK_WORKER_TIMEOUT_S", "workbook_worker_timeout_s",
                      DEFAULT_WORKER_TIMEOUT_S, MIN_WORKER_TIMEOUT_S)
    return {"mode": mode, "ceiling": ceiling,
            "memory_mb": int(_number("VAF_WORKBOOK_WORKER_MEMORY_MB",
                                     "workbook_worker_memory_mb", DEFAULT_WORKER_MEMORY_MB,
                                     MIN_WORKER_MEMORY_MB)),
            "timeout_s": timeout,
            "floor_mb": int(_number("VAF_WORKBOOK_MIN_FREE_MB", "workbook_min_free_mb",
                                    DEFAULT_MIN_FREE_MB, 0))}


_told_off = threading.Event()


def isolated() -> bool:
    """False when ``workbook_workers`` is 0: every load then runs in this process, with the
    pre-filter as its only bound (said once per process in the log)."""
    if _settings()["mode"] != "off":
        return True
    if not _told_off.is_set():
        _told_off.set()
        _log("workbook_workers is 0: workbooks, Word and PowerPoint files open in this "
             "process, without a worker")
    return False


def _admits(running: int):
    """The ``workbook`` queue's condition: may one more load start now? The settings the
    decision was made on when yes (the lease keeps them, and the load runs on exactly that
    cap and timeout: a setting changed while a caller waited cannot admit it on one
    reservation and start it on another), False when no."""
    s = _settings()
    room = memory_admission.admission_room(
        s["mode"], s["ceiling"], running, memory_admission.host_mem_available_mb(),
        s["floor_mb"], reserve_mb=s["memory_mb"] + RESERVE_EXTRA_MB, baseline=AUTO_BASELINE)
    return s if room >= 1 else False


def _admitted(lease) -> dict:
    """The settings the lease was admitted on."""
    admitted = getattr(lease, "admitted", None)
    return admitted if isinstance(admitted, dict) else _settings()


def _queue():
    from vaf.core.fair_queue import resource_queue
    return resource_queue("workbook", slots=WORKBOOK_SLOTS, max_waiting=WORKBOOK_MAX_WAITING,
                          max_waiting_per_key=WORKBOOK_MAX_WAITING_PER_KEY, admit=_admits)


def _log(message: str) -> None:
    try:
        from vaf.core.log_helper import append_domain_log
        append_domain_log("webui", f"[workbook_pool] {message}")
    except Exception:
        pass


# ---- the worker process ----------------------------------------------------------------------

_inexact_timer_logged = False


def _nothing() -> None:
    return None


def _note_inexact_timer(reason) -> None:
    """Log, once per process, that the watch's samples follow the system's timer: a timer
    request refused when the watch starts, or a wait that failed later. Once, because a
    refused timer fails again on every 20 ms poll."""
    global _inexact_timer_logged
    if not _inexact_timer_logged:
        _inexact_timer_logged = True
        _log(f"the workbook watch could not ask for an exact timer here ({reason}); its "
             "samples follow the system's timer")


def _watch_pause(platform: str):
    """The watch's wait as ``(pause, close)``: ``pause(seconds)`` waits on a timer the kernel
    does not defer, and ``close()`` frees what it holds. Called in the watch thread itself,
    because both requests belong to the calling thread (Linux) or to the timer (macOS); the
    thread that creates a worker keeps its own timer.

    A plain ``time.sleep`` is a timer the kernel may let fire late, to batch it with other
    timers. On macOS the leeway follows the thread's scheduling class, and XNU's published
    source caps a background-class timer's deferral at 100 ms; the macOS CI runner overshot
    by 39 to 133 MB over a 64 MB cap across two runs, and the run that logged its gaps
    measured 122 to 124 ms between the watch's samples (20 ms plus about 100). Linux's
    per-thread timer slack is the same mechanism: with a 100 ms slack the watch measured
    120.0 ms and overshot by 126 MB, and 20.1 ms with the request below. So:

    - ``linux*``: the thread's own timer slack is set to 1 ns (``PR_SET_TIMERSLACK``; 0
      would mean the default again); the pause is ``time.sleep``.
    - ``darwin`` exactly: a one-shot kqueue timer with ``NOTE_CRITICAL | NOTE_USECONDS``
      (the ``kqueue(2)`` manual: "the system makes a best effort to fire this timer as
      scheduled"). The wait's own timeout is only a backstop; a wait that raises, or a
      timer the kernel answers with an ``EV_ERROR`` event, sleeps instead.
    - everything else: ``time.sleep``. Windows' sleep already waits on a high-resolution
      timer, and the forced watchdog test holds its cadence on the Windows runner.

    A request that fails (no ``ctypes``, ``prctl`` refused by a seccomp profile, no
    ``kqueue``) falls back to ``time.sleep``, and so does a macOS wait that fails later; the
    first of either in a process is logged (`_note_inexact_timer`). The watch always
    starts. The macOS half is reasoned from the platform's source and proven by the
    macOS CI job (the forced watchdog test), not measured on a Mac here.

    NAMED BOUNDARY: private, because this is the only guard that samples on a sub-second
    cadence to enforce a limit (the other ``memory_info()`` readers in vaf/ are logs and
    coarse checks). A second such guard moves this into a shared module."""
    try:
        if platform.startswith("linux"):
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(_PR_SET_TIMERSLACK, ctypes.c_ulong(1), ctypes.c_ulong(0),
                          ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
                raise OSError(ctypes.get_errno(), "prctl(PR_SET_TIMERSLACK) was refused")
            return time.sleep, _nothing
        if platform == "darwin":
            import select
            queue = select.kqueue()

            def pause(seconds: float) -> None:
                timer = select.kevent(1, select.KQ_FILTER_TIMER,
                                      select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                      fflags=_NOTE_CRITICAL | _NOTE_USECONDS,
                                      data=max(1, round(seconds * 1e6)))
                # A refused timer comes back at once as an EV_ERROR event, and anything
                # the wait raises would end the watch while its worker runs on: both
                # sleep instead, so the watch neither spins nor stops.
                try:
                    events = queue.control([timer], 1, seconds + 1.0)
                    refused = any(event.flags & select.KQ_EV_ERROR for event in events)
                    reason = "the kernel answered the timer with an error"
                except Exception as e:
                    refused, reason = True, f"the wait failed: {e}"
                if refused:
                    _note_inexact_timer(reason)
                    time.sleep(seconds)

            return pause, queue.close
    except Exception as e:
        _note_inexact_timer(e)
    return time.sleep, _nothing


def _guard() -> str:
    if _GUARD is not None:
        return _GUARD
    if os.name == "nt":
        return "job"
    return "rlimit" if sys.platform.startswith("linux") else "watchdog"


def _process_options(guard: str, platform: str = os.name) -> dict:
    """How a worker is started. For the job guard it starts suspended and runs once it is in
    the job (`win_job.CREATE_SUSPENDED`). NAMED BOUNDARY: a server that is killed between the
    start and the assignment leaves a worker behind that never ran."""
    if platform != "nt":
        return {"start_new_session": True}
    from vaf.core import win_job
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return {"creationflags": flags | (win_job.CREATE_SUSPENDED if guard == "job" else 0)}


def _worker_env(kind: str = "workbook") -> dict:
    """What the worker inherits of this environment: the allowlist. For a workbook openpyxl's
    two parser switches are set to the state this process's openpyxl runs in, which it read
    from the environment when it was imported: the variables may have changed since, and the
    handshake refuses a worker on another parser."""
    env = allowlist_env()
    if kind != "workbook":
        return env
    import openpyxl.xml
    env["OPENPYXL_LXML"] = "True" if openpyxl.xml.LXML else "False"
    env["OPENPYXL_DEFUSEDXML"] = "True" if openpyxl.xml.DEFUSEDXML else "False"
    return env


def _worker_path() -> list:
    """This process's ``sys.path`` for the worker, every entry made absolute against this
    process's working directory, in order. "" (a ``python -c`` parent, a REPL, a notebook)
    and relative entries would otherwise mean the worker's own working directory, from which
    the worker would import before its handshake could refuse anything."""
    return [os.path.abspath(entry or os.curdir) for entry in sys.path if isinstance(entry, str)]


def _identity() -> dict:
    """What the worker must have loaded: this process's reader."""
    import openpyxl
    import openpyxl.xml

    from vaf.core import office_package
    return {"vaf_file": office_package.__file__, "openpyxl_version": openpyxl.__version__,
            "openpyxl_file": openpyxl.__file__, "lxml": bool(openpyxl.xml.LXML),
            "defusedxml": bool(openpyxl.xml.DEFUSEDXML)}


def _document_identity(kind: str) -> dict:
    """The same for a document's worker, which has no parser switches."""
    from vaf.core import office_package
    library = import_library(kind)
    return {"vaf_file": office_package.__file__, "library_file": library.__file__,
            "library_version": library.__version__}


def _printable(text) -> bool:
    return type(text) is str and 0 < len(text) <= _MESSAGE_MAX and text.isprintable()


def _seconds(value: float) -> str:
    return f"{value:g}"


class _Worker:
    """One worker process for one load: started, handshaken, watched, and ended."""

    # The kind of file it reads: "workbook" or one of `office_convert.KINDS`.
    kind = "workbook"

    def __init__(self, settings: dict, *, cpu_s: float, kind: str = "workbook"):
        self.kind = kind
        self.memory_mb = settings["memory_mb"]
        self.timeout_s = settings["timeout_s"]
        self.guard = _guard()
        self.killed: Optional[str] = None
        self.started = time.monotonic()
        self.peak_rss = 0
        self.kill_rss = 0
        self.threshold = None
        self.job = None
        self._watched = None
        # The deadline of the request in flight, as (token, monotonic end): the watch ends
        # the worker only for the deadline that is still the active one.
        self._deadline: Optional[tuple] = None
        self._lock = threading.Lock()
        self._on_exit: list = []
        self._exited = threading.Event()
        # A stream worker that answered its open, and when it last answered: only such a
        # worker, silent for a whole timeout, ends itself as idle (IDLE_EXIT); the same status
        # at any other time is a worker that stopped.
        self.stream_open = False
        self._answered_at: Optional[float] = None
        kwargs = _process_options(self.guard)
        # A working directory of its own, empty and readable by this account only: nothing
        # in it to import, and nothing of another account's in its way. Its path names no
        # account where a neutral folder exists: LibreOffice's scratch lies in it.
        from vaf.core.workbook_worker import neutral_temp
        try:
            self._home = tempfile.mkdtemp(prefix="vaf-workbook-", dir=neutral_temp())
        except OSError as e:
            raise self._not_started() from e
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-I", "-c", _BOOT.replace("main()", f"main({kind!r})")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                close_fds=True, cwd=self._home, env=_worker_env(kind), **kwargs)
        except Exception as e:
            self._remove_home()
            raise self._not_started() from e
        try:
            self._arm()
            threading.Thread(target=self._watch, name="workbook-worker-watch",
                             daemon=True).start()
            if self.guard == "job":
                from vaf.core import win_job
                self.job = win_job.create_job(kill_on_close=True,
                                              die_on_unhandled_exception=True,
                                              process_time_s=cpu_s)
                if not self.job or not win_job.assign(self.job, self.proc):
                    raise self._not_started()
                win_job.resume(self.proc)
            import json
            write_frame(self.proc.stdin, json.dumps(_worker_path()).encode("utf-8"))
            self._handshake(self._message(FRAME_MAX), cpu_s)
        except BaseException as e:
            self.end("start")
            if not isinstance(e, Exception) or isinstance(e, ReaderUnavailable):
                # An interrupt stays an interrupt.
                raise
            raise self._not_started() from e

    def _not_started(self) -> ReaderUnavailable:
        return ReaderUnavailable(_words(_NOT_STARTED, self.kind))

    def _arm(self) -> None:
        # The deadline as (its own object, end): the watch decides on the one that is active.
        with self._lock:
            self._deadline = (object(), time.monotonic() + self.timeout_s)

    def _disarm(self) -> None:
        with self._lock:
            self._deadline = None

    def _deadline_passed(self) -> bool:
        """Whether the request in flight is past its deadline, decided and marked under the
        lock: a deadline that is no longer the active one (that request answered and the
        next began) ends nothing."""
        with self._lock:
            deadline = self._deadline
            if deadline is None or self.killed is not None \
                    or time.monotonic() <= deadline[1]:
                return False
            self.killed = "time"
            return True

    def _put_reader_in_job(self, pid: int) -> None:
        """Behind a launcher the reader was started by the launcher, which was in the job
        before it ran, so the reader is too. Asked all the same: a reader outside is put
        there itself, or the worker does not run."""
        from vaf.core import win_job
        if not win_job.contains_pid(self.job, pid) and not win_job.assign_pid(self.job, pid):
            raise self._not_started()

    def _remove_home(self) -> None:
        """The working directory and what a request left in it: a recalculation ended with
        its worker leaves its private folder, which on the host lane holds a copy of the
        workbook. Links in it are removed, never followed."""
        import shutil
        shutil.rmtree(self._home, ignore_errors=True)

    # -- the start ---------------------------------------------------------------------------

    def _handshake(self, message: dict, cpu_s: float) -> None:
        import psutil
        ready = message.get("ready")
        if type(ready) is not dict:
            raise self._not_started()
        wanted = _identity() if self.kind == "workbook" else _document_identity(self.kind)
        # The same reader, and an interpreter that read no environment and no user site.
        if any(ready.get(key) != value for key, value in wanted.items()) \
                or ready.get("isolated") is not True:
            raise self._not_started()
        pid = ready.get("pid")
        if type(pid) is not int:
            raise self._not_started()
        watched = psutil.Process(pid)
        # Behind a launcher (python.exe of a Windows venv starts the interpreter as its
        # child) the reader is a child of the process started here; anything else is not
        # the reader.
        if pid != self.proc.pid and self.proc.pid not in {p.pid for p in watched.parents()}:
            raise self._not_started()
        info = watched.memory_info()
        cap = self.memory_mb * 1024 * 1024
        self.threshold = info.rss + cap
        if self.job is not None:
            from vaf.core import win_job
            if pid != self.proc.pid:
                self._put_reader_in_job(pid)
            private = getattr(info, "private", info.rss)
            if not win_job.set_limits(self.job, kill_on_close=True,
                                      die_on_unhandled_exception=True,
                                      process_memory_bytes=private + cap,
                                      process_time_s=cpu_s):
                raise self._not_started()
        self._watched = watched
        self._disarm()

    # -- the watch ---------------------------------------------------------------------------

    def _watch(self) -> None:
        close = None
        try:
            # Asked for here, in the watch thread: the timer request is this thread's, never
            # the creating thread's.
            pause, close = _watch_pause(sys.platform)
            while self.proc.poll() is None:
                if self._deadline_passed():
                    self.kill("time")
                watched = self._watched
                if watched is not None and self.killed is None:
                    try:
                        rss = watched.memory_info().rss
                    except Exception:
                        rss = 0
                    self.peak_rss = max(self.peak_rss, rss)
                    if rss > self.threshold:
                        self.kill_rss = rss
                        self.kill("memory")
                pause(WATCH_INTERVAL_S)
        finally:
            if close is not None:
                try:
                    close()
                except Exception:
                    pass
            self._exited.set()
            for callback in self._take_exit_callbacks():
                try:
                    callback()
                except Exception:
                    pass

    def _take_exit_callbacks(self) -> list:
        with self._lock:
            callbacks, self._on_exit = self._on_exit, []
        return callbacks

    def on_exit(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` once the worker has exited (at once when it already has)."""
        with self._lock:
            if not self._exited.is_set():
                self._on_exit.append(callback)
                return
        callback()

    def kill(self, why: str) -> None:
        """End the worker and everything it started (it starts nothing: its group or its
        job is the whole tree). ``why`` is kept: the first reason wins."""
        with self._lock:
            if self.killed is None:
                self.killed = why
        if self.job is not None:
            try:
                from vaf.core import win_job
                win_job.terminate(self.job, 1)
            except Exception:
                pass
        # poll() first: a process that was reaped already may have given its id away.
        if self.proc.poll() is not None:
            return
        if os.name == "posix":
            import signal
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        else:
            try:
                self.proc.kill()
            except OSError:
                pass

    def end(self, why: str = "done", grace_s: float = 0.0) -> None:
        """The worker gone and its pipes and job closed; ``grace_s`` lets it exit itself
        first."""
        if grace_s:
            try:
                self.proc.wait(timeout=grace_s)
            except subprocess.TimeoutExpired:
                pass
        if self.proc.poll() is None:
            self.kill(why)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        self._exited.wait(timeout=2)
        for pipe in (self.proc.stdin, self.proc.stdout):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass
        # Taken out under the lock: a job query in another thread's `_ended` runs under it
        # too, so it never asks a handle that is closed here (or reused by then), and two
        # ends never close the same handle twice.
        with self._lock:
            job, self.job = self.job, None
        if job is not None:
            try:
                from vaf.core import win_job
                win_job.close(job)
            except Exception:
                pass
        if self.proc.poll() is not None:
            self._remove_home()

    # -- requests ----------------------------------------------------------------------------

    def _message(self, limit: int) -> dict:
        return parse_message(read_frame(self.proc.stdout, limit))

    def ask(self, request: dict, package: Optional[bytes] = None,
            limit: int = FRAME_MAX, more: Optional[bytes] = None) -> dict:
        """Send one request (the package and ``more`` after it), answer its reply. A refusal raises
        `OfficeFileUnreadable`, a reader that died raises the refusal its end says, and an
        answer out of protocol ends the worker and raises `ReaderUnavailable`."""
        self._arm()
        try:
            try:
                write_frame(self.proc.stdin, request)
                if package is not None:
                    _send_package(self, package)
                if more is not None:
                    write_frame(self.proc.stdin, more)
                message = self._message(limit)
            except (ReaderGone, OSError, ValueError):
                # The worker ended (a closed pipe writes as OSError or ValueError).
                raise self._ended() from None
            except ProtocolError:
                raise self.out_of_protocol() from None
        finally:
            self._disarm()
        self._answered_at = time.monotonic()
        if "refused" in message:
            raise self._refused(message)
        return message

    def raw_frame(self, limit: int) -> bytes:
        """The next frame's raw bytes (the saved workbook of an ``edit``, the result of a
        ``convert``), under a deadline of its own: a frame over ``limit`` is out of protocol, a
        worker that ended answers as its end says."""
        self._arm()
        try:
            try:
                return read_frame(self.proc.stdout, limit)
            except (ReaderGone, OSError, ValueError):
                raise self._ended() from None
            except ProtocolError:
                raise self.out_of_protocol() from None
        finally:
            self._disarm()

    def out_of_protocol(self) -> RuntimeError:
        self.kill("protocol")
        return ReaderUnavailable(_words(_OUT_OF_PROTOCOL, self.kind))

    def _refused(self, message: dict) -> Exception:
        refused = message.get("refused")
        if type(refused) is not dict or len(message) != 1:
            return self.out_of_protocol()
        if refused.get("memory") is True:
            return self._memory_refusal()
        reason = refused.get("reason")
        if reason not in OfficeFileUnreadable.REASONS:
            reason = "invalid"
        text = refused.get("message")
        return OfficeFileUnreadable(text if _printable(text) else _generic(reason, self.kind),
                                    reason)

    def _memory_refusal(self) -> OfficeFileUnreadable:
        self._note("memory")
        return OfficeFileUnreadable(
            f"too large to open here (it needs more than {self.memory_mb:,} MB of memory)",
            "too_large")

    def _ended(self) -> Exception:
        """What the worker's end says, once it has ended."""
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.kill("stopped")
            self.proc.wait(timeout=10)
        code = self.proc.returncode
        if self.killed == "memory":
            return self._memory_refusal()
        if self.killed == "protocol":
            return ReaderUnavailable(_words(_OUT_OF_PROTOCOL, self.kind))
        if self.killed == "closed" or (code == IDLE_EXIT and self._idled_out()):
            return ValueError(_CLOSED)
        if self.killed == "time" or _cpu_signal(code) or self._job_time_ended():
            self._note("time")
            return OfficeFileUnreadable(
                f"too large to open here (it takes longer than {_seconds(self.timeout_s)} s "
                "to read)", "too_large")
        self._note("stopped")
        return OfficeFileUnreadable("too large to open here (the reader stopped while "
                                    "opening it)", "too_large")

    def _job_time_ended(self) -> bool:
        """Whether the job ended the worker for its CPU time: asked only when this process
        did not end it itself. The job's per-process time is the only limit of this job that
        terminates a process (past the memory limit a commit fails instead), and the job's
        count of processes its limits ended is what Windows documents for that end; the exit
        status is not, and behind a venv launcher it is the launcher's anyway. Asked under the
        lock `end` takes the handle out under, so the handle is still this worker's own."""
        with self._lock:
            if self.job is None or self.killed is not None:
                return False
            try:
                from vaf.core import win_job
                ended = win_job.limit_terminations(self.job)
            except Exception:
                return False
        return type(ended) is int and ended > 0

    def _idled_out(self) -> bool:
        """Whether the worker can have ended itself as idle: a stream worker that answered
        its open and then had no request for its whole idle timeout. Status 3 at any other
        time (on Windows also an abort or a fatal error) is a worker that stopped."""
        if not self.stream_open or self._answered_at is None:
            return False
        idle_s = max(1, int(self.timeout_s))
        return time.monotonic() - self._answered_at >= idle_s - 0.25

    def _note(self, kind: str) -> None:
        _log(f"refused ({kind}) after {time.monotonic() - self.started:.1f} s")


def _cpu_signal(code) -> bool:
    """The worker was ended by its own CPU limit or alarm."""
    if os.name != "posix" or code is None or code >= 0:
        return False
    import signal
    return -code in (signal.SIGXCPU, signal.SIGALRM)


def _send_package(worker: _Worker, package: bytes) -> None:
    """The package bytes, as one raw frame; the one place they go out."""
    write_frame(worker.proc.stdin, package)


def _header(op: str, settings: dict, package: bytes, cpu_s: float, **extra) -> dict:
    return {"op": op, "max_bytes": len(package), "memory_mb": settings["memory_mb"],
            "timeout_s": settings["timeout_s"], "cpu_s": cpu_s,
            "rlimit_data": _guard() == "rlimit", **extra}


def _start(settings: dict, cpu_s: float, kind: str = "workbook") -> _Worker:
    return _Worker(settings, cpu_s=cpu_s, kind=kind)


# ---- the ways in ----------------------------------------------------------------------------

def _package(source) -> bytes:
    """The package bytes of a request: ``source`` itself, or what the reader
    (`office_package._package_reader`) returns. Called only once the lease is held, so a
    request that waits or is refused as busy has read nothing of the file."""
    return source() if callable(source) else source


def probe_then(source, mode: str, load: Callable[[bool], object], *,
               max_unpacked_bytes: int, max_cells: int, queue_key=None):
    """``read`` and ``edit``: the worker makes the load under the limits, then ``load(vba)``
    makes it here, inside the same admission. NAMED BOUNDARY: the worker's load is capped,
    the one made here afterwards is not (it is the same load on the same bytes, so it costs
    what the worker's did, within the cap; a file that passes the cap costs that much here
    too: 60 foreign-namespace rows, 38 MB, +926 MB in this process)."""
    lease = _queue().lease(queue_key, deadline_s=WORKBOOK_WAIT_S)
    try:
        settings = _admitted(lease)
        data = _package(source)
        worker = _start(settings, settings["timeout_s"])
        try:
            answer = worker.ask(_header("probe", settings, data, settings["timeout_s"],
                                        mode=mode, max_unpacked_bytes=max_unpacked_bytes,
                                        max_cells=max_cells), data)
            if set(answer) != {"ok", "vba"} or answer["ok"] is not True \
                    or type(answer["vba"]) is not bool:
                raise worker.out_of_protocol()
        finally:
            worker.end(grace_s=2.0)
        return load(answer["vba"])
    finally:
        lease.release()


def _one_request(op: str, source, request: dict, frame_limit: int,
                 accept: Callable[[dict, "_Worker"], object], *, kind: str = "workbook",
                 queue_key=None,
                 after: Optional[Callable[["_Worker", object], object]] = None,
                 unanswered: Optional[Callable[[], None]] = None,
                 more: Optional[bytes] = None, **limits):
    """One worker for a file of ``kind``, one request of ``op`` on it, inside one admission:
    what ``accept`` makes of the answer, which it checks (raising
    ``worker.out_of_protocol()`` for anything else). ``limits`` go into the request's header
    (a workbook's ``max_unpacked_bytes`` and ``max_cells``), ``more`` is sent after the package. The worker's ``no_sheet`` answer
    raises KeyError. ``after(worker, accepted)``, when given, runs before the worker ends and
    reads what follows the answer (`raw_frame`); its result is returned instead. ``unanswered()``, when given, runs once the worker has ended
    without answering this request (killed for its time or memory, stopped, out of
    protocol); a refusal is an answer."""
    lease = _queue().lease(queue_key, deadline_s=WORKBOOK_WAIT_S)
    try:
        settings = _admitted(lease)
        data = _package(source)
        worker = _start(settings, settings["timeout_s"], kind)
        try:
            answer = worker.ask(_header(op, settings, data, settings["timeout_s"],
                                        request=request, **limits), data, frame_limit, more)
            if set(answer) == {"error", "message"} and answer["error"] == "no_sheet":
                text = answer["message"]
                raise KeyError(text if _printable(text) else "no such sheet in this workbook")
            accepted = accept(answer, worker)
            return accepted if after is None else after(worker, accepted)
        finally:
            worker.end(grace_s=2.0)
            # Any answer, a refusal included, came after the worker's own work ended (a
            # recalculation's child is waited for or ended before the worker answers).
            if worker._answered_at is None and unanswered is not None:
                unanswered()
    finally:
        lease.release()


def read_model(source, request: dict, *, max_unpacked_bytes: int, max_cells: int,
               queue_key=None) -> dict:
    """`read_workbook` in the worker: the model's dictionary as the worker answered it. An
    unknown sheet raises KeyError. The worker never names a calculation (only this process
    knows of one): a model whose ``calculation`` is not None is out of protocol."""
    def accept(answer: dict, worker: _Worker) -> dict:
        model = answer.get("model")
        if set(answer) != {"model"} or type(model) is not dict \
                or "calculation" not in model or model["calculation"] is not None:
            raise worker.out_of_protocol()
        return model

    return _one_request("model", source, request, MODEL_FRAME_MAX, accept,
                        max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells,
                        queue_key=queue_key)


def read_text(source, request: dict, *, max_unpacked_bytes: int, max_cells: int,
              queue_key=None) -> tuple:
    """`workbook_text` in the worker: ``(text, uncached)`` as it answered them. The text must
    be one string of at most the request's ``max_chars`` (200,000 at most, so one ordinary
    frame holds it); ``uncached`` a bool, True when a window it read held a formula without
    a value (what decides whether a calculated read calculates). An unknown sheet raises
    KeyError."""
    limit = int(request["max_chars"])

    def accept(answer: dict, worker: _Worker) -> tuple:
        from vaf.core.workbook_model import TEXT_FRAMING
        text = answer.get("text")
        # The worker parses hostile files: its text must have the shape the renderer makes,
        # opening with the framing line and with no line break but "\n".
        if set(answer) != {"text", "uncached"} or type(answer["uncached"]) is not bool \
                or type(text) is not str or len(text) > limit \
                or not text.startswith(TEXT_FRAMING + "\n") \
                or text.splitlines() != text.split("\n"):
            raise worker.out_of_protocol()
        return text, answer["uncached"]

    return _one_request("text", source, request, FRAME_MAX, accept,
                        max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells,
                        queue_key=queue_key)


# What an edit's answer may hold, field by field: the worker parsed a hostile file.
_EDIT_FIELDS = {"sheets", "changes", "formula_cells", "formula_count", "lost", "warnings",
                "readback", "size", "source_format", "recalc"}
_EDIT_LIST_MAX = 1_001
_EDIT_SHEETS_MAX = 4_096
_SHEET_NAME_MAX = 1_024


def _lines_ok(items, most: int = _EDIT_LIST_MAX) -> bool:
    return type(items) is list and len(items) <= most and all(_printable(i) for i in items)


def _edit_answer_ok(edited, readback_chars: int, max_out: int) -> bool:
    """The ``edited`` fields exactly as `workbook_edit._edit_local` makes them."""
    from vaf.core.workbook_edit import LOSS_CODES
    from vaf.core.workbook_model import TEXT_FRAMING
    from vaf.core.workbook_recalc import report_ok
    if type(edited) is not dict or set(edited) != _EDIT_FIELDS:
        return False
    if not report_ok(edited["recalc"]):
        return False
    sheets, readback, size = edited["sheets"], edited["readback"], edited["size"]
    lost, count = edited["lost"], edited["formula_count"]
    if not (type(sheets) is list and 0 < len(sheets) <= _EDIT_SHEETS_MAX
            and all(type(name) is str and 0 < len(name) <= _SHEET_NAME_MAX
                    for name in sheets)):
        return False
    if not (_lines_ok(edited["changes"]) and _lines_ok(edited["formula_cells"])
            and _lines_ok(edited["warnings"])):
        return False
    if not (type(lost) is list and len(lost) <= len(LOSS_CODES)
            and all(type(code) is str and code in LOSS_CODES for code in lost)):
        return False
    if edited["source_format"] not in ("xlsx", "xlsm") or type(edited["source_format"]) is not str:
        return False
    if type(count) is not int or count < 0 or type(size) is not int or not 0 < size <= max_out:
        return False
    if type(readback) is not str or len(readback) > readback_chars:
        return False
    # Empty, or the shape the text renderer makes: the framing line first, no break but "\n".
    return readback == "" or (readback.startswith(TEXT_FRAMING + "\n")
                              and readback.splitlines() == readback.split("\n"))


def edit_package(source, request: dict, *, max_unpacked_bytes: int, max_cells: int,
                 queue_key=None) -> tuple:
    """`edit_workbook` in the worker: (its checked fields, the saved bytes). The fields come
    as one frame and the workbook as one raw frame of at most ``request["max_out"]`` bytes,
    whose length must be the ``size`` the fields named; anything else ends the worker and
    raises `ReaderUnavailable`. A failed operation raises `WorkbookOperationError`."""
    from vaf.core.workbook_edit import WorkbookOperationError, _refused_cell, _refused_name
    max_out = int(request["max_out"])
    readback_chars = int(request["readback_chars"] or 0)
    count = len(request["operations"])

    def accept(answer: dict, worker: _Worker):
        if set(answer) == {"error", "index", "op", "message", "code", "cell", "name"} \
                and answer["error"] == "operation":
            index, op, text = answer["index"], answer["op"], answer["message"]
            code, cell, name = answer["code"], answer["cell"], answer["name"]
            # The refusal's code, cell and function name are checked as every field of an
            # answer is: one of the codes, an A1 cell, a function name, or out of protocol.
            if not ((index is None or (type(index) is int and 0 <= index < count))
                    and (op is None or type(op) is str) and _printable(text)
                    and type(code) is str and code in WorkbookOperationError.CODES
                    and type(cell) is str and (cell == "" or _refused_cell(cell) == cell)
                    and type(name) is str and (name == "" or _refused_name(name) == name)):
                raise worker.out_of_protocol()
            error = WorkbookOperationError(index, op, "")
            error.args = (text,)
            error.reason = text
            error.code, error.cell, error.name = code, cell, name
            raise error
        if set(answer) != {"edited"} or not _edit_answer_ok(answer["edited"], readback_chars,
                                                            max_out):
            raise worker.out_of_protocol()
        return answer["edited"]

    def after(worker: _Worker, edited: dict):
        saved = worker.raw_frame(max_out)
        if len(saved) != edited["size"]:
            raise worker.out_of_protocol()
        return edited, saved

    from vaf.core.workbook_recalc import remove_container
    return _one_request("edit", source, request, FRAME_MAX, accept,
                        max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells,
                        queue_key=queue_key, after=after,
                        unanswered=lambda: remove_container(request.get("recalc")))


def recalc_package(source, request: dict, *, max_unpacked_bytes: int, max_cells: int,
                   queue_key=None) -> tuple:
    """`recalculate_workbook` in the worker: (its checked report, the workbook with the
    values). The report comes as one frame and the workbook as one raw frame of at most
    ``request["max_out"]`` bytes, whose length must be the ``size`` the report named;
    anything else ends the worker and raises `ReaderUnavailable`."""
    from vaf.core.workbook_recalc import remove_container, report_ok
    max_out = int(request["max_out"])

    def accept(answer: dict, worker: _Worker) -> dict:
        recalc = answer.get("recalc")
        if set(answer) != {"recalc"} or type(recalc) is not dict \
                or set(recalc) != {"report", "size"} or not report_ok(recalc["report"]) \
                or type(recalc["size"]) is not int or not 0 < recalc["size"] <= max_out:
            raise worker.out_of_protocol()
        return recalc

    def after(worker: _Worker, recalc: dict):
        data = worker.raw_frame(max_out)
        if len(data) != recalc["size"]:
            raise worker.out_of_protocol()
        return recalc["report"], data

    return _one_request("recalc", source, request, FRAME_MAX, accept,
                        max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells,
                        queue_key=queue_key, after=after,
                        unanswered=lambda: remove_container(request.get("recalc")))


# A conversion's first frame holds four numbers and at most a few loss codes; no refusal is longer.
_CONVERTED_MAX = 64 * 1024
_CONVERTED_FIELDS = {"paragraphs", "tables", "slides", "losses", "size"}
# Every "<" of the HTML must open one of the tags the renderer writes, to the letter: the
# text between them is escaped, so any other one did not come from it. Linear: at each "<"
# the pattern looks at no more than the longest tag. A merged cell's spans are written as
# one colspan and one rowspan of at most five digits.
_FOREIGN_TAG = re.compile(rb"<(?!/?(?:h[1-3]|p|tr|td)>|/table>"
                          rb'|td colspan="[0-9]{1,5}" rowspan="[0-9]{1,5}">'
                          rb'|table border="1" cellpadding="4" cellspacing="0">)')


# Every answer to what a save lost: the codes of its kind, sorted, each once.
_LOSSES_OF_A_SAVE = [[code for i, code in enumerate(LOSS_CODES["word"]) if n >> i & 1]
                     for n in range(1 << len(LOSS_CODES["word"]))]


def _converted_ok(converted, kind: str, want: Optional[str], losses: bool) -> bool:
    """The ``converted`` fields exactly as `office_convert._convert_local` makes them: the
    counts of a document only for its text, no more of anything than a package may have tags,
    and the loss codes of its kind, sorted, each once, only when they were asked for."""
    if type(converted) is not dict or set(converted) != _CONVERTED_FIELDS:
        return False
    counted = () if want != "text" else (
        ("slides",) if kind == "powerpoint" else ("paragraphs", "tables"))
    for name in ("paragraphs", "tables", "slides"):
        most = OFFICE_MAX_MARKUP if name in counted else 0
        if type(converted[name]) is not int or not 0 <= converted[name] <= most:
            return False
    size, codes = converted["size"], converted["losses"]
    if type(size) is not int or not 0 <= size <= RESULT_LIMITS.get(want, 0):
        return False
    if type(codes) is not list or not all(type(code) is str for code in codes):
        return False
    known = LOSS_CODES[kind] if losses else ()
    return (codes == [UNREADABLE] and losses) or (
        codes == sorted(set(codes)) and set(codes) <= set(known))


def _result_ok(data: bytes, want: str) -> bool:
    """A conversion's raw frame has the shape its renderer makes. A model is not parsed here:
    that would rebuild in this process the memory the worker kept out of it."""
    if want == "model":
        return data.startswith(b'{"schema_version":') and data.endswith(b"}")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return want == "text" or _FOREIGN_TAG.search(data) is None


def convert_package(source, kind: str, request: dict, *, queue_key=None) -> tuple:
    """One Word or PowerPoint file converted in the worker: (its checked fields, the result's
    bytes). ``request`` holds ``want`` (``text``, ``html``, ``model`` or None), ``losses``,
    and the ``title`` and ``path`` a model names. The fields come as one frame and the result,
    when one is wanted, as one raw frame whose length must be the ``size`` they named;
    anything else ends the worker and raises `ReaderUnavailable`."""
    want = request["want"]

    def accept(answer: dict, worker: _Worker) -> dict:
        if set(answer) != {"converted"} or not _converted_ok(answer["converted"], kind, want,
                                                             request["losses"]):
            raise worker.out_of_protocol()
        return answer["converted"]

    def after(worker: _Worker, converted: dict):
        if want is None:
            return converted, b""
        data = worker.raw_frame(RESULT_LIMITS[want])
        if len(data) != converted["size"] or not _result_ok(data, want):
            raise worker.out_of_protocol()
        return converted, data

    return _one_request("convert", source, request, _CONVERTED_MAX, accept, kind=kind,
                        queue_key=queue_key, after=after)


def patch_package(source: bytes, model: bytes, *, queue_key=None) -> tuple:
    """`office_convert.save_word` in the worker: (the loss codes, the saved document's bytes,
    empty when the model changes nothing). The codes and the size come as one frame and the
    document as one raw frame of that size that begins as a package does; anything else ends the
    worker and raises `ReaderUnavailable`."""

    def accept(answer: dict, worker: _Worker) -> dict:
        patched = answer.get("patched")
        if set(answer) != {"patched"} or type(patched) is not dict \
                or set(patched) != {"losses", "size"} \
                or type(patched["size"]) is not int \
                or not 0 <= patched["size"] <= OFFICE_OPEN_MAX_BYTES \
                or patched["losses"] not in _LOSSES_OF_A_SAVE \
                or (patched["losses"] and not patched["size"]):
            raise worker.out_of_protocol()
        return patched

    def after(worker: _Worker, patched: dict):
        data = worker.raw_frame(OFFICE_OPEN_MAX_BYTES)
        if len(data) != patched["size"] or (
                data and not data.startswith(b"PK\x03\x04")):
            raise worker.out_of_protocol()
        return patched["losses"], data

    return _one_request("patch", source, {}, _CONVERTED_MAX, accept, kind="word",
                        queue_key=queue_key, after=after, more=model, model_bytes=len(model))


def open_stream(source, *, max_unpacked_bytes: int, queue_key=None) -> "WorkbookStream":
    """``stream``: a `WorkbookStream` served by a worker that holds one admission until the
    stream is closed."""
    from vaf.core.office_package import XLSX_MAX_CELLS
    lease = _queue().lease(queue_key, deadline_s=WORKBOOK_WAIT_S)
    try:
        settings = _admitted(lease)
        data = _package(source)
        cpu_s = settings["timeout_s"] * STREAM_CPU_FACTOR
        worker = _start(settings, cpu_s)
    except BaseException:
        lease.release()
        raise
    worker.on_exit(lease.release)
    try:
        answer = worker.ask(_header("stream", settings, data, cpu_s,
                                    max_unpacked_bytes=max_unpacked_bytes,
                                    max_cells=XLSX_MAX_CELLS), data)
        names = answer.get("sheets")
        if set(answer) != {"sheets", "meta"} or type(names) is not list \
                or not all(type(name) is str for name in names) \
                or not _meta_ok(answer["meta"], len(names)):
            raise worker.out_of_protocol()
    except BaseException:
        worker.end()
        lease.release()
        raise
    worker.stream_open = True
    return WorkbookStream(worker, lease, names, answer["meta"])


def _meta_ok(meta, count: int) -> bool:
    """The stream's sheet kinds, states and active index, exactly as `_sheet_meta` makes
    them."""
    from vaf.core.office_package import _SHEET_KINDS, _SHEET_STATES
    if type(meta) is not dict or set(meta) != {"kinds", "states", "active"}:
        return False
    kinds, states, active = meta["kinds"], meta["states"], meta["active"]
    return (type(kinds) is list and type(states) is list and len(kinds) == len(states) == count
            and all(type(k) is str and k in _SHEET_KINDS for k in kinds)
            and all(type(v) is str and v in _SHEET_STATES for v in states)
            and type(active) is int and (0 <= active < count or active == count == 0))


# ---- the streamed workbook -------------------------------------------------------------------

def _close_stream(worker: _Worker, lease) -> None:
    try:
        if worker.proc.poll() is None:
            try:
                write_frame(worker.proc.stdin, {"op": "close"})
            except (OSError, ValueError):
                pass
            with worker._lock:
                if worker.killed is None:
                    worker.killed = "closed"
        worker.end("closed", grace_s=1.0)
    finally:
        lease.release()


class WorkbookStream:
    """A workbook opened with ``mode="stream"``: its cached values, read row by row by an
    isolated worker process. It offers what openpyxl's read-only workbook offers the
    callers that page through a sheet: ``sheetnames``, ``wb[name]`` (``KeyError`` for an
    unknown name) giving a sheet with ``title``, ``max_row``, ``max_column`` and
    ``iter_rows(min_row=None, max_row=None, min_col=None, max_col=None, values_only=True)``,
    and ``close()``. Rows are tuples of the values openpyxl gives, of the same types. Use it
    in a ``with`` block or call ``close()``. ``sheet_meta`` is each sheet's kind
    (``worksheet``, ``chartsheet``) and state in workbook order and the active sheet's
    index, read at the open (``{"kinds": [...], "states": [...], "active": n}``); a
    chartsheet's ``max_row`` and ``max_column`` are None. Until it is closed it holds one admission of the
    ``workbook`` queue and its worker. A worker that waited a whole timeout for a request
    ends itself; a later call then raises ``ValueError("the streamed workbook was closed")``.
    A failure while reading is an `OfficeFileUnreadable`, as at the open."""

    def __init__(self, worker: _Worker, lease, sheetnames, meta: Optional[dict] = None):
        self._worker = worker
        self._lock = threading.Lock()
        self.sheetnames = list(sheetnames)
        # Each sheet's kind and state and the active sheet, read at the open.
        self.sheet_meta = meta or {"kinds": ["worksheet"] * len(self.sheetnames),
                                   "states": ["visible"] * len(self.sheetnames), "active": 0}
        self._sheets: dict = {}
        self._closer = weakref.finalize(self, _close_stream, worker, lease)

    @property
    def closed(self) -> bool:
        return not self._closer.alive

    def close(self) -> None:
        self._closer()

    def __enter__(self) -> "WorkbookStream":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __getitem__(self, name) -> "_StreamSheet":
        if name not in self.sheetnames:
            raise KeyError(f"Worksheet {name} does not exist.")
        if name not in self._sheets:
            self._sheets[name] = _StreamSheet(self, name)
        return self._sheets[name]

    def _ask(self, request: dict) -> dict:
        with self._lock:
            if self.closed:
                raise ValueError(_CLOSED)
            try:
                return self._worker.ask(request)
            except ValueError as e:
                if str(e) == _CLOSED:
                    self.close()
                raise
            except BaseException:
                self.close()
                raise

    def _rows(self, title, min_row, max_row, min_col, max_col):
        request = {"op": "rows", "sheet": title, "first": True, "min_row": min_row,
                   "max_row": max_row, "min_col": min_col, "max_col": max_col}
        while True:
            answer = self._ask(request)
            rows, more = answer.get("rows"), answer.get("more")
            # At most one batch's rows: 16 MiB of "[]" would otherwise parse into millions
            # of empty rows here (measured: +443 MB from a hostile frame).
            if set(answer) != {"rows", "more"} or type(rows) is not list \
                    or len(rows) > ROWS_PER_FRAME or type(more) is not bool \
                    or not all(type(row) is list for row in rows):
                raise self._broken()
            try:
                batch = [tuple(decode_value(value) for value in row) for row in rows]
            except ProtocolError:
                raise self._broken() from None
            yield from batch
            if not more:
                return
            request = {"op": "rows", "first": False}

    def _broken(self) -> RuntimeError:
        error = self._worker.out_of_protocol()
        self.close()
        return error


def _bound(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("a row or column bound is an integer or None")
    return int(value)


class _StreamSheet:
    """One sheet of a `WorkbookStream`."""

    def __init__(self, stream: WorkbookStream, title: str):
        self._stream = stream
        self.title = title
        self._dims = None

    def _dimensions(self):
        if self._stream.closed:
            raise ValueError(_CLOSED)
        if self._dims is None:
            answer = self._stream._ask({"op": "dims", "sheet": self.title})
            dims = answer.get("dims")
            if set(answer) != {"dims"} or type(dims) is not list or len(dims) != 2 \
                    or not all(value is None or type(value) is int for value in dims):
                raise self._stream._broken()
            self._dims = tuple(dims)
        return self._dims

    @property
    def max_row(self):
        return self._dimensions()[0]

    @property
    def max_column(self):
        return self._dimensions()[1]

    def iter_rows(self, min_row=None, max_row=None, min_col=None, max_col=None,
                  values_only=True):
        if not values_only:
            raise ValueError("a streamed workbook gives values only")
        return self._stream._rows(self.title, _bound(min_row), _bound(max_row),
                                  _bound(min_col), _bound(max_col))
