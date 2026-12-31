# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What VAF makes of a Word or PowerPoint file from outside: its text for a model, the HTML of
the slide editor and the upload preview, the Word editor's native model, that model's edits saved
back into the document, and what saving a deck from the editor would lose. The one place that
opens such a file.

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

A Word model carries the opened file itself (``source``, base64) beside it. `save_word` gets
that file back with the edited model, opens it in a worker of its own and changes the edited
places (vaf/core/docx_export.py), so what the editor does not show stays. The server so keeps
no state between opening and saving, and never parses a byte of either.

python-docx searches the document's whole style list again for every paragraph and run that
asks for its style. The documents opened here are only read, so each style is looked up once
(`_open_word`): a table of 10,000 rows of 8 cells becomes a model in 12 s, well inside the
default limit of 60 s.

Public: `document_text` (``vaf.document_text``). NAMED BOUNDARIES:

- HTML, model, the save and the loss report stay internal. Each has one consumer, VAF's own editor and its
  upload preview; the text had two copies in the tree and is what an agent's tool needs.
- The upload preview's own check (`web_server._preview_refusal`) runs `checked_office_bytes`
  in the server: one pass over the parts, 0.35 s for 212 MB, that holds the file and no more.
- Saving a deck from the slide editor builds a new file from the request in the server process
  and opens none.
- A finished result is held in the calling process until it was sent, a model at most 484 MB
  (its pictures, and the file it was made of), and that memory is not part of the admission.
- One person may hold every running slot, as with workbooks (vaf/core/fair_queue.py).

Imports at module level are the standard library; the worker process imports this module.
"""
from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import html
import io
import json
import os
from dataclasses import dataclass
from typing import Optional

__all__ = ["Converted", "DocumentText", "PPTX_MAX_SLIDES", "convert", "document_text", "save_word"]

# The kinds of document a worker is started for: what a refusal calls one, and its library.
KINDS = {"word": ("Word", "docx"), "powerpoint": ("PowerPoint", "pptx")}
_TEXT_KINDS = {"docx": "word", "pptx": "powerpoint"}
# The most bytes of each result. The text of 2,000 pages is 3.7 MB. A model carries its
# pictures in base64: 256 MB of them, the most a package may unpack to, are 341 MB. The file it
# was made of, at most 100 MB, is 134 MB more.
RESULT_LIMITS = {"text": 32 * 1024 * 1024, "html": 32 * 1024 * 1024,
                 "model": 484 * 1024 * 1024}
# What saving from the editor can lose, by kind: of a document the save itself says what was
# lost with what the person deleted, a deck is judged before. ``unreadable`` stands alone and
# means the deck could not be judged, which counts as a loss.
LOSS_CODES = {"word": ("comments", "content_left_out", "tracked_changes", "unsupported_block"),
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
    (PowerPoint only) what saving it from the editor would lose. Blocking: it waits its turn in the queue under
    ``queue_key``, the person it is for.

    Raises ImportError without the library, OSError when the file cannot be read,
    `OfficeFileUnreadable` for a file that is over a limit or not of its kind, `QueueBusy`
    when no turn came in time and `ReaderUnavailable` when no worker can start: the last two
    say nothing about the file."""
    if kind not in KINDS or not (want is None or want in RESULT_LIMITS) or (
            want == "model" and kind != "word") or (losses and kind == "word"):
        raise ValueError(f"cannot convert {kind!r} to {want!r}")
    import_library(kind)
    from vaf.core import workbook_pool
    from vaf.core.office_package import OFFICE_OPEN_MAX_BYTES, _is_open_file, _PackageFile
    request = {"want": want, "losses": bool(losses), "title": title, "path": model_path}
    # Resolved first: a link to a document opens as it always did, and what it leads to must
    # be a regular file.
    source = path if _is_open_file(path) else os.path.realpath(path)
    with _PackageFile(source, OFFICE_OPEN_MAX_BYTES) as package:
        if workbook_pool.isolated():
            with _document_queue():
                fields, data = workbook_pool.convert_package(package.data, kind, request,
                                                             queue_key=queue_key)
        else:
            fields, pieces = _convert_local([package.data()], kind, request)
            data = b"".join(pieces)
    return Converted(data, fields["paragraphs"], fields["tables"], fields["slides"],
                     tuple(fields["losses"]))


@contextlib.contextmanager
def _document_queue():
    """The queue is named after workbooks; whoever reads its refusal here asked for a document."""
    from vaf.core.fair_queue import QueueBusy
    try:
        yield
    except QueueBusy as busy:
        raise QueueBusy("document", busy.reason, position=busy.position, waited_s=busy.waited_s,
                        eta_s=busy.eta_s, own_share=busy.own_share) from None


def save_word(source: bytes, model: bytes, *, queue_key=None) -> tuple:
    """The Word document ``source``, changed where ``model`` differs from it: (the document's
    bytes, a tuple of loss codes). ``model`` is the JSON of the model that `convert` made of
    those same bytes, as edited. Without a difference the bytes are ``source``. The codes name
    what was deleted with a paragraph, table or cell and was not shown in the editor
    (`LOSS_CODES`): with any, the document must not replace the one it was made from. An empty
    ``source`` is a document that has no file yet: it is written from ``model`` alone. Blocking
    and raising as `convert` does; the calling process parses neither, and a small model of a
    huge table costs the worker its time and memory, not this process."""
    import_library("word")
    from vaf.core import workbook_pool
    from vaf.core.office_package import OFFICE_OPEN_MAX_BYTES, OfficeFileUnreadable
    if len(source) > OFFICE_OPEN_MAX_BYTES or len(model) > RESULT_LIMITS["model"]:
        raise OfficeFileUnreadable("too large to save here", "too_large")
    if workbook_pool.isolated():
        with _document_queue():
            losses, data = workbook_pool.patch_package(source, model, queue_key=queue_key)
    else:
        losses, data = _save_word_local([source], [model])
    return data or source, tuple(losses)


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
    fields = {"paragraphs": 0, "tables": 0, "slides": 0, "losses": []}
    with _readable(kind, "read"):
        convert_one = _convert_word if kind == "word" else _convert_powerpoint
        pieces = convert_one(held, request, fields, in_worker)
    fields["size"] = sum(map(len, pieces))
    return fields, pieces


def _save_word_local(held: list, models: list) -> tuple:
    """`save_word` itself, on the document in ``held`` and the model in ``models``, both taken
    out so that they are freed early: (the loss codes, the saved bytes, empty when nothing
    differs)."""
    from vaf.core.docx_export import patch_native_docx, render_native_docx
    from vaf.core.docx_native_model import NativeDocxDocument
    from vaf.core.office_package import checked_office_bytes
    with _readable("word", "saved"):
        # The model comes from outside: whatever is wrong with it is a refusal too.
        draft = NativeDocxDocument.from_dict(json.loads(models.pop()))
        source = held.pop()
        if source:
            doc = _open_word(io.BytesIO(source))
            del source
            lost = patch_native_docx(doc, draft)
            if lost is None:
                return [], b""
            saved = io.BytesIO()
            doc.save(saved)
            del doc
        else:
            lost, saved = (), io.BytesIO(render_native_docx(draft))
        del draft
        # A file the checks of opening refuse, by what it unpacks to for one, would be lost to
        # the editor: the person keeps the draft instead.
        return sorted(lost), checked_office_bytes(saved, "Word").getvalue()


@contextlib.contextmanager
def _readable(kind: str, done: str):
    """Every failure of what runs inside is about the file: `OfficeFileUnreadable`, memory
    excepted. ``done`` is what could not be done with it."""
    from vaf.core.office_package import OfficeFileUnreadable
    from vaf.core.workbook_worker import out_of_memory
    try:
        yield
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
                                   f"{done} here", "invalid") from e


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
    want, package = request["want"], held.pop()
    doc = _open_word(io.BytesIO(package))
    if want == "text":
        fields["paragraphs"], fields["tables"] = len(doc.paragraphs), len(doc.tables)
        return _word_text(doc)
    if want == "html":
        return _word_html(doc)
    if want != "model":
        return []
    from vaf.core.docx_import import _native_model
    model = _native_model(doc, request["title"], request["path"])
    # The pictures are in the model by now, and with them again in the document it would take
    # twice the memory to write it out.
    del doc
    if in_worker:
        import gc
        gc.collect()
    model.source_revision = hashlib.sha256(package).hexdigest()
    pieces = _Pieces("model")
    _encode(pieces, model, ("sections", "blocks", "rows"), package)
    return pieces


def _cell_text(element) -> str:
    return "\n".join(paragraph.text for paragraph in element.p_lst).strip()


def _word_text(doc) -> list:
    from vaf.core.docx_import import table_grid
    lines = _Lines("text")
    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            lines.add(text)
    if doc.tables:
        lines.add("\n--- Tables ---")
        for number, table in enumerate(doc.tables[:5], 1):
            lines.add(f"\nTable {number}:")
            for _, before, row in table_grid(table._tbl)[:10]:
                cells, characters = [""] * before, 0
                for cell in row:
                    # A merged cell shows its text once, in its first place.
                    text = "" if cell.merged else _cell_text(cell.element)
                    cells.extend([text, *[""] * (cell.span - 1)])
                    characters += len(text)
                    lines.room(characters)
                row_text = " | ".join(cells)
                if row_text:
                    lines.add(row_text)
    return lines


# The most rows HTML lets a cell cover.
_ROWSPAN_MAX = 65_534


def _word_html(doc) -> list:
    from vaf.core.docx_import import shown_cells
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
        for before, row in shown_cells(table._tbl):
            parts.add("<tr>" + "<td></td>" * before)
            for cell in row:
                spans = "" if cell.columns == cell.rows == 1 else (
                    f' colspan="{cell.columns}" rowspan="{min(cell.rows, _ROWSPAN_MAX)}"')
                parts.add(f"<td{spans}>{html.escape(_cell_text(cell.element))}</td>")
            parts.add("</tr>")
        parts.add("</table>")
    return parts or [b"<p></p>"]


# A multiple of three, so that the pieces of base64 are one.
_ENCODED_AT_ONCE = 3 * 1024 * 1024


def _encode(pieces: _Pieces, node, lists: tuple, source: bytes = b"") -> None:
    """A model as the JSON its `to_dict` gives, in the separators of the web framework's own
    JSON answers. The lists named in ``lists``, one inside the other, are written an entry at a
    time and each entry is let go once it is written, so the model and its JSON are never both
    in memory whole. ``source`` is the file the model was made of, which goes into its field of
    that name."""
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
        if key == "source" and source:
            pieces.add('"')
            whole = memoryview(source)
            for start in range(0, len(whole), _ENCODED_AT_ONCE):
                pieces.add(base64.b64encode(whole[start:start + _ENCODED_AT_ONCE]).decode("ascii"))
            pieces.add('"')
            continue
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
