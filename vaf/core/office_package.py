# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Opening a Word or PowerPoint file named from outside, with no path in what goes wrong.

python-docx's ``Document()`` and python-pptx's ``Presentation()`` put the path they were handed
into their errors: ``PackageNotFoundError`` ("Package not found at '<path>'") for a file that
is not a package, and a plain ``ValueError`` ("file '<path>' is not a Word file, content type
is ...") for a valid package of the wrong type: a workbook or a deck renamed to .docx, a
template (.dotx) or a macro file saved as .docx, the reverse for .pptx. Neither is an OSError,
so `describe_error` passes their text, and with a ``~`` spelling resolved it is the absolute
path under the home folder. Measured: every wrong-type case of the editor's two conversion
routes and of the upload lane (the temporary folder, which on Windows sits under
``C:\\Users\\<name>``) answered with it.

So the package is opened from its bytes. The library then names an ``io.BytesIO`` object in
its errors, never a path; an open file handle would not do, its repr carries the name. And
an error of the open itself becomes `OfficeFileUnreadable` with words of its own ("not a
valid Word file"), which every caller can show as it is.

The cost is the file in memory: opened from a path the libraries read the parts they need
(a 20 MB media part: 2.3 MB peak), from bytes they hold the whole package (22.3 MB). So no
more than `OFFICE_OPEN_MAX_BYTES` is read, the size of the largest file VAF takes in as an
upload; a larger file is refused as too large to open here. The librarian refuses Office
files over 20 MB before it gets here (``librarian_max_doc_size_mb``); the editor's conversion
routes had no bound of their own.

Excel: `open_workbook` opens an .xlsx or .xlsm the same way, from its bytes, and checks the
package before openpyxl sees any of it, because what a workbook costs is not its file size:
a 401 KB xlsx whose sheet holds one 400 MB inline string peaked at 857 MB of memory in every
openpyxl mode, a 4.7 KB file with one merge over A1:CV20000 built 2,000,000 objects, and one
worksheet part named by 20 sheets loaded 20 times. In order:

1. at most `OFFICE_OPEN_MAX_BYTES` of file is read;
2. an OLE2 container is named: a password-protected workbook (it holds an
   ``EncryptedPackage`` stream) or an Excel 97-2003 .xls;
3. the sizes the zip members declare must add up to `XLSX_MAX_UNPACKED_BYTES` at most
   (zipfile stops a member's output at its declared size, so the sum bounds the raw bytes);
4. one pass of expat over every member of the package (`_Inspection`), in every mode,
   whatever the member's name, the relationships naming it or its root element say. A
   member is XML by its bytes: "<" first after an optional byte order mark and white
   space; XML in another encoding (a byte order mark, or a NUL in the first two bytes next
   to "<", white space or another NUL, which is how expat detects UTF-16) is refused; any
   other member (a picture, a printer setting, an OLE2 container) is not XML and is not
   parsed. It refuses a document type, so no entity is ever declared or expanded, and a
   row of more than 16,384 cells. It counts every start tag at any depth, each in exactly
   one budget chosen by its local name alone (openpyxl decides what a tag builds by the
   same name): cells and rows, and the area of every merge, range hyperlink and comment
   reference, which a full load fills cell by cell; shared strings; values, formulas and
   texts; everything else, an sqref list counting one per range. A legacy VML drawing may
   be HTML-like: its parse error is ignored, its counts and its document type refusal are
   kept. The calculation chain, which openpyxl never reads, is left out of the totals
   while nothing but its own relationship and content type name it;
5. each part counts once per time openpyxl reaches it: along every relationship from the
   package root, whatever its type, as often as its source names the relationship (a sheet
   named by twenty <sheet> entries counts twenty times), never around a cycle. Only a target
   mode of exactly "External", as openpyxl compares it, leaves the package. The unpacked
   cap counts each member's bytes once per time it is reached as well.

The caps, with what a file at each one measured (shipped state, one probe at a time):

- `XLSX_MAX_CELLS` (500,000) for the styled modes: cells, rows (each counts twice, a row
  with a height costing about two cells) and range areas together. 476,000 cells cost
  226 MB and 4.8 s; 250,000 rows with a height about 244 MB.
- `XLSX_MAX_STREAM_CELLS` (2,000,000) for ``stream``, which builds one row at a time; it
  bounds the inspection itself (4.2 s at the cap).
- `XLSX_MAX_STRINGS` (1,000,000) in every mode: openpyxl reads the whole shared string table
  even when it streams (120 MB of short texts cost 829 MB uncapped; at the cap 190 MB, 11 s).
- `XLSX_MAX_VALUES` (1,500,000; the stream cap in ``stream``) for values, formulas and
  texts, a shared string's text included (4,000,000 empty elements in one cell cost 386 MB
  uncapped; 1,490,000 values outside any cell 160 MB).
- `XLSX_MAX_ELEMENTS` (100,000) in every mode for everything else (a style, a name, a rule,
  a run of rich text, a chart part, a range of an sqref list): each becomes an object of
  0.4 to 1.5 KB (200,000 styles cost 287 MB uncapped, in the streamed mode too; at the cap
  181 MB).

Each cap bounds its own share; a file built to sit at all of them at once peaked at 432 MB
in the styled modes (250,000 rows with a height, 99,000 styles, 990,000 texts and 499,000
more values; 366 MB with the values spent outside any cell), pinned by a test at a tenth of
the caps. The inspection is linear: about 1 us per tag, 1.1 s at the cell cap.

Three modes, one per kind of caller:

- ``stream``: openpyxl's read-only mode with cached values. A sheet is streamed a row at a
  time (200k cells: +2.5 MB); the shared strings, styles and names are read whole, within
  their caps. Values only: no widths, merges, panes or images. Its parse errors are lazy,
  raised while the caller iterates; they name the BytesIO, never a path.
- ``read``: the full workbook with formulas and styles, ``keep_links=False``, so nothing an
  external link names is kept. The styled model and the editor's loss report use it.
- ``edit``: the full workbook ready to be saved back, with ``keep_links=True`` and, exactly
  when the package has ``xl/vbaProject.bin``, ``keep_vba=True``: an .xlsm saved without it
  loses its macro part. VAF never runs a macro in any mode.

Every refusal is `OfficeFileUnreadable`, with English words naming no path and a stable
``reason`` for a caller that words it itself: ``invalid``, ``xls``, ``encrypted``,
``too_large``, ``too_many_cells``. openpyxl raises at least six classes for a damaged package
(lxml's XMLSyntaxError, ElementTree's ParseError, TypeError, ValueError, KeyError, OSError),
so every error of the load becomes "not a valid Excel file" too; the library only ever saw
bytes. Shipped installs run openpyxl without defusedxml, which is why the document type is
refused here rather than left to the library.

NAMED BOUNDARY, the facade: the Excel half is exported (`vaf.open_workbook`,
`vaf.read_workbook`, `vaf.OfficeFileUnreadable`), because four in-tree readers hand-rolled an
uncapped openpyxl opener and every embedder showing a workbook would do the same. The Word
and PowerPoint openers stay internal: their callers are all VAF's own lanes, and what an
embedder needs to know about them (open from bytes, answer the library's error with words of
your own) is said where `vaf.describe_error` is documented in docs/EMBEDDING.md.
"""
import io
import posixpath
import re
import zipfile
from collections import Counter
from pathlib import Path
from xml.parsers import expat

__all__ = ["OFFICE_OPEN_MAX_BYTES", "OfficeFileUnreadable", "XLSX_MAX_CELLS",
           "XLSX_MAX_ELEMENTS", "XLSX_MAX_STREAM_CELLS", "XLSX_MAX_STRINGS",
           "XLSX_MAX_UNPACKED_BYTES", "XLSX_MAX_VALUES", "open_powerpoint", "open_word",
           "open_workbook"]

OFFICE_OPEN_MAX_BYTES = 100 * 1024 * 1024
XLSX_MAX_UNPACKED_BYTES = 128 * 1024 * 1024
XLSX_MAX_CELLS = 500_000
XLSX_MAX_STREAM_CELLS = 2_000_000
XLSX_MAX_STRINGS = 1_000_000
XLSX_MAX_ELEMENTS = 100_000
XLSX_MAX_VALUES = 1_500_000
# A row with a height costs a full load about twice what a cell does (885 against 420 bytes),
# so it counts twice against the cell cap: a file at every cap then peaks at 433 MB in the
# styled modes, 638 MB when a row counted once.
_ROW_WEIGHT = 2
# Excel's column count: no row Excel writes holds more cells.
_MAX_ROW_CELLS = 16_384
_MAX_ROWS = 1_048_576

_OLE2_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# A password-protected Office file is an OLE2 container holding this stream; its name is
# stored in UTF-16LE in the container's directory.
_ENCRYPTED_STREAM = "EncryptedPackage".encode("utf-16-le")
_WORKBOOK_MODES = ("stream", "read", "edit")
_CHUNK = 64 * 1024
# XML in any encoding but UTF-8 starts with one of these (byte order marks, UTF-16 and
# UTF-32 without one, EBCDIC). Excel writes UTF-8 only.
_NOT_UTF8 = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff", b"<\x00", b"\x00<",
             b"\x00\x00\x00<", b"\x4c\x6f\xa7\x94")
_UTF8_BOM = b"\xef\xbb\xbf"
_XML_ENCODINGS = frozenset(("utf-8", "utf8", "us-ascii", "ascii"))
_REL_NAMESPACES = frozenset((
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "http://purl.oclc.org/ooxml/officeDocument/relationships"))
# Paths from the package root are followed as deep as openpyxl follows relationships
# (package, workbook, sheet, drawing, chart, picture, and a margin); a factor past this is
# over every cap anyway.
_MAX_DEPTH = 8
_MAX_FACTOR = 10 ** 9
# An Excel package has one path per part or so; a package with more is not one.
_MAX_PATHS = 100_000
_VALUE_ELEMENTS = frozenset(("v", "f", "is", "t"))
_CALC_CHAIN_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml"
# Elements whose range openpyxl fills cell by cell in a full load: a merge makes a
# MergedCell, a hyperlink and a comment a cell, for every position of the range.
_AREA_ELEMENTS = frozenset(("mergeCell", "hyperlink", "comment"))
_REF = re.compile(r"\$?([A-Za-z]{1,3})?\$?([0-9]{1,7})?")


class OfficeFileUnreadable(ValueError):
    """The file is not a package the library opens, or too large to open here. Its text
    names no path: "not a valid Word file", "not a valid Excel file", "too large to open
    here (over 100 MB)", "too large to open here (over 500,000 cells)". ``reason`` is a
    stable code for a caller that words the refusal itself: ``invalid``, ``xls``,
    ``encrypted``, ``too_large`` or ``too_many_cells``."""

    REASONS = ("invalid", "xls", "encrypted", "too_large", "too_many_cells")

    def __init__(self, message: str, reason: str = "invalid"):
        super().__init__(message)
        self.reason = reason if reason in self.REASONS else "invalid"


def _package_bytes(path, max_bytes: int) -> io.BytesIO:
    # Read once, up to one byte past the bound: a size asked before the read could change
    # before it. An OSError (missing, no permission) is the caller's to answer, through
    # describe_error, which keeps only its reason.
    with open(Path(path), "rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise OfficeFileUnreadable(
            f"too large to open here (over {max_bytes // (1024 * 1024)} MB)", "too_large")
    return io.BytesIO(data)


def _open(path, max_bytes: int, label: str, opener, not_found):
    package = _package_bytes(path, max_bytes)
    try:
        return opener(package)
    except (ValueError, KeyError, zipfile.BadZipFile, not_found) as e:
        raise OfficeFileUnreadable(f"not a valid {label} file") from e


def open_word(path, *, max_bytes: int = OFFICE_OPEN_MAX_BYTES):
    """The python-docx ``Document`` of the file at ``path``, opened from its bytes."""
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError
    return _open(path, max_bytes, "Word", Document, PackageNotFoundError)


def open_powerpoint(path, *, max_bytes: int = OFFICE_OPEN_MAX_BYTES):
    """The python-pptx ``Presentation`` of the file at ``path``, opened from its bytes."""
    from pptx import Presentation
    from pptx.exc import PackageNotFoundError
    return _open(path, max_bytes, "PowerPoint", Presentation, PackageNotFoundError)


def _check_unpacked(zf: zipfile.ZipFile, max_unpacked: int) -> None:
    """Refuse a package whose members declare more than ``max_unpacked`` bytes in all.
    Format-neutral: any zip-based Office package can be held to it."""
    _refuse_unpacked(sum(info.file_size for info in zf.infolist()), max_unpacked)


def _refuse_unpacked(total: int, max_unpacked: int) -> None:
    if total > max_unpacked:
        raise OfficeFileUnreadable(
            f"too large to open here (over {max_unpacked // (1024 * 1024)} MB unpacked)",
            "too_large")


def _area(ref: str) -> int:
    """How many cells a reference covers ("B2" 1, "A1:CV20000" 2,000,000, "A:A" a whole
    column). A reference that does not read as one counts 1."""
    total = 0
    for part in ref.split()[:64]:
        corners = part.split(":")
        if len(corners) > 2:
            return _MAX_ROWS * _MAX_ROW_CELLS
        bounds = []
        for corner in corners:
            match = _REF.fullmatch(corner)
            if not match or not any(match.groups()):
                bounds = None
                break
            col, row = match.groups()
            index = 0
            for letter in (col or "").upper():
                index = index * 26 + ord(letter) - 64
            bounds.append((index or None, int(row) if row else None))
        if not bounds:
            total += 1
            continue
        cols = [c for c, _ in bounds if c] or [1, _MAX_ROW_CELLS]
        rows = [r for _, r in bounds if r] or [1, _MAX_ROWS]
        if len(bounds) == 2 and len(cols) == 1 and bounds[0][0] is None:
            cols = [1, _MAX_ROW_CELLS]
        if len(bounds) == 2 and len(rows) == 1 and bounds[0][1] is None:
            rows = [1, _MAX_ROWS]
        total += (max(cols) - min(cols) + 1) * (max(rows) - min(rows) + 1)
    return max(total, 1)


class _Refused(Exception):
    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


class _Counts:
    __slots__ = ("cells", "strings", "values", "elements")

    def __init__(self):
        self.cells = self.strings = self.values = self.elements = 0


def _not_utf8(head: bytes) -> bool:
    """True for XML in another encoding than UTF-8, decided by the bytes, never by the name:
    a byte order mark, EBCDIC, or a NUL in the first two bytes next to "<", white space or
    another NUL, which is how expat detects UTF-16 and UTF-32 without a byte order mark. A
    printer setting starts with its device name in UTF-16 ("M" then a NUL) and is not XML."""
    if head.startswith(_NOT_UTF8):
        return True
    first = head[:2]
    return b"\x00" in first and all(byte in b"\x00< \t\r\n" for byte in first)


class _Inspection:
    """One pass of expat over every member of the package that is XML, whatever its name,
    its relationships or its root say, before openpyxl sees any of it. Every start tag is
    counted, at any depth and in any member, in exactly one budget chosen by its local name
    alone, the way openpyxl itself decides what a tag builds:

    - ``c`` (a cell) and ``row`` (twice: a row with a height costs about two cells) and the
      area of every ``mergeCell``, ``hyperlink`` and ``comment`` reference, which a full load
      fills cell by cell, against the cell cap;
    - ``si`` (a shared string) against `XLSX_MAX_STRINGS`;
    - ``v``, ``f``, ``is`` and ``t`` (a value, a formula, a text) against `XLSX_MAX_VALUES`;
    - every other tag, and every range of an ``sqref`` list beyond the first, against
      `XLSX_MAX_ELEMENTS`: each becomes an object of about 0.4 to 1.5 KB.

    It refuses a document type (so no entity is ever declared or expanded), XML in any
    encoding but UTF-8, and a row of more than 16,384 cells. A member that is not XML (a
    picture, a printer setting, an OLE2 container) is not parsed. A legacy VML drawing is
    HTML-like where older writers made it: its parse error is ignored, its counts so far and
    its document type refusal are kept. Each member's counts are kept, so `_inspect` can
    count a part once per time openpyxl reaches it."""

    def __init__(self, mode: str, max_cells: int):
        stream = mode == "stream"
        self.cell_limit = XLSX_MAX_STREAM_CELLS if stream else max_cells
        self.value_limit = XLSX_MAX_STREAM_CELLS if stream else XLSX_MAX_VALUES
        self.total = _Counts()
        self.members: dict = {}
        self.references: Counter = Counter()
        self.relationships: list = []
        self.overrides: dict = {}

    def check(self, counts: _Counts, factor: int = 1) -> None:
        if counts.cells * factor > self.cell_limit:
            raise _Refused(f"too large to open here (over {self.cell_limit:,} cells)",
                           "too_many_cells")
        if counts.strings * factor > XLSX_MAX_STRINGS:
            raise _Refused(f"too large to open here (over {XLSX_MAX_STRINGS:,} different "
                           "texts)", "too_large")
        if counts.values * factor > self.value_limit:
            raise _Refused(f"too large to open here (over {self.value_limit:,} values and "
                           "formulas)", "too_large")
        if counts.elements * factor > XLSX_MAX_ELEMENTS:
            raise _Refused(f"too large to open here (over {XLSX_MAX_ELEMENTS:,} styles, "
                           "names and other entries)", "too_large")

    def member(self, zf: zipfile.ZipFile, info: zipfile.ZipInfo, counted: bool = True) -> None:
        name = info.filename
        own = _Counts()
        self.members[name] = own
        total = self.total if counted else _Counts()
        rows: list = []
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

        def invalid(*_args):
            raise _Refused("not a valid Excel file", "invalid")

        def declaration(_version, encoding, _standalone):
            if encoding and encoding.lower() not in _XML_ENCODINGS:
                invalid()

        tick = [0]

        def checked() -> None:
            # Every 1,024 tags: the totals overshoot a cap by at most that much before the
            # refusal. A member left out of the totals is held to the caps on its own, which
            # bounds the time its inspection takes.
            tick[0] += 1
            if tick[0] >= 1024:
                tick[0] = 0
                self.check(total)

        def start(tag, attrs):
            local = tag.rpartition(" ")[2]
            if local == "c":
                own.cells += 1
                total.cells += 1
                if rows:
                    rows[-1] += 1
                    if rows[-1] > _MAX_ROW_CELLS:
                        invalid()
                checked()
                return
            if local in _VALUE_ELEMENTS:
                own.values += 1
                total.values += 1
                checked()
                return
            if local == "row":
                own.cells += _ROW_WEIGHT
                total.cells += _ROW_WEIGHT
                rows.append(0)
                checked()
                return
            if local == "si":
                own.strings += 1
                total.strings += 1
                checked()
                return
            if local in _AREA_ELEMENTS and "ref" in attrs:
                area = _area(attrs["ref"])
                own.cells += area
                total.cells += area
                self.check(total)
            else:
                ranges = len(attrs["sqref"].split()) if "sqref" in attrs else 1
                own.elements += max(1, ranges)
                total.elements += max(1, ranges)
                checked()
            # openpyxl follows a relationship id on structural elements (a sheet, a drawing,
            # a chart, a picture, a table), never on a cell, a value or a text.
            for key, value in attrs.items():
                if key.rpartition(" ")[0] in _REL_NAMESPACES:
                    self.references[(name, value)] += 1
            if local == "Relationship" and name.endswith(".rels"):
                self.relationships.append((name, attrs.get("Id", ""), attrs.get("Type", ""),
                                           attrs.get("Target", ""),
                                           attrs.get("TargetMode", "")))
            elif local == "Override" and name == "[Content_Types].xml":
                self.overrides[attrs.get("PartName", "").lstrip("/")] = attrs.get(
                    "ContentType", "")

        def end(tag):
            if rows and tag.rpartition(" ")[2] == "row":
                rows.pop()

        parser.StartDoctypeDeclHandler = invalid
        parser.EntityDeclHandler = invalid
        parser.XmlDeclHandler = declaration
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        with zf.open(info) as fh:
            first = True
            decided = False
            while True:
                block = fh.read(_CHUNK)
                if first:
                    if not block:
                        return
                    if _not_utf8(block):
                        invalid()
                    first = False
                if not decided and block:
                    body = block[3:] if block.startswith(_UTF8_BOM) else block
                    head = body.lstrip(b" \t\r\n")
                    if head:
                        if head[:1] != b"<":
                            return
                        decided = True
                try:
                    parser.Parse(block, not block)
                except expat.ExpatError:
                    if name.lower().endswith(".vml"):
                        self.check(total)
                        return
                    raise
                if not block:
                    self.check(total)
                    return


def _rels_source(rels_name: str) -> str:
    """The part a relationships part belongs to: xl/_rels/workbook.xml.rels is
    xl/workbook.xml's, _rels/.rels the package's."""
    folder, _, file = rels_name.rpartition("/")
    parent = folder.rpartition("/")[0] if folder.endswith("_rels") else folder
    return posixpath.join(parent, file[:-len(".rels")]) if parent else file[:-len(".rels")]


def _resolve(source: str, target: str) -> str:
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(posixpath.dirname(source), target))


def _calc_chain_only(name: str, links, overrides) -> bool:
    """True for the calculation chain when nothing but its own relationship and content type
    names it: openpyxl never reads that part, and it holds a ``c`` per formula cell."""
    if name != "xl/calcChain.xml":
        return False
    if overrides.get(name, _CALC_CHAIN_TYPE) != _CALC_CHAIN_TYPE:
        return False
    return all(kind.endswith("/calcChain") for _s, _r, kind, target in links if target == name)


def _inspect(zf: zipfile.ZipFile, mode: str, max_cells: int, max_unpacked: int) -> _Counts:
    """Run `_Inspection` over every member, then count each part once per time openpyxl
    reaches it: through every relationship that names it, whatever its type (an
    ``External`` target excepted, compared as openpyxl compares it), as often as its source
    part names that relationship, and as often as the source is itself reached. A sheet named
    by twenty <sheet> entries counts twenty times; a pivot cache named by the workbook and
    each pivot table counts once per name, which openpyxl reads once."""
    inspection = _Inspection(mode, max_cells)
    infos = zf.infolist()
    first = [i for i in infos if i.filename.endswith(".rels") or i.filename == "[Content_Types].xml"]
    for info in first:
        inspection.member(zf, info)
    links = []
    for source_rels, rid, kind, target, target_mode in inspection.relationships:
        if target_mode == "External" or not target:
            continue
        source = _rels_source(source_rels)
        links.append((source, rid, kind, _resolve(source, target)))
    for info in infos:
        if info in first:
            continue
        counted = not _calc_chain_only(info.filename, links, inspection.overrides)
        inspection.member(zf, info, counted=counted)
    uses: dict = {}
    for source, rid, _kind, target in links:
        uses.setdefault(source, []).append(
            (target, max(1, inspection.references[(source, rid)])))
    # Paths from the package root that visit no part twice, as deep as openpyxl follows
    # them (package, workbook, sheet, drawing, chart, picture): openpyxl follows no cycle,
    # and a part reached on no path counts once.
    reached: Counter = Counter()
    steps = [0]

    def walk(source: str, times: int, depth: int, path: frozenset) -> None:
        for target, count in uses.get(source, ()):
            if target in path:
                continue
            steps[0] += 1
            if steps[0] > _MAX_PATHS:
                raise _Refused("not a valid Excel file", "invalid")
            factor = min(times * count, _MAX_FACTOR)
            reached[target] = min(reached[target] + factor, _MAX_FACTOR)
            if depth < _MAX_DEPTH:
                walk(target, factor, depth + 1, path | {target})

    walk("", 1, 1, frozenset({""}))
    calc_chain = {name for name in inspection.members
                  if _calc_chain_only(name, links, inspection.overrides)}
    total = _Counts()
    unpacked = 0
    sizes = {info.filename: info.file_size for info in infos}
    for name, counts in inspection.members.items():
        factor = max(1, reached.get(name, 0))
        unpacked += sizes.get(name, 0) * factor
        if name in calc_chain:
            continue
        total.cells += counts.cells * factor
        total.strings += counts.strings * factor
        total.values += counts.values * factor
        total.elements += counts.elements * factor
    inspection.check(total)
    _refuse_unpacked(unpacked, max_unpacked)
    return total


def _workbook_package(path, mode: str, max_bytes: int, max_unpacked_bytes: int,
                      max_cells: int):
    """The checked package: its bytes and its member names. Raises OfficeFileUnreadable
    for anything over a cap or not a zip, before any XML of it is parsed."""
    package = _package_bytes(path, max_bytes)
    data = package.getvalue()
    if data[:len(_OLE2_SIGNATURE)] == _OLE2_SIGNATURE:
        if _ENCRYPTED_STREAM in data:
            raise OfficeFileUnreadable(
                "a password-protected workbook, which cannot be opened here; save a copy "
                "without a password", "encrypted")
        raise OfficeFileUnreadable(
            "an Excel 97-2003 file (.xls), which cannot be opened here; save it as .xlsx",
            "xls")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except MemoryError:
        raise
    except Exception as e:
        raise OfficeFileUnreadable("not a valid Excel file") from e
    with zf:
        _check_unpacked(zf, max_unpacked_bytes)
        try:
            _inspect(zf, mode, max_cells, max_unpacked_bytes)
        except _Refused as e:
            raise OfficeFileUnreadable(str(e), e.reason) from None
        except (MemoryError, OfficeFileUnreadable):
            raise
        except Exception as e:
            # Damaged XML or a damaged, encrypted or unsupported member: openpyxl would
            # fail on it as well.
            raise OfficeFileUnreadable("not a valid Excel file") from e
        names = frozenset(zf.namelist())
    return data, names


def _load_workbook(openpyxl, data: bytes, mode: str, names) -> object:
    if mode == "stream":
        kwargs = {"read_only": True, "data_only": True}
    elif mode == "read":
        kwargs = {"read_only": False, "data_only": False, "keep_links": False}
    else:
        kwargs = {"read_only": False, "data_only": False, "keep_links": True,
                  "keep_vba": "xl/vbaProject.bin" in names, "rich_text": False}
    try:
        return openpyxl.load_workbook(io.BytesIO(data), **kwargs)
    except MemoryError:
        raise
    except Exception as e:
        raise OfficeFileUnreadable("not a valid Excel file") from e


def _import_openpyxl():
    try:
        import openpyxl
    except ImportError as e:
        raise ImportError(
            "Excel support is not installed: pip install 'vaf[docs]' (openpyxl)") from e
    return openpyxl


def _check_mode(mode) -> None:
    if mode not in _WORKBOOK_MODES:
        raise ValueError(f"unknown mode {mode!r}: one of 'stream', 'read', 'edit'")


def open_workbook(path, *, mode: str = "read", max_bytes: int = OFFICE_OPEN_MAX_BYTES,
                  max_unpacked_bytes: int = XLSX_MAX_UNPACKED_BYTES,
                  max_cells: int = XLSX_MAX_CELLS):
    """The openpyxl ``Workbook`` of the .xlsx or .xlsm at ``path``, opened from its bytes
    after the package caps (see the module docstring). ``mode`` is ``"stream"``
    (read-only, cached values, no cell cap), ``"read"`` (full, formulas and styles, external
    links dropped) or ``"edit"`` (full, ready to save back, macros kept). Raises ValueError
    for another mode and ImportError naming ``vaf[docs]`` without openpyxl, both before the
    file is touched; OfficeFileUnreadable for a file over a cap or not a workbook; and the
    OSError of reading the file (answer it with `vaf.describe_error`)."""
    _check_mode(mode)
    openpyxl = _import_openpyxl()
    data, names = _workbook_package(path, mode, max_bytes, max_unpacked_bytes, max_cells)
    return _load_workbook(openpyxl, data, mode, names)
