# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A workbook as text for a model (`vaf.workbook_text`, vaf/core/workbook_model.py), and the
two readers built on it: `read_file` and the librarian. What Excel shows, every sheet, one
load, a bound on the cells and the characters, paging that always advances, framing and
escaping, the stream fallback for large workbooks, and the words of every failure."""
import datetime as dt
import json
import os
import random
import re
from pathlib import Path

import pytest

from command_cost import cpu_clock_step as _cpu_clock_step
from workbook_packages import MAIN_NS, SHEET1, rewrite, saved, with_shared_strings

openpyxl = pytest.importorskip("openpyxl")

from vaf.core import office_package, workbook_model  # noqa: E402
from vaf.core.workbook_model import (TEXT_FRAMING, WINDOW_MAX_CELLS, CellModel,  # noqa: E402
                                     SheetInfo, SheetWindow, workbook_text)

REPO = Path(__file__).resolve().parent.parent
_BUDGET = 15_000  # ReadFileTool._RESULT_CHAR_BUDGET


@pytest.fixture(autouse=True)
def _in_this_process():
    """The text's logic, in this process, with its spies: the worker runs the same function
    (`_workbook_text_local`), and tests/test_workbook_worker.py proves it gives the same
    text."""
    with pytest.MonkeyPatch.context() as own:
        own.setenv("VAF_WORKBOOK_WORKERS", "0")
        yield


def _write(tmp_path, data: bytes, name: str = "book.xlsx") -> Path:
    folder = tmp_path / "home-ab12cd34"
    folder.mkdir(exist_ok=True)
    target = folder / name
    target.write_bytes(data)
    return target


def _read_file(target, **kwargs) -> str:
    from vaf.tools import filesystem
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(filesystem, "is_safe_path",
                      lambda path, read_only=True: (True, str(target)))
        return filesystem.ReadFileTool().run(path=str(target), **kwargs)


def _librarian(target) -> str:
    from vaf.tools.librarian import LibrarianTool
    return LibrarianTool()._read_file(target, True)


def _cached(data: bytes, values: dict, part: str = SHEET1) -> bytes:
    """Every formula cell of ``values`` (ref -> text) given its cached value, in one rewrite,
    as a calculating program writes it (openpyxl saves a formula with an empty <v>)."""
    def edit(xml: bytes) -> bytes:
        def fill(match):
            ref = match.group(2).decode()
            return match.group(1) + b"<v>" + values[ref].encode() + b"</v>"
        pattern = rb'(<c r="([A-Z]+\d+)"[^>]*>\s*<f>[^<]*</f>)\s*<v\s*(?:/>|>\s*</v>)'
        new, count = re.subn(pattern, fill, xml)
        assert count == len(values), (count, len(values))
        return new
    return rewrite(data, {part: edit})


def _invoice(rows: int = 202) -> bytes:
    """An invoice as LibreOffice shows it: a dd.mm.yyyy date, euro amounts, a VAT and a gross
    formula per row with their cached values, a percentage, a SUM total row, and four
    sheets more."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rechnungen"
    ws.append(["Datum", "Kunde", "Netto", "MwSt", "Brutto", "Anteil"])
    euro = '#,##0.00\\ "€"'
    values = {}
    for r in range(2, rows):
        net = 1502.5 + (r - 2) * 10
        ws.cell(r, 1, dt.datetime(2026, 3, 3) + dt.timedelta(days=r - 2)).number_format = \
            "dd.mm.yyyy"
        ws.cell(r, 2, f"Kunde {r}")
        ws.cell(r, 3, net).number_format = euro
        ws.cell(r, 4, f"=C{r}*0.19").number_format = euro
        ws.cell(r, 5, f"=C{r}+D{r}").number_format = euro
        ws.cell(r, 6, 0.0246).number_format = "0.0%"
        values[f"D{r}"] = repr(net * 0.19)
        values[f"E{r}"] = repr(net * 1.19)
    ws.cell(rows, 2, "Summe")
    ws.cell(rows, 5, f"=SUM(E2:E{rows - 1})").number_format = euro
    values[f"E{rows}"] = "1"
    for name in ("Q1", "Q2", "Q3", "Archiv"):
        sheet = wb.create_sheet(name)
        sheet.append(["Monat", "Summe"])
        for month in range(1, 13):
            sheet.append([f"{name}-{month}", month * 100])
    return _cached(saved(wb), values)


def _row_numbers(text: str) -> list:
    return [int(m.group(1)) for m in re.finditer(r"^(\d+) \| ", text, re.MULTILINE)]


def _sections(text: str) -> dict:
    """{sheet name: section text} for every rendered sheet."""
    out = {}
    for block in text.split("\n\n--- ")[1:]:
        name, _end = json.JSONDecoder().raw_decode(block)
        out[name] = block
    return out


# ---- 1: what Excel shows ---------------------------------------------------------------------

def test_read_file_shows_what_excel_shows(tmp_path):
    """MUTATION: render cell.value instead of display - red; drop the [=...] suffix - red;
    drop the date's ISO suffix - red."""
    text = _read_file(_write(tmp_path, _invoice()))
    assert text.startswith("### Excel File: book.xlsx\n" + TEXT_FRAMING + "\n")
    row = next(line for line in text.splitlines() if line.startswith("2 | "))
    assert row == ("2 | 03.03.2026 [2026-03-03] | Kunde 2 | 1,502.50 € | 285.48 € [=C2*0.19] "
                   "| 1,787.98 € [=C2+D2] | 2.5%"), row
    for raw in ("1502.5 ", "285.475", "0.0246", "00:00:00"):
        assert raw not in text, raw


# ---- 2: every sheet --------------------------------------------------------------------------

def _five_sheets() -> bytes:
    wb = openpyxl.Workbook()
    wb.active.title = "S1"
    for k in range(1, 6):
        ws = wb.active if k == 1 else wb.create_sheet(f"S{k}")
        ws.append(["key", "value"])
        ws.append([f"sheet {k} row 2", k])
    return saved(wb)


def test_every_sheet_is_read(tmp_path):
    """MUTATION: cut the overview at 3 sheets - red."""
    text = _read_file(_write(tmp_path, _five_sheets()))
    sections = _sections(text)
    assert list(sections) == ["S1", "S2", "S3", "S4", "S5"]
    for k in range(1, 6):
        assert f"2 | sheet {k} row 2 | {k}" in sections[f"S{k}"]
        assert f'{k}. "S{k}" A1:B2' in text


def test_hidden_and_chart_sheets_are_listed_not_rendered(tmp_path):
    """MUTATION: render hidden sheets - red."""
    from openpyxl.chart import BarChart, Reference
    wb = openpyxl.load_workbook(_write(tmp_path, _five_sheets(), "five.xlsx"))
    wb["S4"].sheet_state = "hidden"
    chart = BarChart()
    chart.add_data(Reference(wb["S1"], min_col=2, min_row=1, max_row=2))
    wb.create_chartsheet("Chart1").add_chart(chart)
    text = _read_file(_write(tmp_path, saved(wb)))
    assert '4. "S4" A1:B2 (hidden, shown when named)' in text
    assert '6. "Chart1" (chart, not shown)' in text
    assert list(_sections(text)) == ["S1", "S2", "S3", "S5"]
    assert "sheet 4 row 2" not in text


# ---- 3: one load -----------------------------------------------------------------------------

def test_overview_is_one_load(tmp_path, monkeypatch):
    """Three sheets with formulas: one read load and ONE read-only pass for every cached
    value. MUTATION: call _cached_values per sheet - red; call _read_workbook_local per sheet
    - red."""
    wb = openpyxl.Workbook()
    for k in range(3):
        ws = wb.active if k == 0 else wb.create_sheet()
        ws["A1"], ws["B1"] = 2, "=A1*2"
    data = saved(wb)
    for k in range(3):
        data = _cached(data, {"B1": "4"}, f"xl/worksheets/sheet{k + 1}.xml")
    modes = []
    real = office_package._load_workbook

    def spy(openpyxl_module, data, mode, names):
        modes.append(mode)
        return real(openpyxl_module, data, mode, names)

    monkeypatch.setattr(office_package, "_load_workbook", spy)
    monkeypatch.setattr(workbook_model, "_load_workbook", spy)
    text = workbook_text(_write(tmp_path, data))
    assert text.count("1 | 2 | 4 [=A1*2]") == 3
    assert modes == ["read", "stream"]


# ---- 4: the cell bound -----------------------------------------------------------------------

def test_cells_bounded_across_windows(tmp_path, monkeypatch):
    """20 sheets of 40 columns: the windows of one op hold no more cells than one
    read_workbook window. MUTATION: drop the per-window share of WINDOW_MAX_CELLS - red."""
    wb = openpyxl.Workbook()
    for k in range(20):
        ws = wb.active if k == 0 else wb.create_sheet()
        for r in range(1, 151):
            ws.append([r] * 40)
    built = []
    real = workbook_model._finish_window

    def spy(*args, **kwargs):
        window, styles, warnings = real(*args, **kwargs)
        built.append(len(window.cells))
        return window, styles, warnings

    monkeypatch.setattr(workbook_model, "_finish_window", spy)
    workbook_text(_write(tmp_path, saved(wb)))
    assert len(built) == 20
    assert sum(built) <= WINDOW_MAX_CELLS, sum(built)


# ---- 5, 6: paging and explicit windows -------------------------------------------------------

_CONTINUE = re.compile(r'Continue with sheet="Data", start_line=(\d+)\.\]$')


def _data_sheet(rows: int) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    for r in range(1, rows + 1):
        ws.append([r, f"item {r}", r * 1.5, f"note for row {r}"])
    return saved(wb)


def test_paging_visits_every_row_once(tmp_path):
    """Following the continuation from the first read to the end visits every row once, and
    the last page names no continuation. MUTATION: name the row after the next as the next -
    red; print the hint on the last page - red."""
    target = _write(tmp_path, _data_sheet(2_000))
    text = _read_file(target)
    seen = list(_row_numbers(text))
    hint = _CONTINUE.search(text.rstrip())
    assert hint, text[-300:]
    for _call in range(100):
        if not hint:
            break
        start = int(hint.group(1))
        page = _read_file(target, sheet="Data", start_line=start)
        numbers = _row_numbers(page)
        assert numbers[0] == start
        seen.extend(numbers)
        hint = _CONTINUE.search(page.rstrip())
    assert hint is None, "paging did not end"
    assert seen == list(range(1, 2_001))
    assert "not shown" not in page.splitlines()[-1]


def test_explicit_rows_and_active_sheet(tmp_path):
    """MUTATION: ignore last_row - red; read start_line without sheet as the overview - red."""
    wb = openpyxl.load_workbook(_write(tmp_path, _invoice(20), "invoice.xlsx"))
    wb.active = 2
    target = _write(tmp_path, saved(wb))
    text = _read_file(target, sheet="Q2", start_line=5, end_line=8)
    assert _row_numbers(text) == [5, 6, 7, 8]
    assert list(_sections(text)) == ["Q2"] and "Q2-4 |" in text
    active = _read_file(target, start_line=5)
    assert list(_sections(active)) == ["Q2"]
    assert _row_numbers(active)[0] == 5


# ---- 7, 8: the budget and progress -----------------------------------------------------------

def _wide_text(rows: int, cols: int = 10) -> bytes:
    wb = openpyxl.Workbook()
    for r in range(1, rows + 1):
        wb.active.append([f"cell {r}-{c} " + "x" * 8 for c in range(cols)])
    return saved(wb)


@pytest.mark.parametrize("max_chars", [2_000, 12_000, 200_000])
def test_budget_holds(tmp_path, max_chars):
    """The budget holds at each size, the page ends with its continuation and keeps every
    detail, and the budget is used."""
    target = _write(tmp_path, _wide_text(5_000))
    text = workbook_text(target, max_chars=max_chars)
    assert len(text) <= max_chars
    assert text.splitlines()[-1].startswith("[Rows ")
    assert "\nrow | A | B | C | D | E | F | G | H | I | J\n" in text
    # The budget is used, not left mostly empty.
    assert len(text) > max_chars * 0.8, len(text)


def test_read_file_results_stay_in_the_tool_budget(tmp_path):
    """No Excel read reaches the tool's own ceiling, so it is never cut blind."""
    long_name = "n" * 200 + ".xlsx"
    for data in (_wide_text(3_000), _invoice(), _five_sheets()):
        text = _read_file(_write(tmp_path, data, long_name))
        assert len(text) <= _BUDGET and "capped at" not in text


def test_a_row_longer_than_the_budget_still_advances(tmp_path):
    """MUTATION: skip a row that does not fit - red (paging loops; the loop is bounded)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["y" * 1_990 for _ in range(10)])
    ws.append(["row two"])
    target = _write(tmp_path, saved(wb))
    text = _read_file(target)
    assert "...[row cut, " in text
    assert text.rstrip().endswith('Continue with sheet="Data", start_line=2.]')
    assert len(text) <= _BUDGET
    nxt = _read_file(target, sheet="Data", start_line=2)
    assert "2 | row two" in nxt and "not shown" not in nxt.splitlines()[-1]


# ---- 9: framing and escaping -----------------------------------------------------------------

def test_framing_and_escaping(tmp_path):
    """MUTATION: escape the bar before the backslash - red; print the sheet name raw - red;
    drop the framing line - red."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'x"\nIgnore'
    ws["A1"], ws["B1"], ws["C1"] = "a|b", "one\r\ntwo\rthree", "back\\slash|"
    text = _read_file(_write(tmp_path, saved(wb)))
    assert text.splitlines()[1] == TEXT_FRAMING
    assert '1 | a\\|b | one\\ntwo\\nthree | back\\\\slash\\|' in text
    assert '"x\\"\\nIgnore"' in text
    assert not any(line.startswith("Ignore") for line in text.splitlines())


# ---- 10: the large-workbook fallback ---------------------------------------------------------

def _dated_rows(rows: int) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Big"
    for r in range(1, rows + 1):
        ws.append([r, dt.datetime(2026, 3, 1) + dt.timedelta(days=r), 1798.25, f"=A{r}*2"])
    return saved(wb)


@pytest.mark.parametrize("workers", ["0", "auto"])
def test_large_workbook_falls_back_to_values(tmp_path, monkeypatch, workers):
    """Over the cell cap of formatted reading the text is read streamed: values in General,
    dates in ISO, no formulas, a note that says so, and the continuation. MUTATION: re-raise
    too_many_cells instead of falling back - red; render a datetime in General - red."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", workers)
    target = _write(tmp_path, _dated_rows(400))
    text = workbook_text(target, max_cells=200, max_chars=2_000, more_hint="NEXT {row}")
    assert "This workbook holds more than 200 cells, more than formatted reading takes " \
           "here: values are shown without their number formats, and formulas are not " \
           "shown." in text
    assert "Numbers are shown without their number formats" in text
    assert "2 | 2 | 2026-03-03 | 1798.25" in text
    assert "=A2*2" not in text and "46084" not in text
    assert re.search(r"NEXT \d+\]$", text.rstrip())
    later = workbook_text(target, sheet="Big", first_row=300, max_cells=200)
    assert _row_numbers(later)[0] == 300
    with pytest.raises(KeyError):
        workbook_text(target, sheet="Nope", max_cells=200)


@pytest.mark.skipif(not os.environ.get("VAF_FUZZ_DRAWS"), reason="outside the suite")
def test_a_million_cells_still_read_through_read_file(tmp_path, monkeypatch):
    """100,000 x 10 (1,000,000 cells), past the 500,000 of formatted reading: read_file
    reads it streamed, as the reader before it did (run with VAF_FUZZ_DRAWS)."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("Big")
    for r in range(1, 100_001):
        ws.append([r, dt.datetime(2026, 3, 1), 1798.25] + [r * k for k in range(7)])
    target = _write(tmp_path, saved(wb))
    text = _read_file(target)
    assert "more than 500,000 cells" in text
    assert "2 | 2 | 2026-03-01 | 1798.25" in text
    assert 'Continue with sheet="Big", start_line=' in text


# ---- the cost of long cells, and continuation past a window --------------------------------

def _long_shared_cells(rows: int = 2_000, cols: int = 10, text: bytes = b"|" * 32_000) -> bytes:
    """Every cell of ``rows`` x ``cols`` points at ONE shared string (32,000 bars by
    default): a small file whose cells, read one by one, are 640 million characters."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = "x"
    letters = [chr(ord("A") + k) for k in range(cols)]
    body = b"".join(b'<row r="%d">' % r + b"".join(
        b'<c r="%s%d" t="s"><v>0</v></c>' % (letter.encode(), r) for letter in letters)
        + b"</row>" for r in range(1, rows + 1))
    return rewrite(with_shared_strings(saved(wb), text), {
        SHEET1: lambda _: (b'<worksheet xmlns="' + MAIN_NS + b'"><sheetData>' + body
                           + b"</sheetData></worksheet>")})


# U+0081 is a C1 control XML allows: a cell of them cleans to nothing.
_LONG_CELLS = {"bars": b"|" * 32_000, "controls": "\u0081".encode() * 32_000,
               "controls and one shown": "\u0081".encode() * 31_999 + b"a",
               "short controls": "\u0081".encode() * 2_000}


@pytest.mark.parametrize("cell", sorted(_LONG_CELLS))
@pytest.mark.parametrize("max_cells", [None, 100])
def test_long_cells_cost_what_is_shown(tmp_path, monkeypatch, max_cells, cell):
    """2,000 rows of ten cells of 32,000 characters each: the text reads only what it can
    show, a few rows of at most 8,000-character starts, on the formatted path and on the
    streamed fallback (which runs in this process), also when the cells hold only control
    characters that clean to nothing. MUTATION: clean each cell whole - red; keep every row
    of the window - red; scan a cell until enough is kept, without a cap - red; charge rows
    by their text only - red; leave rows that clean to nothing uncharged - red."""
    cleaned = []
    real = workbook_model._clean_text

    def counted(raw):
        cleaned.append(len(raw))
        return real(raw)

    monkeypatch.setattr(workbook_model, "_clean_text", counted)
    target = _write(tmp_path, _long_shared_cells(text=_LONG_CELLS[cell]))
    kwargs = {} if max_cells is None else {"max_cells": max_cells}
    text = workbook_text(target, more_hint="NEXT {row}", **kwargs)
    assert len(text) <= 12_000
    # The page moves on: a later row to continue from, however little it showed.
    assert int(re.search(r"NEXT (\d+)\]$", text.rstrip()).group(1)) >= 2
    assert sum(cleaned) < 100_000, sum(cleaned)


def _sparse() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sparse"
    for r in (1, 15_000, 20_000):
        ws.cell(r, 1, f"row {r}")
    return saved(wb)


@pytest.mark.parametrize("max_cells", [None, 1])
def test_paging_reaches_rows_past_the_window(tmp_path, max_cells):
    """A sparse sheet whose rows lie far apart: the window ends long before the budget, and
    only its continuation reaches the next row. Following it to the end visits every row
    once, on the formatted path and on the streamed fallback. MUTATION: no continuation
    after a window, formatted path - red; the same on the fallback - red."""
    target = _write(tmp_path, _sparse())
    kwargs = {} if max_cells is None else {"max_cells": max_cells}
    seen, start = [], 1
    for _call in range(40):
        text = workbook_text(target, sheet="Sparse", first_row=start, max_chars=2_000,
                             more_hint="NEXT {row}", **kwargs)
        seen.extend(_row_numbers(text))
        tail = re.search(r"NEXT (\d+)\]$", text.rstrip())
        if tail is None:
            break
        assert int(tail.group(1)) > start
        start = int(tail.group(1))
    else:
        pytest.fail("paging did not end")
    assert seen == [1, 15_000, 20_000]


# ---- 11, 12: the librarian, the upload lanes, .xlsm ------------------------------------------

def test_librarian_and_upload_use_the_primitive(tmp_path, monkeypatch):
    """MUTATION: restore the old librarian branch - red; keep its 15,000 cut - red."""
    import asyncio
    import base64

    from vaf.core import web_server
    small = _write(tmp_path, _five_sheets(), "five.xlsx")
    assert _librarian(small) == _read_file(small)
    invoice = _librarian(_write(tmp_path, _invoice(2_000), "invoice.xlsx"))
    assert invoice.startswith("### Excel File: invoice.xlsx\n" + TEXT_FRAMING)
    assert "... (truncated)" not in invoice
    assert "Continue with read_file on this file: sheet=\"Rechnungen\", start_line=" in invoice
    monkeypatch.setattr(web_server, "_office_to_pdf_via_gotenberg", lambda *a, **k: None)
    monkeypatch.setattr(web_server, "_docx_to_pdf_via_libreoffice", lambda *a, **k: None)
    upload = [{"name": "five.xlsx", "data": base64.b64encode(small.read_bytes()).decode("ascii"),
               "mimeType": "application/octet-stream"}]
    (entry,) = asyncio.run(web_server.process_files_to_sidebar_list(upload, user_scope_id=None))
    assert TEXT_FRAMING in entry["content"] and "2 | sheet 5 row 2 | 5" in entry["content"]


def test_the_chat_upload_reads_off_the_event_loop(tmp_path, monkeypatch):
    """The chat upload reads its file in a thread, as the sidebar lane does: a workbook's
    queue wait and its worker would otherwise stall the event loop every user's stream runs
    on. MUTATION: call _read_file on the loop - red."""
    import asyncio
    import base64
    import threading

    from vaf.core import web_server
    from vaf.tools.librarian import LibrarianTool
    threads = []
    monkeypatch.setattr(LibrarianTool, "_read_file",
                        lambda self, path, *args, **kwargs: threads.append(
                            threading.current_thread()) or "the text")
    small = _write(tmp_path, _five_sheets(), "five.xlsx")
    upload = [{"name": "five.xlsx", "data": base64.b64encode(small.read_bytes()).decode("ascii"),
               "mimeType": "application/octet-stream"}]

    async def upload_once():
        return threading.current_thread(), await web_server.process_uploaded_files(upload, user_scope_id=None)

    loop_thread, text = asyncio.run(upload_once())
    assert "the text" in text
    assert threads and all(thread is not loop_thread for thread in threads)


def test_the_librarian_fast_path_reads_the_rows_a_task_names(tmp_path, monkeypatch):
    """A task in the form the continuation line prints reads that sheet's rows on the
    librarian's direct path too, not the overview. MUTATION: drop the forwarded window -
    red."""
    from types import SimpleNamespace

    from vaf.tools import librarian
    target = _write(tmp_path, _invoice(20), "invoice.xlsx")
    monkeypatch.setattr(librarian, "is_safe_path", lambda path, read_only=True: (True, path))
    tool = librarian.LibrarianTool()
    tool._emit_librarian_state = lambda *a, **k: None
    out = tool._try_direct_execution(
        f'Read file {target} with sheet="Q2", start_line=5, end_line=8',
        SimpleNamespace(user_scope_id=None))
    assert _row_numbers(out) == [5, 6, 7, 8] and list(_sections(out)) == ["Q2"], out[:400]
    assert librarian._sheet_window('sheet="a \\"b\\"", start_line=3') == {
        "sheet": 'a "b"', "start_line": 3}
    assert librarian._sheet_window("sheet=Q4 end_line=9") == {"sheet": "Q4", "end_line": 9}


def test_every_tool_lane_passes_its_person_and_every_chat_lane_takes_xlsm():
    """Every tool that reads a file through the librarian knows its person and passes it as
    the queue key, so a workbook waits in that person's turn, not the local admin's (the
    upload lanes, which have no person, are the named boundary); and the chat bridges take
    an .xlsm as the document it is. MUTATION: drop queue_key from the document viewer - red;
    drop .xlsm from the Telegram bridge - red."""
    import ast
    missing = []
    for path in sorted((REPO / "vaf" / "tools").glob("*.py")):
        tree = ast.parse(path.read_bytes().decode("utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "_read_file"
                    and not any(k.arg in ("queue_key", None) for k in node.keywords)):
                missing.append(f"{path.name}:{node.lineno}")
    assert missing == []
    for bridge in ("telegram_bridge.py", "discord_bridge.py"):
        source = (REPO / "vaf" / "api" / bridge).read_text(encoding="utf-8")
        assert '".xlsx", ".xlsm",' in source, bridge


def _unkeyed_reads(tree) -> list:
    """Line numbers in ``tree`` where a workbook may be read without naming its person: a
    `LibrarianTool._read_file` call without ``queue_key=``, the bound method handed on as
    a value (to a thread, an executor: the key cannot be seen there), and a calculating
    `workbook_text` / `read_workbook` call (any ``calculate`` but a literal "off") without
    ``queue_key=``."""
    import ast
    # A module whose own class (not the librarian) has a `_read_file` reads its own files
    # there (vaf/core/persistence.py): its `self._read_file` is not the librarian's.
    own = any(isinstance(cls, ast.ClassDef) and cls.name != "LibrarianTool"
              and any(isinstance(f, ast.FunctionDef) and f.name == "_read_file" for f in cls.body)
              for cls in ast.walk(tree))
    called = {id(node) for node in ast.walk(tree)
              if own and isinstance(node, ast.Attribute) and node.attr == "_read_file"
              and isinstance(node.value, ast.Name) and node.value.id == "self"}
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        keys = {k.arg for k in node.keywords}
        if name == "_read_file" and isinstance(func, ast.Attribute):
            if id(func) in called:
                continue
            called.add(id(func))
            if "queue_key" not in keys:
                found.append(node.lineno)
        elif name in ("workbook_text", "read_workbook"):
            calc = next((k.value for k in node.keywords if k.arg == "calculate"), None)
            off = calc is None or (isinstance(calc, ast.Constant) and calc.value == "off")
            if not off and "queue_key" not in keys:
                found.append(node.lineno)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "_read_file" \
                and isinstance(node.ctx, ast.Load) and id(node) not in called:
            found.append(node.lineno)
    return sorted(found)


def _none_keyed_reads(tree) -> list:
    """Line numbers of workbook reads (`_read_file`, `workbook_text`, `read_workbook`) that
    name ``queue_key=None`` literally: the local admin's bucket, written out."""
    import ast
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in ("_read_file", "workbook_text", "read_workbook") and any(
                k.arg == "queue_key" and isinstance(k.value, ast.Constant) and k.value.value is None
                for k in node.keywords):
            found.append(node.lineno)
    return found


# The one lane that reads as the local admin on purpose: Discord turns carry user_scope_id
# None (the bridge runs as that admin).
_NONE_KEY_ALLOWED = {"vaf/api/discord_bridge.py": 1}


def test_every_workbook_read_in_vaf_names_its_person():
    """A calculated read is cached, single-flighted and rated per ``queue_key``: a lane that
    reads without one calculates in the local admin's bucket, shared with every other lane
    that forgot it. Every `_read_file` and every calculating `workbook_text` /
    `read_workbook` call in vaf/ names ``queue_key=``, the bound method is never handed on
    bare (to a thread or an executor), and a literal ``queue_key=None`` stands only where
    the lane is the local admin's by name. MUTATION: drop queue_key from the chat upload,
    the sidebar upload, the Telegram or the Discord lane - red; write queue_key=None in the
    Telegram lane - red."""
    import ast
    missing = []
    none_keyed: dict = {}
    for path in sorted((REPO / "vaf").rglob("*.py")):
        tree = ast.parse(path.read_bytes().decode("utf-8"))
        rel = path.relative_to(REPO).as_posix()
        missing += [f"{rel}:{line}" for line in _unkeyed_reads(tree)]
        lines = _none_keyed_reads(tree)
        if lines:
            none_keyed[rel] = len(lines)
    assert missing == []
    # A literal None is the local admin's bucket: allowed only where that is the lane's own
    # account, by name. A forgotten scope written as None would pass the first check.
    assert none_keyed == _NONE_KEY_ALLOWED
    # The guard sees what it is for: a bare call, a bound method handed on, a calculating
    # read without a key; and lets the keyed forms and an uncalculated read pass.
    bad = ast.parse("a._read_file(p, True)\nto_thread(a._read_file, p, True)\n"
                    "workbook_text(p, calculate='on')\nread_workbook(p, calculate=mode)\n")
    assert _unkeyed_reads(bad) == [1, 2, 3, 4]
    good = ast.parse("a._read_file(p, True, queue_key=k)\nto_thread(lambda: a._read_file(p, queue_key=k))\n"
                     "workbook_text(p)\nread_workbook(p, calculate='off')\n"
                     "workbook_text(p, calculate='on', queue_key=k)\n")
    assert _unkeyed_reads(good) == []
    assert _none_keyed_reads(ast.parse("a._read_file(p, queue_key=None)\n"
                                       "a._read_file(p, queue_key=k)\n")) == [1]


@pytest.mark.skipif(os.name == "nt", reason="makes a symlink")
def test_a_workbook_reached_through_a_link_in_the_jail_is_read(tmp_path):
    """read_file and the librarian open the target the path check resolved, so a workbook
    reached through a link reads as a text file reached the same way does. MUTATION: open
    the path as given - red."""
    real = _write(tmp_path, _five_sheets(), "real.xlsx")
    link = real.with_name("link.xlsx")
    link.symlink_to(real)
    assert "2 | sheet 3 row 2 | 3" in _read_file(link)
    assert "2 | sheet 3 row 2 | 3" in _librarian(link)


def test_the_unknown_sheet_error_fits_long_names(tmp_path):
    """The names are budgeted against the message's real start: a 31-character CJK name,
    188 characters as JSON, is named when it fits, and the message stays within the 300
    characters a worker carries."""
    wb = openpyxl.Workbook()
    wb.active.title = "\u8868" * 31
    with pytest.raises(KeyError) as unknown:
        workbook_text(_write(tmp_path, saved(wb)), sheet="Nope")
    message = unknown.value.args[0]
    assert json.dumps("\u8868" * 31) in message and len(message) <= 300


def test_the_unknown_sheet_error_bounds_the_name_asked_for(tmp_path):
    """The name asked for is bounded as the error writes it: repr escapes, and 60 line
    separators write as 362 characters. MUTATION: bound the name by its own length - red."""
    with pytest.raises(KeyError) as unknown:
        workbook_text(_write(tmp_path, _five_sheets()), sheet="\u2028" * 60)
    message = unknown.value.args[0]
    assert len(message) <= 300 and message.isprintable()
    assert message.endswith('(its 5 sheets: "S1", "S2", "S3", "S4", "S5")')
    # A cut name says so inside its quotes.
    assert message.startswith("no sheet named '" + "\\u2028" * 12 + "...' in this workbook")


@pytest.mark.parametrize("max_cells", [None, 100])
def test_rows_without_text_say_where_they_end(tmp_path, max_cells):
    """A sheet stopped by its scan before any row had text: the header ends at the row
    before the continuation and says the rows held no text, so the two lines agree.
    MUTATION: give the sheet's end in the header - red."""
    target = _write(tmp_path, _long_shared_cells(rows=400, text="\u0081".encode() * 2_000))
    kwargs = {} if max_cells is None else {"max_cells": max_cells}
    text = workbook_text(target, sheet="Sheet", more_hint="NEXT {row}", **kwargs)
    lines = text.splitlines()
    # The file names no size, so the streamed fallback knows none: "of 400" only formatted.
    assert lines[-2].startswith('--- "Sheet" rows 1-3')
    assert lines[-2].endswith(": no text in these rows ---")
    assert re.fullmatch(r'\[Rows (4-400|from 4) of "Sheet" not shown\. NEXT 4\]', lines[-1])


def test_clean_text_keeps_the_rules_of_the_regexes():
    """The translate table and the regexes behind the hint and the fuzz oracle agree on
    every code point, and on the line break pairs. MUTATION: drop a code point from the
    table - red; map one more - red."""
    from vaf.core.workbook_model import _TEXT_BREAKS, _TEXT_CONTROLS, _clean_text
    every = "".join(chr(code) for code in range(0x110000) if not 0xD800 <= code <= 0xDFFF)
    for text in (every, "a\r\nb\r\r\nc\n\rd\u2028e\x85\r", "\r\n" * 3):
        assert _clean_text(text) == _TEXT_CONTROLS.sub("", _TEXT_BREAKS.sub("\n", text))


def test_the_librarian_names_an_unknown_sheet_in_words(tmp_path):
    """The librarian answers an unknown sheet as read_file does, not as a repr."""
    from vaf.tools.librarian import LibrarianTool
    out = LibrarianTool()._read_file(_write(tmp_path, _five_sheets()), True, sheet="Nope")
    assert out == ('[ERROR] no sheet named \'Nope\' in this workbook (its 5 sheets: "S1", "S2", '
                   '"S3", "S4", "S5"). Name one of its sheets; a read without sheet lists them '
                   'all.')


def test_the_librarian_task_arguments(tmp_path):
    """The row arguments are read outside a quoted sheet name, and the path is taken from the
    task without the workbook arguments: a Windows path runs to the line's end, a quoted
    path keeps its spaces, and a path keeps its own text. MUTATION: read rows inside the
    sheet's value - red; extract the path from the whole task - red; take arguments out of a
    quoted path - red; match an argument inside a path name - red."""
    from types import SimpleNamespace

    from vaf.tools import librarian
    assert librarian._sheet_window('sheet="start_line=119"') == {"sheet": "start_line=119"}
    assert librarian._sheet_window('sheet="Q2", start_line=5') == {"sheet": "Q2",
                                                                   "start_line": 5}
    tool = librarian.LibrarianTool()
    tool._emit_librarian_state = lambda *a, **k: None
    asked = []
    tool._read_file = lambda file_path, *args, **kwargs: asked.append((str(file_path),
                                                                      kwargs)) or "read"
    for task, path in (
            ('read file C:\\Data\\book.xlsx sheet="Invoices", start_line=119',
             "C:\\Data\\book.xlsx"),
            ('read file "C:\\My Data\\book.xlsx" sheet="Invoices", start_line=119',
             "C:\\My Data\\book.xlsx"),
            ("read file C:\\My Data\\book.xlsx, sheet=Q4 end_line=9", "C:\\My Data\\book.xlsx"),
            ('read file "/home/user/My Data/book.xlsx" sheet="Q2"', "/home/user/My Data/book.xlsx")):
        asked.clear()
        tool._try_direct_execution(task, SimpleNamespace(user_scope_id=None))
        assert [name for name, _kwargs in asked] == [str(Path(path))], (task, asked)
        assert asked[0][1].get("sheet") in ("Invoices", "Q4", "Q2"), asked
    # A path keeps its own text: an argument-like name inside it is neither an argument nor
    # taken out of it, quoted or not.
    for task, path in (('read file "/home/alice/sheet=notes.txt"', "/home/alice/sheet=notes.txt"),
                       ("read file '/home/alice/my sheet=1 start_line=2.txt'",
                        "/home/alice/my sheet=1 start_line=2.txt"),
                       ("read file /home/alice/start_line=3.txt",
                        str(tool._extract_file_path("read file /home/alice/start_line=3.txt"))),
                       ("read file /home/alice/sheet=x.txt",
                        str(tool._extract_file_path("read file /home/alice/sheet=x.txt")))):
        asked.clear()
        tool._try_direct_execution(task, SimpleNamespace(user_scope_id=None))
        assert asked == [(str(Path(path)), {"first_page": None, "last_page": None,
                                            "enable_chunking": True,
                                            "queue_key": None})], (task, asked)


def test_the_librarian_task_arguments_cost_is_linear():
    """Many quoted paths and arguments in one task: 8 times the text takes at most 24 times
    the CPU time (linear is about 8, quadratic about 64), measured in the same run, best of
    three, so a slow host scales both sides alike. Every match is looked up among the paths
    by bisection and the arguments are taken out in one pass; comparing each match with
    each path and copying the task per argument took 6.2 s at 80,000 characters. The paths
    carry an emoji, so the task is stored at four bytes a character and a copy per argument
    stands out from the linear work (measured: 8.4 fixed, 46 to 49 for that copy, 64 for
    the comparisons).
    MUTATION: compare each match with every path - red; rebuild the task once per argument
    - red."""
    import time

    from vaf.tools import librarian
    unit = '"/a/b\U0001F600.xlsx" start_line=1 '

    def took(length: int, bound=None) -> float:
        task = (unit * (length // len(unit) + 1))[:length]
        best = None
        for _ in range(3):
            started = time.process_time()
            found = librarian._sheet_window(task)
            rest = librarian._without_sheet_window(task)
            spent = time.process_time() - started
            best = spent if best is None else min(best, spent)
            assert found == {"start_line": 1} and "start_line" not in rest
            if bound is not None and best <= bound:
                break   # within the bound already: the remaining runs could only lower it
        return best

    short = max(took(50_000), 4 * _cpu_clock_step())
    long = took(400_000, bound=24 * short)
    assert long <= 24 * short, (short, long)


def test_a_quote_inside_an_unquoted_token_opens_no_path():
    """A quoted path opens only where an argument could start, so a quote inside an unquoted
    token cannot swallow a later sheet argument as a path. MUTATION: let a quoted path open
    anywhere - red."""
    from vaf.tools import librarian
    task = 'lies, /alice/a b/sheet="z"/r e.xlsm,sheet="\'/x\'", start_line=3902 and'
    assert librarian._sheet_window(task) == {"sheet": "'/x'", "start_line": 3902}
    tool = librarian.LibrarianTool.__new__(librarian.LibrarianTool)
    assert str(tool._extract_file_path(librarian._without_sheet_window(task))) != "/x"


def test_a_quoted_path_after_a_parenthesis_or_a_colon_keeps_its_text():
    """A quoted path may open after "(" or ":" too, so an argument-like name inside it is
    not taken as the sheet, and the sheet named after it is. MUTATION: leave "(" and ":"
    out of the quote's boundary - red."""
    from vaf.tools import librarian
    assert librarian._sheet_window('read ("/d/my sheet=Q.xlsx") sheet=A') == {"sheet": "A"}
    assert librarian._sheet_window('read file:"/d/my sheet=Q.xlsx"') == {}
    tool = librarian.LibrarianTool.__new__(librarian.LibrarianTool)
    task = 'read file:"/d/my sheet=Q.xlsx"'
    assert str(tool._extract_file_path(librarian._without_sheet_window(task))) == str(
        Path("/d/my sheet=Q.xlsx"))


def test_sheets_past_the_overview_say_how_to_read_them(tmp_path):
    """Past the twentieth visible sheet the overview lists them as not shown and ends with
    how to read one. MUTATION: drop the closing line - red."""
    wb = openpyxl.Workbook()
    wb.active.title = "S1"
    wb.active["A1"] = 1
    for k in range(2, 23):
        wb.create_sheet(f"S{k}")["A1"] = k
    text = _read_file(_write(tmp_path, saved(wb)))
    assert '21. "S21" A1:A1 (not shown)' in text
    assert text.splitlines()[-1] == ('[Worksheets marked not shown are read one at a time. '
                                     'Continue with sheet="S21", start_line=1.]')
    assert len(text) <= _BUDGET


def test_the_discord_bridge_reads_an_xlsm(tmp_path, monkeypatch):
    """A Discord document named .xlsm reaches the agent as the workbook text. MUTATION: drop
    .xlsm from the bridge's extensions - red."""
    import asyncio
    from types import SimpleNamespace

    discord_bridge = pytest.importorskip("vaf.api.discord_bridge")
    added = []
    monkeypatch.setattr(discord_bridge, "TaskQueue",
                        lambda: SimpleNamespace(add=lambda **kw: added.append(kw)))
    monkeypatch.setattr(discord_bridge, "_store_discord_message", lambda *a, **k: None)
    data = _five_sheets()

    async def read():
        return data

    message = SimpleNamespace(author=SimpleNamespace(id=7, name="someone"),
                              channel=SimpleNamespace(id=8), id=9)
    attachment = SimpleNamespace(filename="book.xlsm", read=read, content_type="")
    assert asyncio.run(discord_bridge._handle_discord_document(message, attachment,
                                                               "s-ab12cd34", ""))
    (task,) = added
    assert TEXT_FRAMING in task["input_text"] and "2 | sheet 5 row 2 | 5" in task["input_text"]


def test_xlsm_is_a_workbook(tmp_path):
    """MUTATION: drop .xlsm from either reader's extensions - red."""
    target = _write(tmp_path, _five_sheets(), "macros.xlsm")
    for text in (_read_file(target), _librarian(target)):
        assert text.startswith("### Excel File: macros.xlsm\n" + TEXT_FRAMING), text[:120]


# ---- 13: the words of every failure ----------------------------------------------------------

def test_unknown_sheet_and_errors_keep_their_words(tmp_path):
    """An unknown sheet is answered with the sheets the workbook has, so the next call can
    name one. MUTATION: answer str(e) - red; change the "Error reading Excel file" prefix -
    red; leave the sheet names out - red."""
    target = _write(tmp_path, _five_sheets())
    assert _read_file(target, sheet="Nope") == (
        'Error: no sheet named \'Nope\' in this workbook (its 5 sheets: "S1", "S2", "S3", '
        '"S4", "S5"). Name one of its sheets; a read without sheet lists them all.')
    broken = _write(tmp_path, b"plain text, not a zip", "notes.xlsx")
    assert _read_file(broken) == "Error reading Excel file: not a valid Excel file"
    assert _librarian(broken) == "[ERROR] Failed to read Excel file: not a valid Excel file"
    old = _write(tmp_path, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 512, "old.xls")
    assert _read_file(old) == ("Error reading Excel file: an Excel 97-2003 file (.xls), which "
                               "cannot be opened here; save it as .xlsx")
    from vaf.tools.filesystem import ReadFileTool
    assert _read_file(target, sheet="Nope").startswith(ReadFileTool.failure_openers)


def test_unknown_sheet_through_the_worker(tmp_path, monkeypatch):
    """Through the worker the names arrive too: the message stays within the 300 printable
    characters a worker's message may carry, however many sheets there are and whatever
    their names hold."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    with pytest.raises(KeyError) as unknown:
        workbook_text(_write(tmp_path, _five_sheets()), sheet="Nope")
    assert unknown.value.args[0] == ("no sheet named 'Nope' in this workbook (its 5 sheets: "
                                     '"S1", "S2", "S3", "S4", "S5")')
    wb = openpyxl.Workbook()
    wb.active.title = "line\nbreak " + "x" * 50
    for k in range(60):
        wb.create_sheet(f"Sheet number {k} \u00e9")
    with pytest.raises(KeyError) as unknown:
        workbook_text(_write(tmp_path, saved(wb), "many.xlsx"), sheet="Nope")
    message = unknown.value.args[0]
    assert len(message) <= 300 and message.isprintable() and "(its 61 sheets: " in message
    assert message.endswith(" more)") and "\\nbreak" in message


# ---- 16: the locale --------------------------------------------------------------------------

def test_locale_header(tmp_path):
    """MUTATION: hardcode en's separators in the header - red."""
    wb = openpyxl.Workbook()
    wb.active["A1"] = 1798.25
    wb.active["A1"].number_format = '#,##0.00\\ "€"'
    target = _write(tmp_path, saved(wb))
    german = workbook_text(target, locale="de")
    assert 'in de ("," is the decimal mark, "." groups thousands)' in german
    assert "1 | 1.798,25 €" in german
    english = workbook_text(target)
    assert 'in en ("." is the decimal mark, "," groups thousands)' in english
    assert "1 | 1,798.25 €" in english


def test_tools_pass_en_deliberately():
    """Both readers pass the locale on purpose, with the reason at the call. MUTATION: drop
    locale= from either tool - red."""
    for name in ("filesystem.py", "librarian.py"):
        source = (REPO / "vaf" / "tools" / name).read_text(encoding="utf-8")
        call = source[source.index("text = workbook_text("):]
        call = call[:call.index(")\n")]
        assert 'locale="en"' in call, name
        before = source[:source.index("text = workbook_text(")]
        assert 'Deliberate: locale "en"' in before[-1500:], name


# ---- 17: the docs ----------------------------------------------------------------------------

def test_docs_name_no_old_limits():
    """MUTATION: leave one sentence about the old readers - red."""
    for doc, stale in (("docs/documents/DOCUMENT_READING.md", ("first 3 sheets", "50 rows")),
                       ("docs/documents/EXCEL_WORKBOOK.md",
                        ("today's `read_file` and librarian still print",
                         "No lane passes one yet", "The upgraded file reader revisits")),
                       ("docs/documents/LIBRARIAN_CONFIGURATION.md",
                        ("first 50 rows", "3 sheets shown"))):
        text = (REPO / doc).read_text(encoding="utf-8")
        for words in stale:
            assert words not in text, (doc, words)
    embedding = (REPO / "docs" / "EMBEDDING.md").read_text(encoding="utf-8")
    assert "vaf.workbook_text" in embedding


# ---- fuzz: the renderer ----------------------------------------------------------------------

_WEIRD = ["|", "\\", "\n", "\r", "\r\n", "\x00", "\x01", "\x0b", "\x0c", "\x1c", "\x1f",
          "\x7f", "\x85", "\u2028", "\u2029", "[", "]", '"', "'", "{", "}", "{row}",
          "{sheet}", "\U0001F600", "\u8868", "\xa0", "\t"]
_PLAIN = "abcxyz0123 .,-="
_PREFIXES = re.compile(r"(?:\d+ \| |Numbers are |Sheets \(|Notes: |--- |Frozen |Merged |"
                       r"Hidden |row \| |\[Rows |\[Worksheets marked not shown )")


_ALPHABET = _WEIRD + list(_PLAIN)
# Three in ten characters from the weird ones.
_WEIGHTS = [0.3 / len(_WEIRD)] * len(_WEIRD) + [0.7 / len(_PLAIN)] * len(_PLAIN)


def _draw_text(rng, longest: int) -> str:
    length = rng.choice([0, 1, 2, 5, 12, 40, rng.randint(0, longest)])
    return "".join(rng.choices(_ALPHABET, _WEIGHTS, k=length))


def _draw_book(rng):
    """Sheets as the model gives them: {index: (SheetInfo, {(row, col): CellModel})}."""
    count = rng.randint(1, 25)
    book = {}
    names = set()
    for index in range(count):
        name = _draw_text(rng, 300) or f"S{index}"
        while name in names:
            name += "_"
        names.add(name)
        kind = "chartsheet" if rng.random() < 0.08 else "worksheet"
        state = rng.choice(["visible"] * 6 + ["hidden", "veryHidden"])
        rows, cols = rng.randint(0, 400), rng.randint(1, 60)
        cells = {}
        if kind == "worksheet" and rows:
            for _ in range(rng.randint(0, 120)):
                r, c = rng.randint(1, rows), rng.randint(1, cols)
                kind_ = rng.choice(["text", "number", "date"])
                display = _draw_text(rng, rng.choice([5_000, 9_000]) if rng.random() < 0.02
                                     else 60)
                value = rng.choice(["2026-03-01T00:00:00", "2026-03-01T18:30:00",
                                    "18:30:00"]) if kind_ == "date" else display
                cells[(r, c)] = CellModel(
                    row=r, col=c, ref="", kind=kind_, value=value,
                    formula=("=" + _draw_text(rng, 40)) if rng.random() < 0.2 else "",
                    display=display)
        info = SheetInfo(index=index, name=name, state=state, kind=kind,
                         max_row=rows if kind == "worksheet" else 0,
                         max_col=cols if kind == "worksheet" else 0)
        book[index] = (info, cells)
    return book


def _part(info, cells, first_row, last_row, max_chars, count):
    """What `_workbook_text_local` builds for one sheet, from drawn cells."""
    from vaf.core.workbook_model import (WINDOW_MAX_COLS, _part_from_window, _TextPart,
                                         _window_rows)
    if info.kind == "chartsheet":
        return _TextPart(index=info.index, name=info.name, first_row=first_row,
                         end_row=first_row, max_row=None, chart=True)
    end = info.max_row if last_row is None else min(last_row, info.max_row)
    if end < first_row:
        return _TextPart(index=info.index, name=info.name, first_row=first_row, end_row=end,
                         max_row=info.max_row, last_col=min(info.max_col, WINDOW_MAX_COLS),
                         col_total=info.max_col,
                         next_after=(first_row if last_row is not None
                                     and first_row <= info.max_row else None))
    request = {"first_row": first_row, "max_chars": max_chars}
    rows = _window_rows(request, count, min(info.max_col, WINDOW_MAX_COLS), end)
    last = min(first_row + rows - 1, info.max_row)
    window = SheetWindow(index=info.index, name=info.name, first_row=first_row, first_col=1,
                         last_row=last, last_col=info.max_col, max_row=info.max_row,
                         max_col=info.max_col,
                         cells=[cell for (r, _c), cell in sorted(cells.items())
                                if first_row <= r <= last])
    return _part_from_window(window, [], end, last + 1 if last < end else None,
                             max_chars=max_chars)


def _render(book, *, sheet, first_row, last_row, max_chars, hint):
    from vaf.core.workbook_model import _TEXT_MAX_SHEETS, _render_workbook_text
    overview = sheet is None and first_row == 1 and last_row is None
    if overview:
        chosen = [i for i, (info, _c) in book.items()
                  if info.kind == "worksheet" and info.state == "visible"][:_TEXT_MAX_SHEETS]
    else:
        chosen = [sheet]
    count = sum(1 for i in chosen if book[i][0].kind == "worksheet")
    parts = [_part(*book[i], first_row, last_row, max_chars, count) for i in chosen]
    text = _render_workbook_text([info for info, _c in book.values()], parts,
                                 max_chars=max_chars, locale_key="en", more_hint=hint,
                                 notes=["A note."] if hint else [], overview=overview)
    return text, parts


def _unescape_row(line: str) -> tuple:
    cells, current, k = [], [], 0
    while k < len(line):
        char = line[k]
        if char == "\\" and k + 1 < len(line):
            current.append({"\\": "\\", "|": "|", "n": "\n"}[line[k + 1]])
            k += 2
            continue
        if char == "|":
            cells.append("".join(current))
            current = []
        else:
            current.append(char)
        k += 1
    cells.append("".join(current))
    # "N | c1 | c2": one space each side of every separator.
    number = int(cells[0][:-1])
    inner = [cell[1:] for cell in cells[1:]]
    inner = [cell[:-1] if k < len(inner) - 1 else cell for k, cell in enumerate(inner)]
    return number, inner


def _expected(cell: CellModel) -> str:
    """The cell's text cleaned of control characters and with every line break as "\n",
    uncut: what its row line must give back, up to the cut."""
    from vaf.core.workbook_model import _TEXT_BREAKS, _TEXT_CONTROLS, _cell_text
    return _TEXT_CONTROLS.sub("", _TEXT_BREAKS.sub("\n", _cell_text(cell)))


def _gives_back(got: str, want: str) -> bool:
    """A row's cell gives back its text: whole, or cut, a start of it of at most 2,000
    characters (2,000 when its scanned start holds that many) followed by the count of the
    rest."""
    from vaf.core.workbook_model import _TEXT_CELL_MAX
    marker = re.search(r"\.\.\.\[\+\d+ chars\]$", got)
    if marker is None:
        return got == want
    shown = got[:marker.start()]
    return len(shown) <= _TEXT_CELL_MAX and want.startswith(shown)


def _check(book, text, parts, max_chars):
    # (a) the budget
    assert len(text) <= max_chars, (len(text), max_chars)
    # (d) no line a name or a cell could have started
    assert not re.search("[\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]", text)
    lines = text.split("\n")
    assert lines[0] == TEXT_FRAMING
    for line in lines[1:]:
        assert line == "" or _PREFIXES.match(line), line[:200]
    # (b) every row line gives its cells back
    blocks = text.split("\n\n--- ")[1:]
    assert len(blocks) <= len(parts)
    for block, part in zip(blocks, parts):
        cells = book[part.index][1]
        for line in block.split("\n")[1:]:
            if not re.match(r"\d+ \| ", line) or re.search(r"\.\.\.\[row cut, \d+ chars\]$",
                                                           line):
                continue
            number, got = _unescape_row(line)
            row = {c: cell for (r, c), cell in cells.items() if r == number}
            want = [_expected(row[c]) if c in row else "" for c in range(1, len(got) + 1)]
            assert all(_gives_back(g, w) for g, w in zip(got, want)), (number, got[:3],
                                                                       want[:3])


def _page_through(book, index, first_row, last_row, max_chars, hint):
    """(c) following the "not shown" lines over one sheet visits every non-empty row from
    first_row to last_row once, in at most rows + 1 calls."""
    info, cells = book[index]
    end = info.max_row if last_row is None else min(last_row, info.max_row)
    wanted = sorted({r for (r, _c), cell in cells.items()
                     if first_row <= r <= end and _expected(cell)})
    seen, start = [], first_row
    for _call in range(info.max_row + 2):
        text, parts = _render(book, sheet=index, first_row=start, last_row=last_row,
                              max_chars=max_chars, hint=hint)
        _check(book, text, parts, max_chars)
        seen.extend(_row_numbers(text))
        tail = re.search(r"^\[Rows (?:from )?(\d+)", text.split("\n")[-1])
        if tail is None:
            break
        assert int(tail.group(1)) > (seen[-1] if seen else start - 1) or not seen
        assert int(tail.group(1)) >= start
        if int(tail.group(1)) == start and not _row_numbers(text):
            pytest.fail(f"no progress at row {start}")
        start = int(tail.group(1))
    else:
        pytest.fail("paging did not end")
    assert seen == wanted, (seen[:10], wanted[:10])


def _one_sheet_text(cells, max_chars=2_000, **part) -> str:
    from vaf.core.workbook_model import _part_from_window, _render_workbook_text
    rows = max([cell.row for cell in cells] or [1])
    cols = max([cell.col for cell in cells] or [1])
    info = SheetInfo(index=0, name="S", max_row=rows, max_col=cols)
    window = SheetWindow(index=0, name="S", first_row=1, first_col=1, last_row=rows,
                         last_col=cols, max_row=rows, max_col=cols, cells=cells)
    return _render_workbook_text([info], [_part_from_window(window, [], rows, None)],
                                 max_chars=max_chars, locale_key="en", more_hint=None,
                                 notes=[], overview=False)


@pytest.mark.parametrize("max_chars", [2_000, 12_000])
def test_the_continuation_line_has_its_room_kept(max_chars):
    """Rows of a few characters leave less slack than the continuation line needs, so the
    room for it must be kept before the rows are added: the page ends with that line and
    keeps every detail. MUTATION: forget the room kept for the continuation line - red."""
    cells = [CellModel(row=r, col=1, ref=f"A{r}", kind="text", display="x")
             for r in range(1, 3_001)]
    text = _one_sheet_text(cells, max_chars=max_chars)
    assert len(text) <= max_chars
    assert text.splitlines()[-1].startswith("[Rows ")
    assert "\nrow | A\n" in text


def test_fuzz_regression_a_cut_count_is_never_negative():
    """Found by the fuzz (seed 519) once long cells were cleaned piece by piece: the last
    piece ran past the cell's end and the count of the characters not shown went negative."""
    from vaf.core.workbook_model import _text_cell
    assert _text_cell("a" * 1_999 + "\x00" * 10 + "b" * 5) == "a" * 1_999 + "b...[+4 chars]"
    assert _text_cell("c" * 2_001) == "c" * 2_000 + "...[+1 chars]"
    assert _text_cell("d" * 1_990 + "\x01" * 20) == "d" * 1_990


def test_fuzz_regression_a_cr_lf_across_a_piece_is_one_line_break():
    """Found by the fuzz (seed 519, 20,000 draws) once long cells were cleaned piece by
    piece: a piece ending in CR took the next character even when it was a second CR, so
    the CR LF after it was split and counted as two line breaks."""
    from vaf.core.workbook_model import _text_cell
    raw = "\x00" * 100 + "a" * 1_899 + "\r\r\n" + "b" * 200
    out = _text_cell(raw)
    assert out.startswith("a" * 1_899 + "\\n\\n" + "b" * 99 + "...[+")
    assert re.fullmatch(r"\.\.\.\[\+\d+ chars\]", out[len("a" * 1_899 + "\\n\\n" + "b" * 99):])


def test_fuzz_regression_a_row_of_control_characters_only_is_skipped():
    """Found by the fuzz (seed 519): a row whose cells hold only control characters rendered
    as an empty row line, since the cell was tested before its controls were dropped."""
    text = _one_sheet_text([CellModel(row=1, col=1, ref="A1", kind="text", display="\x00\x01"),
                            CellModel(row=2, col=1, ref="A2", kind="text", display="kept"),
                            CellModel(row=2, col=3, ref="C2", kind="text", display="\x1f")])
    assert _row_numbers(text) == [2]
    assert text.splitlines()[-1] == "2 | kept"


def test_the_renderer_holds_its_invariants_under_fuzz():
    """Seeded draws over the pure renderer: the budget, the round trip of every row line,
    paging that ends having visited every row once, and no line a name or a cell could
    start. VAF_FUZZ_DRAWS raises the count outside the suite."""
    draws = int(os.environ.get("VAF_FUZZ_DRAWS") or 500)
    rng = random.Random(519)
    for _draw in range(draws):
        book = _draw_book(rng)
        max_chars = rng.randint(2_000, 50_000)
        hint = rng.choice([None, "Continue {sheet} at {row} {x} {", "next {row}", ""])
        text, parts = _render(book, sheet=None, first_row=1, last_row=None,
                              max_chars=max_chars, hint=hint)
        _check(book, text, parts, max_chars)
        sheets = [i for i, (info, _c) in book.items() if info.kind == "worksheet"]
        if sheets:
            index = rng.choice(sheets)
            first = rng.randint(1, book[index][0].max_row + 2)
            last = rng.choice([None, max(1, first + rng.randint(-2, 300))])
            if last is not None and last < first:
                # Nothing asked: one render, no paging (its continuation drops end_line).
                text, parts = _render(book, sheet=index, first_row=first, last_row=last,
                                      max_chars=2_000, hint=hint)
                _check(book, text, parts, 2_000)
                assert not _row_numbers(text)
                continue
            _page_through(book, index, first, last, rng.randint(2_000, 20_000), hint)


# ---- calculated reads: the text says the values are VAF's ---------------------------------

def _calculated_book(rows: int = 0) -> bytes:
    from test_workbook_calculated_read import _book
    return _book(extra_rows=rows)


def test_the_text_shows_calculated_amounts_with_its_note(tmp_path, monkeypatch):
    """``calculate="on"``: the amounts a script left without values show LibreOffice's, a
    line after the sheet list says VAF calculated them, the framing line stays first and the
    text stays within ``max_chars``, also when the budget is tight. MUTATION: omit the note
    - red."""
    from workbook_packages import fake_recalculator
    fake_recalculator(monkeypatch)
    target = _write(tmp_path, _calculated_book(rows=400))
    for max_chars in (12_000, 2_000):
        text = workbook_text(target, calculate="on", max_chars=max_chars)
        lines = text.splitlines()
        assert len(text) <= max_chars and lines[0] == TEXT_FRAMING
        assert lines[2].startswith("Sheets (2): ")
        assert lines[3] == ("Formulas without a saved value were calculated by VAF with "
                            "LibreOffice when this file was read; Excel can show different "
                            "values.")
        assert "3 | Rent | 42.00 € [=SUMIFS(" in text
        assert "VAF did not calculate them" in text and "not calculated here" not in text


def test_a_failed_calculation_says_why_in_the_text(tmp_path, monkeypatch):
    """A failed calculation keeps the amounts empty and says why, in VAF's fixed words, with
    what calculates them; a sheet without such a formula gets no note."""
    from vaf.core.workbook_recalc import REASONS
    from workbook_packages import fake_recalculator
    fake_recalculator(monkeypatch, "exit1")
    target = _write(tmp_path, _calculated_book())
    text = workbook_text(target, calculate="on")
    note = text.splitlines()[3]
    assert note == ("Formulas without a saved value show empty. VAF could not calculate them "
                    f"here: {REASONS['no_result']}. Excel or LibreOffice calculates them when "
                    "the file is opened.")
    assert "3 | Rent | [=SUMIFS(" in text
    clean = workbook_text(target, calculate="on", sheet=0, last_row=2)
    assert "VAF could not calculate" not in clean and "calculated by VAF" not in clean


def test_read_file_and_the_librarian_read_calculated_values(tmp_path, monkeypatch):
    """Both agent lanes read with ``calculate="on"``: their answers carry the calculated
    amount and the note. MUTATION: pass "off" in read_file - red; in the librarian - red."""
    from workbook_packages import fake_recalculator
    fake_recalculator(monkeypatch)
    target = _write(tmp_path, _calculated_book())
    for answer in (_read_file(target), _librarian(target)):
        assert "3 | Rent | 42.00 € [=SUMIFS(" in answer, answer[:600]
        assert "calculated by VAF with LibreOffice" in answer
    for name in ("filesystem.py", "librarian.py"):
        source = (REPO / "vaf" / "tools" / name).read_text(encoding="utf-8")
        call = source[source.index("text = workbook_text("):]
        call = call[:call.index(")\n")]
        assert 'calculate="on"' in call, name
