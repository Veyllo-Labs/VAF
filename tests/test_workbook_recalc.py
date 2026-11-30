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

import vaf  # noqa: E402
from vaf.core import workbook_pool, workbook_recalc  # noqa: E402
from vaf.core.workbook_recalc import ERROR_CODES, RECALC_IMAGE, holds_ref_error  # noqa: E402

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
    out, report = workbook_recalc._recalc_local(
        data, workbook_recalc.find_recalculator(), budget_s=8, max_bytes=10 << 20,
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
    assert note.startswith("Formulas: 250 calculated with LibreOffice; 250 show an error: "
                           "Sheet1!A1 #DIV/0! (written in this call), ")
    assert ("Sheet1!A20 #DIV/0! (written in this call) and 230 more. Fix the ones written in "
            "this call.") in note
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
    assert ("3 formulas are not calculated here (Sheet!A1, Sheet!A2, Sheet!A3): they refer "
            "to another workbook or a pivot table, would fetch or run something") in note


@pytest.mark.parametrize("lane", ["host", "container"])
def test_child_gets_only_allowlisted_members(tmp_path, monkeypatch, lane):
    """Macros, an external link, custom XML, a drawing, a chart, media and a comment never
    reach LibreOffice. MUTATION: send the whole package - red."""
    record = tmp_path / "record.json"
    data = rewrite(_rich(), add={"xl/vbaProject.bin": b"\0" * 64,
                                 "xl/externalLinks/externalLink1.xml": b"<externalLink/>",
                                 "customXml/item1.xml": b"<x/>",
                                 "xl/pivotCache/pivotCacheDefinition1.xml": b"<x/>"})
    fake_recalculator(monkeypatch, f"record={record}", lane=lane)
    out, report = workbook_recalc._recalc_local(
        data, workbook_recalc.find_recalculator(), budget_s=8, max_bytes=10 << 20,
        max_unpacked_bytes=128 << 20, max_cells=500_000)
    got = json.loads(record.read_text(encoding="utf-8"))["members"]
    assert report["state"] == "calculated"
    assert all(workbook_recalc._SENT.fullmatch(name) for name in got), got
    assert {"xl/workbook.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml",
            "xl/styles.xml"} <= set(got)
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
    failure - red; put the child's stderr in the reason - red."""
    from vaf.tools.spreadsheet import _formula_note
    fake_recalculator(monkeypatch, mode, "size=300000", lane=lane, max_s=3)
    started = time.monotonic()
    edit = vaf.edit_workbook(None, _budget_ops(), max_bytes=200_000)
    assert time.monotonic() - started < 15
    if not reason:
        assert edit.recalc.state == "calculated"
    else:
        assert (edit.recalc.state, edit.recalc.reason_code) == ("failed", reason)
        assert (edit.recalc.calculated, edit.recalc.pending) == (0, 1)
        assert _values(edit.data)["B5"] is None
        assert _formulas(edit.data)["B5"] == "=SUM(B2:B4)"
        note = _formula_note(Path("x.xlsx"), edit)
        assert note == (f"1 formula was saved but not calculated: {edit.recalc.reason}. The "
                        "file is saved.")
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
    import shutil
    calls = []
    _docker_stub(monkeypatch, image, calls)
    monkeypatch.setattr(shutil, "which",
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
        assert found == {"state": "off" if mode == "off" else "unavailable"}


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
        "768m", "--cpus", "2", "--pids-limit", "256", "--cap-drop", "ALL", "--security-opt",
        "no-new-privileges", "--read-only", "--tmpfs", "/tmp:rw,size=768m", "--entrypoint",
        "sh", RECALC_IMAGE, "-c", workbook_recalc.SCRIPT, "sh"]
    assert '"$1"' in workbook_recalc.SCRIPT and "cat >" in workbook_recalc.SCRIPT


def test_the_container_env_adds_only_the_docker_keys(monkeypatch):
    monkeypatch.setenv("HOME", "/home/user")
    monkeypatch.setenv("DOCKER_HOST", "unix:///run/user/1000/docker.sock")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    host = workbook_recalc._child_env("host")
    container = workbook_recalc._child_env("container")
    allowed = set(workbook_pool._ENV_KEYS) | {"SYSTEMROOT", "SystemRoot", "SYSTEMDRIVE",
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
    assert os.path.dirname(cwd) == home and os.path.basename(cwd).startswith("vaf-recalc-")
    profile = next(a for a in got["argv"] if a.startswith("-env:UserInstallation="))
    from urllib.parse import urlparse
    from urllib.request import url2pathname
    paths = [Path(url2pathname(urlparse(profile.split("=", 1)[1]).path)),
             Path(got["argv"][got["argv"].index("--outdir") + 1]), Path(got["argv"][-1])]
    assert all(os.path.realpath(p).startswith(cwd) for p in paths), paths
    allowed = set(workbook_pool._ENV_KEYS) | {"SYSTEMROOT", "SystemRoot", "SYSTEMDRIVE",
                                               "SystemDrive", "WINDIR", "PATHEXT"}
    extra = {"PWD", "SHLVL", "_", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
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
    worker_pid = workers.started[0].proc.pid
    assert got["ppid"] == worker_pid and got["pgid"] == worker_pid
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
    end = time.monotonic() + 5
    while time.monotonic() < end and psutil.pid_exists(child) \
            and psutil.Process(child).status() != psutil.STATUS_ZOMBIE:
        time.sleep(0.05)
    assert not psutil.pid_exists(child) or \
        psutil.Process(child).status() == psutil.STATUS_ZOMBIE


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

    def ask(worker, request, package=None, limit=workbook_pool.FRAME_MAX):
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

    def ask(worker, request, package=None, limit=workbook_pool.FRAME_MAX):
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
    """A 10,000 x 10 grid with 10,000 SUMs recalculates within the 30 s a child gets."""
    lane = next((name for name in ("container", "host") if _real_lane(name)), None)
    if lane is None:
        pytest.skip("no LibreOffice here")
    monkeypatch.setenv("VAF_WORKBOOK_RECALC", lane)
    rows = [[r * c for c in range(1, 10)] + [f"=SUM(A{r}:I{r})"] for r in range(1, 10_001)]
    started = time.monotonic()
    edit = vaf.edit_workbook(None, [{"op": "set_values", "start": "A1", "values": rows}],
                             readback_chars=0)
    assert edit.recalc.state == "calculated" and edit.recalc.calculated == 10_000
    assert time.monotonic() - started < 60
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
    source = (REPO / "vaf/core/web_server.py").read_text(encoding="utf-8")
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
    assert Config.is_global_config_key("workbook_recalc")


def test_every_error_code_is_written_as_an_error():
    for code in ERROR_CODES:
        assert workbook_recalc.accepted_value(code, "e", None) == ("e", code.encode())
    assert workbook_recalc.accepted_value("Err:502", "e", None) is None
    assert workbook_recalc.accepted_value("#DIV/0!", "s", None) == ("str", b"#DIV/0!")
