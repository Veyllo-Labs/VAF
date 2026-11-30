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

1. The worksheet parts are scanned with expat (never a regular expression): a formula cell
   is a ``c`` element whose ``f`` child has text; one whose ``v`` is empty, ``<v/>`` or
   missing wants a value, one with a value keeps it.
2. A formula that refers to another workbook, a pivot table (``GETPIVOTDATA``), or would
   fetch or run something (`workbook_edit.REFUSED_FUNCTIONS`) gets no value here.
3. A reduced copy goes to LibreOffice: only the members `_SENT` names (workbook, worksheets
   and their relationships, styles, shared strings, theme, tables, content types,
   document properties). Macros, embeddings, controls, media, drawings, charts, comments,
   external links, pivot parts and custom XML never reach it. Measured: the dangling
   relationships to the dropped parts change no value.
4. ``soffice --headless --convert-to xlsx`` runs in a throwaway container of the document
   service's image (``RECALC_IMAGE``, no network, its own memory cap, read-only, every
   capability dropped) or, without Docker, as a LibreOffice installed on this computer with
   a fresh profile in a private folder. LibreOffice's own file is read for values and
   thrown away: it rewrites styles, row heights, number formats and formula text (``FALSE``
   becomes ``FALSE()``, ``#REF!`` becomes ``#ref!``), measured, so it never reaches the
   person.
5. The values are written into the bytes VAF saved: each wanted cell gets its ``v`` and
   ``t``, every other byte of the part and every other zip member (with its own
   compression) is copied as it was. ``fullCalcOnLoad`` stays, so Excel and LibreOffice
   still recalculate on opening and show their own result.

The body runs in the workbook worker (vaf/core/workbook_worker.py), inside the request that
saved the file: the child is the worker's child, in its process group on POSIX and in its
job on Windows, so the worker's kill ends it. With ``workbook_workers`` 0 it runs in this
process, the child in a session of its own.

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
                                     _load_workbook, _package_reader)

__all__ = ["DEFAULT_RECALC", "ERROR_CODES", "FormulaError", "RECALC_IMAGE", "WorkbookRecalc",
           "find_recalculator", "find_soffice", "recalculate_workbook"]

# The document service's image (docker-compose.memory.yml, gotenberg): it carries
# LibreOffice. A guard test pins the two names together.
RECALC_IMAGE = "gotenberg/gotenberg:8"
# The setting's default, here as well as in Config.DEFAULTS for an embedder without a
# config file; a guard test pins the two copies together.
DEFAULT_RECALC = "auto"
RECALC_MODES = ("auto", "container", "host", "off")
# One recalculation's child at most this long; the request keeps RECALC_RESERVE_S for
# reading the values, writing them in and the readback, and no child starts with less than
# RECALC_MIN_S. Measured: 0.99 s (29 formulas), 2.26 s (10,001 SUMs) and 2.74 s (120,001
# formulas) in the container; reading and writing in 120,001 values 4.1 s.
RECALC_MAX_S = 30
RECALC_RESERVE_S = 10
RECALC_MIN_S = 3
# How long a found (or missing) calculator is remembered in this process.
DISCOVERY_TTL_S = 60
# What a report lists: errors and the refs left without a value.
ERRORS_LISTED = 200
REFS_LISTED = 50
_TEXT_MAX = 32_767
_SHEET_NAME_MAX = 31
_REF_TEXT_MAX = 2 * _SHEET_NAME_MAX + 3 + 10

ERROR_CODES = ("#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A",
               "#GETTING_DATA", "#SPILL!", "#CALC!", "#FIELD!", "#BLOCKED!", "#CONNECT!",
               "#BUSY!", "#UNKNOWN!")
STATES = ("calculated", "no_formulas", "unavailable", "off", "skipped", "failed")
ENGINES = ("container", "host", "")
# The reason of a state, by its code: one English sentence, no path, no LibreOffice output.
REASONS = {
    "": "",
    "unavailable": ("no calculator is available here (LibreOffice through Docker, or "
                    "LibreOffice installed on this computer)"),
    "off": "calculation is switched off on this installation (setting workbook_recalc)",
    "skipped": "the caller asked for no calculation",
    "no_time": "the request had too little time left to calculate",
    "timeout": "calculating took too long",
    "not_started": "the calculator could not start",
    "no_result": "the calculator gave no result",
    "too_large": "the calculator's result, or the file with the values, was too large",
    "unreadable_result": "the calculator's result could not be read",
    "unreadable_file": "the saved workbook could not be read for its formulas",
}

# What a container run gets: the copy on stdin, LibreOffice's file on stdout. "$1" is the
# time limit, an integer; no value from the file or the person reaches the command line.
SCRIPT = ('set -eu\n'
          'd=$(mktemp -d /tmp/vaf.XXXXXX)\n'
          'cat > "$d/in.xlsx"\n'
          'timeout -s KILL "$1" soffice -env:UserInstallation="file://$d/p" --headless '
          '--norestore --convert-to "xlsx:Calc MS Excel 2007 XML" --outdir "$d/o" '
          '"$d/in.xlsx" >/dev/null 2>&1\n'
          'cat "$d/o/in.xlsx"\n')
_CONVERT = ("--headless", "--norestore", "--convert-to", "xlsx:Calc MS Excel 2007 XML")
# What the docker client needs of this process's environment to find its context; none is a
# secret (the client reads its own config). Given to the client only, never to the worker.
_DOCKER_ENV = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "DOCKER_HOST",
               "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY")

# The members a reduced copy holds (measured to compute the same values as the whole file).
_SENT = re.compile(r"\[Content_Types\]\.xml|_rels/\.rels|docProps/[^/]+\.xml|xl/workbook\.xml"
                   r"|xl/_rels/workbook\.xml\.rels|xl/worksheets/[^/]+\.xml"
                   r"|xl/worksheets/_rels/[^/]+\.xml\.rels|xl/styles\.xml"
                   r"|xl/sharedStrings\.xml|xl/theme/[^/]+\.xml|xl/tables/[^/]+\.xml")
_REF = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_ATTR = re.compile(rb'\s+([^\s=/>]+)\s*=\s*("[^"]*"|\'[^\']*\')')
# Characters XML 1.0 does not allow in a document at all.
_XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_WORKSHEET_REL = "/worksheet"
_OFFICE_DOCUMENT_REL = "/officeDocument"
# A child killed in the worker can leave a grandchild (soffice.bin) in the worker's process
# group: the worker ends its group once it has answered.
_LEFT_RUNNING = [False]

_cache_lock = threading.Lock()
_found: dict = {}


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
    ``engine``: ``container``, ``host`` or "". ``reason_code`` and ``reason`` (one English
    sentence, `REASONS`). The counts add up: ``calculated + cached + not_calculated +
    pending == formulas``, where ``cached`` kept the value the file held, ``not_calculated``
    refer to another workbook or a pivot table, would fetch or run something, or got a
    value that cannot be stored (``not_calculated_refs``, at most 50), and ``pending`` still
    wait because the calculation failed. The counts are 0 when no pass ran (``unavailable``,
    ``off``, ``skipped``). ``errors`` lists at most 200 calculated cells whose value is an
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
    is none."""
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
    from vaf.core.workbook_pool import _worker_env
    env = {key: value for key, value in _worker_env().items()
           if not key.startswith("OPENPYXL_")}
    if lane == "container":
        for key in _DOCKER_ENV:
            if os.environ.get(key):
                env[key] = os.environ[key]
    return env


def container_argv(docker: str, name: str, memory_mb: int) -> list:
    """The container run, up to the script's time argument the worker appends: the copy on
    stdin, the result on stdout, nothing else in or out."""
    memory = f"{int(memory_mb)}m"
    return [docker, "run", "--rm", "-i", "--name", name, "--log-driver", "none",
            "--pull", "never", "--network", "none", "--memory", memory,
            "--memory-swap", memory, "--cpus", "2", "--pids-limit", "256",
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
    """What a request carries: the calculator, or ``{"state": ...}`` when no pass runs
    (``skipped``, ``off``, ``unavailable``)."""
    if not recalculate:
        return {"state": "skipped"}
    mode = recalc_setting()
    if mode == "off":
        return {"state": "off"}
    found = find_recalculator(mode)
    return found if found is not None else {"state": "unavailable"}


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


# ---- the report, checked here ---------------------------------------------------------------

_COUNTS = ("formulas", "calculated", "cached", "not_calculated", "pending")
_REPORT_FIELDS = {"state", "engine", "reason", *_COUNTS, "not_calculated_refs", "errors",
                  "errors_more"}


def _count(value) -> bool:
    return type(value) is int and value >= 0


def _sheet_ok(name) -> bool:
    return type(name) is str and 0 < len(name) <= _SHEET_NAME_MAX and name.isprintable()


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
            and all(type(ref) is str and 0 < len(ref) <= _REF_TEXT_MAX and ref.isprintable()
                    for ref in refs)):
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
    if state in ("unavailable", "off", "skipped"):
        return engine == "" and reason == state and report["formulas"] == 0
    if state == "calculated":
        return engine != "" and reason == "" and report["pending"] == 0
    if state == "no_formulas":
        return engine != "" and reason == "" and report["formulas"] == 0
    # failed: nothing was written, so nothing calculated and no error listed.
    return (engine != "" and reason not in ("", "unavailable", "off", "skipped")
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

class _Cell:
    """One formula cell of a worksheet part, as byte positions in the part."""

    __slots__ = ("start", "tag_end", "prefix", "ref", "t", "depth", "f_start", "f_tag_end",
                 "f_end", "f_text", "f_seen", "v_start", "v_tag_end", "v_end", "v_text")

    def __init__(self, start: int, name: str, attrs: dict, depth: int):
        self.start = start
        self.tag_end = None
        self.prefix = name.rpartition(":")[0]
        self.ref = attrs.get("r")
        self.t = attrs.get("t")
        self.depth = depth
        self.f_start = self.f_tag_end = self.f_end = None
        self.f_text: list = []
        self.f_seen = False
        self.v_start = self.v_tag_end = self.v_end = None
        self.v_text: Optional[list] = None


class _Scan:
    """One worksheet part read with expat: every formula cell under ``row`` with the byte
    positions of its start tag, its ``f`` and its ``v``. Every event reports where it starts
    (`CurrentByteIndex`); a start tag ends where the next event starts, an element's end tag
    where the event after it starts, and an empty element's end is reported after its tag."""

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
        if local == "f" and not cell.f_seen:
            cell.f_seen, cell.f_start, self.inside = True, index, "f"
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
            if cell.f_seen and not self._empty(cell.start, cell.tag_end):
                self.on_cell(cell)


def _find_rels(zf: zipfile.ZipFile, names, part: str) -> list:
    """The relationships of ``part``: (type, target part) pairs, external ones left out."""
    folder, base = posixpath.split(part)
    rels = posixpath.join(folder, "_rels", base + ".rels")
    if rels not in names:
        return []
    found = []

    def start(name, attrs):
        if name.rpartition(":")[2] != "Relationship" or attrs.get("TargetMode") == "External":
            return
        target = attrs.get("Target") or ""
        if target.startswith("/"):
            path = target.lstrip("/")
        else:
            path = posixpath.normpath(posixpath.join(folder, target))
        found.append((attrs.get("Type") or "", attrs.get("Id") or "", path))

    _parse_small(zf.read(rels), start)
    return found


def _parse_small(xml: bytes, start) -> None:
    parser = expat.ParserCreate()
    parser.StartElementHandler = start
    parser.StartDoctypeDeclHandler = _Scan.refuse
    parser.EntityDeclHandler = _Scan.refuse
    try:
        parser.Parse(xml, True)
    except expat.ExpatError as e:
        raise OfficeFileUnreadable("not a valid Excel file") from e


def _sheets(zf: zipfile.ZipFile, names) -> tuple:
    """([(sheet name, worksheet part)] in workbook order, whether the workbook counts dates
    from 1904)."""
    workbook = "xl/workbook.xml"
    for kind, _rid, path in _find_rels(zf, names, ""):
        if kind.endswith(_OFFICE_DOCUMENT_REL) and path in names:
            workbook = path
            break
    if workbook not in names:
        return [], False
    targets = {rid: path for kind, rid, path in _find_rels(zf, names, workbook)
               if kind.endswith(_WORKSHEET_REL)}
    sheets, flags = [], {"1904": False}

    def start(name, attrs):
        local = name.rpartition(":")[2]
        if local == "workbookPr":
            flags["1904"] = str(attrs.get("date1904", "")).strip().lower() in ("1", "true")
        elif local == "sheet":
            rid = next((value for key, value in attrs.items()
                        if ":" in key and key.rpartition(":")[2] == "id"), None)
            part = targets.get(rid)
            if part in names and "name" in attrs:
                sheets.append((attrs["name"], part))

    _parse_small(zf.read(workbook), start)
    return sheets, flags["1904"]


# ---- the worker side: what is not calculated here --------------------------------------------

def _prechecked(low: str) -> bool:
    from vaf.core.workbook_edit import REFUSED_FUNCTIONS
    return ("[" in low or "|" in low or "getpivotdata" in low
            or any(name.lower() in low for name in REFUSED_FUNCTIONS))


def not_calculated_here(text: str) -> bool:
    """Whether a formula refers to another workbook or a pivot table, or would fetch or run
    something: a substring check first, then one pass of openpyxl's tokenizer over the
    formulas it lets through, with the formula policy's own readings
    (vaf/core/workbook_edit.py). A formula the tokenizer cannot read counts as such."""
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
            if "!" in name or base in we.REFUSED_FUNCTIONS or base == "GETPIVOTDATA":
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


# ---- the worker side: the child ---------------------------------------------------------------

def _kill(proc, in_worker: bool) -> None:
    """End the child: in the worker the child itself (the worker ends its group after
    answering), in this process its own session."""
    if proc.poll() is not None:
        return
    if os.name == "posix" and not in_worker:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass
    if in_worker:
        _LEFT_RUNNING[0] = True


def _popen_kwargs(in_worker: bool) -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {} if in_worker else {"start_new_session": True}


def _exchange(proc, data: bytes, budget_s: float, max_bytes: int, in_worker: bool):
    """The copy to the child's stdin and at most ``max_bytes`` of its stdout, in
    ``budget_s``: (bytes, reason code)."""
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
                    _kill(proc, in_worker)
                    return
                chunks.append(chunk)
        except (OSError, ValueError):
            return

    writer = threading.Thread(target=feed, daemon=True)
    reader = threading.Thread(target=drain, daemon=True)
    writer.start()
    reader.start()
    try:
        proc.wait(timeout=budget_s + 2)
    except subprocess.TimeoutExpired:
        _kill(proc, in_worker)
        reader.join(5)
        return b"", "timeout"
    reader.join(5)
    writer.join(1)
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
    """LibreOffice on ``copy``: (its file, "") or (b"", reason code). Its output text is
    never read."""
    import shutil
    from pathlib import Path
    base = os.getcwd() if in_worker else None
    folder = Path(tempfile.mkdtemp(prefix="vaf-recalc-", dir=base))
    proc = None
    try:
        env = dict(recalculator["env"])
        kwargs = _popen_kwargs(in_worker)
        if recalculator["lane"] == "container":
            argv = list(recalculator["argv"]) + [str(max(1, int(budget_s)))]
            try:
                proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, cwd=str(folder), env=env,
                                        close_fds=True, **kwargs)
            except OSError:
                return b"", "not_started"
            out, why = _exchange(proc, copy, budget_s, max_bytes, in_worker)
            if why == "timeout":
                _remove_quietly(recalculator, env)
            return out, why
        source, result, profile = folder / "in.xlsx", folder / "out", folder / "profile"
        source.write_bytes(copy)
        argv = list(recalculator["argv"]) + [
            "-env:UserInstallation=" + profile.as_uri(), *_CONVERT, "--outdir", str(result),
            str(source)]
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, cwd=str(folder), env=env,
                                    close_fds=True, **kwargs)
        except OSError:
            return b"", "not_started"
        try:
            proc.wait(timeout=budget_s)
        except subprocess.TimeoutExpired:
            _kill(proc, in_worker)
            return b"", "timeout"
        made = result / "in.xlsx"
        if proc.returncode != 0 or not made.is_file():
            return b"", "no_result"
        if made.stat().st_size > max_bytes:
            return b"", "too_large"
        with open(made, "rb") as fh:
            out = fh.read(max_bytes + 1)
        if len(out) > max_bytes:
            return b"", "too_large"
        return out, ""
    finally:
        if proc is not None:
            _kill(proc, in_worker)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        shutil.rmtree(folder, ignore_errors=True)


def _remove_quietly(recalculator: dict, env: dict) -> None:
    """``docker rm -f`` from the worker after its own time limit ended the client."""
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
            # column, rows times 16,384 slots for one cell in column XFD.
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
    attribute, and its spelling, as it was."""
    kept = _ATTR.sub(lambda m: b"" if m.group(1) == b"t" else m.group(0), tag[:-1])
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


def _reduced(zf: zipfile.ZipFile) -> bytes:
    """The copy LibreOffice gets: only the members `_SENT` names."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in zf.infolist():
            if _SENT.fullmatch(info.filename):
                dst.writestr(info.filename, zf.read(info.filename))
    return out.getvalue()


# ---- the worker side: the body ---------------------------------------------------------------

def budget(recalculator: dict, deadline: Optional[float]) -> float:
    """The child's time: at most the calculator's ``max_s``, and with a request deadline what
    is left of it after its ``reserve_s``."""
    most = float(recalculator.get("max_s", RECALC_MAX_S))
    if deadline is None:
        return most
    reserve = float(recalculator.get("reserve_s", RECALC_RESERVE_S))
    return min(most, deadline - time.monotonic() - reserve)


def _cell_name(sheet: str, ref: str) -> str:
    from vaf.core.workbook_edit import _quote_sheet
    return f"{_quote_sheet(sheet)}!{ref}"


def _recalc_local(data: bytes, recalculator: dict, *, budget_s: float, max_bytes: int,
                  max_unpacked_bytes: int, max_cells: int, written=(),
                  in_worker: bool = False) -> tuple:
    """The recalculation of the package ``data``: (the bytes with the values, the report).
    ``recalculator`` is what `recalc_request` made; ``written`` the ``Sheet!A1`` names of the
    formulas the calling edit wrote. A failure never raises past here: the bytes come back
    unchanged and the report says why."""
    state = recalculator.get("state")
    if state in ("skipped", "off", "unavailable"):
        return data, _empty_report(state, reason=state)
    engine = recalculator["lane"]
    report = _empty_report("calculated", engine)
    written = set(written)
    refs: list = []
    parts: dict = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            _check_unpacked(zf, max_unpacked_bytes)
            names = frozenset(zf.namelist())
            sheets, date1904 = _sheets(zf, names)
            for index, (sheet, part) in enumerate(sheets):
                xml = zf.read(part)
                found: list = []

                def on_cell(cell, sheet=sheet, found=found):
                    report["formulas"] += 1
                    text = "".join(cell.f_text)
                    if cell.v_text and "".join(cell.v_text):
                        report["cached"] += 1
                        return
                    match = _REF.fullmatch(cell.ref or "")
                    if not text.strip() or match is None or not _spliceable(cell) \
                            or not_calculated_here(text):
                        report["not_calculated"] += 1
                        if match is not None and len(refs) < REFS_LISTED and _sheet_ok(sheet):
                            refs.append(_cell_name(sheet, cell.ref))
                        return
                    found.append((cell, holds_ref_error(text)))

                _Scan(xml, on_cell).run()
                if found:
                    parts[index] = (part, xml, found)
    except MemoryError:
        raise
    except Exception:
        report = _empty_report("failed", engine, "unreadable_file")
        return data, report
    report["not_calculated_refs"] = refs
    count = sum(len(found) for _part, _xml, found in parts.values())
    if report["formulas"] == 0:
        return data, _empty_report("no_formulas", engine)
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

    if budget_s < RECALC_MIN_S:
        return failed("no_time")
    with zipfile.ZipFile(io.BytesIO(data)) as source:
        copy = _reduced(source)
    out, why = _run_child(recalculator, copy, budget_s, max_bytes, in_worker)
    del copy
    if why:
        return failed(why)
    wanted = {index: (sheets[index][0], {_position(cell.ref) for cell, _ref in found})
              for index, (_part, _xml, found) in parts.items()}
    try:
        values, epoch = _values(out, wanted, date1904, max_unpacked_bytes, max_cells)
    except _Unusable:
        return failed("unreadable_result")
    del out, wanted
    errors: list = []
    replaced: dict = {}
    for index, (part, xml, found) in parts.items():
        sheet = sheets[index][0]
        cells = []
        for order, (cell, has_ref) in enumerate(found):
            raw = values.get((index, *_position(cell.ref)))
            taken = None if raw is None else accepted_value(raw[0], raw[1], epoch)
            if taken is None:
                report["not_calculated"] += 1
                if len(refs) < REFS_LISTED and _sheet_ok(sheet):
                    refs.append(_cell_name(sheet, cell.ref))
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


def _spliceable(cell: _Cell) -> bool:
    """Whether every position the write-in needs was found: the start tag, the end of
    ``f``, and the end of ``v`` when there is one."""
    return cell.tag_end is not None and cell.f_end is not None \
        and (cell.v_start is None or cell.v_end is not None)


def _position(ref: str) -> tuple:
    from openpyxl.utils.cell import column_index_from_string
    match = _REF.fullmatch(ref)
    return int(match.group(2)), column_index_from_string(match.group(1))


def _recalc_op(data: bytes, request: dict, max_unpacked_bytes: int, max_cells: int, *,
               deadline: Optional[float] = None, in_worker: bool = False) -> tuple:
    """`recalculate_workbook`'s body: the package checked as a full load would check it,
    then `_recalc_local`. Returns (the report and the size, the bytes)."""
    _checked_package(data, "read", max_unpacked_bytes, max_cells)
    recalculator = request["recalc"]
    seconds = budget(recalculator, deadline) if "lane" in recalculator else 0.0
    out, report = _recalc_local(data, recalculator, budget_s=seconds,
                                max_bytes=int(request["max_out"]),
                                max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells,
                                in_worker=in_worker)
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
        recalculator = recalc_request(True)
        if "lane" not in recalculator:
            data = read(package)
            state = recalculator["state"]
            return from_report(_empty_report(state, reason=state), data, held["revision"])
        request = {"recalc": recalculator, "max_out": int(max_bytes)}
        if not workbook_pool.isolated():
            answer, out = _recalc_op(read(package), request, max_unpacked_bytes, max_cells)
            report = answer["report"]
        else:
            report, out = workbook_pool.recalc_package(
                lambda: read(package), request, max_unpacked_bytes=max_unpacked_bytes,
                max_cells=max_cells, queue_key=queue_key)
    return from_report(report, out, held.get("revision"))
