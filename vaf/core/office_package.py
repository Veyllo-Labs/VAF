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
package before openpyxl sees any of it, because what a workbook costs is not its file size
(a 401 KB file once peaked at 857 MB). In order:

1. at most `OFFICE_OPEN_MAX_BYTES` of file is read; an OLE2 container is named, a
   password-protected workbook or an Excel 97-2003 .xls;
2. the zip members may declare `XLSX_MAX_UNPACKED_BYTES` in all, and a member over 1 MiB at
   most 200 times its compressed size (real workbooks measured at most 28:1);
3. `_Inspection` reads every member with expat, whatever its name or the relationships
   naming it say: it refuses a document type (no entity is expanded), XML in any encoding
   but UTF-8, a row past 16,384 cells, a row or a text of more than 200,000 tokens, a
   token of over 1 MB and a text in more than 100,000 pieces, and charges every token (tag,
   attribute, namespace declaration, comment, processing instruction, piece of text) by
   what openpyxl builds of it, text at its decoded width;
4. `_openpyxl_reads` asks openpyxl's own discovery which members its load opens and how
   often (a sheet named by twenty <sheet> entries twenty times), and the caps apply to
   those counts: cells, shared strings, values, other entries, attributes and text.

The caps, the counting rules and what a file at each cap measured are in
docs/documents/EXCEL_WORKBOOK.md. Steps 2 to 4 are a pre-filter, cheap and clear refusals,
and not the guarantee: crafted files beat every estimate of what a load costs. Every load
runs in an isolated worker process with a hard memory and time limit
(vaf/core/workbook_pool.py), which runs the pre-filter (`_checked_package`) and openpyxl on
the bytes this process read; ``workbook_workers`` 0 runs both here instead. Three modes, one
per kind of caller:

- ``stream``: openpyxl's read-only mode with cached values, ``keep_links=False``, in the
  worker, which hands the rows over in batches (a `vaf.WorkbookStream`). A sheet is
  streamed a row at a time, under its own cell cap; the shared strings, styles and names
  are read whole, within their caps. Values only. Its parse errors are lazy, raised while
  the caller iterates, as OfficeFileUnreadable.
- ``read``: the full workbook with formulas and styles, ``keep_links=False``, so nothing an
  external link names is kept. The styled model and the editor's loss report use it.
- ``edit``: the full workbook ready to be saved back, with ``keep_links=True`` and, exactly
  when the package has ``xl/vbaProject.bin``, ``keep_vba=True``: an .xlsm saved without it
  loses its macro part. VAF never runs a macro in any mode.

Every refusal is `OfficeFileUnreadable`, with English words naming no path and a stable
``reason``: ``invalid``, ``xls``, ``encrypted``, ``too_large``, ``too_many_cells``. Every
error of the load itself becomes "not a valid Excel file" too (openpyxl raised six classes
over 1,500 damaged packages); the library only ever saw bytes. Shipped installs run openpyxl
without defusedxml, which is why the document type is refused here.

NAMED BOUNDARY, the facade: the Excel half is exported (`vaf.open_workbook`,
`vaf.read_workbook`, `vaf.OfficeFileUnreadable`), because four in-tree readers hand-rolled an
uncapped openpyxl opener and every embedder showing a workbook would do the same. The Word
and PowerPoint openers stay internal: their callers are all VAF's own lanes, and what an
embedder needs to know about them (open from bytes, answer the library's error with words of
your own) is said where `vaf.describe_error` is documented in docs/EMBEDDING.md.
"""
import functools
import io
import zipfile
from collections import Counter, namedtuple
from pathlib import Path
from typing import Optional
from xml.parsers import expat

__all__ = ["OFFICE_OPEN_MAX_BYTES", "OfficeFileUnreadable", "XLSX_MAX_ATTRIBUTES",
           "XLSX_MAX_CELLS", "XLSX_MAX_ELEMENTS", "XLSX_MAX_STREAM_CELLS", "XLSX_MAX_STRINGS",
           "XLSX_MAX_UNPACKED_BYTES", "XLSX_MAX_VALUES", "open_powerpoint", "open_word",
           "open_workbook"]

OFFICE_OPEN_MAX_BYTES = 100 * 1024 * 1024
XLSX_MAX_UNPACKED_BYTES = 128 * 1024 * 1024
XLSX_MAX_CELLS = 500_000
XLSX_MAX_STREAM_CELLS = 2_000_000
XLSX_MAX_STRINGS = 1_000_000
XLSX_MAX_ELEMENTS = 100_000
XLSX_MAX_VALUES = 1_500_000
# Every attribute and namespace declaration outside a row or a text read whole. One costs
# openpyxl about 246 bytes in a part it parses whole (200,000 tags of 15 attributes: 683 MB),
# so a tag has no free allowance: one of one attribute would add 343 MB to the values budget
# spent in such a part. A cell format with every attribute Excel writes carries 8 attributes
# per style entry, so the entries cap binds first (29,000 formats as Excel writes them:
# 404,884 attributes, 97,429 entries). A row openpyxl keeps whole costs its attributes past
# the eight a writer puts on every row (`_KEPT_ROW_ATTRIBUTES`).
XLSX_MAX_ATTRIBUTES = 1_000_000
# A row with a height costs a full load about twice what a cell does (885 against 420 bytes),
# so it counts twice against the cell cap (500,000 rows counted once cost 488 MB, 249,000
# counted twice 275 MB).
_ROW_WEIGHT = 2
# Excel's column count: no row Excel writes holds more cells.
_MAX_ROW_CELLS = 16_384
_MAX_ROWS = 1_048_576
# openpyxl's own limit for a column (``ZZZ``), past Excel's ``XFD``: a range of it is built.
_MAX_COLUMNS = 18_278
# Bytes the parser may read without completing a token: expat builds a tag's attributes
# all at once, so one tag of 12 million attributes ran out of memory inside the inspection.
# Every other token class reports as it goes; the longest stretch in an honest workbook was
# 608 bytes, and a text, which may hold 32,767 characters in a cell, arrives in pieces.
_MAX_TOKEN_BYTES = 1024 * 1024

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
# openpyxl's generic reader keeps an attribute without a namespace, so a plain ``id`` on a
# chart frame or a table part and a plain ``embed`` on a picture are followed as well.
_PLAIN_REL_KEYS = frozenset(("id", "embed"))
# While the inspection reads, the sum over all members may reach twice each cap: a member
# the load never opens (the calculation chain beside its sheet) is counted there too.
_PASS_SLACK = 2
# openpyxl builds a whole worksheet (about 14 KB) for every <sheet> entry.
_SHEET_WEIGHT = 30
# A part larger than this unpacks to at most _MAX_RATIO times its compressed size. Excel and
# LibreOffice files measured at most 28:1 (one uniform column of 500,000 rows); the original
# bomb, one 400 MB string in a 401 KB file, is 1,028:1.
_RATIO_FREE_BYTES = 1024 * 1024
_MAX_RATIO = 200
_VALUE_ELEMENTS = frozenset(("v", "f", "is", "t"))
# The tags of openpyxl's run model: a run, its format and the format's fields, a phonetic run.
# Every load reads with rich_text=False, so openpyxl reads a shared string (an ``si`` of the
# ``sst`` root) and an inline string (an ``is`` of a cell) with ``Text.from_tree(...)
# .content``, one text at a time, and keeps only its characters: below such a text these tags
# cost parse time and nothing that stays (100,000 strings of two runs, 1.9 million tags: 11 s
# and the 15 MB of their characters, as plain texts), so they count as values there.
_RUN_ELEMENTS = frozenset((
    "r", "rPr", "rFont", "charset", "family", "b", "i", "strike", "outline", "shadow",
    "condense", "extend", "color", "sz", "u", "vertAlign", "scheme", "rPh", "phoneticPr"))
# openpyxl builds two elements whole before it reads them: a row (the worksheet reader keeps
# its subtree until the row ends) and such a text. Either holds at most this many tokens
# (tags, attributes, comments): one row of 1.4 million tags cost 604 MB, 802 MB streamed.
# An honest row of 16,384 cells with a shared formula each is 131,000 tokens; a text has room
# for 14,000 runs of full format where Excel keeps at most 32,767 characters in a cell.
_MAX_HELD_TOKENS = 200_000
# expat reports text in pieces (each line end, character or entity reference and CDATA
# boundary), and the tree builder openpyxl reads sheets and shared strings with keeps every
# piece as its own string until the next tag, a comment or an instruction in between
# included: 10 MB of "ab\n" cost 219 MB. So one text, from one tag to the next, runs to at
# most this many pieces, about 6 MB; an honest cell text of 32,767 characters with a line
# end after each is 32,767.
_MAX_TEXT_PIECES = 100_000
# A row openpyxl's worksheet reader keeps whole, attributes and all, until the sheet is
# bound: one with an attribute other than ``r`` and ``spans`` outside any namespace.
# LibreOffice writes seven on every row (600,000 such rows streamed: 472 MB, against 114 MB
# without them), so eight are free and the row's weight in the cells budget pays for them;
# every further one costs an attribute (13,300 rows of 1,000 cost 1,039 MB).
_TRANSIENT_ROW_KEYS = frozenset(("r", "spans"))
_KEPT_ROW_ATTRIBUTES = 8
# The standard library's tree builder keeps every distinct tag and attribute name, its
# namespace included, twice (as bytes and as text) for as long as it reads the part: 1,000
# names in a namespace of 400 KB cost 798 MB, 1,000,000 short ones 363 MB streamed. Each
# distinct name of a member costs twice its decoded length and this much more.
_NAME_BYTES = 400
# expat keeps every distinct element and attribute name of a member, with its prefix, and
# every distinct prefix, for as long as it reads it, and the inspection reads every member,
# the ones no load opens too (79,800 names in one of them cost the inspection 54 MB;
# 1,000,000 prefixes 161 MB). The names come from the format's vocabulary, so an honest
# part uses a few (112 at most in the workbooks measured); a part may use this many, and
# this many bytes of them.
_MAX_NAMES = 4_096
_MAX_NAME_BYTES = 1024 * 1024
# pyexpat decodes a tag's whole name, its namespace included, at every start and end tag, and
# openpyxl's tree builder copies and hashes it there too, so one long namespace made each
# short tag cost a pass over it (1 MB of namespace, 20,000 tags: 17 s in the inspection
# alone). The format's own namespaces are under 100 characters; a name, its namespace
# included, or a namespace may have this many.
_MAX_NAME_LENGTH = 1_024
# lxml keeps every text node of a part openpyxl parses whole at about 125 bytes, whatever
# its length (1,000,000 values with a line end after each: 125 MB more than without).
_NODE_BYTES = 128
# Elements whose range openpyxl fills cell by cell in a full load: a merge makes a
# MergedCell, a hyperlink and a comment a cell, for every position of the range.
_AREA_ELEMENTS = frozenset(("mergeCell", "hyperlink", "comment"))
# What a child of a container builds (`_containers`): an entry, a worksheet, the cells of its
# ``ref``, a cell.
_ENTRY, _SHEET, _AREA, _CELL = range(4)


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


def read_at_most(fh, limit: int) -> bytes:
    """An open binary handle's bytes from where it stands, at most ``limit + 1`` of them, so
    a result longer than ``limit`` means the file is larger (the caller refuses it).

    ``fh.read(limit + 1)`` is not that: CPython allocates a buffer of the whole requested size
    before the read and shrinks it after (measured: a 1,000-byte file read with a 100 MB
    limit peaked at 100 MB, buffered or raw). Linux never touches those pages; Windows
    charges the commit, and a Windows runner's working set grew 60 to 99 MB per workbook
    open, which this allocation most likely explains (inferred; not yet confirmed by a
    Windows run). Here a regular file is read with one buffer of its size plus one byte,
    or of ``limit + 1`` when it is that large (the refused case, peak the limit); one that
    grew since its size was read, or a handle without a size (a pipe), is read on in 1 MB
    pieces, whose join holds up to twice what was read for a moment. In this module
    because the workbook worker imports it already."""
    import os
    want = limit + 1
    try:
        size = os.fstat(fh.fileno()).st_size - fh.tell()
    except (AttributeError, OSError, ValueError, io.UnsupportedOperation):
        size = -1
    if size >= want:
        return fh.read(want)
    chunks, got = [], 0
    if size >= 0:
        first = fh.read(size + 1)
        if len(first) <= size:
            return first
        chunks, got = [first], len(first)
    while got < want:
        chunk = fh.read(min(want - got, 1 << 20))
        if not chunk:
            break
        chunks.append(chunk)
        got += len(chunk)
    return chunks[0] if len(chunks) == 1 else b"".join(chunks)


def _file_too_large(max_bytes: int) -> OfficeFileUnreadable:
    return OfficeFileUnreadable(
        f"too large to open here (over {max_bytes // (1024 * 1024)} MB)", "too_large")


def _is_open_file(source) -> bool:
    """Whether a caller handed over an open binary file rather than a path."""
    return hasattr(source, "read")


def _package_bytes(path, max_bytes: int) -> io.BytesIO:
    if _is_open_file(path):
        return io.BytesIO(_PackageFile(path, max_bytes).data())
    # Read once, up to one byte past the bound: a size asked before the read could change
    # before it. An OSError (missing, no permission) is the caller's to answer, through
    # describe_error, which keeps only its reason.
    with open(Path(path), "rb") as fh:
        data = read_at_most(fh, max_bytes)
    if len(data) > max_bytes:
        raise _file_too_large(max_bytes)
    return io.BytesIO(data)


_NOT_A_REGULAR_FILE = ("not a regular file (a link, a pipe or a device, or a folder that "
                       "moved while it was opened), which is not opened here")


class _PackageFile:
    """A workbook file opened now and read later: the ``workbook`` queue takes its lease
    first and calls the reader inside it, so a request that waits, or is refused as busy,
    holds no copy of the file (up to 100 MB each, which memory admission does not count).

    The file is OPENED before the wait, through `path_jail.open_for_read`: the handle fixes
    the file the caller checked, so a folder swapped for a link while the request waits
    (up to the queue's 15 s) changes nothing, a link as the last component is refused, and a
    pipe or a device is refused at once instead of blocking a slot. Its size comes from the
    handle (over ``max_bytes`` is refused before the wait; the read enforces the bound again,
    since the file can grow). Each call reads from the start of the same handle, so a second
    read (the streamed fallback) reads the same file. Use it in a ``with`` block: the handle
    is closed on every way out. A ``PathEscape`` carries the path, so it becomes an
    `OfficeFileUnreadable` that names none.

    An open binary file instead of a path is used as it is: whoever opened it decided which
    file it is, so nothing is opened by name again. It must be seekable, is read from its start
    whatever its position, is held to ``max_bytes`` the same way and stays open, since closing
    it is up to whoever opened it."""

    def __init__(self, path, max_bytes: int):
        import os
        self.max_bytes = max_bytes
        # The bytes' SHA-256 and their count, once `revision` has read them.
        self._revision: Optional[str] = None
        self.size = 0
        self._given = _is_open_file(path)
        if self._given:
            self._fh = path
            if path.seek(0, os.SEEK_END) > max_bytes:
                raise _file_too_large(max_bytes)
            return
        from vaf.core.path_jail import PathEscape, open_for_read
        raw = os.path.abspath(os.fspath(path))
        try:
            self._fh = open_for_read(raw, expect_folder=os.path.realpath(os.path.dirname(raw)))
        except PathEscape:
            raise OfficeFileUnreadable(_NOT_A_REGULAR_FILE, "invalid") from None
        try:
            if os.fstat(self._fh.fileno()).st_size > max_bytes:
                raise _file_too_large(max_bytes)
        except BaseException:
            self._fh.close()
            raise

    def data(self) -> bytes:
        self._fh.seek(0)
        data = read_at_most(self._fh, self.max_bytes)
        if len(data) > self.max_bytes:
            raise _file_too_large(self.max_bytes)
        return data

    def __call__(self) -> bytes:
        data = self.data()
        _refuse_ole2(data)
        return data

    def revision(self) -> str:
        """The SHA-256 of the file's bytes, streamed from the same handle the reads read (no
        copy held, no queue lease needed), and remembered: a calculated read keys its cache
        on it. Over ``max_bytes`` is refused as the read refuses it."""
        if self._revision is None:
            from vaf.core.file_revision import digest_of_handle
            self._fh.seek(0)
            digest, size = digest_of_handle(self._fh, self.max_bytes)
            if size > self.max_bytes:
                raise _file_too_large(self.max_bytes)
            self._revision, self.size = digest, size
        return self._revision

    def close(self) -> None:
        if not self._given:
            self._fh.close()

    def __enter__(self) -> "_PackageFile":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


_SHEET_KINDS = ("worksheet", "chartsheet")
_SHEET_STATES = ("visible", "hidden", "veryHidden")


def _sheet_meta(workbook) -> dict:
    """What a read-only workbook knows of its sheets without reading a row: each sheet's kind
    (``worksheet`` or ``chartsheet``) and state, in workbook order, and the active sheet's
    index. Read by the stream's worker for its open answer, and here with the worker off."""
    from openpyxl.chartsheet import Chartsheet
    sheets = [workbook[name] for name in workbook.sheetnames]
    kinds = ["chartsheet" if isinstance(sheet, Chartsheet) else "worksheet" for sheet in sheets]
    states = []
    for sheet in sheets:
        state = str(getattr(sheet, "sheet_state", None) or "visible")
        states.append(state if state in _SHEET_STATES else "visible")
    try:
        active = sheets.index(workbook.active) if workbook.active is not None else 0
    except (ValueError, IndexError):
        active = 0
    return {"kinds": kinds, "states": states, "active": active}


def _package_reader(path, max_bytes: int) -> _PackageFile:
    """The workbook at ``path``, or the open file, held now and read inside the lease
    (`_PackageFile`)."""
    return _PackageFile(path, max_bytes)


def _open(path, max_bytes: int, label: str, opener, not_found):
    package = _package_bytes(path, max_bytes)
    try:
        return opener(package)
    except (ValueError, KeyError, zipfile.BadZipFile, not_found) as e:
        raise OfficeFileUnreadable(f"not a valid {label} file") from e


def open_word(path, *, max_bytes: int = OFFICE_OPEN_MAX_BYTES):
    """The python-docx ``Document`` of the file at ``path``, opened from its bytes. ``path``
    may be an open binary file: read from its start and left open."""
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError
    return _open(path, max_bytes, "Word", Document, PackageNotFoundError)


def open_powerpoint(path, *, max_bytes: int = OFFICE_OPEN_MAX_BYTES):
    """The python-pptx ``Presentation`` of the file at ``path``, opened from its bytes.
    ``path`` may be an open binary file: read from its start and left open."""
    from pptx import Presentation
    from pptx.exc import PackageNotFoundError
    return _open(path, max_bytes, "PowerPoint", Presentation, PackageNotFoundError)


def _check_unpacked(zf: zipfile.ZipFile, max_unpacked: int) -> None:
    """Refuse a package whose members declare more than ``max_unpacked`` bytes in all, or a
    member over 1 MiB that declares more than 200 times its compressed size. Format-neutral:
    any zip-based Office package can be held to it."""
    for info in zf.infolist():
        if (info.file_size > _RATIO_FREE_BYTES
                and info.file_size > _MAX_RATIO * max(1, info.compress_size)):
            raise OfficeFileUnreadable(
                f"too large to open here (a part unpacks to over {_MAX_RATIO} times its "
                "size)", "too_large")
    _refuse_unpacked(sum(info.file_size for info in zf.infolist()), max_unpacked)


def _refuse_unpacked(total: int, max_unpacked: int) -> None:
    if total > max_unpacked:
        raise OfficeFileUnreadable(
            f"too large to open here (over {max_unpacked // (1024 * 1024)} MB unpacked)",
            "too_large")


def _area(ref: str) -> int:
    """How many cells a reference covers, read with openpyxl's own ``range_boundaries``
    ("B2" 1, "A1:CV00020000" 2,000,000, "A:A" a whole column). A reference openpyxl does
    not read as one range counts as the whole sheet."""
    from openpyxl.utils.cell import range_boundaries
    try:
        min_col, min_row, max_col, max_row = range_boundaries(ref)
    except (ValueError, TypeError):
        return _MAX_ROWS * _MAX_COLUMNS
    # As ``Worksheet.iter_rows`` reads them: a bound of 0 or None is the sheet's extent (a
    # comment over "A1:CV0" on a sheet whose last cell is in row 1,000 built 100,000 cells),
    # and nothing is clamped, since openpyxl builds columns up to ZZZ.
    cols = abs((max_col or _MAX_COLUMNS) - (min_col or 1)) + 1
    rows = abs((max_row or _MAX_ROWS) - (min_row or 1)) + 1
    return cols * rows


@functools.cache
def _containers() -> dict:
    """Every element whose children openpyxl builds whatever their names, with what a child
    builds and the name the reader expects: each ``NestedSequence`` field of a class a load
    imports (``fonts``, ``tableColumns``, ``pivotCaches``, 50 in openpyxl 3.1) makes one
    object of every child, a worksheet for a child of ``sheets`` and the cells of its
    ``ref`` for one of ``commentList``; the worksheet reader makes a cell of every child of a
    ``row``. Read from openpyxl's descriptors, so a new container counts with no change here."""
    import openpyxl.reader.excel  # noqa: F401 - imports every class a load builds
    from openpyxl.descriptors.sequence import NestedSequence
    from openpyxl.descriptors.serialisable import Serialisable

    found: dict = {}
    classes = [Serialisable]
    while classes:
        cls = classes.pop()
        classes.extend(cls.__subclasses__())
        for name, desc in vars(cls).items():
            if isinstance(desc, NestedSequence):
                found.setdefault(name, set()).add(getattr(desc.expected_type, "tagname", ""))
    containers = {name: (_ENTRY, frozenset(tags)) for name, tags in found.items()}
    containers["sheets"] = (_SHEET, containers["sheets"][1])
    containers["commentList"] = (_AREA, containers["commentList"][1])
    containers["row"] = (_CELL, frozenset(("c",)))
    return containers


class _Refused(Exception):
    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


# The budgets, kept as a list of [cells, strings, values, entries, attributes, text bytes]
# while counting.
_Counts = namedtuple("_Counts", "cells strings values elements attributes text")
_CELLS, _STRINGS, _VALUES, _ELEMENTS, _ATTRIBUTES, _TEXT = range(6)


def _local(name: str) -> str:
    """The local name of an expat name, given as ``uri local prefix``, ``uri local`` or
    ``local``."""
    parts = name.split(" ")
    return parts[1] if len(parts) == 3 else parts[-1]


def _namespace(name: str) -> str:
    return name.split(" ")[0] if " " in name else ""


def _width(text: str) -> int:
    """The bytes CPython stores a character of ``text`` in: one string holds every
    character as wide as its widest, so one emoji makes a long text four times its size."""
    if text.isascii():
        return 1
    widest = max(text)
    return 4 if widest > "\uffff" else 2 if widest > "\xff" else 1


def _not_utf8(head: bytes) -> bool:
    """True for XML in another encoding than UTF-8, decided by the bytes, never by the name:
    a byte order mark, EBCDIC, or a NUL in the first two bytes next to "<", white space or
    another NUL, which is how expat detects UTF-16 and UTF-32 without a byte order mark. A
    printer setting starts with its device name in UTF-16 ("M" then a NUL) and is not XML."""
    if head.startswith(_NOT_UTF8):
        return True
    first = head[:2]
    return b"\x00" in first and all(byte in b"\x00< \t\r\n" for byte in first)


# The handlers of a document type declaration: none is ever reached past the refusal of the
# declaration itself, and each refuses again should a parser report one anyway.
_REFUSED_HANDLERS = ("StartDoctypeDeclHandler", "EndDoctypeDeclHandler", "EntityDeclHandler",
                     "UnparsedEntityDeclHandler", "NotationDeclHandler", "ElementDeclHandler",
                     "AttlistDeclHandler", "ExternalEntityRefHandler", "SkippedEntityHandler",
                     "NotStandaloneHandler")


class _Inspection:
    """One pass of expat over every member of the package, whatever its name, its
    relationships or its root say, before openpyxl sees any of it. It refuses a document type
    (no entity is declared or expanded), XML in any encoding but UTF-8, a row of more than
    16,384 children, a row or a text of more than 200,000 tokens, a token of over 1 MB and
    a text in more than 100,000 pieces, and charges every token of a member, at any depth,
    by what openpyxl builds of it. A
    child of a container (`_containers`, and the root of a relationships part), a comment
    and a processing instruction among them, costs what the container builds; any other
    tag, and a child under another name than the container expects, costs by its local
    name: ``c``, ``row`` (twice) and the area of a ``mergeCell``, ``hyperlink`` or
    ``comment`` reference as cells; ``si`` as a shared string; ``v``, ``f``, ``is`` and
    ``t``, and the tags of a run and its format below a shared or an inline string, as
    values; every other tag, comment and processing instruction as an entry, a range of an
    ``sqref`` list each and a ``sheet`` as 30 (a whole worksheet of about 14 KB). Every
    attribute and namespace declaration costs one attribute, or one token of the row or
    text read whole it sits in, and on a row openpyxl keeps whole each past the eight a
    writer puts there costs an attribute as well. Text, and an
    attribute's value, costs its decoded width in bytes, a shared string once more for the
    copy openpyxl makes of it, against the unpacked cap. A member that is not XML (a
    picture, a printer setting) is not parsed; a legacy VML drawing may be HTML-like, so
    its parse error is ignored and its counts so far kept. While it reads, the sum over all
    members is held to twice each cap, which bounds its time; the caps proper apply in
    `_inspect` to what the load opens."""

    def __init__(self, mode: str, max_cells: int,
                 max_unpacked: int = XLSX_MAX_UNPACKED_BYTES):
        stream = mode == "stream"
        self.cell_limit = XLSX_MAX_STREAM_CELLS if stream else max_cells
        self.value_limit = XLSX_MAX_STREAM_CELLS if stream else XLSX_MAX_VALUES
        self.text_limit = max_unpacked
        self.total = [0, 0, 0, 0, 0, 0]
        self.members: dict = {}
        self.references: Counter = Counter()
        self.nodes: dict = {}
        # Per member: the attributes and declarations counted in a row or text read whole,
        # which lxml keeps when the member is a part it parses whole.
        self.held: dict = {}

    def check(self, counts, slack: int = 1) -> None:
        cells, strings, values, elements, attributes, text = counts[:6]
        if cells > self.cell_limit * slack:
            raise _Refused(f"too large to open here (over {self.cell_limit:,} cells)",
                           "too_many_cells")
        if strings > XLSX_MAX_STRINGS * slack:
            raise _Refused(f"too large to open here (over {XLSX_MAX_STRINGS:,} different "
                           "texts)", "too_large")
        if values > self.value_limit * slack:
            raise _Refused(f"too large to open here (over {self.value_limit:,} values and "
                           "formulas)", "too_large")
        if elements > XLSX_MAX_ELEMENTS * slack:
            raise _Refused(f"too large to open here (over {XLSX_MAX_ELEMENTS:,} styles, "
                           "names and other entries)", "too_large")
        if attributes > XLSX_MAX_ATTRIBUTES * slack:
            raise _Refused(f"too large to open here (over {XLSX_MAX_ATTRIBUTES:,} attributes "
                           "of styles, names and other entries)", "too_large")
        if text > self.text_limit * slack:
            raise _Refused(f"too large to open here (over {self.text_limit // (1024 * 1024)} "
                           "MB of text)", "too_large")

    def member(self, zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
        name = info.filename
        own = self.members[name] = [0, 0, 0, 0, 0, 0]
        total = self.total
        tick = [0]
        containers = _containers()
        # The open elements, each as [local name, children so far]; the root of a
        # relationships part is a container too: openpyxl's RelationshipList makes a
        # relationship of every child.
        stack: list = []
        relationships = name.endswith(".rels")
        # The depth of the text being read (0: none): below it a run costs a value; whether
        # it is a shared string; and the largest shared string's bytes, which openpyxl
        # copies once more (``.replace('x005F_', '')``).
        text = [0, False]
        shared = [0]
        # The characters of that text and its widest one: openpyxl joins its runs into one
        # string as wide as the widest of them.
        whole = [0, 1]
        # The text since the last tag: its pieces, characters and widest character. It is
        # charged when it ends, at the next tag or the end of the member, or with its text.
        run = [0, 0, 1]
        # The distinct names expat keeps, prefixes included, and the ones the tree builder
        # keeps, which openpyxl runs without prefixes, by their hash.
        names: set = set()
        kept_names: set = set()
        name_bytes = [0]
        self.nodes[name] = 0
        self.held[name] = 0
        # The depth of the row or text openpyxl holds whole (0: none), and its tokens so far.
        held = [0, 0]
        # Where the last token started.
        last = [0]
        # No interning: pyexpat would keep every distinct name for the whole member.
        parser = expat.ParserCreate(namespace_separator=" ", intern=None)
        # Names come with their prefix, so every distinct qname, which expat keeps for the
        # whole member, is a distinct name here too.
        parser.namespace_prefixes = True
        parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

        def invalid(*_args):
            raise _Refused("not a valid Excel file", "invalid")

        def declaration(_version, encoding, _standalone):
            last[0] = parser.CurrentByteIndex
            if encoding and encoding.lower() not in _XML_ENCODINGS:
                invalid()

        def add(budget: int, weight: int) -> None:
            own[budget] += weight
            total[budget] += weight
            # Every 1,024 tokens, which bounds the pass's own time: the caps proper apply in
            # `_inspect`, to what the load opens.
            tick[0] += 1
            if tick[0] >= 1024:
                tick[0] = 0
                self.check(total, _PASS_SLACK)

        def hold(count: int) -> bool:
            """Count tokens against the row or text read whole, if one is open."""
            if not held[0]:
                return False
            held[1] += count
            if held[1] > _MAX_HELD_TOKENS:
                raise _Refused(f"too large to open here (one row or one cell's text has over "
                               f"{_MAX_HELD_TOKENS:,} parts)", "too_large")
            return True

        def area(attrs) -> None:
            if "ref" in attrs:
                add(_CELLS, _area(attrs["ref"]))
            else:
                add(_ELEMENTS, 1)

        def by_name(local, attrs) -> None:
            if local == "c":
                add(_CELLS, 1)
            elif local == "row":
                add(_CELLS, _ROW_WEIGHT)
            elif local in _VALUE_ELEMENTS:
                add(_VALUES, 1)
            elif local == "si":
                add(_STRINGS, 1)
            elif local in _AREA_ELEMENTS:
                area(attrs)
            else:
                add(_ELEMENTS, _SHEET_WEIGHT if local == "sheet"
                    else len(attrs.get("sqref", "").split()) or 1)

        def child(attrs):
            """A new child of the open element: it counts against the row or text read
            whole, and a child of a container costs what the container builds of it, which
            is returned with the names the container expects."""
            last[0] = parser.CurrentByteIndex
            hold(1)
            parent = stack[-1] if stack else None
            if parent is None:
                return None
            parent[1] += 1
            if parent[1] > _MAX_ROW_CELLS and parent[0] == "row":
                invalid()
            if relationships and len(stack) == 1:
                container = (_ENTRY, ("Relationship",))
            else:
                container = containers.get(parent[0])
            if container:
                if container[0] == _CELL:
                    add(_CELLS, 1)
                elif container[0] == _AREA:
                    area(attrs)
                else:
                    add(_ELEMENTS, _SHEET_WEIGHT if container[0] == _SHEET else 1)
            return container

        def flush() -> None:
            self.nodes[name] += 1
            if text[0]:
                whole[0] += run[1]
                whole[1] = max(whole[1], run[2])
            else:
                add(_TEXT, run[1] * run[2])
            run[:] = [0, 0, 1]

        def named(key: str) -> None:
            mark = hash(key)
            if mark not in names:
                names.add(mark)
                name_bytes[0] += len(key)
                if len(names) > _MAX_NAMES or name_bytes[0] > _MAX_NAME_BYTES:
                    raise _Refused(f"too large to open here (one part uses too many different "
                                   f"names (over {_MAX_NAMES:,}, or over 1 MB of them))",
                                   "too_large")
                if len(key) > _MAX_NAME_LENGTH:
                    raise _Refused(f"too large to open here (a name or namespace of over "
                                   f"{_MAX_NAME_LENGTH:,} characters)", "too_large")
                # A prefixed name is ``uri local prefix``; the tree builder keeps ``uri local``.
                if key.count(" ") == 2:
                    key = key.rpartition(" ")[0]
                    mark = hash(key)
                if key[:1] == "\0" or mark in kept_names:
                    return
                kept_names.add(mark)
                add(_TEXT, 2 * len(key) * _width(key) + _NAME_BYTES)

        def start(tag, attrs):
            if run[0]:
                flush()
            local = _local(tag)
            named(tag)
            container = child(attrs)
            parent = stack[-1] if stack else None
            if not text[0] and ((local == "si" and len(stack) == 1 and stack[0][0] == "sst")
                                or (local == "is" and parent and parent[0] == "c")):
                text[:] = [len(stack) + 1, local == "si"]
            if not held[0] and (text[0] or local == "row"):
                held[:] = [len(stack) + 1, 0]
            stack.append([local, 0])
            if attrs:
                if (local == "row" and len(attrs) > _KEPT_ROW_ATTRIBUTES
                        and any(" " not in key and key not in _TRANSIENT_ROW_KEYS
                                for key in attrs)):
                    add(_ATTRIBUTES, len(attrs) - _KEPT_ROW_ATTRIBUTES)
                if not hold(len(attrs)):
                    add(_ATTRIBUTES, len(attrs))
                else:
                    self.held[name] += len(attrs)
                # An attribute's value is text, held at its decoded width; the widest
                # value's width is taken for all of a tag's, which can only charge more.
                values = "".join(attrs.values())
                add(_TEXT, len(values) * _width(values))
                for key in attrs:
                    named(key)
            # Under another name than the expected one a child costs its own name as well,
            # since the worksheet reader dispatches some names at any depth.
            if container and local in container[1]:
                pass
            elif text[0] and local in _RUN_ELEMENTS:
                add(_VALUES, 1)
            else:
                by_name(local, attrs)
            # openpyxl follows a relationship id only from a table part, a chart frame and a
            # picture; each of them costs an entry, which bounds what is kept here.
            if local in ("tablePart", "chart", "blip"):
                for key, value in attrs.items():
                    if key in _PLAIN_REL_KEYS or _namespace(key) in _REL_NAMESPACES:
                        self.references[(name, local, value)] += 1

        def unnamed(*_args):
            # A comment or a processing instruction: lxml keeps it in the tree of a part
            # openpyxl parses whole, and a container builds an object of it, so it costs
            # what a tag of no known name costs.
            if not child({}):
                add(_ELEMENTS, 1)

        def namespace(prefix, uri):
            # expat reports ``xmlns=""`` as (None, None).
            prefix, uri = prefix or "", uri or ""
            last[0] = parser.CurrentByteIndex
            if len(uri) > _MAX_NAME_LENGTH:
                raise _Refused(f"too large to open here (a name or namespace of over "
                               f"{_MAX_NAME_LENGTH:,} characters)", "too_large")
            # expat keeps every distinct prefix for the whole member, as it keeps a name; no
            # name begins with a NUL, and the tree builder keeps no prefix.
            named("\0" + prefix)
            if not hold(1):
                add(_ATTRIBUTES, 1)
            else:
                self.held[name] += 1
            # lxml keeps every declaration with a copy of its namespace: 1,500 tags of 20
            # declarations of URIs up to 20 KB cost 54 MB more than charged without it.
            add(_TEXT, len(uri) * _width(uri) + len(prefix))

        def characters(data):
            # A piece of text: the tree builder keeps it apart until the next tag, and the
            # text it joins into is as wide as its widest character.
            last[0] = parser.CurrentByteIndex
            run[0] += 1
            if run[0] > _MAX_TEXT_PIECES:
                raise _Refused(f"too large to open here (one text in over "
                               f"{_MAX_TEXT_PIECES:,} pieces)", "too_large")
            run[1] += len(data)
            if run[2] < 4 and not data.isascii():
                run[2] = max(run[2], _width(data))

        def end(_tag):
            if run[0]:
                flush()
            # A completed end tag is progress too: without it a deep nest of end tags reads as
            # one long token and is refused for that rather than for what it holds.
            last[0] = parser.CurrentByteIndex
            if text[0] == len(stack):
                cost = whole[0] * whole[1]
                add(_TEXT, cost)
                if text[1]:
                    shared[0] = max(shared[0], cost)
                text[0] = 0
                whole[:] = [0, 1]
            if held[0] == len(stack):
                held[0] = 0
            stack.pop()

        for handler in _REFUSED_HANDLERS:
            setattr(parser, handler, invalid)
        parser.XmlDeclHandler = declaration
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.StartNamespaceDeclHandler = namespace
        parser.CommentHandler = unnamed
        parser.ProcessingInstructionHandler = unnamed
        parser.CharacterDataHandler = characters
        fed = 0
        with zf.open(info) as fh:
            block = fh.read(_CHUNK)
            if block and _not_utf8(block):
                invalid()
            # Not XML (a picture, a printer setting): its first byte past white space and a
            # byte order mark is not "<". Every other member is parsed to its end.
            head = (block[3:] if block.startswith(_UTF8_BOM) else block).lstrip(b" \t\r\n")
            if not block or head[:1] not in (b"<", b""):
                return
            while True:
                try:
                    parser.Parse(block, not block)
                except expat.ExpatError:
                    if name.lower().endswith(".vml"):
                        return
                    raise
                if not block:
                    if run[0]:
                        flush()
                    add(_TEXT, shared[0])
                    return
                fed += len(block)
                if fed - last[0] > _MAX_TOKEN_BYTES:
                    raise _Refused(f"too large to open here (one tag of over "
                                   f"{_MAX_TOKEN_BYTES // (1024 * 1024)} MB)", "too_large")
                block = fh.read(_CHUNK)


def _openpyxl_reads(zf: zipfile.ZipFile, mode: str, references: Counter,
                    streamed: Counter | None = None) -> Counter:
    """How often openpyxl's load opens each member, found with openpyxl's own discovery
    rather than a walk of our own: the content types (`Manifest`), the workbook part as
    `_find_workbook_part` picks it, the sheets as `WorkbookParser.find_sheets` yields them
    (each entry a load), every target as `get_dependents` resolves it. As `ExcelReader.read`
    does: the shared strings, styles, theme and properties; each sheet's relationships; in
    the styled modes (and for a chartsheet always) the comments, drawings and pivot tables a
    sheet names by their relationship's type, a table once per ``tablePart``, and inside a
    drawing a chart per ``chart`` frame and a picture per ``blip``; every pivot cache and
    its records once per worksheet; external links when editing. A legacy VML drawing is
    never parsed while loading and counts nowhere. Counting more than openpyxl opens is the
    safe side; the test suite holds the result against what a real load opens. Each
    relationships part is read once and each level summed over its distinct targets, so the
    cost stays linear whatever the repetition.

    NAMED BOUNDARY: written against openpyxl 3.1's reader internals (``_find_workbook_part``
    is private), so the dependency is capped below 3.2; a new release must pass the
    discovery test before the cap moves."""
    from openpyxl.packaging.manifest import Manifest
    from openpyxl.packaging.relationship import get_dependents, get_rels_path
    from openpyxl.packaging.workbook import WorkbookPackage
    from openpyxl.reader.excel import _find_workbook_part
    from openpyxl.reader.workbook import WorkbookParser
    from openpyxl.drawing.spreadsheet_drawing import SpreadsheetDrawing
    from openpyxl.pivot.table import TableDefinition
    from openpyxl.xml.constants import (ARC_CONTENT_TYPES, ARC_CORE, ARC_CUSTOM, ARC_STYLE,
                                        ARC_THEME, COMMENTS_NS, SHARED_STRINGS)
    from openpyxl.xml.functions import fromstring

    names = set(zf.namelist())
    parsed: dict = {}
    sheet_types = (COMMENTS_NS, TableDefinition.rel_type)

    def deps_of(part: str):
        path = get_rels_path(part)
        if path in names and path not in parsed:
            parsed[path] = get_dependents(zf, path)
        return path, parsed.get(path, ())

    manifest = Manifest.from_tree(fromstring(zf.read(ARC_CONTENT_TYPES)))
    reads = Counter([ARC_CONTENT_TYPES, ARC_CORE, ARC_CUSTOM, ARC_STYLE, ARC_THEME])
    streamed = Counter() if streamed is None else streamed
    strings = manifest.find(SHARED_STRINGS)
    if strings is not None:
        reads[strings.PartName[1:]] += 1
        streamed[strings.PartName[1:]] += 1
    book = _find_workbook_part(manifest).PartName[1:]
    package = WorkbookPackage.from_tree(fromstring(zf.read(book)))
    parser = WorkbookParser(zf, book, keep_links=mode == "edit")
    parser.sheets = package.sheets
    reads.update([book, get_rels_path(book)])
    entries = Counter((rel.target, "chartsheet" in rel.Type) for _s, rel in parser.find_sheets())
    # Each level is summed over its distinct targets before the next is expanded, so a part
    # named by many relationships has its own dependencies read once.
    opened: Counter = Counter()
    linked: Counter = Counter()
    for (part, chart), times in entries.items():
        path, deps = deps_of(part)
        reads.update({part: times, path: times})
        if not chart:
            streamed[part] += times
        for rel in deps if chart or mode != "stream" else ():
            # As `ExcelReader` reads them: the comments, drawings and pivot tables by their
            # relationship's type (`RelationshipList.find`, a chartsheet only its drawings),
            # a table once per ``tablePart`` naming it, whatever its type. A legacy VML
            # drawing is never parsed while loading.
            drawing = rel.Type == SpreadsheetDrawing._rel_type
            typed = drawing or (not chart and rel.Type in sheet_types)
            reads[rel.target] += times * (typed + references[(part, "tablePart", rel.Id)])
            if drawing:
                opened[rel.target] += times
    worksheets = sum(times for (_part, chart), times in entries.items() if not chart)
    for links, times in ((package.pivotCaches, 0 if mode == "stream" else worksheets),
                         (package.externalReferences, 1 if mode == "edit" else 0)):
        for link in links if times else ():
            rel = parser.rels.get(link.id)
            if rel is not None:
                reads[rel.target] += times
                linked[rel.target] += times
    # Inside a part a sheet names: a chart per frame and a picture per use. Inside a pivot
    # cache or an external link: every dependency, with its own relationships part.
    for group, every in ((opened, False), (linked, True)):
        for target, times in group.items():
            path, deps = deps_of(target)
            reads[path] += times
            for dep in deps:
                uses = 1 if every else (references[(target, "chart", dep.Id)]
                                        + references[(target, "blip", dep.Id)])
                reads[dep.target] += uses * times
                reads[get_rels_path(dep.target)] += uses * times
    return Counter({name: count for name, count in reads.items() if name in names and count})


def _inspect(zf: zipfile.ZipFile, mode: str, max_cells: int, max_unpacked: int) -> _Counts:
    """Run `_Inspection` over every member, then hold to the caps what openpyxl's load opens,
    each part as often as it opens it (`_openpyxl_reads`). A member the load never opens
    (the calculation chain, a part no relationship it follows names) counts nowhere, though
    its bytes went through the same refusals."""
    inspection = _Inspection(mode, max_cells, max_unpacked)
    infos = zf.infolist()
    for info in infos:
        inspection.member(zf, info)
    streamed: Counter = Counter()
    reads = _openpyxl_reads(zf, mode, inspection.references, streamed)
    counts = [sum(inspection.members[name][budget] * times for name, times in reads.items())
              for budget in range(6)]
    # Every part openpyxl parses whole rather than row by row: lxml keeps each of its text
    # nodes at 125 bytes.
    sizes = {info.filename: info.file_size for info in infos}
    whole = {name: times - streamed[name] for name, times in reads.items()}
    counts[_TEXT] += _NODE_BYTES * sum(inspection.nodes.get(name, 0) * times
                                       for name, times in whole.items())
    # A row or text read whole is freed row by row only in a sheet; lxml keeps its
    # attributes in every other part (200 rows of 19,600 attributes in the style sheet:
    # 980 MB for a 208 KB file).
    counts[_ATTRIBUTES] += sum(inspection.held.get(name, 0) * times
                               for name, times in whole.items())
    total = _Counts(*counts)
    inspection.check(total)
    _refuse_unpacked(sum(sizes.values()) + sum(sizes[name] * (times - 1)
                                               for name, times in reads.items()),
                     max_unpacked)
    return total


def _refuse_ole2(data: bytes) -> None:
    """Name an OLE2 container: a password-protected workbook or an Excel 97-2003 file. A
    byte compare and one search, no allocation; both sides of the worker run it."""
    if data[:len(_OLE2_SIGNATURE)] == _OLE2_SIGNATURE:
        if _ENCRYPTED_STREAM in data:
            raise OfficeFileUnreadable(
                "a password-protected workbook, which cannot be opened here; save a copy "
                "without a password", "encrypted")
        raise OfficeFileUnreadable(
            "an Excel 97-2003 file (.xls), which cannot be opened here; save it as .xlsx",
            "xls")


def _checked_package(data: bytes, mode: str, max_unpacked_bytes: int,
                     max_cells: int) -> frozenset:
    """The member names of the package in ``data``, after the pre-filter: the zip, the
    unpacked size and ratio, and the inspection. Raises OfficeFileUnreadable for anything
    over a cap or not a workbook, before openpyxl loads any of it. With the worker on, this
    runs in the worker (vaf/core/workbook_pool.py), never in the VAF process."""
    _refuse_ole2(data)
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
        return frozenset(zf.namelist())


def _load_workbook(openpyxl, data: bytes, mode: str, names) -> object:
    if mode == "stream":
        kwargs = {"read_only": True, "data_only": True, "keep_links": False}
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
            "Excel support is not installed: pip install \"vaf[docs]\" (openpyxl)") from e
    return openpyxl


def _check_mode(mode) -> None:
    if mode not in _WORKBOOK_MODES:
        raise ValueError(f"unknown mode {mode!r}: one of 'stream', 'read', 'edit'")


def open_workbook(path, *, mode: str = "read", max_bytes: int = OFFICE_OPEN_MAX_BYTES,
                  max_unpacked_bytes: int = XLSX_MAX_UNPACKED_BYTES,
                  max_cells: int = XLSX_MAX_CELLS, queue_key=None):
    """The workbook at ``path``, opened from its bytes after the package caps (see the module
    docstring), in an isolated worker process (vaf/core/workbook_pool.py). ``mode`` is
    ``"stream"`` (a `WorkbookStream` of the cached values, read row by row from the worker,
    its own cap of `XLSX_MAX_STREAM_CELLS`; ``max_cells`` does not apply), ``"read"`` (the
    full openpyxl ``Workbook``, formulas and styles, external links dropped) or ``"edit"``
    (full, ready to save back, macros kept). For ``read`` and ``edit`` the worker loads the
    file under its memory and time limit first, and only then is the same load made here.
    ``queue_key`` is the person the load waits for in the ``workbook`` queue. ``path`` may be
    an open binary file instead: seekable, read from its start, left open.

    Raises ValueError for another mode and ImportError naming ``vaf[docs]`` without openpyxl,
    both before the file is touched; OfficeFileUnreadable for a file over a cap, over the
    worker's limits or not a workbook; `vaf.QueueBusy` when the queue does not admit the
    load in time; `vaf.ReaderUnavailable` (a RuntimeError) when the worker cannot start here
    or answers out of protocol; and the OSError of reading the file (answer it with
    `vaf.describe_error`)."""
    _check_mode(mode)
    _import_openpyxl()
    # Every mode reads the bytes before it returns (a stream sends them to its worker at the
    # open), so the handle closes here.
    with _package_reader(path, max_bytes) as read:
        return _open_package(read, mode, max_unpacked_bytes=max_unpacked_bytes,
                             max_cells=max_cells, queue_key=queue_key)


def _open_package(read, mode: str, *, max_unpacked_bytes: int, max_cells: int,
                  queue_key=None):
    """`open_workbook` on a `_package_reader`, which the worker pool calls once the load is
    admitted (`workbook_text` falls back to ``stream`` through here with the reader it
    already holds)."""
    _check_mode(mode)
    openpyxl = _import_openpyxl()
    from vaf.core import workbook_pool
    if not workbook_pool.isolated():
        data = read()
        names = _checked_package(data, mode, max_unpacked_bytes, max_cells)
        return _load_workbook(openpyxl, data, mode, names)
    if mode == "stream":
        return workbook_pool.open_stream(read, max_unpacked_bytes=max_unpacked_bytes,
                                         queue_key=queue_key)
    held: dict = {}

    def read_held() -> bytes:
        held["data"] = read()
        return held["data"]

    def load(vba: bool):
        # The same bytes and the same arguments the worker's load survived; its answer says
        # whether the package holds the macro part, so the inspection is not run here.
        return _load_workbook(openpyxl, held["data"], mode,
                              ("xl/vbaProject.bin",) if vba else ())

    return workbook_pool.probe_then(read_held, mode, load,
                                    max_unpacked_bytes=max_unpacked_bytes,
                                    max_cells=max_cells, queue_key=queue_key)
