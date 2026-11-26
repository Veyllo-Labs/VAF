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
4. one pass of expat over every member that is XML (`_Inspection`), in every mode. It
   refuses a document type (so no entity is ever declared or expanded, below expat's own
   amplification limit too), XML in any encoding but UTF-8 (a UTF-16 sheet hid every cell
   from a byte pattern), and a row of more than 16,384 cells. It counts cells and rows, the
   area of every merge, range hyperlink and comment (a full load fills each range cell by
   cell), shared strings and every other element, against their caps;
5. a part openpyxl would parse once per reference (a sheet per <sheet> entry, a drawing,
   comment, table or pivot table per relationship of its sheet, a chart per frame) must be
   named once; a picture named more than once is counted once per use against the
   unpacked cap.

The caps, with what a file at each one measured (shipped state, one probe at a time):

- `XLSX_MAX_CELLS` (500,000) for the styled modes: cells, rows (each counts twice, a row
  with a height costing about two cells) and range areas together. 476,000 cells cost
  226 MB and 4.8 s; 250,000 rows with a height about 244 MB.
- `XLSX_MAX_STREAM_CELLS` (5,000,000) for ``stream``, which builds one row at a time; it
  bounds the inspection itself (4.6 s at the cap).
- `XLSX_MAX_STRINGS` (1,000,000) in every mode: openpyxl reads the whole shared string table
  even when it streams (120 MB of short texts cost 829 MB uncapped; at the cap 190 MB, 11 s).
- `XLSX_MAX_ELEMENTS` (100,000) in every mode for everything else (a style, a name, a rule,
  a chart part): each becomes an object of 0.6 to 1.5 KB (200,000 styles cost 287 MB
  uncapped, in the streamed mode too; at the cap 181 MB).

Each cap bounds its own share; a file built to sit at all of them at once peaked at 433 MB
in the styled modes (250,000 rows with a height, 100,000 styles, 1,000,000 texts; 392 MB with
the cells spent on cells), pinned by a test at a tenth of the caps. The inspection is linear:
about 2 us per element, 1 s at the cell cap.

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
           "XLSX_MAX_UNPACKED_BYTES", "open_powerpoint", "open_word", "open_workbook"]

OFFICE_OPEN_MAX_BYTES = 100 * 1024 * 1024
XLSX_MAX_UNPACKED_BYTES = 128 * 1024 * 1024
XLSX_MAX_CELLS = 500_000
XLSX_MAX_STREAM_CELLS = 5_000_000
XLSX_MAX_STRINGS = 1_000_000
XLSX_MAX_ELEMENTS = 100_000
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
# The relationship types whose target openpyxl parses once per reference: a sheet per
# <sheet> entry, a drawing, comment, table or pivot table per relationship of its sheet, a
# chart per frame of its drawing.
_PER_REFERENCE = ("/worksheet", "/chartsheet", "/comments", "/drawing", "/chart", "/table",
                  "/pivotTable")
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


class _Inspection:
    """One pass of expat over the package's XML, before openpyxl sees any of it. It refuses
    what Excel never writes and what would let a small file cost a large load, and counts
    what the load would build:

    - a document type (and with it every entity, so nothing is ever expanded) or an XML
      encoding other than UTF-8: "not a valid Excel file";
    - a row of more than 16,384 cells (Excel's column count): "not a valid Excel file";
    - cells (each ``c`` start tag, each ``row`` twice, and the area of every merge,
      hyperlink and comment range, which a full load fills cell by cell) against the cell
      cap;
    - shared strings (each ``si``) against `XLSX_MAX_STRINGS`, in every mode: openpyxl reads
      the whole table even when it streams;
    - every other element (a style, a name, a rule, a chart part) against
      `XLSX_MAX_ELEMENTS`, in every mode: each one becomes an object of about 0.6 to 1.5 KB;
    - the references to each part, so a part openpyxl would parse once per reference is
      parsed by it once only (see `_PER_REFERENCE`).

    Elements inside a cell (its value, formula, inline text) are part of the cell. A member
    that does not start with "<" (a picture, a printer setting) and a legacy VML drawing are
    not XML openpyxl parses and are skipped; a member that is XML in another encoding is
    refused."""

    def __init__(self, mode: str, max_cells: int):
        self.cell_limit = XLSX_MAX_STREAM_CELLS if mode == "stream" else max_cells
        self.areas = mode != "stream"
        self.cells = 0
        self.strings = 0
        self.elements = 0
        self.references: Counter = Counter()
        self.relationships: list = []

    def _cells_up(self, amount: int) -> None:
        self.cells += amount
        if self.cells > self.cell_limit:
            raise _Refused(f"too large to open here (over {self.cell_limit:,} cells)",
                           "too_many_cells")

    def _element_up(self) -> None:
        self.elements += 1
        if self.elements > XLSX_MAX_ELEMENTS:
            raise _Refused(f"too large to open here (over {XLSX_MAX_ELEMENTS:,} styles, "
                           "names and other entries)", "too_large")

    def member(self, zf: zipfile.ZipFile, info: zipfile.ZipInfo, rels: bool) -> None:
        name = info.filename
        state = {"root": None, "cell": 0, "row": None}
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

        def invalid(*_args):
            raise _Refused("not a valid Excel file", "invalid")

        def declaration(_version, encoding, _standalone):
            if encoding and encoding.lower() not in _XML_ENCODINGS:
                invalid()

        def start(tag, attrs):
            if state["cell"]:
                state["cell"] += 1
                return
            local = tag.rpartition(" ")[2]
            if state["root"] is None:
                state["root"] = local
            if state["root"] == "sst":
                if local == "si":
                    self.strings += 1
                    if self.strings > XLSX_MAX_STRINGS:
                        raise _Refused(f"too large to open here (over {XLSX_MAX_STRINGS:,} "
                                       "different texts)", "too_large")
                return
            if local == "c":
                state["cell"] = 1
                if state["row"] is not None:
                    state["row"] += 1
                    if state["row"] > _MAX_ROW_CELLS:
                        invalid()
                self._cells_up(1)
                return
            if local == "row":
                state["row"] = 0
                self._cells_up(_ROW_WEIGHT)
                return
            if self.areas and local in _AREA_ELEMENTS and "ref" in attrs:
                self._cells_up(_area(attrs["ref"]))
            else:
                self._element_up()
            for key, value in attrs.items():
                namespace, _, _local = key.rpartition(" ")
                if namespace in _REL_NAMESPACES:
                    self.references[(name, value)] += 1
            if rels and local == "Relationship":
                self.relationships.append((name, attrs.get("Id", ""), attrs.get("Type", ""),
                                           attrs.get("Target", ""),
                                           attrs.get("TargetMode", "")))

        def end(tag):
            if state["cell"]:
                state["cell"] -= 1
            elif tag.rpartition(" ")[2] == "row":
                state["row"] = None

        parser.StartDoctypeDeclHandler = invalid
        parser.EntityDeclHandler = invalid
        parser.XmlDeclHandler = declaration
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        with zf.open(info) as fh:
            first = True
            decided = rels
            while True:
                block = fh.read(_CHUNK)
                if first:
                    if block.startswith(_NOT_UTF8):
                        invalid()
                    first = False
                if not decided and block:
                    body = block[3:] if block.startswith(_UTF8_BOM) else block
                    head = body.lstrip(b" \t\r\n")
                    if head:
                        if head[:1] != b"<":
                            return
                        decided = True
                parser.Parse(block, not block)
                if not block:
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


def _inspect(zf: zipfile.ZipFile, mode: str, max_cells: int, max_unpacked: int) -> None:
    """Run `_Inspection` over the package, then refuse a part openpyxl would parse more than
    once and count each picture once per reference against the unpacked cap."""
    inspection = _Inspection(mode, max_cells)
    infos = [info for info in zf.infolist() if not info.is_dir()]
    for info in infos:
        if info.filename.endswith(".rels"):
            inspection.member(zf, info, rels=True)
    pictures: Counter = Counter()
    targets: Counter = Counter()
    links = []
    for source_rels, rid, kind, target, target_mode in inspection.relationships:
        if target_mode.lower() == "external" or not target:
            continue
        source = _rels_source(source_rels)
        links.append((source, rid, kind, _resolve(source, target)))
    image_parts = {t for _s, _r, kind, t in links if kind.endswith("/image")}
    other_parts = {t for _s, _r, kind, t in links if not kind.endswith("/image")}
    skipped = (image_parts - other_parts)
    for info in infos:
        name = info.filename
        if name.endswith(".rels") or name in skipped or name.lower().endswith(".vml"):
            continue
        inspection.member(zf, info, rels=False)
    for source, rid, kind, target in links:
        uses = max(1, inspection.references[(source, rid)])
        if kind.endswith("/image"):
            pictures[target] += uses
        elif kind.endswith(_PER_REFERENCE):
            targets[target] += uses
    if any(count > 1 for count in targets.values()):
        # A sheet, drawing, chart, comment, table or pivot table named twice: Excel never
        # writes that, and openpyxl would parse the part once per name.
        raise _Refused("not a valid Excel file", "invalid")
    sizes = {info.filename: info.file_size for info in infos}
    extra = sum(sizes.get(part, 0) * (count - 1) for part, count in pictures.items())
    _refuse_unpacked(sum(sizes.values()) + extra, max_unpacked)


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
