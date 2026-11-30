# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Recalculating a workbook's formulas after a save: LibreOffice computes, VAF writes only the
values into its own file.

Every openpyxl save writes each formula with an empty value and sets ``fullCalcOnLoad="1"``
(measured: ``<v>5</v>`` becomes empty), so every reader that does not calculate (the
viewer, `workbook_text`, a phone's preview) shows formula cells empty until Excel or
LibreOffice opens the file. `recalculate_workbook` and the pass `edit_workbook` runs after
its save fill those values:

1. The worksheet parts the workbook's relationships name are scanned with expat (never a
   regular expression): a formula cell is a ``c`` element whose ``f`` has text, or a
   shared-formula follower whose group's first cell has; one whose ``v`` is empty,
   ``<v/>`` or missing wants a value, one with a value keeps it.
2. A formula that refers to another workbook, a pivot table (``GETPIVOTDATA``), reads the
   machine it runs on (``CELL``, ``INFO``), or would fetch or run something
   (`workbook_edit.REFUSED_FUNCTIONS`) is not calculated here: it is removed from the copy
   LibreOffice gets (the person's file keeps it), and so is a defined name holding one and
   a cell with a second ``f`` (this scan judges the first, LibreOffice computes the last).
   Every formula that may depend on one gets no value either: its references are read
   with the tokenizer, and one it cannot pin to cells (a name, ``INDIRECT``, ``OFFSET``, a
   3D or structured reference, an unknown sheet, a call of a removed name) counts as
   dependent; a removed array formula leaves its whole range empty.
3. LibreOffice gets a copy built from the plan through a fixed graph of roles
   (`calculator_copy`), never from member names or a relationship's claimed type alone:
   the root reaches the workbook and its properties, the workbook exactly the worksheets
   the scan judged (and styles, shared strings and theme under ids nothing else names), a
   worksheet its tables, and nothing reaches further. Every relationships part sent is
   rewritten to hold only that, a worksheet keeps only the elements its values need
   (`_SHEET_CHILDREN`), a table loses its column formulas, and a relationships part with
   one Id twice is refused. Macros, embeddings, controls, media, drawings, charts,
   comments, external links, pivot parts and custom XML never reach it, whatever their
   names, and the only formulas that do are the cells' and the defined names'. Measured:
   every formula cell of a rich fixture computes as LibreOffice computes the whole file.
4. ``soffice --headless --convert-to xlsx`` runs in a throwaway container of the document
   service's image (``RECALC_IMAGE``, no network, its own memory cap, read-only, every
   capability dropped) or, without Docker, as a LibreOffice installed on this computer
   (`run_soffice`): a local process under the worker's limits with a fresh profile and
   its temporary files in a private folder, but with this account's file and network
   access. LibreOffice's own file is read for values and thrown away: it rewrites styles,
   row heights, number formats and formula text (``FALSE`` becomes ``FALSE()``, ``#REF!``
   becomes ``#ref!``), measured, so it never reaches the person.
5. The values are written into the bytes VAF saved: each wanted cell gets its ``v`` and
   ``t``, every other byte of the part and every other zip member (with its own
   compression) is copied as it was. ``fullCalcOnLoad`` stays, so Excel and LibreOffice
   still recalculate on opening and show their own result.

The body runs in the workbook worker (vaf/core/workbook_worker.py), inside the request that
saved the file: the child is the worker's child, in its process group on POSIX and in its
job on Windows, so the worker's kill ends it. With ``workbook_workers`` 0 it runs in this
process, the child in a session of its own. At most `RECALC_CHILDREN` recalculations run at
once per process (`recalc_slot`): the workbook admission counts the worker, not its child.

LibreOffice is not Excel. Measured differences: an xlsx ``#REF!`` operand reads as a name
there (``=#REF!+1`` gives ``#NAME?``; corrected here to ``#REF!`` when the formula holds
one), ``SQRT(-1)`` gives ``#VALUE!`` where Excel gives ``#NUM!``, a circular pair gives
``#VALUE!`` where Excel gives 0 with a warning, an occupied spill area gives the first value
where Excel gives ``#SPILL!``, and spilled cells past the anchor get no value. No fetch
happened in any lane (``WEBSERVICE``, ``IMAGE``, ``HYPERLINK`` to a local server, an
external reference to an existing file), with a fresh profile and with link updates forced
to "always".

Imports at module level are the standard library and ``office_package``; openpyxl, the
formula tokenizer, the config and the docker calls are imported when they are used, so the
worker loads no config.
"""
from __future__ import annotations

import contextlib
import io
import math
import os
import posixpath
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Optional
from xml.parsers import expat

from vaf.core.office_package import (OFFICE_OPEN_MAX_BYTES, XLSX_MAX_CELLS,
                                     XLSX_MAX_UNPACKED_BYTES, OfficeFileUnreadable,
                                     _check_unpacked, _checked_package, _import_openpyxl,
                                     _load_workbook, _not_utf8, _package_reader)

__all__ = ["DEFAULT_RECALC", "ERROR_CODES", "FormulaError", "RECALC_IMAGE",
           "RECALC_REASON_CODES", "REASONS", "WorkbookRecalc", "find_recalculator",
           "find_soffice", "recalculate_workbook", "run_soffice"]

# The document service's image (docker-compose.memory.yml, gotenberg): it carries
# LibreOffice. A guard test pins the two names together.
RECALC_IMAGE = "gotenberg/gotenberg:8"
# The setting's default, here as well as in Config.DEFAULTS for an embedder without a
# config file; a guard test pins the two copies together.
DEFAULT_RECALC = "auto"
RECALC_MODES = ("auto", "container", "host", "off")
# One recalculation's child at most this long; the request keeps RECALC_RESERVE_S, plus
# RESERVE_PER_FORMULA_S for every formula that wants a value, for reading the values,
# writing them in and the readback, and no child starts with less than RECALC_MIN_S.
# Measured: 0.99 s (29 formulas), 2.26 s (10,001 SUMs) and 2.74 s (120,001 formulas) in
# the container; reading and writing in 120,000 values 5.7 s at nice 19 on four cores,
# about 48 microseconds a formula, so 60 leaves room.
RECALC_MAX_S = 30
RECALC_RESERVE_S = 10
RESERVE_PER_FORMULA_S = 60e-6
RECALC_MIN_S = 3
# Recalculation children side by side in one process, and how long a request waits for a
# turn before it saves without the pass ("busy"): each child is a container of up to the
# worker's memory cap and one CPU, or a local LibreOffice of up to 457 MB measured, which
# the workbook admission (it counts the worker) does not reserve.
RECALC_CHILDREN = 2
RECALC_WAIT_S = 10
# How long a found (or missing) calculator is remembered in this process.
DISCOVERY_TTL_S = 60
# What a report lists: errors and the refs left without a value.
ERRORS_LISTED = 200
REFS_LISTED = 50
# Range checks the dependency pass may make before it gives up and writes no value.
DEPENDENCY_WORK = 2_000_000
_TEXT_MAX = 32_767
_SHEET_NAME_MAX = 31
_REF_TEXT_MAX = 2 * _SHEET_NAME_MAX + 3 + 10

ERROR_CODES = ("#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A",
               "#GETTING_DATA", "#SPILL!", "#CALC!", "#FIELD!", "#BLOCKED!", "#CONNECT!",
               "#BUSY!", "#UNKNOWN!")
STATES = ("calculated", "no_formulas", "unavailable", "off", "skipped", "failed")
ENGINES = ("container", "host", "")
# The reason of a state, by its code: one English sentence, no path, no LibreOffice output.
# "" for calculated and no_formulas; the state's own name for off and skipped; one of the
# three unavailable codes by the setting; the rest for failed.
REASONS = {
    "": "",
    "unavailable": ("no calculator is available here (LibreOffice through Docker, or "
                    "LibreOffice installed on this computer)"),
    "no_container": ("the LibreOffice container image is not present here (setting "
                     "workbook_recalc is container)"),
    "no_soffice": ("no LibreOffice is installed on this computer (setting workbook_recalc "
                   "is host)"),
    "off": "calculation is switched off on this installation (setting workbook_recalc)",
    "skipped": "the caller asked for no calculation",
    "busy": "other workbooks were being calculated at the same time",
    "no_time": "the request had too little time left to calculate",
    "timeout": "calculating took too long",
    "not_started": "the calculator could not start",
    "no_result": "the calculator gave no result",
    "too_large": "the calculator's result, or the file with the values, was too large",
    "unreadable_result": "the calculator's result could not be read",
    "unreadable_file": "the saved workbook could not be read for its formulas",
}
RECALC_REASON_CODES = tuple(REASONS)
_UNAVAILABLE = {"auto": "unavailable", "container": "no_container", "host": "no_soffice"}
_NO_PASS = ("unavailable", "off", "skipped")

# What a container run gets: the copy on stdin, LibreOffice's file on stdout. "$1" is the
# time limit, an integer; no value from the file or the person reaches the command line.
SCRIPT = ('set -eu\n'
          'd=$(mktemp -d /tmp/vaf.XXXXXX)\n'
          'cat > "$d/in.xlsx"\n'
          'timeout -s KILL "$1" soffice -env:UserInstallation="file://$d/p" --headless '
          '--norestore --convert-to "xlsx:Calc MS Excel 2007 XML" --outdir "$d/o" '
          '"$d/in.xlsx" >/dev/null 2>&1\n'
          'cat "$d/o/in.xlsx"\n')
_XLSX_FILTER = "xlsx:Calc MS Excel 2007 XML"
# What the docker client needs of this process's environment to find its context; none is a
# secret (the client reads its own config). Given to the client only, never to the worker.
_DOCKER_ENV = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "DOCKER_HOST",
               "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY")

_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_REF = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
# A cell as the report names it: a sheet as `_quote_sheet` writes it, then an A1 ref.
_CELL_NAME = re.compile(r"(?P<sheet>[A-Za-z_][A-Za-z0-9_.]*|'(?:[^']|'')+')!"
                        r"[A-Z]{1,3}[1-9][0-9]{0,6}")
# One attribute, matched at a position (never searched for: a search tries every position
# of a run of white space, quadratic in its length).
_ATTR_AT = re.compile(rb'\s+([^\s=/>]+)\s*=\s*("[^"]*"|\'[^\']*\')')
_NAME_END = re.compile(rb"[\s/>]")
# Characters XML 1.0 does not allow in a document at all.
_XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_WORKSHEET_REL = "/worksheet"
_OFFICE_DOCUMENT_REL = "/officeDocument"
# Functions whose result is not the workbook's to compute here: a pivot table's cache, and
# the machine LibreOffice runs on (CELL("filename") gives its private folder, INFO its
# system), which Excel computes for itself on opening.
_HOST_FUNCTIONS = frozenset({"GETPIVOTDATA", "CELL", "INFO"})
# Functions whose reference is computed, so a formula holding one may read any cell.
_DYNAMIC_FUNCTIONS = frozenset({"INDIRECT", "OFFSET"})
# A child killed in the worker can leave a grandchild (soffice.bin) in the worker's process
# group: the worker ends its group once it has answered.
_LEFT_RUNNING = [False]

_cache_lock = threading.Lock()
_found: dict = {}
_slots = threading.BoundedSemaphore(RECALC_CHILDREN)


@dataclass
class FormulaError:
    """One formula whose calculated value is an error: ``sheet`` (its name), ``ref`` (A1),
    ``code`` (``#DIV/0!``, ``#REF!``, ...), ``written`` (the call that saved the file wrote or
    rewrote it)."""

    sheet: str
    ref: str
    code: str
    written: bool = False


@dataclass
class WorkbookRecalc:
    """What a recalculation did. ``state``: ``calculated`` (the pass ran), ``no_formulas``,
    ``unavailable`` (no calculator here), ``off`` (setting ``workbook_recalc``), ``skipped``
    (the caller asked for none) or ``failed`` (the file is unchanged; ``reason`` says why).
    ``engine``: ``container``, ``host`` or "". ``reason_code`` (one of
    `RECALC_REASON_CODES`) and ``reason`` (its English sentence, `REASONS`). The counts add
    up: ``calculated + cached + not_calculated + pending == formulas``, where ``cached``
    kept the value the file held, ``not_calculated`` refer to another workbook or a pivot
    table, read the machine, would fetch or run something, depend on such a formula, or got
    a value that cannot be stored (``not_calculated_refs``, at most 50), and ``pending``
    still wait because the calculation failed. The counts are 0 when no pass ran
    (``unavailable``, ``off``, ``skipped``, and ``failed`` with ``busy`` or
    ``unreadable_file``). ``errors`` lists at most 200 calculated cells whose value is an
    error, the ones written in the call first, ``errors_more`` the rest. ``data`` is the
    workbook with the values (from `recalculate_workbook`; in a `WorkbookEdit` the bytes are
    its own ``data``) and ``source_revision`` the SHA-256 of the bytes read."""

    state: str
    engine: str = ""
    reason_code: str = ""
    reason: str = ""
    formulas: int = 0
    calculated: int = 0
    cached: int = 0
    not_calculated: int = 0
    pending: int = 0
    not_calculated_refs: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    errors_more: int = 0
    data: bytes = b""
    source_revision: Optional[str] = None


# ---- the server side: which calculator --------------------------------------------------------

def recalc_setting() -> str:
    """The ``workbook_recalc`` setting (``VAF_WORKBOOK_RECALC`` first): one of
    `RECALC_MODES`; any other value counts as ``auto``."""
    try:
        from vaf.core import memory_admission
        raw = memory_admission.setting("VAF_WORKBOOK_RECALC", "workbook_recalc")
    except Exception:
        raw = None
    text = str(raw).strip().lower() if raw is not None else DEFAULT_RECALC
    return text if text in RECALC_MODES else "auto"


def find_soffice() -> Optional[str]:
    """LibreOffice's ``soffice`` on this computer: on PATH as ``soffice`` or
    ``libreoffice``, then the standard install folder on macOS and Windows; None when there
    is none. Run what it finds through `run_soffice`, never directly."""
    import shutil
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    candidates = []
    if sys.platform == "darwin":
        candidates.append("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    elif os.name == "nt":
        for var in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(var)
            if base:
                candidates.append(os.path.join(base, "LibreOffice", "program", "soffice.exe"))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None


def _image_present() -> Optional[str]:
    """The docker client when it answers that `RECALC_IMAGE` is present, else None."""
    try:
        from vaf.core import containers
        from vaf.core.service_stack import resolve_docker_exe
        result = containers.docker(["image", "inspect", "--format", "{{.Id}}", RECALC_IMAGE],
                                   timeout=5)
        if result.returncode != 0:
            return None
        return resolve_docker_exe()
    except Exception:
        return None


def _discover(mode: str) -> Optional[tuple]:
    """(lane, program) for ``mode``, remembered for `DISCOVERY_TTL_S`: ``auto`` tries the
    container, then this computer; ``container`` and ``host`` try only theirs."""
    now = time.monotonic()
    with _cache_lock:
        hit = _found.get(mode)
        if hit is not None and now - hit[0] < DISCOVERY_TTL_S:
            return hit[1]
    result = None
    if mode in ("auto", "container"):
        docker = _image_present()
        if docker:
            result = ("container", docker)
    if result is None and mode in ("auto", "host"):
        soffice = find_soffice()
        if soffice:
            result = ("host", soffice)
    with _cache_lock:
        _found[mode] = (time.monotonic(), result)
    return result


def _child_env(lane: str) -> dict:
    """The child's environment: the worker's allowlist (no secret of this process's), and
    for the docker client what it needs to find its context."""
    from vaf.core.workbook_worker import allowlist_env
    env = allowlist_env()
    if lane == "container":
        for key in _DOCKER_ENV:
            if os.environ.get(key):
                env[key] = os.environ[key]
    return env


def container_argv(docker: str, name: str, memory_mb: int) -> list:
    """The container run, up to the script's time argument the worker appends: the copy on
    stdin, the result on stdout, nothing else in or out. One CPU: two were measured 1 s
    faster on 120,000 formulas (2.5 s against 3.5 s), and one keeps `RECALC_CHILDREN`
    runs at two CPUs in all."""
    memory = f"{int(memory_mb)}m"
    return [docker, "run", "--rm", "-i", "--name", name, "--log-driver", "none",
            "--pull", "never", "--network", "none", "--memory", memory,
            "--memory-swap", memory, "--cpus", "1", "--pids-limit", "256",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
            "--tmpfs", f"/tmp:rw,size={memory}", "--entrypoint", "sh", RECALC_IMAGE,
            "-c", SCRIPT, "sh"]


def find_recalculator(mode: Optional[str] = None) -> Optional[dict]:
    """The calculator a recalculation runs with, as the worker takes it: ``lane``
    (``container`` or ``host``), ``argv`` (the program and its fixed arguments), ``env``,
    ``name`` (the container's, "" on the host), ``max_s`` and ``reserve_s`` (the child's
    longest time, and what the request keeps after it); None when ``mode`` (the
    setting by default) is ``off`` or no calculator is present."""
    import secrets
    mode = recalc_setting() if mode is None else mode
    if mode == "off":
        return None
    found = _discover(mode)
    if found is None:
        return None
    lane, program = found
    if lane == "container":
        from vaf.core.workbook_pool import _settings
        name = "vaf-recalc-" + secrets.token_hex(8)
        argv = container_argv(program, name, _settings()["memory_mb"])
    else:
        name, argv = "", [program]
    return {"lane": lane, "argv": argv, "env": _child_env(lane), "name": name,
            "max_s": RECALC_MAX_S, "reserve_s": RECALC_RESERVE_S}


def recalc_request(recalculate: bool = True) -> dict:
    """What a request carries: the calculator, or ``{"state": ..., "reason": ...}`` when no
    pass runs (``skipped``, ``off``, ``unavailable`` with the code its setting names)."""
    if not recalculate:
        return {"state": "skipped", "reason": "skipped"}
    mode = recalc_setting()
    if mode == "off":
        return {"state": "off", "reason": "off"}
    found = find_recalculator(mode)
    return found if found is not None else {"state": "unavailable",
                                            "reason": _UNAVAILABLE[mode]}


@contextlib.contextmanager
def soffice_slot(wait_s: Optional[float] = None):
    """One of `RECALC_CHILDREN` turns for a LibreOffice child of this process, the
    recalculation's and the document preview's alike: True when one was got within
    ``wait_s`` (`RECALC_WAIT_S` by default), False when not; held for the block."""
    got = _slots.acquire(timeout=RECALC_WAIT_S if wait_s is None else wait_s)
    try:
        yield got
    finally:
        if got:
            _slots.release()


@contextlib.contextmanager
def recalc_slot(recalculator: dict):
    """A `soffice_slot` turn for a request with a calculator, held while the request runs.
    Without a turn the request still runs, saving without the pass (``failed``,
    ``busy``)."""
    if "lane" not in recalculator:
        yield recalculator
        return
    with soffice_slot() as got:
        yield recalculator if got else {"state": "failed", "reason": "busy",
                                        "engine": recalculator["lane"]}


def remove_container(recalculator) -> None:
    """``docker rm -f`` of a container run whose worker was ended mid-request (best effort:
    the time limit inside the container is the bound)."""
    if not isinstance(recalculator, dict) or recalculator.get("lane") != "container" \
            or not recalculator.get("name"):
        return
    try:
        from vaf.core import containers
        containers.docker(["rm", "-f", recalculator["name"]], timeout=10)
    except Exception:
        pass


# ---- LibreOffice on this computer ------------------------------------------------------------

def _popen_kwargs(in_worker: bool) -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {} if in_worker else {"start_new_session": True}


def _use_job(in_worker: bool) -> bool:
    """Windows outside a worker: the child and what it starts go into a job of their own
    (inside a worker the worker's job holds them)."""
    return os.name == "nt" and not in_worker


def _job_for(proc, in_worker: bool):
    """A kill-on-close job holding ``proc`` and everything it starts from now on, or None.
    NAMED BOUNDARY: the child runs for the moment between its start and the assignment
    outside the job; a process it started in that moment is not held."""
    if not _use_job(in_worker):
        return None
    from vaf.core import win_job
    try:
        job = win_job.create_job(kill_on_close=True)
        if job and win_job.assign(job, proc):
            return job
        if job:
            win_job.close(job)
    except Exception:
        pass
    return None


def _wait_unreaped(proc, timeout_s: float) -> bool:
    """Whether ``proc`` exited within ``timeout_s``. On POSIX it is left unreaped (a zombie)
    while it is waited for, so its id still names its process group for the group kill
    after it, never a process that got the id since."""
    if os.name != "posix" or not hasattr(os, "waitid"):
        try:
            proc.wait(timeout=max(0.0, timeout_s))
            return True
        except subprocess.TimeoutExpired:
            return False
    end = time.monotonic() + max(0.0, timeout_s)
    while True:
        try:
            if os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                return True
        except ChildProcessError:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.02)


def _signal(proc, in_worker: bool, job=None) -> None:
    """Kill the child and what it started, without reaping it: its job on Windows outside a
    worker; its own process group on POSIX outside a worker (its id is reserved while it is
    unreaped); in a worker the child itself, and the worker ends its group once it has
    answered (`_LEFT_RUNNING`)."""
    if job is not None:
        from vaf.core import win_job
        win_job.terminate(job, 1)
        return
    if os.name == "posix" and not in_worker:
        if proc.returncode is None:
            import signal
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        return
    try:
        proc.kill()
    except OSError:
        pass
    if in_worker:
        _LEFT_RUNNING[0] = True


def _finish(proc, in_worker: bool, job=None, killed: bool = False) -> None:
    """End the child for good and reap it. Killed, it goes with all it started; ended by
    itself outside a worker on POSIX, what it left in its group goes too (the group kill
    runs before the reap)."""
    if killed or (os.name == "posix" and not in_worker):
        _signal(proc, in_worker, job)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    if job is not None:
        from vaf.core import win_job
        win_job.close(job)


def run_soffice(program: list, source: bytes, *, convert_to: str, suffix: str,
                timeout_s: float, max_bytes: int, env: Optional[dict] = None,
                in_worker: bool = False) -> tuple:
    """A LibreOffice installed on this computer (``program``: its argv up to the arguments
    given here) converting ``source``: (the result, "") or (b"", a reason code of
    `REASONS`). The one way VAF runs a host LibreOffice on bytes it did not write: the
    recalculation's host lane and the document preview's fallback.

    Everything lies in a private folder (owner-only, removed after): the input, the output,
    a fresh profile (``-env:UserInstallation``; never the person's own, whose link or macro
    settings would apply) and the child's temporary files (``TMPDIR``, ``TMP``, ``TEMP``:
    a killed LibreOffice leaves its ``lu*.tmp`` folders there, measured). ``env`` adds to
    the environment allowlist (`workbook_worker.allowlist_env`, the default alone). In the
    worker the child is in the worker's process group, under its limits. Outside a worker
    it leads a session of its own on POSIX, and its whole group is ended on a timeout and
    after it ends (its id stays reserved until then); on Windows it runs in a kill-on-close
    job, ended on a timeout. NAMED BOUNDARY: the process has this account's file and network
    access; the container lane is the sandbox. Its output text is never read."""
    import shutil
    from pathlib import Path

    from vaf.core.workbook_worker import allowlist_env
    try:
        folder = Path(tempfile.mkdtemp(prefix="vaf-soffice-",
                                       dir=os.getcwd() if in_worker else None))
    except OSError:
        return b"", "not_started"
    proc = job = None
    done = False
    try:
        scratch, result, profile = folder / "tmp", folder / "out", folder / "profile"
        given = folder / ("in" + suffix)
        try:
            scratch.mkdir()
            given.write_bytes(source)
        except OSError:
            return b"", "not_started"
        # The allowlist first (it holds the keys Windows needs to start a process), then
        # the caller's own.
        child_env = {**allowlist_env(), **(env or {})}
        for key in ("TMPDIR", "TMP", "TEMP"):
            child_env[key] = str(scratch)
        argv = list(program) + ["-env:UserInstallation=" + profile.as_uri(), "--headless",
                                "--norestore", "--convert-to", convert_to, "--outdir",
                                str(result), str(given)]
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, cwd=str(folder), env=child_env,
                                    close_fds=True, **_popen_kwargs(in_worker))
        except OSError:
            return b"", "not_started"
        job = _job_for(proc, in_worker)
        exited = _wait_unreaped(proc, timeout_s)
        _finish(proc, in_worker, job, killed=not exited)
        done = True
        if not exited:
            return b"", "timeout"
        made = result / ("in." + convert_to.split(":", 1)[0])
        try:
            if proc.returncode != 0 or not made.is_file():
                return b"", "no_result"
            if made.stat().st_size > max_bytes:
                return b"", "too_large"
            with open(made, "rb") as fh:
                out = fh.read(max_bytes + 1)
        except OSError:
            return b"", "no_result"
        if len(out) > max_bytes:
            return b"", "too_large"
        return out, ""
    finally:
        if proc is not None and not done:
            _finish(proc, in_worker, job, killed=True)
        shutil.rmtree(folder, ignore_errors=True)


# ---- the report, checked here ---------------------------------------------------------------

_COUNTS = ("formulas", "calculated", "cached", "not_calculated", "pending")
_REPORT_FIELDS = {"state", "engine", "reason", *_COUNTS, "not_calculated_refs", "errors",
                  "errors_more"}


def _count(value) -> bool:
    return type(value) is int and value >= 0


def _sheet_ok(name) -> bool:
    return type(name) is str and 0 < len(name) <= _SHEET_NAME_MAX and name.isprintable()


def _cell_name_ok(text) -> bool:
    """A ``Sheet!A1`` as `_cell_name` writes it: a sheet name quoted as Excel quotes it, of
    at most 31 printable characters, then an A1 ref."""
    if type(text) is not str or len(text) > _REF_TEXT_MAX:
        return False
    match = _CELL_NAME.fullmatch(text)
    if match is None:
        return False
    sheet = match.group("sheet")
    if sheet.startswith("'"):
        sheet = sheet[1:-1].replace("''", "'")
    return _sheet_ok(sheet)


def report_ok(report) -> bool:
    """The worker's report exactly as `_recalc_local` makes it: the worker parsed a hostile
    file, so anything else is out of protocol."""
    if type(report) is not dict or set(report) != _REPORT_FIELDS:
        return False
    state, engine, reason = report["state"], report["engine"], report["reason"]
    if not (type(state) is str and state in STATES and type(engine) is str
            and engine in ENGINES and type(reason) is str and reason in REASONS):
        return False
    if not all(_count(report[key]) for key in _COUNTS) or not _count(report["errors_more"]):
        return False
    if report["calculated"] + report["cached"] + report["not_calculated"] \
            + report["pending"] != report["formulas"]:
        return False
    refs, errors = report["not_calculated_refs"], report["errors"]
    if not (type(refs) is list and len(refs) <= min(REFS_LISTED, report["not_calculated"])
            and all(_cell_name_ok(ref) for ref in refs)):
        return False
    if not (type(errors) is list and len(errors) <= ERRORS_LISTED
            and len(errors) + report["errors_more"] <= report["calculated"]):
        return False
    for error in errors:
        if not (type(error) is dict and set(error) == {"sheet", "ref", "code", "written"}
                and _sheet_ok(error["sheet"]) and type(error["ref"]) is str
                and _REF.fullmatch(error["ref"]) and type(error["code"]) is str
                and error["code"] in ERROR_CODES and type(error["written"]) is bool):
            return False
    if state == "unavailable":
        return engine == "" and reason in _UNAVAILABLE.values() and report["formulas"] == 0
    if state in ("off", "skipped"):
        return engine == "" and reason == state and report["formulas"] == 0
    if state == "calculated":
        return engine != "" and reason == "" and report["pending"] == 0
    if state == "no_formulas":
        return engine != "" and reason == "" and report["formulas"] == 0
    # failed: nothing was written, so nothing calculated and no error listed; a failure
    # before the scan (busy, an unreadable part) counted nothing at all.
    if reason in ("busy", "unreadable_file") and report["formulas"] != 0:
        return False
    return (engine != "" and reason not in ("", "off", "skipped", *_UNAVAILABLE.values())
            and report["calculated"] == 0 and not errors and report["errors_more"] == 0)


def from_report(report: dict, data: bytes = b"",
                source_revision: Optional[str] = None) -> WorkbookRecalc:
    """A checked report as the `WorkbookRecalc` callers get."""
    return WorkbookRecalc(
        state=report["state"], engine=report["engine"], reason_code=report["reason"],
        reason=REASONS[report["reason"]], formulas=report["formulas"],
        calculated=report["calculated"], cached=report["cached"],
        not_calculated=report["not_calculated"], pending=report["pending"],
        not_calculated_refs=list(report["not_calculated_refs"]),
        errors=[FormulaError(e["sheet"], e["ref"], e["code"], e["written"])
                for e in report["errors"]],
        errors_more=report["errors_more"], data=data, source_revision=source_revision)


def _empty_report(state: str, engine: str = "", reason: str = "") -> dict:
    return {"state": state, "engine": engine, "reason": reason, "formulas": 0,
            "calculated": 0, "cached": 0, "not_calculated": 0, "pending": 0,
            "not_calculated_refs": [], "errors": [], "errors_more": 0}


# ---- the worker side: the scan ---------------------------------------------------------------

# The relationships namespace, transitional and strict: an r:id is read in it only.
_REL_NAMESPACES = ("http://schemas.openxmlformats.org/officeDocument/2006/relationships",
                   "http://purl.oclc.org/ooxml/officeDocument/relationships")


class _Cell:
    """One formula cell of a worksheet part, as byte positions in the part."""

    __slots__ = ("start", "tag_end", "end", "prefix", "ref", "depth", "f_start",
                 "f_tag_end", "f_end", "f_text", "f_attrs", "f_seen", "f_twice", "v_start",
                 "v_tag_end", "v_end", "v_text")

    def __init__(self, start: int, name: str, attrs: dict, depth: int):
        self.start = start
        self.tag_end = self.end = None
        self.prefix = name.rpartition(":")[0]
        self.ref = attrs.get("r")
        self.depth = depth
        self.f_start = self.f_tag_end = self.f_end = None
        self.f_text: list = []
        self.f_attrs: dict = {}
        self.f_seen = False
        self.f_twice = False
        self.v_start = self.v_tag_end = self.v_end = None
        self.v_text: Optional[list] = None


class _Scan:
    """One worksheet part read with expat: every formula cell under ``row`` with the byte
    positions of its start tag, its ``f``, its ``v`` and its end. Every event reports where
    it starts (`CurrentByteIndex`); a start tag ends where the next event starts, an
    element's end tag where the event after it starts, and an empty element's end is
    reported after its tag. A cell with a second ``f`` is marked (``f_twice``): this scan
    judges the first, LibreOffice computes the last."""

    def __init__(self, xml: bytes, on_cell):
        self.xml = xml
        self.on_cell = on_cell
        self.stack: list = []
        self.cell: Optional[_Cell] = None
        self.inside: Optional[str] = None
        self.pending: list = []
        parser = expat.ParserCreate()
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.CharacterDataHandler = self.text
        parser.DefaultHandlerExpand = self.other
        parser.StartDoctypeDeclHandler = self.refuse
        parser.EntityDeclHandler = self.refuse
        self.parser = parser

    def run(self) -> None:
        try:
            self.parser.Parse(self.xml, True)
        except expat.ExpatError as e:
            raise OfficeFileUnreadable("not a valid Excel file") from e
        self.at(len(self.xml))

    @staticmethod
    def refuse(*_args) -> None:
        raise OfficeFileUnreadable("not a valid Excel file")

    def at(self, index: int) -> None:
        if self.pending:
            for obj, slot in self.pending:
                setattr(obj, slot, index)
            self.pending.clear()

    def other(self, _data) -> None:
        self.at(self.parser.CurrentByteIndex)

    def text(self, data) -> None:
        self.at(self.parser.CurrentByteIndex)
        cell = self.cell
        if cell is None:
            return
        if self.inside == "f":
            cell.f_text.append(data)
        elif self.inside == "v":
            cell.v_text.append(data)

    def start(self, name, attrs) -> None:
        index = self.parser.CurrentByteIndex
        self.at(index)
        local = name.rpartition(":")[2]
        parent = self.stack[-1] if self.stack else None
        self.stack.append(local)
        depth = len(self.stack)
        cell = self.cell
        if cell is None:
            if local == "c" and parent == "row":
                self.cell = _Cell(index, name, attrs, depth)
                self.pending.append((self.cell, "tag_end"))
            return
        self.inside = None
        if depth != cell.depth + 1:
            return
        if local == "f":
            if cell.f_seen:
                cell.f_twice = True
                return
            cell.f_seen, cell.f_start, cell.f_attrs, self.inside = True, index, attrs, "f"
            self.pending.append((cell, "f_tag_end"))
        elif local == "v" and cell.v_start is None:
            cell.v_start, cell.v_text, self.inside = index, [], "v"
            self.pending.append((cell, "v_tag_end"))

    def _empty(self, start: int, tag_end: Optional[int]) -> bool:
        return tag_end is not None and self.xml[start:tag_end].endswith(b"/>")

    def end(self, _name) -> None:
        index = self.parser.CurrentByteIndex
        self.at(index)
        local = self.stack.pop()
        cell = self.cell
        if cell is None:
            return
        depth = len(self.stack) + 1
        if depth == cell.depth + 1:
            if local == "f" and self.inside == "f" and cell.f_end is None:
                if self._empty(cell.f_start, cell.f_tag_end):
                    cell.f_end = index
                else:
                    self.pending.append((cell, "f_end"))
            elif local == "v" and self.inside == "v" and cell.v_end is None:
                if self._empty(cell.v_start, cell.v_tag_end):
                    cell.v_end = index
                else:
                    self.pending.append((cell, "v_end"))
            self.inside = None
        elif depth == cell.depth:
            self.cell = None
            self.inside = None
            if self._empty(cell.start, cell.tag_end):
                return
            # The cell's element ends where the next event starts.
            self.pending.append((cell, "end"))
            if cell.f_seen:
                self.on_cell(cell)


class _Spans:
    """The byte spans of the elements ``want(depth, local)`` selects (the outermost ones),
    each with its local name and whether it or anything inside it carries an attribute in
    the relationships namespace. Read with namespace processing, so a prefix cannot hide
    that namespace."""

    def __init__(self, xml: bytes, want):
        self.xml = xml
        self.want = want
        self.depth = 0
        self.open = None
        self.found: list = []
        self.pending: list = []
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.DefaultHandlerExpand = self.other
        parser.CharacterDataHandler = self.other
        parser.StartDoctypeDeclHandler = _Scan.refuse
        parser.EntityDeclHandler = _Scan.refuse
        self.parser = parser

    def run(self) -> list:
        try:
            self.parser.Parse(self.xml, True)
        except expat.ExpatError as e:
            raise OfficeFileUnreadable("not a valid Excel file") from e
        self.at(len(self.xml))
        return [tuple(span[:5]) for span in self.found]

    def at(self, index: int) -> None:
        for span, slot in self.pending:
            span[slot] = index
        self.pending.clear()

    def other(self, _data) -> None:
        self.at(self.parser.CurrentByteIndex)

    def start(self, name, attrs) -> None:
        index = self.parser.CurrentByteIndex
        self.at(index)
        self.depth += 1
        local = name.rpartition(" ")[2]
        if self.open is None and self.want(self.depth, local):
            # [local, start, end, carries a relationship id, depth, start tag's end]
            self.open = [local, index, None, False, self.depth, None]
            self.pending.append((self.open, 5))
        if self.open is not None and any(key.startswith(_REL_NAMESPACES) for key in attrs):
            self.open[3] = True

    def end(self, _name) -> None:
        index = self.parser.CurrentByteIndex
        self.at(index)
        span = self.open
        if span is not None and span[4] == self.depth:
            # Empty when its own start tag is: an element's last child can end in "/>" too.
            if span[5] is not None and self.xml[span[1]:span[5]].endswith(b"/>"):
                span[2] = index
            else:
                self.pending.append((span, 2))
            self.found.append(span)
            self.open = None
        self.depth -= 1


class _Names:
    """The ``definedName`` elements of a workbook part: byte span, text, name and the
    ``localSheetId`` that scopes it, read as `_Scan` reads a sheet."""

    def __init__(self, xml: bytes):
        self.xml = xml
        self.found: list = []
        self.current = None
        self.pending: list = []
        parser = expat.ParserCreate()
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.CharacterDataHandler = self.text
        parser.DefaultHandlerExpand = self.other
        parser.StartDoctypeDeclHandler = _Scan.refuse
        parser.EntityDeclHandler = _Scan.refuse
        self.parser = parser

    def run(self) -> list:
        try:
            self.parser.Parse(self.xml, True)
        except expat.ExpatError as e:
            raise OfficeFileUnreadable("not a valid Excel file") from e
        self.at(len(self.xml))
        return [(span[0], span[1], "".join(text), attrs.get("name") or "",
                 attrs.get("localSheetId")) for span, text, attrs in self.found]

    def at(self, index: int) -> None:
        for span in self.pending:
            span[1] = index
        self.pending.clear()

    def other(self, _data) -> None:
        self.at(self.parser.CurrentByteIndex)

    def text(self, data) -> None:
        self.at(self.parser.CurrentByteIndex)
        if self.current is not None:
            self.current[1].append(data)

    def start(self, name, attrs) -> None:
        index = self.parser.CurrentByteIndex
        self.at(index)
        if name.rpartition(":")[2] == "definedName" and self.current is None:
            self.current = ([index, None], [], attrs)

    def end(self, name) -> None:
        index = self.parser.CurrentByteIndex
        self.at(index)
        if name.rpartition(":")[2] == "definedName" and self.current is not None:
            span, text, _attrs = self.current
            if self.xml[span[0]:index].rstrip().endswith(b"/>") and not text:
                span[1] = index
            else:
                self.pending.append(span)
            self.found.append(self.current)
            self.current = None


def _rels_of(zf: zipfile.ZipFile, names, part: str) -> list:
    """The relationships of ``part`` as dicts: ``type``, ``role`` (the last segment of the
    type), ``id``, ``target`` (as written), ``external`` and ``path`` (the target part,
    resolved against the part's folder). A relationships part that holds one Id twice is
    refused: readers disagree on which one wins."""
    folder, base = posixpath.split(part)
    rels = posixpath.join(folder, "_rels", base + ".rels")
    if rels not in names:
        return []
    found = []

    def start(name, attrs):
        if name.rpartition(":")[2] != "Relationship":
            return
        target = attrs.get("Target") or ""
        if target.startswith("/"):
            path = target.lstrip("/")
        else:
            path = posixpath.normpath(posixpath.join(folder, target))
        kind = attrs.get("Type") or ""
        found.append({"type": kind, "role": kind.rsplit("/", 1)[-1],
                      "id": attrs.get("Id") or "", "target": target, "path": path,
                      "external": (attrs.get("TargetMode") or "").lower() == "external"})

    _parse_small(zf.read(rels), start)
    ids = [rel["id"] for rel in found]
    if len(set(ids)) != len(ids):
        raise OfficeFileUnreadable("not a valid Excel file")
    return found


def _rels_path(part: str) -> str:
    folder, base = posixpath.split(part)
    return posixpath.join(folder, "_rels", base + ".rels")


def _parse_small(xml: bytes, start, namespaces: bool = False) -> None:
    parser = expat.ParserCreate(namespace_separator=" ") if namespaces \
        else expat.ParserCreate()
    parser.StartElementHandler = start
    parser.StartDoctypeDeclHandler = _Scan.refuse
    parser.EntityDeclHandler = _Scan.refuse
    try:
        parser.Parse(xml, True)
    except expat.ExpatError as e:
        raise OfficeFileUnreadable("not a valid Excel file") from e


def _workbook_part(zf: zipfile.ZipFile, names) -> Optional[str]:
    for rel in _rels_of(zf, names, ""):
        if rel["role"] == "officeDocument" and not rel["external"] and rel["path"] in names:
            return rel["path"]
    return None


def _sheets(zf: zipfile.ZipFile, names, workbook: Optional[str]) -> tuple:
    """([(sheet name, worksheet part, relationship id, position among the workbook's
    sheets)] for the sheets a worksheet relationship resolves, in workbook order; every id
    the workbook part names in the relationships namespace; whether it counts dates from
    1904). The id is read in the relationships namespace only, whatever its prefix."""
    if workbook is None:
        return [], set(), False
    targets = {rel["id"]: rel["path"] for rel in _rels_of(zf, names, workbook)
               if rel["role"] == "worksheet" and not rel["external"]}
    sheets, used, flags = [], set(), {"1904": False, "position": 0}

    def start(name, attrs):
        local = name.rpartition(" ")[2]
        for key, value in attrs.items():
            if key.startswith(_REL_NAMESPACES):
                used.add(value)
        if local == "workbookPr":
            flags["1904"] = str(attrs.get("date1904", "")).strip().lower() in ("1", "true")
        elif local == "sheet":
            position = flags["position"]
            flags["position"] += 1
            rid = next((value for key, value in attrs.items()
                        if key.startswith(_REL_NAMESPACES)
                        and key.rpartition(" ")[2] == "id"), None)
            part = targets.get(rid)
            if part in names and "name" in attrs:
                sheets.append((attrs["name"], part, rid, position))

    _parse_small(zf.read(workbook), start, namespaces=True)
    return sheets, used, flags["1904"]


# ---- the worker side: what is not calculated here --------------------------------------------

def _prechecked(low: str) -> bool:
    from vaf.core.workbook_edit import REFUSED_FUNCTIONS
    return ("[" in low or "|" in low
            or any(name.lower() in low for name in _HOST_FUNCTIONS)
            or any(name.lower() in low for name in REFUSED_FUNCTIONS))


def not_calculated_here(text: str) -> bool:
    """Whether a formula refers to another workbook or a pivot table, reads the machine it
    runs on (``CELL``, ``INFO``), or would fetch or run something: a substring check first,
    then one pass of openpyxl's tokenizer over the formulas it lets through, with the
    formula policy's own readings (vaf/core/workbook_edit.py). A formula the tokenizer
    cannot read counts as such."""
    from vaf.core import workbook_edit as we
    if not _prechecked(text.casefold()):
        return False
    try:
        tokens = we._tokens("=" + text)
    except Exception:
        return True
    for token in tokens:
        if token.type == "FUNC" and token.subtype == "OPEN" and token.value.endswith("("):
            lead, name = we._function_name(token.value)
            base = we._base_name(name)
            if "!" in name or base in we.REFUSED_FUNCTIONS or base in _HOST_FUNCTIONS:
                return True
            try:
                we._check_qualifiers(lead)
            except ValueError:
                return True
        elif token.type == "OPERAND" and token.subtype == "RANGE":
            value = token.value
            try:
                we._check_qualifiers(value)
            except ValueError:
                return True
            match = we._OPERAND.fullmatch(value)
            if we._base_name(match.group("body") if match else value) in we.REFUSED_FUNCTIONS:
                return True
    return False


def holds_ref_error(text: str) -> bool:
    """Whether a formula holds ``#REF!`` as an operand, alone or sheet-qualified (never
    inside a text literal). LibreOffice reads that operand of an xlsx formula as a name and
    answers ``#NAME?`` where Excel answers ``#REF!``."""
    if "#ref!" not in text.casefold():
        return False
    from vaf.core import workbook_edit as we
    try:
        tokens = we._tokens("=" + text)
    except Exception:
        return False
    for token in tokens:
        if token.type != "OPERAND":
            continue
        value = token.value.upper()
        if (token.subtype == "ERROR" and value == "#REF!") \
                or (token.subtype == "RANGE" and value.endswith("!#REF!")):
            return True
    return False


def references(text: str, home: int, sheet_index: dict,
               removed_names: Optional[dict] = None) -> Optional[list]:
    """The cells a formula reads, as (sheet index, min col, min row, max col, max row)
    areas, or None when it cannot be pinned to cells: a reference computed at run time
    (``INDIRECT``, ``OFFSET``), a name, a structured or a 3D reference, a sheet this scan
    does not know (LibreOffice matches sheet names more widely than `_sheet_key`), a call
    of a removed defined name (``removed_names``: upper-cased name -> the scopes it was
    removed in, None for the workbook, a sheet index for a sheet's own), or a text the
    tokenizer cannot read."""
    from vaf.core import workbook_edit as we
    try:
        tokens = we._tokens("=" + text)
    except Exception:
        return None
    areas = []
    for token in tokens:
        if token.type == "FUNC" and token.subtype == "OPEN" and token.value.endswith("("):
            lead, name = we._function_name(token.value)
            base = we._base_name(name)
            if base in _DYNAMIC_FUNCTIONS or lead:
                return None
            scopes = (removed_names or {}).get(base)
            if scopes and (None in scopes or home in scopes):
                return None
        elif token.type == "OPERAND" and token.subtype == "RANGE":
            match = we._OPERAND.fullmatch(token.value)
            if match is None:
                return None
            sheet = home
            if match.group("prefix"):
                name = we._unquoted(match.group("prefix"))
                if ":" in name:
                    return None
                sheet = sheet_index.get(we._sheet_key(name))
                if sheet is None:
                    return None
            try:
                area = we.parse_range(match.group("body"))
            except ValueError:
                return None
            areas.append((sheet, area.min_col, area.min_row, area.max_col, area.max_row))
    return areas


def _meets(area: tuple, rect: tuple) -> bool:
    """Whether a reference area (sheet, min col, min row, max col, max row) meets a removed
    rectangle (min row, min col, max row, max col) on the same sheet."""
    _sheet, min_col, min_row, max_col, max_row = area
    top, left, bottom, right = rect
    return min_row <= bottom and top <= max_row and min_col <= right and left <= max_col


def _tainted(sheet_index: dict, homes: list, roots: dict,
             removed_names: Optional[dict] = None) -> Optional[set]:
    """The formula cells that may depend on a removed one: ``homes`` are (sheet, row, col,
    text) of the formulas left in (text None for one never pinned to cells), ``roots`` the
    removed rectangles by sheet ({sheet: [(min row, min col, max row, max col)]}, a removed
    array formula's whole range included). Dependence passes on through any number of
    formulas. The formulas waiting are indexed by the sheets their references name, so a
    round visits only those on a sheet that changed, and every formula read, every formula
    visited and every rectangle compared counts against `DEPENDENCY_WORK`; None when that is
    passed, and the caller then writes no value at all."""
    tainted: set = set()
    frontier: dict = {sheet: list(rects) for sheet, rects in roots.items() if rects}
    waiting: dict = {}
    work = 0
    for sheet, row, col, text in homes:
        work += 1
        if work > DEPENDENCY_WORK:
            return None
        areas = references(text, sheet, sheet_index, removed_names) \
            if text is not None else None
        if areas is None:
            tainted.add((sheet, row, col))
            frontier.setdefault(sheet, []).append((row, col, row, col))
            continue
        item = [(sheet, row, col), areas, False]
        for area_sheet in {area[0] for area in areas}:
            waiting.setdefault(area_sheet, []).append(item)
    while frontier:
        found: dict = {}
        for sheet, rects in frontier.items():
            for item in waiting.get(sheet, ()):
                if item[2]:
                    continue
                work += 1
                for area in item[1]:
                    if area[0] != sheet:
                        continue
                    work += len(rects)
                    if work > DEPENDENCY_WORK:
                        return None
                    if any(_meets(area, rect) for rect in rects):
                        item[2] = True
                        position = item[0]
                        tainted.add(position)
                        found.setdefault(position[0], []).append(
                            (position[1], position[2], position[1], position[2]))
                        break
        frontier = found
    return tainted


# ---- the worker side: the copy LibreOffice gets ----------------------------------------------

# The fixed graph the copy follows, by the role of the part a relationship starts from: the
# package root reaches the workbook and its document properties; the workbook its planned
# worksheets, styles, shared strings and theme; a worksheet its tables; nothing else reaches
# anything. A relationship whose Type claims a role is still only followed from its parent.
_ROOT_ROLES = frozenset({"officeDocument", "core-properties", "extended-properties",
                         "custom-properties"})
_WORKBOOK_ROLES = frozenset({"styles", "sharedStrings", "theme"})
# What a worksheet keeps in the copy: what its values depend on. Everything else at its top
# level goes (drawings, pictures, comments' shapes, objects, controls, hyperlinks,
# conditional formats, validations, extensions, alternate content), and so does a kept
# element that carries a relationship id, except the table list.
_SHEET_CHILDREN = frozenset({"sheetPr", "dimension", "sheetViews", "sheetFormatPr", "cols",
                             "sheetData", "sheetCalcPr", "mergeCells", "autoFilter",
                             "tableParts"})
# What a table keeps: its column formulas are metadata the cells repeat, never a value.
_TABLE_FORMULAS = frozenset({"calculatedColumnFormula", "totalsRowFormula"})


def _attr(value: str) -> str:
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _rels_xml(kept: list) -> bytes:
    rows = "".join(f'<Relationship Id="{_attr(rid)}" Type="{_attr(kind)}" '
                   f'Target="{_attr(target)}"/>' for rid, kind, target in kept)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<Relationships xmlns="{_RELS_NS}">{rows}</Relationships>').encode("utf-8")


def _edited(xml: bytes, edits: list) -> bytes:
    """``xml`` with each (start, end, replacement) applied; edits inside a dropped span go
    with it."""
    pieces, pos = [], 0
    for start, end, replacement in sorted(edits, key=lambda e: (e[0], -e[1])):
        if start < pos:
            continue
        pieces.append(xml[pos:start])
        pieces.append(replacement)
        pos = end
    pieces.append(xml[pos:])
    return b"".join(pieces)


def _sheet_copy(xml: bytes, removed: list) -> bytes:
    """A worksheet as LibreOffice gets it: the top-level elements of `_SHEET_CHILDREN` only,
    none carrying a relationship id but the table list, and each removed cell left empty."""
    edits = [(start, end, b"") for local, start, end, rel, _depth in
             _Spans(xml, lambda depth, _local: depth == 2).run()
             if local not in _SHEET_CHILDREN or (rel and local != "tableParts")]
    for cell in removed:
        prefix = (cell.prefix.encode("utf-8") + b":") if cell.prefix else b""
        edits.append((cell.start, cell.end,
                      _retyped(xml[cell.start:cell.tag_end], "n") + b"</" + prefix + b"c>"))
    return _edited(xml, edits)


def _table_copy(xml: bytes) -> bytes:
    return _edited(xml, [(start, end, b"") for _l, start, end, _r, _d in
                         _Spans(xml, lambda _depth, local: local in _TABLE_FORMULAS).run()])


def calculator_copy(zf: zipfile.ZipFile, names, plan: "_Plan") -> bytes:
    """The copy LibreOffice gets, built from the plan through the fixed graph of roles
    (`_ROOT_ROLES`, `_WORKBOOK_ROLES`, a worksheet's tables): only the worksheets the scan
    resolved and judged, under their own ids; a styles, shared strings or theme part only
    under an id no element of the workbook part names; external targets never. Every
    relationships part sent is written anew with only what it keeps, a worksheet keeps
    only `_SHEET_CHILDREN`, a table loses its column formulas, the refused cells and names
    are gone, and the content types go in as they are."""
    sent: dict = {}
    rels_out: dict = {}

    def follow(part: str, roles, also=None) -> list:
        kept = []
        for rel in _rels_of(zf, names, part):
            path = rel["path"]
            if rel["external"] or path not in names or path.endswith(".rels") \
                    or path == "[Content_Types].xml":
                continue
            if (also is not None and also(rel)) or rel["role"] in roles:
                kept.append(rel)
        rels_out[part] = _rels_xml([(rel["id"], rel["type"], rel["target"]) for rel in kept])
        return kept

    for rel in follow("", _ROOT_ROLES):
        if rel["role"] == "officeDocument" and rel["path"] != plan.workbook:
            continue
        sent.setdefault(rel["path"], "plain")
    planned = {rid: part for _name, part, rid, _pos in plan.sheets}
    workbook_rels = follow(
        plan.workbook, (),
        also=lambda rel: (rel["role"] == "worksheet" and planned.get(rel["id"]) == rel["path"])
        or (rel["role"] in _WORKBOOK_ROLES and rel["id"] not in plan.used_ids))
    for rel in workbook_rels:
        sent.setdefault(rel["path"], "sheet" if rel["role"] == "worksheet" else "plain")
    for part in [path for path, kind in sent.items() if kind == "sheet"]:
        for rel in follow(part, ("table",)):
            sent.setdefault(rel["path"], "table")
    removed = {part: cells for _i, (part, _x, _w, cells) in plan.parts.items()}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        if "[Content_Types].xml" in names:
            dst.writestr("[Content_Types].xml", zf.read("[Content_Types].xml"))
        for part, xml in rels_out.items():
            if part == "" or part in sent:
                dst.writestr(_rels_path(part), xml)
        for path, kind in sent.items():
            xml = zf.read(path)
            if kind == "sheet":
                xml = _sheet_copy(xml, removed.get(path, []))
            elif kind == "table":
                xml = _table_copy(xml)
            elif path == plan.workbook and plan.names_removed:
                xml = _edited(xml, [(start, end, b"") for start, end in plan.names_removed])
            dst.writestr(path, xml)
    return out.getvalue()


# ---- the worker side: the child ---------------------------------------------------------------

def _exchange(proc, data: bytes, budget_s: float, max_bytes: int, in_worker: bool,
              job=None):
    """The copy to the child's stdin and at most ``max_bytes`` of its stdout, in
    ``budget_s``: (bytes, reason code). The child is ended and reaped before this returns."""
    chunks: list = []
    over = threading.Event()

    def feed():
        try:
            proc.stdin.write(data)
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    def drain():
        total = 0
        try:
            while True:
                chunk = proc.stdout.read(64 * 1024)
                if not chunk:
                    return
                total += len(chunk)
                if total > max_bytes:
                    over.set()
                    _signal(proc, in_worker, job)
                    return
                chunks.append(chunk)
        except (OSError, ValueError):
            return

    writer = threading.Thread(target=feed, daemon=True)
    reader = threading.Thread(target=drain, daemon=True)
    writer.start()
    reader.start()
    exited = _wait_unreaped(proc, budget_s + 2)
    _finish(proc, in_worker, job, killed=not exited or over.is_set())
    reader.join(5)
    writer.join(1)
    if not exited:
        return b"", "timeout"
    if over.is_set():
        return b"", "too_large"
    if proc.returncode in (124, 137):
        return b"", "timeout"
    # docker run's own failures: the daemon, the image (never pulled), the entry point.
    if proc.returncode in (125, 126, 127):
        return b"", "not_started"
    if proc.returncode != 0 or not chunks:
        return b"", "no_result"
    return b"".join(chunks), ""


def _run_child(recalculator: dict, copy: bytes, budget_s: float, max_bytes: int,
               in_worker: bool) -> tuple:
    """LibreOffice on ``copy``: (its file, "") or (b"", reason code)."""
    if recalculator["lane"] == "host":
        return run_soffice(recalculator["argv"], copy, convert_to=_XLSX_FILTER,
                           suffix=".xlsx", timeout_s=budget_s, max_bytes=max_bytes,
                           env=recalculator["env"], in_worker=in_worker)
    from vaf.core.workbook_worker import allowlist_env
    env = {**allowlist_env(), **recalculator["env"]}
    argv = list(recalculator["argv"]) + [str(max(1, int(budget_s)))]
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, close_fds=True,
                                **_popen_kwargs(in_worker))
    except OSError:
        return b"", "not_started"
    out, why = _exchange(proc, copy, budget_s, max_bytes, in_worker,
                         _job_for(proc, in_worker))
    # A client ended here leaves its container running until the limit inside it.
    if why in ("timeout", "too_large"):
        _remove_quietly(recalculator, env)
    return out, why


def _remove_quietly(recalculator: dict, env: dict) -> None:
    """``docker rm -f`` from the worker after it ended the client itself."""
    try:
        subprocess.run([recalculator["argv"][0], "rm", "-f", recalculator["name"]],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env=env, timeout=5,
                       **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
                          if os.name == "nt" else {}))
    except Exception:
        pass


# ---- the worker side: the values --------------------------------------------------------------

class _Unusable(Exception):
    """LibreOffice's file cannot give values for this workbook."""


def _xml_text(text: str) -> Optional[bytes]:
    if len(text) > _TEXT_MAX or _XML_FORBIDDEN.search(text):
        return None
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return (raw.replace(b"&", b"&amp;").replace(b"<", b"&lt;").replace(b">", b"&gt;")
            .replace(b"\r", b"&#13;"))


def _number(value) -> Optional[bytes]:
    if isinstance(value, int):
        try:
            if not math.isfinite(float(value)):
                return None
        except OverflowError:
            return None
        return str(value).encode("ascii")
    if not math.isfinite(value):
        return None
    return repr(float(value)).encode("ascii")


def accepted_value(value, data_type: str, epoch) -> Optional[tuple]:
    """A value LibreOffice gave, as (``t``, the ``v`` text in bytes) for the person's file, or
    None when it is not taken: a finite number (a date stays its serial), a boolean, a text
    of at most 32,767 characters XML allows (an empty one included), an error of
    `ERROR_CODES`, and a date written as ISO text as its serial under ``epoch``."""
    import datetime as dt
    if data_type == "e":
        return ("e", value.encode("ascii")) if value in ERROR_CODES else None
    if data_type == "b" and isinstance(value, bool):
        return "b", b"1" if value else b"0"
    if data_type == "n" and isinstance(value, (int, float)) and not isinstance(value, bool):
        text = _number(value)
        return None if text is None else ("n", text)
    if data_type == "d" and isinstance(value, (dt.datetime, dt.date, dt.time, dt.timedelta)):
        from openpyxl.utils.datetime import to_excel
        try:
            serial = to_excel(value, epoch)
        except (ValueError, OverflowError, TypeError, AttributeError):
            return None
        text = _number(serial)
        return None if text is None else ("n", text)
    if data_type == "str" and value is None:
        return "str", b""
    if data_type == "s" and isinstance(value, str):
        text = _xml_text(value)
        return None if text is None else ("str", text)
    return None


def _values(out: bytes, wanted: dict, date1904: bool, max_unpacked_bytes: int,
            max_cells: int) -> tuple:
    """LibreOffice's values for the wanted cells, read as an untrusted file after the
    package checks: ({(sheet index, row, col): (value, type)}, its date epoch). No number is
    read as a date, so a serial stays the number LibreOffice wrote. Raises `_Unusable`,
    also when the file counts dates from another epoch than the workbook."""
    from openpyxl.utils.datetime import CALENDAR_MAC_1904, CALENDAR_WINDOWS_1900
    from openpyxl.worksheet._read_only import ReadOnlyWorksheet
    from openpyxl.worksheet._reader import WorkSheetParser
    try:
        names = _checked_package(out, "stream", max_unpacked_bytes, max_cells)
        workbook = _load_workbook(_import_openpyxl(), out, "stream", names)
    except OfficeFileUnreadable:
        raise _Unusable() from None
    found: dict = {}
    try:
        epoch = workbook.epoch
        if epoch != (CALENDAR_MAC_1904 if date1904 else CALENDAR_WINDOWS_1900):
            raise _Unusable()
        for index, (name, positions) in wanted.items():
            if name not in workbook.sheetnames:
                continue
            sheet = workbook[name]
            if not isinstance(sheet, ReadOnlyWorksheet):
                continue
            last = max(row for row, _col in positions)
            # The parser itself, not iter_rows: that pads every row to the sheet's last
            # column, rows times 16,384 slots for one cell in column XFD. `_get_source` and
            # `_shared_strings` are openpyxl's private read-only API, which iter_rows uses
            # the same way; the pin `openpyxl>=3.1.3,<3.2` holds it, and every test with
            # the fake calculator runs this path, so a change breaks loudly.
            with sheet._get_source() as source:
                parser = WorkSheetParser(source, sheet._shared_strings, data_only=True,
                                         epoch=epoch, date_formats=set(),
                                         timedelta_formats=set())
                for row_index, row in parser.parse():
                    if row_index > last:
                        break
                    for cell in row:
                        key = (cell["row"], cell["column"])
                        if key in positions:
                            found[(index, *key)] = (cell["value"], cell["data_type"])
    except (_Unusable, MemoryError):
        raise
    except Exception:
        raise _Unusable() from None
    finally:
        try:
            workbook.close()
        except Exception:
            pass
    return found, epoch


# ---- the worker side: writing the values in ---------------------------------------------------

def _retyped(tag: bytes, kind: str) -> bytes:
    """A cell's start tag with its ``t`` set for ``kind`` (dropped for a number); every other
    attribute, and its spelling, as it was. One forward pass over the attributes."""
    body = tag[:-1]
    stop = _NAME_END.search(body, 1)
    pos = stop.start() if stop else len(body)
    pieces = [body[:pos]]
    while True:
        match = _ATTR_AT.match(body, pos)
        if match is None:
            break
        if match.group(1) != b"t":
            pieces.append(match.group(0))
        pos = match.end()
    pieces.append(body[pos:])
    kept = b"".join(pieces)
    if kind == "n":
        return kept + b">"
    return kept + b' t="' + kind.encode("ascii") + b'">'


def splice(xml: bytes, cells: list) -> bytes:
    """``xml`` with each of ``cells`` (a `_Cell` and its (t, v text), in document order)
    given its value: the start tag's ``t``, the ``v`` replaced or added after ``f``. Every
    byte outside those spans is copied."""
    pieces, pos = [], 0
    for cell, (kind, text) in cells:
        prefix = (cell.prefix.encode("utf-8") + b":") if cell.prefix else b""
        value = b"<" + prefix + b"v>" + text + b"</" + prefix + b"v>"
        pieces.append(xml[pos:cell.start])
        pieces.append(_retyped(xml[cell.start:cell.tag_end], kind))
        if cell.v_start is not None and cell.v_end is not None:
            pieces.append(xml[cell.tag_end:cell.v_start])
            pieces.append(value)
            pos = cell.v_end
        else:
            pieces.append(xml[cell.tag_end:cell.f_end])
            pieces.append(value)
            pos = cell.f_end
    pieces.append(xml[pos:])
    return b"".join(pieces)


def _u16(data: bytes, at: int) -> int:
    return struct.unpack_from("<H", data, at)[0]


def _u32(data: bytes, at: int) -> int:
    return struct.unpack_from("<I", data, at)[0]


def _rezip_raw(data: bytes, replaced: dict) -> Optional[bytes]:
    """The package with the members of ``replaced`` (name -> new bytes) recompressed and every
    other member's bytes copied as stored, compression included; None for a package this
    copier does not handle (zip64, a data descriptor, encryption, another compression)."""
    end = data.rfind(b"PK\x05\x06")
    if end < 0 or len(data) - end < 22:
        return None
    entries, cd_size, cd_offset = _u16(data, end + 10), _u32(data, end + 12), \
        _u32(data, end + 16)
    if 0xFFFF in (entries, _u16(data, end + 8)) or 0xFFFFFFFF in (cd_size, cd_offset) \
            or _u16(data, end + 4) or _u16(data, end + 6):
        return None
    records, at = [], cd_offset
    for _ in range(entries):
        if data[at:at + 4] != b"PK\x01\x02":
            return None
        flags, method = _u16(data, at + 8), _u16(data, at + 10)
        name_len, extra_len, comment_len = _u16(data, at + 28), _u16(data, at + 30), \
            _u16(data, at + 32)
        offset = _u32(data, at + 42)
        raw_name = data[at + 46:at + 46 + name_len]
        name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
        size = 46 + name_len + extra_len + comment_len
        if flags & 0x09 or method not in (0, 8) or offset == 0xFFFFFFFF:
            return None
        records.append((name, at, size, offset, method))
        at += size
    out = io.BytesIO()
    central = []
    for name, at, size, offset, method in sorted(records, key=lambda r: r[3]):
        if data[offset:offset + 4] != b"PK\x03\x04":
            return None
        local_len = 30 + _u16(data, offset + 26) + _u16(data, offset + 28)
        record = bytearray(data[at:at + size])
        header = bytearray(data[offset:offset + local_len])
        if name in replaced:
            content = replaced[name]
            if method == 8:
                packer = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
                body = packer.compress(content) + packer.flush()
            else:
                body = content
            crc = zlib.crc32(content) & 0xFFFFFFFF
            for buffer, base in ((header, 14), (record, 16)):
                struct.pack_into("<III", buffer, base, crc, len(body), len(content))
        else:
            body = data[offset + local_len:offset + local_len + _u32(data, at + 20)]
        struct.pack_into("<I", record, 42, out.tell())
        out.write(header)
        out.write(body)
        central.append(record)
    start = out.tell()
    for record in central:
        out.write(record)
    tail = bytearray(data[end:end + 22 + _u16(data, end + 20)])
    struct.pack_into("<II", tail, 12, out.tell() - start, start)
    out.write(tail)
    return out.getvalue()


def rezip(data: bytes, replaced: dict) -> bytes:
    """The package with the members of ``replaced`` written anew, every other member copied
    byte for byte (`_rezip_raw`); a package that copier does not handle is rewritten with
    each member's own compression instead."""
    raw = _rezip_raw(data, replaced)
    if raw is not None:
        return raw
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, replaced.get(info.filename, src.read(info.filename)),
                         compress_type=info.compress_type)
    return out.getvalue()


# ---- the worker side: the body ---------------------------------------------------------------

def budget(recalculator: dict, deadline: Optional[float], wanted: int = 0) -> float:
    """The child's time, taken right before it starts: at most the calculator's ``max_s``,
    and with a request deadline what is left of it after its ``reserve_s`` and
    `RESERVE_PER_FORMULA_S` for each of the ``wanted`` formulas."""
    most = float(recalculator.get("max_s", RECALC_MAX_S))
    if deadline is None:
        return most
    reserve = float(recalculator.get("reserve_s", RECALC_RESERVE_S)) \
        + wanted * RESERVE_PER_FORMULA_S
    return min(most, deadline - time.monotonic() - reserve)


def _cell_name(sheet: str, ref: str) -> str:
    from vaf.core.workbook_edit import _quote_sheet
    return f"{_quote_sheet(sheet)}!{ref}"


def _spliceable(cell: _Cell) -> bool:
    """Whether every position the write-in needs was found: the start tag, the end of
    ``f``, and the end of ``v`` when there is one."""
    return cell.tag_end is not None and cell.f_end is not None \
        and (cell.v_start is None or cell.v_end is not None)


def _position(ref: str) -> tuple:
    from openpyxl.utils.cell import column_index_from_string
    match = _REF.fullmatch(ref)
    return int(match.group(2)), column_index_from_string(match.group(1))


class _Plan:
    """What the scan of a package decided: the sheets, the cells that want a value, the
    cells and names removed from the copy, and the report's counts so far."""

    def __init__(self, engine: str):
        self.report = _empty_report("calculated", engine)
        self.refs: list = []
        # (sheet name, worksheet part, relationship id, position among the sheets)
        self.sheets: list = []
        # Every id the workbook part names in the relationships namespace.
        self.used_ids: set = set()
        self.date1904 = False
        self.workbook: Optional[str] = None
        # sheet index -> (part, xml, [(cell, holds #REF!)] wanted, [cells removed])
        self.parts: dict = {}
        # The removed defined names: their spans in the workbook part, and by upper-cased
        # name the scopes they were removed in (None: the workbook; else a sheet index).
        self.names_removed: list = []
        self.removed_names: dict = {}
        # The removed cells as rectangles by sheet index (an array formula's whole range).
        self.roots: dict = {}
        self.sheet_index: dict = {}
        self.homes: list = []

    def skip(self, sheet: str, cell: _Cell) -> None:
        self.report["not_calculated"] += 1
        if self.refs is not None and len(self.refs) < REFS_LISTED and _sheet_ok(sheet) \
                and cell.ref and _REF.fullmatch(cell.ref):
            self.refs.append(_cell_name(sheet, cell.ref))


def _root(cell: _Cell) -> Optional[tuple]:
    """The rectangle a removed cell leaves empty: an array formula's whole ``ref``, else the
    cell; None for a cell without a usable ref."""
    from vaf.core.workbook_edit import parse_range
    if not (cell.ref and _REF.fullmatch(cell.ref)):
        return None
    if cell.f_attrs.get("t") == "array" and cell.f_attrs.get("ref"):
        try:
            area = parse_range(cell.f_attrs["ref"])
            return (area.min_row, area.min_col, area.max_row, area.max_col)
        except ValueError:
            pass
    row, col = _position(cell.ref)
    return (row, col, row, col)


def _plan(data: bytes, engine: str, max_unpacked_bytes: int) -> _Plan:
    """Scan the package: every formula cell is counted, a refused one removed from the copy
    (and, unless it holds a value, counted as not calculated), and the rest want a value."""
    plan = _Plan(engine)
    from vaf.core.workbook_edit import _base_name, _sheet_key
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        _check_unpacked(zf, max_unpacked_bytes)
        names = frozenset(zf.namelist())
        plan.workbook = _workbook_part(zf, names)
        plan.sheets, plan.used_ids, plan.date1904 = _sheets(zf, names, plan.workbook)
        for index, (sheet, _part, _rid, _pos) in enumerate(plan.sheets):
            plan.sheet_index.setdefault(_sheet_key(sheet), index)
        by_position = {pos: index for index, (_s, _p, _r, pos) in enumerate(plan.sheets)}
        if plan.workbook is not None:
            book = zf.read(plan.workbook)
            # Unreachable: the package checks refuse XML in any encoding but UTF-8 before
            # this runs, in both paths. The write-in splices UTF-8 bytes at byte positions,
            # so a part in another encoding is never touched.
            if _not_utf8(book[:4]):
                raise OfficeFileUnreadable("not a valid Excel file")
            for start, end, text, name, local in _Names(book).run():
                if not (text.strip() and not_calculated_here(text)):
                    continue
                plan.names_removed.append((start, end))
                try:
                    scope = by_position.get(int(local)) if local is not None else None
                except ValueError:
                    scope = None
                plan.removed_names.setdefault(_base_name(name), set()).add(scope)
        for index, (sheet, part, _rid, _pos) in enumerate(plan.sheets):
            xml = zf.read(part)
            if _not_utf8(xml[:4]):
                raise OfficeFileUnreadable("not a valid Excel file")
            cells: list = []
            _Scan(xml, cells.append).run()
            masters = {}
            for cell in cells:
                attrs = cell.f_attrs
                text = "".join(cell.f_text)
                cell.f_text = text
                if attrs.get("t") == "shared" and text.strip() and "si" in attrs:
                    masters.setdefault(attrs["si"], text)
            wanted, removed = [], []
            for cell in cells:
                attrs, text = cell.f_attrs, cell.f_text
                kind = attrs.get("t")
                follower = kind == "shared" and not text.strip()
                # A shared formula's follower holds no text: the group's first cell decides
                # for it. Its own references are shifted, so it is never pinned to cells.
                policy = masters.get(attrs.get("si")) if follower else text
                plan.report["formulas"] += 1
                # A second f: this scan judged the first, LibreOffice computes the last.
                refused = cell.f_twice or (
                    bool(policy and policy.strip()) and not_calculated_here(policy))
                if refused:
                    removed.append(cell)
                    root = _root(cell)
                    if root is not None:
                        plan.roots.setdefault(index, []).append(root)
                cached = bool(cell.v_text and "".join(cell.v_text))
                match = _REF.fullmatch(cell.ref or "")
                if match is not None and not refused:
                    row, col = _position(cell.ref)
                    plan.homes.append((index, row, col, None if follower else policy))
                if cached:
                    plan.report["cached"] += 1
                    continue
                if refused or not (policy and policy.strip()) or kind == "dataTable" \
                        or match is None or not _spliceable(cell):
                    plan.skip(sheet, cell)
                    continue
                wanted.append((cell, holds_ref_error(policy)))
            if wanted or removed:
                plan.parts[index] = (part, xml, wanted, removed)
    return plan


def _recalc_local(data: bytes, recalculator: dict, *, max_bytes: int,
                  max_unpacked_bytes: int, max_cells: int, deadline: Optional[float] = None,
                  written=(), in_worker: bool = False) -> tuple:
    """The recalculation of the package ``data``: (the bytes with the values, the report).
    ``recalculator`` is what `recalc_request` made; ``deadline`` the request's end (None
    in-process: the child gets ``max_s``); ``written`` the ``Sheet!A1`` names of the
    formulas the calling edit wrote. A failure never raises past here, except running out
    of memory: the bytes come back unchanged and the report says why."""
    state = recalculator.get("state")
    if state in _NO_PASS:
        return data, _empty_report(state, reason=recalculator.get("reason", state))
    if state == "failed":
        return data, _empty_report("failed", recalculator.get("engine", ""),
                                   recalculator.get("reason", "busy"))
    engine = recalculator["lane"]
    try:
        plan = _plan(data, engine, max_unpacked_bytes)
    except MemoryError:
        raise
    except Exception:
        return data, _empty_report("failed", engine, "unreadable_file")
    report, refs = plan.report, plan.refs
    report["not_calculated_refs"] = refs
    if report["formulas"] == 0:
        return data, _empty_report("no_formulas", engine)
    if plan.roots or plan.removed_names:
        tainted = _tainted(plan.sheet_index, plan.homes, plan.roots, plan.removed_names)
        for index, (part, xml, wanted, removed) in list(plan.parts.items()):
            sheet = plan.sheets[index][0]
            kept = []
            for cell, has_ref in wanted:
                if tainted is None or (index, *_position(cell.ref)) in tainted:
                    plan.skip(sheet, cell)
                else:
                    kept.append((cell, has_ref))
            plan.parts[index] = (part, xml, kept, removed)
    plan.homes = []
    count = sum(len(wanted) for _p, _x, wanted, _r in plan.parts.values())
    if not count:
        return data, report
    # What the scan decided, for a failure after the child: those cells keep their counts,
    # every wanted cell is pending again.
    excluded, listed_refs = report["not_calculated"], len(refs)

    def failed(reason: str):
        report.update(state="failed", reason=reason, calculated=0, pending=count,
                      not_calculated=excluded, errors=[], errors_more=0)
        del refs[listed_refs:]
        return data, report

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as source:
            copy = calculator_copy(source, frozenset(source.namelist()), plan)
    except MemoryError:
        raise
    except Exception:
        return failed("not_started")
    # The time is taken here, after the scan and the copy, right before the child starts.
    seconds = budget(recalculator, deadline, count)
    if seconds < RECALC_MIN_S:
        return failed("no_time")
    out, why = _run_child(recalculator, copy, seconds, max_bytes, in_worker)
    del copy
    if why:
        return failed(why)
    wanted_cells = {index: (plan.sheets[index][0],
                            {_position(cell.ref) for cell, _ref in wanted})
                    for index, (_p, _x, wanted, _r) in plan.parts.items() if wanted}
    try:
        values, epoch = _values(out, wanted_cells, plan.date1904, max_unpacked_bytes,
                                max_cells)
    except _Unusable:
        return failed("unreadable_result")
    del out, wanted_cells
    written = set(written)
    errors: list = []
    replaced = {}
    for index, (part, xml, wanted, _removed) in plan.parts.items():
        sheet = plan.sheets[index][0]
        cells = []
        for order, (cell, has_ref) in enumerate(wanted):
            raw = values.get((index, *_position(cell.ref)))
            taken = None if raw is None else accepted_value(raw[0], raw[1], epoch)
            if taken is None:
                plan.skip(sheet, cell)
                continue
            if taken == ("e", b"#NAME?") and has_ref:
                taken = ("e", b"#REF!")
            cells.append((cell, taken))
            report["calculated"] += 1
            if taken[0] == "e":
                was = _cell_name(sheet, cell.ref) in written
                errors.append((not was, index, order, sheet, cell.ref,
                               taken[1].decode("ascii"), was))
        if cells:
            replaced[part] = splice(xml, cells)
    result = rezip(data, replaced) if replaced else data
    if len(result) > max_bytes:
        return failed("too_large")
    errors.sort(key=lambda e: e[:3])
    listed = [{"sheet": sheet, "ref": ref, "code": code, "written": was}
              for _first, _i, _o, sheet, ref, code, was in errors if _sheet_ok(sheet)]
    report["errors"] = listed[:ERRORS_LISTED]
    report["errors_more"] = len(errors) - len(report["errors"])
    return result, report


def _recalc_op(data: bytes, request: dict, max_unpacked_bytes: int, max_cells: int, *,
               deadline: Optional[float] = None, in_worker: bool = False) -> tuple:
    """`recalculate_workbook`'s body: the package checked as a full load would check it,
    then `_recalc_local`. Returns (the report and the size, the bytes)."""
    _checked_package(data, "read", max_unpacked_bytes, max_cells)
    out, report = _recalc_local(data, request["recalc"], max_bytes=int(request["max_out"]),
                                max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells,
                                deadline=deadline, in_worker=in_worker)
    return {"report": report, "size": len(out)}, out


# ---- the primitive ---------------------------------------------------------------------------

def recalculate_workbook(path, *, max_bytes: int = OFFICE_OPEN_MAX_BYTES,
                         max_unpacked_bytes: int = XLSX_MAX_UNPACKED_BYTES,
                         max_cells: int = XLSX_MAX_CELLS, queue_key=None) -> WorkbookRecalc:
    """The workbook at ``path`` with a value for every formula that has none, computed by
    LibreOffice in the workbook worker (one request of the ``workbook`` queue, as an edit),
    written into the file's own bytes; a value the file holds is never overwritten. It writes
    no file: the caller writes ``data``.

    The calculator is the setting ``workbook_recalc`` (``auto``: LibreOffice in a throwaway
    container of the document service's image, else a LibreOffice installed here;
    ``container``; ``host``; ``off``). Without one the state says so (``unavailable``,
    ``off``) and ``data`` is the file as read. A failed calculation is a state (``failed``),
    never an exception. Raises what `vaf.read_workbook` raises for the file:
    `OfficeFileUnreadable`, `vaf.QueueBusy`, `vaf.ReaderUnavailable`, ImportError naming
    ``vaf[docs]`` without openpyxl, and the OSError of reading it."""
    import hashlib
    _import_openpyxl()
    from vaf.core import workbook_pool
    held: dict = {}

    def read(source) -> bytes:
        data = source()
        held["revision"] = hashlib.sha256(data).hexdigest()
        return data

    with _package_reader(path, max_bytes) as package:
        with recalc_slot(recalc_request(True)) as recalculator:
            if "lane" not in recalculator:
                data = read(package)
                if recalculator["state"] == "failed":
                    report = _empty_report("failed", recalculator["engine"],
                                           recalculator["reason"])
                else:
                    report = _empty_report(recalculator["state"],
                                           reason=recalculator["reason"])
                return from_report(report, data, held["revision"])
            request = {"recalc": recalculator, "max_out": int(max_bytes)}
            if not workbook_pool.isolated():
                answer, out = _recalc_op(read(package), request, max_unpacked_bytes,
                                         max_cells)
                report = answer["report"]
            else:
                report, out = workbook_pool.recalc_package(
                    lambda: read(package), request, max_unpacked_bytes=max_unpacked_bytes,
                    max_cells=max_cells, queue_key=queue_key)
    return from_report(report, out, held.get("revision"))
