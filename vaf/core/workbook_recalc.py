# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Recalculating a workbook's formulas after a save: LibreOffice computes, VAF writes only the
values into its own file.

Every openpyxl save writes each formula with an empty value and sets ``fullCalcOnLoad="1"``
(measured: ``<v>5</v>`` becomes empty), so every reader that does not calculate (the
viewer, `workbook_text`, a phone's preview) shows formula cells empty until Excel or
LibreOffice opens the file. `recalculate_workbook` and the pass `edit_workbook` runs after
its save fill those values, and a calculated read (``calculate="on"`` of `read_workbook` and
`workbook_text`, vaf/core/workbook_calc_cache.py) runs the same pass, `_recalculate_package`,
for the viewer and the agent's readers, keeping the bytes in memory instead of writing them:

1. **LibreOffice reads only what openpyxl wrote** (content disarm and reconstruction,
   `prepare`). The calculator's copy is never made from the person's bytes: it is the
   workbook as openpyxl modelled it, saved by openpyxl. For an edit that is the edit's own
   workbook after its save; a file VAF did not save is loaded in the worker after the
   package checks, as a full read loads it. The copy keeps what the values need (cells,
   merges, tables, filters, names, the calculation settings) and drops the rest (charts,
   images, comments, validations, conditional formats, hyperlinks, scenarios, protection,
   print settings, pivot tables, external links, macros, chartsheets, custom properties,
   the file's theme, the tables' column formulas). Then the saved copy is checked against
   a fixed allowlist (`_check_copy`) and not sent when it holds anything else
   (``refused_copy``): the clean-up is a list of what is known, the allowlist the boundary
   for what is not. LibreOffice's folder lies where its path names no account
   (`workbook_worker.neutral_temp`), so a ``CELL("filename")`` the judge missed would show
   no personal path; where there is no such folder (Windows, or no private temporary
   folder) the host lane takes no workbook with a formula or defined name that contains
   the letters cell or info.
2. **Judged on that model.** A formula that refers to another workbook, a pivot table
   (``GETPIVOTDATA``), reads the machine it runs on (``CELL``, ``INFO``), or would fetch or
   run something (`workbook_edit.REFUSED_FUNCTIONS`) is not calculated here: it is cleared
   in the copy (an array formula with its whole range), and so is a defined name holding
   one; the person's file keeps them. Every formula that may depend on one gets no value
   either: its references are read with the tokenizer, and one it cannot pin to cells (a
   name, ``INDIRECT``, ``OFFSET``, a 3D or structured reference, an unknown sheet, a
   qualified call, a call of a removed name) counts as dependent. A call is read as
   LibreOffice reads it (`_calls`: a name, spaces and a bracket is a call), with one judge
   for cells and defined names. With a chart sheet in the workbook, a call of ``SHEET`` or
   ``SHEETS``, in a cell or a name, is cleared too (the copy numbers worksheets only).
   This work is bounded (`DEPENDENCY_WORK`, charged by formula length before the tokenizer
   runs) and looks at the request's clock; past either the pass stops (``too_complex``,
   ``no_time``), no value is written, and an edit stands.
3. **The write-in reads the person's file** (`_write_plan`, an expat scan, never a regular
   expression): a formula cell without a value gets the value of the same sheet and cell
   only when its formula, as this scan reads it (a shared formula's follower translated as
   openpyxl translates it), is exactly the formula calculated there. A cell with a second
   ``f``, an element inside or beside its ``f``, or a formula the two readings disagree on
   gets nothing, and neither does a formula that may depend on such a cell (an array
   formula with its whole range). A sheet's id is read as openpyxl reads it.
4. ``soffice --headless --convert-to xlsx`` runs in a throwaway container of the document
   service's image (``RECALC_IMAGE``, no network, its own memory cap, read-only, every
   capability dropped: the first boundary) or, without Docker, as a LibreOffice installed
   on this computer (`run_soffice`): a local process under the worker's limits with a fresh
   profile and its temporary files in a private folder, but with this account's file and
   network access. LibreOffice's own file is read for values and thrown away: it rewrites
   styles, row heights, number formats and formula text (``FALSE`` becomes ``FALSE()``,
   ``#REF!`` becomes ``#ref!``), measured, so it never reaches the person.
5. The values are written into the person's bytes: each wanted cell gets its ``v`` and
   ``t``, every other byte of the part and every other zip member (with its own
   compression) is copied as it was. ``fullCalcOnLoad`` stays, so Excel and LibreOffice
   still recalculate on opening and show their own result.

The body runs in the workbook worker (vaf/core/workbook_worker.py), inside the request that
saved the file: the child is the worker's child, in its process group on POSIX and in its
job on Windows, so the worker's kill ends it. With ``workbook_workers`` 0 it runs in this
process, the child in a session of its own. At most `RECALC_CHILDREN` LibreOffice children
run at once per process (`soffice_slot`, shared with the document preview): the workbook
admission counts the worker, not its child.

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
                                     _load_workbook, _not_utf8, _package_reader,
                                     read_at_most)

__all__ = ["DEFAULT_RECALC", "ERROR_CODES", "FormulaError", "RECALC_IMAGE",
           "RECALC_REASON_CODES", "REASONS", "WorkbookRecalc", "find_recalculator",
           "find_soffice", "prepare", "recalculate_workbook", "run_soffice", "soffice_slot"]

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
# LibreOffice children side by side in one process (a recalculation's or the document
# preview's), and how long a recalculation waits for a turn before it saves without the pass
# ("busy"): each child is a container of up to the
# worker's memory cap and one CPU, or a local LibreOffice of up to 457 MB measured, which
# the workbook admission (it counts the worker) does not reserve.
RECALC_CHILDREN = 2
RECALC_WAIT_S = 10
# How long a found (or missing) calculator is remembered in this process.
DISCOVERY_TTL_S = 60
# What a report lists: errors and the refs left without a value.
ERRORS_LISTED = 200
REFS_LISTED = 50
# The work before the child may take, in units of about 2 microseconds (measured: the
# tokenizer reads a formula in about 18 microseconds plus 2 per character): a formula read
# for its references costs 10 plus its length, every visit and every rectangle compared 1,
# every cell a clear looks at 1. Past it the pass stops (``too_complex``) and no value is
# written; the request's deadline is checked on the way (``no_time``).
DEPENDENCY_WORK = 4_000_000
_CHECK_EVERY = 16_384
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
    "too_complex": ("the formulas were too many or too long for VAF to check within its "
                    "limit which of them it may calculate"),
    "refused_copy": ("the calculator was not given this workbook, because it holds something "
                     "VAF does not hand to the calculator"),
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
    from vaf.core.platform import Platform
    found = Platform.which("soffice") or Platform.which("libreoffice")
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
    longest time, and what the request keeps after it), ``strict`` (the host lane where
    `workbook_worker.neutral_temp` finds no neutral folder, which is where this process
    makes the worker's: `prepare` then takes no workbook with a formula or defined name
    holding the letters cell or info);
    None when ``mode`` (the setting by default) is ``off`` or no calculator is present."""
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
    from vaf.core.workbook_worker import neutral_temp
    return {"lane": lane, "argv": argv, "env": _child_env(lane), "name": name,
            "max_s": RECALC_MAX_S, "reserve_s": RECALC_RESERVE_S,
            "strict": lane == "host" and neutral_temp() is None}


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


def _new_job(in_worker: bool) -> tuple:
    """(whether the child needs a job, the kill-on-close job made for it before it starts,
    or None). Made first, so a child that would have no job is never started."""
    if not _use_job(in_worker):
        return False, None
    from vaf.core import win_job
    try:
        return True, win_job.create_job(kill_on_close=True) or None
    except Exception:
        return True, None


def _held(proc, job) -> bool:
    """``proc`` put into ``job``, right after its start. NAMED BOUNDARY: the child runs for
    the moment between its start and this assignment outside the job; a process it starts
    in that moment is not held. When the assignment fails the child is killed and the job
    closed, so the caller answers ``not_started``."""
    from vaf.core import win_job
    try:
        if win_job.assign(job, proc):
            return True
    except Exception:
        pass
    _finish(proc, False, None, killed=True)
    win_job.close(job)
    return False


def _exited_unreaped(held) -> Optional[bool]:
    """Through psutil, which reads a process's state without reaping it: True once ``held``
    is a zombie (exited, its id still reserved), None when it is gone or its id names
    another process now (reaped elsewhere; `Process.is_running` compares the start time),
    False while it runs."""
    import psutil
    try:
        if not held.is_running():
            return None
        return held.status() == psutil.STATUS_ZOMBIE
    except psutil.ZombieProcess:
        return True
    except psutil.NoSuchProcess:
        return None


# A snapshot that could not be taken (psutil missing, access refused): the id is trusted as
# the child's, so a live child is still waited for by its id and its group still ended.
_UNKNOWN = object()


def _load_psutil():
    """psutil, imported before the child starts (the first import takes about 10 ms, which
    would otherwise lie between the start and the snapshot); None when it cannot be."""
    try:
        import psutil
        return psutil
    except Exception:
        return None


def _snapshot(proc):
    """The child's identity through psutil (its id and its start time), taken right after
    ``Popen`` returned, while the id names this process's own child. None on Windows (the
    job holds what it started), and when the child is already gone (``NoSuchProcess``) or
    has another parent; `_UNKNOWN` when psutil cannot read it, so the child is then treated
    as before any snapshot existed: waited for and its group ended by its id. The wait and
    the group kill ask the snapshot again (`_same`): an embedding program that ignores
    SIGCHLD has its children reaped by the system, and its own next child can get the id,
    on either wait (``os.waitid`` reports any child of this process by that id). NAMED
    BOUNDARIES: the id can change hands between ``Popen`` returning and this read
    (microseconds, psutil being imported already), and psutil's start time on Linux counts
    clock ticks of 10 ms, so a process that got the id within the tick the child started
    in reads as the child; a LibreOffice run takes seconds. A ``pidfd`` (Linux) would make
    the identity exact; it is not used, as it would be a second path for one platform."""
    if os.name != "posix":
        return None
    psutil = _load_psutil()
    if psutil is None:
        return _UNKNOWN
    try:
        held = psutil.Process(proc.pid)
        return held if held.ppid() == os.getpid() else None
    except psutil.NoSuchProcess:
        return None
    except Exception:
        return _UNKNOWN


def _same(held) -> bool:
    """Whether the id in ``held`` still names that process (`Process.is_running` compares
    the id and the start time; a zombie of it still counts). True for `_UNKNOWN`, and when
    psutil cannot answer, so a child is never given up for want of a reading."""
    if held is None:
        return False
    if held is _UNKNOWN:
        return True
    try:
        return held.is_running()
    except Exception:
        return True


def _wait_unreaped(proc, timeout_s: float, stop: Optional[threading.Event] = None,
                   held=None) -> bool:
    """Whether ``proc`` exited within ``timeout_s`` (or ``stop`` was set first: False). On
    POSIX it is left unreaped (a zombie) while it is waited for, so its id still names its
    process group for the group kill after it: with ``os.waitid`` (``WNOWAIT``) where Python
    has it, otherwise (Python before 3.13 on macOS) by reading the state of ``held``, the
    child's `_snapshot`, through psutil. When the process was reaped elsewhere (SIGCHLD
    ignored by the embedding program: ``waitid`` raises ChildProcessError; the snapshot no
    longer names that process, which is asked before every ``waitid``, since ``waitid``
    looks up the id and would report a child that got it since; or there is no snapshot) it
    is marked as reaped. Whether a group may be signalled is decided at the kill
    (`_signal`), by the same snapshot. Without a reading (`_UNKNOWN`) the id is trusted:
    ``waitid`` by the id, or, without ``waitid``, a wait that reaps the child, so a timeout
    still ends its group but a clean exit's leftovers stay. On Windows the wait reaps it;
    the job holds what it started."""
    end = time.monotonic() + max(0.0, timeout_s)
    posix = os.name == "posix"
    nonreaping = posix and hasattr(os, "waitid")
    reaping = not posix or (not nonreaping and held is _UNKNOWN)
    while True:
        if posix and not _same(held):
            proc.returncode = 0
            return True
        if reaping:
            try:
                proc.wait(timeout=0.02)
                return True
            except subprocess.TimeoutExpired:
                pass
        elif nonreaping:
            try:
                if os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                    return True
            except ChildProcessError:
                # Popen.wait's own rule for a child reaped elsewhere.
                proc.returncode = 0
                return True
        else:
            state = _exited_unreaped(held)
            if state is None:
                proc.returncode = 0
                return True
            if state:
                return True
        if stop is not None and stop.is_set():
            return False
        if time.monotonic() >= end:
            return False
        if not reaping:
            time.sleep(0.02)


def _signal(proc, in_worker: bool, job=None, held=None) -> None:
    """Kill the child and what it started, without reaping it: its job on Windows outside a
    worker; its own process group on POSIX outside a worker, only while its id still names
    the child of the snapshot ``held`` (`_same`: its id is reserved while it is unreaped,
    but an embedding program that ignores SIGCHLD lets the system reap it and give the id
    away); in a worker the child itself, and the worker ends its group once it has answered
    (`_LEFT_RUNNING`). NAMED BOUNDARY: the id can still change hands between ``Popen``
    returning and the snapshot, and between `_same` and the kill (microseconds, and only
    when SIGCHLD is ignored)."""
    if job is not None:
        from vaf.core import win_job
        win_job.terminate(job, 1)
        return
    if os.name == "posix" and not in_worker:
        if proc.returncode is None and _same(held):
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


def _finish(proc, in_worker: bool, job=None, killed: bool = False, held=None) -> None:
    """End the child for good and reap it. Killed, it goes with all it started; ended by
    itself outside a worker on POSIX, what it left in its group goes too (the group kill
    runs before the reap). In a worker on POSIX the worker ends its whole group once it has
    answered (`_LEFT_RUNNING`), after every child, since LibreOffice can leave a process
    behind whether it was killed or ended by itself."""
    if in_worker and os.name == "posix":
        _LEFT_RUNNING[0] = True
    if killed or (os.name == "posix" and not in_worker):
        _signal(proc, in_worker, job, held)
    if os.name == "posix" and proc.returncode is None and not _same(held):
        # The id no longer names the child: waiting by it could reap another process that
        # got it (a child of the embedding program), so the child counts as reaped.
        proc.returncode = 0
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
    job made before it starts (without one it is never started), ended on a timeout. NAMED
    BOUNDARY: the process has this account's file and network access; the container lane is
    the sandbox. Its output text is never read."""
    import shutil
    from pathlib import Path

    from vaf.core.workbook_worker import allowlist_env, neutral_temp
    try:
        folder = Path(tempfile.mkdtemp(prefix="vaf-soffice-",
                                       dir=os.getcwd() if in_worker else neutral_temp()))
    except OSError:
        return b"", "not_started"
    proc = job = held = None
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
        needed, job = _new_job(in_worker)
        if needed and job is None:
            # Windows outside a worker: without a job nothing would end what LibreOffice
            # starts, so it is never started.
            return b"", "not_started"
        argv = list(program) + ["-env:UserInstallation=" + profile.as_uri(), "--headless",
                                "--norestore", "--convert-to", convert_to, "--outdir",
                                str(result), str(given)]
        if os.name == "posix":
            _load_psutil()   # imported now, so the snapshot follows the start at once
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, cwd=str(folder), env=child_env,
                                    close_fds=True, **_popen_kwargs(in_worker))
        except OSError:
            if job is not None:
                from vaf.core import win_job
                win_job.close(job)
            return b"", "not_started"
        held = _snapshot(proc)
        if job is not None and not _held(proc, job):
            done = True
            return b"", "not_started"
        exited = _wait_unreaped(proc, timeout_s, held=held)
        _finish(proc, in_worker, job, killed=not exited, held=held)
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
                out = read_at_most(fh, max_bytes)
        except OSError:
            return b"", "no_result"
        if len(out) > max_bytes:
            return b"", "too_large"
        return out, ""
    finally:
        if proc is not None and not done:
            _finish(proc, in_worker, job, killed=True, held=held)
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
    if reason in ("busy", "unreadable_file", "refused_copy") and report["formulas"] != 0:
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


# ---- the worker side: reading the original for the write-in ---------------------------------

# The relationships namespace openpyxl reads a sheet's id in (the transitional one; it drops
# every other namespaced attribute).
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class _Cell:
    """One formula cell of a worksheet part, as byte positions in the part."""

    __slots__ = ("start", "tag_end", "end", "prefix", "ref", "depth", "f_start",
                 "f_tag_end", "f_end", "f_text", "f_attrs", "f_seen", "odd", "v_start",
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
        # A second f, or an element inside the f: readers disagree on its formula.
        self.odd = False
        self.v_start = self.v_tag_end = self.v_end = None
        self.v_text: Optional[list] = None


class _Scan:
    """One worksheet part of the person's file read with expat, for the write-in: every
    formula cell under ``row`` with the byte positions of its start tag, its ``f``, its
    ``v`` and its end. Every event reports where it starts (`CurrentByteIndex`); a start
    tag ends where the next event starts, an element's end tag where the event after it
    starts, and an empty element's end is reported after its tag. A cell whose formula
    readers can read differently (a second ``f``, an element inside the ``f``, any element
    beside it but ``v`` and ``is``) is marked ``odd`` and gets no value."""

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
        if self.inside == "f":
            cell.odd = True
        self.inside = None
        if depth != cell.depth + 1:
            return
        if local == "f":
            if cell.f_seen:
                cell.odd = True
                return
            cell.f_seen, cell.f_start, cell.f_attrs, self.inside = True, index, attrs, "f"
            self.pending.append((cell, "f_tag_end"))
        elif local == "v" and cell.v_start is None:
            cell.v_start, cell.v_text, self.inside = index, [], "v"
            self.pending.append((cell, "v_tag_end"))
        elif local != "is":
            # Alternate content, an extension or anything else beside the formula: another
            # reader may take its formula from there.
            cell.odd = True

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


def _rels_of(zf: zipfile.ZipFile, names, part: str) -> list:
    """The relationships of ``part`` as dicts: ``type``, ``role`` (the last segment of the
    type), ``id``, ``target`` (as written), ``external`` and ``path`` (the target part,
    resolved against the part's folder). A relationships part that holds one Id twice is
    refused: readers disagree on which one wins, so which part a sheet's values belong to
    would be in doubt."""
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
                      # openpyxl leaves exactly "External" unresolved, any other
                      # spelling it resolves as a part of the package.
                      "external": attrs.get("TargetMode") == "External"})

    _parse_small(zf.read(rels), start)
    ids = [rel["id"] for rel in found]
    if len(set(ids)) != len(ids):
        raise OfficeFileUnreadable("not a valid Excel file")
    return found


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


def _sheets(zf: zipfile.ZipFile, names, workbook: Optional[str]) -> list:
    """[(sheet name, worksheet part)] for the sheets of the person's file whose worksheet
    relationship resolves, in workbook order. Read as openpyxl reads them: only a ``sheet``
    child of the workbook's ``sheets`` child (one ``sheets``; a ``sheet`` anywhere else, in
    an extension say, is none), its id the transitional relationships namespace's ``id``
    (matched whole, whatever its prefix), else an ``id`` without a namespace. So a sheet
    name maps to the part the model loaded for it."""
    if workbook is None:
        return []
    targets = {rel["id"]: rel["path"] for rel in _rels_of(zf, names, workbook)
               if rel["role"] == "worksheet" and not rel["external"]}
    sheets = []
    path: list = []
    lists = [0]

    def start(name, attrs):
        local = name.rpartition(" ")[2]
        path.append(local)
        if len(path) == 2 and local == "sheets":
            lists[0] += 1
        if len(path) != 3 or path[1] != "sheets" or local != "sheet":
            return
        rid = attrs.get(_REL_NS + " id", attrs.get("id"))
        part = targets.get(rid)
        if part in names and "name" in attrs:
            sheets.append((attrs["name"], part))

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _name: path.pop()
    parser.StartDoctypeDeclHandler = _Scan.refuse
    parser.EntityDeclHandler = _Scan.refuse
    try:
        parser.Parse(zf.read(workbook), True)
    except expat.ExpatError as e:
        raise OfficeFileUnreadable("not a valid Excel file") from e
    if lists[0] > 1:
        # Two sheet lists: which one a reader takes is in doubt.
        raise OfficeFileUnreadable("not a valid Excel file")
    return sheets


# ---- the worker side: what is not calculated here --------------------------------------------

def _prechecked(text: str) -> bool:
    """Whether a formula may hold what `not_calculated_here` refuses, by its text alone:
    a bracket, a pipe, or the name of a host or refused function in any case, also as the
    upper case of a lookalike letter (``ı`` upper-cases to ``I``, so ``ıNFO(`` reads as
    ``INFO(`` to a reader that upper-cases names)."""
    from vaf.core.workbook_edit import REFUSED_FUNCTIONS
    for low in {text.casefold(), text.upper().casefold()}:
        if ("[" in low or "|" in low
                or any(name.lower() in low for name in _HOST_FUNCTIONS)
                or any(name.lower() in low for name in REFUSED_FUNCTIONS)):
            return True
    return False


def _calls(tokens: list) -> list:
    """(token index, qualifier, name) of every function call in openpyxl's ``tokens`` as
    LibreOffice reads a call: a function token, and also a name followed by white space and
    a bracket. The tokenizer reads ``CELL ("filename")`` as an operand, white space and a
    bracket; LibreOffice computes it as a call of ``CELL`` (measured: with no separator or
    with ASCII spaces, one or several, it gave its own folder; tab, line breaks, NBSP,
    U+3000, U+2028 and a zero-width space gave no call)."""
    from vaf.core import workbook_edit as we
    found = []
    for index, token in enumerate(tokens):
        if token.type == "FUNC" and token.subtype == "OPEN" and token.value.endswith("("):
            found.append((index, *we._function_name(token.value)))
        elif token.type == "OPERAND" and token.subtype == "RANGE":
            after = index + 1
            while after < len(tokens) and tokens[after].type == "WHITE-SPACE":
                after += 1
            if after > index + 1 and after < len(tokens) \
                    and tokens[after].type == "PAREN" and tokens[after].subtype == "OPEN":
                found.append((index, *we._function_name(token.value + "(")))
    return found


def _read_cost(text: str) -> int:
    """What reading ``text`` with openpyxl's tokenizer costs in `_Work` units (about 2
    microseconds): 10, one a character, and one for every 8 brackets its bracket groups scan
    (`workbook_edit._bracket_work`: a group read scans the brackets in the rest of the
    formula, about 0.19 microseconds each, measured), so many structured references cannot
    outrun the bound."""
    from vaf.core.workbook_edit import _bracket_work
    _groups, scanned = _bracket_work("=" + text) if "[" in text else (0, 0)
    return 10 + len(text) + scanned // 8


def not_calculated_here(text: str) -> bool:
    """Whether a formula (a cell's or a defined name's text) refers to another workbook or a
    pivot table, reads the machine it runs on (``CELL``, ``INFO``), or would fetch or run
    something: a text check first (`_prechecked`), then one pass of openpyxl's tokenizer
    over the formulas it lets through, with the formula policy's own readings
    (vaf/core/workbook_edit.py) and LibreOffice's reading of a call (`_calls`: a name, white
    space and a bracket is a call). A formula the tokenizer cannot read counts as such."""
    from vaf.core import workbook_edit as we
    if not _prechecked(text):
        return False
    try:
        tokens = we._tokens("=" + text)
    except Exception:
        return True
    for _index, lead, name in _calls(tokens):
        base = we._base_name(name)
        if "!" in name or base in we.REFUSED_FUNCTIONS or base in _HOST_FUNCTIONS:
            return True
        try:
            we._check_qualifiers(lead)
        except ValueError:
            return True
    for token in tokens:
        if token.type == "OPERAND" and token.subtype == "RANGE":
            value = token.value
            try:
                we._check_qualifiers(value)
            except ValueError:
                return True
            match = we._OPERAND.fullmatch(value)
            base = we._base_name(match.group("body") if match else value)
            if base in we.REFUSED_FUNCTIONS or base in _HOST_FUNCTIONS:
                return True
    return False


# A function whose result is a sheet's position or the number of sheets: the copy holds
# the worksheets only, so with a chart sheet dropped it would compute another number. The
# pattern is only the text check; `reads_position` confirms a call.
_POSITION_CALL = re.compile(r"(?<![a-z0-9_.])(?:_xlfn\.)?sheets?\s*\(")


def reads_position(text: str) -> bool:
    """Whether a formula calls ``SHEET`` or ``SHEETS`` (with or without ``_xlfn.``, with or
    without spaces before the bracket); the same text inside a string is no call. A formula
    the tokenizer cannot read counts as one."""
    from vaf.core import workbook_edit as we
    if not _POSITION_CALL.search(text.casefold()):
        return False
    try:
        tokens = we._tokens("=" + text)
    except Exception:
        return True
    return any(we._base_name(name) in ("SHEET", "SHEETS") for _i, _lead, name in _calls(tokens))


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
    does not know (LibreOffice matches sheet names more widely than `_sheet_key`), a
    function called through a qualifier, a call of a removed defined name
    (``removed_names``: upper-cased name -> the scopes it was removed in, None for the
    workbook, a sheet index for a sheet's own), or a text the tokenizer cannot read."""
    from vaf.core import workbook_edit as we
    try:
        tokens = we._tokens("=" + text)
    except Exception:
        return None
    areas = []
    called = set()
    for index, lead, name in _calls(tokens):
        called.add(index)
        base = we._base_name(name)
        if base in _DYNAMIC_FUNCTIONS or lead or "!" in name:
            return None
        scopes = (removed_names or {}).get(base)
        if scopes and (None in scopes or home in scopes):
            return None
    for index, token in enumerate(tokens):
        if index in called:
            continue
        if token.type == "OPERAND" and token.subtype == "RANGE":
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


class _NoPass(Exception):
    """The pass stops before the child, with a reason code of `REASONS`: no value is
    written and an edit stands."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _Work:
    """The work before the child, counted against `DEPENDENCY_WORK` (``too_complex`` past
    it) and timed against ``end`` (a monotonic time; ``no_time`` past it, checked every
    `_CHECK_EVERY` units and whenever `check` is called)."""

    def __init__(self, end: Optional[float] = None):
        self.used = 0
        self.end = end
        self._next = _CHECK_EVERY

    def charge(self, units: int = 1) -> None:
        self.used += units
        if self.used > DEPENDENCY_WORK:
            raise _NoPass("too_complex")
        if self.used >= self._next:
            self._next = self.used + _CHECK_EVERY
            self.check()

    def check(self) -> None:
        if self.end is not None and time.monotonic() > self.end:
            raise _NoPass("no_time")


def _work_end(recalculator: dict, deadline: Optional[float]) -> Optional[float]:
    """When the work before the child must stop: by then the child could not get
    `RECALC_MIN_S` after the calculator's reserve anyway (`budget`)."""
    if deadline is None:
        return None
    return deadline - float(recalculator.get("reserve_s", RECALC_RESERVE_S)) - RECALC_MIN_S


def _meets(area: tuple, rect: tuple) -> bool:
    """Whether a reference area (sheet, min col, min row, max col, max row) meets a removed
    rectangle (min row, min col, max row, max col) on the same sheet."""
    _sheet, min_col, min_row, max_col, max_row = area
    top, left, bottom, right = rect
    return min_row <= bottom and top <= max_row and min_col <= right and left <= max_col


def _tainted(sheet_index: dict, homes: list, roots: dict,
             removed_names: Optional[dict] = None, work: Optional[_Work] = None) -> set:
    """The formula cells that may depend on a removed one: ``homes`` are (sheet, row, col,
    text, output rectangle) of the formulas left in (text None for one never pinned to
    cells; the rectangle is an array formula's whole range, else the cell), ``roots`` the
    removed rectangles by sheet ({sheet: [(min row, min col, max row, max col)]}).
    Dependence passes on through any number of formulas, from a tainted array formula
    through its whole range. Each formula waits, with only the areas it reads there, under
    every sheet it reads, so a round visits only the formulas reading a sheet that changed.
    Every formula read (10 plus its length: the tokenizer's cost), every visit (a tainted
    one skipped included) and every rectangle compared counts against ``work``; past its
    bound or its time `_NoPass` is raised and the caller writes no value."""
    work = work if work is not None else _Work()
    tainted: set = set()
    frontier: dict = {sheet: list(rects) for sheet, rects in roots.items() if rects}
    waiting: dict = {}
    for sheet, row, col, text, rect in homes:
        # Charged before the tokenizer runs, so one long formula cannot outrun the bound.
        work.charge(_read_cost(text) if text else 10)
        areas = references(text, sheet, sheet_index, removed_names) \
            if text is not None else None
        if areas is None:
            tainted.add((sheet, row, col))
            frontier.setdefault(sheet, []).append(rect)
            continue
        item = [(sheet, row, col), rect, False]
        by_sheet: dict = {}
        for area in areas:
            by_sheet.setdefault(area[0], []).append(area)
        for area_sheet, own in by_sheet.items():
            waiting.setdefault(area_sheet, []).append((item, own))
    while frontier:
        found: dict = {}
        for sheet, rects in frontier.items():
            for item, own in waiting.get(sheet, ()):
                work.charge()
                if item[2]:
                    continue
                hit = False
                for area in own:
                    for rect in rects:
                        # Each comparison as it runs: a search that stops at its first
                        # match is charged for that one.
                        work.charge()
                        if _meets(area, rect):
                            hit = True
                            break
                    if hit:
                        break
                if hit:
                    item[2] = True
                    position = item[0]
                    tainted.add(position)
                    found.setdefault(position[0], []).append(item[1])
        frontier = found
    return tainted


# ---- the worker side: the copy LibreOffice gets (rebuilt by openpyxl) -------------------------

class _Prepared:
    """What the calculation runs on: the copy openpyxl wrote, and what was decided on its
    model. ``formulas`` maps (sheet title, row, col) to the formula text LibreOffice
    computes there (without "="; None for a data table), ``rects`` an array formula's
    position to its whole range; ``refused`` and ``tainted`` hold the positions that get no
    value. An empty ``copy`` means the model holds no formula."""

    def __init__(self, work: Optional[_Work] = None):
        self.copy = b""
        self.titles: list = []
        self.formulas: dict = {}
        self.rects: dict = {}
        self.refused: set = set()
        self.tainted: set = set()
        self.date1904 = False
        self._work = work if work is not None else _Work()
        self._sheet_index: dict = {}
        self._homes: list = []
        self._roots: dict = {}
        self._removed: dict = {}

    def tainted_with(self, more: dict) -> set:
        """`tainted` with ``more`` ({sheet title: [rectangles]}) also removed: the formulas
        that may depend on those positions too. Counted on the same work as the
        preparation (`_NoPass` past its bound or time)."""
        index = {title: number for number, title in enumerate(self.titles)}
        roots = {sheet: list(rects) for sheet, rects in self._roots.items()}
        for title, rects in more.items():
            roots.setdefault(index[title], []).extend(rects)
        found = _tainted(self._sheet_index, self._homes, roots, self._removed, self._work)
        return {(self.titles[s], r, c) for s, r, c in found}

    def release(self) -> bytes:
        """The copy, with everything else let go: the caller may still hold this object
        while LibreOffice runs and its values are read."""
        copy = self.copy
        self.copy, self.formulas, self.rects = b"", {}, {}
        self.refused, self.tainted = set(), set()
        self._sheet_index, self._homes, self._roots, self._removed = {}, [], {}, {}
        return copy


def _formula_of(cell) -> tuple:
    """(text without "=", output rectangle) of an openpyxl formula cell; text None for a
    data table."""
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
    from vaf.core.workbook_edit import parse_range
    value = cell._value
    rect = (cell.row, cell.column, cell.row, cell.column)
    if isinstance(value, DataTableFormula):
        return None, rect
    if isinstance(value, ArrayFormula):
        text = value.text or ""
        if value.ref:
            try:
                area = parse_range(value.ref)
                rect = (area.min_row, area.min_col, area.max_row, area.max_col)
            except ValueError:
                pass
    else:
        text = str(value)
    return (text[1:] if text.startswith("=") else text), rect


def _clear(ws, rect: tuple, work: _Work) -> None:
    """Every stored cell in ``rect`` left empty, no cell made for an empty position: a
    small rectangle by its own positions (one cell is one lookup), a large one by the
    sheet's stored cells, whichever is fewer; each position or cell looked at counts."""
    top, left, bottom, right = rect
    cells = ws._cells
    area = (bottom - top + 1) * (right - left + 1)
    if area <= len(cells):
        work.charge(area)
        for row in range(top, bottom + 1):
            for col in range(left, right + 1):
                cell = cells.get((row, col))
                if cell is not None:
                    cell.value = None
        return
    work.charge(len(cells))
    for key in [key for key in cells if top <= key[0] <= bottom and left <= key[1] <= right]:
        cells[key].value = None


# What the copy may hold, after openpyxl's save (measured on a workbook with a table, an
# auto filter, print areas and titles, merges, protection, page setup, header and footer,
# breaks, sheet and workbook names, a chart sheet, a comment and a validation; see
# `_check_copy`). Anything else and the copy is not sent.
_COPY_MEMBERS = frozenset({
    "[Content_Types].xml", "_rels/.rels", "docProps/app.xml", "docProps/core.xml",
    "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/styles.xml", "xl/theme/theme1.xml"})
_COPY_NUMBERED = re.compile(r"xl/worksheets/sheet[1-9][0-9]{0,4}\.xml"
                            r"|xl/worksheets/_rels/sheet[1-9][0-9]{0,4}\.xml\.rels"
                            r"|xl/tables/table[1-9][0-9]{0,5}\.xml")
_COPY_CHILDREN = {
    "workbook": frozenset({"workbookPr", "bookViews", "sheets", "definedNames", "calcPr"}),
    "worksheet": frozenset({"sheetPr", "dimension", "sheetViews", "sheetFormatPr", "cols",
                            "sheetData", "autoFilter", "mergeCells", "pageMargins",
                            "tableParts"}),
    "table": frozenset({"autoFilter", "tableColumns", "tableStyleInfo"}),
}
_COPY_RELS = {"_rels/.rels": frozenset({"officeDocument", "core-properties",
                                        "extended-properties"}),
              "xl/_rels/workbook.xml.rels": frozenset({"worksheet", "styles", "theme"})}
_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_OOXML = "application/vnd.openxmlformats-"
# The content type of each member the copy may hold (openpyxl's own manifest), and of the
# two default extensions.
_COPY_TYPES = {
    "rels": _OOXML + "package.relationships+xml", "xml": "application/xml",
    "xl/workbook.xml": _OOXML + "officedocument.spreadsheetml.sheet.main+xml",
    "xl/styles.xml": _OOXML + "officedocument.spreadsheetml.styles+xml",
    "xl/theme/theme1.xml": _OOXML + "officedocument.theme+xml",
    "docProps/core.xml": _OOXML + "package.core-properties+xml",
    "docProps/app.xml": _OOXML + "officedocument.extended-properties+xml",
    "xl/worksheets/": _OOXML + "officedocument.spreadsheetml.worksheet+xml",
    "xl/tables/": _OOXML + "officedocument.spreadsheetml.table+xml",
}


def _copy_type(name: str) -> Optional[str]:
    """The content type a member of the copy must have."""
    return _COPY_TYPES.get(name) or _COPY_TYPES.get(name.rpartition("/")[0] + "/")


def _check_copy(copy: bytes) -> None:
    """The copy against a fixed allowlist, fail closed: its members, the children of the
    workbook, of every worksheet and of every table (a table column holds no child, so no
    column formula), every relationship's type (a worksheet relates to tables only) and
    target mode, the content types and their values, and the theme (openpyxl's own).
    Whatever openpyxl may write that is not on the list (a model feature the clean-up does
    not know, or the writer of another openpyxl release) stops the pass with
    ``refused_copy``: nothing unknown reaches LibreOffice and no value is written. The
    person's workbook is fine; it is VAF's own copy that is not sent."""
    from openpyxl.writer.theme import theme_xml

    def refuse():
        raise _NoPass("refused_copy")

    with zipfile.ZipFile(io.BytesIO(copy)) as zf:
        names = zf.namelist()
        if len(set(names)) != len(names):
            refuse()
        for name in names:
            if name not in _COPY_MEMBERS and not _COPY_NUMBERED.fullmatch(name):
                refuse()
        theme = zf.read("xl/theme/theme1.xml")
        if theme != (theme_xml.encode("utf-8") if isinstance(theme_xml, str) else theme_xml):
            refuse()
        for name in names:
            if name.endswith(".rels"):
                allowed = _COPY_RELS.get(name, frozenset({"table"}))

                def rel(tag, attrs, allowed=allowed):
                    if tag.rpartition(" ")[2] != "Relationship":
                        return
                    kind = (attrs.get("Type") or "").rsplit("/", 1)[-1]
                    if kind not in allowed or attrs.get("TargetMode"):
                        refuse()

                _parse_small(zf.read(name), rel, namespaces=True)
            elif name == "[Content_Types].xml":
                def kind(tag, attrs):
                    local = tag.rpartition(" ")[2]
                    if local == "Default":
                        extension = attrs.get("Extension")
                        if extension not in ("rels", "xml") \
                                or attrs.get("ContentType") != _COPY_TYPES[extension]:
                            refuse()
                    if local == "Override":
                        part = attrs.get("PartName", "").lstrip("/")
                        if part not in names or attrs.get("ContentType") != _copy_type(part):
                            refuse()

                _parse_small(zf.read(name), kind, namespaces=True)
            elif name == "xl/workbook.xml" or name.startswith(("xl/worksheets/sheet",
                                                               "xl/tables/table")):
                path: list = []

                def child(tag, _attrs):
                    namespace, _sep, local = tag.rpartition(" ")
                    path.append(local)
                    if len(path) == 1:
                        if namespace != _MAIN_NS or local not in _COPY_CHILDREN:
                            refuse()
                    elif len(path) == 2 and local not in _COPY_CHILDREN[path[0]]:
                        refuse()
                    elif path[:3] == ["table", "tableColumns", "tableColumn"] \
                            and len(path) == 4:
                        # A column's child: a column formula, or what holds one. A
                        # value filter (table / autoFilter / filterColumn / filters)
                        # is no such child.
                        refuse()

                def end(_tag):
                    path.pop()

                parser = expat.ParserCreate(namespace_separator=" ")
                parser.StartElementHandler = child
                parser.EndElementHandler = end
                parser.StartDoctypeDeclHandler = _Scan.refuse
                parser.EntityDeclHandler = _Scan.refuse
                try:
                    parser.Parse(zf.read(name), True)
                except expat.ExpatError:
                    refuse()


def prepare(wb, end: Optional[float] = None, strict: bool = False) -> _Prepared:
    """The copy LibreOffice gets, made from an openpyxl workbook (the edit's own, after its
    save; or the person's file loaded in the worker) and saved by openpyxl, so LibreOffice
    reads only parts and formulas openpyxl modelled and wrote: content disarm and
    reconstruction. Every formula is judged on the model, as it will be written; a refused
    one is cleared with an array formula's whole range, and so is a defined name holding
    one; the formulas that may depend on them are tainted. With a chart sheet in the
    workbook, a formula reading a sheet's position (``SHEET``, ``SHEETS``) is cleared the
    same way, since the copy numbers the worksheets only.

    The copy keeps what the values need: cells, merges, tables (without their column
    formulas or sort state), filters, names, the calculation settings. It drops charts,
    images, comments and their drawing, validations, conditional formats, hyperlinks,
    scenarios, protection, print settings, print areas and titles, page breaks, header and
    footer, pivot tables, external links, macros, chartsheets, custom properties and the
    file's own theme (openpyxl writes its default). Then the saved copy is checked against
    a fixed allowlist (`_check_copy`), so a part the clean-up did not know is never sent.

    ``end`` is when the work must stop (a monotonic time, None: no limit); the work is
    counted (`_Work`). ``strict``: LibreOffice's scratch folder names this account
    (`workbook_worker.neutral_temp` found no neutral folder: Windows, or no private
    temporary folder), so a workbook in which any formula or defined name contains the
    letters ``cell`` or ``info`` is not sent. Raises
    `_NoPass` (``too_complex``, ``no_time``, ``refused_copy``). Without a formula in the
    model nothing is saved (an empty copy).
    The workbook is changed in place and is not saved anywhere else."""
    from openpyxl.formatting.formatting import ConditionalFormattingList
    from openpyxl.worksheet.datavalidation import DataValidationList
    from openpyxl.worksheet.header_footer import HeaderFooter
    from openpyxl.worksheet.page import PrintOptions, PrintPageSetup
    from openpyxl.worksheet.pagebreak import ColBreak, RowBreak
    from openpyxl.worksheet.protection import SheetProtection
    from openpyxl.worksheet.scenario import ScenarioList
    from openpyxl.worksheet.worksheet import Worksheet

    from vaf.core.workbook_edit import _base_name, _sheet_key
    work = _Work(end)
    prepared = _Prepared(work)
    worksheets = [ws for ws in wb._sheets if isinstance(ws, Worksheet)]
    moved = len(worksheets) != len(wb._sheets)
    prepared.titles = [ws.title for ws in worksheets]
    if len({_sheet_key(title) for title in prepared.titles}) != len(prepared.titles):
        # Two sheets one reader may take for each other: which values belong where is in
        # doubt.
        raise _NoPass("refused_copy")
    sheet_index = {_sheet_key(ws.title): index for index, ws in enumerate(worksheets)}
    from openpyxl.utils.datetime import CALENDAR_MAC_1904
    prepared.date1904 = wb.epoch == CALENDAR_MAC_1904
    roots: dict = {}
    homes: list = []
    cleared: list = []
    seen = 0
    for index, ws in enumerate(worksheets):
        for cell in list(ws._cells.values()):
            seen += 1
            if not seen % 4096:
                work.check()
            if cell.data_type != "f":
                continue
            text, rect = _formula_of(cell)
            key = (ws.title, cell.row, cell.column)
            prepared.formulas[key] = text
            if rect[0] != rect[2] or rect[1] != rect[3]:
                prepared.rects[key] = rect
            refused = False
            if text is not None and text.strip():
                if strict and _mentions_host(text):
                    raise _NoPass("refused_copy")
                if _prechecked(text):
                    # The tokenizer runs on it: charged before, as in `_tainted`.
                    work.charge(_read_cost(text))
                    refused = not_calculated_here(text)
                if not refused and moved and _POSITION_CALL.search(text.casefold()):
                    work.charge(_read_cost(text))
                    refused = reads_position(text)
            if refused:
                prepared.refused.add(key)
                roots.setdefault(index, []).append(rect)
                cleared.append((ws, rect))
            else:
                homes.append((index, cell.row, cell.column, text, rect))
    if not prepared.formulas:
        return prepared
    removed_names: dict = {}
    scopes = [(wb.defined_names, None)] + [(ws.defined_names, index)
                                            for index, ws in enumerate(worksheets)]
    for names, scope in scopes:
        for name in list(names):
            text = names[name].attr_text or ""
            work.charge(_read_cost(text))
            if strict and _mentions_host(text):
                raise _NoPass("refused_copy")
            # A name is judged as a cell's formula is, the chart sheet rule included.
            if text.strip() and (not_calculated_here(text)
                                 or (moved and reads_position(text))):
                del names[name]
                removed_names.setdefault(_base_name(name), set()).add(scope)
    if roots or removed_names:
        found = _tainted(sheet_index, homes, roots, removed_names, work)
        prepared.tainted = {(worksheets[s].title, r, c) for s, r, c in found}
    # Kept for the write-in, which roots the cells the person's file reads otherwise.
    prepared._sheet_index, prepared._homes = sheet_index, homes
    prepared._roots, prepared._removed = roots, removed_names
    for ws, rect in cleared:
        _clear(ws, rect, work)
    for ws in worksheets:
        work.check()
        ws._charts, ws._images, ws._pivots = [], [], []
        ws.legacy_drawing = None
        ws.data_validations = DataValidationList()
        ws.conditional_formatting = ConditionalFormattingList()
        ws.scenarios = ScenarioList()
        ws.protection = SheetProtection()
        ws.print_options = PrintOptions()
        ws.page_setup = PrintPageSetup(worksheet=ws)
        ws.HeaderFooter = HeaderFooter()
        ws.row_breaks, ws.col_breaks = RowBreak(), ColBreak()
        ws.print_area = None
        ws._print_rows = ws._print_cols = None
        for cell in ws._cells.values():
            # A merged cell holds neither; openpyxl writes them from the other cells.
            if hasattr(cell, "_hyperlink"):
                cell._hyperlink = None
                cell._comment = None
        if ws.auto_filter is not None:
            ws.auto_filter.sortState = None
        for table in ws.tables.values():
            table.sortState = None
            if table.autoFilter is not None:
                table.autoFilter.sortState = None
            for column in table.tableColumns or ():
                column.calculatedColumnFormula = None
                column.totalsRowFormula = None
    wb._sheets = worksheets
    if wb._active_sheet_index >= len(worksheets):
        wb._active_sheet_index = 0
    wb._external_links = []
    # The edit's own save listed its pivot tables here; the copy holds none.
    wb._pivots = []
    wb.vba_archive = None
    wb.template = False
    wb.loaded_theme = None
    wb.security = None
    try:
        from openpyxl.packaging.custom import CustomPropertyList
        wb.custom_doc_props = CustomPropertyList()
    except ImportError:
        pass
    out = io.BytesIO()
    wb.save(out)
    work.check()
    _check_copy(out.getvalue())
    prepared.copy = out.getvalue()
    return prepared


def _mentions_host(text: str) -> bool:
    """Whether a formula's text holds ``cell`` or ``info`` anywhere, in any case, also as the
    upper case of a lookalike letter: the strict rule (`prepare`) needs no reading of it."""
    return any(name in low for low in (text.casefold(), text.upper().casefold())
               for name in ("cell", "info"))


def prepared_for(recalculator: dict, workbook, deadline: Optional[float] = None) -> tuple:
    """(the preparation, the recalculator) for a request: the copy made from ``workbook``
    (an openpyxl workbook, changed in place) when the request has a calculator, else None.
    A preparation that stops (`_NoPass`) or fails turns the recalculator into a failed one
    with its reason, so the pass writes no value and an edit stands."""
    if "lane" not in recalculator:
        return None, recalculator
    # Decided where the request was made (`find_recalculator`), with the worker's folder.
    strict = bool(recalculator.get("strict"))
    try:
        return prepare(workbook, _work_end(recalculator, deadline), strict), recalculator
    except MemoryError:
        raise
    except _NoPass as stop:
        reason = stop.reason
    except Exception:
        # VAF's own step failed on a workbook openpyxl read: not the file's fault.
        reason = "refused_copy"
    return None, {"state": "failed", "reason": reason, "engine": recalculator["lane"]}


# ---- the worker side: the child ---------------------------------------------------------------

def _exchange(proc, data: bytes, budget_s: float, max_bytes: int, in_worker: bool,
              job=None, held=None):
    """The copy to the child's stdin and at most ``max_bytes`` of its stdout, in
    ``budget_s``: (bytes, reason code). The child is ended and reaped before this returns;
    ``held`` is its `_snapshot`."""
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
        # It only reports too much output; the waiting thread alone ends the child, so no
        # signal can reach a group after its leader was reaped.
        total = 0
        try:
            while True:
                chunk = proc.stdout.read(64 * 1024)
                if not chunk:
                    return
                total += len(chunk)
                if total > max_bytes:
                    over.set()
                    return
                chunks.append(chunk)
        except (OSError, ValueError):
            return

    writer = threading.Thread(target=feed, daemon=True)
    reader = threading.Thread(target=drain, daemon=True)
    writer.start()
    reader.start()
    exited = _wait_unreaped(proc, budget_s + 2, stop=over, held=held)
    _finish(proc, in_worker, job, killed=not exited or over.is_set(), held=held)
    reader.join(5)
    writer.join(1)
    if over.is_set():
        return b"", "too_large"
    if not exited:
        return b"", "timeout"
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
    needed, job = _new_job(in_worker)
    if needed and job is None:
        return b"", "not_started"
    if os.name == "posix":
        _load_psutil()   # imported now, so the snapshot follows the start at once
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, close_fds=True,
                                **_popen_kwargs(in_worker))
    except OSError:
        if job is not None:
            from vaf.core import win_job
            win_job.close(job)
        return b"", "not_started"
    held = _snapshot(proc)
    if job is not None and not _held(proc, job):
        return b"", "not_started"
    out, why = _exchange(proc, copy, budget_s, max_bytes, in_worker, job, held)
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
    """The write-in planned on the person's own file: by sheet index, the part, its bytes,
    and the cells that get a value (a `_Cell` and whether its formula holds #REF!)."""

    def __init__(self, engine: str):
        self.report = _empty_report("calculated", engine)
        self.refs: list = []
        self.sheets: list = []
        self.parts: dict = {}

    def skip(self, sheet: str, cell: _Cell) -> None:
        self.report["not_calculated"] += 1
        if len(self.refs) < REFS_LISTED and _sheet_ok(sheet) and cell.ref \
                and _REF.fullmatch(cell.ref):
            self.refs.append(_cell_name(sheet, cell.ref))


def _followed(master: tuple, ref: str) -> Optional[str]:
    """A shared formula's follower as openpyxl reads it: the group's first formula moved
    from its cell to ``ref`` (openpyxl's Translator, the one its reader uses)."""
    from openpyxl.formula.translate import Translator
    text, origin = master
    try:
        moved = Translator("=" + text, origin=origin).translate_formula(ref)
    except Exception:
        return None
    return moved[1:] if moved.startswith("=") else moved


def _one(key: tuple) -> tuple:
    return (key[1], key[2], key[1], key[2])


def _output_rect(attrs: dict, key: tuple) -> tuple:
    """The cells a scanned formula fills: an array formula's ``ref`` when it reads as a
    range that holds the cell, else the cell."""
    if attrs.get("t") == "array" and attrs.get("ref"):
        from vaf.core.workbook_edit import parse_range
        try:
            area = parse_range(attrs["ref"])
        except ValueError:
            return _one(key)
        rect = (area.min_row, area.min_col, area.max_row, area.max_col)
        if rect[0] <= key[1] <= rect[2] and rect[1] <= key[2] <= rect[3]:
            return rect
    return _one(key)


def _write_plan(data: bytes, prepared: _Prepared, engine: str,
                max_unpacked_bytes: int) -> _Plan:
    """Which cells of the person's file get a value: a formula cell without one whose sheet
    and cell hold, in the calculated copy, exactly the formula this scan reads there (a
    shared formula's follower read as openpyxl translates it), neither refused nor tainted.

    Every formula position where the person's file and the copy disagree (a cell with a
    second ``f`` or an element beside or inside it, a formula only one of them holds, one
    whose text differs) gets no value, and neither does a formula that may depend on one,
    since LibreOffice computed it from openpyxl's reading, not the file's; an array
    formula's disagreement covers its whole range, as read by either side. When the sheets
    themselves differ (other names, or one part named by two sheets), no value is written.
    A value is never written into a cell whose formula differs from the one calculated.
    The request's time is checked on the way, and the dependency pass counts on the
    preparation's work (`_NoPass`)."""
    plan = _Plan(engine)
    work = prepared._work
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        _check_unpacked(zf, max_unpacked_bytes)
        names = frozenset(zf.namelist())
        workbook = _workbook_part(zf, names)
        plan.sheets = _sheets(zf, names, workbook)
        titles = set(prepared.titles)
        parts = [part for _sheet, part in plan.sheets]
        same_sheets = sorted(sheet for sheet, _part in plan.sheets) == sorted(titles) \
            and len(set(parts)) == len(parts)
        agreed: set = set()
        disagree: dict = {}
        scanned = []
        for index, (sheet, part) in enumerate(plan.sheets):
            xml = zf.read(part)
            # Unreachable: the package checks refuse XML in any encoding but UTF-8 before
            # this runs, in both paths. The write-in splices UTF-8 bytes at byte positions,
            # so a part in another encoding is never touched.
            if _not_utf8(xml[:4]):
                raise OfficeFileUnreadable("not a valid Excel file")
            cells: list = []
            _Scan(xml, cells.append).run()
            masters = {}
            for cell in cells:
                cell.f_text = "".join(cell.f_text)
                attrs = cell.f_attrs
                if attrs.get("t") == "shared" and cell.f_text.strip() and "si" in attrs \
                        and cell.ref:
                    masters.setdefault(attrs["si"], (cell.f_text, cell.ref))
            rows = []
            for number, cell in enumerate(cells):
                if not number % 4096:
                    work.check()
                attrs, text = cell.f_attrs, cell.f_text
                if attrs.get("t") == "shared" and not text.strip():
                    master = masters.get(attrs.get("si"))
                    if master and cell.ref:
                        # openpyxl's Translator reads the group's formula: charged first.
                        work.charge(_read_cost(master[0]))
                        text = _followed(master, cell.ref)
                    else:
                        text = None
                key = (sheet, *_position(cell.ref)) \
                    if sheet in titles and _REF.fullmatch(cell.ref or "") else None
                if key is not None and not cell.odd and key not in agreed \
                        and key in prepared.formulas and (
                            prepared.formulas[key] == text if attrs.get("t") != "dataTable"
                            else prepared.formulas[key] is None):
                    agreed.add(key)
                    rows.append((cell, text, key, True))
                    continue
                if key is not None:
                    # The file's reading of its range; the model's is added below.
                    disagree.setdefault(sheet, []).append(_output_rect(attrs, key))
                rows.append((cell, text, key, False))
            scanned.append((index, sheet, part, xml, rows))
        for key in prepared.formulas:
            if key not in agreed:
                disagree.setdefault(key[0], []).append(prepared.rects.get(key, _one(key)))
        if not same_sheets:
            tainted = None
        elif disagree:
            tainted = prepared.tainted_with(disagree)
        else:
            tainted = prepared.tainted
        for index, sheet, part, xml, rows in scanned:
            wanted = []
            for number, (cell, text, key, agrees) in enumerate(rows):
                if not number % 4096:
                    work.check()
                plan.report["formulas"] += 1
                if cell.v_text and "".join(cell.v_text):
                    plan.report["cached"] += 1
                    continue
                if not agrees or not _spliceable(cell) or not text or not text.strip() \
                        or cell.f_attrs.get("t") == "dataTable" or key in prepared.refused \
                        or tainted is None or key in tainted:
                    plan.skip(sheet, cell)
                    continue
                if "#ref!" in text.casefold():
                    # `holds_ref_error` tokenizes it: charged first.
                    work.charge(_read_cost(text))
                wanted.append((cell, holds_ref_error(text)))
            if wanted:
                plan.parts[index] = (part, xml, wanted)
    return plan


def _recalc_local(data: bytes, recalculator: dict, prepared: Optional["_Prepared"], *,
                  max_bytes: int, max_unpacked_bytes: int, max_cells: int,
                  deadline: Optional[float] = None, written=(),
                  in_worker: bool = False) -> tuple:
    """The recalculation of the person's package ``data``: (the bytes with the values, the
    report). ``recalculator`` is what `recalc_request` made; ``deadline`` the request's end
    (None in-process: the child gets ``max_s``); ``written`` the ``Sheet!A1`` names of the
    formulas the calling edit wrote; ``prepared`` the copy made from the workbook
    (`prepared_for`: the edit's own model, or the file loaded once; None only when the
    recalculator has no lane or already failed). LibreOffice computes only that copy, and
    the values are written into ``data`` by `_write_plan`. A failure never raises past
    here, except running out of memory: the bytes come back unchanged and the report says
    why."""
    state = recalculator.get("state")
    if state in _NO_PASS:
        return data, _empty_report(state, reason=recalculator.get("reason", state))
    if state == "failed":
        return data, _empty_report("failed", recalculator.get("engine", ""),
                                   recalculator.get("reason", "busy"))
    engine = recalculator["lane"]
    try:
        plan = _write_plan(data, prepared, engine, max_unpacked_bytes)
    except MemoryError:
        raise
    except _NoPass as stop:
        return data, _empty_report("failed", engine, stop.reason)
    except Exception:
        return data, _empty_report("failed", engine, "unreadable_file")
    report, refs = plan.report, plan.refs
    report["not_calculated_refs"] = refs
    if report["formulas"] == 0:
        return data, _empty_report("no_formulas", engine)
    count = sum(len(wanted) for _p, _x, wanted in plan.parts.values())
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

    copy, prepared = prepared.release(), None
    # The time is taken here, after the preparation and the scan, right before the child.
    seconds = budget(recalculator, deadline, count)
    if seconds < RECALC_MIN_S:
        return failed("no_time")
    out, why = _run_child(recalculator, copy, seconds, max_bytes, in_worker)
    del copy
    if why:
        return failed(why)
    wanted_cells = {index: (plan.sheets[index][0],
                            {_position(cell.ref) for cell, _ref in wanted})
                    for index, (_p, _x, wanted) in plan.parts.items()}
    try:
        values, epoch = _values(out, wanted_cells, _date1904(data), max_unpacked_bytes,
                                max_cells)
    except _Unusable:
        return failed("unreadable_result")
    del out, wanted_cells
    written = set(written)
    errors: list = []
    replaced = {}
    for index, (part, xml, wanted) in plan.parts.items():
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


def _date1904(data: bytes) -> bool:
    """Whether the person's workbook counts dates from 1904 (its ``workbookPr``): the
    epoch LibreOffice's serials must be under to be written into it."""
    flag = {"1904": False}

    def start(name, attrs):
        if name.rpartition(":")[2] == "workbookPr":
            flag["1904"] = str(attrs.get("date1904", "")).strip().lower() in ("1", "true")

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = frozenset(zf.namelist())
        workbook = _workbook_part(zf, names)
        if workbook is not None:
            _parse_small(zf.read(workbook), start)
    return flag["1904"]


def _recalc_op(data: bytes, request: dict, max_unpacked_bytes: int, max_cells: int, *,
               deadline: Optional[float] = None, in_worker: bool = False) -> tuple:
    """`recalculate_workbook`'s body: the package checked as a full read checks it (raising
    what a read raises), and with a calculator loaded once and prepared (`prepared_for`),
    then `_recalc_local`. Returns (the report and the size, the bytes)."""
    recalculator = request["recalc"]
    names = _checked_package(data, "read", max_unpacked_bytes, max_cells)
    prepared = None
    if "lane" in recalculator:
        workbook = _load_workbook(_import_openpyxl(), data, "read", names)
        prepared, recalculator = prepared_for(recalculator, workbook, deadline)
        del workbook
    out, report = _recalc_local(data, recalculator, prepared,
                                max_bytes=int(request["max_out"]),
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
    no file: the caller writes ``data``. ``path`` may be an open binary file instead:
    seekable, read from its start, left open.

    The calculator is the setting ``workbook_recalc`` (``auto``: LibreOffice in a throwaway
    container of the document service's image, else a LibreOffice installed here;
    ``container``; ``host``; ``off``). Without one the state says so (``unavailable``,
    ``off``) and ``data`` is the file as read. A failed calculation is a state (``failed``),
    never an exception. Raises what `vaf.read_workbook` raises for the file:
    `OfficeFileUnreadable`, `vaf.QueueBusy`, `vaf.ReaderUnavailable`, ImportError naming
    ``vaf[docs]`` without openpyxl, and the OSError of reading it."""
    _import_openpyxl()
    with _package_reader(path, max_bytes) as package:
        return _recalculate_package(package, max_out=max_bytes,
                                    max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells,
                                    queue_key=queue_key)


def _recalculate_package(package, *, max_out: int, max_unpacked_bytes: int, max_cells: int,
                         queue_key=None) -> WorkbookRecalc:
    """`recalculate_workbook`'s body on an opened package (`office_package._PackageFile`,
    read inside the queue's lease): the calculator's turn (`recalc_slot`), then one
    ``recalc`` request of the ``workbook`` queue under ``queue_key``, the result at most
    ``max_out`` bytes. Writes no file. The calculated read (vaf/core/workbook_calc_cache.py)
    runs the same pass through here, with its own output cap."""
    import hashlib
    from vaf.core import workbook_pool
    held: dict = {}

    def read(source) -> bytes:
        data = source()
        held["revision"] = hashlib.sha256(data).hexdigest()
        return data

    with recalc_slot(recalc_request(True)) as recalculator:
        if "lane" not in recalculator:
            data = read(package)
            if recalculator["state"] == "failed":
                report = _empty_report("failed", recalculator["engine"],
                                       recalculator["reason"])
            else:
                report = _empty_report(recalculator["state"], reason=recalculator["reason"])
            return from_report(report, data, held["revision"])
        request = {"recalc": recalculator, "max_out": int(max_out)}
        if not workbook_pool.isolated():
            answer, out = _recalc_op(read(package), request, max_unpacked_bytes, max_cells)
            report = answer["report"]
        else:
            report, out = workbook_pool.recalc_package(
                lambda: read(package), request, max_unpacked_bytes=max_unpacked_bytes,
                max_cells=max_cells, queue_key=queue_key)
    return from_report(report, out, held.get("revision"))
