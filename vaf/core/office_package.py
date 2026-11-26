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
package before openpyxl sees it, because what a workbook costs is not its file size. A 401 KB
xlsx whose sheet holds one 400 MB inline string peaked at 857 MB of memory in 1-2 s, in every
openpyxl mode; the dangerous bytes are the parts the workbook references, and the size each
zip member declares bounds what reading it yields (zipfile stops a member's output there).
So, in order: the file is read up to `OFFICE_OPEN_MAX_BYTES`; an Excel 97-2003 file (the OLE2
signature) is named as such; the sum of the declared member sizes must stay under
`XLSX_MAX_UNPACKED_BYTES` (peak memory measured at about 2.1 times the unpacked bytes, so
about 270 MB at the cap); and for the styled modes the cells are counted against
`XLSX_MAX_CELLS` (a full load costs about 0.4 KB and 8.5 us per cell: about 200 MB and 4 s at
the cap). The count is a streamed pattern match over every member, not only
``xl/worksheets/``: openpyxl loads a worksheet from whatever path the workbook's
relationships name (measured: a sheet moved to ``xl/elsewhere/data.bin`` loaded). It costs
0.32 s for a million cells (37 MB of sheet XML), against 8.5 s for the full load it guards,
and can only over-count, never under.

Three modes, one per kind of caller:

- ``stream``: openpyxl's read-only mode with cached values, memory flat in the size of the
  sheet (200k cells: +2.5 MB). No cell cap. Values only: no widths, merges, panes or images.
  Its parse errors are lazy, raised while the caller iterates; they name the BytesIO, never
  a path.
- ``read``: the full workbook with formulas and styles, ``keep_links=False``, so nothing an
  external link names is kept. The styled model and the editor's loss report use it.
- ``edit``: the full workbook ready to be saved back, with ``keep_links=True`` and, exactly
  when the package has ``xl/vbaProject.bin``, ``keep_vba=True``: an .xlsm saved without it
  loses its macro part. VAF never runs a macro in any mode.

openpyxl raises at least six classes for a damaged package (measured over 1,500 seeded byte
mutations: lxml's XMLSyntaxError, ElementTree's ParseError, TypeError, ValueError, KeyError,
OSError), so every error of the load becomes "not a valid Excel file"; the library only ever
saw bytes, so no other text could carry a path anyway. Shipped installs run openpyxl without
defusedxml; an entity bomb is refused by expat's amplification limit and an external entity
is not resolved (pinned in tests/test_office_package_xlsx.py).

NAMED BOUNDARY, the facade: the Excel half is exported (`vaf.open_workbook`,
`vaf.read_workbook`, `vaf.OfficeFileUnreadable`), because four in-tree readers hand-rolled an
uncapped openpyxl opener and every embedder showing a workbook would do the same. The Word
and PowerPoint openers stay internal: their callers are all VAF's own lanes, and what an
embedder needs to know about them (open from bytes, answer the library's error with words of
your own) is said where `vaf.describe_error` is documented in docs/EMBEDDING.md.
"""
import io
import re
import zipfile
from pathlib import Path

__all__ = ["OFFICE_OPEN_MAX_BYTES", "OfficeFileUnreadable", "XLSX_MAX_CELLS",
           "XLSX_MAX_UNPACKED_BYTES", "open_powerpoint", "open_word", "open_workbook"]

OFFICE_OPEN_MAX_BYTES = 100 * 1024 * 1024
XLSX_MAX_UNPACKED_BYTES = 128 * 1024 * 1024
XLSX_MAX_CELLS = 500_000

_OLE2_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# The start tag of a cell, with or without a namespace prefix: "<c " or "<x:c>", never
# "<cols", "<col", "<cfRule" or an end tag "</x:c>". A prefix has no "/", ":", "<", ">" or
# space, so the pattern cannot run past the tag it starts in.
_CELL_ELEMENT = re.compile(rb"<(?:[^\s<>/:]*:)?c[\s/>]")
_TAG_NAME_END = re.compile(rb"[\s/>]")
_COUNT_CHUNK = 1024 * 1024
_WORKBOOK_MODES = ("stream", "read", "edit")


class OfficeFileUnreadable(ValueError):
    """The file is not a package the library opens, or too large to open here. Its text
    names no path: "not a valid Word file", "not a valid Excel file", "too large to open
    here (over 100 MB)", "too large to open here (over 500,000 cells)"."""


def _package_bytes(path, max_bytes: int) -> io.BytesIO:
    # Read once, up to one byte past the bound: a size asked before the read could change
    # before it. An OSError (missing, no permission) is the caller's to answer, through
    # describe_error, which keeps only its reason.
    with open(Path(path), "rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise OfficeFileUnreadable(
            f"too large to open here (over {max_bytes // (1024 * 1024)} MB)")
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
    if sum(info.file_size for info in zf.infolist()) > max_unpacked:
        raise OfficeFileUnreadable(
            f"too large to open here (over {max_unpacked // (1024 * 1024)} MB unpacked)")


def _count_cells(zf: zipfile.ZipFile, limit: int, *, chunk: int = _COUNT_CHUNK) -> int:
    """An upper bound of the cell elements in the package, counted without parsing, stopping
    once it passes ``limit``. Every member is streamed, since a worksheet can sit at any
    path. A tag cut by the end of a chunk is decided with the next one: whatever follows
    the last "<" is carried over while its name is not finished, so no split of the stream
    changes the count, whatever the length of the prefix. Text that only looks like a cell
    tag (inside CDATA or a comment) can raise the count, never lower it."""
    count = 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        carry = b""
        with zf.open(info) as fh:
            while True:
                block = fh.read(chunk)
                window = carry + block
                cut = len(window)
                if block:
                    last = window.rfind(b"<")
                    if last >= 0 and not _TAG_NAME_END.search(window, last + 1):
                        cut = last
                count += len(_CELL_ELEMENT.findall(window, 0, cut))
                if count > limit or not block:
                    break
                carry = window[cut:]
        if count > limit:
            return count
    return count


def _workbook_package(path, mode: str, max_bytes: int, max_unpacked_bytes: int,
                      max_cells: int):
    """The checked package: its bytes and its member names. Raises OfficeFileUnreadable
    for anything over a cap or not a zip, before any XML of it is parsed."""
    package = _package_bytes(path, max_bytes)
    data = package.getvalue()
    if data[:len(_OLE2_SIGNATURE)] == _OLE2_SIGNATURE:
        raise OfficeFileUnreadable(
            "an Excel 97-2003 file (.xls), which cannot be opened here; save it as .xlsx")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except MemoryError:
        raise
    except Exception as e:
        raise OfficeFileUnreadable("not a valid Excel file") from e
    with zf:
        _check_unpacked(zf, max_unpacked_bytes)
        if mode != "stream":
            try:
                cells = _count_cells(zf, max_cells)
            except MemoryError:
                raise
            except Exception as e:
                # A damaged or encrypted member: openpyxl would fail on it as well.
                raise OfficeFileUnreadable("not a valid Excel file") from e
            if cells > max_cells:
                raise OfficeFileUnreadable(f"too large to open here (over {max_cells:,} cells)")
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
