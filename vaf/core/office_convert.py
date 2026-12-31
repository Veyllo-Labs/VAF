# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What VAF makes of a Word or PowerPoint file from outside: its text for a model, the HTML of
the slide editor and the upload preview, the Word editor's native model, and what saving it
from the editor would lose. The one place that opens such a file.

The checks in vaf/core/office_package.py bound what a package holds, not what a conversion
makes of it. So `convert` runs the whole conversion, the checks included, in an isolated worker
process with a memory and a time limit (vaf/core/workbook_pool.py, which describes the
process, its limits and the queue Word and PowerPoint share with Excel). A file over a limit
ends its worker and is refused; the calling process parses nothing of it.

In the calling process: the library's ``ImportError``, opening the file and its size
(`office_package._PackageFile`: a missing file, a pipe and a file over the limit are answered
before the queue), the admission, then reading the bytes. In the worker (`_convert_local`):
the package checks, one open, and from it both the result and the loss codes. The path never
goes there as something to open; a model names the title and path it is given as text.

python-docx searches the document's whole style list again for every paragraph and run that
asks for its style. The documents opened here are only read, so each style is looked up once
(`_open_word`): a table of 10,000 rows of 8 cells becomes a model in 12 s, well inside the
default limit of 60 s.

Public: `document_text` (``vaf.document_text``). NAMED BOUNDARIES:

- HTML, model and loss report stay internal. Each has one consumer, VAF's own editor and its
  upload preview; the text had two copies in the tree and is what an agent's tool needs.
- The upload preview's own check (`web_server._preview_refusal`) runs `checked_office_bytes`
  in the server: one pass over the parts, 0.35 s for 212 MB, that holds the file and no more.
- Saving from the editor builds a new file from the request and opens none.
- A finished result is held in the calling process until it was sent, a model at most 350 MB,
  and that memory is not part of the admission.
- One person may hold every running slot, as with workbooks (vaf/core/fair_queue.py).

Imports at module level are the standard library; the worker process imports this module.
"""
from __future__ import annotations

import functools
import html
import io
import json
import os
from dataclasses import dataclass
from typing import Optional

__all__ = ["Converted", "DocumentText", "PPTX_MAX_SLIDES", "convert", "document_text"]

# The kinds of document a worker is started for: what a refusal calls one, and its library.
KINDS = {"word": ("Word", "docx"), "powerpoint": ("PowerPoint", "pptx")}
_TEXT_KINDS = {"docx": "word", "pptx": "powerpoint"}
# The most bytes of each result. The text of 2,000 pages is 3.7 MB. A model carries its
# pictures in base64: 256 MB of them, the most a package may unpack to, are 341 MB.
RESULT_LIMITS = {"text": 32 * 1024 * 1024, "html": 32 * 1024 * 1024,
                 "model": 350 * 1024 * 1024}
# What saving from the editor can lose, by kind; ``unreadable`` stands alone and means the
# file could not be judged, which counts as a loss.
LOSS_CODES = {"word": ("comments", "content_left_out", "first_or_even_headers",
                       "image_data_missing", "table_layout", "tracked_changes",
                       "unsupported_block"),
              "powerpoint": ("layout", "non_text_shapes", "too_large")}
UNREADABLE = "unreadable"
# What the editor shows of a deck, and therefore all it can write back: the loss report counts
# a deck beyond it as lost.
PPTX_MAX_SLIDES = 50


@dataclass(frozen=True)
class Converted:
    """What `convert` gives: the result as UTF-8 bytes (empty when none was wanted), a
    document's counts when its text was wanted, and the loss codes, sorted."""
    data: bytes = b""
    paragraphs: int = 0
    tables: int = 0
    slides: int = 0
    losses: tuple = ()


@dataclass(frozen=True)
class DocumentText:
    """The text of a Word or PowerPoint file (`document_text`). ``kind`` is ``"docx"`` or
    ``"pptx"``. A Word file has ``paragraphs`` and ``tables`` and 0 ``slides``, a deck the
    reverse; they count the whole file, also what ``text`` leaves out."""
    kind: str
    text: str
    paragraphs: int = 0
    tables: int = 0
    slides: int = 0


def import_library(kind: str):
    """The library that reads ``kind``, or its ``ImportError``."""
    import importlib
    return importlib.import_module(KINDS[kind][1])


# ---- in the calling process --------------------------------------------------------------

def convert(path, kind: str, *, want: Optional[str], losses: bool = False, title: str = "",
            model_path: str = "", queue_key=None) -> Converted:
    """The Word or PowerPoint file at ``path`` (or an open binary file: seekable, read from
    its start, left open) as ``want``: ``"text"``, ``"html"``, ``"model"`` (Word only: the
    editor's model as JSON, under ``title`` and ``model_path``) or None, and with ``losses``
    what saving it from the editor would lose. Blocking: it waits its turn in the queue under
    ``queue_key``, the person it is for.

    Raises ImportError without the library, OSError when the file cannot be read,
    `OfficeFileUnreadable` for a file that is over a limit or not of its kind, `QueueBusy`
    when no turn came in time and `ReaderUnavailable` when no worker can start: the last two
    say nothing about the file."""
    if kind not in KINDS or not (want is None or want in RESULT_LIMITS) or (
            want == "model" and kind != "word"):
        raise ValueError(f"cannot convert {kind!r} to {want!r}")
    import_library(kind)
    from vaf.core import workbook_pool
    from vaf.core.fair_queue import QueueBusy
    from vaf.core.office_package import OFFICE_OPEN_MAX_BYTES, _is_open_file, _PackageFile
    request = {"want": want, "losses": bool(losses), "title": title, "path": model_path}
    # Resolved first: a link to a document opens as it always did, and what it leads to must
    # be a regular file.
    source = path if _is_open_file(path) else os.path.realpath(path)
    with _PackageFile(source, OFFICE_OPEN_MAX_BYTES) as package:
        if workbook_pool.isolated():
            try:
                fields, data = workbook_pool.convert_package(package.data, kind, request,
                                                             queue_key=queue_key)
            except QueueBusy as busy:
                # The queue is named after workbooks; whoever reads this asked for a document.
                raise QueueBusy("document", busy.reason, position=busy.position,
                                waited_s=busy.waited_s, eta_s=busy.eta_s,
                                own_share=busy.own_share) from None
        else:
            fields, pieces = _convert_local([package.data()], kind, request)
            data = b"".join(pieces)
    return Converted(data, fields["paragraphs"], fields["tables"], fields["slides"],
                     tuple(fields["losses"]))


def document_text(path, *, kind: Optional[str] = None, queue_key=None) -> DocumentText:
    """The text of a Word (.docx) or PowerPoint (.pptx) file for a model to read, extracted in
    an isolated worker process with a memory and a time limit. Word: every paragraph, then the
    first five tables with ten rows each. PowerPoint: the number of slides, then the text of
    the first 20. ``path`` may be an open binary file: seekable, read from its start, left
    open; ``kind`` (``"docx"`` or ``"pptx"``) must then say what it is, and otherwise comes
    from the name. ``queue_key`` is the person the read waits for in the queue.

    Raises ValueError for another kind, ImportError without python-docx or python-pptx
    (``vaf[docs]``), `vaf.OfficeFileUnreadable` for a file over a limit or not of its kind,
    `vaf.QueueBusy` when no turn came in time, `vaf.ReaderUnavailable` when no worker can
    start here, and the OSError of reading the file (answer it with `vaf.describe_error`)."""
    if kind is None and not hasattr(path, "read"):
        kind = os.path.splitext(os.fspath(path))[1].lower().lstrip(".")
    if kind not in _TEXT_KINDS:
        raise ValueError("kind must be 'docx' or 'pptx' (an open file has no name to tell it "
                         "from)")
    try:
        import_library(_TEXT_KINDS[kind])
    except ImportError as e:
        name = KINDS[_TEXT_KINDS[kind]][0]
        raise ImportError(f'{name} support is not installed: pip install "vaf[docs]" '
                          f"(python-{kind})") from e
    done = convert(path, _TEXT_KINDS[kind], want="text", queue_key=queue_key)
    return DocumentText(kind, done.data.decode("utf-8"), done.paragraphs, done.tables,
                        done.slides)


# ---- in the worker -----------------------------------------------------------------------

def _convert_local(held: list, kind: str, request: dict, *, in_worker: bool = False) -> tuple:
    """The conversion itself, on the package bytes in ``held``, which are taken out of it so
    that they are freed once the library has read them: (the fields of `Converted` and the
    result's ``size``, the result as a list of bytes). `convert_package` runs it in the
    worker; with ``workbook_workers`` 0 it runs in the calling process, where the package
    checks are the only bound."""
    from vaf.core.office_package import OfficeFileUnreadable
    from vaf.core.workbook_worker import out_of_memory
    fields = {"paragraphs": 0, "tables": 0, "slides": 0, "losses": []}
    try:
        convert_one = _convert_word if kind == "word" else _convert_powerpoint
        pieces = convert_one(held, request, fields, in_worker)
    except (MemoryError, ImportError, OfficeFileUnreadable):
        raise
    except RecursionError as e:
        raise OfficeFileUnreadable("too large to open here (its structure is too deep)",
                                   "too_large") from e
    except Exception as e:
        if out_of_memory(e):
            raise
        # The library opened it, so it is a document of its kind.
        raise OfficeFileUnreadable(f"a {KINDS[kind][0]} file with something in it that cannot be "
                                   "read here", "invalid") from e
    fields["size"] = sum(map(len, pieces))
    return fields, pieces


class _Pieces(list):
    """A result collected as UTF-8 pieces and refused as soon as it is over its limit, not
    once it is whole."""

    def __init__(self, want: str):
        super().__init__()
        self._name, self._limit = want if want == "model" else "text", RESULT_LIMITS[want]
        self._size = 0

    def add(self, text: str) -> None:
        piece = text.encode("utf-8")
        self._size += len(piece)
        self.room(0)
        self.append(piece)

    def room(self, more: int) -> None:
        """Refuse when ``more`` characters would not fit."""
        if self._size + more > self._limit:
            from vaf.core.office_package import OfficeFileUnreadable
            raise OfficeFileUnreadable(
                f"too large to open here (its {self._name} is over {self._limit >> 20} MB)",
                "too_large")


class _Lines(_Pieces):
    """The same for a text: what is added is one line."""

    def add(self, text: str) -> None:
        super().add("\n" + text if self else text)


def _open_word(source: io.BytesIO):
    from vaf.core.office_package import open_word
    doc = open_word(source)
    # The headers and footers ask the same part. Both arguments are the key: of an id that
    # names a style of another type, the default of the type asked for is the answer.
    part = doc.part
    part.get_style = functools.cache(part.get_style)
    return doc


def _convert_word(held: list, request: dict, fields: dict, in_worker: bool) -> list:
    from vaf.core.workbook_worker import out_of_memory
    want, judge = request["want"], request["losses"]
    source = io.BytesIO(held.pop())
    doc = _open_word(source)
    lost: set = set()
    if judge:
        try:
            lost = _package_losses(source, doc)
        except Exception as e:
            if out_of_memory(e):
                raise
            lost = {UNREADABLE}
    # From here on only the document is needed, not the package it was read from.
    del source
    pieces: list = []
    if want == "text":
        fields["paragraphs"], fields["tables"] = len(doc.paragraphs), len(doc.tables)
        pieces = _word_text(doc)
    elif want == "html":
        pieces = _word_html(doc)
    if want == "model" or judge:
        from vaf.core.docx_import import _native_model
        try:
            model = _native_model(doc, request["title"], request["path"])
        except Exception as e:
            if want == "model" or out_of_memory(e):
                raise
            lost = {UNREADABLE}
        else:
            lost.update(warning.code for warning in model.warnings)
        if want == "model":
            # The pictures are in the model by now, and with them again in the document it
            # would take twice the memory to write it out.
            del doc
            if in_worker:
                import gc
                gc.collect()
            pieces = _Pieces("model")
            _encode(pieces, model, ("sections", "blocks", "rows"))
    if judge:
        fields["losses"] = [UNREADABLE] if UNREADABLE in lost else sorted(lost)
    return pieces


# Text inserted, deleted, or moved from one place to another while changes were tracked.
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_EMBED = _REL_ID[:-2] + "embed"
_TRACKED = tuple(_W + name for name in ("ins", "del", "moveFrom", "moveTo"))


def _package_losses(source: io.BytesIO, doc) -> set:
    """What a Word file holds that the editor's model has no place for at all."""
    import zipfile
    lost = set()
    with zipfile.ZipFile(source) as package:
        if "word/comments.xml" in package.namelist():
            lost.add("comments")
    # Asked of the parsed document: which prefix the file gives the namespace does not matter.
    # A header or footer no section uses counts too: the save then goes to a copy, the safe side.
    from docx.parts.hdrftr import FooterPart, HeaderPart
    texts = [doc.part.element] + [part.element for part in doc.part.package.iter_parts()
                                  if isinstance(part, (HeaderPart, FooterPart))]
    if any(next(element.iter(*_TRACKED), None) is not None for element in texts):
        lost.add("tracked_changes")
    if _content_left_out(doc):
        lost.add("content_left_out")
    if _table_layout_lost(doc.part.element.body):
        lost.add("table_layout")
    if _own_first_or_even_headers(doc):
        lost.add("first_or_even_headers")
    return lost


# What a run may hold and still show nothing. Text is asked for its characters.
_BLANK_IN_RUN = frozenset(_W + name for name in (
    "rPr", "tab", "ptab", "br", "cr", "lastRenderedPageBreak", "softHyphen",
    "commentReference", "annotationRef"))
_MATH_TEXT = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"


def _shows_something(element) -> bool:
    """Whether a part of a document holds more than empty paragraphs. A field counts without
    a stored text too: Word works it out."""
    if next(element.iter(_W + "tbl", _W + "fldSimple", _MATH_TEXT), None) is not None:
        return True
    return any((child.text or "").strip() if child.tag == _W + "t"
               else child.tag not in _BLANK_IN_RUN
               for run in element.iter(_W + "r") for child in run.iterchildren("*"))


def _content_left_out(doc) -> bool:
    """Whether the text, a table cell, or an ordinary header or footer shows something the
    editor's model does not take over. This follows what ``docx_import`` reads: the runs that
    stand directly in a paragraph, their text, and in the text itself their pictures. All else
    that shows something is left out, whatever it is: a link, a field, a text box, a footnote
    mark, a table in a header. Tracked changes and unsupported blocks have codes of their own."""
    parts = doc.part.related_parts
    body = doc.part.element.body
    if any(_block_left_out(block, parts) for block in body.iterchildren(_W + "p", _W + "tbl")):
        return True
    ordinary = {reference.get(_REL_ID) for section in doc.sections
                for reference in section._sectPr.iterchildren(_W + "headerReference",
                                                              _W + "footerReference")
                if reference.get(_W + "type") not in ("first", "even")}
    return any(_shows_something(block) if block.tag != _W + "p" else _block_left_out(block)
               for rel_id in ordinary if rel_id in parts
               for block in parts[rel_id].element.iterchildren("*"))


def _table_layout_lost(body) -> bool:
    """Whether a table is more than the plain grid of the editor's model. The model reads a
    merged cell once for each place it covers, so after an edit the old text stands beside the
    new one, and a row that starts further right moves to the left, under other headings. A row
    that ends early, or is longer than the grid, keeps its text in its place."""
    for props in body.iter(_W + "tcPr"):
        # Not the former properties inside a tracked change.
        if props.getparent().tag == _W + "tc" and (
                props.getparent().grid_span > 1
                or next(props.iterchildren(_W + "vMerge", _W + "hMerge"), None) is not None):
            return True
    return any(before.get(_W + "val") != "0" for before in body.iter(_W + "gridBefore"))


def _block_left_out(block, pictures=None) -> bool:
    """The same for one paragraph or table. ``pictures`` are the parts a picture can be read
    from, where the model takes pictures at all."""
    if block.tag == _W + "p":
        for child in block.iterchildren("*"):
            if child.tag == _W + "r":
                if any(_run_child_left_out(piece, pictures) for piece in child.iterchildren("*")):
                    return True
            elif child.tag != _W + "pPr" and child.tag not in _TRACKED and _shows_something(child):
                return True
        return False
    for row in block.iterchildren("*"):
        if row.tag != _W + "tr":
            if _shows_something(row):
                return True
            continue
        for cell in row.iterchildren("*"):
            # A cell that continues the one above is read as that one, one of no width not at all.
            taken = cell.tag == _W + "tc" and cell.vMerge != "continue" and cell.grid_span > 0
            for piece in cell.iterchildren("*"):
                if (_block_left_out(piece) if taken and piece.tag == _W + "p"
                        else _shows_something(piece)):
                    return True
    return False


def _run_child_left_out(piece, pictures) -> bool:
    if piece.tag == _W + "t":
        return len(piece) > 0  # read up to the first thing inside it, an XML comment too
    if piece.tag in _BLANK_IN_RUN or piece.tag == _W + "noBreakHyphen":
        return False
    if not pictures or piece.tag != _W + "drawing" or _shows_something(piece):
        return True
    # A drawing without a picture is a shape or a chart.
    embedded = [blip.get(_EMBED) for blip in piece.iter(_BLIP)]
    return not embedded or any(rel_id not in pictures for rel_id in embedded)


def _own_first_or_even_headers(doc) -> bool:
    """Whether a page of this document has a header or footer that is not the ordinary one. The
    editor's model holds one header and one footer per section, so its save drops those of the
    first page and of even pages, and those pages then show the ordinary one: that is a loss
    also where the page's own is empty (a cover page without the letterhead). Read from the
    section properties themselves: asking python-docx for a header adds a missing one."""
    parts = doc.part.related_parts
    shows = functools.cache(lambda rel_id: rel_id in parts and _shows_something(parts[rel_id].element))
    even_pages = doc.settings.odd_and_even_pages_header_footer
    ordinary = {}  # per kind, by reference: a section without one of its own continues the last
    for section in doc.sections:
        own_first = section.different_first_page_header_footer
        for kind in ("headerReference", "footerReference"):
            for reference in section._sectPr.iterchildren(_W + kind):
                rel_id = reference.get(_REL_ID)
                if reference.get(_W + "type") in ("first", "even"):
                    if shows(rel_id):
                        return True
                else:
                    ordinary[kind] = rel_id
            if (own_first or even_pages) and shows(ordinary.get(kind)):
                return True
    return False


def _word_text(doc) -> list:
    lines = _Lines("text")
    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            lines.add(text)
    if doc.tables:
        lines.add("\n--- Tables ---")
        for number, table in enumerate(doc.tables[:5], 1):
            lines.add(f"\nTable {number}:")
            for row in table.rows[:10]:
                cells, characters = [], 0
                for cell in row.cells:
                    cells.append(cell.text.strip())
                    characters += len(cells[-1])
                    lines.room(characters)
                row_text = " | ".join(cells)
                if row_text:
                    lines.add(row_text)
    return lines


def _word_html(doc) -> list:
    parts = _Pieces("html")
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style_name = (para.style.name or "").lower()
        if "heading 1" in style_name or para.style.name == "Title":
            tag = "h1"
        elif "heading 2" in style_name:
            tag = "h2"
        elif "heading 3" in style_name:
            tag = "h3"
        else:
            tag = "p"
        parts.add(f"<{tag}>{html.escape(text)}</{tag}>")
    for table in doc.tables:
        parts.add("<table border=\"1\" cellpadding=\"4\" cellspacing=\"0\">")
        for row in table.rows:
            parts.add("<tr>")
            for cell in row.cells:
                parts.add(f"<td>{html.escape(cell.text.strip())}</td>")
            parts.add("</tr>")
        parts.add("</table>")
    return parts or [b"<p></p>"]


def _encode(pieces: _Pieces, node, lists: tuple) -> None:
    """A model as the JSON its `to_dict` gives, in the separators of the web framework's own
    JSON answers. The lists named in ``lists``, one inside the other, are written an entry at a
    time and each entry is let go once it is written, so the model and its JSON are never both
    in memory whole."""
    from vaf.core.docx_native_model import dataclass_to_dict
    dumps = functools.partial(json.dumps, ensure_ascii=False, allow_nan=False,
                              separators=(",", ":"))
    if not lists or not hasattr(node, lists[0]):
        pieces.add(dumps(dataclass_to_dict(node)))
        return
    entries = getattr(node, lists[0])
    setattr(node, lists[0], [])
    lead = "{"
    for key, value in dataclass_to_dict(node).items():
        pieces.add(f"{lead}{dumps(key)}:")
        lead = ","
        if key != lists[0]:
            pieces.add(dumps(value))
            continue
        pieces.add("[")
        entries.reverse()
        while entries:
            _encode(pieces, entries.pop(), lists[1:])
            if entries:
                pieces.add(",")
        pieces.add("]")
    pieces.add("}")


def _convert_powerpoint(held: list, request: dict, fields: dict, in_worker: bool) -> list:
    from vaf.core.office_package import open_powerpoint
    from vaf.core.workbook_worker import out_of_memory
    want = request["want"]
    deck = open_powerpoint(io.BytesIO(held.pop()))
    pieces: list = []
    if want == "text":
        fields["slides"] = len(deck.slides)
        pieces = _powerpoint_text(deck)
    elif want == "html":
        pieces = _powerpoint_html(deck)
    if request["losses"]:
        try:
            fields["losses"] = sorted(_powerpoint_losses(deck))
        except Exception as e:
            if out_of_memory(e):
                raise
            fields["losses"] = [UNREADABLE]
    return pieces


def _powerpoint_text(deck) -> list:
    lines = _Lines("text")
    lines.add(f"**Slides:** {len(deck.slides)}\n")
    for number, slide in enumerate(list(deck.slides)[:20], 1):
        lines.add(f"\n--- Slide {number} ---")
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                lines.add(shape.text)
    if len(deck.slides) > 20:
        lines.add(f"\n... ({len(deck.slides) - 20} more slides not shown)")
    return lines


def _powerpoint_html(deck) -> list:
    parts = _Pieces("html")
    for number, slide in enumerate(list(deck.slides)[:PPTX_MAX_SLIDES], 1):
        parts.add(f"<h2>Slide {number}</h2>")
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                parts.add(f"<p>{html.escape(shape.text.strip())}</p>")
    return parts or [b"<p></p>"]


def _powerpoint_losses(deck) -> set:
    """The slide editor writes back plain text boxes only."""
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    lost = set()
    slides = list(deck.slides)
    if len(slides) > PPTX_MAX_SLIDES:
        lost.add("too_large")
    for slide in slides:
        shapes = list(slide.shapes)
        if any(shape.shape_type != MSO_SHAPE_TYPE.TEXT_BOX for shape in shapes):
            lost.add("non_text_shapes")
        if len(shapes) > 2 or any(shape.is_placeholder for shape in shapes):
            lost.add("layout")
    return lost
