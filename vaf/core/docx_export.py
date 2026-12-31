# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Writes the Word editor's model into a document.

`patch_native_docx` changes the edited places of the document the model was read from and nothing
else: page numbers, links, merged cells, comments, styles and everything the editor does not show
stay because nobody touches them. What was edited is found by comparing the model that comes back
with one read anew from the same document, by the ids both carry. So the only thing a save can
lose is what a DELETED paragraph, table or cell held and the editor did not show: that is what the
returned loss codes name (`office_convert.LOSS_CODES`), and the caller then keeps the original.

`render_native_docx` writes a model that has no document yet into a new one.

NAMED BOUNDARIES: a block that another interface puts between a paragraph and the picture or page
break of the same paragraph stands behind them afterwards. A table whose rows or cells changed is
written anew from the model, and counts as a loss. A picture's size and place are not changed.
How something shown is formatted (a picture's crop or the link on it) goes with it unnamed."""
from __future__ import annotations

import base64
import binascii
import difflib
import re
from copy import deepcopy
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION_START
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.oxml import OxmlElement
from docx.oxml.table import CT_Tbl
from docx.parts.numbering import NumberingPart
from docx.shared import Inches, Length, Pt, RGBColor
from docx.styles.style import StyleFactory
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from vaf.core.docx_import import (
    ParagraphPlace,
    PicturePlace,
    TablePlace,
    W,
    _native_model,
    on_its_side,
    page_breaks,
    picture_description,
    picture_frame,
    picture_unit,
    run_elements,
    table_grid,
    value_or,
)
from vaf.core.docx_native_model import (
    DocxImage,
    DocxPageBreak,
    DocxParagraph,
    DocxSectionProperties,
    DocxTable,
    DocxUnsupportedBlock,
    NativeDocxDocument,
)

_ALIGNMENT_MAP = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}

_SECTION_START_MAP = {
    "newPage": WD_SECTION_START.NEW_PAGE,
    "continuous": WD_SECTION_START.CONTINUOUS,
    "evenPage": WD_SECTION_START.EVEN_PAGE,
    "oddPage": WD_SECTION_START.ODD_PAGE,
    "newColumn": WD_SECTION_START.NEW_COLUMN,
}


def render_native_docx(document_model: NativeDocxDocument) -> bytes:
    """The .docx bytes for a native model, written nowhere: a caller that must decide WHERE
    and WHETHER to write (the editor's save, under a revision check) gets the bytes first."""
    doc = Document()
    writer = _Writer(doc)
    _apply_title(doc, document_model.title)

    given: dict = {"header": [], "footer": []}
    for section_index, section in enumerate(document_model.sections):
        new_section = doc.sections[0] if not section_index else doc.add_section(
            _SECTION_START_MAP.get(section.properties.start_type, WD_SECTION_START.NEW_PAGE))
        _apply_section_properties(new_section, section.properties)
        for kind in given:
            paragraphs = getattr(section, kind).paragraphs
            if paragraphs != given[kind]:
                writer.new_header_footer(getattr(new_section, kind), paragraphs)
                given[kind] = paragraphs
        last = doc.element.body.sectPr
        for block in section.blocks:
            last.addprevious(writer.new_block(block))

    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def export_native_docx(document_model: NativeDocxDocument, file_path: str | Path) -> Path:
    from vaf.core.secure_store import atomic_write_bytes
    target = Path(file_path).resolve()
    atomic_write_bytes(target, render_native_docx(document_model), keep_mode=True)
    return target


def _apply_title(doc: Document, title: str) -> None:
    if title.strip():
        doc.core_properties.title = title


_PAGE_MEASURES = {"page_width_twips": "page_width", "page_height_twips": "page_height",
                  "margin_top_twips": "top_margin", "margin_right_twips": "right_margin",
                  "margin_bottom_twips": "bottom_margin", "margin_left_twips": "left_margin"}


def _apply_section_properties(section_ref, props: DocxSectionProperties,
                              opened: DocxSectionProperties = DocxSectionProperties()) -> None:
    """Those that differ from ``opened``; without it those that are given."""
    for name, measure in _PAGE_MEASURES.items():
        value = getattr(props, name)
        if value is not None and value != getattr(opened, name):
            setattr(section_ref, measure, _twips_to_emu(value))
    if props.start_type != opened.start_type and props.start_type in _SECTION_START_MAP:
        section_ref.start_type = _SECTION_START_MAP[props.start_type]


def _twips_to_emu(value: int):
    return Inches(value / 1440.0)


# ---- new content -------------------------------------------------------------------------

class _Writer:
    """Makes the elements of new blocks, and the styles they need, in one document."""

    def __init__(self, doc):
        self.doc = doc
        self._styles: dict = {}
        self._template = None
        self._text_width = None

    def new_block(self, block):
        """The element of a new body block, not yet in the document."""
        if isinstance(block, DocxTable):
            return self._new_table(block)
        if isinstance(block, DocxParagraph):
            return self.new_paragraph(block)
        paragraph = Paragraph(OxmlElement("w:p"), self.doc)
        if isinstance(block, DocxImage):
            self._add_picture(paragraph, block)
        elif isinstance(block, DocxPageBreak):
            paragraph.add_run().add_break(WD_BREAK.PAGE)
        elif isinstance(block, DocxUnsupportedBlock):
            paragraph.add_run(f"[Unsupported content: {block.label}]")
        return paragraph._element

    def new_paragraph(self, model: DocxParagraph):
        element = OxmlElement("w:p")
        self.set_properties(element, model, DocxParagraph(id=""))
        for run_model in model.runs:
            if run_model.text:
                run = OxmlElement("w:r")
                element.append(run)
                _set_run_format(Run(run, None), run_model, None)
                change_run_text(run, "", _one_kind_of_break(run_model.text))
        return element

    def new_header_footer(self, container, paragraphs: list) -> None:
        """Give a section a header or footer of its own. Without one it continues the section
        before, whose text python-docx would hand out here."""
        container.is_linked_to_previous = False
        element = container._element
        for paragraph in list(element):
            element.remove(paragraph)
        for paragraph in paragraphs or [DocxParagraph(id="")]:
            element.append(self.new_paragraph(paragraph))

    def _add_picture(self, paragraph: Paragraph, model: DocxImage) -> None:
        if not model.base64_data:
            return
        data = BytesIO(base64.b64decode(model.base64_data))
        width = Inches(model.width_px / 96.0) if model.width_px else None
        shape = paragraph.add_run().add_picture(data, width=width)
        if model.alt_text:
            shape._inline.docPr.set("descr", model.alt_text)

    def _new_table(self, model: DocxTable):
        rows = _grid_of(model)
        columns = max((sum(span for _, span, _ in cells) for cells in rows), default=1) or 1
        if self._text_width is None:
            section = self.doc.sections[-1]
            measures = [value_or(None, lambda: getattr(section, name)) for name in (
                "page_width", "left_margin", "right_margin")]
            self._text_width = Inches(6) if None in measures else max(
                measures[0] - measures[1] - measures[2], Inches(1))
        width = Length(self._text_width)
        table = CT_Tbl.new_tbl(0, columns, width)
        for cells in rows or [[]]:
            row = OxmlElement("w:tr")
            for cell, span, down in [*cells, *([(None, 1, None)] * (
                    min(columns, _MAX_COLUMNS) - sum(span for _, span, _ in cells)))]:
                element = OxmlElement("w:tc")
                element.width = Length(width // columns * span)
                if span > 1:
                    element.grid_span = span
                if down is not None:
                    element.vMerge = down
                # A cell ends with a paragraph.
                for paragraph in (cell and cell.paragraphs) or [DocxParagraph(id="")]:
                    element.append(self.new_paragraph(paragraph))
                row.append(element)
            table.append(row)
        self.set_table_style(table, model.style_name)
        return table

    def set_table_style(self, table, name: str) -> None:
        for wanted in (name, "Table Grid"):
            style = self.style(wanted, WD_STYLE_TYPE.TABLE)
            if style is not None:
                table.tblStyle_val = self._style_id(style)
                return

    # -- formats --

    def set_properties(self, element, model: DocxParagraph, opened: DocxParagraph) -> None:
        """The properties of a paragraph that differ from ``opened``."""
        paragraph = Paragraph(element, self.doc)
        name = None
        if model.list_kind != opened.list_kind:
            if element.pPr is not None and element.pPr.numPr is not None:
                element.pPr.remove(element.pPr.numPr)
            if model.list_kind in ("bullet", "numbered"):
                name = "List Bullet" if model.list_kind == "bullet" else "List Number"
            elif model.style_name != opened.style_name:
                name = model.style_name
            elif re.search("list (bullet|number)", opened.style_name, re.IGNORECASE):
                name = "Normal"
        elif model.style_name != opened.style_name:
            name = model.style_name
        style = None if name is None else self.style(name, WD_STYLE_TYPE.PARAGRAPH)
        if style is not None:
            element.style = self._style_id(style)
        if model.alignment != opened.alignment:
            paragraph.alignment = _ALIGNMENT_MAP.get(
                on_its_side(element, model.alignment), WD_ALIGN_PARAGRAPH.LEFT)
        for flag in ("keep_with_next", "keep_together", "page_break_before"):
            if getattr(model, flag) != getattr(opened, flag):
                setattr(paragraph.paragraph_format, flag, getattr(model, flag))

    def style(self, name: str, kind):
        """The document's style of that name; one it does not have is brought along from
        python-docx's template, None when that has none either."""
        if (name, kind) not in self._styles:
            found = _style_in(self.doc.styles, name, kind)
            self._styles[name, kind] = found or self._bring_style(name, kind)
        return self._styles[name, kind]

    def _style_id(self, style):
        """What a paragraph or table names of a style, None for the document's default."""
        default = value_or(None, lambda: self.doc.styles.default(style.type))
        return None if default == style else style.style_id

    def _bring_style(self, name: str, kind):
        if self._template is None:
            self._template = Document()
        styles = self.doc.styles
        source = _style_in(self._template.styles, name, kind)
        if source is None:
            return None
        element = deepcopy(source._element)
        for reference in list(element.iterchildren(W + "next", W + "link", W + "rsid")):
            element.remove(reference)
        base = source.base_style
        if base is not None:
            base = self.style(base.name, kind)
            element.basedOn_val = None if base is None else base.style_id
        taken = {style.styleId for style in styles._element.style_lst}
        own = element.styleId
        while element.styleId in taken:
            element.styleId += "0"
        element.attrib.pop(W + "default", None)  # what unstyled text looks like stays
        for number in element.iter(W + "numId"):
            number.set(W + "val", str(self._bring_numbering(number.get(W + "val"), own,
                                                            element.styleId)))
        styles._element.append(element)
        return StyleFactory(element)

    def _bring_numbering(self, number: str, own_style: str, style_id: str) -> int:
        """The template's list definition ``number`` under a number that is free here."""
        source = self._template.part.numbering_part._element
        numbering = self._numbering()

        def free(tag: str, key: str) -> int:
            used = [int(value) for e in numbering.iterchildren(W + tag)
                    if (value := e.get(W + key) or "").isdigit()]
            return max(used, default=0) + 1

        wanted = next(e for e in source.iterchildren(W + "num") if e.get(W + "numId") == number)
        abstract_id = wanted.find(W + "abstractNumId").get(W + "val")
        abstract = deepcopy(next(e for e in source.iterchildren(W + "abstractNum")
                                 if e.get(W + "abstractNumId") == abstract_id))
        abstract_id = free("abstractNum", "abstractNumId")
        abstract.set(W + "abstractNumId", str(abstract_id))
        # Word takes two definitions with the same `nsid` for one list.
        for nsid in list(abstract.iterchildren(W + "nsid")):
            abstract.remove(nsid)
        for linked in abstract.iter(W + "pStyle"):
            if linked.get(W + "val") == own_style:
                linked.set(W + "val", style_id)
        definition, wanted = free("num", "numId"), deepcopy(wanted)
        wanted.set(W + "numId", str(definition))
        wanted.find(W + "abstractNumId").set(W + "val", str(abstract_id))
        # All definitions stand before all numbers, and those before what may close the part.
        for element, behind in ((abstract, ("abstractNum", "numPicBullet")),
                                (wanted, ("num", "abstractNum"))):
            last = next((e for tag in behind for e in numbering.iterchildren(
                W + tag, reversed=True)), None)
            if last is None:
                numbering.insert(0, element)
            else:
                last.addnext(element)
        return definition

    def _numbering(self):
        try:
            return self.doc.part.part_related_by(RT.NUMBERING)._element
        except KeyError:
            package = self.doc.part.package
            root = deepcopy(self._template.part.numbering_part._element)
            for child in list(root):
                root.remove(child)
            taken = {str(part.partname) for part in package.iter_parts()}
            name, n = "/word/numbering.xml", 1
            while name in taken:
                n += 1
                name = f"/word/numbering{n}.xml"
            part = NumberingPart(PackURI(name), CT.WML_NUMBERING, root, package)
            self.doc.part.relate_to(part, RT.NUMBERING)
            return root


def _style_in(styles, name: str, kind):
    """The style of that name and type, past those whose own values python-docx does not know."""
    for element in styles._element.style_lst:
        style = value_or(None, lambda: StyleFactory(element))
        if style is not None and value_or(None, lambda: style.name) == name and style.type == kind:
            return style
    return None


def _set_run_format(run: Run, model, opened) -> None:
    """The format of a run that differs from ``opened``, or what a new run names of it."""
    def changed(name):
        value = getattr(model, name)
        return value if opened is None else value != getattr(opened, name)

    for flag in ("bold", "italic", "underline"):
        if changed(flag):
            setattr(run, flag, getattr(model, flag))
    if changed("font_name"):
        run.font.name = model.font_name or None
        fonts = run._element.rPr.find(W + "rFonts")
        if fonts is not None and model.font_name:
            # A theme's font would stand above the name.
            for theme in ("asciiTheme", "hAnsiTheme"):
                fonts.attrib.pop(W + theme, None)
    if changed("font_size_pt"):
        run.font.size = None if model.font_size_pt is None else Pt(model.font_size_pt)
    if changed("color"):
        cleaned = model.color.replace("#", "")
        if not cleaned:
            run.font.color.rgb = None
        elif re.fullmatch("[0-9A-Fa-f]{6}", cleaned):
            run.font.color.rgb = RGBColor.from_string(cleaned.upper())


# A table of Word has at most this many columns.
_MAX_COLUMNS = 63


def _grid_of(model: DocxTable) -> list:
    """The rows of a table model as (cell or None, columns, vertical merge) for each place. A cell
    beyond Word's columns is kept, as one of its own size: only within them is a row filled up
    and a merge written, so a row costs at most that many places more than the model names."""
    rows, hanging = [], {}
    for index, row in enumerate(model.rows):
        out: list = []
        column = 0

        def fill(until=None):
            nonlocal column
            while column in hanging or (until is not None and column < until):
                left, span = hanging.pop(column, (0, 1))
                if left > 1:
                    below[column] = (left - 1, span)
                out.append((None, span, "continue" if left else None))
                column += span

        below: dict = {}
        fill(min(max(row.grid_before, 0), _MAX_COLUMNS))
        for cell in row.cells:
            fill()
            span = max(min(cell.column_span, _MAX_COLUMNS - column), 1)
            down = 1 if column >= _MAX_COLUMNS else min(max(cell.row_span, 1), len(model.rows) - index)
            if down > 1:
                below[column] = (down - 1, span)
            out.append((cell, span, "restart" if down > 1 else None))
            column += span
        for rest in sorted(place for place in hanging if place >= column):
            fill(rest)
            fill()
        rows.append(out)
        hanging = below
    return rows


# ---- the text of a run -------------------------------------------------------------------

_TEXT_IN_RUN = frozenset(W + name for name in ("br", "cr", "noBreakHyphen", "ptab", "t", "tab"))
_FIELD_CHAR, _FIELD_KIND = W + "fldChar", W + "fldCharType"
# Beyond this many comparisons of words a changed text counts as one change.
_MAX_COMPARED = 1_000_000


def _one_kind_of_break(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def change_run_text(run, old: str, new: str) -> None:
    """Make a run element's text ``new``, which is ``old`` now. Only the characters that differ
    are replaced; whatever else the run holds (a footnote mark, a picture, a field character)
    keeps its place between those that stay."""
    start, end = 0, len(old)
    while start < min(end, len(new)) and old[start] == new[start]:
        start += 1
    tail = len(new)
    while end > start and tail > start and old[end - 1] == new[tail - 1]:
        end -= 1
        tail -= 1
    changes = [(start, end, new[start:tail])]
    if end - start > 1 and _mark_between(run, start, end):
        was, now = (re.findall(r"\w+|\W", text) for text in (old[start:end], new[start:tail]))
        if len(was) * len(now) <= _MAX_COMPARED:
            at, starts = start, []
            for word in was:
                starts.append(at)
                at += len(word)
            starts.append(end)
            changes = [(starts[a], starts[b], "".join(now[c:d])) for kind, a, b, c, d in
                       difflib.SequenceMatcher(None, was, now, autojunk=False).get_opcodes()
                       if kind != "equal"]
    for start, end, added in reversed(changes):
        _replace_in_run(run, start, end, added)


def _pieces(run) -> list:
    """The children of a run that carry text, as (element, from, to)."""
    found, at = [], 0
    for child in run.iterchildren("*"):
        if child.tag in _TEXT_IN_RUN and (text := str(child)):
            found.append((child, at, at + len(text)))
            at += len(text)
    return found


def _mark_between(run, start: int, end: int) -> bool:
    inside = [child for child, low, high in _pieces(run) if low < end and high > start]
    return any(after.getnext() is not before
               for after, before in zip(inside, inside[1:]))


def _split_at(run, position: int) -> None:
    for child, low, high in _pieces(run):
        if low < position < high:
            first = OxmlElement("w:t")
            _set_text(first, child.text[:position - low])
            _set_text(child, child.text[position - low:])
            child.addprevious(first)
            return


def _set_text(element, text: str) -> None:
    element.text = text
    if text != text.strip():
        element.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _replace_in_run(run, start: int, end: int, added: str) -> None:
    _split_at(run, start)
    _split_at(run, end)
    before = after = None
    for child, low, high in _pieces(run):
        if high <= start:
            before = child
        elif low >= end:
            after = child
            break
        elif len(child):
            child.text = ""  # an XML comment stands in it, and text the editor does not show
        else:
            run.remove(child)
    if not added:
        return
    new = OxmlElement("w:r")
    new.text = added
    # Between two characters may stand marks: the text goes behind the end of a field, whose
    # result Word works out again, before the beginning of one, and else right behind the
    # character before it.
    place = before.getnext() if before is not None else run[0] if len(run) else None
    ends = begins = None
    while place is not None and place is not after:
        if place.tag == _FIELD_CHAR:
            kind = place.get(_FIELD_KIND)
            if kind == "end":
                ends = place
            elif kind == "begin" and begins is None:
                begins = place
        place = place.getnext()
    pieces = list(new)
    if ends is not None or before is not None:
        anchor = before if ends is None else ends
        for piece in reversed(pieces):
            anchor.addnext(piece)
    elif begins is not None or after is not None:
        for piece in pieces:
            (after if begins is None else begins).addprevious(piece)
    else:
        for index, piece in enumerate(pieces, 0 if run.rPr is None else 1):
            run.insert(index, piece)
    # One text again where it was one before.
    for left, right in ((before, pieces[0]), (pieces[-1], after)):
        if left is not None and right is not None and left.getnext() is right and (
                left.tag == right.tag == W + "t") and not len(left):
            _set_text(right, str(left) + str(right))
            run.remove(left)


# ---- fields ------------------------------------------------------------------------------

class _Field:
    """A field inside one paragraph: the first and last element of it, whether its result has
    begun, and the first and last run of the result that show text."""

    def __init__(self, first, last=None, result=False):
        self.first, self.last, self.result = first, last, result
        self.text: list = []

    def shares_a_run(self) -> bool:
        """Whether nothing can stand right beside it: it goes on in another paragraph, or begins
        or ends in a run that shows other text too."""
        return self.last is None or any(end.tag == W + "r" and end.text
                                        for end in (self.first, self.last))


def _fields(runs: list) -> tuple:
    """(the fields that run ``i`` is a result of, from the outermost in, for each i; all fields) of
    a paragraph's runs."""
    around, found, simple, open_fields = [], [], {}, []
    for index, run in enumerate(runs):
        shows = bool(run.text)
        chars = list(run.iterchildren(_FIELD_CHAR))
        for char in chars:
            kind = char.get(_FIELD_KIND)
            if kind == "begin":
                open_fields.append(_Field(run))
                found.append(open_fields[-1])
            elif open_fields and kind == "separate":
                open_fields[-1].result = True
                if shows:
                    open_fields[-1].text.append(index)
            elif open_fields and kind == "end":
                open_fields[-1].last = run
                open_fields.pop()
        inside = [field for field in open_fields if field.result]
        for holder in reversed(list(run.iterancestors(W + "fldSimple"))):
            if holder not in simple:
                simple[holder] = _Field(holder, holder, True)
                found.append(simple[holder])
            inside.append(simple[holder])
        if shows:
            for field in inside:
                if index not in field.text:
                    field.text.append(index)
        around.append([] if chars else inside)
    return around, found


# ---- what a deleted part held ------------------------------------------------------------

# Every mark Word makes while changes are tracked: of text, of a format, of a cell, and the ends of
# what was moved or put around content.
_TRACKED = tuple(W + name for name in (
    "ins", "del", "moveFrom", "moveTo",
    "rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "tblPrExChange",
    "trPrChange", "tcPrChange", "numberingChange", "cellIns", "cellDel", "cellMerge",
    *(f"{what}Range{end}" for end in ("Start", "End") for what in (
        "moveFrom", "moveTo", "customXmlIns", "customXmlDel", "customXmlMoveFrom", "customXmlMoveTo"))))
# `tblGridChange` is judged by what it holds (`_grid_changed`). Later versions name others, each
# with the person who made it.
_AUTHOR = W + "author"
_COMMENTED = tuple(W + name for name in ("commentReference", "commentRangeStart", "commentRangeEnd"))
_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
# What a run may hold and still show nothing. Text is asked for its characters.
_BLANK_IN_RUN = frozenset(W + name for name in (
    "rPr", "tab", "ptab", "br", "cr", "lastRenderedPageBreak", "softHyphen",
    "commentReference", "annotationRef"))
# What stands beside the text without being content: marks, and how something is set out.
_HARMLESS = frozenset((*_COMMENTED, *_TRACKED[4:], *(W + name for name in (
    "bookmarkStart", "bookmarkEnd", "permStart", "permEnd", "proofErr", "pPr", "rPr", "sdtPr",
    "sdtEndPr", "smartTagPr", "customXmlPr", "tblPr", "tblPrEx", "tblGrid", "trPr", "tcPr"))))
# What is as empty as what it holds.
_HOLDERS = frozenset(W + name for name in (
    "p", "hyperlink", "smartTag", "customXml", "sdt", "sdtContent", "bdo", "dir", "tr", "tc",
    "ins", "del", "moveFrom", "moveTo"))
_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"


def _losses_of(element, pictures=None) -> set:
    """What a paragraph or table held that the editor did not show."""
    lost = set()
    if next(element.iter(*_COMMENTED), None) is not None:
        lost.add("comments")
    if _tracked(element):
        lost.add("tracked_changes")
    if _left_out(element, pictures):
        lost.add("content_left_out")
    return lost


def _grid_changed(change) -> bool:
    """Whether the column widths a `tblGridChange` keeps are others than the table's. It names no
    author, and Google Docs writes one into every table, with the same widths or none."""
    def widths(grid):
        return [column.get(W + "w") for column in grid.iterfind(W + "gridCol")]

    before = [width for grid in change.iterfind(W + "tblGrid") for width in widths(grid)]
    return bool(before) and before != widths(change.getparent())


def _tracked(element) -> bool:
    return next(element.iter(*_TRACKED), None) is not None or any(
        _AUTHOR in e.attrib for e in element.iter("*")) or any(
        map(_grid_changed, element.iter(W + "tblGridChange")))


def _shows_something(element) -> bool:
    """Whether an element the editor does not read is more than a mark or empty paragraphs. An
    element nobody thought of is."""
    waiting = [element]
    while waiting:
        element = waiting.pop()
        if element.tag == W + "r":
            if any((child.text or "").strip() or len(child) if child.tag == W + "t"
                   else child.tag not in _BLANK_IN_RUN for child in element.iterchildren("*")):
                return True
        elif element.tag in _HOLDERS:
            waiting.extend(element.iterchildren("*"))
        elif element.tag not in _HARMLESS:
            return True
    return False


def _left_out(block, pictures=None) -> bool:
    """Whether a paragraph or table shows something the editor does not. Whatever is not read
    counts, so an element nobody thought of is reported. ``pictures`` are the parts a picture can
    be read from, where the editor shows pictures at all."""
    if block.tag == W + "p":
        runs = run_elements(block)
        read = set(runs)
        for run in runs:
            read.update(run.iterancestors())
            if any(_run_child_left_out(piece, pictures) for piece in run.iterchildren("*")):
                return True
        for holder in [block, *(e for e in block.iter(W + "hyperlink", W + "smartTag", W + "sdt",
                                                     W + "sdtContent", W + "fldSimple")
                                if e in read)]:
            for child in holder.iterchildren("*"):
                if child not in read and child.tag not in _TRACKED and _shows_something(child):
                    return True
        # A field is shown by the text stored in it; one that goes on elsewhere stays.
        return any(field.last is not None and not field.text for field in _fields(runs)[1]) or any(
            field not in read for field in block.iter(W + "fldSimple"))
    own = {cell.element for _, _, cells in table_grid(block) for cell in cells if not cell.merged}
    for row in block.iterchildren("*"):
        for cell in row.iterchildren("*") if row.tag == W + "tr" else [row]:
            for piece in cell.iterchildren("*") if cell in own else [cell]:
                if (_left_out(piece) if cell in own and piece.tag == W + "p"
                        else _shows_something(piece)):
                    return True
    return False


def _run_child_left_out(piece, pictures) -> bool:
    if piece.tag == W + "t":
        return len(piece) > 0  # read up to the first thing inside it, an XML comment too
    if piece.tag in _BLANK_IN_RUN or piece.tag in (W + "noBreakHyphen", W + "instrText",
                                                   _FIELD_CHAR):
        return False
    if not pictures or piece.tag != W + "drawing":
        return True
    # A shape, a chart or a picture that is not in the file is not shown.
    drawn = _drawn(piece)
    return not drawn or any(not _is_picture(thing) or not all(
        blip.get(_EMBED) in pictures for blip in thing.iter(_BLIP)) for thing in drawn)


# How a drawing or a group in it is set out.
_SET_OUT = frozenset(("cNvPr", "cNvGrpSpPr", "nvGrpSpPr", "grpSpPr", "bg", "whole", "extLst"))


def _name(element) -> str:
    return element.tag.rpartition("}")[2]


def _is_picture(thing) -> bool:
    return _name(thing) == "pic" and next(thing.iter(_BLIP), None) is not None


def _drawn(drawing) -> list:
    """What a drawing or one of its frames shows: its pictures, shapes, charts and whatever else,
    those in groups too."""
    found, waiting = [], [e for e in drawing.iter("*") if _name(e) == "graphicData"]
    while waiting:
        for thing in waiting.pop().iterchildren("*"):
            if _name(thing) in ("wgp", "grpSp", "wpc"):
                waiting.append(thing)
            elif _name(thing) not in _SET_OUT:
                found.append(thing)
    return found


def _open_field_parts(element):
    """An empty paragraph with the field characters of ``element`` whose partner stands elsewhere,
    None without any: a table of contents begins in one paragraph and ends in another."""
    open_fields, alone = [], set()
    for part in element.iter(_FIELD_CHAR, W + "instrText"):
        kind = part.get(_FIELD_KIND) if part.tag == _FIELD_CHAR else ""
        if kind == "begin":
            open_fields.append([part])
        elif not open_fields:
            if kind:
                alone.add(part)
        else:
            open_fields[-1].append(part)
            if kind == "end":
                open_fields.pop()
    alone.update(part for field in open_fields for part in field)
    if not alone:
        return None
    kept = OxmlElement("w:p")
    for run in list(element.iter(W + "r")):
        parts = [child for child in run.iterchildren("*") if child in alone]
        if parts:
            copy = OxmlElement("w:r")
            copy.extend(deepcopy(part) for part in parts)
            kept.append(copy)
    return kept


# An attribute that names a relation of the part, by its id.
_RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_OLD_RELATION = "{urn:schemas-microsoft-com:office:office}relid"
# What a paragraph or table holds by such an id. The styles, settings and list definitions are the
# document's own, whatever names them.
_HELD_BY_TEXT = frozenset((
    "image", "hyperlink", "chart", "chartEx", "diagramData", "diagramLayout", "diagramQuickStyle",
    "diagramColors", "oleObject", "package", "control", "aFChunk", "subDocument", "audio", "video",
    "media", "hdphoto"))


# ---- the edits, in the opened document -------------------------------------------------------

def patch_native_docx(doc, draft: NativeDocxDocument):
    """Change the open python-docx document ``doc`` where ``draft`` differs from it: the loss codes
    (a set, empty when nothing was lost), or None when nothing differs and nothing was changed."""
    places: dict = {}
    opened = _native_model(doc, draft.title, draft.path, places)
    _set_apart_new_pictures(draft, places)
    if draft.sections == opened.sections:
        return None
    return _Patch(doc, opened, places).run(draft)


def _set_apart_new_pictures(draft: NativeDocxDocument, places: dict) -> None:
    """A picture that came back as it was needs no bytes; one with other bytes, or a second one
    under the same id, is a new block."""
    seen = set()
    for section in draft.sections:
        for block in section.blocks:
            place = places.get(block.id)
            if isinstance(block, DocxImage) and isinstance(place, PicturePlace):
                try:
                    same = not block.base64_data or (
                        base64.b64decode(block.base64_data) == place.part.blob)
                except (binascii.Error, ValueError):
                    same = False
                if same and block.id not in seen:
                    seen.add(block.id)
                    block.base64_data = ""
                else:
                    if same:
                        block.base64_data = base64.b64encode(place.part.blob).decode("ascii")
                    block.id = ""


class _Patch:
    def __init__(self, doc, opened: NativeDocxDocument, places: dict):
        self.doc, self.opened, self.places = doc, opened, places
        self.write = _Writer(doc)
        self.sections = list(doc.sections)
        self.lost: set = set()
        self.used: set = set()      # the ids of the draft that were found in the document
        self.unlinked: dict = {}    # part -> relation ids named in what was removed from it

    def run(self, draft: NativeDocxDocument) -> set:
        self._headers_and_footers(draft)
        self._body(draft)
        self._drop_relations()
        return self.lost

    def _find(self, block, kind, parent):
        """The place of a block of the draft in ``parent``, once; None for a new one."""
        place = self.places.get(block.id)
        if block.id in self.used or not isinstance(place, kind) or (
                place.element.getparent() is not parent):
            return None
        self.used.add(block.id)
        return place

    # -- the body --

    def _body(self, draft: NativeDocxDocument) -> None:
        body = self.doc.element.body
        opened = self.opened.sections
        children: dict = {}      # body child -> its blocks, as opened
        groups: list = [[] for _ in opened]
        for index, section in enumerate(opened):
            for block in section.blocks:
                child = self._child_of(block)
                if child not in children:
                    children[child] = []
                    groups[index].append(child)
                children[child].append(block)
        breaks = self._section_breaks(groups)

        numbers = {section.id: index for index, section in enumerate(opened)}
        wanted: list = [[] for _ in opened]
        placed: set = set()
        current = -1
        for section in draft.sections:
            number = numbers.get(section.id, -1)
            if number > current:
                if number > current + 1:
                    self.lost.add("content_left_out")
                current = number
                _apply_section_properties(self.sections[number], section.properties,
                                          opened[number].properties)
            else:
                # Not one of the opened sections, or out of their order: its text goes on in the
                # section before, without a page setup of its own.
                self.lost.add("content_left_out")
                current = max(current, 0)
            for block in section.blocks:
                child = self._put_block(block)
                if child not in placed:
                    placed.add(child)
                    wanted[current].append(child)
        if current + 1 < len(opened):
            self.lost.add("content_left_out")

        for child, blocks in children.items():
            missing = [block for block in blocks if block.id not in self.used]
            if child in placed:
                for block in missing:
                    self._remove_block(block)
        self._move_section_breaks(breaks, wanted)
        for child, blocks in children.items():
            if child not in placed:
                if isinstance(blocks[0], DocxUnsupportedBlock):
                    self.lost.add("unsupported_block")
                self._delete(child, self.doc.part, self.doc.part.related_parts)
        self._arrange(body, [child for group in wanted for child in group])

    def _child_of(self, block):
        place = self.places[block.id]
        return place.element if isinstance(place, tuple) else place

    def _put_block(self, block):
        """The body child of a block of the draft, edited as it says; a new one for a new block."""
        body = self.doc.element.body
        if isinstance(block, DocxParagraph):
            place = self._find(block, ParagraphPlace, body)
            if place is not None:
                self._edit_paragraph(place, block)
                return place.element
        elif isinstance(block, DocxTable):
            place = self._find(block, TablePlace, body)
            if place is not None:
                if self._edit_table(place, block):
                    return place.element
                self.used.discard(block.id)
                self.lost.add("content_left_out")
        elif isinstance(block, DocxImage):
            place = self._find(block, PicturePlace, body)
            if place is not None:
                described = picture_description(place.blip)
                if described is not None and (described.get("descr") or "") != block.alt_text:
                    described.set("descr", block.alt_text)
                return place.element
        elif block.id not in self.used and block.id.startswith(
                "page-break-" if isinstance(block, DocxPageBreak) else "unsupported-"):
            place = self.places.get(block.id)
            if place is not None:
                self.used.add(block.id)
                return place
        return self.write.new_block(block)

    def _remove_block(self, block) -> None:
        """One block of a paragraph of which others stay."""
        place = self.places[block.id]
        if isinstance(block, DocxParagraph):
            self._edit_runs(place, [])
        elif isinstance(block, DocxImage):
            unit = picture_unit(place.blip)
            if unit is None:
                return
            picture = next(iter(place.blip.xpath("ancestor::*[local-name()='pic'][1]")), place.blip)
            frame = picture_frame(place.blip)
            if _drawn(frame) == [picture] != _drawn(unit):
                self._take_out(frame, self.doc.part)  # another frame of the drawing stays
                return
            if _drawn(unit) != [picture]:
                # Beside a shape or another picture, or a shape's filling: only the picture goes.
                self._take_out(picture, self.doc.part)
                return
            # Alone in one of several versions of itself, it goes with all of them.
            choice = unit.getparent()
            versions = choice.getparent()
            if versions is not None and _name(versions) == "AlternateContent" and not any(
                    other is not unit for other in choice.iterchildren("*")):
                unit = versions
            self._take_out(unit, self.doc.part)
        elif isinstance(block, DocxPageBreak):
            for run in run_elements(place):
                for br in page_breaks(run):
                    run.remove(br)

    # -- section breaks --

    def _section_breaks(self, groups: list) -> list:
        """The section properties that stand in a paragraph, as (section index, paragraph). A break
        that is not in the last paragraph of what is read as its section stays where it is, unless
        that paragraph goes."""
        found = []
        for index, section in enumerate(self.opened.sections):
            props = self.places.get(section.id)
            holder = None if props is None else next(props.iterancestors(W + "p"), None)
            if holder is not None:
                found.append((index, holder, props, bool(groups[index]) and groups[index][-1] is holder))
        return found

    def _move_section_breaks(self, breaks: list, wanted: list) -> None:
        """A section ends with its last paragraph, whichever that is now."""
        there = {child for group in wanted for child in group}
        moving = []
        for index, holder, props, ends_it in breaks:
            last = wanted[index][-1] if wanted[index] else None
            if holder is last or (not ends_it and holder in there):
                continue
            props.getparent().remove(props)
            moving.append((index, props))
        for index, props in moving:
            group = wanted[index]
            if not group or group[-1].tag != W + "p" or (
                    group[-1].pPr is not None and group[-1].pPr.sectPr is not None):
                group.append(OxmlElement("w:p"))
            group[-1].get_or_add_pPr()._insert_sectPr(props)

    # -- order and removal --

    def _arrange(self, parent, wanted: list) -> None:
        """Put ``wanted`` into its order. What is no block (a bookmark, the section properties)
        keeps its place, and an element that is in its place is not touched."""
        blocks = set(wanted)

        def following(element):
            while element is not None and element not in blocks:
                element = element.getnext()
            return element

        expected = following(parent[0] if len(parent) else None)
        last = None
        for element in wanted:
            if element is expected:
                last, expected = element, following(element.getnext())
                continue
            if last is not None:
                last.addnext(element)
            elif expected is not None:
                expected.addprevious(element)
            else:
                parent.insert(1 if len(parent) and parent[0].tag == W + "tcPr" else 0, element)
            last = element

    def _delete(self, element, part, pictures=None) -> None:
        """Take out a paragraph or table. What the rest of the document needs of it stays."""
        if element.tag in (W + "p", W + "tbl"):
            self.lost |= _losses_of(element, pictures)
        kept = _open_field_parts(element)
        if kept is not None:
            element.addprevious(kept)
        self._take_out(element, part)

    def _take_out(self, element, part) -> None:
        named = {value for e in element.iter("*") for name, value in e.attrib.items()
                 if name.startswith(_RELATION) or name == _OLD_RELATION}
        named = {rel_id for rel_id in named if rel_id in part.rels
                 and part.rels[rel_id].reltype.rpartition("/")[2] in _HELD_BY_TEXT}
        if named:
            self.unlinked.setdefault(part, set()).update(named)
        element.getparent().remove(element)

    def _drop_relations(self) -> None:
        """What only the removed parts named goes with them: a deleted picture is not left in the
        file."""
        for part, named in self.unlinked.items():
            named -= {value for e in part.element.iter("*") for value in e.attrib.values()
                             if value in named}
            for rel_id in named:
                part.rels.pop(rel_id, None)

    # -- tables --

    def _edit_table(self, place: TablePlace, model: DocxTable) -> bool:
        """False when its rows or cells are not those of the opened table."""
        if model == place.opened:
            return True

        def shape(table):
            return [(row.grid_before, [(cell.id, cell.column_span, cell.row_span)
                                       for cell in row.cells]) for row in table.rows]

        if shape(model) != shape(place.opened):
            return False
        for row, row_opened in zip(model.rows, place.opened.rows):
            for cell, cell_opened in zip(row.cells, row_opened.cells):
                if cell != cell_opened:
                    element = self.places[cell.id]
                    self._edit_paragraphs(element, cell_opened.paragraphs, cell.paragraphs,
                                          self.doc.part)
                    # A cell ends with a paragraph.
                    if element[-1].tag != W + "p":
                        element.append(OxmlElement("w:p"))
        if model.style_name != place.opened.style_name:
            self.write.set_table_style(place.element, model.style_name)
        return True

    # -- headers and footers --

    def _headers_and_footers(self, draft: NativeDocxDocument) -> None:
        """A header or footer is edited once, in the section that defines it. Sections that
        continue it carry the same paragraphs in the draft: where those differ, the changed one
        counts, the last of several."""
        sections = {section.id: section for section in draft.sections}
        for kind in ("header", "footer"):
            owners: dict = {}
            owner, given = None, []
            for index, opened in enumerate(self.opened.sections):
                key = f"section-{index}-{kind}"
                if key in self.places:
                    owner = key
                    owners[key] = (getattr(opened, kind).paragraphs, [])
                section = sections.get(opened.id)
                if section is None:
                    continue
                paragraphs = getattr(section, kind).paragraphs
                if owner is not None:
                    owners[owner][1].append(paragraphs)
                elif paragraphs != given:
                    self.write.new_header_footer(getattr(self.sections[index], kind), paragraphs)
                    given = paragraphs
            for key, (opened, versions) in owners.items():
                order = [paragraph.id for paragraph in opened]
                wanted, known = opened, {paragraph.id: paragraph for paragraph in opened}
                changed: dict = {}
                for version in versions:
                    if [paragraph.id for paragraph in version] != order:
                        wanted = version
                    changed.update((paragraph.id, paragraph) for paragraph in version
                                   if paragraph.id in known and paragraph != known[paragraph.id])
                wanted = [changed.get(paragraph.id, known.get(paragraph.id, paragraph))
                          for paragraph in wanted]
                if wanted != opened:
                    element = self.places[key]
                    part = getattr(self.sections[int(key.split("-")[1])], kind).part
                    self._edit_paragraphs(element, opened, wanted, part)
                    if not len(element):
                        element.append(OxmlElement("w:p"))

    # -- paragraphs --

    def _edit_paragraphs(self, parent, opened: list, draft: list, part) -> None:
        """The paragraphs of a cell, a header or a footer."""
        wanted = []
        for model in draft:
            place = self._find(model, ParagraphPlace, parent)
            if place is None:
                wanted.append(self.write.new_paragraph(model))
            else:
                self._edit_paragraph(place, model)
                wanted.append(place.element)
        there = set(wanted)
        for model in opened:
            place = self.places.get(model.id)
            if place is not None and place.element not in there:
                self._delete(place.element, part)
        self._arrange(parent, wanted)

    def _edit_paragraph(self, place: ParagraphPlace, model: DocxParagraph) -> None:
        if model == place.opened:
            return
        self.write.set_properties(place.element, model, place.opened)
        if model.runs != place.opened.runs:
            self._edit_runs(place, model.runs)

    def _edit_runs(self, place: ParagraphPlace, draft: list) -> None:
        paragraph, opened = place.element, place.opened.runs
        runs = run_elements(paragraph)
        around, _ = _fields(runs)
        order = {run: index for index, run in enumerate(runs)}
        texts = [_one_kind_of_break(run.text) for run in draft]
        numbers = {run.id: index for index, run in enumerate(opened)}

        # Which run of the document each run of the draft is, in the document's order.
        plan, last = [], -1
        for model in draft:
            number = numbers.get(model.id, -1)
            if number > last and place.runs[number] is not None:
                last = number
            else:
                number = None
            plan.append(number)
        gone = sorted(set(range(len(opened))) - set(plan))
        for number in gone:
            run = place.runs[number]
            if run is not None:
                self._typed_over(run)
                change_run_text(run, opened[number].text, "")

        behind = None  # the element the next new run goes behind
        for model, number, text in zip(draft, plan, texts):
            if number is None:
                if text:
                    run = OxmlElement("w:r")
                    _set_run_format(Run(run, None), model, None)
                    change_run_text(run, "", text)
                    if behind is None:
                        self._put_first(paragraph, run)
                    else:
                        behind.addnext(run)
                    self._typed_over(run)
                    behind = run
                continue
            run, was = place.runs[number], opened[number]
            before, after = self._field_edges(around, order[run])
            inner, front, back = text, None, None
            at = text.find(was.text)
            if text != was.text and at >= 0:
                # Typed before or behind the result of a field: beside the field, because Word
                # works the result out again.
                if after is not None and text[at + len(was.text):]:
                    back, inner = text[at + len(was.text):], inner[:at + len(was.text)]
                if before is not None and at:
                    front, inner = text[:at], inner[at:]
            if front:
                before.addprevious(self._run_like(run, front, model, was))
            if back:
                beside = self._run_like(run, back, model, was)
                after.addnext(beside)
                after = beside
            if inner != was.text:
                self._typed_over(run)
                change_run_text(run, was.text, inner)
            _set_run_format(Run(run, None), model, was)
            behind = after if after is not None else run

        for number in gone:
            run = place.runs[number]
            if run is not None and all(child.tag == W + "rPr" for child in run) and not _tracked(run):
                run.getparent().remove(run)
        # The one thing a save must never do: lose or double a word.
        if "".join(run.text for run in run_elements(paragraph)) != "".join(
                texts if draft else []):
            raise ValueError("the text of a paragraph would not be the one typed")

    @staticmethod
    def _run_like(run, text: str, model, opened):
        """A new run with the format of ``run`` and what was changed of it."""
        new = OxmlElement("w:r")
        if run.rPr is not None:
            new.append(deepcopy(run.rPr))
            for change in list(new.iter(W + "rPrChange")):
                change.getparent().remove(change)
        change_run_text(new, "", text)
        _set_run_format(Run(new, None), model, opened)
        return new

    @staticmethod
    def _put_first(paragraph, run) -> None:
        if paragraph.pPr is not None:
            paragraph.pPr.addnext(run)
        else:
            paragraph.insert(0, run)

    @staticmethod
    def _field_edges(around: list, index: int) -> tuple:
        """The elements before and behind which text typed at the beginning and at the end of a
        field's result stands beside the field; None where the run is not at that edge."""
        before = behind = None
        for field in reversed(around[index]):
            if field.shares_a_run() or (field.text and field.text[0] < index):
                break
            before = field.first
        for field in reversed(around[index]):
            if field.shares_a_run() or (field.text and field.text[-1] > index):
                break
            behind = field.last
        return before, behind

    @staticmethod
    def _typed_over(run) -> None:
        """A content control that shows a placeholder, or a value stored elsewhere, would show that
        again instead of the text typed into it."""
        for control in run.iterancestors(W + "sdt"):
            for props in control.iterchildren(W + "sdtPr"):
                for prop in list(props.iterchildren("*")):
                    if prop.tag == W + "showingPlcHdr" or prop.tag.endswith("}dataBinding"):
                        props.remove(prop)
