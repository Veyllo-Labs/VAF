# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The reader process: one Excel, Word or PowerPoint file, read under a hard memory and time
limit, in a process of its own (started and watched by vaf/core/workbook_pool.py, for the one
kind of file `main` is called with).

Why a process: a cost estimate in front of openpyxl was beaten by crafted files in every
review round, up to 3,827 MB from a 47.7 MB file, and only a process boundary bounds the
classes nobody has found yet. If a file explodes here, only this process dies, the file is
refused, and the VAF server keeps running.

What runs here, in order, before the first byte of the file is read:

0. Before anything else, on POSIX: ``RLIMIT_CORE`` 0, so a worker ended by its CPU limit or
   an abort leaves no core file of the workbook (a piped ``core_pattern`` handler that
   ignores the limit is the host's own boundary). Windows has no such limit to set: the job
   ends a crashing worker without an error-report dialog, and whether Windows Error
   Reporting keeps a dump is the host's local-dump setting.
1. The real standard output moves to a private file descriptor and descriptor 1 points at
   standard error (the null device), so a stray print cannot corrupt the protocol.
2. The reader's modules are imported, and the handshake goes out: which ``office_package``
   and which openpyxl this process loaded, openpyxl's parser flags, its memory in use and
   its process id. The parent refuses a process that loaded other code before it sends
   anything of the file. Only the modules of the one kind are imported, so a Word file is
   read without openpyxl installed.
3. The request header arrives, and the limits are set on this process: on Linux
   ``RLIMIT_DATA`` at the data size in use now plus the cap (data grows with the resident
   size, 1.04 to 1.1 times; ``RLIMIT_AS`` would not do, virtual size grows 1.3 times as fast
   and starts 200 MB above it), ``oom_score_adj`` 1000 so the host's OOM killer takes a
   worker before the server, ``RLIMIT_CPU`` and an alarm a little past the parent's own
   deadline. Elsewhere the parent's watchdog and, on Windows, the job object hold the line.
4. The package bytes arrive, never a path.

Then one operation: ``probe`` (the pre-filter and the load a ``read`` or ``edit`` caller is
about to make, answered with whether the package holds a macro part), ``model``
(`read_workbook`, answered as its JSON), ``text`` (`workbook_text`, answered as its text),
``edit`` (`edit_workbook`: the ``edit`` load, the operations, the save, the recalculation
and the readback, answered as its fields and then the saved workbook as one raw frame, or as
the failed operation), ``recalc`` (`recalculate_workbook`, answered as its report and then
the workbook with the values as one raw frame), or ``stream`` (the read-only workbook, kept
open to
answer requests for dimensions and batches of rows until it is closed or a request does not
come within the timeout). A process started for a Word or PowerPoint file has ``convert``
(`office_convert`: the counts and loss codes as its answer, then the text, HTML or model as one
raw frame) and, for Word, ``patch`` (the edited model as a second raw frame after the package;
the loss codes as its answer, then the saved document as one raw frame). One load per process:
a process never serves a second file.

A failure is classified by its cause (`out_of_memory`): ``MemoryError``, an lxml error of
code 2 (libxml2's out-of-memory, which lxml reports as "unknown error", not as
``MemoryError``) and expat's out-of-memory (code 1) anywhere in the cause chain are the
memory refusal; every other failure keeps the pre-filter's own words.

The protocol, both ways: a frame is a 4-byte big-endian length and that many bytes of JSON
(the package itself is one raw frame). Cell values cross in a tagged codec (`encode_value`,
`decode_value`): ``None``, booleans, integers, floats (NaN and infinities included) and
strings as JSON, ``datetime``, ``date`` and ``time`` as ``{"$dt"|"$d"|"$t": isoformat}`` and
``timedelta`` as ``{"$td": [days, seconds, microseconds]}``, so the parent rebuilds the exact
value and type; a string never becomes a tagged object, whatever it looks like.

Imports at module level are the standard library only; the reader's modules are imported in
`main`. The process imports, of VAF, exactly this module, ``office_package`` and, for a
workbook, ``workbook_model``, ``workbook_edit``, ``workbook_recalc``, ``excel_numfmt`` and
``docx_native_model``; for a document ``office_convert`` and, for Word, ``docx_import``,
``docx_export`` and ``docx_native_model``: no config, no log helper, nothing that reads the home folder.

A recalculation starts LibreOffice (or the docker client that runs it) as this process's
child: in its process group on POSIX and in its job on Windows, so whatever ends the worker
ends the child. A child this process ended itself can leave a grandchild in the group
(``soffice.bin`` under its launcher); the worker then ends its whole group once it has
answered.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
from typing import Optional
from xml.etree.ElementTree import ParseError
from xml.parsers.expat import ExpatError

__all__ = ["FRAME_MAX", "IDLE_EXIT", "MODEL_FRAME_MAX", "ProtocolError", "ReaderGone",
           "allowlist_env", "decode_value", "encode_value", "out_of_memory", "parse_message",
           "read_frame", "write_frame"]

# What one frame may hold: rows, a handshake, a refusal; a model gets more (the window cap,
# 50,000 cells, measured 8.4 MB of JSON).
FRAME_MAX = 16 * 1024 * 1024
MODEL_FRAME_MAX = 64 * 1024 * 1024
# A batch of rows ends at this many rows or once its JSON passes half a frame.
ROWS_PER_FRAME = 1_000
_ROWS_BYTES = FRAME_MAX // 2
# The exit status of a stream worker that waited a whole timeout for a request.
IDLE_EXIT = 3
# libxml2's XML_ERR_NO_MEMORY, as lxml reports it; expat's XML_ERROR_NO_MEMORY.
_LXML_NO_MEMORY = 2
_EXPAT_NO_MEMORY = 1
_TAGS = {"$dt": _dt.datetime.fromisoformat, "$d": _dt.date.fromisoformat,
         "$t": _dt.time.fromisoformat}


class ProtocolError(RuntimeError):
    """A frame that is not one: too long, cut short, not JSON, not an object."""


class ReaderGone(ProtocolError):
    """The stream ended: the reader process exited or was ended."""


# What a process that parses hostile bytes inherits of its parent's environment.
_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP")


def neutral_temp() -> Optional[str]:
    """A folder whose path names no account, for the worker's own folder and LibreOffice's
    scratch in it: LibreOffice opens the workbook copy there, its profile and its temporary
    files are there, and ``CELL("filename")`` would show that path. On POSIX ``/tmp``, else
    ``/var/tmp``: a real directory owned by root or this account that this account can
    write, in which others cannot remove what is not theirs (sticky) or cannot write at all
    (neither its group nor anyone else); the folder made in it is owner-only (``mkdtemp``).
    None when there is none, and on Windows: the private temporary folder
    lies under the account's profile (``C:\\Users\\<name>\\AppData\\Local\\Temp``), and
    the folders without a name in their path either let every user create files in a
    folder made there (``C:\\Windows\\Temp``) or read them (``C:\\ProgramData``) by their
    default access lists. NAMED BOUNDARY: there the path keeps the account name, and the
    host lane refuses a workbook with a formula or defined name that contains the letters
    ``cell`` or ``info`` (`prepare`)."""
    if os.name != "posix":
        return None
    import stat
    for base in ("/tmp", "/var/tmp"):
        try:
            found = os.stat(base)
        except OSError:
            continue
        mode = found.st_mode
        if not stat.S_ISDIR(mode) or found.st_uid not in (0, os.getuid()):
            continue
        # Without the sticky bit, whoever may write the folder may rename what we make in it.
        if not mode & stat.S_ISVTX and mode & (stat.S_IWGRP | stat.S_IWOTH):
            continue
        if os.access(base, os.W_OK | os.X_OK):
            return base
    return None


def allowlist_env() -> dict:
    """This environment's allowlist, no secret: what a process that parses hostile bytes
    inherits (the worker, and the LibreOffice a recalculation or the document preview
    starts). Windows needs SystemRoot (the CryptoAPI and Winsock), SystemDrive, WINDIR and
    PATHEXT to start an interpreter at all. Here, in a standard-library module, because the
    worker itself starts LibreOffice with it."""
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    for keep in ("SYSTEMROOT", "SystemRoot", "SYSTEMDRIVE", "SystemDrive", "WINDIR",
                 "PATHEXT"):
        if keep in os.environ:
            env[keep] = os.environ[keep]
    return env


# ---- the codec -----------------------------------------------------------------------------

def encode_value(value):
    """A cell value as JSON: scalars as they are, times tagged (see the module docstring)."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, _dt.datetime):
        return {"$dt": value.isoformat()}
    if isinstance(value, _dt.date):
        return {"$d": value.isoformat()}
    if isinstance(value, _dt.time):
        return {"$t": value.isoformat()}
    if isinstance(value, _dt.timedelta):
        return {"$td": [value.days, value.seconds, value.microseconds]}
    return str(value)


def decode_value(value):
    """The value `encode_value` made of it; ProtocolError for anything else."""
    if value is None or type(value) in (bool, int, float, str):
        return value
    if type(value) is dict and len(value) == 1:
        ((tag, inner),) = value.items()
        try:
            if tag in _TAGS and type(inner) is str:
                return _TAGS[tag](inner)
            if (tag == "$td" and type(inner) is list and len(inner) == 3
                    and all(type(part) is int for part in inner)):
                return _dt.timedelta(days=inner[0], seconds=inner[1], microseconds=inner[2])
        except (ValueError, OverflowError):
            pass
    raise ProtocolError("a value of no known shape")


# ---- frames --------------------------------------------------------------------------------

def write_frame(fh, payload) -> None:
    """One frame: a message (a dict, as JSON), raw bytes, or a list of raw bytes, written one
    after the other as one frame so that they need not be joined first."""
    if isinstance(payload, list):
        fh.write(sum(map(len, payload)).to_bytes(4, "big"))
        for piece in payload:
            fh.write(piece)
        fh.flush()
        return
    if isinstance(payload, (bytes, bytearray, memoryview)):
        data = bytes(payload)
    else:
        data = json.dumps(payload, ensure_ascii=True, allow_nan=True,
                          separators=(",", ":")).encode("ascii")
    fh.write(len(data).to_bytes(4, "big"))
    fh.write(data)
    fh.flush()


def _read_exact(fh, count: int) -> bytes:
    chunks = []
    left = count
    while left:
        chunk = fh.read(left)
        if not chunk:
            raise ReaderGone("the reader's output ended")
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def read_frame(fh, limit: int) -> bytes:
    """The bytes of the next frame; a length over ``limit`` is refused before any of the
    frame is read."""
    count = int.from_bytes(_read_exact(fh, 4), "big")
    if count > limit:
        raise ProtocolError("a frame over its bound")
    return _read_exact(fh, count)


def parse_message(data: bytes) -> dict:
    """A frame's JSON object; ProtocolError for anything else, a nesting too deep for the
    parser included."""
    try:
        message = json.loads(data)
    except (ValueError, RecursionError):
        raise ProtocolError("a frame that is not JSON") from None
    if type(message) is not dict:
        raise ProtocolError("a frame that is not an object")
    return message


# ---- what a failure was --------------------------------------------------------------------

# A C extension that fails an allocation without raising MemoryError leaves this behind
# (measured under the data limit: 5 of 24 deep-nesting loads in edit mode).
_UNSET_ERROR = "without exception set"
# Set once the data limit is in place: only then is that SystemError read as memory.
_LIMITED = [False]


def out_of_memory(exc, limited: Optional[bool] = None) -> bool:
    """True when the failure was memory: ``MemoryError``, lxml's code 2, or expat's code 1,
    anywhere in the chain of causes and contexts; under a data limit (``limited``, by
    default whether this worker set one) also a ``SystemError`` "error return without
    exception set", which is how an extension reports an allocation it could not make."""
    if limited is None:
        limited = _LIMITED[0]
    seen: set = set()
    pending = [exc]
    while pending:
        error = pending.pop()
        if error is None or id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(error, MemoryError):
            return True
        if limited and isinstance(error, SystemError) and _UNSET_ERROR in str(error):
            return True
        code = getattr(error, "code", None)
        if type(code) is int:
            module = type(error).__module__ or ""
            if module.split(".")[0] == "lxml" and code == _LXML_NO_MEMORY:
                return True
            if isinstance(error, (ExpatError, ParseError)) and code == _EXPAT_NO_MEMORY:
                return True
        pending.extend((error.__cause__, error.__context__))
    return False


# The memory refusal, encoded before any byte of the file is read: once memory has run out,
# building even this small answer can fail again.
_MEMORY_REFUSAL = json.dumps({"refused": {"reason": "too_large", "memory": True,
                                          "message": ""}}).encode("ascii")


def _let_go(exc) -> None:
    """Drop the locals of every frame the failure went through, the workbook among them, so
    the answer can be built in the memory that frees."""
    seen: set = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        tb = exc.__traceback__
        while tb is not None:
            try:
                tb.tb_frame.clear()
            except RuntimeError:
                # A frame still running (the one that caught the failure) keeps its locals.
                pass
            tb = tb.tb_next
        exc = exc.__cause__ or exc.__context__


def _refusal(exc, label: str = "Excel") -> dict:
    from vaf.core.office_package import OfficeFileUnreadable
    if out_of_memory(exc):
        return {"refused": {"reason": "too_large", "memory": True, "message": ""}}
    if isinstance(exc, OfficeFileUnreadable):
        return {"refused": {"reason": exc.reason, "memory": False, "message": str(exc)}}
    return {"refused": {"reason": "invalid", "memory": False,
                        "message": f"not a valid {label} file"}}


# ---- the process ---------------------------------------------------------------------------

def _data_kb():
    """VmData of this process in KB on Linux, None elsewhere."""
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("VmData:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def _limit_self(header: dict) -> None:
    if os.name != "posix":
        return
    import resource
    import signal
    cpu = max(1, int(header["cpu_s"]))
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 2))
    except (ValueError, OSError):
        pass
    if header.get("rlimit_data"):
        used = _data_kb()
        if used is not None:
            cap = (used + int(header["memory_mb"]) * 1024) * 1024
            try:
                resource.setrlimit(resource.RLIMIT_DATA, (cap, cap))
                _LIMITED[0] = True
            except (ValueError, OSError):
                pass
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/oom_score_adj", "w", encoding="ascii") as adj:
                adj.write("1000")
        except OSError:
            pass
    signal.signal(signal.SIGALRM, signal.SIG_DFL)


class _Clock:
    """The worker's own end: a request runs at most a little past the parent's deadline,
    and a stream worker waits at most one timeout for the next request."""

    def __init__(self, timeout_s: float):
        self.timeout = max(1, int(timeout_s))
        self._idle_since = None
        if os.name != "posix":
            import threading
            import time
            self._time = time
            self._lock = threading.Lock()
            threading.Thread(target=self._idle_watch, daemon=True).start()

    def busy(self) -> None:
        import time
        # When this request began: a recalculation inside it gets what is left of it.
        self.started = time.monotonic()
        if os.name == "posix":
            import signal
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.alarm(self.timeout + 5)
        else:
            with self._lock:
                self._idle_since = None

    def idle(self) -> None:
        if os.name == "posix":
            import signal
            signal.signal(signal.SIGALRM, lambda *_args: os._exit(IDLE_EXIT))
            signal.alarm(self.timeout)
        else:
            with self._lock:
                self._idle_since = self._time.monotonic()

    def _idle_watch(self) -> None:
        while True:
            self._time.sleep(0.5)
            # Decided and done under the lock: a request that arrived meanwhile has cleared
            # the idle mark (busy), and is never ended for the wait before it.
            with self._lock:
                since = self._idle_since
                if since is not None and self._time.monotonic() - since > self.timeout:
                    os._exit(IDLE_EXIT)


def _binary(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(fd, os.O_BINARY)


def _no_core_dumps() -> None:
    """``RLIMIT_CORE`` 0: a worker ended by its CPU limit (SIGXCPU) or an abort would leave a
    core holding the package bytes and everything parsed from them, outside every store VAF
    keeps. The limit stops the kernel's own core file and is honoured by systemd-coredump; a
    ``core_pattern`` that pipes to a handler which ignores it can still receive a dump (a
    named boundary). ``PR_SET_DUMPABLE`` is not used: it makes /proc/<pid> root's and blinds
    the parent's watchdog."""
    if os.name != "posix":
        return
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, ValueError, OSError):
        pass


def _import_reader(kind: str) -> tuple:
    """The modules that read a file of ``kind``: what the handshake says of them, and the name
    a refusal calls such a file by."""
    from vaf.core import office_package
    if kind != "workbook":
        from vaf.core import office_convert
        library = office_convert.import_library(kind)
        if kind == "word":
            from vaf.core import docx_export, docx_import  # noqa: F401
        return {"vaf_file": office_package.__file__, "library_file": library.__file__,
                "library_version": library.__version__}, office_convert.KINDS[kind][0]
    from vaf.core import workbook_edit, workbook_model  # noqa: F401
    import openpyxl
    import openpyxl.xml
    return {"vaf_file": office_package.__file__,
            "openpyxl_version": openpyxl.__version__,
            "openpyxl_file": openpyxl.__file__,
            "lxml": bool(openpyxl.xml.LXML),
            "defusedxml": bool(openpyxl.xml.DEFUSEDXML)}, "Excel"


def main(kind: str = "workbook") -> None:
    """The worker's entry point, run by the boot code `workbook_pool` starts."""
    _no_core_dumps()
    out_fd = os.dup(1)
    os.dup2(2, 1)
    _binary(out_fd)
    _binary(0)
    out = os.fdopen(out_fd, "wb")
    inp = sys.stdin.buffer
    try:
        reader, label = _import_reader(kind)
    except BaseException:
        os._exit(2)
    write_frame(out, {"ready": {
        **reader,
        "usage": _data_kb(),
        "pid": os.getpid(),
        "isolated": bool(sys.flags.isolated),
        "modules": sorted(name for name in sys.modules
                          if name == "vaf" or name.startswith("vaf.")),
    }})
    try:
        header = parse_message(read_frame(inp, FRAME_MAX))
        _limit_self(header)
        clock = _Clock(header["timeout_s"])
        clock.busy()
        data = read_frame(inp, int(header["max_bytes"]))
    except BaseException:
        os._exit(2)
    held = None
    try:
        if kind == "workbook":
            answer = _run(header, data, out, inp, clock)
        else:
            # Handed over in a list, so that the conversion lets go of the package as soon as
            # the library has read it.
            held, data = [data], None
            answer = _convert(kind, header, held, out, inp)
    except BaseException as e:
        # Memory, unless the failure can still be told apart: running out again while
        # letting go of the workbook or classifying is that answer.
        answer = _MEMORY_REFUSAL
        try:
            data = held = None
            _let_go(e)
            answer = _refusal(e, label)
        except BaseException:
            pass
        del e
    try:
        write_frame(out, answer)
    except BaseException:
        try:
            write_frame(out, _MEMORY_REFUSAL)
        except BaseException:
            pass
    _end_group()
    os._exit(0)


def _end_group() -> None:
    """After the answer: when a recalculation's child was ended here, whatever it left in
    this process group goes with the worker (POSIX; on Windows the job holds the tree)."""
    recalc = sys.modules.get("vaf.core.workbook_recalc")
    if os.name != "posix" or recalc is None or not recalc._LEFT_RUNNING[0]:
        return
    import signal
    try:
        os.killpg(0, signal.SIGKILL)
    except OSError:
        pass


def _convert(kind: str, header: dict, held: list, out, inp):
    if header["op"] == "patch" and kind == "word":
        from vaf.core.office_convert import _save_word_local
        losses, saved = _save_word_local(held, [read_frame(inp, int(header["model_bytes"]))])
        write_frame(out, {"patched": {"losses": losses, "size": len(saved)}})
        return saved
    if header["op"] != "convert":
        raise ValueError("an unknown request")
    from vaf.core.office_convert import _convert_local
    converted, pieces = _convert_local(held, kind, header["request"], in_worker=True)
    if header["request"]["want"] is None:
        return {"converted": converted}
    # The fields first, then the result as one raw frame (written by main).
    write_frame(out, {"converted": converted})
    return pieces


def _run(header: dict, data: bytes, out, inp, clock) -> dict:
    from vaf.core import office_package
    from vaf.core.office_package import _checked_package, _import_openpyxl, _load_workbook
    op = header["op"]
    unpacked, cells = int(header["max_unpacked_bytes"]), int(header["max_cells"])
    if op == "probe":
        names = _checked_package(data, header["mode"], unpacked, cells)
        _load_workbook(_import_openpyxl(), data, header["mode"], names)
        return {"ok": True, "vba": "xl/vbaProject.bin" in names}
    if op == "model":
        from vaf.core.workbook_model import _read_workbook_local
        try:
            model = _read_workbook_local(data, header["request"], unpacked, cells)
        except KeyError as e:
            return {"error": "no_sheet", "message": str(e.args[0]) if e.args else ""}
        # Encoded once, here, where a failure is still a refusal.
        encoded = json.dumps({"model": model.to_dict()}, ensure_ascii=True, allow_nan=True,
                             separators=(",", ":")).encode("ascii")
        if len(encoded) > MODEL_FRAME_MAX:
            raise office_package.OfficeFileUnreadable(
                f"too large to open here (its model is over {MODEL_FRAME_MAX >> 20} MB)",
                "too_large")
        return encoded
    deadline = clock.started + float(header["timeout_s"])
    if op == "edit":
        from vaf.core.workbook_edit import WorkbookOperationError, _edit_local
        try:
            answer, saved = _edit_local(data, header["request"], unpacked, cells,
                                        deadline=deadline, in_worker=True)
        except WorkbookOperationError as e:
            return {"error": "operation", "index": e.index, "op": e.op,
                    "message": str(e)[:300], "code": e.code, "cell": e.cell, "name": e.name}
        del data
        # The fields first, then the workbook itself as one raw frame (written by main).
        write_frame(out, {"edited": answer})
        return saved
    if op == "recalc":
        from vaf.core.workbook_recalc import _recalc_op
        answer, result = _recalc_op(data, header["request"], unpacked, cells,
                                    deadline=deadline, in_worker=True)
        del data
        # The report first, then the workbook with the values as one raw frame.
        write_frame(out, {"recalc": answer})
        return result
    if op == "text":
        from vaf.core.workbook_model import _workbook_text_answer
        try:
            text, uncached = _workbook_text_answer(data, header["request"], unpacked, cells)
            return {"text": text, "uncached": uncached}
        except KeyError as e:
            return {"error": "no_sheet", "message": str(e.args[0]) if e.args else ""}
    names = _checked_package(data, "stream", unpacked, cells)
    workbook = _load_workbook(_import_openpyxl(), data, "stream", names)
    del data
    write_frame(out, {"sheets": list(workbook.sheetnames),
                      "meta": office_package._sheet_meta(workbook)})
    _serve(workbook, out, inp, clock)
    return {"closed": True}


def _serve(workbook, out, inp, clock) -> None:
    rows = None
    # A row read but not yet sent: it would have made its batch too large.
    pending = None
    while True:
        clock.idle()
        try:
            request = parse_message(read_frame(inp, FRAME_MAX))
        except ProtocolError:
            os._exit(0)
        clock.busy()
        op = request.get("op")
        if op == "close":
            return
        if op == "dims":
            sheet = workbook[request["sheet"]]
            # A chartsheet has no size: None, rather than ending the stream.
            write_frame(out, {"dims": [getattr(sheet, "max_row", None),
                                       getattr(sheet, "max_column", None)]})
            continue
        if op != "rows":
            raise ValueError("an unknown request")
        if request.get("first"):
            sheet = workbook[request["sheet"]]
            rows = sheet.iter_rows(min_row=request["min_row"], max_row=request["max_row"],
                                   min_col=request["min_col"], max_col=request["max_col"],
                                   values_only=True)
            pending = None
        batch, size, more = [], 0, False
        while rows is not None:
            if pending is None:
                row = next(rows, None)
                if row is None:
                    rows = None
                    break
                encoded = [encode_value(value) for value in row]
                pending = (encoded, len(json.dumps(encoded, ensure_ascii=True,
                                                   allow_nan=True)) + 1)
            encoded, length = pending
            if length > FRAME_MAX - 1024:
                from vaf.core.office_package import OfficeFileUnreadable
                raise OfficeFileUnreadable(
                    f"too large to open here (one row holds over {FRAME_MAX >> 20} MB)",
                    "too_large")
            if batch and (len(batch) >= ROWS_PER_FRAME or size + length > _ROWS_BYTES):
                more = True
                break
            batch.append(encoded)
            size += length
            pending = None
        write_frame(out, {"rows": batch, "more": more})
