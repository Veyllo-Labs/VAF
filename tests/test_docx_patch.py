# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Saving a Word document from the editor changes the edited places in the opened file
(vaf/core/docx_export.py `patch_native_docx`, `office_convert.save_word`)."""
import base64
import copy
import hashlib
import io
import json
import random
import zipfile

import docx
import pytest
from docx.enum.section import WD_SECTION
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from lxml import etree

from vaf.core import docx_export, office_convert, office_package, workbook_pool
from vaf.core.office_package import OfficeFileUnreadable

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
       'xmlns:v="urn:schemas-microsoft-com:vml" '
       'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"')


@pytest.fixture(params=["worker", "here"])
def lane(request, monkeypatch):
    """Both ways a document is opened and saved: in the worker, and with workers switched off."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto" if request.param == "worker" else "0")
    monkeypatch.setattr(workbook_pool, "MIN_WORKER_MEMORY_MB", 16)
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)
    return request.param


@pytest.fixture(autouse=True)
def _in_this_process(monkeypatch):
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")


# ---- documents ---------------------------------------------------------------------------

def _xml(text: str):
    """One element of ``text``, whose namespaces are declared."""
    return parse_xml(text.replace(">", f" {_NS}>", 1) if not text.split(">", 1)[0].endswith("/")
                     else text.replace("/>", f" {_NS}/>", 1))


def _r(text: str, props: str = "") -> str:
    return f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def _field(result: str, code: str = "PAGE") -> str:
    return ('<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r><w:instrText xml:space="preserve"> {code} </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            f'{result}<w:r><w:fldChar w:fldCharType="end"/></w:r>')


def _png(seed: int) -> bytes:
    import struct
    import zlib

    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    raw = b"".join(b"\0" + bytes([seed, row, 7]) * 8 for row in range(8))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _bytes(doc) -> bytes:
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _doc(*body: str, header: str = "", styles: str = "") -> bytes:
    """A document of these body elements, with the relations and parts the pieces above name:
    ``rLink`` a link, ``rImg`` a picture, footnote and comment 1."""
    doc = docx.Document()
    for index, text in enumerate(body):
        doc.element.body.insert(index, _xml(text))
    part = doc.part
    part.rels.add_relationship(RT.HYPERLINK, "https://example.com/", "rLink", True)
    image, _ = part.package.get_or_add_image_part(io.BytesIO(_png(1))), None
    part.rels.add_relationship(RT.IMAGE, image, "rImg")
    for name, tag, inner in (("footnotes", "footnote", "FOOTNOTE"), ("comments", "comment", "REMARK")):
        xml = (f'<w:{name} {_NS}><w:{tag} w:id="1" w:author="Alice"><w:p><w:r><w:t>{inner}</w:t>'
               f"</w:r></w:p></w:{tag}></w:{name}>")
        part.relate_to(Part(PackURI(f"/word/{name}.xml"),
                            f"application/vnd.openxmlformats-officedocument.wordprocessingml.{name}+xml",
                            xml.encode(), part.package), getattr(RT, name.upper()))
    if header:
        element = doc.sections[0].header._element if not doc.sections[
            0].header.is_linked_to_previous else None
        if element is None:
            doc.sections[0].header.is_linked_to_previous = False
            element = doc.sections[0].header._element
        for child in list(element):
            element.remove(child)
        element.append(_xml(header))
    if styles:
        doc.styles.element.append(_xml(styles))
    return _bytes(doc)


PICTURE = ('<w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/'
           'wordprocessingDrawing"><wp:extent cx="76200" cy="76200"/><wp:docPr id="1" name="p" '
           'descr="The author\'s own words"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/'
           'drawingml/2006/main"><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/'
           '2006/picture"><pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/'
           'picture"><pic:nvPicPr><pic:cNvPr id="0" name="p.png"/><pic:cNvPicPr/></pic:nvPicPr>'
           '<pic:blipFill><a:blip r:embed="rImg"/><a:stretch><a:fillRect/></a:stretch>'
           '</pic:blipFill><pic:spPr/></pic:pic></a:graphicData></a:graphic></wp:inline>'
           '</w:drawing></w:r>')
TEXT_BOX = ('<w:r><w:pict><v:shape><v:textbox><w:txbxContent><w:p><w:r><w:t>BOXED</w:t></w:r></w:p>'
            "</w:txbxContent></v:textbox></v:shape></w:pict></w:r>")
FOOTNOTE = '<w:r><w:footnoteReference w:id="1"/></w:r>'
COMMENTED = ('<w:commentRangeStart w:id="1"/>' + _r("remarked") + '<w:commentRangeEnd w:id="1"/>'
             '<w:r><w:commentReference w:id="1"/></w:r>')
LINK = '<w:hyperlink r:id="rLink">' + _r("a link") + "</w:hyperlink>"
CONTROL = ('<w:sdt><w:sdtPr><w:tag w:val="name"/><w:showingPlcHdr/></w:sdtPr><w:sdtContent>'
           + _r("click here") + "</w:sdtContent></w:sdt>")
OWN_STYLE = ('<w:style w:type="paragraph" w:customStyle="1" w:styleId="House"><w:name '
             'w:val="House Style"/><w:pPr><w:spacing w:after="77"/></w:pPr></w:style>')


def _letter() -> bytes:
    """A letter as people have them: page number, link, content control, footnote mark, comment,
    a style of its own and a header of its own on the first page."""
    data = _doc(
        '<w:p><w:pPr><w:pStyle w:val="House"/></w:pPr>' + _r("Dear Alice") + "</w:p>",
        "<w:p>" + _r("See ") + LINK + _r(" and note") + FOOTNOTE + _r(" here.") + "</w:p>",
        "<w:p>" + _r("Name: ") + CONTROL + "</w:p>",
        "<w:p>" + _r("Text ") + COMMENTED + "</w:p>",
        "<w:p>" + _r("Before ") + PICTURE + _r(" After") + "</w:p>",
        header="<w:p>" + _r("Page ") + _field(_r("1")) + "</w:p>", styles=OWN_STYLE)
    doc = docx.Document(io.BytesIO(data))
    doc.sections[0].different_first_page_header_footer = True
    doc.sections[0].first_page_header.paragraphs[0].text = "LETTERHEAD"
    return _bytes(doc)


# ---- opening, editing, saving ------------------------------------------------------------

def opened(data: bytes, tmp_path) -> dict:
    path = tmp_path / "opened.docx"
    path.write_bytes(data)
    return json.loads(office_convert.convert(path, "word", want="model", title="opened",
                                             model_path=str(path)).data)


def save(data: bytes, model: dict) -> tuple:
    """(the saved bytes, the loss codes)."""
    model = {key: value for key, value in model.items() if key != "source"}
    return office_convert.save_word(data, json.dumps(model).encode())


def blocks(model: dict) -> list:
    return [block for section in model["sections"] for block in section["blocks"]]


def text_of(block: dict) -> str:
    return "".join(run["text"] for run in block["runs"])


def paragraph(model: dict, starts: str) -> dict:
    return next(b for b in blocks(model) if b["type"] == "paragraph" and text_of(b).startswith(starts))


def type_into(block: dict, new: str) -> None:
    """Type as the editor does: the runs keep what is unchanged at either end."""
    old = text_of(block)
    start = 0
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    tail = 0
    while tail < min(len(old), len(new)) - start and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    end, middle, at, placed = len(old) - tail, new[start:len(new) - tail], 0, False
    for run in block["runs"]:
        text, low = run["text"], at
        at += len(text)
        cut_from, cut_to = max(start - low, 0), max(min(end, at) - low, 0)
        kept = text[:cut_from]
        if not placed and at >= start:
            kept, placed = kept + middle, True
        run["text"] = kept + text[max(cut_to, cut_from):]
    assert text_of(block) == new


def new_paragraph(key: str, text: str, **fields) -> dict:
    return {"id": key, "type": "paragraph", "style_name": "Normal", "alignment": "left",
            "list_kind": "none", "runs": [{"id": f"{key}-run-0", "text": text}], **fields}


def parts(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        return {name: package.read(name) for name in package.namelist()}


def canon(element) -> bytes:
    return etree.tostring(element, method="c14n", exclusive=True)


def body(data: bytes) -> list:
    return list(etree.fromstring(parts(data)["word/document.xml"]).find(W + "body"))


def shown(element) -> str:
    return "".join(element.itertext(W + "t"))


def order(element) -> list:
    """Texts and marks of a paragraph in reading order."""
    return [e.text if e.tag == W + "t" else e.tag[len(W):] for e in element.iter(
        W + "t", W + "footnoteReference", W + "hyperlink", W + "sdt", W + "commentRangeStart",
        W + "commentRangeEnd", W + "commentReference", W + "drawing")]


def same_parts(before: bytes, after: bytes, *but: str) -> None:
    """Every part is as it was, the named ones apart."""
    old, new = parts(before), parts(after)
    assert set(old) == set(new)
    for name in set(old) - set(but):
        if old[name] != new[name]:
            assert name.endswith((".xml", ".rels")), name
            assert canon(etree.fromstring(old[name])) == canon(etree.fromstring(new[name])), name


# ---- what is not edited stays ------------------------------------------------------------

def test_an_unedited_save_is_the_opened_file(lane, tmp_path):
    out = io.BytesIO(_letter())
    with zipfile.ZipFile(out, "a") as package:
        package.comment = b"not written by python-docx"
    data = out.getvalue()
    model = opened(data, tmp_path)
    assert model["source_revision"] == hashlib.sha256(data).hexdigest()
    assert base64.b64decode(model["source"]) == data and list(model)[-1] == "source"
    assert save(data, model) == (data, ())
    # Also after an edit that was taken back, and under another path.
    type_into(paragraph(model, "Dear"), "Dear Bob")
    type_into(paragraph(model, "Dear"), "Dear Alice")
    model["path"] = model["title"] = "elsewhere"
    assert save(data, model) == (data, ())


def test_one_edited_paragraph_changes_nothing_else(lane, tmp_path):
    data = _letter()
    model = opened(data, tmp_path)
    type_into(paragraph(model, "Dear"), "Dear Bob")
    after, lost = save(data, model)
    assert lost == ()
    same_parts(data, after, "word/document.xml")
    old, new = body(data), body(after)
    assert shown(new[0]) == "Dear Bob" and new[0].find(f"{W}pPr/{W}pStyle").get(W + "val") == "House"
    assert [canon(e) for e in old[1:]] == [canon(e) for e in new[1:]]
    assert text_of(paragraph(opened(after, tmp_path), "Dear")) == "Dear Bob"


def test_marks_inside_an_edited_paragraph_keep_their_places(tmp_path):
    data = _letter()
    model = opened(data, tmp_path)
    # "See a link and note here."
    type_into(paragraph(model, "See"), "See now a link and note here.")
    type_into(paragraph(model, "See"), "See now a link, and a note here.")
    type_into(paragraph(model, "See"), "See now a link, and a note here, too.")
    paragraph(model, "Name")["runs"][1]["text"] = "Bob"
    type_into(paragraph(model, "Text"), "New text remarked")
    after, lost = save(data, model)
    assert lost == ()
    new = body(after)

    see = order(new[1])
    assert "".join(t for t in see if t not in ("hyperlink", "footnoteReference")) == (
        "See now a link, and a note here, too.")
    assert "a link" in see[see.index("hyperlink") + 1]
    at = see.index("footnoteReference")
    assert "".join(see[:at]).endswith("note") and "".join(see[at + 1:]) == " here, too."
    assert order(new[2]) == ["Name: ", "sdt", "Bob"]
    # A control that still shows its placeholder would show that instead of the name.
    assert new[2].find(f".//{W}showingPlcHdr") is None and new[2].find(f".//{W}tag") is not None
    assert order(new[3]) == ["New text ", "commentRangeStart", "remarked", "commentRangeEnd",
                             "commentReference"]


@pytest.mark.parametrize("typed, expected", [
    ("one more two three", ["one more ", "footnoteReference", "two three"]),
    ("one two, three", ["one ", "footnoteReference", "two, three"]),
    ("one1 two three3", ["one1 ", "footnoteReference", "two three3"]),
    ("two three", ["footnoteReference", "two three"]), ("one ", ["one ", "footnoteReference"]),
    ("", ["footnoteReference"])])
def test_a_mark_inside_a_run_keeps_its_place_in_it(tmp_path, typed, expected):
    data = _doc('<w:p><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">one </w:t>'
                '<w:footnoteReference w:id="1"/><w:t>two three</w:t></w:r></w:p>')
    model = opened(data, tmp_path)
    (run,) = blocks(model)[0]["runs"]
    run["text"] = typed
    after, lost = save(data, model)
    (line,) = body(after)[0]
    assert lost == () and order(line) == expected and line.find(f"{W}rPr/{W}b") is not None


@pytest.mark.parametrize("typed, around", [
    (["Before  After"], ["Before ", "drawing", " After"]),
    (["Way before  After", "Way before  and After all"],
     ["Way before ", "drawing", " and After all"]),
    ([" After"], ["drawing", " After"]), (["Before "], ["Before ", "drawing"])])
def test_a_picture_between_words_stays_between_them(tmp_path, typed, around):
    data = _letter()
    model = opened(data, tmp_path)
    for text in typed:
        type_into(next(b for b in blocks(model) if b["id"] == "paragraph-4"), text)
    after, lost = save(data, model)
    assert lost == ()
    if around[0] + around[-1] == "Before  After":
        assert after == data
    place = body(after)[4]
    assert order(place) == around
    drawing = place.find(f".//{W}drawing")
    # What its author wrote for people who cannot see it stays as well.
    assert drawing[0].find("{*}docPr").get("descr") == "The author's own words"


# ---- fields ------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, expected", [
    ("Page 1 of 3", ["Page ", "begin", "separate", "1", "end", " of 3"]),
    ("Sheet 1", ["Sheet ", "begin", "separate", "1", "end"]),
    ("Page no. 1", ["Page no. ", "begin", "separate", "1", "end"])])
@pytest.mark.parametrize("place", ["header", "body"])
def test_text_typed_beside_a_page_number_leaves_it_a_page_number(tmp_path, typed, expected, place):
    line = "<w:p>" + _r("Page ") + _field(_r("1", "<w:b/>")) + "</w:p>"
    data = _doc(line, header=line)
    model = opened(data, tmp_path)
    section = model["sections"][0]
    block = (section["header"]["paragraphs"] if place == "header" else section["blocks"])[0]
    # The runs of the field's own characters have nothing to show.
    assert [run["text"] for run in block["runs"]] == ["Page ", "1"]
    type_into(block, typed)
    after, lost = save(data, model)
    assert lost == ()
    name = "word/document.xml" if place == "body" else next(n for n in parts(after) if "header" in n)
    same_parts(data, after, name)
    pieces = [e.text if e.tag == W + "t" else e.get(W + "fldCharType") for e in
              etree.fromstring(parts(after)[name]).iter(W + "t", W + "fldChar") if e.text or len(e.attrib)]
    assert pieces == expected


@pytest.mark.parametrize("line, run, typed, expected", [
    # A simple field, whose result is inside it.
    ('<w:fldSimple w:instr=" PAGE ">' + _r("1") + "</w:fldSimple>", 0, "- 1 -", ["- ", "|1|", " -"]),
    # One field in the result of another: beside both.
    (_field(_r("a") + _field(_r("b"))), 1, "b!", ["|a|b|", "!"]),
    (_field(_r("a") + _field(_r("b"))), 0, "!a", ["!", "|a|b|"]),
    # A result that is typed over stays the result.
    (_field(_r("1")), 0, "2", ["|2|"]),
    # Nothing can stand beside a field that begins in a run with other text.
    ('<w:r><w:t>No </w:t><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>PAGE</w:instrText>'
     '</w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>' + _r("1")
     + '<w:r><w:fldChar w:fldCharType="end"/></w:r>', 1, "= 1", ["No |= 1|"])])
def test_where_text_at_a_fields_edge_goes(tmp_path, line, run, typed, expected):
    data = _doc("<w:p>" + line + "</w:p>")
    model = opened(data, tmp_path)
    block = blocks(model)[0]
    filled = [r for r in block["runs"] if r["text"]]
    filled[run]["text"] = typed
    after, lost = save(data, model)
    assert lost == ()
    marked = []
    for e in body(after)[0].iter(W + "t", W + "fldChar", W + "fldSimple"):
        if e.tag == W + "t":
            marked.append(e.text)
        elif e.tag == W + "fldSimple":
            e.append(etree.Element(W + "fldChar"))
            marked.append("|")
        elif e.get(W + "fldCharType") != "separate":
            marked.append("|")
    joined = "".join(marked)
    while "||" in joined:
        joined = joined.replace("||", "|")
    assert joined == "".join(expected)


# ---- tables ------------------------------------------------------------------------------

def _tc(text: str, props: str = "") -> str:
    return f"<w:tc><w:tcPr>{props}</w:tcPr><w:p>{_r(text) if text else ''}</w:p></w:tc>"


ACROSS, DOWN, ON = '<w:gridSpan w:val="2"/>', '<w:vMerge w:val="restart"/>', "<w:vMerge/>"
MERGED = ('<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr><w:tblGrid><w:gridCol w:w="99"/>'
          '<w:gridCol w:w="98"/><w:gridCol w:w="97"/></w:tblGrid>'
          "<w:tr>" + _tc("both", ACROSS + DOWN) + _tc("c1") + "</w:tr>"
          "<w:tr>" + _tc("", ACROSS + ON) + _tc("down", DOWN) + "</w:tr>"
          "<w:tr>" + _tc("across", ACROSS) + _tc("", ON) + "</w:tr>"
          '<w:tr><w:trPr><w:gridBefore w:val="1"/></w:trPr>' + _tc("b4") + _tc("c4") + "</w:tr></w:tbl>")


def table_shape(block: dict) -> list:
    return [(row["grid_before"], [("|".join(text_of(p) for p in cell["paragraphs"]),
                                   cell["column_span"], cell["row_span"]) for cell in row["cells"]])
            for row in block["rows"]]


def test_a_merged_cell_is_shown_once_and_stays_merged(tmp_path):
    data = _doc(MERGED)
    model = opened(data, tmp_path)
    table = blocks(model)[0]
    assert table_shape(table) == [(0, [("both", 2, 2), ("c1", 1, 1)]), (0, [("down", 1, 2)]),
                                  (0, [("across", 2, 1)]), (1, [("b4", 1, 1), ("c4", 1, 1)])]
    for row, cell, text in ((0, 0, "new both"), (1, 0, "new down"), (2, 0, "new across")):
        type_into(table["rows"][row]["cells"][cell]["paragraphs"][0], text)
    after, lost = save(data, model)
    assert lost == ()
    old, new = body(data)[0], body(after)[0]
    assert [e.text for e in new.iter(W + "t")] == ["new both", "c1", "new down", "new across", "b4", "c4"]
    for element in (old, new):
        for text in list(element.iter(W + "t")):
            text.getparent().remove(text)
    assert canon(old) == canon(new)

    path = tmp_path / "merged.docx"
    path.write_bytes(after)
    assert office_convert.document_text(path).text.split("Table 1:\n")[1].splitlines() == [
        "new both |  | c1", " |  | new down", "new across |  | ", " | b4 | c4"]
    page = office_convert.convert(path, "word", want="html").data.decode()
    assert '<td colspan="2" rowspan="2">new both</td><td>c1</td></tr><tr><td colspan="1" rowspan="2">' \
        'new down</td></tr><tr><td colspan="2" rowspan="1">new across</td></tr><tr><td></td>' in page


def test_the_former_layout_of_a_tracked_change_is_not_the_layout(tmp_path):
    """The properties a cell or row had before a tracked change stand inside its present ones."""
    was = ('<w:tcPrChange w:id="1" w:author="Alice"><w:tcPr>' + ACROSS + DOWN + "</w:tcPr></w:tcPrChange>")
    row = ('<w:trPr><w:trPrChange w:id="2" w:author="Alice"><w:trPr><w:gridBefore w:val="2"/></w:trPr>'
           "</w:trPrChange></w:trPr>")
    data = _doc(f"<w:tbl><w:tblPr/><w:tblGrid/><w:tr>{row}{_tc('a', was)}{_tc('b')}</w:tr>"
                f"<w:tr>{_tc('c')}{_tc('d')}</w:tr></w:tbl>")
    model = opened(data, tmp_path)
    assert table_shape(blocks(model)[0]) == [(0, [("a", 1, 1), ("b", 1, 1)]), (0, [("c", 1, 1), ("d", 1, 1)])]
    type_into(blocks(model)[0]["rows"][0]["cells"][0]["paragraphs"][0], "A")
    after, lost = save(data, model)
    assert lost == () and [e.text for e in body(after)[0].iter(W + "t")] == ["A", "b", "c", "d"]
    assert len(list(body(after)[0].iter(W + "tcPrChange", W + "trPrChange"))) == 2


def test_typing_in_a_cell_changes_only_its_paragraph(tmp_path):
    cell = ("<w:tc><w:tcPr/><w:p>" + _r("first ", "<w:b/>") + _r("line") + "</w:p><w:p>"
            + _r("second") + FOOTNOTE + "</w:p></w:tc>")
    data = _doc(f"<w:tbl><w:tblPr/><w:tblGrid/><w:tr>{cell}{_tc('x')}</w:tr></w:tbl>")
    model = opened(data, tmp_path)
    type_into(blocks(model)[0]["rows"][0]["cells"][0]["paragraphs"][0], "first long line")
    after, lost = save(data, model)
    assert lost == ()
    (old1, *old), (new1, *new) = (list(body(d)[0].iter(W + "p")) for d in (data, after))
    assert shown(new1) == "first long line" and [canon(p) for p in old] == [canon(p) for p in new]
    assert new1[0].find(f"{W}rPr/{W}b") is not None


def test_a_table_whose_cells_changed_is_written_anew_and_counts_as_a_loss(tmp_path):
    data = _doc(MERGED)
    model = opened(data, tmp_path)
    table = blocks(model)[0]
    table["rows"].append({"id": "new", "cells": [{"id": "n", "paragraphs": [new_paragraph("np", "added")]}]})
    after, lost = save(data, model)
    assert lost == ("content_left_out",)
    assert table_shape(blocks(opened(after, tmp_path))[0]) == [
        (0, [("both", 2, 2), ("c1", 1, 1)]), (0, [("down", 1, 2)]), (0, [("across", 2, 1)]),
        (0, [("", 1, 1), ("b4", 1, 1), ("c4", 1, 1)]), (0, [("added", 1, 1), ("", 1, 1), ("", 1, 1)])]


# ---- what is deleted ---------------------------------------------------------------------

def test_a_row_that_begins_elsewhere_is_a_changed_table(tmp_path):
    data = _doc(MERGED)
    model = opened(data, tmp_path)
    blocks(model)[0]["rows"][-1]["grid_before"] += 1
    after, lost = save(data, model)
    assert lost == ("content_left_out",)
    assert table_shape(blocks(opened(after, tmp_path))[0]) != table_shape(blocks(opened(data, tmp_path))[0])


def test_a_cell_still_ends_with_a_paragraph_when_its_last_goes(tmp_path):
    """Word opens no file with a cell that ends otherwise, here with a table in it."""
    inner = f"<w:tbl><w:tblPr/><w:tblGrid/><w:tr>{_tc('nested')}</w:tr></w:tbl>"
    data = _doc(f"<w:tbl><w:tblPr/><w:tblGrid/><w:tr>{_tc('one').replace('</w:tc>', inner)}<w:p>"
                f"{_r('last')}</w:p></w:tc></w:tr></w:tbl>")
    model = opened(data, tmp_path)
    assert text_of(blocks(model)[0]["rows"][0]["cells"][0]["paragraphs"].pop()) == "last"
    after, _ = save(data, model)
    assert [e.tag[len(W):] for e in next(body(after)[0].iter(W + "tc"))] == ["tcPr", "p", "tbl", "p"]


def test_a_small_model_makes_no_huge_table():
    """Every row is filled up to the width of the table, so one wide or tall cell would cost its
    size once for each row."""
    wide = {"id": "", "column_span": 10 ** 9, "row_span": 10 ** 9, "paragraphs": [new_paragraph("p", "wide")]}
    rows = [{"id": "", "cells": [wide] * 100}, *([{"id": "", "cells": [], "grid_before": 10 ** 9}] * 99)]
    document = {"sections": [{"id": "s", "blocks": [{"id": "t", "type": "table", "rows": rows}]}]}
    after, _ = office_convert.save_word(b"", json.dumps(document).encode())
    made = list(body(after)[0].iter(W + "tr"))
    assert len(made) == 100 and shown(made[0]) == "wide" * 100
    assert max(len(list(row.iter(W + "tc"))) for row in made[1:]) <= 63
    assert len(list(body(after)[0].iter(W + "gridCol"))) == 63 + 99


_BY = 'w:id="3" w:author="Alice"'
INS = f"<w:ins {_BY}>" + _r("inserted") + "</w:ins>"
FIELD = f'<w:fldSimple w:instr=" DATE ">{_r("today")}</w:fldSimple>'
TAGGED = f'<w:smartTag w:element="place">{_r("Berlin")}</w:smartTag>'
_MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
RETOUCHED = f"<w:r><w:rPr><w:b/><w:rPrChange {_BY}><w:rPr/></w:rPrChange></w:rPr><w:t>new look</w:t></w:r>"
DRAWN = PICTURE[len("<w:r>"):-len("</w:r>")]
_WPS = 'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
_WPG = 'xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"'


def _drawing(*things: str) -> str:
    """A drawing of these things, more than one as a group."""
    held = things[0] if len(things) == 1 else (
        f"<wpg:wgp {_WPG}><wpg:cNvGrpSpPr/><wpg:grpSpPr/>" + "".join(things) + "</wpg:wgp>")
    start, end = DRAWN.index("<pic:pic"), DRAWN.index("</a:graphicData>")
    return DRAWN[:start] + held + DRAWN[end:]


PIC = DRAWN[DRAWN.index("<pic:pic"):DRAWN.index("</a:graphicData>")]
SHAPE = (f"<wps:wsp {_WPS}><wps:txbx><w:txbxContent><w:p><w:r><w:t>BOXED</w:t></w:r></w:p>"
         "</w:txbxContent></wps:txbx></wps:wsp>")


# Two frames in one drawing, each with a description of its own.
_BOX_FRAME = _drawing(SHAPE).replace("The author's own words", "of the box")
TWO_FRAMES = DRAWN.replace("</w:drawing>", _BOX_FRAME[len("<w:drawing>"):])


def _versions(*choice: str, fallback: str = "") -> str:
    return (f"<w:r><mc:AlternateContent {_MC}><mc:Choice Requires=\"wps\">" + "".join(choice)
            + f"</mc:Choice><mc:Fallback>{fallback}</mc:Fallback></mc:AlternateContent></w:r>")


DELETED = {
    "text_box": (TEXT_BOX, "content_left_out"),
    "text_box_of_two_kinds": (f"<w:r><mc:AlternateContent {_MC}><mc:Choice><w:p>{_r('boxed')}</w:p>"
                              "</mc:Choice></mc:AlternateContent></w:r>", "content_left_out"),
    "footnote": (FOOTNOTE, "content_left_out"),
    "symbol": ('<w:r><w:sym w:font="Wingdings" w:char="F04A"/></w:r>', "content_left_out"),
    "shape": ("<w:r><w:drawing/></w:r>", "content_left_out"),
    "formula": ("<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>", "content_left_out"),
    "text_cut_by_a_comment": ("<w:r><w:t>a<!-- x -->b</w:t></w:r>", "content_left_out"),
    "field_without_text": (_field(""), "content_left_out"),
    "simple_field_without_text": ('<w:fldSimple w:instr=" PAGE "/>', "content_left_out"),
    "commented": (COMMENTED, "comments"),
    "inserted": (INS, "tracked_changes"),
    "deleted": (f"<w:del {_BY}><w:r><w:delText>was</w:delText></w:r></w:del>", "tracked_changes"),
    "moved_from": (f"<w:moveFrom {_BY}>{_r('was')}</w:moveFrom>", "tracked_changes"),
    "moved_to": (f"<w:moveTo {_BY}>{_r('is')}</w:moveTo>", "tracked_changes"),
    "another_prefix": (f'<v:ins xmlns:v="{W[1:-1]}" v:id="1" v:author="Alice">{_r("x")}</v:ins>',
                       "tracked_changes"),
    "format_changed": (RETOUCHED, "tracked_changes"),
    "numbering_changed": ('<w:r><w:fldChar w:fldCharType="begin"><w:numberingChange w:id="7"/></w:fldChar>'
                          '<w:fldChar w:fldCharType="separate"/><w:t>1</w:t><w:fldChar '
                          'w:fldCharType="end"/></w:r>', "tracked_changes"),
    **{name: (f"<w:{name} w:id='7'/>", "tracked_changes") for name in (
        "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
        "customXmlInsRangeStart", "customXmlInsRangeEnd", "customXmlDelRangeStart",
        "customXmlDelRangeEnd", "customXmlMoveFromRangeStart", "customXmlMoveFromRangeEnd",
        "customXmlMoveToRangeStart", "customXmlMoveToRangeEnd")},
    "a_later_versions_change": ('<x:conflictIns xmlns:x="http://schemas.microsoft.com/office/word/2010/'
                                f'wordml" {_BY}>{_r("  ")}</x:conflictIns>', "content_left_out tracked_changes"),
    # Whatever is not read and is no mark counts, whether it has words or not.
    "part_of_another_file": ('<w:subDoc r:id="rImg"/>', "content_left_out"),
    "ink": ('<w:contentPart r:id="rImg"/>', "content_left_out"),
    "versions_beside_the_text": (f"<mc:AlternateContent {_MC}><mc:Choice/></mc:AlternateContent>",
                                 "content_left_out"),
    "empty_formula": ("<m:oMath/>", "content_left_out"),
    "nobodys": ('<x:ins xmlns:x="urn:other"/>', "content_left_out"),
    "nobodys_in_a_link": (f'<w:hyperlink r:id="rLink">{_r("x")}<x:y xmlns:x="urn:other"/></w:hyperlink>',
                          "content_left_out"),
    "other_direction": (f'<w:bdo w:val="rtl">{_r("turned")}</w:bdo>', "content_left_out"),
    "group": (f"<w:r>{_drawing(PIC, SHAPE)}</w:r>", "content_left_out"),
    "text_box_beside_a_picture": (f"<w:r>{TWO_FRAMES}</w:r>", "content_left_out"),
    "linked_picture": (PICTURE.replace("r:embed", "r:link"), "content_left_out"),
    # What the editor showed, the person saw go.
    "link": (LINK, ""), "content_control": (CONTROL, ""), "field": (_field(_r("7")), ""),
    "simple_field": (FIELD, ""), "smart_tag": (TAGGED, ""), "picture": (PICTURE, ""),
    "nothing": ("", ""),
    "blank_holders": ('<w:bdo w:val="rtl"/><w:customXml w:element="x"><w:customXmlPr/></w:customXml>'
                      '<w:permStart w:id="8" w:edGrp="everyone"/><w:permEnd w:id="8"/>', ""),
    "group_of_pictures": (f"<w:r>{_drawing(PIC, PIC)}</w:r>", ""),
    "written_out": (f"<!-- <w:ins {_BY}/> -->", ""),
    "blank_link": ('<w:hyperlink r:id="rLink"><w:r><w:t> </w:t></w:r></w:hyperlink>', ""),
    "marks_and_breaks": ('<w:bookmarkStart w:id="1" w:name="x"/><w:r><w:noBreakHyphen/><w:tab/><w:br/>'
                         '<w:softHyphen/><w:lastRenderedPageBreak/></w:r><w:bookmarkEnd w:id="1"/>'
                         '<w:proofErr w:type="spellEnd"/><w:sdt><w:sdtPr/><w:sdtContent/></w:sdt>', ""),
}


@pytest.mark.parametrize("place", ["body", "cell"])
@pytest.mark.parametrize("inside, code", DELETED.values(), ids=list(DELETED))
def test_what_the_editor_does_not_show_is_named_when_it_is_deleted(tmp_path, inside, code, place):
    """In a paragraph, and in a table that goes as a whole."""
    gone = "<w:p>" + _r("goes") + inside + "</w:p>"
    if place == "cell":
        gone = f"<w:tbl><w:tblPr/><w:tblGrid/><w:tr><w:tc><w:tcPr/>{gone}</w:tc></w:tr></w:tbl>"
        # A table shows no pictures.
        code = "content_left_out" if not code and "<pic:pic" in inside else code
    data = _doc("<w:p>" + _r("stays") + "</w:p>", gone)
    model = opened(data, tmp_path)
    type_into(paragraph(model, "stays"), "stays here")
    after, lost = save(data, model)
    assert lost == () and canon(body(after)[1]) == canon(body(data)[1])
    model["sections"][0]["blocks"] = blocks(model)[:1]
    after, lost = save(data, model)
    assert lost == tuple(code.split()) and "goes" not in map(shown, body(after))


@pytest.mark.parametrize("hidden", [
    _tc("").replace("<w:p>", "<w:tbl><w:tblPr/><w:tblGrid/><w:tr>" + _tc("nested") + "</w:tr></w:tbl><w:p>"),
    _tc("").replace("<w:p>", f"<w:sdt><w:sdtContent><w:p>{_r('held')}</w:p></w:sdtContent></w:sdt><w:p>"),
    "</w:tr><w:tr>" + _tc("below", ON),
    _tc("").replace("<w:p>", '<w:altChunk r:id="rImg"/><w:p>'),
    _tc("") + '<x:y xmlns:x="urn:other"/>',
], ids=["table_in_a_cell", "control_in_a_cell", "text_below_a_merge", "file_in_a_cell", "beside_a_cell"])
def test_what_a_table_hides_is_named_when_it_is_deleted(tmp_path, hidden):
    data = _doc("<w:tbl><w:tblPr/><w:tblGrid/><w:tr>" + (_tc("top", DOWN) if "below" in hidden else "")
                + hidden + "</w:tr></w:tbl>")
    model = opened(data, tmp_path)
    assert not any(word in json.dumps(blocks(model)) for word in ("nested", "held", "below"))
    model["sections"][0]["blocks"] = blocks(model)[1:]
    assert save(data, model)[1] == ("content_left_out",)


@pytest.mark.parametrize("table", [
    "<w:tblPr><w:tblPrChange w:id='7'><w:tblPr/></w:tblPrChange></w:tblPr><w:tblGrid/><w:tr>|</w:tr>",
    "<w:tblPr/><w:tblGrid/><w:tr><w:trPr><w:trPrChange w:id='7'><w:trPr/></w:trPrChange></w:trPr>|</w:tr>",
    "<w:tblPr/><w:tblGrid/><w:tr><w:tblPrEx><w:tblPrExChange w:id='7'/></w:tblPrEx>|</w:tr>",
    *(f"<w:tblPr/><w:tblGrid/><w:tr>|{_tc('x', mark)}</w:tr>"
      for mark in ("<w:cellIns w:id='7'/>", "<w:cellDel w:id='7'/>", "<w:cellMerge w:id='7'/>",
                   "<w:tcPrChange w:id='7'/>")),
    f"<w:tblPr/><w:tblGrid/><w:tr>{_tc('x')}</w:tr>".replace(
        "<w:p>", "<w:p><w:pPr><w:pPrChange w:id='7'><w:pPr/></w:pPrChange></w:pPr>"),
], ids=["table", "row", "exception", "cellIns", "cellDel", "cellMerge", "cell", "paragraph"])
def test_a_tracked_change_of_a_table_is_named_when_it_is_deleted(tmp_path, table):
    """Each kind by its name: a program that leaves the author out still recorded a change."""
    model = opened(data := _doc(f"<w:tbl>{table.replace('|', _tc('own'))}</w:tbl>"), tmp_path)
    model["sections"][0]["blocks"] = blocks(model)[1:]
    assert save(data, model)[1] == ("tracked_changes",)


@pytest.mark.parametrize("before, code", [
    ("<w:tblGrid><w:gridCol w:w='900'/><w:gridCol w:w='700'/></w:tblGrid>", ()), ("", ()), ("<w:tblGrid/>", ()),
    ("<w:tblGrid><w:gridCol w:w='800'/><w:gridCol w:w='800'/></w:tblGrid>", ("tracked_changes",)),
    ("<w:tblGrid><w:gridCol w:w='900'/></w:tblGrid>", ("tracked_changes",)),
], ids=["the_same", "without_a_grid", "an_empty_grid", "other_widths", "a_column_less"])
def test_a_kept_grid_is_a_tracked_change_when_it_differs(tmp_path, before, code):
    """Google Docs writes one into every table without a change; a real one names no author."""
    data = _doc("<w:tbl><w:tblPr/><w:tblGrid><w:gridCol w:w='900'/><w:gridCol w:w='700'/><w:tblGridChange "
                f"w:id='0'>{before}</w:tblGridChange></w:tblGrid><w:tr>{_tc('own')}{_tc('two')}</w:tr></w:tbl>")
    model = opened(data, tmp_path)
    model["sections"][0]["blocks"] = blocks(model)[1:]
    assert save(data, model)[1] == code


def test_text_beside_a_field_does_not_repeat_a_recorded_change(tmp_path):
    """It takes the format of the field's text, whose change it is not part of."""
    data = _doc("<w:p>" + _field(RETOUCHED) + "</w:p>")
    model = opened(data, tmp_path)
    type_into(blocks(model)[0], "a new look b")
    after, _ = save(data, model)
    line = body(after)[0]
    assert shown(line) == "a new look b" and len(list(line.iter(W + "rPrChange"))) == 1
    assert len(list(line.iter(W + "b"))) == 3


def test_the_record_of_a_changed_format_stays_when_its_words_are_typed_over(tmp_path):
    data = _doc("<w:p>" + _r("words ") + RETOUCHED + "</w:p>")
    model = opened(data, tmp_path)
    blocks(model)[0]["runs"].pop()
    after, lost = save(data, model)
    assert lost == () and shown(body(after)[0]) == "words "
    assert body(after)[0].find(f".//{W}rPrChange") is not None


FILLED = (f'<wps:wsp {_WPS}><wps:spPr><a:blipFill xmlns:a="http://schemas.openxmlformats.org/drawingml/'
          '2006/main"><a:blip r:embed="rImg"/></a:blipFill></wps:spPr></wps:wsp>')
OLD_DRAWING = '<w:pict><v:shape><v:imagedata r:id="rImg"/></v:shape></w:pict>'


@pytest.mark.parametrize("held, pictures, left", [
    (f"<w:r>{DRAWN}</w:r>", 1, []), (_versions(DRAWN, fallback=OLD_DRAWING), 1, []),
    (_versions(DRAWN, DRAWN), 2, ["AlternateContent", "drawing", "inline", "pic"]),
    (_versions(DRAWN, _drawing(SHAPE)), 1, ["AlternateContent", "drawing", "inline", "txbxContent"]),
    (f"<w:r>{TWO_FRAMES}</w:r>", 1, ["drawing", "inline", "txbxContent"]),
    (f"<w:r>{_drawing(PIC, SHAPE)}</w:r>", 1, ["drawing", "inline", "txbxContent"]),
    (f"<w:r>{_drawing(PIC, PIC)}</w:r>", 2, ["drawing", "inline", "pic"]),
    (_versions(_drawing(SHAPE.replace("</w:t></w:r>", f"</w:t></w:r><w:r>{DRAWN}</w:r>"))), 1,
     ["AlternateContent", "drawing", "inline", "txbxContent"]),
    (f"<w:r>{_drawing(FILLED)}</w:r>", 1, ["drawing", "inline"]),
], ids=["alone", "in_two_versions", "beside_a_picture", "beside_a_text_box", "in_another_frame", "in_a_group",
        "in_a_group_of_pictures", "in_a_text_box", "as_a_filling"])
def test_only_the_deleted_picture_goes(tmp_path, held, pictures, left):
    """What is drawn beside it was not deleted, whether the editor shows it or not."""
    data = _doc("<w:p>" + _r("words") + held + "</w:p>")
    model = opened(data, tmp_path)
    images = [b for b in blocks(model) if b["type"] == "image"]
    assert len(images) == pictures
    model["sections"][0]["blocks"] = [b for b in blocks(model) if b is not images[0]]
    after, lost = save(data, model)
    (line, *_) = body(after)
    assert lost == () and shown(line) == "words" + "BOXED" * ("txbxContent" in left)
    assert [etree.QName(e).localname for e in line.iter("*") if etree.QName(e).localname in (
        "AlternateContent", "drawing", "inline", "pic", "txbxContent")] == left
    assert len([n for n in parts(after) if "media" in n]) == pictures - 1
    assert len([b for b in blocks(opened(after, tmp_path)) if b["type"] == "image"]) == pictures - 1


@pytest.mark.parametrize("names, goes", [
    ('<w:pPr><w:jc w:val="center"/></w:pPr>', False), ('<w:subDoc r:id="center"/>', None),
    ('<w:r><w:pict><v:imagedata xmlns:o="urn:schemas-microsoft-com:office:office" o:relid="center"/>'
     "</w:pict></w:r>", True), (LINK, True)],
    ids=["another_value", "the_styles", "an_old_picture", "a_link"])
def test_a_deleted_paragraph_takes_only_the_parts_that_were_its_own(tmp_path, names, goes):
    """The names of a file's relations are free: one may read like any other value, and a
    paragraph may name one of the document's own, such as the styles (``goes`` None)."""
    doc = docx.Document(io.BytesIO(_doc("<w:p>" + _r("stays") + "</w:p>", f"<w:p>{names}{_r('goes')}</w:p>")))
    rels = doc.part.rels
    kind = RT.STYLES if goes is None else RT.IMAGE
    rel = rels.pop(next(rel_id for rel_id, rel in rels.items() if rel.reltype == kind))
    rels.add_relationship(kind, rel.target_part, "center")
    data = _bytes(doc)
    model = opened(data, tmp_path)
    model["sections"][0]["blocks"] = [b for b in blocks(model) if not text_of(b).endswith("goes")]
    after, _ = save(data, model)
    assert "goes" not in "".join(map(shown, body(after))) and parts(after)["word/styles.xml"]
    named = b'"rLink"' if names == LINK else b'"center"'
    assert (named in parts(after)["word/_rels/document.xml.rels"]) is not bool(goes)


def test_a_deleted_picture_takes_the_photo_word_keeps_beside_it(tmp_path):
    """Word stores the picture before an artistic effect a second time, as a part of its own."""
    effect = ('<a:blip r:embed="rImg"><a:extLst><a:ext uri="{BEBA8EAE}"><a14:imgProps xmlns:a14="http://'
              'schemas.microsoft.com/office/drawing/2010/main"><a14:imgLayer r:embed="rPhoto"/>'
              "</a14:imgProps></a:ext></a:extLst></a:blip>")
    doc = docx.Document(io.BytesIO(_doc("<w:p>" + PICTURE.replace('<a:blip r:embed="rImg"/>', effect) + "</w:p>")))
    photo = Part(PackURI("/word/media/hdphoto1.wdp"), "image/vnd.ms-photo", b"PHOTO", doc.part.package)
    doc.part.rels.add_relationship("http://schemas.microsoft.com/office/2007/relationships/hdphoto", photo, "rPhoto")
    data = _bytes(doc)
    assert "word/media/hdphoto1.wdp" in parts(data)
    model = opened(data, tmp_path)
    model["sections"][0]["blocks"] = [b for b in blocks(model) if b["type"] != "image"]
    after, lost = save(data, model)
    assert lost == () and not [name for name in parts(after) if "media" in name]


@pytest.mark.parametrize("place", ["body", "cell", "header"])
@pytest.mark.parametrize("inside, text", [(LINK, "a link"), (CONTROL, "click here"), (FIELD, "today"),
                                          (TAGGED, "Berlin"), (_field(_r("7")), "7")],
                         ids=["link", "content_control", "simple_field", "smart_tag", "field"])
def test_text_held_by_a_link_control_or_field_is_shown_and_can_be_edited_around(
        tmp_path, inside, text, place):
    line = "<w:p>" + _r("words ") + inside + "</w:p>"
    data = _doc("<w:p/>", header=line) if place == "header" else _doc(
        line if place == "body" else
        f"<w:tbl><w:tblPr/><w:tblGrid/><w:tr><w:tc><w:tcPr/>{line}</w:tc></w:tr></w:tbl>")
    model = opened(data, tmp_path)
    block = model["sections"][0]["header"]["paragraphs"][0] if place == "header" else blocks(model)[0]
    block = block["rows"][0]["cells"][0]["paragraphs"][0] if place == "cell" else block
    assert text_of(block) == "words " + text
    type_into(block, "new words " + text)
    after, lost = save(data, model)

    def line_of(package):
        name = next((name for name in parts(package) if name.startswith("word/header")), "") \
            if place == "header" else "word/document.xml"
        return list(next(p for p in etree.fromstring(parts(package)[name]).iter(W + "p") if len(p)))

    (first, *rest), (_, *before) = line_of(after), line_of(data)
    assert lost == () and shown(first) == "new words " and [*map(canon, rest)] == [*map(canon, before)]


@pytest.mark.parametrize("inside, code", [
    DELETED[name] for name in ("footnote", "commented", "inserted", "picture", "nothing")])
def test_deleting_a_paragraph_says_what_went_with_it(lane, tmp_path, inside, code):
    data = _doc("<w:p>" + _r("stays") + "</w:p>", "<w:p>" + _r("goes") + inside + "</w:p>")
    model = opened(data, tmp_path)
    model["sections"][0]["blocks"] = blocks(model)[:1] + blocks(model)[-1:]
    if blocks(model)[-1]["id"].startswith(("image-1", "paragraph-1")):
        model["sections"][0]["blocks"] = blocks(model)[:1]
    after, lost = save(data, model)
    assert lost == ((code,) if code else ())
    assert [shown(e) for e in body(after)] == ["stays", ""][:len(body(after))]
    if inside == PICTURE:
        assert not [name for name in parts(after) if "media" in name]


def test_an_unsupported_block_stays_until_it_is_deleted(tmp_path):
    data = _doc("<w:p>" + _r("a") + "</w:p>", "<w:sdt><w:sdtContent><w:p>" + _r("contents")
                + "</w:p></w:sdtContent></w:sdt>", "<w:p>" + _r("b") + "</w:p>")
    model = opened(data, tmp_path)
    type_into(paragraph(model, "b"), "bb")
    after, lost = save(data, model)
    assert lost == () and [shown(e) for e in body(after)] == ["a", "contents", "bb", ""][:len(body(after))]
    model["sections"][0]["blocks"] = [b for b in blocks(model) if b["type"] != "unsupported"]
    after, lost = save(data, model)
    assert lost == ("unsupported_block",)
    assert "contents" not in [shown(e) for e in body(after)]


def test_an_undone_deletion_brings_the_hidden_content_back(tmp_path):
    data = _letter()
    model = opened(data, tmp_path)
    whole = copy.deepcopy(model)
    model["sections"][0]["blocks"] = [b for b in blocks(model) if b["id"] != "paragraph-1"]
    first, lost = save(data, model)
    assert lost == ("content_left_out",) and b"footnoteReference" not in parts(first)["word/document.xml"]
    type_into(paragraph(whole, "Dear"), "Dear Bob")
    second, lost = save(data, whole)
    assert lost == () and canon(body(second)[1]) == canon(body(data)[1])


def test_a_deleted_picture_leaves_the_file_unless_it_is_shown_elsewhere(tmp_path):
    line = "<w:p>" + _r("words") + PICTURE + "</w:p>"
    data = _doc(line, line)
    model = opened(data, tmp_path)
    kept = [b for b in blocks(model) if b["id"] != "image-0-1-0"]
    assert len(kept) == len(blocks(model)) - 1
    model["sections"][0]["blocks"] = kept
    after, lost = save(data, model)
    assert lost == () and len([n for n in parts(after) if "media" in n]) == 1
    assert order(body(after)[0]) == ["words"] and order(body(after)[1]) == ["words", "drawing"]
    model["sections"][0]["blocks"] = [b for b in kept if b["type"] != "image"]
    after, lost = save(data, model)
    assert lost == () and not [n for n in parts(after) if "media" in n]


def test_a_field_over_several_paragraphs_stays_whole_when_its_first_goes(tmp_path):
    """A table of contents begins in one paragraph and ends in another."""
    data = _doc('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>TOC</w:instrText>'
                '</w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>' + _r("One") + "</w:p>",
                "<w:p>" + _r("Two") + '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')
    model = opened(data, tmp_path)
    model["sections"][0]["blocks"] = [b for b in blocks(model) if text_of(b) != "One"]
    after, lost = save(data, model)
    assert lost == ()
    assert [e.get(W + "fldCharType") for e in body(after)[0].iter(W + "fldChar")] == ["begin", "separate"]
    assert [shown(e) for e in body(after)[:2]] == ["", "Two"]


# ---- styles and lists --------------------------------------------------------------------

def _without_lists() -> bytes:
    """A document with neither the list styles nor a heading, nor a part with list definitions."""
    doc = docx.Document(io.BytesIO(_doc("<w:p>" + _r("one") + "</w:p>", "<w:p>" + _r("two") + "</w:p>",
                                        "<w:p>" + _r("three") + "</w:p>")))
    for style in list(doc.styles):
        if style.name.startswith(("List", "Heading 1")):
            style.element.getparent().remove(style.element)
    for rel_id, rel in list(doc.part.rels.items()):
        if rel.reltype == RT.NUMBERING:
            doc.part.rels.pop(rel_id)
    return _bytes(doc)


def test_lists_and_headings_come_with_their_definitions(tmp_path):
    data = _without_lists()
    assert "word/numbering.xml" not in parts(data)
    model = opened(data, tmp_path)
    for text, fields in (("one", {"list_kind": "bullet"}), ("two", {"list_kind": "numbered"}),
                         ("three", {"style_name": "Heading 1"})):
        paragraph(model, text).update(fields)
    after, lost = save(data, model)
    assert lost == ()
    doc = docx.Document(io.BytesIO(after))
    assert [p.style.name for p in doc.paragraphs[:3]] == ["List Bullet", "List Number", "Heading 1"]
    numbering = doc.part.part_related_by(RT.NUMBERING)._element
    formats = []
    for p in doc.paragraphs[:2]:
        number = p.style.element.find(f".//{W}numId").get(W + "val")
        abstract = next(n for n in numbering.iterchildren(W + "num") if n.get(W + "numId") == number
                        ).find(W + "abstractNumId").get(W + "val")
        definition = next(a for a in numbering.iterchildren(W + "abstractNum")
                          if a.get(W + "abstractNumId") == abstract)
        formats.append(definition.find(f"{W}lvl/{W}numFmt").get(W + "val"))
        assert definition.find(f"{W}lvl/{W}pStyle").get(W + "val") == p.style.style_id
    assert formats == ["bullet", "decimal"]
    again = opened(after, tmp_path)
    assert [b["list_kind"] for b in blocks(again)[:3]] == ["bullet", "numbered", "none"]


def test_a_brought_list_does_not_touch_the_lists_that_are_there(tmp_path):
    doc = docx.Document()
    for name in ("List Bullet", "List Number"):
        element = doc.styles[name].element
        element.getparent().remove(element)
    first = doc.add_paragraph("mine")
    first._element.get_or_add_pPr().append(_xml('<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'))
    doc.add_paragraph("two")
    data = _bytes(doc)
    model = opened(data, tmp_path)
    paragraph(model, "two")["list_kind"] = "bullet"
    after, _ = save(data, model)
    old, new = (docx.Document(io.BytesIO(d)).part.numbering_part._element for d in (data, after))
    kept = {canon(e) for e in new}
    assert all(canon(e) in kept for e in old) and len(new) == len(old) + 2
    tags = [e.tag for e in new]
    assert tags == sorted(tags, key=lambda t: (t != W + "abstractNum", t != W + "num"))
    ids = [e.get(W + "numId") for e in new.iterchildren(W + "num")]
    assert len(ids) == len(set(ids)) and canon(body(after)[0]) == canon(body(data)[0])


def test_a_style_neither_side_knows_leaves_the_paragraph_as_it_is(tmp_path):
    data = _letter()
    model = opened(data, tmp_path)
    paragraph(model, "Dear")["style_name"] = "No Such Style"
    after, lost = save(data, model)
    assert lost == () and canon(body(after)[0]) == canon(body(data)[0])


def test_only_the_changed_format_is_written(tmp_path):
    data = _doc("<w:p>" + _r("a", '<w:rFonts w:asciiTheme="minorHAnsi"/><w:sz w:val="30"/><w:lang '
                             'w:val="de-DE"/>') + "</w:p>")
    model = opened(data, tmp_path)
    blocks(model)[0]["runs"][0]["bold"] = True
    after, _ = save(data, model)
    props = body(after)[0].find(f".//{W}rPr")
    assert {e.tag[len(W):] for e in props} == {"rFonts", "sz", "lang", "b"}
    blocks(model)[0]["runs"][0]["font_name"] = "Arial"
    blocks(model)[0]["runs"][0]["color"] = "not a color"
    after, _ = save(data, model)
    fonts = body(after)[0].find(f".//{W}rFonts")
    # The theme's font would stand above the chosen one.
    assert fonts.get(W + "ascii") == "Arial" and fonts.get(W + "asciiTheme") is None


# ---- sections ----------------------------------------------------------------------------

def _sections() -> bytes:
    doc = docx.Document()
    for index, width in enumerate((8_000_000, 6_000_000, 9_000_000)):
        section = doc.sections[0] if not index else doc.add_section(WD_SECTION.NEW_PAGE)
        section.page_width = width
        doc.add_paragraph(f"first {index}")
        doc.add_paragraph(f"last {index}")
    doc.sections[0].header.is_linked_to_previous = False
    doc.sections[0].header.paragraphs[0].text = "Header"
    # As Word has it: the break in the last paragraph, not in an empty one behind it.
    for holder in [p for p in doc.element.body.iterchildren(W + "p") if p.pPr is not None
                   and p.pPr.sectPr is not None]:
        holder.getprevious().get_or_add_pPr()._insert_sectPr(holder.pPr.sectPr)
        doc.element.body.remove(holder)
    return _bytes(doc)


def _widths(data: bytes) -> list:
    return [s.page_width for s in docx.Document(io.BytesIO(data)).sections]


@pytest.mark.parametrize("edit", ["behind", "delete", "table", "empty"])
def test_a_section_keeps_its_page_setup_whatever_its_last_paragraph_is(tmp_path, edit):
    data = _sections()
    model = opened(data, tmp_path)
    assert [[text_of(b) for b in s["blocks"]] for s in model["sections"]] == [
        [f"first {i}", f"last {i}"] for i in range(3)]
    middle = model["sections"][1]
    if edit == "behind":
        middle["blocks"].append(new_paragraph("new", "behind"))
    elif edit == "delete":
        middle["blocks"].pop()
    elif edit == "table":
        middle["blocks"].append({"id": "t", "type": "table", "rows": [
            {"id": "r", "cells": [{"id": "c", "paragraphs": [new_paragraph("cp", "cell")]}]}]})
    else:
        middle["blocks"] = []
    after, lost = save(data, model)
    assert lost == () and _widths(after) == _widths(data)
    texts = [[text_of(b) if "runs" in b else b["type"] for b in s["blocks"]]
             for s in opened(after, tmp_path)["sections"]]
    assert texts == [["first 0", "last 0"], {
        "behind": ["first 1", "last 1", "behind"], "delete": ["first 1"],
        "table": ["first 1", "last 1", "table", ""], "empty": [""]}[edit], ["first 2", "last 2"]]


def test_a_missing_or_unknown_section_keeps_its_text_and_counts_as_a_loss(tmp_path):
    data = _sections()
    model = opened(data, tmp_path)
    model["sections"][1]["id"] = "somewhere"
    after, lost = save(data, model)
    assert lost == ("content_left_out",) and _widths(after) == _widths(data)
    assert [shown(e) for e in body(after) if shown(e)] == [
        f"{word} {i}" for i in range(3) for word in ("first", "last")]


@pytest.mark.parametrize("edited", [[0], [2], [0, 1, 2]])
def test_a_continued_header_is_one_header(tmp_path, edited):
    data = _sections()
    model = opened(data, tmp_path)
    headers = [s["header"]["paragraphs"] for s in model["sections"]]
    assert headers[0] == headers[1] == headers[2] and text_of(headers[0][0]) == "Header"
    for index in edited:
        type_into(headers[index][0], "New Header")
    after, lost = save(data, model)
    assert lost == () and len([n for n in parts(after) if "header" in n]) == 1
    assert [text_of(s["header"]["paragraphs"][0]) for s in opened(after, tmp_path)["sections"]] == [
        "New Header"] * 3


def _own_section(index: int, header: str) -> dict:
    return {"id": f"section-{index}", "header": {"paragraphs": [new_paragraph("h", header)] if header else []},
            "footer": {"paragraphs": [new_paragraph("f", header)] if header else []},
            "blocks": [new_paragraph(f"b{index}", f"text {index}")]}


@pytest.mark.parametrize("opened_file", [False, True])
@pytest.mark.parametrize("headers", ["AB", "A ", " B", "AAB", "AB ", "ABA"])
def test_each_section_has_the_header_its_model_names(tmp_path, headers, opened_file):
    """In a new document, and in one that had none: a section without a header of its own shows
    the one before, so what is written into it would stand there too."""
    names = [name.strip() for name in headers]
    source = b""
    if opened_file:
        doc = docx.Document()
        for _ in names[1:]:
            doc.add_section(WD_SECTION.NEW_PAGE)
        source = _bytes(doc)
    after, lost = office_convert.save_word(source, json.dumps(
        {"sections": [_own_section(i, name) for i, name in enumerate(names)]}).encode())
    sections = docx.Document(io.BytesIO(after)).sections
    assert lost == () and [[p.text for p in s.header.paragraphs] for s in sections] == [[n] for n in names] \
        and [[p.text for p in s.footer.paragraphs] for s in sections] == [[n] for n in names]


def test_a_first_header_is_made_where_there_was_none(tmp_path):
    data = _doc("<w:p>" + _r("a") + "</w:p>")
    model = opened(data, tmp_path)
    model["sections"][0]["footer"]["paragraphs"] = [new_paragraph("f", "Page foot")]
    after, lost = save(data, model)
    assert lost == () and docx.Document(io.BytesIO(after)).sections[0].footer.paragraphs[0].text == "Page foot"


# ---- what comes from outside -------------------------------------------------------------

def test_a_block_named_twice_or_moved_is_never_lost_or_doubled_in_place(tmp_path):
    data = _letter()
    model = opened(data, tmp_path)
    model["sections"][0]["blocks"] = list(reversed(blocks(model))) + [copy.deepcopy(paragraph(model, "Dear")),
                                                                      next(b for b in blocks(model) if b["type"] == "image")]
    after, lost = save(data, model)
    texts = [shown(e) for e in body(after)]
    assert texts.count("Dear Alice") == 2 and lost == ()
    assert etree.tostring(body(after)[-2]).count(b"blip") >= 1
    # An id of another place (a header's paragraph) is a new paragraph in the text.
    model = opened(data, tmp_path)
    blocks(model)[0]["id"] = model["sections"][0]["header"]["paragraphs"][0]["id"]
    after, _ = save(data, model)
    assert shown(body(after)[0]) == "Dear Alice"
    assert any(b"Page " in part for name, part in parts(after).items() if "header" in name)


def test_control_characters_of_a_paste_are_left_out(tmp_path):
    data = _doc("<w:p>" + _r("a") + "</w:p>")
    model = opened(data, tmp_path)
    blocks(model)[0]["runs"][0]["text"] = "a\x00b\x0bc\ufffe\ud800d\r\ne"
    after, _ = save(data, model)
    assert text_of(blocks(opened(after, tmp_path))[0]) == "ab\ncd\ne"


@pytest.mark.parametrize("shape", ["paragraphs", "runs", "fields", "merged_rows"])
def test_four_times_the_document_costs_about_four_times_the_work(tmp_path, shape):
    """Opening and saving, in processor time of this process: a step that searches the whole
    document or paragraph again for each of its parts would take sixteen times."""
    import time

    def cost(count):
        made = {"paragraphs": lambda: "<w:p>" + _r("word") + "</w:p>", "runs": lambda: _r("word"),
                "fields": lambda: _field(_r("word")),
                "merged_rows": lambda: "<w:tr>" + _tc("", ON) + _tc("word") + "</w:tr>"}[shape]() * count
        wrap = {"paragraphs": "{}", "merged_rows": "<w:tbl><w:tblPr/><w:tblGrid/><w:tr>"
                + _tc("top", DOWN) + _tc("") + "</w:tr>{}</w:tbl>"}.get(shape, "<w:p>{}</w:p>")
        package = _doc()
        with zipfile.ZipFile(io.BytesIO(package)) as old:
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
                for name in old.namelist():
                    data = old.read(name)
                    if name == "word/document.xml":
                        data = data.replace(b"<w:body>", b"<w:body>" + wrap.format(made).encode())
                    new.writestr(name, data)
        best = []
        for _ in range(2):
            start = time.process_time()
            model = opened(out.getvalue(), tmp_path)
            for block in blocks(model):
                for line in [block] if shape != "merged_rows" else [
                        p for row in block.get("rows", ()) for cell in row["cells"] for p in cell["paragraphs"]]:
                    for run in line.get("runs", ()):
                        run["text"] = run["text"] and "new"
            after, lost = save(out.getvalue(), model)
            best.append(time.process_time() - start)
            assert lost == () and parts(after)["word/document.xml"].count(b">new<") >= count
        return min(best)

    assert cost(3_200) < 9 * cost(800)


def test_a_source_that_is_no_document_is_refused(lane):
    """It comes from outside like any file a person uploads, and passes the same checks."""
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600)
    for source, reason in ((ole + "EncryptedPackage".encode("utf-16-le") + bytes(600), "encrypted"),
                           (b"PK\x03\x04 no more", "invalid"), (b"text", "invalid")):
        with pytest.raises(OfficeFileUnreadable) as refused:
            office_convert.save_word(source, b'{"sections":[]}')
        assert refused.value.reason == reason


def test_a_save_that_could_not_be_opened_again_is_refused(tmp_path, monkeypatch):
    data = _letter()
    model = opened(data, tmp_path)
    type_into(paragraph(model, "Dear"), "Dear " + random.Random(1).randbytes(9_000).hex())
    monkeypatch.setitem(office_package.checked_office_bytes.__kwdefaults__, "max_bytes", len(data) + 1_000)
    with pytest.raises(OfficeFileUnreadable) as refused:
        save(data, model)
    assert refused.value.reason == "too_large"


def test_a_save_that_unpacks_to_more_than_is_opened_is_refused(tmp_path, monkeypatch):
    """What the editor does not show stays in the file, so the draft alone does not say how large
    it becomes. The file it was made of may still be opened."""
    data = _letter()
    model = opened(data, tmp_path)
    room = sum(map(len, parts(data).values())) + 5_000
    limits = office_package.checked_office_bytes.__kwdefaults__
    monkeypatch.setitem(limits, "max_unpacked_bytes", room)
    type_into(paragraph(model, "Dear"), "Dear Bob")
    assert save(data, model)[1] == ()
    type_into(paragraph(model, "Dear"), "Dear " + "Bob" * 5_000)
    with pytest.raises(OfficeFileUnreadable) as refused:
        save(data, model)
    assert refused.value.reason == "too_large"


def test_a_save_that_would_lose_a_word_is_refused(tmp_path, monkeypatch):
    """The last check before a paragraph is done: whatever went wrong, the text is the one typed."""
    data = _letter()
    model = opened(data, tmp_path)
    type_into(paragraph(model, "Dear"), "Dear Bob")
    monkeypatch.setattr(docx_export, "_replace_in_run", lambda *args: None)
    with pytest.raises(OfficeFileUnreadable, match="cannot be saved here"):
        save(data, model)


def test_the_description_of_a_picture_can_be_changed(tmp_path):
    data = _letter()
    model = opened(data, tmp_path)
    picture = next(b for b in blocks(model) if b["type"] == "image")
    assert picture["alt_text"] == "The author's own words"
    picture["alt_text"] = "New words"
    after, lost = save(data, model)
    assert lost == () and [p.get("descr") for p in body(after)[4].iter("{*}docPr")] == ["New words"]


def test_the_description_is_that_of_the_pictures_own_frame(tmp_path):
    box_first = _BOX_FRAME.replace("</w:drawing>", DRAWN[len("<w:drawing>"):])
    model = opened(_doc(f"<w:p>{_r('x')}<w:r>{box_first}</w:r></w:p>"), tmp_path)
    assert [b["alt_text"] for b in blocks(model) if b["type"] == "image"] == ["The author's own words"]


# ---- values python-docx does not know ----------------------------------------------------

# As LibreOffice 25 writes them: right-aligned, left-aligned, and both from right to left.
LIBREOFFICE = [f'<w:p><w:pPr><w:pStyle w:val="Normal"/><w:bidi w:val="{turned}"/><w:jc w:val="{side}"/>'
               f"<w:rPr></w:rPr></w:pPr><w:r><w:rPr></w:rPr><w:t>{text}</w:t></w:r></w:p>"
               for turned, side, text in ((0, "end", "a"), (0, "start", "b"), (1, "end", "c"),
                                          (1, "start", "d"))]


def test_a_document_of_libreoffice_opens_and_keeps_its_alignments(lane, tmp_path):
    data = _doc(*LIBREOFFICE)
    model = opened(data, tmp_path)
    assert [b["alignment"] for b in blocks(model)[:4]] == ["right", "left", "left", "right"]
    type_into(blocks(model)[0], "a new")
    blocks(model)[1]["alignment"] = "center"
    after, lost = save(data, model)
    assert lost == () and [p.find(f"{W}pPr/{W}jc").get(W + "val") for p in body(after)[:4]] == [
        "end", "center", "end", "start"]


@pytest.mark.parametrize("side", ["left", "right", "center", "justify"])
@pytest.mark.parametrize("turned", ["", "<w:bidi/>", '<w:bidi w:val="0"/>'])
def test_an_alignment_that_is_set_reads_back_the_same(tmp_path, side, turned):
    """In a paragraph from right to left, "left" in the file is where a line begins."""
    data = _doc(f'<w:p><w:pPr>{turned}<w:jc w:val="nonsense"/></w:pPr>{_r("x")}</w:p>')
    model = opened(data, tmp_path)
    turns = turned == "<w:bidi/>"
    assert blocks(model)[0]["alignment"] == ("right" if turns else "left")
    blocks(model)[0]["alignment"] = "center"
    data, _ = save(data, model)
    model = opened(data, tmp_path)
    blocks(model)[0]["alignment"] = side
    after, _ = save(data, model)
    assert blocks(opened(after, tmp_path))[0]["alignment"] == side
    if side in ("left", "right"):
        written = body(after)[0].find(f"{W}pPr/{W}jc").get(W + "val")
        assert (written == side) is not turns


@pytest.mark.parametrize("kind", ["both", "distribute", "thaiDistribute", "lowKashida"])
def test_every_kind_of_justified_text_is_shown_as_justified(tmp_path, kind):
    model = opened(_doc(f'<w:p><w:pPr><w:jc w:val="{kind}"/></w:pPr>{_r("x")}</w:p>'), tmp_path)
    assert blocks(model)[0]["alignment"] == "justify"


def _unknown(tag: str, value: str) -> str:
    """A document's first block with this value (None: without one) for a property."""
    prop = f"<w:{tag}/>" if value is None else f'<w:{tag} w:val="{value}"/>'
    if tag in ("gridSpan", "gridBefore"):
        return ("<w:tbl><w:tblPr/><w:tblGrid/><w:tr>" + (
            _tc("x", prop) if tag == "gridSpan" else f"<w:trPr>{prop}</w:trPr>{_tc('x')}") + "</w:tr></w:tbl>")
    if tag == "type":
        return f"<w:p><w:pPr><w:sectPr>{prop}</w:sectPr></w:pPr>{_r('x')}</w:p>"
    if tag in ("jc", "pStyle"):
        return f"<w:p><w:pPr>{prop}</w:pPr>{_r('x')}</w:p>"
    return f"<w:p>{_r('x', prop)}</w:p>"


@pytest.mark.parametrize("before", [
    *(_unknown(tag, value) for tag in ("jc", "b", "i", "u", "color", "sz", "highlight", "vertAlign",
                                       "gridSpan", "gridBefore", "type", "pStyle")
      for value in ("nonsense", "", "none", "10.5", None)),
    *(f'<w:p><w:pPr><w:sectPr><w:{tag}/></w:sectPr></w:pPr>{_r("x")}</w:p>' for tag in (
        'pgSz w:w="11906.5" w:h="16838.2"', *(f'pgMar w:{side}="56.7"' for side in (
            "top", "bottom", "left", "right")))),
    '<w:p><w:pPr><w:tabs><w:tab w:val="nonsense" w:pos="q"/></w:tabs></w:pPr>' + _r("x") + "</w:p>",
    _unknown("pStyle", "OddType"),
])
def test_an_unknown_value_keeps_no_document_from_opening_or_saving(tmp_path, before):
    data = _doc(before, "<w:p>" + _r("beside") + "</w:p>",
                styles='<w:style w:type="nonsense" w:styleId="OddType"><w:name w:val="Odd"/></w:style>')
    path = tmp_path / "opened.docx"
    model = opened(data, tmp_path)
    assert all(b"x" in office_convert.convert(path, "word", want=want).data for want in ("text", "html"))
    type_into(paragraph(model, "beside"), "changed")
    paragraph(model, "changed")["style_name"] = "Heading 1"
    after, lost = save(data, model)
    assert lost == () and canon(body(after)[0]) == canon(body(data)[0])
    assert paragraph(opened(after, tmp_path), "changed")["style_name"] == "Heading 1"


def test_a_style_is_looked_up_past_one_of_an_unknown_type(tmp_path):
    odd = '<w:style w:type="nonsense" w:default="odd" w:styleId="OddType"><w:name w:val="Odd"/></w:style>'
    data = _doc(f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>{_r("x")}</w:p>', styles=odd)
    model = opened(data, tmp_path)
    blocks(model)[0]["style_name"] = "Nobody's"
    after, _ = save(data, model)
    assert canon(body(after)[0]) == canon(body(data)[0])
    # The document's default style is the one a paragraph does not name.
    for data, named in ((data, ["Normal"]), (_doc(f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>{_r("x")}</w:p>'), [])):
        blocks(model := opened(data, tmp_path))[0]["style_name"] = "Normal"
        after, _ = save(data, model)
        assert [e.get(W + "val") for e in body(after)[0].iter(W + "pStyle")] == named


def test_a_table_is_added_to_a_page_whose_width_is_not_known(tmp_path):
    """Its columns take their widths from the page."""
    doc = docx.Document()
    doc.sections[0]._sectPr.find(f"{W}pgSz").set(W + "w", "11906.5")
    data = _bytes(doc)
    model = opened(data, tmp_path)
    model["sections"][0]["blocks"].append({"id": "new", "type": "table", "style_name": "Table Grid", "rows": [
        {"id": "r", "cells": [{"id": "c", "paragraphs": [new_paragraph("p", "in a table")]},
                              {"id": "e", "paragraphs": []}]},
        {"id": "short", "cells": [{"id": "d", "paragraphs": [new_paragraph("q", "")]}]}]})
    after, _ = save(data, model)
    (table, *_) = body(after)
    assert shown(table) == "in a table" and [len(cell.findall(W + "p")) for cell in table.iter(W + "tc")] == [1] * 4


@pytest.mark.parametrize("model", [b"", b"[]", b"nope", b'{"sections": 7}', b'{"sections":[{"blocks":[7]}]}'])
def test_a_model_that_is_none_is_refused(lane, tmp_path, model):
    with pytest.raises(OfficeFileUnreadable) as refused:
        office_convert.save_word(_letter(), model)
    assert "cannot be saved here" in str(refused.value)


# ---- drawn documents and drawn edits -----------------------------------------------------

# Everything a paragraph can hold beside its words, and the code a save answers with when the
# paragraph is deleted.
HIDDEN = {
    "box": (TEXT_BOX, "content_left_out"), "note": (FOOTNOTE, "content_left_out"),
    "math": ("<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>", "content_left_out"),
    "empty field": (_field("", "DATE"), "content_left_out"), "comment": (COMMENTED, "comments"),
    "deleted": ('<w:del w:id="4" w:author="Bob"><w:r><w:delText>gone</w:delText></w:r></w:del>',
                "tracked_changes"), "inserted": (INS, "tracked_changes"),
    "new look": (RETOUCHED, "tracked_changes"), "field of a new look": (_field(RETOUCHED), "tracked_changes"),
    "begin of a move": ('<w:moveFromRangeStart w:id="5" w:author="Bob" w:name="m"/>', "tracked_changes"),
    "end of a move": ('<w:moveFromRangeEnd w:id="5"/>', "tracked_changes"),
    **{name: DELETED[name] for name in ("part_of_another_file", "ink", "versions_beside_the_text",
                                        "nobodys", "other_direction")}}
PICTURES = {"alone": (PICTURE, ""), "two in one": (_versions(DRAWN, DRAWN), "content_left_out"),
            "beside a box": (_versions(DRAWN, _drawing(SHAPE), fallback=OLD_DRAWING), "content_left_out"),
            "in a box": (f"<w:r>{_drawing(SHAPE.replace('</w:t></w:r>', f'</w:t></w:r><w:r>{DRAWN}</w:r>'))}</w:r>",
                         "content_left_out")}
SHOWN = {"link": LINK, "control": CONTROL, "field": _field(_r("12")),
         "in one run": '<w:r><w:t>p</w:t><w:fldChar w:fldCharType="begin"/><w:instrText>PAGE'
                       '</w:instrText><w:fldChar w:fldCharType="separate"/><w:t>9</w:t><w:fldChar '
                       'w:fldCharType="end"/><w:t>q</w:t></w:r>',
         "simple field": '<w:fldSimple w:instr=" PAGE ">' + _r("3") + "</w:fldSimple>",
         "nested field": _field(_r("a") + _field(_r("b"))), "mark": '<w:bookmarkStart w:id="9" '
         'w:name="m"/><w:bookmarkEnd w:id="9"/><w:proofErr w:type="spellStart"/>',
         "breaks": "<w:r><w:t>x</w:t><w:tab/><w:t>y</w:t><w:br/><w:noBreakHyphen/><w:t>z</w:t></w:r>"}
_WORDS = ("one", "two", " ", ", ", "drei", "é", "\u65e5", "&", "<b>", "1", ".", "-")
_MARKS = tuple(W + name for name in (
    "footnoteReference", "fldChar", "instrText", "fldSimple", "hyperlink", "sdt", "tag", "del", "ins",
    "commentRangeStart", "commentRangeEnd", "commentReference", "bookmarkStart", "bookmarkEnd",
    "proofErr", "drawing", "delText", "rPrChange", "moveFromRangeStart", "moveFromRangeEnd", "subDoc",
    "contentPart", "altChunk", "bdo", "txbxContent")) + ("{http://schemas.openxmlformats.org/officeDocument"
                                                  "/2006/math}t",)


def _words(rng, most: int = 5) -> str:
    return "".join(rng.choice(_WORDS) for _ in range(rng.randint(0, most)))


def _drawn_line(rng, codes: set, pictures: bool = True, props: str = "") -> str:
    from xml.sax.saxutils import escape
    pieces = []
    for _ in range(rng.randint(0, 5)):
        draw = rng.random()
        if draw < 0.5:
            pieces.append(_r(escape(_words(rng)), rng.choice(("", "<w:b/>", '<w:sz w:val="30"/>'))))
        elif draw < 0.7:
            pieces.append(SHOWN[rng.choice(list(SHOWN))])
        elif draw < 0.85:
            name = rng.choice(list(HIDDEN))
            pieces.append(HIDDEN[name][0])
            codes.add(HIDDEN[name][1])
        elif pictures:
            piece, code = PICTURES[rng.choice(list(PICTURES))]
            pieces.append(piece)
            codes.update(code.split())
    return f"<w:p>{props}" + "".join(pieces) + "</w:p>"


def _drawn_document(rng) -> tuple:
    """(the document, the codes of each body child)."""
    out, codes = [], []
    for index in range(rng.randint(1, 8)):
        held: set = set()
        draw = rng.random()
        if draw < 0.7:
            props = "" if draw > 0.1 else "<w:pPr>" + rng.choice((
                '<w:jc w:val="center"/>', '<w:bidi/><w:jc w:val="end"/>', '<w:bidi/>', '<w:pStyle w:val="ListBullet"/>',
                '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>')) + "</w:pPr>"
            if 0.1 < draw < 0.25:
                props = f'<w:pPr><w:sectPr><w:pgSz w:w="{5000 + index}" w:h="9000"/></w:sectPr></w:pPr>'
            out.append(_drawn_line(rng, held, props=props))
        elif draw < 0.9:
            rows = ""
            columns = rng.randint(1, 3)
            for row in range(rng.randint(1, 3)):
                chunk = "" if rng.random() < 0.9 else '<w:altChunk r:id="rImg"/>'
                held.update(["content_left_out"] * bool(chunk))
                rows += "<w:tr>" + "".join(
                    "<w:tc><w:tcPr/>" + chunk + "".join(_drawn_line(rng, held, pictures=False)
                                                for _ in range(rng.randint(1, 2))) + "</w:tc>"
                    for _ in range(columns)) + "</w:tr>"
            out.append(f"<w:tbl><w:tblPr/><w:tblGrid/>{rows}</w:tbl>" if draw < 0.8 else MERGED)
            if draw >= 0.8:
                held.clear()
        else:
            out.append("<w:sdt><w:sdtContent><w:p>" + _r(f"block {index}") + "</w:p></w:sdtContent></w:sdt>")
            held.add("unsupported_block")
        codes.append(held)
    return _doc(*out, header=_drawn_line(rng, set(), pictures=False)), codes


def _plain(paragraph) -> str:
    """The words of a paragraph, read by its elements alone."""
    out = []

    def walk(element):
        for child in element:
            if child.tag == W + "r":
                for piece in child:
                    name = piece.tag[len(W):] if piece.tag.startswith(W) else ""
                    out.append({"t": piece.text or "", "tab": "\t", "br": "\n", "noBreakHyphen": "-"
                                }.get(name, ""))
            elif child.tag[len(W):] in ("hyperlink", "sdt", "sdtContent", "fldSimple", "ins"):
                walk(child)
    walk(paragraph)
    return "".join(out)


def _plain_of(children) -> list:
    """The words of the paragraphs of body children, those of tables and cells in their places."""
    out = []
    for child in children:
        if child.tag == W + "p":
            out.append(_plain(child))
        elif child.tag == W + "tbl":
            for cell in child.iter(W + "tc"):
                merge = cell.find(f"{W}tcPr/{W}vMerge")
                if merge is None or merge.get(W + "val") == "restart":
                    out.extend(_plain(p) for p in cell.findall(W + "p"))
    return out


def _draw_runs(rng, block: dict) -> None:
    runs = block["runs"]
    for _ in range(rng.randint(1, 3)):
        draw = rng.random()
        run = rng.choice(runs) if runs else None
        if run is None or draw < 0.15:
            runs.insert(rng.randint(0, len(runs)), {"id": f"new-{rng.random()}", "text": _words(rng), "bold": True})
        elif draw < 0.75:
            text = run["text"]
            a, b = sorted((rng.randint(0, len(text)), rng.randint(0, len(text))))
            run["text"] = text[:a] + _words(rng, 2) + text[b:]
        elif draw < 0.85:
            runs.remove(run)
        elif draw < 0.95:
            at = rng.randint(0, len(run["text"]))
            runs.insert(runs.index(run) + 1, {**run, "id": f"new-{rng.random()}", "text": run["text"][at:]})
            run["text"] = run["text"][:at]
        else:
            run["italic"] = True


def _draw_edits(rng, model: dict) -> None:
    for _ in range(rng.randint(1, 4)):
        section = rng.choice(model["sections"])
        listed = section["blocks"]
        draw = rng.random()
        block = rng.choice(listed) if listed else None
        if block is None or draw < 0.15:
            listed.insert(rng.randint(0, len(listed)), new_paragraph(f"p-{rng.random()}", _words(rng)))
        elif draw < 0.3:
            listed.remove(block)
        elif draw < 0.4:
            listed.remove(block)
            listed.insert(rng.randint(0, len(listed)), block)
        elif draw < 0.5 and section["header"]["paragraphs"]:
            header = section["header"]["paragraphs"][0]
            _draw_runs(rng, header)
            for other in model["sections"]:
                other["header"]["paragraphs"] = [copy.deepcopy(header)]
        elif block["type"] == "paragraph":
            _draw_runs(rng, block)
            if rng.random() < 0.2:
                block["alignment"] = rng.choice(("left", "right"))
        elif block["type"] == "table":
            cell = rng.choice(rng.choice(block["rows"])["cells"] or [{"paragraphs": [{"runs": []}]}])
            _draw_runs(rng, rng.choice(cell["paragraphs"]))


def _marks(element) -> list:
    return [e.tag for e in element.iter(*_MARKS)]


def _check(data: bytes, codes: list, before: dict, model: dict, after: bytes, lost: tuple) -> None:
    old, new = body(data)[:-1], body(after)[:-1]
    drawn = [b for b in blocks(model)]
    was = {b["id"]: b for b in blocks(before)}
    child_of = {}
    for key in was:
        child_of[key] = int(key.split("-")[-1] if key.startswith("page") else [
            part for part in key.split("-") if part.isdigit()][0])
    there = {}
    for block in drawn:
        if block["id"] in child_of:
            there.setdefault(child_of[block["id"]], []).append(block)
    everything = {}
    for key, child in child_of.items():
        everything.setdefault(child, []).append(key)

    # The words, in their order, and nothing else.
    wanted = []
    for section in model["sections"]:
        seen = set()
        for block in section["blocks"]:
            child = child_of.get(block["id"])
            texts = [text_of(block)] if block["type"] == "paragraph" else [
                text_of(p) for row in block["rows"] for cell in row["cells"]
                for p in cell["paragraphs"]] if block["type"] == "table" else []
            if child is None or child not in seen:
                seen.add(child)
                if child is not None and block["type"] == "image":
                    texts = next(([text_of(b)] for b in there[child] if b["type"] == "paragraph"), [])
                wanted += texts
    # A picture alone with blanks is shown as the picture only.
    assert [t for t in _plain_of(new) if t.strip()] == [t for t in wanted if t.strip()]

    # A child nobody edited is as it was, a section break apart: that moves to the new last one.
    def bare(element):
        element = copy.deepcopy(element)
        for props in list(element.iter(W + "sectPr")):
            props.getparent().remove(props)
        for props in list(element.iter(W + "pPr")):
            if not len(props):
                props.getparent().remove(props)
        return canon(element)

    left = [bare(e) for e in new]
    for child, kept in there.items():
        if len(kept) == len(everything[child]) and all(b == was[b["id"]] for b in kept):
            assert bare(old[child]) in left
            left.remove(bare(old[child]))

    # What is not shown stays with what stays, and is named when it goes.
    from collections import Counter
    expected = Counter(tag for child in there for tag in _marks(old[child]))
    found = Counter(tag for element in new for tag in _marks(element))
    images = sum(1 for b in blocks(before) if b["type"] == "image" and child_of[b["id"]] in there) - sum(
        1 for b in drawn if b["type"] == "image")
    expected[W + "drawing"] -= images
    assert +expected == +found
    gone = set().union(*(codes[child] for child in range(len(codes)) if child not in there), set())
    assert set(lost) == gone

    # A whole document: fields begin and end, as many sections as before, the other parts equal.
    assert _widths(after) == _widths(data)
    depth = 0
    for char in etree.fromstring(parts(after)["word/document.xml"]).iter(W + "fldChar"):
        depth += {"begin": 1, "end": -1}.get(char.get(W + "fldCharType"), 0)
        assert depth >= 0
    assert depth == 0
    headers = [name for name in parts(data) if "header" in name]
    old_parts, new_parts = parts(data), parts(after)
    header = model["sections"][0]["header"]["paragraphs"]
    if header == before["sections"][0]["header"]["paragraphs"]:
        assert all(canon(etree.fromstring(old_parts[n])) == canon(etree.fromstring(new_parts[n]))
                   for n in headers)
    elif header:
        element = etree.fromstring(new_parts[headers[0]])
        assert _plain(element[0]) == text_of(header[0])
        assert _marks(element) == _marks(etree.fromstring(old_parts[headers[0]]))
    for name in ("word/footnotes.xml", "word/comments.xml", "word/settings.xml", "word/styles.xml"):
        assert canon(etree.fromstring(old_parts[name])) == canon(etree.fromstring(new_parts[name]))


def _aligned(model: dict) -> list:
    """Without their order: a paragraph goes with a picture of its own that is put elsewhere."""
    return sorted((text_of(block), block["alignment"]) for block in blocks(model)
                  if block["type"] == "paragraph" and text_of(block).strip())


def fuzz(draws: int, seed: int, tmp_path) -> int:
    """How many of the drawn edits left the file as it was."""
    same = 0
    for draw in range(draws):
        rng = random.Random(f"{seed}/{draw}")
        data, codes = _drawn_document(rng)
        before = opened(data, tmp_path)
        assert save(data, before) == (data, ()), draw
        model = copy.deepcopy(before)
        _draw_edits(rng, model)
        try:
            after, lost = save(data, model)
            _check(data, codes, before, model, after, lost)
            assert _aligned(opened(after, tmp_path)) == _aligned(model)
        except Exception as e:
            raise AssertionError(f"draw {seed}/{draw}: {type(e).__name__}: {e} {e.__cause__!r}") from e
        same += after == data
    return same


def test_fuzz_drawn_edits_lose_no_word_and_no_hidden_content(tmp_path):
    assert fuzz(60, 974, tmp_path) < 20
