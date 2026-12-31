# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Word editor's model of an open python-docx document, and where in the document each part
of it stands (``places``), so that a save can put an edit back there (vaf/core/docx_export.py).

Ids: a block carries the index of the body child it was made of, and one child can give several
blocks (``paragraph-5``, ``image-5-0-0``, ``page-break-5``). A paragraph of a header or footer
carries the section that defines it, also in the sections that continue it: the same paragraph
has the same id everywhere.

What is read of a paragraph are its runs, those inside links, content controls, simple fields and
inserted text included (`_RUN_PARENTS`): a list of what is READ, so an element nobody thought of
stays hidden, stays in the file, and counts as hidden when its paragraph is deleted. Not shown,
NAMED BOUNDARIES: text boxes, formulas, footnote marks and tables within cells; a numbered
paragraph without a bullet style is shown as "1.", whatever its numbering is. A paragraph runs
from right to left where it says so itself; one that has it from its style is read as the others.

Other programs write values python-docx has no word for (`w:jc="end"`, `w:highlight="none"`, a
width with a fraction), and it raises at them. `value_or` reads those as not given: no value of a
format keeps a document from opening, and an edit elsewhere leaves it in the file as it is."""
from __future__ import annotations

import base64
from typing import Iterable, NamedTuple, Optional
from xml.etree.ElementTree import tostring

from docx import Document
from docx.enum.section import WD_SECTION_START
from docx.exceptions import InvalidXmlError
from docx.oxml.exceptions import InvalidXmlError as InvalidElementError
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from vaf.core.docx_native_model import (
    DocxHeaderFooter,
    DocxImage,
    DocxPageBreak,
    DocxParagraph,
    DocxRun,
    DocxSection,
    DocxSectionProperties,
    DocxTable,
    DocxTableCell,
    DocxTableRow,
    DocxUnsupportedBlock,
    NativeDocxDocument,
    make_warning,
)


# "start" and "end" are what LibreOffice and newer versions of the format write.
_ALIGNMENTS = {"left": "left", "start": "left", "right": "right", "end": "right",
               "center": "center", **dict.fromkeys((
                   "both", "distribute", "thaiDistribute", "lowKashida", "mediumKashida",
                   "highKashida"), "justify")}
_OTHER_SIDE = {"left": "right", "right": "left"}

_SECTION_START_MAP = {
    WD_SECTION_START.NEW_PAGE: "newPage",
    WD_SECTION_START.CONTINUOUS: "continuous",
    WD_SECTION_START.EVEN_PAGE: "evenPage",
    WD_SECTION_START.ODD_PAGE: "oddPage",
    WD_SECTION_START.NEW_COLUMN: "newColumn",
}


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
# Elements whose runs are read as the paragraph's own. A content control holds its in `sdtContent`.
_RUN_PARENTS = frozenset(W + name for name in (
    "hyperlink", "smartTag", "sdt", "sdtContent", "fldSimple", "ins", "moveTo"))
# A table of Word has at most 63 columns; a number of the file is never used as it is.
SPAN_MAX = 1_000


class ParagraphPlace(NamedTuple):
    """Where a paragraph of the model stands: its element, the paragraph as it was read, and the
    run element of each of its runs (None for one made up for a paragraph without any)."""
    element: object
    opened: DocxParagraph
    runs: list


class PicturePlace(NamedTuple):
    element: object  # the paragraph
    blip: object
    part: object


class TablePlace(NamedTuple):
    element: object
    opened: DocxTable


def value_or(default, read):
    """``read()``, or ``default`` where the file holds a value python-docx does not know."""
    try:
        return read()
    except (ValueError, InvalidXmlError, InvalidElementError):
        return default


def style_name(thing, default: str = "") -> str:
    """The name of the style of a paragraph or table."""
    return str(value_or(None, lambda: getattr(thing.style, "name", None)) or default)


def on_its_side(element, alignment: str) -> str:
    """An alignment of the file as the editor shows it, and the other way round. In a paragraph
    that runs from right to left, "left" in the file means where a line begins: the right."""
    props = element.pPr
    if props is None or not _on_off_property_enabled(props.find(W + "bidi")):
        return alignment
    return _OTHER_SIDE.get(alignment, alignment)


def _alignment(element) -> str:
    given = None if element.pPr is None else element.pPr.find(W + "jc")
    return on_its_side(element, _ALIGNMENTS.get(
        "" if given is None else given.get(W + "val"), "left"))


def _native_model(doc, title: str, path: str, places: Optional[dict] = None) -> NativeDocxDocument:
    """The model of an open python-docx document, under the title and path it is given. It
    bounds neither time nor memory: ``vaf.core.office_convert`` calls it in the worker. With
    ``places``, that dict is filled: where each paragraph, picture, table, page break, unsupported
    block (by its id) and section break (by the section's id) stands. The pictures' bytes are then
    left out of the model."""
    sections: list[DocxSection] = []
    around = _headers_and_footers(doc, places)
    for section_index, section_ref in enumerate(doc.sections):
        header, footer = around[section_index]
        sections.append(
            DocxSection(
                id=f"section-{section_index}",
                properties=_section_properties_from_docx(section_ref),
                header=header,
                footer=footer,
                blocks=[],
            )
        )
        _place(places, f"section-{section_index}", section_ref._sectPr)

    if not sections:
        sections = [DocxSection(id="section-0")]

    active_section_index = 0
    for block_index, block in enumerate(_iter_body_blocks(doc)):
        current_section = sections[min(active_section_index, len(sections) - 1)]
        if isinstance(block, Paragraph):
            native_block = _paragraph_to_block(doc, block, block_index, places)
            current_section.blocks.extend(native_block)
            if _paragraph_has_section_break(block) and active_section_index + 1 < len(sections):
                active_section_index += 1
        elif isinstance(block, Table):
            current_section.blocks.append(_table_to_block(block, block_index, places))
        elif not isinstance(block.tag, str) or block.tag == qn("w:sectPr"):
            # An XML comment is no content. The trailing body <w:sectPr> holds the last section's
            # properties, read from doc.sections; it stays where it is on a save.
            continue
        else:
            current_section.blocks.append(
                DocxUnsupportedBlock(
                    id=f"unsupported-{block_index}",
                    label="Unsupported body block",
                    xml_tag=block.tag,
                    xml_payload=tostring(block, encoding="unicode"),
                )
            )
            _place(places, f"unsupported-{block_index}", block)

    return NativeDocxDocument(
        title=title,
        path=path,
        sections=sections,
        warnings=[] if places is not None else _collect_warnings(sections),
    )


def _place(places: Optional[dict], key: str, place) -> None:
    if places is not None:
        places[key] = place


def _iter_body_blocks(document: Document) -> Iterable[Paragraph | Table | object]:
    body = document.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)
        else:
            yield child


def run_elements(paragraph) -> list:
    """The run elements of a paragraph element that are read as its text, in reading order."""
    found: list = []
    levels = [paragraph.iterchildren("*")]
    while levels:
        child = next(levels[-1], None)
        if child is None:
            levels.pop()
        elif child.tag == W + "r":
            found.append(child)
        elif child.tag in _RUN_PARENTS:
            levels.append(child.iterchildren("*"))
    return found


def _native_paragraph(paragraph: Paragraph, key: str, run_key: str, places: Optional[dict],
                      **fields) -> DocxParagraph:
    """The model of a paragraph under the id ``key``. Runs with nothing to show, such as those of a
    field's characters, are left out, but one stays, whose format is that of what is typed there."""
    elements = run_elements(paragraph._element)
    # Once for all runs: the paragraph is searched to its end for the style it does not name.
    font = value_or(None, lambda: getattr(
        getattr(paragraph.style, "font", None), "name", None)) if elements else None
    runs = [_run_to_native(Run(element, paragraph), font, f"{run_key}-run-{index}")
            for index, element in enumerate(elements)]
    filled = [i for i, run in enumerate(runs)
              if run.text or run.bold or run.italic or run.underline] or [0][:len(runs)]
    elements, runs = [elements[i] for i in filled], [runs[i] for i in filled]
    if not runs:
        elements, runs = [None], [DocxRun(id=f"{key}-run-0")]
    native = DocxParagraph(
        id=key,
        style_name=style_name(paragraph, "Normal"),
        alignment=_alignment(paragraph._element),
        runs=runs,
        **fields,
    )
    _place(places, key, ParagraphPlace(paragraph._element, native, elements))
    return native


def _paragraph_to_block(document: Document, paragraph: Paragraph, block_index: int, places=None):
    image_blocks = _extract_image_blocks(document, paragraph, block_index, places)
    paragraph_block = _native_paragraph(
        paragraph, f"paragraph-{block_index}", f"paragraph-{block_index}", places,
        list_kind=_paragraph_list_kind(paragraph),
        list_level=_paragraph_list_level(paragraph),
        page_break_before=_paragraph_page_break_before(paragraph),
        keep_with_next=_paragraph_keep_with_next(paragraph),
        keep_together=_paragraph_keep_together(paragraph),
    )

    blocks: list = []
    paragraph_text = "".join(run.text for run in paragraph_block.runs).strip()
    if paragraph_text or not image_blocks:
        blocks.append(paragraph_block)
    elif places is not None:
        del places[paragraph_block.id]
    blocks.extend(image_blocks)
    if any(_run_has_page_break(run) for run in run_elements(paragraph._element)):
        blocks.append(DocxPageBreak(id=f"page-break-{block_index}"))
        _place(places, f"page-break-{block_index}", paragraph._element)
    return blocks


def _run_to_native(run, paragraph_font: Optional[str], run_id: str) -> DocxRun:
    font = run.font
    color = value_or(None, lambda: font.color.rgb)
    highlight = value_or(None, lambda: font.highlight_color)
    size = value_or(None, lambda: font.size)

    return DocxRun(
        id=run_id,
        text=run.text or "",
        bold=bool(value_or(False, lambda: run.bold)),
        italic=bool(value_or(False, lambda: run.italic)),
        underline=bool(value_or(False, lambda: run.underline)),
        font_name=str(font.name or paragraph_font or ""),
        font_size_pt=None if size is None else float(size.pt),
        color="" if color is None else str(color),
        highlight="" if highlight is None else str(highlight),
    )


def picture_unit(blip):
    """What holds a picture in its run: the drawing, or the old shape or object."""
    return next(blip.iterancestors(W + "drawing", W + "pict", W + "object"), None)


def picture_frame(blip):
    """What holds a picture in the text, with its size and description: one of the frames of a
    drawing, which may have several, or the old shape or object."""
    return next(blip.iterancestors(_WP + "inline", _WP + "anchor", W + "drawing", W + "pict",
                                   W + "object"), None)


def picture_description(blip):
    """The element whose ``descr`` is the picture's alternative text: the drawing's, or in a group
    of pictures its own. None in an old shape."""
    frame = picture_frame(blip)
    if frame is None:
        return None
    if sum(1 for _ in frame.iter(_BLIP)) == 1:
        named = frame.xpath(".//*[local-name()='docPr']")
    else:
        named = blip.xpath("ancestor::*[local-name()='pic'][1]//*[local-name()='cNvPr']")
    return named[0] if named else None


def _extract_image_blocks(document: Document, paragraph: Paragraph, block_index: int,
                          places=None) -> list[DocxImage]:
    images: list[DocxImage] = []
    for run_index, run in enumerate(run_elements(paragraph._element)):
        blips = [blip for blip in run.iter(_BLIP) if blip.get(_EMBED)]
        for image_index, blip in enumerate(blips):
            rel = document.part.related_parts.get(blip.get(_EMBED))
            if rel is None:
                continue
            filename = getattr(rel, "partname", "").split("/")[-1]
            described = picture_description(blip)
            image_id = f"image-{block_index}-{run_index}-{image_index}"
            images.append(
                DocxImage(
                    id=image_id,
                    # The picture's own description. The words of the paragraph are a block of
                    # their own, and the file's name stands in `filename`.
                    alt_text="" if described is None else described.get("descr") or "",
                    filename=filename,
                    content_type=str(getattr(rel, "content_type", "")),
                    base64_data="" if places is not None else base64.b64encode(rel.blob).decode("ascii"),
                    anchor_kind="inline",
                )
            )
            _place(places, image_id, PicturePlace(paragraph._element, blip, rel))
    return images


class GridCell(NamedTuple):
    element: object
    span: int
    merged: str  # "" for a cell of its own, else the cell it continues: "above" or "left"


def table_grid(table) -> list:
    """The rows of a table element as (row element, grid columns left free before it, its cells as
    `GridCell`). A merged cell is one cell and its continuations; a continuation of nothing is a
    cell of its own, so its text is never hidden."""
    rows, above = [], {}
    for row in table.iterchildren(W + "tr"):
        before = column = min(max(value_or(0, lambda: row.grid_before), 0), SPAN_MAX)
        cells, open_here, last = [], {}, None
        for cell in row.iterchildren(W + "tc"):
            span = min(max(value_or(1, lambda: cell.grid_span), 1), SPAN_MAX)
            props = cell.tcPr
            across = None if props is None else props.find(W + "hMerge")
            if last is not None and across is not None and across.get(W + "val") != "restart":
                cells.append(GridCell(cell, span, "left"))
                if last in open_here:
                    open_here[last] += span
            else:
                down, last = cell.vMerge, column
                merged = "above" if down == "continue" and column in above else ""
                cells.append(GridCell(cell, span, merged))
                if down is not None:
                    open_here[column] = span
            column += span
        above = open_here
        rows.append((row, before, cells))
    return rows


class ShownCell:
    """A cell of its own with the columns and rows it covers."""
    __slots__ = ("element", "columns", "rows")

    def __init__(self, element, columns: int):
        self.element, self.columns, self.rows = element, columns, 1


def shown_cells(table) -> list:
    """The rows of a table element as (grid columns left free before it, its `ShownCell`s): each
    merged cell once, in its first place."""
    rows: list = []
    latest: dict = {}  # the last cell that starts in a grid column
    for _, before, grid in table_grid(table):
        cells: list = []
        column, shown = before, None
        for cell in grid:
            if cell.merged == "left":
                # Widened once: a merge that goes on below has the same width in each row.
                if shown is not None:
                    shown.columns = min(shown.columns + cell.span, SPAN_MAX)
            elif cell.merged == "above":
                latest[column].rows += 1
                shown = None
            else:
                shown = latest[column] = ShownCell(cell.element, cell.span)
                cells.append(shown)
            column += cell.span
        rows.append((before, cells))
    return rows


def _table_to_block(table: Table, block_index: int, places=None) -> DocxTable:
    rows: list[DocxTableRow] = []
    for row_index, (before, shown) in enumerate(shown_cells(table._tbl)):
        cells = [_cell_to_native(table, cell, block_index, row_index, index, places)
                 for index, cell in enumerate(shown)]
        rows.append(DocxTableRow(id=f"table-{block_index}-row-{row_index}", cells=cells,
                                 grid_before=before))
    native = DocxTable(
        id=f"table-{block_index}",
        rows=rows,
        style_name=style_name(table, "Table Grid"),
    )
    _place(places, native.id, TablePlace(table._tbl, native))
    return native


def _cell_to_native(table: Table, cell: ShownCell, block_index: int, row_index: int, cell_index: int,
                    places) -> DocxTableCell:
    key = f"table-{block_index}-row-{row_index}-cell-{cell_index}"
    number = block_index * 1000 + row_index * 100 + cell_index * 10
    paragraphs = []
    for index, child in enumerate(cell.element.iterchildren(W + "p")):
        paragraph = Paragraph(child, table)
        paragraphs.append(_native_paragraph(
            paragraph, f"{key}-p-{index}", f"paragraph-{number + index}", places,
            list_kind=_paragraph_list_kind(paragraph), list_level=_paragraph_list_level(paragraph)))
    _place(places, key, cell.element)
    return DocxTableCell(id=key, column_span=cell.columns, row_span=cell.rows, paragraphs=paragraphs or [
        DocxParagraph(id=f"{key}-p-0", runs=[DocxRun(id=f"{key}-p-0-run-0")])])


def _headers_and_footers(doc, places: Optional[dict]) -> list:
    """(header, footer) of each section. One is read only where a section defines it, and a
    section without one continues the last: asking python-docx for a missing one adds it to the
    document."""
    around: list = [[] for _ in doc.sections]
    for kind in ("header", "footer"):
        current = DocxHeaderFooter()
        for index, section in enumerate(doc.sections):
            container = getattr(section, kind)
            if not container.is_linked_to_previous:
                key = f"section-{index}-{kind}"
                current = _header_footer_from_part(container, key, places)
                _place(places, key, container._element)
            around[index].append(current)
    return around


def _header_footer_from_part(part, prefix: str, places=None) -> DocxHeaderFooter:
    paragraphs = []
    for idx, paragraph in enumerate(part.paragraphs):
        if run_elements(paragraph._element):
            paragraphs.append(_native_paragraph(paragraph, f"{prefix}-paragraph-{idx}",
                                                f"paragraph-{idx}", places))
    return DocxHeaderFooter(paragraphs=paragraphs)


def _section_properties_from_docx(section_ref) -> DocxSectionProperties:
    if section_ref is None:
        return DocxSectionProperties()

    def twips(name):
        return _emu_to_twips(value_or(None, lambda: getattr(section_ref, name)))

    return DocxSectionProperties(
        page_width_twips=twips("page_width"),
        page_height_twips=twips("page_height"),
        margin_top_twips=twips("top_margin"),
        margin_right_twips=twips("right_margin"),
        margin_bottom_twips=twips("bottom_margin"),
        margin_left_twips=twips("left_margin"),
        start_type=_SECTION_START_MAP.get(value_or(None, lambda: section_ref.start_type), "newPage"),
    )


def _emu_to_twips(value) -> int | None:
    if value is None:
        return None
    try:
        return int(value.twips)
    except Exception:
        return None


def _paragraph_has_section_break(paragraph: Paragraph) -> bool:
    return paragraph._element.pPr is not None and paragraph._element.pPr.sectPr is not None


def _paragraph_list_kind(paragraph: Paragraph) -> str:
    name = style_name(paragraph).lower()
    if "list bullet" in name:
        return "bullet"
    if "list number" in name:
        return "numbered"
    num_pr = _paragraph_num_pr(paragraph)
    if num_pr is not None:
        if "bullet" in name:
            return "bullet"
        return "numbered"
    return "none"


def _paragraph_list_level(paragraph: Paragraph) -> int:
    num_pr = _paragraph_num_pr(paragraph)
    if num_pr is None:
        return 0
    ilvl = num_pr.find(qn("w:ilvl"))
    if ilvl is None:
        return 0
    try:
        return int(ilvl.get(qn("w:val"), "0"))
    except (TypeError, ValueError):
        return 0


def _paragraph_num_pr(paragraph: Paragraph):
    p_pr = paragraph._element.pPr
    if p_pr is None:
        return None
    return p_pr.find(qn("w:numPr"))


def _paragraph_page_break_before(paragraph: Paragraph) -> bool:
    p_pr = paragraph._element.pPr
    if p_pr is None:
        return False
    return _on_off_property_enabled(p_pr.find(qn("w:pageBreakBefore")))


def _paragraph_keep_with_next(paragraph: Paragraph) -> bool:
    p_pr = paragraph._element.pPr
    if p_pr is None:
        return False
    return _on_off_property_enabled(p_pr.find(qn("w:keepNext")))


def _paragraph_keep_together(paragraph: Paragraph) -> bool:
    p_pr = paragraph._element.pPr
    if p_pr is None:
        return False
    return _on_off_property_enabled(p_pr.find(qn("w:keepLines")))


def _on_off_property_enabled(element) -> bool:
    if element is None:
        return False
    raw = element.get(qn("w:val"))
    if raw is None:
        return True
    return str(raw).strip().lower() not in {"0", "false", "off", "no"}


def page_breaks(run) -> list:
    """The page breaks of a run element."""
    return [br for br in run.iterchildren(W + "br") if br.get(W + "type") == "page"]


def _run_has_page_break(run) -> bool:
    return bool(page_breaks(run))


def _collect_warnings(sections: list[DocxSection]):
    warnings = []
    for section in sections:
        for block in section.blocks:
            if isinstance(block, DocxUnsupportedBlock):
                warnings.append(
                    make_warning(
                        "unsupported_block",
                        f"Unsupported OOXML block '{block.xml_tag or 'unknown'}' is not shown; it stays in the file.",
                    )
                )
            if isinstance(block, DocxImage) and not block.base64_data:
                warnings.append(
                    make_warning(
                        "image_data_missing",
                        f"Image block '{block.id}' holds no picture data.",
                    )
                )
    return warnings
