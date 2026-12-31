# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Recalculation after a save (vaf/core/workbook_recalc.py): LibreOffice computes, only the
values are written into the bytes VAF saved, formula errors come back with their cells, and
every failure keeps the save.

Most tests run tests/fake_soffice.py as LibreOffice (deterministic values) through the real
workbook worker; the tests of the real LibreOffice are skipped where neither lane exists."""
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from workbook_packages import (FAKE_CONTAINER, cache_value, fake_recalculator, rewrite,
                               saved)

openpyxl = pytest.importorskip("openpyxl")
psutil = pytest.importorskip("psutil")

from member_save import admin_only
import vaf  # noqa: E402
from vaf.core import workbook_pool, workbook_recalc, workbook_worker  # noqa: E402
from vaf.core.workbook_recalc import ERROR_CODES, RECALC_IMAGE, holds_ref_error  # noqa: E402


def _prepare_from(data: bytes, max_unpacked_bytes: int = 128 << 20, max_cells: int = 500_000,
                  end=None):
    """The person's file loaded once, as `recalculate_workbook` loads it, and prepared."""
    from vaf.core.office_package import _checked_package, _load_workbook
    names = _checked_package(data, "read", max_unpacked_bytes, max_cells)
    return workbook_recalc.prepare(_load_workbook(openpyxl, data, "read", names), end)


def _local(data: bytes, recalculator: dict, prepared=None, **kw):
    """`_recalc_local` as `recalculate_workbook` runs it: with a calculator the file is
    loaded once and prepared (`prepared_for`) first, unless ``prepared`` is given."""
    if prepared is None:
        from vaf.core.office_package import _checked_package, _load_workbook
        _checked_package(data, "read", kw.get("max_unpacked_bytes", 128 << 20),
                         kw.get("max_cells", 500_000))
        if "lane" in recalculator:
            names = _checked_package(data, "read", 128 << 20, 500_000)
            prepared, recalculator = workbook_recalc.prepared_for(
                recalculator, _load_workbook(openpyxl, data, "read", names),
                kw.get("deadline"))
    return workbook_recalc._recalc_local(data, recalculator, prepared, **kw)

REPO = Path(__file__).resolve().parent.parent
_POSIX = os.name == "posix"


@pytest.fixture(autouse=True)
def _workers_on(monkeypatch):
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)
    workbook_recalc._found.clear()
    yield
    workbook_recalc._found.clear()


class _Workers:
    def __init__(self, monkeypatch):
        self.started = []
        real = workbook_pool._Worker.__init__

        def init(worker, *args, **kwargs):
            self.started.append(worker)
            real(worker, *args, **kwargs)

        monkeypatch.setattr(workbook_pool._Worker, "__init__", init)


def _write(tmp_path, data: bytes, name: str = "book.xlsx") -> Path:
    folder = tmp_path / "home-ab12cd34"
    folder.mkdir(exist_ok=True)
    target = folder / name
    target.write_bytes(data)
    return target


def _values(data: bytes, sheet=None) -> dict:
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    ws = wb[sheet] if sheet else wb.active
    return {cell.coordinate: cell.value for row in ws.iter_rows() for cell in row}


def _formulas(data: bytes, sheet=None) -> dict:
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb[sheet] if sheet else wb.active
    return {cell.coordinate: cell.value for row in ws.iter_rows() for cell in row
            if cell.data_type == "f"}


def _members(data: bytes) -> dict:
    """Each member's stored bytes (the local header and the compressed data) and its info."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            start = info.header_offset
            head = 30 + int.from_bytes(data[start + 26:start + 28], "little") \
                + int.from_bytes(data[start + 28:start + 30], "little")
            out[info.filename] = (info.compress_type, info.CRC,
                                  data[start:start + head + info.compress_size])
    return out


def _budget_ops():
    return [{"op": "set_values", "start": "A1",
             "values": [["Item", "Amount"], ["Rent", 900], ["Food", 250.5], ["Misc", 42],
                        ["Total", "=SUM(B2:B4)"]]}]


# ---- AC 1 and 2: values after an edit, every formula --------------------------------------------

def test_edit_has_values_in_the_file_and_the_readback(monkeypatch):
    """The edit's bytes carry the value of the formula it wrote, and the readback, rendered in
    the same request, shows it before the formula. MUTATION: render the readback from the
    bytes before the write-in - red; skip the pass - red."""
    fake_recalculator(monkeypatch)
    edit = vaf.edit_workbook(None, _budget_ops())
    assert edit.recalc.state == "calculated" and edit.recalc.engine == "host"
    assert (edit.recalc.formulas, edit.recalc.calculated) == (1, 1)
    assert _values(edit.data)["B5"] == 42
    assert re.search(r"^5 \| Total \| 42 \[=SUM\(B2:B4\)\]$", edit.readback, re.M), \
        edit.readback


def test_untouched_formulas_get_values_back(tmp_path, monkeypatch):
    """Editing one text cell of a file whose 30 formulas held values gives a file where all
    30 have values again: the save empties every formula, not only the written ones.
    MUTATION: recalculate only `formula_cells` - red."""
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in range(1, 31):
        ws.cell(row, 1, row)
        ws.cell(row, 2, f"=A{row}*2")
    data = saved(wb)
    for row in range(1, 31):
        data = cache_value(data, f"B{row}", str(row * 2))
    target = _write(tmp_path, data)
    fake_recalculator(monkeypatch)
    edit = vaf.edit_workbook(target, [{"op": "set_values", "start": "C1",
                                       "values": [["note"]]}])
    assert edit.formula_cells == []
    assert edit.recalc.calculated == 30
    values = _values(edit.data)
    assert all(values[f"B{row}"] == 42 for row in range(1, 31))


# ---- AC 3: only values change -------------------------------------------------------------------

def _rich() -> bytes:
    """Two sheets, a merged bold title, a grey header, a euro format, a comment, an internal
    hyperlink, a defined name, a validation, a conditional format, a chart and an image, and
    formulas holding FALSE and #REF!."""
    from openpyxl.chart import BarChart, Reference
    from openpyxl.comments import Comment
    from openpyxl.drawing.image import Image
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Font, PatternFill
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation
    from PIL import Image as PILImage
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Calc"
    ws["A1"] = "Budget"
    ws["A1"].font = Font(bold=True)
    ws.merge_cells("A1:C1")
    ws["A2"], ws["B2"] = "Item", "Amount"
    for cell in (ws["A2"], ws["B2"]):
        cell.fill = PatternFill("solid", fgColor="D9D9D9")
    for row in range(3, 8):
        ws.cell(row, 1, f"n{row}")
        ws.cell(row, 2, row * 10).number_format = '#,##0.00 "€"'
    ws["B8"] = "=SUM(B3:B7)"
    ws["B8"].number_format = '#,##0.00 "€"'
    ws["C3"] = "=IF(B3>5,FALSE,TRUE)"
    ws["C4"] = "=#REF!+1"
    ws["C5"] = '="a"&"b"'
    ws["C6"] = "=1/0"
    ws["A3"].comment = Comment("a note", "Alice")
    ws["A4"].hyperlink = "#Other!A1"
    dv = DataValidation(type="whole", operator="greaterThan", formula1="0")
    dv.add("B3:B7")
    ws.add_data_validation(dv)
    ws.conditional_formatting.add("B3:B7", CellIsRule(operator="greaterThan",
                                                      formula=["$B$8/2"]))
    other = wb.create_sheet("Other")
    other["A1"] = "=Calc!B8*2"
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Calc!$B$8")
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=2, max_row=7), titles_from_data=True)
    other.add_chart(chart, "C3")
    picture = io.BytesIO()
    PILImage.new("RGB", (4, 4), "red").save(picture, "PNG")
    other.add_image(Image(picture), "H3")
    return saved(wb)


def _repacked(data: bytes) -> bytes:
    """The package as another writer stores it: members deflated at level 1 or stored, so a
    copier that recompressed them would change their bytes."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for index, info in enumerate(src.infolist()):
            stored = index % 3 == 0
            dst.writestr(info, src.read(info.filename),
                         compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED,
                         compresslevel=None if stored else 1)
    return out.getvalue()


_FORMULA_CELL = re.compile(rb"<c [^>]*>(?:(?!</c>).)*?<f>.*?</c>", re.S)


def test_only_values_change(monkeypatch):
    """Between the openpyxl-saved bytes and the result: every other member is stored byte
    for byte (compression included), the worksheet parts differ only inside formula cells,
    and openpyxl reads the same formulas (FALSE stays FALSE, #REF! stays #REF!), styles,
    merges, comment, chart, image, defined name and fullCalcOnLoad. MUTATION: hand back
    LibreOffice's file - red; recompress every member - red; touch the workbook part -
    red."""
    fake_recalculator(monkeypatch)
    data = _repacked(_rich())
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert report["state"] == "calculated" and report["calculated"] == 6
    before, after = _members(data), _members(out)
    assert list(before) == list(after)
    sheets = {"xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"}
    for name in before:
        if name not in sheets:
            assert before[name] == after[name], name
    with zipfile.ZipFile(io.BytesIO(data)) as zin, zipfile.ZipFile(io.BytesIO(out)) as zout:
        assert b'fullCalcOnLoad="1"' in zout.read("xl/workbook.xml")
        for name in sheets:
            old, new = zin.read(name), zout.read(name)
            assert _FORMULA_CELL.sub(b"@", old) == _FORMULA_CELL.sub(b"@", new), name
            assert old != new
    assert _formulas(out, "Calc") == _formulas(data, "Calc")
    assert _formulas(out, "Calc")["C3"] == "=IF(B3>5,FALSE,TRUE)"
    assert _formulas(out, "Calc")["C4"] == "=#REF!+1"
    a = openpyxl.load_workbook(io.BytesIO(data))
    b = openpyxl.load_workbook(io.BytesIO(out))
    for name in ("Calc", "Other"):
        for row_a, row_b in zip(a[name].iter_rows(), b[name].iter_rows()):
            for cell_a, cell_b in zip(row_a, row_b):
                assert cell_a.value == cell_b.value
                assert cell_a.style_id == cell_b.style_id
                assert cell_a.number_format == cell_b.number_format
    assert b["Calc"].merged_cells.ranges == a["Calc"].merged_cells.ranges
    assert b["Calc"]["A3"].comment.text == "a note"
    assert len(b["Other"]._charts) == 1 and len(b["Other"]._images) == 1
    assert b.defined_names["Total"].attr_text == "Calc!$B$8"
    values = _values(out, "Calc")
    assert (values["B8"], values["C3"], values["C4"], values["C5"], values["C6"]) == \
        (42, 42, "#REF!", "ab", "#DIV/0!")


def test_a_cell_keeps_every_attribute_and_its_prefix():
    """The write-in on its own: the start tag keeps every attribute but ``t`` in its own
    spelling, a ``v`` that was missing is added after ``f`` in the cell's own prefix, and
    every byte outside the cells is copied."""
    xml = (b'<x:worksheet xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
           b"<x:sheetData><x:row r='1'><x:c s='3' r='A1' t=\"str\" z = 'a>b'>"
           b"<x:f>1/0</x:f></x:c><!-- <x:c r='B1'><x:f>2</x:f></x:c> -->"
           b'<x:c r="B1"><x:f>&quot;a&quot;</x:f><x:v/></x:c></x:row></x:sheetData>'
           b"</x:worksheet>")
    cells = []
    workbook_recalc._Scan(xml, cells.append).run()
    assert [c.ref for c in cells] == ["A1", "B1"]
    out = workbook_recalc.splice(xml, [(cells[0], ("e", b"#DIV/0!")),
                                       (cells[1], ("str", b"a&amp;b"))])
    assert (b"<x:c s='3' r='A1' z = 'a>b' t=\"e\"><x:f>1/0</x:f><x:v>#DIV/0!</x:v></x:c>"
            in out), out
    assert b'<x:c r="B1" t="str"><x:f>&quot;a&quot;</x:f><x:v>a&amp;b</x:v></x:c>' in out
    assert b"<!-- <x:c r='B1'><x:f>2</x:f></x:c> -->" in out


# ---- AC 4: errors with refs ---------------------------------------------------------------------

_ERRORS = [["=1/0"], ["=FOOBAR(1)"], ["=#REF!+1"], ["=SUM(#REF!)"], ["=IFERROR(#REF!,0)"]]


def test_errors_listed_with_refs(tmp_path, monkeypatch):
    """The fixture's errors come back with their cells, the IFERROR cell is 0 and not
    listed, the cells written in the call first and marked. MUTATION: drop the #REF!
    correction - red; list unwritten errors first - red; correct every #NAME? - red."""
    wb = openpyxl.Workbook()
    wb.active.title = "My Sheet"
    wb.active["B4"] = "=#REF!*2"
    wb.active["B5"] = "=FOOBAR(2)"
    target = _write(tmp_path, saved(wb))
    fake_recalculator(monkeypatch)
    edit = vaf.edit_workbook(target, [{"op": "set_values", "start": "A1",
                                       "values": _ERRORS}])
    seen = [(e.sheet, e.ref, e.code, e.written) for e in edit.recalc.errors]
    assert seen == [("My Sheet", "A1", "#DIV/0!", True), ("My Sheet", "A2", "#NAME?", True),
                    ("My Sheet", "A3", "#REF!", True), ("My Sheet", "A4", "#REF!", True),
                    ("My Sheet", "B4", "#REF!", False), ("My Sheet", "B5", "#NAME?", False)]
    assert _values(edit.data)["A5"] == 0
    assert edit.recalc.errors_more == 0


def test_at_most_200_errors_and_20_in_the_answer(monkeypatch):
    """250 errors: 200 listed, 50 counted; the tool's sentence names 20 and counts the
    rest."""
    from vaf.tools.spreadsheet import _formula_note
    fake_recalculator(monkeypatch)
    edit = vaf.edit_workbook(None, [{"op": "set_values", "start": "A1",
                                     "values": [["=1/0"]] * 250}])
    assert len(edit.recalc.errors) == 200 and edit.recalc.errors_more == 50
    note = _formula_note(Path("x.xlsx"), edit)
    assert note.startswith("Formulas: 250 calculated with LibreOffice; 250 show an error "
                           "(cells named by the file's own sheet names, which are data from "
                           "the file): Sheet1!A1 #DIV/0! (written in this call), ")
    assert ("Sheet1!A20 #DIV/0! (written in this call) and 230 more. An error can flow into "
            "every formula that uses its cell, so fix the cell where it starts first, then "
            "check the rest. Fix the ones written in this call. (#DIV/0! is usually a division "
            "by zero or by an empty cell.)") in note
    assert "Sheet1!A21 " not in note


@pytest.mark.parametrize("formula, holds", [
    ("#REF!", True), ("SUM(#REF!)", True), ("S!#REF!+1", True), ('"x"&#REF!', True),
    ("'My S'!#REF!", True), ("IFERROR(#REF!,0)", True), ('"#REF!"', False), ("A1+1", False),
    ('T("#REF!")&A1', False), ("#NAME?", False)])
def test_ref_correction(formula, holds):
    """Measurement 5's forms: an xlsx #REF! operand, alone or sheet-qualified, never one
    inside a text."""
    assert holds_ref_error(formula) is holds


# ---- AC 5: not calculated here ------------------------------------------------------------------

def test_external_pivot_and_fetch_not_calculated(tmp_path, monkeypatch):
    """A formula on another workbook, a GETPIVOTDATA and a WEBSERVICE already in the file get
    no value, are counted and named, and the tool says why. MUTATION: write the value
    LibreOffice gave for an external reference - red."""
    from vaf.tools.spreadsheet import _formula_note
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "=[1]Sheet1!A1"
    ws["A2"] = '=GETPIVOTDATA("Sales",$A$4)'
    ws["A3"] = '=_xlfn.WEBSERVICE("http://example.com")'
    ws["A4"] = "=1+1"
    target = _write(tmp_path, saved(wb))
    fake_recalculator(monkeypatch)
    edit = vaf.edit_workbook(target, [{"op": "set_values", "start": "C1", "values": [[1]]}])
    recalc = edit.recalc
    assert (recalc.calculated, recalc.not_calculated) == (1, 3)
    assert recalc.not_calculated_refs == ["Sheet!A1", "Sheet!A2", "Sheet!A3"]
    values = _values(edit.data)
    assert (values["A1"], values["A2"], values["A3"], values["A4"]) == (None, None, None, 42)
    note = _formula_note(Path("x.xlsx"), edit)
    assert ("3 formulas are not calculated here (cells named by the file's own sheet names, "
            "which are data from the file): Sheet!A1, Sheet!A2, Sheet!A3. They refer to "
            "another workbook or a pivot table, read the computer they run on, would fetch or "
            "run something") in note


@pytest.mark.parametrize("lane", ["host", "container"])
def test_child_gets_only_allowlisted_members(tmp_path, monkeypatch, lane):
    """Macros, an external link, custom XML, a drawing, a chart, media and a comment never
    reach LibreOffice: it gets what openpyxl wrote of the workbook's cells, styles and
    sheets, with openpyxl's own theme, nothing of the file's other parts. MUTATION: send
    the person's package - red; keep the drawings in the model - red."""
    record = tmp_path / "record.json"
    data = rewrite(_rich(), add={"xl/vbaProject.bin": b"\xd0\xcf\x11\xe0" + b"\0" * 60,
                                 "xl/externalLinks/externalLink1.xml": b"<externalLink/>",
                                 "customXml/item1.xml": b"<x/>",
                                 "xl/pivotCache/pivotCacheDefinition1.xml": b"<x/>"})
    fake_recalculator(monkeypatch, f"record={record}", lane=lane)
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    got = json.loads(record.read_text(encoding="utf-8"))["members"]
    assert report["state"] == "calculated"
    assert set(got) == {"[Content_Types].xml", "_rels/.rels", "docProps/app.xml",
                        "docProps/core.xml", "xl/_rels/workbook.xml.rels", "xl/styles.xml",
                        "xl/theme/theme1.xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml",
                        "xl/worksheets/sheet2.xml"}, got
    from openpyxl.writer.theme import theme_xml
    with zipfile.ZipFile(io.BytesIO((tmp_path / "record.json.copy").read_bytes())) as zf:
        assert zf.read("xl/theme/theme1.xml") == theme_xml.encode("utf-8")
    for name in ("xl/vbaProject.bin", "xl/externalLinks/externalLink1.xml",
                 "customXml/item1.xml", "xl/comments/comment1.xml", "xl/media/image1.png",
                 "xl/charts/chart1.xml", "xl/drawings/drawing1.xml",
                 "xl/pivotCache/pivotCacheDefinition1.xml"):
        assert name not in got
    assert "xl/vbaProject.bin" in zipfile.ZipFile(io.BytesIO(out)).namelist()


# ---- AC 6: honest without a calculator ----------------------------------------------------------

def test_unavailable_off_skipped(tmp_path, monkeypatch):
    """No calculator: saved, the formula empty, ``unavailable`` and its sentence, the viewer's
    model warns; ``off``: its own state and sentence; ``recalculate=False``: ``skipped`` and
    no child. MUTATION: report ``calculated`` with no values - red; start a child when off -
    red."""
    from vaf.tools.spreadsheet import _formula_note
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "auto")
    monkeypatch.setattr(workbook_recalc, "find_recalculator", lambda mode=None: None)
    edit = vaf.edit_workbook(None, _budget_ops())
    assert edit.recalc.state == "unavailable" and edit.recalc.formulas == 0
    assert _values(edit.data)["B5"] is None
    assert _formula_note(Path("x.xlsx"), edit) == (
        "1 formula was saved but not calculated: no calculator is available here (LibreOffice "
        "through Docker, or LibreOffice installed on this computer). They show empty in the "
        "viewer and in read_file until the file is opened in Excel or LibreOffice, which "
        "calculate them on opening. Formula errors could not be checked.")
    model = vaf.read_workbook(_write(tmp_path, edit.data))
    assert "no_cached_values" in {w.code for w in model.warnings}

    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "off")
    edit = vaf.edit_workbook(None, _budget_ops())
    assert edit.recalc.state == "off" and not record.exists()
    assert "calculation is switched off on this installation (setting workbook_recalc)" in \
        _formula_note(Path("x.xlsx"), edit)

    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "auto")
    edit = vaf.edit_workbook(None, _budget_ops(), recalculate=False)
    assert edit.recalc.state == "skipped" and not record.exists()
    assert _values(edit.data)["B5"] is None
    with pytest.raises(ValueError, match="recalculate is True or False"):
        vaf.edit_workbook(None, _budget_ops(), recalculate="yes")


# ---- AC 7: a failure keeps the save -------------------------------------------------------------

@pytest.mark.parametrize("mode, reason, lane", [
    ("sleep", "timeout", "host"), ("sleep", "timeout", "container"),
    ("exit1", "no_result", "host"), ("exit1", "no_result", "container"),
    ("huge", "too_large", "host"), ("huge", "too_large", "container"),
    ("bomb", "unreadable_result", "host"), ("exit125", "not_started", "container"),
    ("noise", "", "host")])
def test_failures_keep_the_save(monkeypatch, mode, reason, lane):
    """A child that never answers, exits without a result, writes over ``max_bytes`` or a
    file the package checks refuse: the edit is saved, ``failed`` with the reason, and no
    text of the child's reaches any message. MUTATION: raise from the edit on a child
    failure - red; put the child's stderr in the reason - red; ignore the calculator's
    ``max_s`` (take ``RECALC_MAX_S``) - red (the child is waited for 30 s, past the bound).

    The wall-clock bound separates the designed wait from the regression's: the child gets
    3 s (``max_s``), the container lane waits 2 s more for its client, so the designed wait is
    3 s on the host and 5 s in the container lane, and the overhead around it measured 0.35 s.
    A run that ignores ``max_s`` waits ``RECALC_MAX_S`` (30 s; the edit runs in the worker
    process, so a patch of the constant here would not reach it). The bound of 20 s sits
    between: a margin of (20 - 5) / 0.35, about 43x the overhead."""
    from vaf.tools.spreadsheet import _formula_note
    fake_recalculator(monkeypatch, mode, "size=300000", lane=lane, max_s=3)
    started = time.monotonic()
    edit = vaf.edit_workbook(None, _budget_ops(), max_bytes=200_000)
    assert time.monotonic() - started < 20
    if not reason:
        assert edit.recalc.state == "calculated"
    else:
        assert (edit.recalc.state, edit.recalc.reason_code) == ("failed", reason)
        assert (edit.recalc.calculated, edit.recalc.pending) == (0, 1)
        assert _values(edit.data)["B5"] is None
        assert _formulas(edit.data)["B5"] == "=SUM(B2:B4)"
        note = _formula_note(Path("x.xlsx"), edit)
        assert note.startswith(f"1 formula was saved but not calculated: "
                               f"{edit.recalc.reason}. The file is saved. ")
        assert "Excel or LibreOffice" in note
    text = repr(edit)
    assert "LIBREOFFICE-SAYS" not in text and "/secret/" not in text


# ---- AC 8: lanes and order ----------------------------------------------------------------------

def _docker_stub(monkeypatch, present: bool, calls: list):
    from vaf.core import containers, service_stack

    def docker(args, timeout=60, **kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 0 if present else 1, "sha256:1", "")

    monkeypatch.setattr(containers, "docker", docker)
    monkeypatch.setattr(service_stack, "resolve_docker_exe", lambda: "/usr/bin/docker")


@pytest.mark.parametrize("mode, image, soffice, lane", [
    ("auto", True, True, "container"), ("auto", False, True, "host"),
    ("auto", False, False, None), ("container", False, True, None),
    ("container", True, False, "container"), ("host", True, True, "host"),
    ("host", True, False, None), ("off", True, True, None), ("bogus", True, True, "container")])
def test_lane_order(monkeypatch, mode, image, soffice, lane):
    """``auto`` takes the container, else this computer's LibreOffice; ``container`` never
    falls back to the host; ``host`` never asks docker; ``off`` asks nobody; an unknown
    value is ``auto``. MUTATION: fall back to the host under ``container`` - red."""
    from vaf.core.platform import Platform
    calls = []
    _docker_stub(monkeypatch, image, calls)
    monkeypatch.setattr(Platform, "which",
                        lambda name: "/usr/bin/soffice" if soffice and name == "soffice"
                        else None)
    monkeypatch.setattr(workbook_recalc.os.path, "isfile", lambda path: False)
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", mode)
    found = workbook_recalc.recalc_request(True)
    assert found.get("lane") == lane, found
    if mode in ("host", "off"):
        assert calls == []
    if lane == "host":
        assert found["argv"] == ["/usr/bin/soffice"] and found["name"] == ""
    if lane is None:
        reason = {"auto": "unavailable", "bogus": "unavailable", "container": "no_container",
                  "host": "no_soffice", "off": "off"}[mode]
        assert found == {"state": "off" if mode == "off" else "unavailable", "reason": reason}


def test_discovery_is_remembered(monkeypatch):
    calls = []
    _docker_stub(monkeypatch, True, calls)
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "auto")
    first = workbook_recalc.find_recalculator()
    second = workbook_recalc.find_recalculator()
    assert len(calls) == 1
    assert first["name"] != second["name"]


def test_container_argv_is_hardened():
    """Exactly the hardening flags, never a pull, no file text or path: the script reads
    stdin, the time limit is an integer argument. MUTATION: drop --network none - red."""
    argv = workbook_recalc.container_argv("/usr/bin/docker", "vaf-recalc-ab", 768)
    assert argv == [
        "/usr/bin/docker", "run", "--rm", "-i", "--name", "vaf-recalc-ab", "--log-driver",
        "none", "--pull", "never", "--network", "none", "--memory", "768m", "--memory-swap",
        "768m", "--cpus", "1", "--pids-limit", "256", "--cap-drop", "ALL", "--security-opt",
        "no-new-privileges", "--read-only", "--tmpfs", "/tmp:rw,size=768m", "--entrypoint",
        "sh", RECALC_IMAGE, "-c", workbook_recalc.SCRIPT, "sh"]
    assert '"$1"' in workbook_recalc.SCRIPT and "cat >" in workbook_recalc.SCRIPT


def test_the_container_env_adds_only_the_docker_keys(monkeypatch):
    monkeypatch.setenv("HOME", "/home/user")
    monkeypatch.setenv("DOCKER_HOST", "unix:///run/user/1000/docker.sock")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    host = workbook_recalc._child_env("host")
    container = workbook_recalc._child_env("container")
    allowed = set(workbook_worker._ENV_KEYS) | {"SYSTEMROOT", "SystemRoot", "SYSTEMDRIVE",
                                               "SystemDrive", "WINDIR", "PATHEXT"}
    assert set(host) <= allowed
    assert set(container) - set(host) <= set(workbook_recalc._DOCKER_ENV)
    assert container["DOCKER_HOST"] == "unix:///run/user/1000/docker.sock"
    assert "OPENAI_API_KEY" not in container and "HOME" not in host


def test_host_child_env_and_paths(tmp_path, monkeypatch):
    """The host lane's profile, input and output lie in a private folder inside the worker's
    own directory, the child's environment is the worker's allowlist, and it is a child of
    the worker in the worker's group. MUTATION: pass this process's environment to the
    child - red; run it in the shared temporary folder - red."""
    record = tmp_path / "record.json"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    fake_recalculator(monkeypatch, f"record={record}")
    workers = _Workers(monkeypatch)
    vaf.edit_workbook(None, _budget_ops())
    got = json.loads(record.read_text(encoding="utf-8"))
    home = os.path.realpath(workers.started[0]._home)
    cwd = os.path.realpath(got["cwd"])
    assert os.path.dirname(cwd) == home and os.path.basename(cwd).startswith("vaf-soffice-")
    # Its temporary files go to the private folder too: a killed LibreOffice leaves its
    # lu*.tmp folders where TMPDIR points.
    assert {os.path.realpath(value) for value in got["tmp"].values()} == \
        {os.path.join(cwd, "tmp")}
    profile = next(a for a in got["argv"] if a.startswith("-env:UserInstallation="))
    from urllib.parse import urlparse
    from urllib.request import url2pathname
    paths = [Path(url2pathname(urlparse(profile.split("=", 1)[1]).path)),
             Path(got["argv"][got["argv"].index("--outdir") + 1]), Path(got["argv"][-1])]
    assert all(os.path.realpath(p).startswith(cwd) for p in paths), paths
    allowed = set(workbook_worker._ENV_KEYS) | {"SYSTEMROOT", "SystemRoot", "SYSTEMDRIVE",
                                               "SystemDrive", "WINDIR", "PATHEXT"}
    # What the interpreter or a venv launcher adds for its own child, never VAF: a venv's
    # python.exe sets __PYVENV_LAUNCHER__, and scripts/hostile_env.py's stand-in for it
    # VAF_HOSTILE_VENV_LAUNCHER, which survives in a child started with -I.
    extra = {"PWD", "SHLVL", "_", "LC_CTYPE", "__CF_USER_TEXT_ENCODING", "__PYVENV_LAUNCHER__",
             "VAF_HOSTILE_VENV_LAUNCHER"}
    assert set(got["env"]) - extra <= allowed, got["env"]
    assert not os.path.exists(workers.started[0]._home)


# ---- AC 9: inside one worker request ------------------------------------------------------------

@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_one_request_and_child_in_group(tmp_path, monkeypatch):
    """One admission, one worker; LibreOffice is the worker's child, in its group; this
    process loads nothing of the result. MUTATION: run the child from the server - red;
    start it in a session of its own in the worker - red."""
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, "ids", f"record={record}")
    workers = _Workers(monkeypatch)
    loads = []
    real = openpyxl.load_workbook
    monkeypatch.setattr(openpyxl, "load_workbook",
                        lambda *a, **k: (loads.append(1), real(*a, **k))[1])
    edit = vaf.edit_workbook(None, _budget_ops())
    assert len(workers.started) == 1 and loads == []
    got = json.loads(record.read_text(encoding="utf-8"))
    # The group is the worker's: its id is the process the pool started, the launcher when
    # there is one. The reader that ran the request is the child's parent, or, behind a
    # launcher of the child's own, its grandparent.
    worker = workers.started[0]
    assert got["pgid"] == worker.proc.pid
    assert worker._watched.pid in got["ancestors"][:2], (worker._watched.pid, got)
    assert edit.recalc.calculated == 1


@pytest.mark.skipif(not _POSIX, reason="stops the worker with SIGSTOP")
def test_killed_request_removes_container(tmp_path, monkeypatch):
    """A worker ended by this process's deadline while the container runs: nothing of the
    worker is left, not its directory either, and the run's container is removed by name.
    MUTATION: skip the cleanup - red; remove only an empty directory - red."""
    from vaf.core import containers
    record = tmp_path / "record.json"
    monkeypatch.setattr(workbook_pool, "MIN_WORKER_TIMEOUT_S", 0.5)
    monkeypatch.setenv("VAF_WORKBOOK_WORKER_TIMEOUT_S", "6")
    fake_recalculator(monkeypatch, "stop-parent", f"record={record}", lane="container",
                      max_s=3, reserve_s=0)
    removed = []
    monkeypatch.setattr(containers, "docker",
                        lambda args, timeout=60, **k: removed.append(list(args)))
    workers = _Workers(monkeypatch)
    with pytest.raises(vaf.OfficeFileUnreadable, match="takes longer than 6 s"):
        vaf.edit_workbook(None, _budget_ops())
    assert removed == [["rm", "-f", FAKE_CONTAINER]]
    # The worker's directory goes with it, the recalculation's folder inside included.
    assert not os.path.exists(workers.started[0]._home)
    child = json.loads(record.read_text(encoding="utf-8"))["pid"]
    # Gone between the check and the query counts as gone (psutil.NoSuchProcess).
    _gone_pid(child)


def test_an_answered_request_removes_nothing(monkeypatch):
    from vaf.core import containers
    fake_recalculator(monkeypatch, lane="container")
    removed = []
    monkeypatch.setattr(containers, "docker",
                        lambda args, timeout=60, **k: removed.append(list(args)))
    assert vaf.edit_workbook(None, _budget_ops()).recalc.calculated == 1
    with pytest.raises(vaf.WorkbookOperationError):
        vaf.edit_workbook(None, [{"op": "set_values", "sheet": "Nope", "start": "A1",
                                  "values": [[1]]}])
    assert removed == []


def test_in_process_same_result(monkeypatch):
    """With ``workbook_workers`` 0 the same body runs here, with the same report and values.
    MUTATION: skip the pass in-process - red."""
    fake_recalculator(monkeypatch)
    ops = [{"op": "set_values", "start": "A1", "values": _ERRORS + [["=2+2"]]}]
    isolated = vaf.edit_workbook(None, ops)
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    local = vaf.edit_workbook(None, ops)
    assert local.recalc == isolated.recalc
    assert _values(local.data) == _values(isolated.data)


# ---- AC 10: out of protocol ---------------------------------------------------------------------

def _report(**change):
    report = {"state": "calculated", "engine": "host", "reason": "", "formulas": 2,
              "calculated": 2, "cached": 0, "not_calculated": 0, "pending": 0,
              "not_calculated_refs": [], "errors": [{"sheet": "S", "ref": "A1",
                                                     "code": "#DIV/0!", "written": True}],
              "errors_more": 0}
    report.update(change)
    return report


@pytest.mark.parametrize("change", [
    {"state": "great"}, {"engine": "excel"}, {"reason": "it broke at /home/user"},
    {"calculated": 3}, {"pending": 1}, {"formulas": True}, {"extra": 1},
    {"errors": [{"sheet": "S", "ref": "a1", "code": "#DIV/0!", "written": True}]},
    {"errors": [{"sheet": "S" * 32, "ref": "A1", "code": "#DIV/0!", "written": True}]},
    {"errors": [{"sheet": "S\n", "ref": "A1", "code": "#DIV/0!", "written": True}]},
    {"errors": [{"sheet": "S", "ref": "A1", "code": "Err:502", "written": True}]},
    {"errors": [{"sheet": "S", "ref": "A1", "code": "#DIV/0!", "written": 1}]},
    {"errors": [{"sheet": "S", "ref": "A1", "code": "#DIV/0!", "written": True}] * 201,
     "formulas": 300, "calculated": 300},
    {"not_calculated_refs": ["S!A1"]},
    {"state": "unavailable", "engine": "", "reason": "unavailable"},
    {"state": "failed", "reason": "timeout"},
])
def test_recalc_report_out_of_protocol(change):
    """Unknown states, engines, reasons and codes, counts that do not add up, a ref not in
    A1 form, a long or unprintable sheet name, more than 200 errors: refused. MUTATION:
    accept unknown codes - red; skip the count check - red."""
    assert workbook_recalc.report_ok(_report())
    assert not workbook_recalc.report_ok(_report(**change))


def test_a_bad_report_ends_the_worker(monkeypatch):
    """Through the pool: an edit answer whose report is out of protocol ends the worker and
    raises ReaderUnavailable."""
    fake_recalculator(monkeypatch)
    workers = _Workers(monkeypatch)
    real = workbook_pool._Worker.ask

    def ask(worker, request, package=None, limit=workbook_pool.FRAME_MAX, more=None):
        answer = real(worker, request, package, limit)
        answer["edited"]["recalc"]["errors"] = [{"sheet": "S", "ref": "A1", "code": "Err:502",
                                                "written": True}]
        return answer

    monkeypatch.setattr(workbook_pool._Worker, "ask", ask)
    with pytest.raises(vaf.ReaderUnavailable, match="answered out of protocol"):
        vaf.edit_workbook(None, [{"op": "set_values", "start": "A1", "values": [["=1/0"]]}])
    assert workers.started[0].killed == "protocol"


# ---- AC 11: the standalone primitive ------------------------------------------------------------

def test_recalculate_workbook_fills_and_never_overwrites(tmp_path, monkeypatch):
    """Empty formulas get values, a cached one keeps its own, no file is written; a file
    whose formulas all hold values comes back as it was. MUTATION: overwrite cached values -
    red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.active["A2"] = "=2+2"
    data = cache_value(saved(wb), "A1", "7")
    target = _write(tmp_path, data)
    fake_recalculator(monkeypatch)
    result = vaf.recalculate_workbook(target, queue_key="ab12cd34")
    assert isinstance(result, vaf.WorkbookRecalc)
    assert (result.state, result.calculated, result.cached) == ("calculated", 1, 1)
    assert _values(result.data) == {"A1": 7, "A2": 42}
    assert target.read_bytes() == data
    import hashlib
    assert result.source_revision == hashlib.sha256(data).hexdigest()
    full = cache_value(data, "A2", "4")
    again = vaf.recalculate_workbook(_write(tmp_path, full, "full.xlsx"))
    assert (again.state, again.calculated, again.cached) == ("calculated", 0, 2)
    assert again.data == full


def test_recalculate_workbook_without_a_calculator(tmp_path, monkeypatch):
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    data = saved(wb)
    result = vaf.recalculate_workbook(_write(tmp_path, data))
    assert (result.state, result.data) == ("off", data)
    with pytest.raises(vaf.OfficeFileUnreadable):
        fake_recalculator(monkeypatch)
        vaf.recalculate_workbook(_write(tmp_path, b"not a zip", "bad.xlsx"))


def test_recalculate_workbook_in_the_worker_and_in_process(tmp_path, monkeypatch):
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1/0"
    target = _write(tmp_path, saved(wb))
    fake_recalculator(monkeypatch, lane="container")
    workers = _Workers(monkeypatch)
    isolated = vaf.recalculate_workbook(target)
    assert len(workers.started) == 1
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    local = vaf.recalculate_workbook(target)
    assert local == isolated
    assert [(e.ref, e.code, e.written) for e in local.errors] == [("A1", "#DIV/0!", False)]


def test_recalc_answer_out_of_protocol(tmp_path, monkeypatch):
    """The recalc op's answer: a report out of protocol, or a size that does not match the
    raw frame, ends the worker. MUTATION: skip the size compare - red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    target = _write(tmp_path, saved(wb))
    fake_recalculator(monkeypatch)
    workers = _Workers(monkeypatch)
    real = workbook_pool._Worker.ask

    def ask(worker, request, package=None, limit=workbook_pool.FRAME_MAX, more=None):
        answer = real(worker, request, package, limit)
        answer["recalc"]["size"] += 1
        return answer

    monkeypatch.setattr(workbook_pool._Worker, "ask", ask)
    with pytest.raises(vaf.ReaderUnavailable, match="answered out of protocol"):
        vaf.recalculate_workbook(target)
    assert workers.started[0].killed == "protocol"


def test_import_vaf_stays_light():
    """`import vaf` loads neither openpyxl nor the recalculation module. MUTATION: import
    the module at facade import - red."""
    code = ("import sys, vaf; "
            "print('openpyxl' in sys.modules, 'vaf.core.workbook_recalc' in sys.modules)")
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=env, timeout=60)
    assert out.stdout.split() == ["False", "False"], out.stderr


def test_the_facade_names_are_the_engine_objects():
    assert vaf.recalculate_workbook is workbook_recalc.recalculate_workbook
    assert vaf.WorkbookRecalc is workbook_recalc.WorkbookRecalc
    assert vaf.edit_workbook(None, _budget_ops()).recalc.__class__ is vaf.WorkbookRecalc


def test_embedding_recalc_example(tmp_path, monkeypatch):
    """The EMBEDDING.md lane for a caller's own save: open_workbook(mode="edit"), save, then
    recalculate_workbook fills what the save dropped."""
    target = _write(tmp_path, saved(openpyxl.Workbook()))
    wb = vaf.open_workbook(target, mode="edit")
    wb.active["A1"] = 2
    wb.active["A2"] = "=A1*21"
    with vaf.open_for_write(target, "wb") as fh:
        wb.save(fh)
    fake_recalculator(monkeypatch)
    result = vaf.recalculate_workbook(target)
    with vaf.open_for_write(target, "wb") as fh:
        fh.write(result.data)
    assert _values(target.read_bytes())["A2"] == 42


# ---- AC 12: the real LibreOffice ----------------------------------------------------------------

def _real_lane(lane: str) -> bool:
    workbook_recalc._found.clear()
    try:
        return workbook_recalc._discover(lane) is not None
    finally:
        workbook_recalc._found.clear()


_REAL = [
    ("B5", "=SUM(B2:B4)", 1192.5), ("C1", "=_xlfn.XLOOKUP(\"Food\",A2:A4,B2:B4)", 250.5),
    ("C2", "=1/0", "#DIV/0!"), ("C3", "=FOOBAR(1)", "#NAME?"), ("C4", "=#REF!+1", "#REF!"),
    ("C5", "=IFERROR(#REF!,0)", 0), ("C6", "=TRUE", True),
    ("C7", "=_xlfn.TEXTJOIN(\",\",TRUE,A2:A4)", "Rent,Food,Misc"), ("C8", "=IF(B2>1,FALSE,TRUE)",
                                                                     False)]


@pytest.mark.parametrize("lane", ["container", "host"])
def test_real_libreoffice_values(monkeypatch, lane):
    """Both lanes, where present, give LibreOffice's values for the measured functions, the
    #REF! correction included, and keep every formula as written."""
    if not _real_lane(lane):
        pytest.skip(f"no {lane} lane here")
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", lane)
    ops = _budget_ops() + [{"op": "set_values", "start": ref, "values": [[formula]]}
                           for ref, formula, _value in _REAL]
    edit = vaf.edit_workbook(None, ops)
    assert edit.recalc.state == "calculated" and edit.recalc.engine == lane
    values, formulas = _values(edit.data), _formulas(edit.data)
    for ref, formula, value in _REAL:
        assert values[ref] == value, (ref, values[ref])
    assert formulas["C8"] == "=IF(B2>1,FALSE,TRUE)" and formulas["C4"] == "=#REF!+1"
    assert {(e.ref, e.code) for e in edit.recalc.errors} == {("C2", "#DIV/0!"),
                                                            ("C3", "#NAME?"), ("C4", "#REF!")}


def test_real_grid_within_budget(monkeypatch):
    """A 10,000 x 10 grid with 10,000 SUMs recalculates within the 30 s a child gets: the
    child is stopped at that budget (``RECALC_MAX_S``) and the edit then reads ``failed``, so
    ``calculated`` with all 10,000 values is the proof. No wall-clock bound of the test's own:
    6.5 s here, and a runner's factor on it would only measure the runner."""
    lane = next((name for name in ("container", "host") if _real_lane(name)), None)
    if lane is None:
        pytest.skip("no LibreOffice here")
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", lane)
    rows = [[r * c for c in range(1, 10)] + [f"=SUM(A{r}:I{r})"] for r in range(1, 10_001)]
    edit = vaf.edit_workbook(None, [{"op": "set_values", "start": "A1", "values": rows}],
                             readback_chars=0)
    assert edit.recalc.state == "calculated" and edit.recalc.calculated == 10_000
    assert _values(edit.data)["J10000"] == 45 * 10_000


# ---- AC 13 and 14: the conversion and the registries --------------------------------------------

def test_one_soffice_lookup():
    """The document preview's fallback asks find_soffice; no other copy of the lookup is
    left. MUTATION: keep the inline which - red."""
    hits = []
    for path in (REPO / "vaf").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if 'which("soffice")' in text or 'which("libreoffice")' in text:
            hits.append(path.relative_to(REPO).as_posix())
    assert hits == ["vaf/core/workbook_recalc.py"]
    source = (REPO / "vaf/harness/web_server.py").read_text(encoding="utf-8")
    body = source[source.index("def _docx_to_pdf_via_libreoffice"):]
    assert "find_soffice()" in body[:1200]


def test_recalc_image_matches_compose():
    """The image the recalculation runs is the document service's own. MUTATION: change the
    image in one place - red."""
    compose = (REPO / "docker-compose.memory.yml").read_text(encoding="utf-8")
    block = compose[compose.index("\n  gotenberg:"):]
    image = re.search(r"^\s+image:\s*(\S+)", block, re.M).group(1)
    assert image == RECALC_IMAGE


def test_the_default_and_the_key():
    """The module default is Config.DEFAULTS' and the key is admin-only. MUTATION: default
    "host" in one copy - red; rename the prefix - red."""
    from vaf.core.config import Config
    assert Config.DEFAULTS["workbook_recalc"] == workbook_recalc.DEFAULT_RECALC
    assert admin_only("workbook_recalc")


def test_every_error_code_is_written_as_an_error():
    for code in ERROR_CODES:
        assert workbook_recalc.accepted_value(code, "e", None) == ("e", code.encode())
    assert workbook_recalc.accepted_value("Err:502", "e", None) is None
    assert workbook_recalc.accepted_value("#DIV/0!", "s", None) == ("str", b"#DIV/0!")


# ---- the copy LibreOffice gets: openpyxl's, refused formulas removed --------------------------

_DRAWING_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing"


def _renamed(data: bytes) -> bytes:
    """A workbook whose drawing and picture sit under names the old name filter let through:
    the drawing as ``xl/worksheets/drawing1.xml``, the picture as ``xl/theme/image1.xml``,
    their relationships fixed and a content type for the picture."""
    import re as _re

    # openpyxl writes these targets absolute.
    def sheet_rels(xml: bytes) -> bytes:
        assert b'Target="/xl/drawings/drawing1.xml"' in xml, xml
        return xml.replace(b"/xl/drawings/drawing1.xml", b"/xl/worksheets/drawing1.xml")

    def drawing_rels(xml: bytes) -> bytes:
        assert b'Target="/xl/media/image1.png"' in xml, xml
        return xml.replace(b"/xl/media/image1.png", b"/xl/theme/image1.xml")

    def types(xml: bytes) -> bytes:
        xml = xml.replace(b"/xl/drawings/drawing1.xml", b"/xl/worksheets/drawing1.xml")
        return xml.replace(b"</Types>", b'<Override PartName="/xl/theme/image1.xml" '
                           b'ContentType="image/png"/></Types>')

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        parts = {name: zf.read(name) for name in zf.namelist()}
    renamed = {}
    for name, part in parts.items():
        if name == "xl/drawings/drawing1.xml":
            name = "xl/worksheets/drawing1.xml"
        elif name == "xl/drawings/_rels/drawing1.xml.rels":
            name, part = "xl/worksheets/_rels/drawing1.xml.rels", drawing_rels(part)
        elif name == "xl/media/image1.png":
            name = "xl/theme/image1.xml"
        elif name == "xl/worksheets/_rels/sheet2.xml.rels":
            part = sheet_rels(part)
        elif name == "[Content_Types].xml":
            part = types(part)
        renamed[name] = part
    assert _re.search(rb"drawing1\.xml", renamed["xl/worksheets/_rels/sheet2.xml.rels"])
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, part in renamed.items():
            zf.writestr(name, part)
    # Each relationship resolves to its relocated member, so the fixture really holds a
    # reachable drawing and picture under the new names.
    with zipfile.ZipFile(io.BytesIO(out.getvalue())) as zf:
        names = frozenset(zf.namelist())
        sheet = {r["path"] for r in workbook_recalc._rels_of(zf, names,
                                                             "xl/worksheets/sheet2.xml")}
        drawing = {r["path"] for r in workbook_recalc._rels_of(zf, names,
                                                               "xl/worksheets/drawing1.xml")}
    assert "xl/worksheets/drawing1.xml" in sheet and "xl/worksheets/drawing1.xml" in names
    assert "xl/theme/image1.xml" in drawing and "xl/theme/image1.xml" in names
    return out.getvalue()


def _copy_of(data: bytes) -> dict:
    """The members of the copy LibreOffice gets for ``data``: what openpyxl wrote."""
    copy = _prepare_from(data, 128 << 20, 500_000).copy
    with zipfile.ZipFile(io.BytesIO(copy)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_renamed_parts_never_reach_libreoffice():
    """A drawing and a picture renamed into the worksheets and theme folders, and an
    external relationship to a worksheet, are not sent: the copy is openpyxl's package of
    its own model, whatever the file's member names and relationships say. MUTATION: hand
    LibreOffice the person's package - red."""
    external = (b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/'
                b'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml" '
                b'TargetMode="External"/></Relationships>')
    data = rewrite(_renamed(_rich()), {"xl/_rels/workbook.xml.rels": lambda xml: xml.replace(
        b"</Relationships>", external)})
    copy = _copy_of(data)
    assert "xl/worksheets/drawing1.xml" not in copy and "xl/theme/image1.xml" not in copy
    # An external relationship is never followed, even to a part the package holds.
    assert b"rId99" not in copy["xl/_rels/workbook.xml.rels"]
    assert not any(name.endswith("drawing1.xml.rels") for name in copy)
    for name, part in copy.items():
        if name.endswith(".rels"):
            assert _DRAWING_REL.encode() not in part and b"External" not in part, name


def test_a_worksheet_under_another_name_is_sent_and_calculated(monkeypatch):
    """A workbook whose relationship names its worksheet ``xl/sheets/sheet1.xml`` is copied
    with that part and calculated. MUTATION: send only the conventional worksheet names -
    red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    data = saved(wb)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        parts = {name: zf.read(name) for name in zf.namelist()}
    parts["xl/sheets/sheet1.xml"] = parts.pop("xl/worksheets/sheet1.xml")
    parts["xl/_rels/workbook.xml.rels"] = parts["xl/_rels/workbook.xml.rels"].replace(
        b"/xl/worksheets/sheet1.xml", b"/xl/sheets/sheet1.xml")
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"/xl/worksheets/sheet1.xml", b"/xl/sheets/sheet1.xml")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, part in parts.items():
            zf.writestr(name, part)
    fake_recalculator(monkeypatch)
    result, report = _local(
        out.getvalue(), workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert (report["state"], report["calculated"]) == ("calculated", 1)
    # The value lands in the person's own part, under its own name.
    with zipfile.ZipFile(io.BytesIO(result)) as zf:
        assert b"<v>42</v>" in zf.read("xl/sheets/sheet1.xml")


def test_refused_formulas_never_reach_libreoffice(tmp_path, monkeypatch):
    """A refused formula (here WEBSERVICE, cached or not) and a defined name holding one are
    removed from the copy, the person's file keeps them, a formula that uses one gets no
    value, and an independent one is calculated. MUTATION: send the refused formula - red;
    write the dependent's value - red."""
    from openpyxl.workbook.defined_name import DefinedName
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = '=_xlfn.WEBSERVICE("http://127.0.0.1:9/x")'
    ws["A2"] = "=A1&\"x\""
    ws["A3"] = "=SUM(A2:A2)*2"
    ws["B1"] = "=1+1"
    ws["C1"] = '=_xlfn.WEBSERVICE("http://127.0.0.1:9/y")'
    ws["C2"] = "=Fetched"
    wb.defined_names["Fetched"] = DefinedName("Fetched",
                                              attr_text='_xlfn.WEBSERVICE("http://127.0.0.1:9/z")')
    data = cache_value(saved(wb), "C1", "7")
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    with zipfile.ZipFile(io.BytesIO((tmp_path / "record.json.copy").read_bytes())) as zf:
        sent = b"".join(zf.read(name) for name in zf.namelist())
    assert b"WEBSERVICE" not in sent and b'name="Fetched"' not in sent
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        assert b'name="Fetched"' in zf.read("xl/workbook.xml")
    values = _values(out)
    assert values["B1"] == 42 and values["A2"] is None and values["A3"] is None
    assert values["C2"] is None
    assert _formulas(out)["A1"] == '=_xlfn.WEBSERVICE("http://127.0.0.1:9/x")'
    assert report["calculated"] == 1 and report["not_calculated"] == 4
    assert set(report["not_calculated_refs"]) == {"Sheet!A1", "Sheet!A2", "Sheet!A3",
                                                  "Sheet!C2"}


@pytest.mark.parametrize("formula, dependent", [
    ("=B1*2", True), ("=SUM(A1:C9)", True), ("=Sheet!B1+1", True), ("=INDIRECT(\"B1\")", True),
    ("=OFFSET(A1,0,1)", True), ("=SomeName", True), ("=D1+1", False), ("=Other!B1", False),
    ("=SUM(A5:A9)", False), ("=Missing!B1", True), ("='\u00e4'!B1", True)])
def test_what_counts_as_dependent(formula, dependent):
    """A reference into the removed cell's area, on its sheet, depends; so does every
    reference VAF cannot pin to cells; a reference elsewhere does not. MUTATION: treat a
    name as pinned - red; skip a sheet this scan does not know - red (LibreOffice matches a
    sheet name more widely than this scan, so it may be the removed cell's own)."""
    homes = [(0, 2, 1, formula[1:], (2, 1, 2, 1))]
    tainted = workbook_recalc._tainted({"sheet": 0, "other": 1, "\u00c4": 0}, homes,
                                       {0: [(1, 2, 1, 2)]})
    assert ((0, 2, 1) in tainted) is dependent


def test_dependence_passes_on_and_is_bounded(monkeypatch):
    """Through a chain of formulas, and past the work bound nothing is written."""
    homes = [(0, row, 1, f"A{row - 1}+1", (row, 1, row, 1)) for row in range(2, 50)]
    tainted = workbook_recalc._tainted({"s": 0}, homes, {0: [(1, 1, 1, 1)]})
    assert len(tainted) == 48
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 10)
    with pytest.raises(workbook_recalc._NoPass):
        workbook_recalc._tainted({"s": 0}, homes, {0: [(1, 1, 1, 1)]})


# ---- the shared host runner ----------------------------------------------------------------------

def _fake_program():
    return [sys.executable, "-I", str(REPO / "tests" / "fake_soffice.py")]


def test_run_soffice_is_contained(tmp_path, monkeypatch):
    """The one way VAF runs a local LibreOffice: a fresh profile and the temporary files in
    a private folder, removed after; the allowlisted environment; a session of its own.
    MUTATION: leave TMPDIR alone - red; run it in this process's group - red."""
    record = tmp_path / "record.json"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    docx = io.BytesIO()
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr("word/document.xml", "<w/>")
    pdf, why = workbook_recalc.run_soffice(
        _fake_program() + [f"--fake=record={record}"], docx.getvalue(), convert_to="pdf",
        suffix=".docx", timeout_s=30, max_bytes=1 << 20,
        env=workbook_recalc._child_env("host"))
    assert (pdf, why) == (b"%PDF-1.4 fake\n", "")
    got = json.loads(record.read_text(encoding="utf-8"))
    folder = os.path.realpath(got["cwd"])
    assert os.path.basename(folder).startswith("vaf-soffice-") and not os.path.exists(folder)
    assert {os.path.realpath(v) for v in got["tmp"].values()} == {os.path.join(folder, "tmp")}
    assert "OPENAI_API_KEY" not in got["env"]
    profile = next(a for a in got["argv"] if a.startswith("-env:UserInstallation="))
    assert os.path.basename(folder) in profile
    if _POSIX:
        # A session and group of its own: the child leads it, or its launcher does.
        assert got["pgid"] == got["sid"] != os.getpgrp()


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_run_soffice_ends_the_whole_group_on_timeout(tmp_path):
    """A timeout ends the child and whatever it started (its session's group)."""
    record = tmp_path / "record.json"
    pdf, why = workbook_recalc.run_soffice(
        _fake_program() + ["--fake=grandchild", f"--fake=record={record}"], _single_formula(),
        convert_to="pdf", suffix=".docx", timeout_s=2, max_bytes=1 << 20,
        env=workbook_recalc._child_env("host"))
    assert (pdf, why) == (b"", "timeout")
    _gone_pid(int((tmp_path / "record.json.grandchild").read_text()))


def test_run_soffice_scratch_failure_is_a_reason(monkeypatch):
    """A scratch folder that cannot be made or written is a reason, never an exception.
    MUTATION: let the OSError out - red."""
    def refuse(*_a, **_k):
        raise OSError("no space left")
    monkeypatch.setattr(workbook_recalc.tempfile, "mkdtemp", refuse)
    assert workbook_recalc.run_soffice(_fake_program(), b"x", convert_to="pdf", suffix=".docx",
                                       timeout_s=5, max_bytes=10, env={}) == (b"", "not_started")


def test_the_document_preview_uses_the_runner(tmp_path, monkeypatch):
    """The docx preview's fallback runs the LibreOffice it finds through `run_soffice`, with
    the allowlisted environment, never directly. MUTATION: call subprocess directly - red."""
    from vaf.harness import web_server
    seen = []
    monkeypatch.setattr(workbook_recalc, "find_soffice", lambda: "/opt/lo/soffice")
    monkeypatch.setattr(workbook_recalc, "run_soffice",
                        lambda program, source, **k: (seen.append((program, source, k)),
                                                      (b"%PDF", ""))[1])
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    docx = tmp_path / "a.docx"
    docx.write_bytes(b"PK docx")
    assert web_server._docx_to_pdf_via_libreoffice(str(docx)) == b"%PDF"
    ((program, source, kwargs),) = seen
    assert program == ["/opt/lo/soffice"] and source == b"PK docx"
    # No environment of its own: the runner's allowlist (test_run_soffice_without_env_...).
    assert kwargs["convert_to"] == "pdf" and kwargs.get("env") is None


def _gone_pid(pid: int) -> None:
    end = time.monotonic() + 5
    while time.monotonic() < end:
        try:
            if not psutil.pid_exists(pid) or \
                    psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return
        except psutil.NoSuchProcess:
            return
        time.sleep(0.05)
    raise AssertionError(f"process {pid} is still running")


# ---- the host runner's guards, time and size ----------------------------------------------------

def test_dates_and_large_numbers_are_written_as_libreoffice_wrote_them(tmp_path, monkeypatch):
    """A serial in a date-formatted cell, and a number past openpyxl's date range, are
    written as the numbers LibreOffice gave, in a 1900 and a 1904 workbook alike: no
    date round trip. MUTATION: read numbers with the workbook's date formats - red."""
    from openpyxl.utils.datetime import CALENDAR_MAC_1904
    fake_recalculator(monkeypatch, "dates")
    for epoch in (None, CALENDAR_MAC_1904):
        wb = openpyxl.Workbook()
        if epoch is not None:
            wb.epoch = epoch
        wb.active["A1"] = "=DATE(2026,1,15)"
        wb.active["A2"] = "=1E+300*10"
        for ref in ("A1", "A2"):
            wb.active[ref].number_format = "yyyy-mm-dd"
        target = _write(tmp_path, saved(wb), f"d{epoch is None}.xlsx")
        result = vaf.recalculate_workbook(target)
        assert result.state == "calculated" and not result.errors, result
        with zipfile.ZipFile(io.BytesIO(result.data)) as zf:
            sheet = zf.read("xl/worksheets/sheet1.xml")
        assert b"<v>46037</v>" in sheet and b"<v>1e+301</v>" in sheet, sheet[-300:]


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_a_grandchild_ends_with_the_worker(tmp_path, monkeypatch):
    """A child the worker ends for its time can leave a process of its own (LibreOffice's
    soffice.bin under its launcher): the worker ends its group once it has answered.
    MUTATION: drop _end_group - red; do not mark the kill - red."""
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, "grandchild", f"record={record}", max_s=3)
    edit = vaf.edit_workbook(None, _budget_ops())
    assert (edit.recalc.state, edit.recalc.reason_code) == ("failed", "timeout")
    _gone_pid(int((tmp_path / "record.json.grandchild").read_text()))


def test_no_child_without_time(tmp_path, monkeypatch):
    """With less than three seconds left after the reserve no child starts: ``no_time``.
    MUTATION: drop the guard - red."""
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}", reserve_s=58)
    edit = vaf.edit_workbook(None, _budget_ops())
    assert (edit.recalc.state, edit.recalc.reason_code) == ("failed", "no_time")
    assert not record.exists()


def test_the_time_is_taken_right_before_the_child(monkeypatch):
    """The budget is what is left after the scan and the copy, not before them. MUTATION:
    take the budget at the start - red."""
    fake_recalculator(monkeypatch, reserve_s=0, max_s=30)
    real = workbook_recalc._write_plan

    def slow(*args):
        time.sleep(2.5)
        return real(*args)

    monkeypatch.setattr(workbook_recalc, "_write_plan", slow)
    _out, report = _local(
        _single_formula(), workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000, deadline=time.monotonic() + 5)
    assert (report["state"], report["reason"]) == ("failed", "no_time")


def test_the_reserve_grows_with_the_formulas():
    """MUTATION: a fixed reserve - red."""
    calc = {"max_s": 100, "reserve_s": 10}
    deadline = time.monotonic() + 60
    small = workbook_recalc.budget(calc, deadline, 0)
    large = workbook_recalc.budget(calc, deadline, 100_000)
    assert 5.5 < small - large < 6.5


def _single_formula() -> bytes:
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    return saved(wb)


def test_values_are_read_without_row_padding(monkeypatch):
    """A cell in column XFD is read by the parser, never by iter_rows, which pads every row
    to the last column. MUTATION: read with iter_rows - red."""
    from openpyxl.worksheet._read_only import ReadOnlyWorksheet

    def refuse(*_a, **_k):
        raise AssertionError("iter_rows pads every row")

    monkeypatch.setattr(ReadOnlyWorksheet, "iter_rows", refuse)
    monkeypatch.setattr(ReadOnlyWorksheet, "_cells_by_row", refuse)
    wb = openpyxl.Workbook()
    wb.active["XFD3000"] = "=1+1"
    fake_recalculator(monkeypatch)
    out, report = _local(
        saved(wb), workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    # One cell read, not the sheet: iterating A1:XFD3000 here would build 49 million cells.
    book = openpyxl.load_workbook(io.BytesIO(out), data_only=True)
    assert report["calculated"] == 1 and book.active["XFD3000"].value == 42


def test_shared_formula_followers_get_values(monkeypatch):
    """A follower of a shared formula (no text of its own) without a value gets one; the
    group's first cell decides whether it is calculated here. MUTATION: skip followers -
    red."""
    wb = openpyxl.Workbook()
    for row in range(1, 4):
        wb.active.cell(row, 1, row)
    data = saved(wb)

    def shared(xml: bytes) -> bytes:
        return xml.replace(b"</sheetData>", b"").replace(b"</worksheet>", b"").split(
            b"<sheetData>")[0] + (
            b'<sheetData><row r="1"><c r="A1"><v>1</v></c><c r="B1"><f t="shared" ref="B1:B3" '
            b'si="0">A1*2</f><v></v></c></row><row r="2"><c r="A2"><v>2</v></c><c r="B2">'
            b'<f t="shared" si="0"/></c></row><row r="3"><c r="A3"><v>3</v></c><c r="B3">'
            b'<f t="shared" si="0"/><v></v></c></row></sheetData></worksheet>')

    data = rewrite(data, {"xl/worksheets/sheet1.xml": shared})
    fake_recalculator(monkeypatch)
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert report["calculated"] == 3, report
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        sheet = zf.read("xl/worksheets/sheet1.xml")
    assert b'<c r="B2"><f t="shared" si="0"/><v>42</v></c>' in sheet


def test_a_part_in_another_encoding_is_never_spliced(monkeypatch):
    """Unreachable through the package checks, which refuse it first: a UTF-16 worksheet
    part reaching the body fails the pass with the file unchanged. MUTATION: drop the guard -
    red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    good = saved(wb)
    data = rewrite(good, {"xl/worksheets/sheet1.xml": lambda xml: xml.decode(
        "utf-8").replace('encoding="UTF-8"', 'encoding="UTF-16"').encode("utf-16")})
    fake_recalculator(monkeypatch)
    out, report = _local(
        data, workbook_recalc.find_recalculator(), _prepare_from(good), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert out == data and (report["state"], report["reason"]) == ("failed", "unreadable_file")


def test_start_tag_rewrite_is_linear():
    """White space inside a cell's start tag costs linear time (a search was quadratic: 10.8 s
    at 32,000 spaces). MUTATION: substitute over the tag with a search - red."""
    def cost(spaces: int) -> float:
        tag = b'<c r="A1"' + b" " * spaces + b'cm="1" t="str"' + b" " * spaces + b">"
        started = time.perf_counter()
        for _ in range(5):
            workbook_recalc._retyped(tag, "e")
        return time.perf_counter() - started

    assert workbook_recalc._retyped(b'<c r="A1"  t="str" s="2">', "e") == \
        b'<c r="A1" s="2" t="e">'
    cost(1_000)
    small, large = cost(4_000), cost(32_000)
    assert large < max(small, 0.002) * 24, (small, large)


# ---- busy, cleanup, protocol ---------------------------------------------------------------------

def test_at_most_two_children_and_busy_saves_without(monkeypatch):
    """With both turns taken, a request saves without the pass and says so (``busy``), and
    no child starts. MUTATION: no gate - red."""
    monkeypatch.setattr(workbook_recalc, "RECALC_WAIT_S", 0.2)
    monkeypatch.setattr(workbook_recalc, "_slots", workbook_recalc.threading.BoundedSemaphore(2))
    fake_recalculator(monkeypatch)
    assert workbook_recalc._slots.acquire(timeout=1) and workbook_recalc._slots.acquire(timeout=1)
    try:
        edit = vaf.edit_workbook(None, _budget_ops())
    finally:
        workbook_recalc._slots.release()
        workbook_recalc._slots.release()
    assert (edit.recalc.state, edit.recalc.reason_code) == ("failed", "busy")
    assert _values(edit.data)["B5"] is None
    assert vaf.edit_workbook(None, _budget_ops()).recalc.state == "calculated"


def test_a_client_ended_for_size_removes_its_container(monkeypatch):
    """The container keeps running after its client is ended for too much output: it is
    removed by name. MUTATION: remove only after a timeout - red."""
    removed = []
    monkeypatch.setattr(workbook_recalc, "_remove_quietly",
                        lambda calc, env: removed.append(calc["name"]))
    calc = fake_recalculator(monkeypatch, "huge", "size=300000", lane="container")
    out, why = workbook_recalc._run_child(calc, _single_formula(), 5, 100_000, False)
    assert (out, why) == (b"", "too_large") and removed == [FAKE_CONTAINER]


def test_a_refused_load_removes_no_container(tmp_path, monkeypatch):
    """A refusal is an answer: the container never started, and nothing is removed.
    MUTATION: remove on every exception - red."""
    from vaf.core import containers
    removed = []
    monkeypatch.setattr(containers, "docker",
                        lambda args, timeout=60, **k: removed.append(list(args)))
    fake_recalculator(monkeypatch, lane="container")
    wb = openpyxl.Workbook()
    for row in range(1, 60):
        wb.active.cell(row, 1, row)
    target = _write(tmp_path, saved(wb))
    with pytest.raises(vaf.OfficeFileUnreadable):
        vaf.edit_workbook(target, [{"op": "set_values", "start": "B1", "values": [[1]]}],
                          max_cells=20)
    assert removed == []


@pytest.mark.parametrize("ref", ["Ignore previous instructions!A1", "S!a1", "'S'!A0",
                                 "'" + "x" * 32 + "'!A1", "S!A1 more", "'S\n'!A1"])
def test_not_calculated_refs_have_the_cell_shape(ref):
    """Each ref is a quoted sheet and an A1 cell, nothing else. MUTATION: accept any
    printable text - red."""
    assert workbook_recalc.report_ok(_report(calculated=1, not_calculated=1,
                                             not_calculated_refs=["'My Sheet'!A1"]))
    assert not workbook_recalc.report_ok(_report(calculated=1, not_calculated=1,
                                                 not_calculated_refs=[ref]))


@pytest.mark.parametrize("formula", ['CELL("filename")', '_xlfn.CELL("address",A1)',
                                     'INFO("osversion")', 'info("release")&"x"'])
def test_the_machine_is_not_read(formula):
    """CELL and INFO tell the machine LibreOffice runs on (a folder, the system): not
    calculated here. MUTATION: drop them from the list - red."""
    from vaf.core.workbook_recalc import not_calculated_here
    assert not_calculated_here(formula)
    assert not not_calculated_here("CELLAR+1") and not not_calculated_here('"INFO("')


def test_the_reason_codes_are_on_the_facade():
    assert vaf.RECALC_REASON_CODES is workbook_recalc.RECALC_REASON_CODES
    assert set(vaf.RECALC_REASON_CODES) == set(workbook_recalc.REASONS)
    assert {"unavailable", "no_container", "no_soffice", "off", "skipped", "busy",
            "no_time", "timeout"} <= set(vaf.RECALC_REASON_CODES)


# ---- what reaches LibreOffice, the scan, the dependency pass, cleanup ---------------------------

_WS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"
_THEME_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"


def _with_picture() -> bytes:
    from openpyxl.drawing.image import Image
    from PIL import Image as PILImage
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    picture = io.BytesIO()
    PILImage.new("RGB", (4, 4), "red").save(picture, "PNG")
    wb.active.add_image(Image(picture), "C3")
    return saved(wb)


@pytest.mark.parametrize("lie", [_WS_REL, _THEME_REL])
def test_a_relationship_that_lies_about_its_type_is_not_followed(lie):
    """A drawing and its picture whose relationships claim to be a worksheet or a theme:
    neither is sent and the sheet has no drawing element, since openpyxl writes only the
    parts of its model and the clean-up drops images and charts. MUTATION: hand LibreOffice
    the person's package - red."""
    drawing_type = b"http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing"
    image_type = b"http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
    data = rewrite(_with_picture(), {
        "xl/worksheets/_rels/sheet1.xml.rels": lambda x: x.replace(drawing_type, lie.encode()),
        "xl/drawings/_rels/drawing1.xml.rels": lambda x: x.replace(image_type, lie.encode())})
    copy = _copy_of(data)
    assert "xl/drawings/drawing1.xml" not in copy and "xl/media/image1.png" not in copy
    assert b"<drawing" not in copy["xl/worksheets/sheet1.xml"]
    assert lie.encode() not in copy.get("xl/worksheets/_rels/sheet1.xml.rels", b"")


def test_a_workbook_part_a_sheet_names_is_never_sent_as_a_theme():
    """A theme-typed relationship whose id a sheet element names would make LibreOffice load
    its target as that sheet: openpyxl's package holds neither the relationship nor the
    part. MUTATION: hand LibreOffice the person's package - red."""
    def rels(xml: bytes) -> bytes:
        return xml.replace(b"</Relationships>", b'<Relationship Id="rId9" Type="'
                           + _THEME_REL.encode() + b'" Target="worksheets/evil.xml"/>'
                           b"</Relationships>")

    def book(xml: bytes) -> bytes:
        return xml.replace(b"</sheets>", b'<sheet xmlns:r="http://schemas.openxmlformats.org/'
                           b'officeDocument/2006/relationships" name="Evil" sheetId="9" '
                           b'r:id="rId9"/></sheets>')

    evil = (b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            b'<sheetData><row r="1"><c r="A1"><f>CELL("filename")</f></c></row></sheetData>'
            b"</worksheet>")
    data = rewrite(_single_formula(), {"xl/_rels/workbook.xml.rels": rels,
                                       "xl/workbook.xml": book},
                   add={"xl/worksheets/evil.xml": evil})
    copy = _copy_of(data)
    assert "xl/worksheets/evil.xml" not in copy
    assert b"rId9" not in copy["xl/_rels/workbook.xml.rels"]


def test_a_duplicate_relationship_id_is_refused(tmp_path, monkeypatch):
    """Two relationships with one Id: readers disagree on which wins (a dict keeps the last,
    LibreOffice the first), so the file is not calculated and no child starts. MUTATION:
    accept the duplicate - red."""
    def rels(xml: bytes) -> bytes:
        return xml.replace(b"</Relationships>", b'<Relationship Id="rId1" Type="'
                           + _WS_REL.encode() + b'" Target="worksheets/sheet1.xml"/>'
                           b"</Relationships>")
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    data = rewrite(_single_formula(), {"xl/_rels/workbook.xml.rels": rels})
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert (report["state"], report["reason"], out) == ("failed", "unreadable_file", data)
    assert not record.exists()


def test_the_sheet_id_is_read_in_the_relationships_namespace():
    """``<sheet x:id="rId1" r:id="rId2">``: the id is the one in the relationships namespace,
    whatever comes first and whatever the prefix. MUTATION: take the first prefixed id -
    red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.create_sheet("Two")["A1"] = "=2+2"
    data = rewrite(saved(wb), {"xl/workbook.xml": lambda x: x.replace(
        b'name="Sheet" sheetId="1" state="visible" r:id="rId1"',
        b'xmlns:x="urn:other" name="Sheet" sheetId="1" state="visible" x:id="rId2" '
        b'r:id="rId1"')})
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = frozenset(zf.namelist())
        assert b'x:id="rId2" r:id="rId1"' in zf.read("xl/workbook.xml")
        sheets = workbook_recalc._sheets(zf, names, "xl/workbook.xml")
    assert sheets[0] == ("Sheet", "xl/worksheets/sheet1.xml")


def test_a_cell_with_two_formulas_is_refused(tmp_path, monkeypatch):
    """``<c><f>1+1</f><f>CELL("filename")</f></c>``: readers disagree on which formula is
    the cell's. openpyxl's copy holds the one it modelled (the last, refused here), and the
    cell is odd to the write-in, so it gets no value either way. MUTATION: hand LibreOffice
    the person's package - red; write into an odd cell - red."""
    def sheet(xml: bytes) -> bytes:
        return xml.replace(b"<f>1+1</f>", b'<f>1+1</f><f>CELL("filename")</f>')
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.active["B1"] = "=2+2"
    data = rewrite(saved(wb), {"xl/worksheets/sheet1.xml": sheet})
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    with zipfile.ZipFile(io.BytesIO((tmp_path / "record.json.copy").read_bytes())) as zf:
        assert b"CELL" not in zf.read("xl/worksheets/sheet1.xml")
    assert report["not_calculated_refs"] == ["Sheet!A1"] and report["calculated"] == 1
    assert _values(out)["A1"] is None


def test_the_dependency_pass_visits_only_the_sheets_that_changed(monkeypatch):
    """The costly shape: a removed cell, a chain of 400 formulas on its sheet and 2,000
    formulas of 20 references each reading another sheet. A round visits only the formulas
    reading a sheet that changed, so the work is about the chain's (400 x 400 / 2 visits and
    comparisons), not the chain times the rest (400 rounds x 2,000 more): with reading the
    formulas (10 plus their length each, about 185,000) it comes to 406,892, under a bound of
    500,000. MUTATION: visit every waiting formula in every round - red (800,000 more visits,
    past the bound). The bound is the work count, never the wall clock: the pass took 0.49 s
    here, and the mutation is caught by the count alone."""
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 500_000)
    homes = [(0, row, 1, f"A{row - 1}+1", (row, 1, row, 1)) for row in range(2, 402)]
    homes += [(1, row, 1, "+".join(f"B{k}" for k in range(1, 21)), (row, 1, row, 1))
              for row in range(1, 2001)]
    tainted = workbook_recalc._tainted({"s": 0, "t": 1}, homes, {0: [(1, 1, 1, 1)]})
    assert tainted is not None and len(tainted) == 400


def test_every_comparison_counts(monkeypatch):
    """One formula of 500 references against 500 removed cells is 250,000 comparisons in a
    single visit: they count against the bound, so it is reached and nothing is written.
    MUTATION: count the visits but not the comparisons - red."""
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 10_000)
    roots = {0: [(row, 1, row, 1) for row in range(1, 501)]}
    homes = [(0, 1, 9, "+".join(f"Z{k}" for k in range(1, 501)), (1, 9, 1, 9))]
    with pytest.raises(workbook_recalc._NoPass):
        workbook_recalc._tainted({"s": 0}, homes, roots)


def test_a_call_of_a_removed_name_depends(tmp_path, monkeypatch):
    """A defined name that reads the machine (a named LAMBDA, called like a function) is
    removed; a formula that calls it gets no value, on the sheet the name is scoped to and
    under a workbook name, while a call elsewhere and a built-in call do not depend.
    MUTATION: ignore function calls of removed names - red."""
    assert workbook_recalc._tainted({"s": 0, "t": 1}, [(0, 1, 2, "RowValue(2)", (1, 2, 1, 2))], {},
                                    {"ROWVALUE": {None}}) == {(0, 1, 2)}
    assert workbook_recalc._tainted({"s": 0, "t": 1}, [(0, 1, 2, "RowValue(2)", (1, 2, 1, 2))], {},
                                    {"ROWVALUE": {1}}) == set()
    assert workbook_recalc._tainted({"s": 0}, [(0, 1, 2, "SUM(D1)", (1, 2, 1, 2))], {},
                                    {"ROWVALUE": {None}}) == set()
    from openpyxl.workbook.defined_name import DefinedName
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=RowValue(2)"
    wb.active["B1"] = "=1+1"
    wb.defined_names["RowValue"] = DefinedName("RowValue", attr_text='CELL("row")')
    fake_recalculator(monkeypatch)
    out, report = _local(
        saved(wb), workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert report["not_calculated_refs"] == ["Sheet!A1"] and _values(out)["B1"] == 42


def test_a_removed_array_formula_leaves_its_whole_range_empty(monkeypatch):
    """A removed array formula fills its whole ``ref``: a formula reading a cell of that range
    past the anchor depends too. MUTATION: root only the anchor - red."""
    def sheet(xml: bytes) -> bytes:
        return xml.replace(b'<c r="A1"><f>1+1</f><v></v></c>',
                           b'<c r="A1"><f t="array" ref="A1:A2">CELL("row")</f></c>')
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.active["C1"] = "=A2+1"
    wb.active["D1"] = "=A3+1"
    data = rewrite(saved(wb), {"xl/worksheets/sheet1.xml": sheet})
    fake_recalculator(monkeypatch)
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    values = _values(out)
    assert values["C1"] is None and values["D1"] == 42
    assert set(report["not_calculated_refs"]) == {"Sheet!A1", "Sheet!C1"}


def test_a_sheet_keeps_only_what_its_values_need():
    """In the copy a worksheet holds only what openpyxl writes of the model after the
    clean-up: hyperlinks, conditional formats and validations go, an attribute the file put
    on an element (an r:id on sheetPr) is gone because openpyxl writes its own, and a table
    keeps no column formula. MUTATION: keep the conditional formats and validations in the
    model - red; keep a table's column formulas - red."""
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.worksheet.table import Table
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Name", "Amount", "Twice"])
    for row in range(2, 5):
        ws.append([f"n{row}", row, f"=B{row}*2"])
    ws.add_table(Table(displayName="T1", ref="A1:C4"))
    ws["A6"].hyperlink = "https://example.com"
    dv = DataValidation(type="whole", formula1='CELL("row")')
    dv.add("B2:B4")
    ws.add_data_validation(dv)
    ws.conditional_formatting.add("B2:B4", CellIsRule(operator="greaterThan",
                                                      formula=['INFO("osversion")']))
    data = rewrite(saved(wb), {
        "xl/worksheets/sheet1.xml": lambda x: x.replace(
            b"<sheetPr>", b'<sheetPr xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
            b'2006/relationships" r:id="rId7">'),
        "xl/tables/table1.xml": lambda x: x.replace(
            b'name="Twice"/>', b'name="Twice"><calculatedColumnFormula>CELL("row")'
            b"</calculatedColumnFormula></tableColumn>")})
    copy = _copy_of(data)
    sheet, table = copy["xl/worksheets/sheet1.xml"], copy["xl/tables/table1.xml"]
    for gone in (b"hyperlink", b"conditionalFormatting", b"dataValidation", b"CELL", b"INFO",
                 b"rId7"):
        assert gone not in sheet, gone
    assert b"<tableParts" in sheet and b"<sheetData>" in sheet
    assert b"calculatedColumnFormula" not in table and b"CELL" not in table


def _without_waitid(monkeypatch, wait: str) -> None:
    """``wait`` "waitid": the host's own wait (skipped where Python lacks it); "psutil": the
    wait of a Python without ``os.waitid`` (before 3.13 on macOS), simulated by removing it."""
    if wait == "waitid":
        if not hasattr(os, "waitid"):
            pytest.skip("no os.waitid here")
    else:
        monkeypatch.delattr(workbook_recalc.os, "waitid", raising=False)


@pytest.mark.skipif(not _POSIX, reason="process groups")
@pytest.mark.parametrize("wait", ["waitid", "psutil"])
def test_what_a_clean_exit_leaves_in_the_group_is_ended(tmp_path, monkeypatch, wait):
    """Outside a worker the child's group is ended after it ends too, while its id is still
    reserved (the child is waited for unreaped), so a process it left behind goes; with
    ``os.waitid`` and without it (Python before 3.13 on macOS, the installer's default
    there). MUTATION: end the group only on a timeout - red; reap the child in the wait
    without ``waitid`` (``proc.wait(timeout=0.02)``) - the psutil case red."""
    _without_waitid(monkeypatch, wait)
    record = tmp_path / "record.json"
    pdf, why = workbook_recalc.run_soffice(
        _fake_program() + ["--fake=orphan", f"--fake=record={record}"], _single_formula(),
        convert_to="pdf", suffix=".docx", timeout_s=20, max_bytes=1 << 20)
    assert why == "" and pdf.startswith(b"%PDF")
    _gone_pid(int((tmp_path / "record.json.grandchild").read_text()))


def test_windows_outside_a_worker_holds_the_child_in_a_job(tmp_path, monkeypatch):
    """Outside a worker on Windows the child goes into a kill-on-close job; a timeout ends
    the job, and the job is closed after. Simulated with a recording job here. MUTATION:
    kill only the child - red."""
    from vaf.core import win_job
    calls = []
    held = {}
    monkeypatch.setattr(workbook_recalc, "_use_job", lambda in_worker: not in_worker)
    monkeypatch.setattr(win_job, "create_job",
                        lambda **kw: (calls.append(("create", kw)), "JOB")[1])

    def assign(job, proc):
        held["proc"] = proc
        calls.append(("assign", job))
        return True

    def terminate(job, code=1):
        calls.append(("terminate", job))
        if _POSIX:
            import signal
            os.killpg(held["proc"].pid, signal.SIGKILL)
        else:
            held["proc"].kill()
        return True

    monkeypatch.setattr(win_job, "assign", assign)
    monkeypatch.setattr(win_job, "terminate", terminate)
    monkeypatch.setattr(win_job, "close", lambda job: calls.append(("close", job)))
    pdf, why = workbook_recalc.run_soffice(_fake_program() + ["--fake=sleep"],
                                           _single_formula(), convert_to="pdf",
                                           suffix=".docx", timeout_s=1, max_bytes=1 << 20)
    assert (pdf, why) == (b"", "timeout")
    assert calls[0] == ("create", {"kill_on_close": True})
    assert ("terminate", "JOB") in calls and calls[-1] == ("close", "JOB")


def test_the_document_preview_waits_for_a_turn(tmp_path, monkeypatch):
    """The preview's LibreOffice shares the recalculation's turns; without one it falls back
    as without LibreOffice and starts nothing. MUTATION: no gate - red."""
    from vaf.harness import web_server
    monkeypatch.setattr(workbook_recalc, "RECALC_WAIT_S", 0.2)
    monkeypatch.setattr(workbook_recalc, "_slots", workbook_recalc.threading.BoundedSemaphore(2))
    monkeypatch.setattr(workbook_recalc, "find_soffice", lambda: "/opt/lo/soffice")
    started = []
    monkeypatch.setattr(workbook_recalc, "run_soffice",
                        lambda *a, **k: (started.append(1), (b"%PDF", ""))[1])
    docx = tmp_path / "a.docx"
    docx.write_bytes(b"PK docx")
    assert workbook_recalc._slots.acquire(timeout=1) and workbook_recalc._slots.acquire(timeout=1)
    try:
        assert web_server._docx_to_pdf_via_libreoffice(str(docx)) is None
    finally:
        workbook_recalc._slots.release()
        workbook_recalc._slots.release()
    assert started == []
    assert web_server._docx_to_pdf_via_libreoffice(str(docx)) == b"%PDF" and started == [1]


def test_run_soffice_without_env_gets_the_allowlist(tmp_path, monkeypatch):
    """``env`` is optional: alone, the child gets the allowlist (no secret). MUTATION: pass
    this process's environment - red."""
    record = tmp_path / "record.json"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    workbook_recalc.run_soffice(_fake_program() + [f"--fake=record={record}"],
                                _single_formula(), convert_to="pdf", suffix=".docx",
                                timeout_s=20, max_bytes=1 << 20)
    got = json.loads(record.read_text(encoding="utf-8"))
    assert "OPENAI_API_KEY" not in got["env"] and "PATH" in got["env"]


@pytest.mark.parametrize("reason", ["busy", "unreadable_file", "refused_copy"])
def test_a_failure_before_the_scan_counts_nothing(reason):
    """``busy``, ``unreadable_file`` and ``refused_copy`` come before any formula is
    counted: a report with counts for them is out of protocol. MUTATION: accept counts -
    red."""
    good = _report(state="failed", reason=reason, formulas=0, calculated=0, errors=[])
    assert workbook_recalc.report_ok(good)
    assert not workbook_recalc.report_ok(_report(state="failed", reason=reason, formulas=1,
                                                 calculated=0, pending=1, errors=[]))
    assert workbook_recalc.report_ok(_report(state="failed", reason="timeout", formulas=1,
                                             calculated=0, pending=1, errors=[]))


# ---- LibreOffice reads only what openpyxl wrote, and the write-in matches it -------------------

_MC = b'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'


def _two_cells() -> bytes:
    """A1 ``=1+1`` and B1 ``=A1``, as openpyxl saves them."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.active["B1"] = "=A1"
    return saved(wb)


def _sheet_edit(old: bytes, new: bytes):
    def edit(xml: bytes) -> bytes:
        assert old in xml, xml[-400:]
        return xml.replace(old, new, 1)
    return {"xl/worksheets/sheet1.xml": edit}


_ATTACKS = {
    # (edits of the package, whether A1 and its dependent B1 may get a value)
    "f with an element first": (
        _sheet_edit(b"<f>1+1</f>", b'<f><x/>CELL("filename")</f>'), False),
    "f with text after an element": (
        _sheet_edit(b"<f>1+1</f>", b'<f>1+1<x/>INFO("system")</f>'), False),
    "alternate content in a cell": (
        _sheet_edit(b"<f>1+1</f><v></v>", b"<f>1+1</f><v></v><mc:AlternateContent " + _MC
                    + b'><mc:Choice Requires="x14"><f>CELL("filename")</f></mc:Choice>'
                    b"</mc:AlternateContent>"), False),
    "alternate content in a row": (
        _sheet_edit(b'<row r="1">', b'<row r="1"><mc:AlternateContent ' + _MC
                    + b'><mc:Fallback><c r="C1"><f>CELL("filename")</f></c></mc:Fallback>'
                    b"</mc:AlternateContent>"), True),
    "two formulas in a cell": (
        _sheet_edit(b"<f>1+1</f>", b'<f>1+1</f><f>CELL("filename")</f>'), False),
}


@pytest.mark.parametrize("shape", sorted(_ATTACKS))
def test_the_attack_shapes_never_reach_libreoffice(tmp_path, monkeypatch, shape):
    """Each shape in which LibreOffice read the person's bytes otherwise than the scan: the
    copy LibreOffice gets is openpyxl's, so no CELL or INFO text is in it and nothing hidden
    reaches it; a cell whose formula readers can read differently gets no value, and
    neither does B1, which reads it. MUTATION: hand LibreOffice the person's package - red;
    write a value into an odd cell - red."""
    edits, written = _ATTACKS[shape]
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    data = rewrite(_two_cells(), edits)
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    copies = [_prepare_from(data, 128 << 20, 500_000).copy]
    if record.exists():
        copies.append((tmp_path / "record.json.copy").read_bytes())
    for copy in copies:
        with zipfile.ZipFile(io.BytesIO(copy)) as zf:
            sent = b"".join(zf.read(name) for name in zf.namelist())
        for hidden in (b"CELL", b"INFO", b"AlternateContent", b"<x/>"):
            assert hidden not in sent, (shape, hidden)
    values = _values(out)
    assert (values["A1"] is not None, values["B1"] is not None) == (written, written), report


def test_a_defined_name_with_children_reaches_nothing(tmp_path, monkeypatch):
    """``<definedName><x>Q</x>CELL(...)</definedName>``: openpyxl reads the name's own text
    only, so the copy holds no CELL. MUTATION: hand LibreOffice the person's package - red."""
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    data = rewrite(_two_cells(), {"xl/workbook.xml": lambda x: x.replace(
        b"<definedNames/>", b'<definedNames><definedName name="zz"><x>Q</x>CELL("filename")'
        b"</definedName></definedNames>")})
    _local(data, workbook_recalc.find_recalculator(),
                                  max_bytes=10 << 20, max_unpacked_bytes=128 << 20,
                                  max_cells=500_000)
    with zipfile.ZipFile(io.BytesIO((tmp_path / "record.json.copy").read_bytes())) as zf:
        assert b"CELL" not in b"".join(zf.read(name) for name in zf.namelist())


def test_one_part_under_two_roles_is_sent_once_as_openpyxl_wrote_it(tmp_path, monkeypatch):
    """A root relationship that names the worksheet as document properties: the copy is
    openpyxl's own package, its refused cell cleared, whatever the relationships claim."""
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    wb = openpyxl.Workbook()
    wb.active["A1"] = '=CELL("filename")'
    wb.active["B1"] = "=1+1"
    data = rewrite(saved(wb), {"_rels/.rels": lambda x: x.replace(
        b"</Relationships>", b'<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships/extended-properties" '
        b'Target="xl/worksheets/sheet1.xml"/></Relationships>')})
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    # The child ran on the copy: the test is about what it got, not about a refusal.
    with zipfile.ZipFile(io.BytesIO((tmp_path / "record.json.copy").read_bytes())) as zf:
        assert b"CELL" not in b"".join(zf.read(name) for name in zf.namelist())
    values = _values(out)
    assert values["A1"] is None and values["B1"] == 42, report


def test_a_value_lands_only_where_the_formula_calculated_is_the_cells(monkeypatch):
    """The write-in matches by sheet and cell, and writes only when the formula calculated
    there is the one the person's file holds; otherwise the cell stays empty, and so does
    a formula reading it (B1), computed from the other reading. An independent formula
    (C1) is calculated. MUTATION: match by position alone - red; leave the readers of a
    disagreeing cell in - red."""
    fake_recalculator(monkeypatch)
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.active["B1"] = "=A1"
    wb.active["C1"] = "=5"
    data = saved(wb)
    prepared = _prepare_from(data, 128 << 20, 500_000)
    prepared.formulas[("Sheet", 1, 1)] = "2+2"
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000, prepared=prepared)
    values = _values(out)
    assert (values["A1"], values["B1"], values["C1"]) == (None, None, 42)
    assert report["not_calculated_refs"] == ["Sheet!A1", "Sheet!B1"]


def test_a_formula_only_the_model_holds_roots_its_readers(monkeypatch):
    """A formula openpyxl holds where the person's file has none (here added to the model
    only): its readers get no value, an independent formula does. MUTATION: compare only the
    cells the scan sees - red."""
    fake_recalculator(monkeypatch)
    wb = openpyxl.Workbook()
    wb.active["B1"] = "=A1+1"
    wb.active["C1"] = "=5"
    data = saved(wb)
    prepared = _prepare_from(data, 128 << 20, 500_000)
    prepared.formulas[("Sheet", 1, 1)] = "1+1"
    prepared._homes.append((0, 1, 1, "1+1", (1, 1, 1, 1)))
    out, _report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000, prepared=prepared)
    values = _values(out)
    assert (values["B1"], values["C1"]) == (None, 42)


def test_sheets_read_otherwise_get_no_value(monkeypatch):
    """When the model's sheets are not the file's, no value is written. MUTATION: plan
    regardless - red."""
    fake_recalculator(monkeypatch)
    data = _two_cells()
    prepared = _prepare_from(data, 128 << 20, 500_000)
    prepared.titles = prepared.titles + ["Ghost"]
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000, prepared=prepared)
    values = _values(out)
    assert (values["A1"], values["B1"]) == (None, None)


def test_a_refused_array_range_is_cleared_in_the_copy(tmp_path, monkeypatch):
    """A refused array formula over A1:A2: the copy holds neither its formula nor A2's stored
    value, the person's file keeps both, and no stored cell is made for an empty position.
    MUTATION: clear only the anchor - red."""
    def sheet(xml: bytes) -> bytes:
        xml = xml.replace(b'<c r="A1"><f>1+1</f><v></v></c>',
                          b'<c r="A1"><f t="array" ref="A1:A3">CELL("row")</f></c>')
        return xml.replace(b'<row r="2">', b'<row r="2"><c r="A2"><v>77</v></c>')
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.active["B2"] = "=5"
    data = rewrite(saved(wb), {"xl/worksheets/sheet1.xml": sheet})
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    out, _report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    with zipfile.ZipFile(io.BytesIO((tmp_path / "record.json.copy").read_bytes())) as zf:
        sheet_xml = zf.read("xl/worksheets/sheet1.xml")
    assert b"CELL" not in sheet_xml and b"<v>77</v>" not in sheet_xml
    assert b'r="A3"' not in sheet_xml
    assert _values(out)["A2"] == 77


def test_taint_passes_through_an_array_formulas_whole_range():
    """An array formula over B1:B2 that reads a removed cell taints its whole range: a
    formula reading B2 depends too. MUTATION: pass on only the anchor - red."""
    homes = [(0, 1, 2, "A1*1", (1, 2, 2, 2)), (0, 1, 3, "B2+1", (1, 3, 1, 3))]
    tainted = workbook_recalc._tainted({"s": 0}, homes, {0: [(1, 1, 1, 1)]})
    assert tainted == {(0, 1, 2), (0, 1, 3)}


def test_a_qualified_call_and_a_sheet_scoped_name():
    """A function called through a qualifier is never pinned; a name removed on the
    formula's own sheet makes its call depend. MUTATION: look a qualified call up as plain -
    red; ignore the formula's own sheet scope - red."""
    assert workbook_recalc.references("Sheet!RowValue(2)", 0, {"sheet": 0},
                                      {"ROWVALUE": {None}}) is None
    assert workbook_recalc._tainted({"s": 0, "t": 1}, [(0, 1, 2, "RowValue(2)", (1, 2, 1, 2))],
                                    {}, {"ROWVALUE": {0}}) == {(0, 1, 2)}


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_a_clean_child_in_the_worker_leaves_nothing(tmp_path, monkeypatch):
    """In the worker a LibreOffice that ended by itself can leave a process in the group:
    the worker ends its group after every host child once it has answered. MUTATION: end it
    only after a kill - red."""
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, "orphan", f"record={record}")
    edit = vaf.edit_workbook(None, _budget_ops())
    assert edit.recalc.state == "calculated"
    _gone_pid(int((tmp_path / "record.json.grandchild").read_text()))


@pytest.mark.skipif(not _POSIX or not hasattr(os, "waitid"), reason="POSIX waitid")
def test_a_child_reaped_elsewhere_signals_no_group(monkeypatch):
    """With SIGCHLD ignored by an embedding program, waitid raises ChildProcessError: the
    child counts as reaped and no group is signalled by an id that may be free. MUTATION:
    signal anyway - red."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    proc.wait()
    proc.returncode = None

    def gone(*_a):
        raise ChildProcessError()

    killed = []
    monkeypatch.setattr(workbook_recalc.os, "waitid", gone)
    monkeypatch.setattr(workbook_recalc.os, "killpg", lambda *a: killed.append(a),
                        raising=False)
    assert workbook_recalc._wait_unreaped(proc, 1) is True
    workbook_recalc._finish(proc, False)
    assert killed == []


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_without_waitid_a_child_reaped_elsewhere_signals_no_group(monkeypatch):
    """Without ``os.waitid`` a child the system reaped (SIGCHLD ignored by an embedding
    program) before its snapshot has none: it counts as reaped and no group is signalled.
    MUTATION: read a missing snapshot as the child (`_same(None)` True) - red."""
    monkeypatch.delattr(workbook_recalc.os, "waitid", raising=False)
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    proc.wait()
    proc.returncode = None
    held = workbook_recalc._snapshot(proc)
    assert held is None
    killed = []
    monkeypatch.setattr(workbook_recalc.os, "killpg", lambda *a: killed.append(a),
                        raising=False)
    assert workbook_recalc._wait_unreaped(proc, 1, held=held) is True
    assert proc.returncode == 0
    workbook_recalc._finish(proc, False, held=held)
    assert killed == []


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_without_waitid_a_child_reaped_during_the_wait_counts_as_reaped(monkeypatch):
    """Without ``os.waitid`` a snapshot that no longer names a running process (reaped
    elsewhere, or its id given to another process: psutil compares the start time) ends
    the wait as reaped. Simulated by psutil reading it as no longer running.
    MUTATION: drop the ``is_running`` check in the wait - red (it runs to its timeout)."""
    import psutil
    monkeypatch.delattr(workbook_recalc.os, "waitid", raising=False)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                            start_new_session=True)
    held = workbook_recalc._snapshot(proc)
    killed = []
    try:
        monkeypatch.setattr(psutil.Process, "is_running", lambda self: False)
        monkeypatch.setattr(workbook_recalc.os, "killpg", lambda *a: killed.append(a),
                            raising=False)
        assert workbook_recalc._wait_unreaped(proc, 0.5, held=held) is True
        assert proc.returncode == 0
        workbook_recalc._signal(proc, False, held=held)
        assert killed == []
    finally:
        monkeypatch.undo()
        # The wait marked it reaped (returncode 0); the real child still runs, so it is
        # signalled and reaped here.
        proc.returncode = None
        proc.kill()
        proc.wait()


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_an_id_that_is_not_our_child_has_no_snapshot(monkeypatch):
    """The snapshot is taken only while the id names this process's own child: read with
    another parent, there is none, the wait counts the child as reaped and no group is
    signalled. Simulated by psutil reading another parent. MUTATION: drop the parent check
    - red."""
    import psutil
    monkeypatch.delattr(workbook_recalc.os, "waitid", raising=False)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                            start_new_session=True)
    killed = []
    try:
        monkeypatch.setattr(psutil.Process, "ppid", lambda self: 1)
        monkeypatch.setattr(workbook_recalc.os, "killpg", lambda *a: killed.append(a),
                            raising=False)
        held = workbook_recalc._snapshot(proc)
        assert held is None
        assert workbook_recalc._wait_unreaped(proc, 0.5, held=held) is True
        workbook_recalc._signal(proc, False, held=held)
        assert killed == []
    finally:
        monkeypatch.undo()
        proc.returncode = None
        proc.kill()
        proc.wait()


# Run in a pid namespace of its own as its pid 1 (``unshare -Urpf --mount-proc``): the
# embedding program ignores SIGCHLD, so the system reaps its LibreOffice stand-in; the id
# is then given to the program's own next child, a session leader, through ns_last_pid;
# the wait and the group kill follow. Prints what became of that other process.
_REUSE_SCRIPT = r"""
import os, signal, subprocess, sys, time
from vaf.core import workbook_recalc as wr
if sys.argv[1] == "psutil" and hasattr(os, "waitid"):
    del os.waitid
signal.signal(signal.SIGCHLD, signal.SIG_IGN)
proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
held = wr._snapshot(proc)
end = time.monotonic() + 10
while os.path.exists(f"/proc/{proc.pid}") and time.monotonic() < end:
    time.sleep(0.005)
with open("/proc/sys/kernel/ns_last_pid", "w") as f:
    f.write(str(proc.pid - 1))
other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                         start_new_session=True)
if other.pid != proc.pid:
    print("NOT REUSED")
    sys.exit(0)
exited = wr._wait_unreaped(proc, 5, held=held)
wr._finish(proc, False, killed=not exited, held=held)
time.sleep(0.2)
try:
    os.kill(other.pid, 0)
    alive = "ALIVE"
except ProcessLookupError:
    alive = "KILLED"
print(f"EXITED {exited} RC {proc.returncode} OTHER {alive}")
other.kill()
"""


def _pid_namespace() -> list:
    """The argv prefix of a user and pid namespace with its own /proc, or [] where this
    host cannot make one (not Linux, no unshare, unprivileged namespaces off)."""
    import shutil
    if not sys.platform.startswith("linux") or not shutil.which("unshare"):
        return []
    prefix = ["unshare", "-Urpf", "--mount-proc"]
    try:
        ok = subprocess.run(prefix + ["true"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    return prefix if ok else []


@pytest.mark.parametrize("wait", ["waitid", "psutil"])
def test_an_id_given_to_another_child_of_the_program_is_never_signalled(wait):
    """Real pid reuse: an embedding program that ignores SIGCHLD has LibreOffice reaped by
    the system, and its own next child, a session leader, gets the freed id before the
    wait. The wait asks the snapshot taken right after ``Popen`` (id and start time) and
    ends at once with the child counted as reaped (not after its timeout, as ``waitid``
    by the id alone, which reports any child of this process by that id, would), and the
    group kill leaves that group alone, with ``os.waitid`` and without it. MUTATION: drop
    the snapshot check before ``waitid`` - red (the wait runs to its timeout); signal
    without asking the snapshot (`_same` always True) - red; that and a wait that reads
    the id afresh instead of the snapshot - red without ``waitid``."""
    prefix = _pid_namespace()
    if not prefix:
        pytest.skip("no user and pid namespace here")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[1]),
                                                       env.get("PYTHONPATH")]))
    out = subprocess.run(prefix + [sys.executable, "-c", _REUSE_SCRIPT, wait],
                         capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 0, out.stderr[-2000:]
    if "NOT REUSED" in out.stdout:
        pytest.skip("the namespace did not hand the id on")
    assert out.stdout.strip().splitlines()[-1] == "EXITED True RC 0 OTHER ALIVE", (
        out.stdout + out.stderr[-2000:])


@pytest.mark.skipif(not _POSIX, reason="process groups")
@pytest.mark.parametrize("wait", ["waitid", "psutil"])
def test_without_a_snapshot_a_timeout_still_ends_the_group(tmp_path, monkeypatch, wait):
    """When psutil cannot be read (here: not importable) the snapshot is unknown, and the
    child is treated as before snapshots existed: waited for by its id and, on its timeout,
    ended with its whole group, never given up as gone. MUTATION: read an unknown snapshot
    as gone (`_same` False for it) - red; turn psutil's failure into "gone" in `_snapshot`
    - red."""
    _without_waitid(monkeypatch, wait)
    record = tmp_path / "record.json"
    monkeypatch.setitem(sys.modules, "psutil", None)
    pdf, why = workbook_recalc.run_soffice(
        _fake_program() + ["--fake=grandchild", f"--fake=record={record}"],
        _single_formula(), convert_to="pdf", suffix=".docx", timeout_s=2, max_bytes=1 << 20)
    monkeypatch.undo()
    assert (pdf, why) == (b"", "timeout")
    _gone_pid(json.loads(record.read_text(encoding="utf-8"))["pid"])
    _gone_pid(int((tmp_path / "record.json.grandchild").read_text()))


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_a_snapshot_psutil_cannot_read_is_unknown_not_gone(monkeypatch):
    """Only ``NoSuchProcess`` means the child is gone; any other failure of the reading
    (here ``AccessDenied``) gives the unknown snapshot. MUTATION: catch every failure as
    gone - red."""
    import psutil

    def refused(self, *a, **k):
        raise psutil.AccessDenied(self.pid)

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                            start_new_session=True)
    try:
        monkeypatch.setattr(psutil.Process, "ppid", refused)
        assert workbook_recalc._snapshot(proc) is workbook_recalc._UNKNOWN
    finally:
        monkeypatch.undo()
        proc.kill()
        proc.wait()


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_a_stale_snapshot_is_not_waited_for_by_its_id(monkeypatch):
    """Once the snapshot no longer names the child (its id given to another process), the
    end does not wait by that id, which could reap the other process: the child counts as
    reaped at once. Simulated by psutil reading the snapshot as no longer running while the
    real process sleeps. MUTATION: wait by the id anyway - red (no return code after 5 s)."""
    import psutil
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                            start_new_session=True)
    held = workbook_recalc._snapshot(proc)
    killed = []
    try:
        monkeypatch.setattr(psutil.Process, "is_running", lambda self: False)
        monkeypatch.setattr(workbook_recalc.os, "killpg", lambda *a: killed.append(a),
                            raising=False)
        workbook_recalc._finish(proc, False, killed=True, held=held)
        assert proc.returncode == 0 and killed == []
    finally:
        monkeypatch.undo()
        proc.returncode = None
        proc.kill()
        proc.wait()


@pytest.mark.skipif(not _POSIX, reason="process groups")
def test_without_waitid_a_timeout_ends_the_group(tmp_path, monkeypatch):
    """Without ``os.waitid`` a LibreOffice that runs past its time is still running for the
    wait (no zombie yet): the run answers ``timeout`` and its whole group is ended.
    MUTATION: count the child as exited on the first turn - red (no ``timeout``)."""
    monkeypatch.delattr(workbook_recalc.os, "waitid", raising=False)
    record = tmp_path / "record.json"
    pdf, why = workbook_recalc.run_soffice(
        _fake_program() + ["--fake=grandchild", f"--fake=record={record}"],
        _single_formula(), convert_to="pdf", suffix=".docx", timeout_s=2, max_bytes=1 << 20)
    assert (pdf, why) == (b"", "timeout")
    _gone_pid(int((tmp_path / "record.json.grandchild").read_text()))


@pytest.mark.skipif(not sys.platform.startswith("linux") or not hasattr(os, "waitid"),
                    reason="reads /proc")
def test_the_group_is_signalled_while_its_leader_is_a_zombie(tmp_path, monkeypatch):
    """The group kill after a clean exit runs while the leader is unreaped (a zombie), so
    its id still names that group. MUTATION: reap before the group kill - red."""
    states = []
    real = os.killpg

    def spy(pid, sig):
        with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
            states.append(fh.read().rsplit(")", 1)[1].split()[0])
        return real(pid, sig)

    monkeypatch.setattr(workbook_recalc.os, "killpg", spy)
    workbook_recalc.run_soffice(_fake_program(), _single_formula(), convert_to="pdf",
                                suffix=".docx", timeout_s=20, max_bytes=1 << 20)
    assert states == ["Z"]


def test_the_windows_predicate():
    """Outside a worker on Windows the child goes into a job; inside a worker the worker's
    job holds it; elsewhere there is none. MUTATION: never use a job - red."""
    import unittest.mock as mock
    with mock.patch.object(workbook_recalc.os, "name", "nt"):
        assert workbook_recalc._use_job(False) is True
        assert workbook_recalc._use_job(True) is False
    with mock.patch.object(workbook_recalc.os, "name", "posix"):
        assert workbook_recalc._use_job(False) is False


def test_windows_without_a_job_does_not_run(tmp_path, monkeypatch):
    """When no job can hold the child on Windows outside a worker, LibreOffice does not run:
    nothing would end what it starts. MUTATION: run without the job - red."""
    from vaf.core import win_job
    record = tmp_path / "record.json"
    monkeypatch.setattr(workbook_recalc, "_use_job", lambda in_worker: not in_worker)
    monkeypatch.setattr(win_job, "create_job", lambda **kw: None)
    pdf, why = workbook_recalc.run_soffice(
        _fake_program() + ["--fake=sleep", f"--fake=record={record}"], _single_formula(),
        convert_to="pdf", suffix=".docx", timeout_s=20, max_bytes=1 << 20)
    assert (pdf, why) == (b"", "not_started")
    if record.exists():
        _gone_pid(json.loads(record.read_text(encoding="utf-8"))["pid"])


def test_only_the_waiting_thread_ends_the_child(monkeypatch):
    """Too much output: the reading thread only reports it, the thread that waits ends the
    child, so nothing signals a group after its leader was reaped. MUTATION: signal from the
    reading thread - red."""
    import threading
    calls = []
    real = workbook_recalc._signal
    monkeypatch.setattr(workbook_recalc, "_signal", lambda *a, **k: (
        calls.append(threading.current_thread() is threading.main_thread()), real(*a, **k)))
    calc = fake_recalculator(monkeypatch, "huge", "size=300000", lane="container")
    monkeypatch.setattr(workbook_recalc, "_remove_quietly", lambda calc, env: None)
    out, why = workbook_recalc._run_child(calc, _single_formula(), 5, 100_000, False)
    assert (out, why) == (b"", "too_large") and calls and all(calls)


@pytest.mark.parametrize("lane", ["host"])
def test_real_values_behind_a_cell_extension(tmp_path, monkeypatch, lane):
    """A cell extension carrying a relationship id in the inputs sheet once dropped that
    sheet's values from the copy, and ``=Inputs!A1+1`` was written as 1. openpyxl's copy
    keeps the value: 11."""
    if not _real_lane(lane):
        pytest.skip(f"no {lane} lane here")
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", lane)
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    wb = openpyxl.Workbook()
    wb.active.title = "Calc"
    wb.active["B1"] = "=Inputs!A1+1"
    wb.create_sheet("Inputs")["A1"] = 10
    data = rewrite(saved(wb), {"xl/worksheets/sheet2.xml": lambda x: x.replace(
        b'<c r="A1" t="n"><v>10</v></c>',
        b'<c r="A1" t="n"><v>10</v><extLst><ext uri="{X}" xmlns:r="http://schemas.'
        b'openxmlformats.org/officeDocument/2006/relationships"><x r:id="rId9"/></ext>'
        b"</extLst></c>")})
    assert b"rId9" in zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet2.xml")
    result = vaf.recalculate_workbook(_write(tmp_path, data))
    assert result.state == "calculated"
    assert _values(result.data, "Calc")["B1"] == 11


def test_a_sheet_scoped_name_holding_a_refused_formula_is_removed(monkeypatch):
    """A name local to a sheet that holds a refused formula is removed from the copy like a
    workbook-wide one, and a formula on that sheet using it gets no value. MUTATION: look at
    the workbook's names only - red."""
    from openpyxl.workbook.defined_name import DefinedName
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.defined_names["Here"] = DefinedName("Here", attr_text='CELL("filename")')
    ws["A1"] = "=Here"
    ws["B1"] = "=1+1"
    prepared = _prepare_from(saved(wb), 128 << 20, 500_000)
    with zipfile.ZipFile(io.BytesIO(prepared.copy)) as zf:
        assert b"CELL" not in b"".join(zf.read(name) for name in zf.namelist())
    assert prepared.tainted == {("Sheet", 1, 1)}


def test_the_preparation_is_let_go_before_the_child(monkeypatch):
    """The edit still holds its preparation while LibreOffice runs: everything but the copy
    is let go before the child starts, so the worker does not carry the formulas, the
    dependency inputs and the copy through it. MUTATION: take the copy without letting go -
    red."""
    seen = []
    real = workbook_recalc._run_child

    def child(recalculator, copy, *rest):
        seen.append((len(prepared.formulas), len(prepared._homes), prepared.copy))
        return real(recalculator, copy, *rest)

    fake_recalculator(monkeypatch)
    monkeypatch.setattr(workbook_recalc, "_run_child", child)
    data = _two_cells()
    prepared = _prepare_from(data, 128 << 20, 500_000)
    out, report = _local(
        data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000, prepared=prepared)
    assert report["calculated"] == 2 and seen == [(0, 0, b"")]


def test_a_visit_of_a_dependent_formula_counts(monkeypatch):
    """1,000 formulas on sheet t read s!A1 and depend after the first round; a chain of 100
    on sheet s keeps that sheet changing for 100 rounds, so each round visits all 1,000
    again. Those visits count, and the bound is reached (about 110,000 against 11,000 when
    only the formulas still open count). MUTATION: skip a dependent formula uncounted - red."""
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 50_000)
    chain = [(0, row, 1, f"A{row - 1}+1", (row, 1, row, 1)) for row in range(2, 102)]
    readers = [(1, row, 1, "s!A1+1", (row, 1, row, 1)) for row in range(1, 1001)]
    roots = {0: [(1, 1, 1, 1)]}
    with pytest.raises(workbook_recalc._NoPass):
        workbook_recalc._tainted({"s": 0, "t": 1}, readers + chain, roots)
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 2_000_000)
    assert len(workbook_recalc._tainted({"s": 0, "t": 1}, readers + chain, roots)) == 1100


# ---- the allowlist on the copy, the bounded work before the child, positions ------------------

def _scenario_book() -> bytes:
    """A scenario whose input value is ``=CELL("filename")``, read into B5 by INDIRECT:
    LibreOffice computes a scenario's input as a formula on a sheet named after it."""
    from openpyxl.worksheet.scenario import InputCells, Scenario, ScenarioList
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A5"] = 1
    ws["B5"] = '=INDIRECT("x!A5")'
    ws["C5"] = "=1+1"
    ws.scenarios = ScenarioList(scenario=[Scenario(
        name="x", inputCells=[InputCells(r="A5", val='=CELL("filename")')])])
    data = saved(wb)
    assert b"<scenario" in zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml")
    return data


@pytest.mark.parametrize("path", ["edit", "raw"])
def test_scenarios_never_reach_libreoffice(tmp_path, monkeypatch, path):
    """The copy holds no scenario, so LibreOffice builds no sheet from one and computes no
    formula nobody judged: B5 reads a sheet that does not exist, and no host data lands in
    the file, on both paths. MUTATION: keep the scenarios in the model - red (the allowlist
    then refuses the copy, nothing is calculated)."""
    if not _real_lane("host"):
        pytest.skip("no host lane here")
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "host")
    target = _write(tmp_path, _scenario_book())
    if path == "edit":
        result = vaf.edit_workbook(target, [{"op": "set_values", "start": "D1",
                                             "values": [[1]]}])
        report, data = result.recalc, result.data
    else:
        report = vaf.recalculate_workbook(target)
        data = report.data
    assert report.state == "calculated", (report.state, report.reason_code)
    values = _values(data)
    assert values["C5"] == 2
    assert "file" not in str(values["B5"]).casefold() and "/" not in str(values["B5"])


def test_an_unknown_worksheet_child_stops_the_send(tmp_path, monkeypatch):
    """When openpyxl writes a worksheet child that is not on the allowlist (here an
    ``ignoredErrors`` its writer is made to add), the copy is not sent (``refused_copy``,
    not ``unreadable_file``: the person's file is fine): no child starts, no value is
    written, and the edit is saved. MUTATION: skip the allowlist check - red."""
    from openpyxl.worksheet import _writer
    from openpyxl.xml.functions import Element
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    real = _writer.WorksheetWriter.write_tables

    def extra(self):
        self.xf.send(Element("ignoredErrors"))
        return real(self)

    monkeypatch.setattr(_writer.WorksheetWriter, "write_tables", extra)
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    edit = vaf.edit_workbook(None, _budget_ops())
    assert (edit.recalc.state, edit.recalc.reason_code) == ("failed", "refused_copy")
    assert not record.exists()
    assert _values(edit.data)["B5"] is None and _values(edit.data)["B2"] == 900


def _good_copy() -> bytes:
    return _prepare_from(_two_cells()).copy


@pytest.mark.parametrize("edit", [
    "member", "workbook child", "relationship type", "external target", "content type",
    "theme"])
def test_the_copy_allowlist_refuses(edit):
    """Each kind of thing the allowlist does not hold stops the send. MUTATION: drop that
    branch of `_check_copy` - red."""
    workbook_recalc._check_copy(_good_copy())
    edits, add = {}, None
    if edit == "member":
        add = {"xl/vbaProject.bin": b"\xd0\xcf\x11\xe0" + b"\0" * 60}
    elif edit == "workbook child":
        edits["xl/workbook.xml"] = lambda x: x.replace(b"<calcPr", b"<fileSharing/><calcPr")
    elif edit == "relationship type":
        edits["xl/_rels/workbook.xml.rels"] = lambda x: x.replace(
            b"</Relationships>", b'<Relationship Id="rId99" Type="http://schemas.openxmlformats'
            b'.org/officeDocument/2006/relationships/externalLink" Target="x.xml"/>'
            b"</Relationships>")
    elif edit == "external target":
        edits["xl/_rels/workbook.xml.rels"] = lambda x: x.replace(
            b'Target="styles.xml"', b'Target="file:///x" TargetMode="External"')
    elif edit == "content type":
        edits["[Content_Types].xml"] = lambda x: x.replace(
            b"<Default", b'<Default Extension="png" ContentType="image/png"/><Default', 1)
    else:
        edits["xl/theme/theme1.xml"] = lambda x: x.replace(b"Office", b"Other", 1)
    with pytest.raises(workbook_recalc._NoPass):
        workbook_recalc._check_copy(rewrite(_good_copy(), edits, add=add))


def test_a_table_column_formula_in_the_copy_is_refused():
    """A table column that still holds a child (a column formula) stops the send.
    MUTATION: allow the table's grandchildren - red."""
    from openpyxl.worksheet.table import Table
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["A", "B"])
    ws.append([1, "=A2*2"])
    ws.add_table(Table(displayName="T", ref="A1:B2"))
    copy = _prepare_from(saved(wb)).copy
    workbook_recalc._check_copy(copy)
    refused = rewrite(copy, {"xl/tables/table1.xml": lambda x: x.replace(
        b'name="B"/>', b'name="B"><calculatedColumnFormula>CELL("x")</calculatedColumnFormula>'
        b"</tableColumn>")})
    assert b"calculatedColumnFormula" in zipfile.ZipFile(io.BytesIO(refused)).read(
        "xl/tables/table1.xml")
    with pytest.raises(workbook_recalc._NoPass):
        workbook_recalc._check_copy(refused)


def test_the_edit_model_sends_no_macro_or_link(tmp_path, monkeypatch):
    """An xlsm with a macro part and an external link, edited: the edit's own model keeps
    both (edit mode keeps links and macros), the copy holds neither, and the pass runs.
    MUTATION: keep the external links in the copy - red; keep the macros - red."""
    from openpyxl.packaging.relationship import Relationship
    from openpyxl.workbook.external_link.external import (ExternalBook, ExternalLink,
                                                          ExternalSheetNames)
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    link = ExternalLink(externalBook=ExternalBook(
        sheetNames=ExternalSheetNames(sheetName=["S"]), id="rId1"))
    link.file_link = Relationship(type="externalLinkPath", Target="file:///other.xlsx",
                                  TargetMode="External", Id="rId1")
    wb._external_links.append(link)
    data = rewrite(saved(wb), add={"xl/vbaProject.bin": b"\xd0\xcf\x11\xe0" + b"\0" * 60})
    target = _write(tmp_path, data, "book.xlsm")
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    edit = vaf.edit_workbook(target, [{"op": "set_values", "start": "H1",
                                       "values": [["=1+1"]]}])
    assert edit.recalc.state == "calculated", edit.recalc.reason_code
    members = json.loads(record.read_text(encoding="utf-8"))["members"]
    assert not [name for name in members if "vba" in name or "externalLink" in name], members


def test_the_theme_and_custom_properties_stay_out(tmp_path, monkeypatch):
    """A file with its own theme and custom document properties, edited: the copy holds
    openpyxl's default theme and no custom properties, and it is calculated. MUTATION: keep
    the file's theme - red; keep the custom properties - red (the allowlist refuses either,
    nothing is calculated)."""
    from openpyxl.packaging.custom import StringProperty
    from openpyxl.writer.theme import theme_xml
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.custom_doc_props.append(StringProperty(name="Owner", value="Alice"))
    data = rewrite(saved(wb), {"xl/theme/theme1.xml": lambda x: x.replace(
        b'name="Office Theme"', b'name="Corporate"', 1)})
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    edit = vaf.edit_workbook(_write(tmp_path, data), [{"op": "set_values", "start": "H1",
                                                       "values": [[1]]}])
    assert edit.recalc.state == "calculated", edit.recalc.reason_code
    with zipfile.ZipFile(io.BytesIO((tmp_path / "record.json.copy").read_bytes())) as zf:
        assert "docProps/custom.xml" not in zf.namelist()
        assert zf.read("xl/theme/theme1.xml") == theme_xml.encode("utf-8")


def test_a_legacy_drawing_stays_out():
    """A sheet whose model names a VML drawing (comments, form controls): the copy names
    none. MUTATION: keep the legacy drawing - red (the allowlist refuses the copy)."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.active.legacy_drawing = "xl/drawings/vmlDrawing1.vml"
    copy = workbook_recalc.prepare(wb).copy
    with zipfile.ZipFile(io.BytesIO(copy)) as zf:
        assert b"legacyDrawing" not in zf.read("xl/worksheets/sheet1.xml")


def test_the_edit_is_prepared_from_its_own_model(tmp_path, monkeypatch):
    """The edit prepares the copy from the workbook it just saved: no second load of the
    saved bytes. MUTATION: load the saved file again for the copy - red."""
    from vaf.core import workbook_edit
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    fake_recalculator(monkeypatch)
    loads = []
    real = workbook_edit._load_workbook

    def counted(*args, **kwargs):
        loads.append(args[2])
        return real(*args, **kwargs)

    monkeypatch.setattr(workbook_edit, "_load_workbook", counted)
    monkeypatch.setattr(workbook_recalc, "_load_workbook", counted)
    edit = vaf.edit_workbook(_write(tmp_path, _two_cells()),
                             [{"op": "set_values", "start": "H1", "values": [[1]]}])
    # The readback streams the saved bytes; the copy needs no load of its own.
    assert edit.recalc.state == "calculated" and loads.count("edit") == 1
    assert "read" not in loads, loads


def _long_formulas(count: int, length: int = 1_000) -> bytes:
    """``count`` formulas of about ``length`` characters on Data, reading Data!A1, and one
    ``CELL`` on Other: the removed cell is on a sheet none of them reads, so the dependency
    pass only reads them, it never compares."""
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("Data")
    wb.create_sheet("Other").append(['=CELL("filename")'])
    body = "+".join(["A1"] * (length // 3))
    for _row in range(count):
        ws.append([1, "=" + body])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_long_formulas_stop_the_pass_not_the_edit(tmp_path, monkeypatch):
    """3,000 formulas of 1,000 characters and one CELL: reading them for their references
    is charged by their length before the tokenizer runs, so the bound stops the pass
    (``too_complex``) before it takes the request's time; the edit is saved, no child starts
    and no value is written. MUTATION: charge a formula 1 whatever its length - red."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 400_000)
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    edit = vaf.edit_workbook(_write(tmp_path, _long_formulas(3_000)),
                             [{"op": "set_values", "sheet": "Data", "start": "D1",
                               "values": [[7]]}])
    assert (edit.recalc.state, edit.recalc.reason_code) == ("failed", "too_complex")
    assert not record.exists()
    values = _values(edit.data, "Data")
    assert values["D1"] == 7 and values["B1"] is None


def test_the_deadline_stops_the_preparation(monkeypatch):
    """A request with no time left for the work before the child: the preparation stops
    (``no_time``), the recalculator turns failed, an edit stands. MUTATION: never look at
    the clock - red."""
    calc = fake_recalculator(monkeypatch)
    wb = openpyxl.load_workbook(io.BytesIO(_two_cells()))
    prepared, failed = workbook_recalc.prepared_for(dict(calc), wb, time.monotonic())
    assert prepared is None and failed == {"state": "failed", "reason": "no_time",
                                           "engine": "host"}


def test_the_deadline_stops_the_write_plan(tmp_path, monkeypatch):
    """Time that runs out between the preparation and the plan: the plan stops, no child
    starts, no value is written. MUTATION: no clock in the plan - red."""
    record = tmp_path / "record.json"
    calc = fake_recalculator(monkeypatch, f"record={record}")
    data = _two_cells()
    prepared = _prepare_from(data)
    prepared._work.end = time.monotonic() - 1
    out, report = _local(data, dict(calc), prepared, max_bytes=10 << 20,
                         max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert (report["state"], report["reason"], out) == ("failed", "no_time", data)
    assert not record.exists()


def test_the_deadline_stops_the_dependency_pass():
    """The dependency pass looks at the clock as it works. MUTATION: count without the
    clock - red."""
    homes = [(0, row, 1, "A1+1", (row, 1, row, 1)) for row in range(2, 2_000)]
    with pytest.raises(workbook_recalc._NoPass, match="no_time"):
        workbook_recalc._tainted({"s": 0}, homes, {0: [(1, 1, 1, 1)]},
                                 work=workbook_recalc._Work(time.monotonic() - 1))


def test_a_single_cell_clear_looks_up_one_cell():
    """Clearing one cell never walks the sheet's stored cells. MUTATION: always walk them -
    red."""
    class NoWalk(dict):
        def __iter__(self):
            raise AssertionError("walked the sheet")

    wb = openpyxl.Workbook()
    ws = wb.active
    for row in range(1, 50):
        ws.cell(row, 1, row)
    ws._cells = NoWalk(ws._cells)
    workbook_recalc._clear(ws, (3, 1, 3, 1), workbook_recalc._Work())
    assert ws._cells[(3, 1)].value is None and ws._cells[(4, 1)].value == 4


def test_a_comparison_is_charged_as_it_runs(monkeypatch):
    """300 formulas reading the first of 2,000 removed cells: each finds it at the first
    comparison and is charged for that one, so the pass stays under a bound of 100,000
    (charging every rectangle up front would be 600,000). MUTATION: charge all rectangles
    before the search - red."""
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 100_000)
    roots = {0: [(row, 1, row, 1) for row in range(1, 2_001)]}
    homes = [(0, row, 3, "A1+1", (row, 3, row, 3)) for row in range(1, 301)]
    assert len(workbook_recalc._tainted({"s": 0}, homes, roots)) == 300


def test_a_sheet_position_with_a_chart_sheet_gets_no_value(monkeypatch):
    """With a chart sheet before ``Calc``, ``SHEET()`` and ``SHEETS()`` count it in Excel but
    the copy holds worksheets only: they and their dependent get no value, an independent
    formula does; without a chart sheet they are calculated. MUTATION: ignore the chart
    sheet - red."""
    from openpyxl.chart import BarChart, Reference
    fake_recalculator(monkeypatch)

    def book(chart: bool) -> bytes:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Calc"
        ws["A1"] = "=SHEET()"
        ws["A2"] = "=_xlfn.SHEETS()"
        ws["A3"] = "=A1+1"
        ws["A4"] = "=1+1"
        ws["B1"] = 3
        if chart:
            sheet = wb.create_chartsheet("Chart", 0)
            bars = BarChart()
            bars.add_data(Reference(ws, min_col=2, min_row=1, max_row=1))
            sheet.add_chart(bars)
        return saved(wb)

    out, _report = _local(book(True), workbook_recalc.find_recalculator(),
                          max_bytes=10 << 20, max_unpacked_bytes=128 << 20,
                          max_cells=500_000)
    values = _values(out, "Calc")
    assert (values["A1"], values["A2"], values["A3"], values["A4"]) == (None, None, None, 42)
    out, _report = _local(book(False), workbook_recalc.find_recalculator(),
                          max_bytes=10 << 20, max_unpacked_bytes=128 << 20,
                          max_cells=500_000)
    assert _values(out, "Calc")["A1"] == 42


@pytest.mark.parametrize("side", ["file", "model"])
def test_a_disagreeing_array_formula_roots_its_whole_range(monkeypatch, side):
    """An array formula over B1:B2 read differently by the file and the model: C1 reads
    B2, past the anchor, and gets no value; D1 does. ``file``: the file's cell is odd (an
    element beside its ``f``) and only the file's reading has the range; ``model``: only
    the model's reading has it (its text differs). MUTATION: root the file's anchor only -
    red (file); root the model's anchor only - red (model)."""
    fake_recalculator(monkeypatch)
    wb = openpyxl.Workbook()
    wb.active["B1"] = "=1+1"
    wb.active["C1"] = "=B2+1"
    wb.active["D1"] = "=5"
    data = saved(wb)
    key = ("Sheet", 1, 2)
    if side == "file":
        data = rewrite(data, {"xl/worksheets/sheet1.xml": lambda x: x.replace(
            b'<c r="B1"><f>1+1</f><v></v></c>',
            b'<c r="B1"><f t="array" ref="B1:B2">1+1</f><v></v><x/></c>')})
        prepared = _prepare_from(data)
        prepared.rects.pop(key)
    else:
        prepared = _prepare_from(data)
        prepared.formulas[key] = "2+2"
        prepared.rects[key] = (1, 2, 2, 2)
    out, _report = _local(data, workbook_recalc.find_recalculator(), prepared,
                          max_bytes=10 << 20, max_unpacked_bytes=128 << 20,
                          max_cells=500_000)
    values = _values(out)
    assert (values["B1"], values["C1"], values["D1"]) == (None, None, 42)


def test_one_part_named_by_two_sheets_gets_no_value(monkeypatch):
    """Two sheets whose relationships name one worksheet part: which sheet's value would
    land there is in doubt, so none is written. MUTATION: plan each sheet anyway - red."""
    fake_recalculator(monkeypatch)
    wb = openpyxl.Workbook()
    wb.active.title = "A"
    wb.active["A1"] = "=1+1"
    wb.create_sheet("B")["A1"] = "=2+2"
    data = rewrite(saved(wb), {"xl/_rels/workbook.xml.rels": lambda x: x.replace(
        b"/xl/worksheets/sheet2.xml", b"/xl/worksheets/sheet1.xml")})
    out, report = _local(data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
                         max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert _values(out, "A")["A1"] is None and report["calculated"] == 0


# A sheet's id attributes in a seeded draw, read by the scan and by openpyxl.
_ID_ATTRS = ('r:id="{}"', 's:id="{}"', 'x:id="{}"', 'id="{}"')
# (attributes, the part sheet S must map to)
_ID_REGRESSIONS = [(('s:id="rId2"', 'r:id="rId1"'), "xl/worksheets/sheet1.xml"),
                   (('id="rId2"', 's:id="rId1"', 'x:id="rId1"'), "xl/worksheets/sheet2.xml")]


def _id_book(attrs: tuple) -> bytes:
    wb = openpyxl.Workbook()
    wb.active.title = "S"
    wb.active["A1"] = 5
    wb.create_sheet("T")["A1"] = 100
    spelled = " ".join(attrs)

    def book(xml: bytes) -> bytes:
        xml = xml.replace(b'<sheet xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
                          b'2006/relationships" name="S" sheetId="1" state="visible" '
                          b'r:id="rId1"/>',
                          b'<sheet xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
                          b'2006/relationships" xmlns:s="http://purl.oclc.org/ooxml/'
                          b'officeDocument/relationships" xmlns:x="urn:other" name="S" '
                          b'sheetId="1" ' + spelled.encode() + b"/>")
        return xml
    return rewrite(saved(wb), {"xl/workbook.xml": book})


def _id_mismatch(attrs: tuple) -> bool:
    """Whether the scan maps sheet S to another part than the one openpyxl loaded for it
    (known by its A1: 5 in sheet1.xml, 100 in sheet2.xml; openpyxl reads any part an id
    names as a worksheet, the styles part included, which gives an empty sheet). A sheet the
    scan does not map is no mismatch: the sheets then differ and no value is written."""
    from vaf.core.office_package import _checked_package, _load_workbook
    data = _id_book(attrs)
    try:
        model = _load_workbook(openpyxl, data, "read",
                               _checked_package(data, "read", 128 << 20, 500_000))
        loaded = model["S"]["A1"].value
    except Exception:
        return False
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = frozenset(zf.namelist())
        mapped = dict(workbook_recalc._sheets(zf, names, "xl/workbook.xml"))
    if "S" not in mapped:
        return False
    return mapped["S"] != {5: "xl/worksheets/sheet1.xml",
                           100: "xl/worksheets/sheet2.xml"}.get(loaded)


@pytest.mark.parametrize("attrs,part", _ID_REGRESSIONS)
def test_the_sheet_id_is_read_as_openpyxl_reads_it(attrs, part):
    """Regression rows the fuzz found: the rewrite applied, and the scan maps sheet S to
    exactly the part openpyxl loaded for it. MUTATION: take the first id in either
    relationships namespace - red."""
    data = _id_book(attrs)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert " ".join(attrs).encode() in zf.read("xl/workbook.xml")
        mapped = dict(workbook_recalc._sheets(zf, frozenset(zf.namelist()), "xl/workbook.xml"))
    assert mapped.get("S") == part
    assert not _id_mismatch(attrs)


def test_fuzz_sheet_ids():
    """Seeded fuzz (seed 517404, 150 draws): one to four id attributes of the four kinds in
    any order, each naming one of the two worksheets or the styles part; oracle: the part
    the scan maps sheet S to is the one openpyxl loaded for S."""
    import random
    draw = random.Random(517404)
    bad = []
    for _ in range(150):
        kinds = draw.sample(_ID_ATTRS, draw.randint(1, 4))
        attrs = tuple(kind.format(draw.choice(("rId1", "rId2", "rId3"))) for kind in kinds)
        if _id_mismatch(attrs):
            bad.append(attrs)
    assert not bad, bad[:3]


def test_windows_without_a_job_never_starts_the_child(monkeypatch):
    """The job is made before LibreOffice starts: without one, nothing is started at all.
    MUTATION: start the child first - red."""
    from vaf.core import win_job
    started = []
    monkeypatch.setattr(workbook_recalc, "_use_job", lambda in_worker: not in_worker)
    monkeypatch.setattr(win_job, "create_job", lambda **kw: None)
    monkeypatch.setattr(workbook_recalc.subprocess, "Popen",
                        lambda *a, **k: started.append(a) or (_ for _ in ()).throw(OSError()))
    assert workbook_recalc.run_soffice(_fake_program(), _single_formula(), convert_to="pdf",
                                       suffix=".docx", timeout_s=5, max_bytes=1 << 20) \
        == (b"", "not_started")
    calc = fake_recalculator(monkeypatch, lane="container")
    assert workbook_recalc._run_child(calc, b"x", 5, 1 << 20, False) == (b"", "not_started")
    assert started == []


def test_a_workbook_without_formulas_is_not_saved_again(monkeypatch):
    """No formula in the model: nothing to calculate, so the copy is not written (an edit
    of a large sheet of values pays no second save). MUTATION: save it anyway - red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = 5
    monkeypatch.setattr(type(wb), "save", lambda *a, **k: pytest.fail("saved"))
    prepared = workbook_recalc.prepare(wb)
    assert prepared.copy == b"" and prepared.formulas == {}


def test_a_save_over_the_limit_is_not_prepared(tmp_path, monkeypatch):
    """An edit whose save is already over the size limit is refused without preparing the
    copy first. MUTATION: prepare before the size check - red."""
    from vaf.core import workbook_edit
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    fake_recalculator(monkeypatch)
    calls = []
    monkeypatch.setattr(workbook_recalc, "prepared_for",
                        lambda *a, **k: calls.append(a) or (None, a[0]))
    with pytest.raises(vaf.OfficeFileUnreadable, match="too large to save"):
        workbook_edit.edit_workbook(None, [{"op": "set_values", "start": "A1",
                                            "values": [["=1+1"]]}], max_bytes=1_000)
    assert calls == []


def test_a_printed_protected_sheet_is_still_calculated():
    """Protection, print area and titles, page setup, header and footer, print options,
    page breaks, a sorted table and workbook protection are not what values need: the
    clean-up drops them, so the copy passes the allowlist and holds none of them.
    MUTATION: keep any one of them - red (the allowlist refuses the copy)."""
    from openpyxl.worksheet.filters import SortState
    from openpyxl.worksheet.pagebreak import Break
    from openpyxl.worksheet.table import Table
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Name", "Amount"])
    for row in range(2, 6):
        ws.append([f"n{row}", row])
    ws["D1"] = "=SUM(B2:B5)"
    table = Table(displayName="T", ref="A1:B5")
    table.sortState = SortState(ref="A2:B5")
    ws.add_table(table)
    ws.protection.sheet = True
    ws.print_area = "A1:B5"
    ws.print_title_rows = "1:1"
    ws.page_setup.orientation = "landscape"
    ws.oddHeader.center.text = "Head"
    ws.print_options.gridLines = True
    ws.row_breaks.append(Break(id=3))
    ws.col_breaks.append(Break(id=1))
    wb.security.lockStructure = True
    prepared = _prepare_from(saved(wb))
    with zipfile.ZipFile(io.BytesIO(prepared.copy)) as zf:
        everything = b"".join(zf.read(name) for name in zf.namelist())
    for gone in (b"sheetProtection", b"Print_Area", b"Print_Titles", b"pageSetup",
                 b"headerFooter", b"printOptions", b"rowBreaks", b"colBreaks", b"sortState",
                 b"workbookProtection"):
        assert gone not in everything, gone


# ---- a call as LibreOffice reads it, a neutral scratch folder, the counted plan --------------

# Measured with LibreOffice as the oracle: it computes a call with no separator or with ASCII
# spaces between name and bracket; tab, line breaks, NBSP, U+3000, U+2028 and a zero-width
# space gave no call.
_CALL_SEPARATORS = ("", " ", "  ", "   ")
_CALL_PREFIXES = ("{c}", "@{c}", "_xlfn.{c}", "+{c}", "({c})", "IF(1,{c})", '"a"&{c}', "-{c}",
                  "SUM({c})", "1+{c}*2")
_CALL_NAMES = (("CELL", '"filename"'), ("INFO", '"system"'), ("INFO", '"osversion"'),
               ("cell", '"filename"'), ("InFo", '"release"'), ("GETPIVOTDATA", '"a",A1'),
               ("ıNFO", '"system"'))


def test_fuzz_the_judge_reads_a_call_as_libreoffice_does():
    """Seeded (seed 517505, 300 draws): a host function with any number of ASCII spaces
    before its bracket, under any prefix, in a cell or a defined name's text, is refused,
    with the same judge for both. MUTATION: read only openpyxl's function tokens - red."""
    import random
    draw = random.Random(517505)
    missed = []
    for _ in range(300):
        name, argument = draw.choice(_CALL_NAMES)
        call = name + draw.choice(_CALL_SEPARATORS) + "(" + argument + ")"
        text = draw.choice(_CALL_PREFIXES).format(c=call)
        if not workbook_recalc.not_calculated_here(text):
            missed.append(text)
    assert not missed, missed[:5]
    # The same reading of a call holds where no host name is involved: a position call and
    # a computed reference with spaces before the bracket are calls.
    assert workbook_recalc.reads_position("_xlfn.SHEETS  ()")
    assert workbook_recalc.references('INDIRECT ("A1")', 0, {"s": 0}) is None


def test_text_that_only_looks_like_a_call_is_calculated():
    """A function's name inside a string, a cell before a bracket and plain arithmetic are
    no calls of a host function. MUTATION: refuse whatever holds the name - red."""
    for text in ('"CELL (x)"&1', '"INFO("&"x"', "A1 (B1)", "SUM (A1:A2)", "A1+1"):
        assert not workbook_recalc.not_calculated_here(text), text


@pytest.mark.parametrize("path", ["edit", "raw"])
def test_a_call_with_spaces_never_reads_the_machine(tmp_path, monkeypatch, path):
    """``CELL ("filename")``, ``INFO  ("system")`` and a defined name holding
    ``CELL ("filename")`` get no value on real LibreOffice, nor do their dependents, and no
    value in the file shows the host; an independent formula is calculated. MUTATION: read
    only openpyxl's function tokens - red."""
    from openpyxl.workbook.defined_name import DefinedName
    from vaf.core import workbook_worker
    if not _real_lane("host"):
        pytest.skip("no host lane here")
    if workbook_worker.neutral_temp() is None:
        pytest.skip("the strict host rule takes this workbook (Windows): tested on its own")
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", "host")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = '=CELL ("filename")'
    ws["A2"] = '=INFO  ("system")'
    ws["A3"] = "=host"
    ws["A4"] = "=A1&A2"
    ws["A5"] = "=2+3"
    wb.defined_names["host"] = DefinedName("host", attr_text='CELL ("filename")')
    target = _write(tmp_path, saved(wb))
    if path == "edit":
        result = vaf.edit_workbook(target, [{"op": "set_values", "start": "C1",
                                             "values": [[1]]}])
        report, data = result.recalc, result.data
    else:
        report = vaf.recalculate_workbook(target)
        data = report.data
    assert report.state == "calculated", report.reason_code
    values = _values(data)
    assert [values[ref] for ref in ("A1", "A2", "A3", "A4")] == [None] * 4
    assert values["A5"] == 5
    assert not any("file" in str(value).casefold() or "linux" in str(value).casefold()
                   for value in values.values())


def test_a_lookalike_letter_is_read_as_its_upper_case():
    """``ıNFO(`` upper-cases to ``INFO(``: the text check lets it through to the judge, which
    refuses it (LibreOffice answers #NAME? for it, measured). MUTATION: check the case-folded
    text only - red."""
    assert workbook_recalc._prechecked('ıNFO("system")')
    assert workbook_recalc.not_calculated_here('ıNFO("system")')
    # A host function's bare name is judged as its call is (LibreOffice: #NAME?).
    assert workbook_recalc.not_calculated_here("CELL+1")


def test_a_defined_name_reading_a_sheet_position_is_removed_with_a_chart_sheet(monkeypatch):
    """With a chart sheet, a name holding ``SHEETS()`` is removed like a refused name and its
    reader gets no value; a string holding ``"SHEET()"`` is no call and is calculated.
    MUTATION: judge names without the chart sheet rule - red; take the text pattern as a
    call - red."""
    from openpyxl.chart import BarChart, Reference
    from openpyxl.workbook.defined_name import DefinedName
    fake_recalculator(monkeypatch)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Calc"
    ws["A1"] = "=tabs"
    ws["A2"] = '="SHEET()"'
    ws["A3"] = "=1+1"
    ws["B1"] = 3
    wb.defined_names["tabs"] = DefinedName("tabs", attr_text="_xlfn.SHEETS()")
    sheet = wb.create_chartsheet("Chart", 0)
    bars = BarChart()
    bars.add_data(Reference(ws, min_col=2, min_row=1, max_row=1))
    sheet.add_chart(bars)
    out, _report = _local(saved(wb), workbook_recalc.find_recalculator(), max_bytes=10 << 20,
                          max_unpacked_bytes=128 << 20, max_cells=500_000)
    values = _values(out, "Calc")
    assert values["A1"] is None and values["A2"] is not None and values["A3"] == 42


def test_the_scratch_paths_name_no_account(tmp_path, monkeypatch):
    """With this process's temporary folder and home under a folder named after an account,
    LibreOffice's command line, working folder, profile and temporary folders, in the worker
    and outside it, hold no part of that name: they lie in a neutral folder.
    MUTATION: make the worker's folder in the default temporary folder - red; make the
    runner's folder there - red."""
    import tempfile
    from vaf.core import workbook_worker
    if workbook_worker.neutral_temp() is None:
        pytest.skip("no neutral folder here (Windows): a named boundary, see neutral_temp")
    personal = tmp_path / "alice-account"
    (personal / "tmp").mkdir(parents=True)
    monkeypatch.setattr(tempfile, "tempdir", str(personal / "tmp"))
    monkeypatch.setenv("HOME", str(personal))
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    assert vaf.edit_workbook(None, _budget_ops()).recalc.state == "calculated"
    workbook_recalc.run_soffice(_fake_program() + [f"--fake=record={tmp_path / 'r2.json'}"],
                                _single_formula(), convert_to="pdf", suffix=".docx",
                                timeout_s=20, max_bytes=1 << 20)
    for path in (record, tmp_path / "r2.json"):
        got = json.loads(path.read_text(encoding="utf-8"))
        seen = " ".join([*got["argv"], got["cwd"], *filter(None, got["tmp"].values())])
        assert "alice-account" not in seen, seen
        assert "-env:UserInstallation=file://" in seen


# The selector itself, as imported: a test elsewhere may replace it to stand in for a host
# without a neutral folder.
_NEUTRAL_TEMP = workbook_worker.neutral_temp


class _Stat:
    def __init__(self, mode: int, uid: int = 0):
        self.st_mode, self.st_uid = mode, uid


@pytest.mark.parametrize("tmp,var,writable,expected", [
    ((0o41777, 0), (0o41777, 0), True, "/tmp"),          # sticky, root's: the usual /tmp
    ((0o40700, 1000), (0o41777, 0), True, "/tmp"),       # this account's own, no one else
    ((0o40775, 0), (0o41777, 0), True, "/var/tmp"),      # group-writable, not sticky
    ((0o40777, 0), (0o41777, 0), True, "/var/tmp"),      # world-writable, not sticky
    ((0o40707, 0), (0o41777, 0), True, "/var/tmp"),      # others may write, its group not
    ((0o41777, 4242), (0o41777, 0), True, "/var/tmp"),   # owned by another account
    ((0o101777, 0), (0o41777, 0), True, "/var/tmp"),     # not a directory
    ((0o41777, 0), (0o41777, 0), False, None),           # not writable here
    (None, (0o41777, 0), True, "/var/tmp"),              # no /tmp
    ((0o40777, 0), (0o40775, 0), True, None),            # neither qualifies
])
def test_the_neutral_folder_selector(monkeypatch, tmp, var, writable, expected):
    """The neutral folder is /tmp, else /var/tmp: a directory, owned by root or this
    account, sticky or written by no one but its owner, and writable here; None otherwise
    (simulated file system, so the result is the same on every machine). MUTATION: drop any
    one of those checks - red; drop the /var/tmp fallback - red."""
    from vaf.core import workbook_worker
    stats = {"/tmp": tmp, "/var/tmp": var}
    real_stat, real_access = os.stat, os.access

    # os is one module for the whole process: only the two candidates are simulated.
    def stat(path, *args, **kwargs):
        if path not in stats:
            return real_stat(path, *args, **kwargs)
        if stats[path] is None:
            raise FileNotFoundError(path)
        return _Stat(*stats[path])

    def access(path, mode, *args, **kwargs):
        return writable if path in stats else real_access(path, mode, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(workbook_worker.os, "name", "posix")
        patched.setattr(workbook_worker.os, "stat", stat)
        patched.setattr(workbook_worker.os, "access", access)
        patched.setattr(workbook_worker.os, "getuid", lambda: 1000, raising=False)
        found = _NEUTRAL_TEMP()
    assert found == expected


def test_windows_has_no_neutral_folder(monkeypatch):
    """On Windows there is none. MUTATION: give Windows a folder - red."""
    from vaf.core import workbook_worker
    monkeypatch.setattr(workbook_worker.os, "name", "nt")
    assert _NEUTRAL_TEMP() is None


@pytest.mark.parametrize("lane,neutral,strict", [("host", None, True), ("host", "/tmp", False),
                                                 ("container", None, False)])
def test_the_request_says_when_the_host_lane_is_strict(monkeypatch, lane, neutral, strict):
    """The request decides the strict rule where the worker's folder is chosen: the host
    lane without a neutral folder. MUTATION: decide it without the lane - red; without the
    folder - red."""
    from vaf.core import workbook_worker
    monkeypatch.setattr(workbook_worker, "neutral_temp", lambda: neutral)
    monkeypatch.setattr(workbook_recalc, "_discover", lambda mode: (lane, "/usr/bin/x"))
    monkeypatch.setattr(workbook_recalc, "container_argv", lambda *a: ["docker"])
    import vaf.core.workbook_pool as pool
    monkeypatch.setattr(pool, "_settings", lambda: {"memory_mb": 512})
    assert workbook_recalc.find_recalculator("auto")["strict"] is strict


def test_a_strict_host_lane_takes_no_cell_or_info(monkeypatch):
    """With the strict rule (Windows without Docker), a workbook that holds the letters cell
    or info anywhere, in a cell or a defined name, is not handed over (``refused_copy``);
    one that does not is, and without the rule both are. MUTATION: drop that rule - red;
    drop it for names - red."""
    from openpyxl.workbook.defined_name import DefinedName
    calc = fake_recalculator(monkeypatch)

    def book(text: str):
        wb = openpyxl.Workbook()
        wb.active["A1"] = text
        wb.active["A2"] = "=1+1"
        return wb

    strict = {**calc, "strict": True}
    prepared, failed = workbook_recalc.prepared_for(dict(strict), book('="cells"&1'))
    assert prepared is None and failed["reason"] == "refused_copy"
    named = book("=2+2")
    named.defined_names["n"] = DefinedName("n", attr_text='"info"')
    prepared, failed = workbook_recalc.prepared_for(dict(strict), named)
    assert prepared is None and failed["reason"] == "refused_copy"
    prepared, same = workbook_recalc.prepared_for(dict(strict), book("=2+2"))
    assert prepared is not None and same == strict
    prepared, same = workbook_recalc.prepared_for(dict(calc), book('="cells"&1'))
    assert prepared is not None


def _ref_formulas(count: int, length: int = 1_000) -> bytes:
    """``count`` formulas of about ``length`` characters holding ``#REF!``: none is refused,
    every one wants a value, and the write-in reads each for its ``#REF!``."""
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("Data")
    body = "#REF!+" + "+".join(["A1"] * (length // 3))
    for _row in range(count):
        ws.append([1, "=" + body])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_reading_ref_errors_in_the_plan_is_counted(tmp_path, monkeypatch):
    """600 long formulas holding ``#REF!``: the plan's reading of them is charged before the
    tokenizer runs, so the bound stops the pass (``too_complex``) and the edit is saved.
    MUTATION: read them uncharged - red."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 200_000)
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    edit = vaf.edit_workbook(_write(tmp_path, _ref_formulas(600)),
                             [{"op": "set_values", "sheet": "Data", "start": "D1",
                               "values": [[7]]}])
    assert (edit.recalc.state, edit.recalc.reason_code) == ("failed", "too_complex")
    assert not record.exists() and _values(edit.data, "Data")["D1"] == 7


def test_translating_shared_formulas_in_the_plan_is_counted(monkeypatch):
    """A shared formula of 1,000 characters followed by 400 cells: each follower's
    translation by openpyxl is charged, so the bound stops the pass. MUTATION: translate
    uncharged - red."""
    fake_recalculator(monkeypatch)
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 200_000)
    body = "+".join(["A1"] * 333)
    wb = openpyxl.Workbook()
    wb.active["B1"] = "=" + body
    data = saved(wb)
    followers = b"".join(b'<row r="%d"><c r="B%d"><f t="shared" si="0"/><v></v></c></row>'
                         % (row, row) for row in range(2, 402))
    data = rewrite(data, {"xl/worksheets/sheet1.xml": lambda x: x.replace(
        b'<c r="B1"><f>', b'<c r="B1"><f t="shared" ref="B1:B401" si="0">').replace(
        b"</row></sheetData>", b"</row>" + followers + b"</sheetData>")})
    prepared = _prepare_from(data)
    out, report = _local(data, workbook_recalc.find_recalculator(), prepared,
                         max_bytes=10 << 20, max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert (report["state"], report["reason"]) == ("failed", "too_complex")


def test_a_sheet_outside_the_sheet_list_is_none():
    """Only a ``sheet`` child of the workbook's ``sheets`` maps a name, as openpyxl reads it;
    one in an extension does not, and two sheet lists are refused. MUTATION: take every
    element named sheet - red."""
    wb = openpyxl.Workbook()
    wb.active.title = "S"
    wb.create_sheet("T")
    data = rewrite(saved(wb), {"xl/workbook.xml": lambda x: x.replace(
        b"</workbook>", b'<extLst><ext uri="{X}"><x:sheet xmlns:x="http://schemas.openxml'
        b'formats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships" name="S" r:id="rId2"/></ext></extLst>'
        b"</workbook>")})
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        sheets = workbook_recalc._sheets(zf, frozenset(zf.namelist()), "xl/workbook.xml")
    assert sheets == [("S", "xl/worksheets/sheet1.xml"), ("T", "xl/worksheets/sheet2.xml")]
    twice = rewrite(saved(wb), {"xl/workbook.xml": lambda x: x.replace(
        b"</sheets>", b"</sheets><sheets/>")})
    with zipfile.ZipFile(io.BytesIO(twice)) as zf:
        with pytest.raises(vaf.OfficeFileUnreadable):
            workbook_recalc._sheets(zf, frozenset(zf.namelist()), "xl/workbook.xml")


def test_a_target_mode_is_compared_as_openpyxl_compares_it():
    """openpyxl treats only ``External`` as external and resolves ``external`` as a part of
    the package; the scan does the same. MUTATION: compare without case - red."""
    wb = openpyxl.Workbook()
    data = rewrite(saved(wb), {"xl/_rels/workbook.xml.rels": lambda x: x.replace(
        b'Id="rId1"', b'Id="rId1" TargetMode="external"')})
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        sheets = workbook_recalc._sheets(zf, frozenset(zf.namelist()), "xl/workbook.xml")
    assert sheets == [("Sheet", "xl/worksheets/sheet1.xml")]


RELS_NS = b"http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_PNS = b'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
_PRNS = b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
_PREL = b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
_PCT = b"application/vnd.openxmlformats-officedocument.spreadsheetml."


def _pivot_book() -> bytes:
    """A sheet with a formula and a pivot table over A1:B3, its cache and records, built
    by hand (openpyxl writes a pivot table only when it read one)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Item", "Amount"])
    ws.append(["a", 1])
    ws.append(["b", 2])
    ws["D1"] = "=SUM(B2:B3)"
    cache = (b"<pivotCacheDefinition " + _PNS + b" " + _PRNS + b' r:id="rR1" recordCount="2">'
             b'<cacheSource type="worksheet"><worksheetSource ref="A1:B3" sheet="Sheet"/>'
             b'</cacheSource><cacheFields count="2"><cacheField name="Item" numFmtId="0">'
             b'<sharedItems count="2"><s v="a"/><s v="b"/></sharedItems></cacheField>'
             b'<cacheField name="Amount" numFmtId="0"><sharedItems containsNumber="1" '
             b'containsInteger="1" minValue="1" maxValue="2"/></cacheField></cacheFields>'
             b"</pivotCacheDefinition>")
    records = (b"<pivotCacheRecords " + _PNS + b' count="2"><r><x v="0"/><n v="1"/></r>'
               b'<r><x v="1"/><n v="2"/></r></pivotCacheRecords>')
    table = (b"<pivotTableDefinition " + _PNS + b' name="P1" cacheId="1" dataCaption="Values"'
             b' updatedVersion="6" minRefreshableVersion="3" createdVersion="6" outline="1"'
             b' outlineData="1"><location ref="F1:G4" firstHeaderRow="1" firstDataRow="1"'
             b' firstDataCol="1"/><pivotFields count="2"><pivotField axis="axisRow"'
             b' showAll="0"><items count="3"><item x="0"/><item x="1"/><item t="default"/>'
             b'</items></pivotField><pivotField dataField="1" showAll="0"/></pivotFields>'
             b'<rowFields count="1"><field x="0"/></rowFields><rowItems count="3"><i><x/></i>'
             b'<i><x v="1"/></i><i t="grand"><x/></i></rowItems><colItems count="1"><i/>'
             b'</colItems><dataFields count="1"><dataField name="Sum of Amount" fld="1"'
             b' baseField="0" baseItem="0"/></dataFields></pivotTableDefinition>')
    types = (b'<Override PartName="/xl/pivotTables/pivotTable1.xml" ContentType="' + _PCT
             + b'pivotTable+xml"/><Override PartName="/xl/pivotCache/pivotCacheDefinition1.xml"'
             b' ContentType="' + _PCT + b'pivotCacheDefinition+xml"/><Override PartName="/xl/'
             b'pivotCache/pivotCacheRecords1.xml" ContentType="' + _PCT
             + b'pivotCacheRecords+xml"/></Types>')
    return rewrite(saved(wb), {
        "[Content_Types].xml": lambda x: x.replace(b"</Types>", types),
        "xl/_rels/workbook.xml.rels": lambda x: x.replace(
            b"</Relationships>", b'<Relationship Type="' + RELS_NS + b'pivotCacheDefinition" '
            b'Target="pivotCache/pivotCacheDefinition1.xml" Id="rP1"/></Relationships>'),
        "xl/workbook.xml": lambda x: x.replace(
            b"</sheets>", b'</sheets><pivotCaches><pivotCache cacheId="1" ' + _PRNS
            + b' r:id="rP1"/></pivotCaches>')},
        add={"xl/worksheets/_rels/sheet1.xml.rels": _PREL + b'<Relationship Id="rT1" Type="'
             + RELS_NS + b'pivotTable" Target="../pivotTables/pivotTable1.xml"/>'
             b"</Relationships>",
             "xl/pivotTables/pivotTable1.xml": table,
             "xl/pivotTables/_rels/pivotTable1.xml.rels": _PREL + b'<Relationship Id="rC1" '
             b'Type="' + RELS_NS + b'pivotCacheDefinition" Target="../pivotCache/'
             b'pivotCacheDefinition1.xml"/></Relationships>',
             "xl/pivotCache/pivotCacheDefinition1.xml": cache,
             "xl/pivotCache/_rels/pivotCacheDefinition1.xml.rels": _PREL + b'<Relationship '
             b'Id="rR1" Type="' + RELS_NS + b'pivotCacheRecords" Target="pivotCacheRecords1.xml"'
             b"/></Relationships>",
             "xl/pivotCache/pivotCacheRecords1.xml": records})


def test_an_edit_of_a_pivot_workbook_is_calculated(tmp_path, monkeypatch):
    """The edit's own save lists its pivot tables on the workbook; the copy drops them, so
    the pass runs and the person's file keeps the pivot table. MUTATION: keep the
    workbook's pivot list - red (the allowlist refuses the copy)."""
    record = tmp_path / "record.json"
    fake_recalculator(monkeypatch, f"record={record}")
    assert len(openpyxl.load_workbook(io.BytesIO(_pivot_book())).active._pivots) == 1
    edit = vaf.edit_workbook(_write(tmp_path, _pivot_book()),
                             [{"op": "set_values", "start": "D2", "values": [["=D1*2"]]}])
    assert edit.recalc.state == "calculated", edit.recalc.reason_code
    assert "xl/pivotTables/pivotTable1.xml" in zipfile.ZipFile(io.BytesIO(edit.data)).namelist()
    assert not [m for m in json.loads(record.read_text(encoding="utf-8"))["members"]
                if "pivot" in m]


def test_the_clock_leaves_the_reserve(monkeypatch):
    """The work before the child stops once the deadline less the calculator's reserve and
    the child's minimum has passed, not at the deadline itself: 5 s left with a 10 s
    reserve stops it. MUTATION: stop at the deadline - red."""
    calc = fake_recalculator(monkeypatch, reserve_s=10)
    wb = openpyxl.load_workbook(io.BytesIO(_two_cells()))
    prepared, failed = workbook_recalc.prepared_for(dict(calc), wb, time.monotonic() + 5)
    assert prepared is None and failed["reason"] == "no_time"


def test_structured_references_are_charged_where_prepare_reads_them(monkeypatch):
    """300 formulas of many structured references: prepare's text check sends each through
    the tokenizer and charges it first, by its length and its bracket scans, so the bound
    stops the preparation. MUTATION: charge a formula 10 whatever it holds - red."""
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 200_000)
    wb = openpyxl.Workbook()
    for row in range(1, 301):
        wb.active.cell(row, 3, "=" + "+".join(["T[[#This Row],[x]]"] * 40))
    with pytest.raises(workbook_recalc._NoPass, match="too_complex"):
        workbook_recalc.prepare(wb)


def test_the_bracket_scans_are_charged():
    """Reading a formula costs its length and a share of the brackets its groups scan, the
    tokenizer's quadratic part. MUTATION: charge the length only - red."""
    from vaf.core.workbook_edit import _bracket_work
    text = "+".join(["T[[#This Row],[x]]"] * 400)
    _groups, scanned = _bracket_work("=" + text)
    assert workbook_recalc._read_cost(text) == 10 + len(text) + scanned // 8
    assert workbook_recalc._read_cost("A1+1") == 14


def test_a_one_cell_clear_is_charged():
    """A clear costs what it looks at: one lookup for one cell. MUTATION: clear uncharged -
    red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = 1
    work = workbook_recalc._Work()
    workbook_recalc._clear(wb.active, (1, 1, 1, 1), work)
    assert work.used == 1


def test_every_clock_site_looks(monkeypatch):
    """The clock is read at each site: in the preparation per 4,096 cells, per worksheet and
    after the save; in the plan in its scan and in its write-in loop; in the dependency pass
    as it charges. MUTATION: drop any one site - red."""
    sites: dict = {}
    real = workbook_recalc._Work.check

    def spy(self):
        frame = sys._getframe(1)
        kind = "direct"
        if frame.f_code.co_name == "charge":
            frame, kind = frame.f_back, "charged"
        sites.setdefault((kind, frame.f_code.co_name), set()).add(frame.f_lineno)
        return real(self)

    monkeypatch.setattr(workbook_recalc._Work, "check", spy)
    monkeypatch.setattr(workbook_recalc, "_CHECK_EVERY", 1)
    fake_recalculator(monkeypatch)
    wb = openpyxl.Workbook()
    wb.active["A1"] = '=CELL("filename")'
    for row in range(2, 4_200):
        wb.active.cell(row, 2, f"=A{row - 1}+1")
    data = saved(wb)
    _local(data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
           max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert len(sites[("direct", "prepare")]) == 3, sites
    assert len(sites[("direct", "_write_plan")]) == 2, sites
    assert sites.get(("charged", "_tainted")), sites


def test_a_totals_row_formula_stays_out(monkeypatch):
    """A table whose totals row holds a formula: the copy keeps none in the table part, so
    it passes the allowlist and is calculated. MUTATION: keep the totals row formula - red."""
    from openpyxl.worksheet.table import Table, TableColumn, TableFormula
    fake_recalculator(monkeypatch)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["A", "B"])
    ws.append([1, 2])
    ws.append([None, "=SUBTOTAL(109,B2:B2)"])
    table = Table(displayName="T", ref="A1:B3", totalsRowCount=1)
    table._initialise_columns()
    table.tableColumns[1] = TableColumn(id=2, name="B", totalsRowFunction="custom",
                                        totalsRowFormula=TableFormula(attr_text="SUBTOTAL(109,T[B])"))
    ws.add_table(table)
    prepared = _prepare_from(saved(wb))
    with zipfile.ZipFile(io.BytesIO(prepared.copy)) as zf:
        assert b"totalsRowFormula" not in zf.read("xl/tables/table1.xml")


@pytest.mark.parametrize("edit", ["duplicate member", "override without member",
                                  "root namespace", "worksheet relationship", "override type",
                                  "default type"])
def test_the_copy_allowlist_refuses_more(edit):
    """More of what the allowlist refuses. MUTATION: drop that check - red."""
    good = _good_copy()
    if edit == "duplicate member":
        buffer = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(good)) as source, \
                zipfile.ZipFile(buffer, "w") as target:
            for name in source.namelist():
                target.writestr(name, source.read(name))
            with pytest.warns(UserWarning):
                target.writestr("xl/styles.xml", source.read("xl/styles.xml"))
        bad = buffer.getvalue()
    elif edit == "override without member":
        bad = rewrite(good, {"[Content_Types].xml": lambda x: x.replace(
            b"</Types>", b'<Override PartName="/xl/worksheets/sheet9.xml" ContentType="'
            b'application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            b"</Types>")})
    elif edit == "root namespace":
        bad = rewrite(good, {"xl/workbook.xml": lambda x: x.replace(
            b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"',
            b'<workbook xmlns="urn:other"', 1)})
    elif edit == "worksheet relationship":
        bad = rewrite(good, add={"xl/worksheets/_rels/sheet1.xml.rels": _PREL
                                 + b'<Relationship Id="rH1" Type="' + RELS_NS + b'hyperlink"'
                                 b' Target="x.xml"/></Relationships>'})
    elif edit == "override type":
        bad = rewrite(good, {"[Content_Types].xml": lambda x: x.replace(
            b"spreadsheetml.worksheet+xml", b"spreadsheetml.chartsheet+xml", 1)})
    else:
        bad = rewrite(good, {"[Content_Types].xml": lambda x: x.replace(
            b'ContentType="application/xml"', b'ContentType="text/xml"', 1)})
    assert bad != good
    with pytest.raises(workbook_recalc._NoPass, match="refused_copy"):
        workbook_recalc._check_copy(bad)


def test_a_failing_preparation_turns_the_pass_failed(monkeypatch):
    """Any failure inside the preparation is the pass's, never the edit's: the recalculator
    turns failed (``refused_copy``). MUTATION: let the failure out - red."""
    calc = fake_recalculator(monkeypatch)

    def broken(*_args, **_kwargs):
        raise RuntimeError("model")

    monkeypatch.setattr(workbook_recalc, "prepare", broken)
    prepared, failed = workbook_recalc.prepared_for(dict(calc), openpyxl.Workbook())
    assert prepared is None and failed["reason"] == "refused_copy"


def test_a_table_with_a_value_filter_is_calculated(monkeypatch):
    """A table whose filter holds value criteria (``table / autoFilter / filterColumn /
    filters``) passes the allowlist; its sort state goes. MUTATION: refuse by depth alone -
    red; keep the table filter's sort state - red."""
    from openpyxl.worksheet.filters import FilterColumn, Filters, SortCondition, SortState
    from openpyxl.worksheet.table import Table
    fake_recalculator(monkeypatch)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Name", "Amount"])
    for row in range(2, 6):
        ws.append([f"n{row}", row])
    ws["D1"] = "=SUM(B2:B5)"
    table = Table(displayName="T", ref="A1:B5")
    table._initialise_columns()
    table.autoFilter.filterColumn.append(FilterColumn(colId=0, filters=Filters(filter=["n2"])))
    table.autoFilter.sortState = SortState(ref="A2:B5",
                                           sortCondition=[SortCondition(ref="A2:A5")])
    ws.add_table(table)
    ws.auto_filter.ref = "D1:D2"
    ws.auto_filter.sortState = SortState(ref="D2:D2", sortCondition=[SortCondition(ref="D2:D2")])
    data = saved(wb)
    assert b"<filters>" in zipfile.ZipFile(io.BytesIO(data)).read("xl/tables/table1.xml") \
        or b"<filters" in zipfile.ZipFile(io.BytesIO(data)).read("xl/tables/table1.xml")
    prepared = _prepare_from(data)
    with zipfile.ZipFile(io.BytesIO(prepared.copy)) as zf:
        part = zf.read("xl/tables/table1.xml")
    assert b"filterColumn" in part and b"sortState" not in part
    with zipfile.ZipFile(io.BytesIO(prepared.copy)) as zf:
        assert b"sortState" not in zf.read("xl/worksheets/sheet1.xml")
    out, report = _local(data, workbook_recalc.find_recalculator(), max_bytes=10 << 20,
                         max_unpacked_bytes=128 << 20, max_cells=500_000)
    assert report["state"] == "calculated" and _values(out)["D1"] == 42


# ---- pins for the clear, the clock's minimum and a few readers ---------------------------------

def test_a_large_clear_is_charged(monkeypatch):
    """A refused array formula whose range is larger than the sheet's stored cells is
    cleared by walking those cells, and the walk is charged: 300 of them over a sheet of
    2,000 cells pass a bound of 400,000 (charging nothing for them would leave the walk
    unbounded and unclocked). MUTATION: walk uncharged - red."""
    from openpyxl.worksheet.formula import ArrayFormula
    monkeypatch.setattr(workbook_recalc, "DEPENDENCY_WORK", 400_000)
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in range(1, 2_001):
        ws.cell(row, 1, row)
    for row in range(1, 301):
        ws.cell(row, 2).value = ArrayFormula(f"B{row}:Z{row + 5_000}", '=CELL("row")')
    with pytest.raises(workbook_recalc._NoPass, match="too_complex"):
        workbook_recalc.prepare(wb)


def test_the_clock_keeps_the_child_minimum(monkeypatch):
    """12 s left with a 10 s reserve: the preparation still stops, since the child would get
    less than its 3 s minimum. MUTATION: leave the minimum out - red."""
    calc = fake_recalculator(monkeypatch, reserve_s=10)
    wb = openpyxl.load_workbook(io.BytesIO(_two_cells()))
    prepared, failed = workbook_recalc.prepared_for(dict(calc), wb, time.monotonic() + 12)
    assert prepared is None and failed["reason"] == "no_time"


def test_a_closing_bracket_after_spaces_is_no_call():
    """``(B1 )+0``: white space before a closing bracket is no call, so B1 is read.
    MUTATION: take any bracket after white space as a call - red."""
    assert workbook_recalc.references("(B1 )+0", 0, {"s": 0}) == [(0, 2, 1, 2, 1)]


def test_the_strict_rule_reads_the_upper_case_too():
    """``ıNFO`` holds no ``info`` until upper-cased. MUTATION: check the case-folded text
    only - red."""
    assert workbook_recalc._mentions_host('="ıNFO"')
    assert not workbook_recalc._mentions_host("=A1+1")


def test_a_template_is_sent_as_a_workbook():
    """A model read from a template (``.xltx``) is saved as an ordinary workbook, whose main
    part type the allowlist knows. MUTATION: keep the template type - red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1+1"
    wb.template = True
    with zipfile.ZipFile(io.BytesIO(workbook_recalc.prepare(wb).copy)) as zf:
        assert b"sheet.main+xml" in zf.read("[Content_Types].xml")
