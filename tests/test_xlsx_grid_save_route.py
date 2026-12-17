# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The grid editor's save, POST /api/file/save-xlsx (vaf/harness/web_server.py).

The route used to rebuild a NEW workbook from the editor's HTML tables, so every style,
number format, formula, merge and sheet name was lost, and every styled workbook went to a
copy. It now applies the person's cell edits through `vaf.edit_workbook` in the workbook
worker: the file keeps everything the edits do not touch, and the formulas are calculated
again. The tests call the route function with a real request body, through the real worker,
under a scratch home; each names the mutation it catches.
"""
import asyncio
import hashlib
import json
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

openpyxl = pytest.importorskip("openpyxl")

from openpyxl.styles import Alignment, Font, PatternFill  # noqa: E402

from test_file_routes_account_jail import TENANT, tree  # noqa: E402,F401 - fixture

OTHER = "ffff0000-0000-0000-0000-000000000000"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _worker(monkeypatch):
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)


def _rev(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _request(scope, raw: bytes, role="user", declared=True):
    sent = []

    async def receive():
        if sent:
            return {"type": "http.disconnect"}
        sent.append(1)
        return {"type": "http.request", "body": raw, "more_body": False}

    headers = [(b"content-type", b"application/json")]
    if declared:
        headers.append((b"content-length", str(len(raw)).encode()))
    req = Request({"type": "http", "method": "POST", "path": "/api/file/save-xlsx",
                   "headers": headers}, receive)
    if scope is not None:
        req.state.user = {"user_id": "7", "username": "alice", "role": role,
                          "user_scope_id": scope}
    return req


def _post(scope=TENANT, **body):
    from vaf.harness import web_server as ws
    return asyncio.run(ws.save_file_as_xlsx(_request(scope, json.dumps(body).encode())))


def _refused(scope=TENANT, **body) -> HTTPException:
    with pytest.raises(HTTPException) as refused:
        _post(scope, **body)
    return refused.value


def _measured(path: Path) -> Path:
    """The measured fixture: three sheets, a merged bold 16 pt title, B4 a euro amount in
    italic on a grey fill, right aligned, a formula total, column A at width 38, frozen at
    A4."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Overview 2026"
    ws["A1"] = "Cash book 2026"
    ws["A1"].font = Font(bold=True, size=16)
    ws.merge_cells("A1:C1")
    ws["A4"], ws["B4"] = "Rent", 1798.25
    ws["B4"].number_format = '#,##0.00\\ "€"'
    ws["B4"].font = Font(italic=True)
    ws["B4"].fill = PatternFill("solid", fgColor="D9D9D9")
    ws["B4"].alignment = Alignment(horizontal="right")
    ws["A6"], ws["B6"] = "Total", "=SUM(B4:B5)"
    ws.column_dimensions["A"].width = 38
    ws.freeze_panes = "A4"
    wb.create_sheet("Months")["A1"] = "March"
    wb.create_sheet("Archive")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


_EDITS = [{"op": "set_values", "sheet": "Overview 2026", "start": "B4", "values": [[2000.5]]},
          {"op": "set_values", "sheet": "Overview 2026", "start": "B5", "values": [["=B4*2"]]}]


def _book(tree) -> Path:
    return _measured(tree["own"].with_name("budget.xlsx"))


# ---- AC 4: the save keeps the workbook --------------------------------------------------------

def test_grid_save_keeps_styles_formulas_names(tree):
    """The cells change and nothing else does: B4's format, italic, fill and alignment, the
    merge, the sheet names, the untouched formula, column A's width and the freeze. The
    answer names the new revision, and the next model load carries it. MUTATION: rebuild the
    workbook from the values (the old `_render_xlsx` lane) - red; drop the revision header
    of the model route - red."""
    from vaf.harness import web_server as ws
    book = _book(tree)
    out = _post(path=str(book), operations=_EDITS, base_revision=_rev(book))
    assert out["redirected"] is False and Path(out["path"]) == book
    assert out["revision"] == _rev(book)
    wb = openpyxl.load_workbook(book)
    sheet = wb["Overview 2026"]
    assert wb.sheetnames == ["Overview 2026", "Months", "Archive"]
    assert sheet["B4"].value == 2000.5 and sheet["B5"].value == "=B4*2"
    assert sheet["B4"].number_format == '#,##0.00\\ "€"'
    assert sheet["B4"].font.italic and sheet["B4"].fill.fgColor.rgb.endswith("D9D9D9")
    assert sheet["B4"].alignment.horizontal == "right"
    assert [str(r) for r in sheet.merged_cells.ranges] == ["A1:C1"]
    assert sheet["A1"].font.bold and sheet["A1"].font.size == 16
    assert sheet["B6"].value == "=SUM(B4:B5)"
    assert sheet.column_dimensions["A"].width == 38 and sheet.freeze_panes == "A4"
    # The suite runs with the calculation off: the answer says what came of it.
    assert out["recalc"]["state"] == "off" and out["recalc"]["reason_code"] == "off"
    assert out["recalc"]["formulas"] == 2

    loaded = asyncio.run(ws.get_file_xlsx_model(
        _request(TENANT, b""), str(book), sheet=None, first_row=1, locale="de",
        calculate="on"))
    assert loaded.headers["X-VAF-Revision"] == out["revision"]
    assert loaded.headers["Cache-Control"] == "no-store"


def test_the_recalculated_values_and_errors_come_back(tree, monkeypatch):
    """With a calculator the total has its value in the saved file, and a formula the edit
    wrote that shows an error comes back with its cell, marked as written. MUTATION: leave
    the recalculation out of the answer - red."""
    from workbook_packages import fake_recalculator
    fake_recalculator(monkeypatch)
    book = _book(tree)
    edits = _EDITS + [{"op": "set_values", "sheet": "Overview 2026", "start": "C5",
                       "values": [["=1/0"]]}]
    out = _post(path=str(book), operations=edits, base_revision=_rev(book))
    recalc = out["recalc"]
    assert recalc["state"] == "calculated" and recalc["reason_code"] == ""
    assert recalc["calculated"] == 3
    assert recalc["errors"] == [{"sheet": "Overview 2026", "ref": "C5", "code": "#DIV/0!",
                                 "written": True}]
    # The stand-in calculator answers 42 for every number; the values are in the file.
    values = openpyxl.load_workbook(book, data_only=True)["Overview 2026"]
    assert values["B5"].value == 42 and values["B6"].value == 42


# ---- AC 5: revision safety ------------------------------------------------------------------

def test_stale_base_refused_before_worker(tree, monkeypatch):
    """MUTATION: drop the precheck - red (the worker runs, and the spy sees it)."""
    book = _book(tree)
    opened = _rev(book)
    wb = openpyxl.load_workbook(book)
    wb["Overview 2026"]["C7"] = "the agent's edit"
    wb.save(book)
    before = book.read_bytes()
    calls = []
    monkeypatch.setattr("vaf.core.workbook_edit.edit_workbook",
                        lambda *a, **k: calls.append(a) or pytest.fail("the worker ran"))
    refusal = _refused(path=str(book), operations=_EDITS, base_revision=opened)
    assert refusal.status_code == 409 and refusal.detail["code"] == "conflict"
    assert refusal.detail["current_revision"] == _rev(book)
    assert calls == [] and book.read_bytes() == before


def test_changed_between_check_and_read(tree, monkeypatch):
    """The file changes after the precheck, before the worker reads it: 409, and the other
    change stays. The check of the revision the worker read and the revision-safe write
    behind it both catch this; comparing the worker's revision with the file's current one
    instead of the base is an equivalent mutation for that reason (the write refuses it).
    MUTATION: drop both - red."""
    from vaf.core import workbook_edit
    book = _book(tree)
    opened = _rev(book)
    real = workbook_edit.edit_workbook

    def raced(*a, **k):
        wb = openpyxl.load_workbook(book)
        wb["Months"]["B1"] = "the agent's edit"
        wb.save(book)
        return real(*a, **k)

    monkeypatch.setattr(workbook_edit, "edit_workbook", raced)
    refusal = _refused(path=str(book), operations=_EDITS, base_revision=opened)
    assert refusal.status_code == 409 and refusal.detail["code"] == "conflict"
    assert refusal.detail["current_revision"] == _rev(book)
    assert openpyxl.load_workbook(book)["Months"]["B1"].value == "the agent's edit"
    assert openpyxl.load_workbook(book)["Overview 2026"]["B4"].value == 1798.25


def test_overwrite_applies_on_top(tree):
    """Overwrite names the current revision: the person's cells land on the changed file
    and its other change stays."""
    book = _book(tree)
    opened = _rev(book)
    wb = openpyxl.load_workbook(book)
    wb["Months"]["B1"] = "the agent's edit"
    wb.save(book)
    assert _refused(path=str(book), operations=_EDITS, base_revision=opened).status_code == 409
    _post(path=str(book), operations=_EDITS, base_revision=_rev(book))
    wb = openpyxl.load_workbook(book)
    assert wb["Months"]["B1"].value == "the agent's edit"
    assert wb["Overview 2026"]["B4"].value == 2000.5


def test_as_copy_leaves_original(tree):
    book = _book(tree)
    opened = _rev(book)
    wb = openpyxl.load_workbook(book)
    wb["Months"]["B1"] = "changed meanwhile"
    wb.save(book)
    before = book.read_bytes()
    out = _post(path=str(book), operations=_EDITS, base_revision=opened, as_copy=True)
    copy = book.with_name("budget (bearbeitet).xlsx")
    assert out["redirected"] is True and Path(out["path"]) == copy
    assert book.read_bytes() == before
    assert openpyxl.load_workbook(copy)["Overview 2026"]["B4"].value == 2000.5


# ---- AC 6: a save that would lose something goes to a copy ------------------------------------

def _losing(monkeypatch, lost=("shapes",)):
    from vaf.core import workbook_edit
    real = workbook_edit.edit_workbook

    def lossy(*a, **k):
        edit = real(*a, **k)
        edit.lost = list(lost)
        return edit

    monkeypatch.setattr(workbook_edit, "edit_workbook", lossy)


def test_lossy_edit_goes_to_copy(tree, monkeypatch):
    """MUTATION: ignore `edit.lost` - red; ask the HTML loss report again (office=True) -
    red."""
    _losing(monkeypatch)
    book = _book(tree)
    before = book.read_bytes()
    out = _post(path=str(book), operations=_EDITS, base_revision=_rev(book))
    copy = book.with_name("budget (bearbeitet).xlsx")
    assert out["redirected"] is True and Path(out["path"]) == copy
    assert out["lost"] == ["shapes"]
    assert book.read_bytes() == before
    assert openpyxl.load_workbook(copy)["Overview 2026"]["B4"].value == 2000.5


def test_an_edit_that_loses_nothing_is_written_in_place_whatever_the_file_holds(tree):
    """A styled workbook with formulas and merges is no longer "lossy": its save keeps
    them. MUTATION: pass office=True to the editor save (the old HTML loss report) - red."""
    book = _book(tree)
    out = _post(path=str(book), operations=_EDITS, base_revision=_rev(book))
    assert out["redirected"] is False and "lost" not in out
    assert not book.with_name("budget (bearbeitet).xlsx").exists()


def test_existing_copy_refused(tree, monkeypatch):
    _losing(monkeypatch)
    book = _book(tree)
    copy = book.with_name("budget (bearbeitet).xlsx")
    copy.write_bytes(b"earlier edits")
    refusal = _refused(path=str(book), operations=_EDITS, base_revision=_rev(book))
    assert refusal.status_code == 409 and refusal.detail["code"] == "copy_exists"
    assert Path(refusal.detail["path"]) == copy and copy.read_bytes() == b"earlier edits"


# ---- AC 7: errors by code, no path ----------------------------------------------------------

def test_a_refused_formula_is_an_operation_error_and_nothing_is_written(tree):
    """MUTATION: answer str(e) instead of describe_error - the guard in
    test_error_replies_carry_no_path; drop the index - red."""
    book = _book(tree)
    before = book.read_bytes()
    refusal = _refused(path=str(book), base_revision=_rev(book), operations=[
        {"op": "set_values", "sheet": "Overview 2026", "start": "B4", "values": [[1]]},
        {"op": "set_values", "sheet": "Overview 2026", "start": "C4",
         "values": [['=WEBSERVICE("x")']]}])
    assert refusal.status_code == 422
    assert refusal.detail["code"] == "operation" and refusal.detail["index"] == 1
    assert "WEBSERVICE" in refusal.detail["message"]
    # The editor words it from these, in the reader's language (the message is the agent's).
    assert (refusal.detail["refusal"], refusal.detail["cell"], refusal.detail["function"]) == (
        "refused_function", "C4", "WEBSERVICE")
    assert str(book.parent) not in json.dumps(refusal.detail)
    assert book.read_bytes() == before


def _raising(error):
    def raise_(*a, **k):
        raise error
    return raise_


@pytest.mark.parametrize("case, status, code", [
    ("text", 422, "invalid"),
    ("busy", 503, "reader_busy"),
    ("unavailable", 503, "reader_unavailable"),
    ("import", 503, "not_installed"),
    ("crash", 500, "error"),
])
def test_save_errors_by_code(tree, monkeypatch, case, status, code):
    from vaf.core.fair_queue import QueueBusy
    from vaf.core.workbook_pool import ReaderUnavailable
    book = tree["own"].with_name("budget.xlsx")
    if case == "text":
        book.write_text("Item;Amount\nRent;900\n", encoding="utf-8")
    else:
        _measured(book)
        error = {"busy": QueueBusy("workbook", "full"),
                 "unavailable": ReaderUnavailable("the reader could not start"),
                 "import": ImportError("no openpyxl"),
                 "crash": OSError(2, "No such file", str(book))}[case]
        monkeypatch.setattr("vaf.core.workbook_edit.edit_workbook", _raising(error))
    before = book.read_bytes()
    refusal = _refused(path=str(book), operations=_EDITS, base_revision=_rev(book))
    assert refusal.status_code == status and refusal.detail["code"] == code
    assert str(book.parent) not in json.dumps(refusal.detail)
    assert book.read_bytes() == before


def test_a_docx_and_another_accounts_file_are_refused(tree):
    """MUTATION: drop the suffix check - red (400)."""
    own_doc = tree["own"].with_name("letter.docx")
    own_doc.write_bytes(b"x")
    assert _refused(path=str(own_doc), operations=_EDITS).status_code == 400
    foreign = _measured(tree["other"].with_name("theirs.xlsx"))
    before = foreign.read_bytes()
    assert _refused(path=str(foreign), operations=_EDITS,
                    base_revision=_rev(foreign)).status_code == 403
    assert foreign.read_bytes() == before
    assert _refused(path=str(tree["own"].with_name("missing.xlsx")),
                    operations=_EDITS).status_code == 404


def test_an_xlsm_is_saved_as_an_xlsm(tree):
    book = tree["own"].with_name("macro.xlsm")
    _measured(book.with_suffix(".xlsx")).rename(book)
    out = _post(path=str(book), operations=_EDITS, base_revision=_rev(book))
    assert Path(out["path"]) == book and out["redirected"] is False


# ---- the amendments: body cap, one save per account, off the loop -------------------------------

def test_a_body_over_the_cap_is_refused_before_it_is_parsed(tree, monkeypatch):
    """Counted on the raw bytes, by the declared length and as it streams in. MUTATION:
    measure the decoded body - red (the escapes decode to a fraction of their size);
    drop the streamed count - red (the undeclared body)."""
    from vaf.harness import web_server as ws
    book = _book(tree)
    before = book.read_bytes()
    parsed = []
    monkeypatch.setattr(ws.FileSaveXlsxRequest, "model_validate_json",
                        classmethod(lambda cls, raw: parsed.append(raw) or pytest.fail("parsed")))
    text = "\\u0041" * ((ws.XLSX_SAVE_MAX_BODY // 6) + 10)
    raw = json.dumps({"path": str(book), "operations": [
        {"op": "set_values", "start": "A1", "values": [["x"]]}]}).replace('"x"', f'"{text}"')
    assert len(raw.encode()) > ws.XLSX_SAVE_MAX_BODY
    assert len(json.loads(raw)["operations"][0]["values"][0][0]) < ws.XLSX_SAVE_MAX_BODY
    for declared in (True, False):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(ws.save_file_as_xlsx(_request(TENANT, raw.encode(), declared=declared)))
        assert refused.value.status_code == 413
        assert refused.value.detail["code"] == "too_large"
    assert parsed == [] and book.read_bytes() == before


def test_a_body_that_is_no_grid_save_is_refused(tree):
    from vaf.harness import web_server as ws
    for raw in (b"not json", b'{"path": 3}', b'{"path": "x.xlsx"}'):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(ws.save_file_as_xlsx(_request(TENANT, raw)))
        assert refused.value.status_code == 422
        assert refused.value.detail["code"] == "invalid_request"


def test_one_save_per_account_at_a_time(tree, monkeypatch):
    """A second save of the same account while one runs answers 429 at once; another
    account's save runs; the slot is free again afterwards, after a failure too.
    MUTATION: drop the slot - red; keep it after a refusal - red."""
    import threading
    from vaf.harness import web_server as ws
    from vaf.core import workbook_edit
    real = workbook_edit.edit_workbook
    book = _book(tree)
    mine = _measured(tree["own"].parent / "second.xlsx")
    entered, release = threading.Event(), threading.Event()

    def slow(*a, **k):
        entered.set()
        assert release.wait(30)
        return real(*a, **k)

    monkeypatch.setattr(workbook_edit, "edit_workbook", slow)

    async def go():
        first = asyncio.create_task(ws.save_file_as_xlsx(_request(TENANT, json.dumps(
            {"path": str(book), "operations": _EDITS, "base_revision": _rev(book)}).encode())))
        while not entered.is_set():
            await asyncio.sleep(0.01)
        with pytest.raises(HTTPException) as busy:
            await ws.save_file_as_xlsx(_request(TENANT, json.dumps(
                {"path": str(mine), "operations": _EDITS,
                 "base_revision": _rev(mine)}).encode()))
        release.set()
        return busy.value, await first

    busy, first = asyncio.run(go())
    assert busy.status_code == 429 and busy.detail["code"] == "save_in_progress"
    assert first["redirected"] is False
    assert ws._grid_saves == set()
    monkeypatch.setattr(workbook_edit, "edit_workbook", real)
    assert _refused(path=str(mine), operations=_EDITS, base_revision="0" * 64).status_code == 409
    assert ws._grid_saves == set()
    _post(path=str(mine), operations=_EDITS, base_revision=_rev(mine))


def test_the_save_runs_off_the_event_loop(tree, monkeypatch):
    """The precheck, the operation check and the worker request run in a worker thread.
    MUTATION: call the save body on the loop - red."""
    from vaf.harness import web_server as ws
    from vaf.core import workbook_edit
    book = _book(tree)
    monkeypatch.setattr(workbook_edit, "edit_workbook",
                        lambda *a, **k: time.sleep(0.5) or pytest.fail("stop here"))
    ticks = []

    async def go():
        async def ticker():
            while True:
                await asyncio.sleep(0.05)
                ticks.append(1)

        t = asyncio.create_task(ticker())
        try:
            await ws.save_file_as_xlsx(_request(TENANT, json.dumps(
                {"path": str(book), "operations": _EDITS,
                 "base_revision": _rev(book)}).encode()))
        except BaseException:
            pass
        t.cancel()

    asyncio.run(go())
    assert len(ticks) >= 4


# ---- AC 8: the lossy HTML lane is gone --------------------------------------------------------

def test_as_html_refuses_xlsx(tree):
    from vaf.harness import web_server as ws
    book = _book(tree)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(ws.get_file_as_html(_request(TENANT, b""), str(book)))
    assert refused.value.status_code == 400
    assert refused.value.detail == "Only .docx and .pptx can be converted to HTML here"


def test_lossy_lane_deleted():
    """MUTATION: keep the xlsx branch of the loss report - red."""
    import re
    names = ("_render_xlsx", "loss_reasons", "_html_loss_reasons", "LOSS_REASONS",
             "isXlsxPath", "formulaBarText")
    hits = []
    for folder, suffixes in (("vaf", (".py",)), ("web/lib", (".ts",)),
                             ("web/components", (".ts", ".tsx")), ("web/app", (".ts", ".tsx"))):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix in suffixes and "node_modules" not in path.parts:
                text = path.read_bytes().decode("utf-8", "replace")
                hits += [f"{path.name}:{n}" for n in names
                         if re.search(rf"\b{re.escape(n)}\b", text)]
    assert hits == []
    worker = (ROOT / "vaf/core/workbook_worker.py").read_text(encoding="utf-8")
    assert 'op == "loss"' not in worker
    server = (ROOT / "vaf/harness/web_server.py").read_text(encoding="utf-8")
    report = server[server.index("def _office_loss_report"):server.index("REVISION_HEADER =")]
    assert '".xlsx"' not in report and "workbook_model" not in report


def test_the_slot_is_held_until_the_save_itself_ends(tree, monkeypatch):
    """A request cancelled while its worker thread runs (the client went away) keeps the
    account's slot until that thread ends, so no second save of the account runs beside it.
    MUTATION: release the slot when the request ends - red."""
    import threading
    from vaf.harness import web_server as ws
    from vaf.core import workbook_edit
    real = workbook_edit.edit_workbook
    book = _book(tree)
    entered, release = threading.Event(), threading.Event()

    def slow(*a, **k):
        entered.set()
        assert release.wait(30)
        return real(*a, **k)

    monkeypatch.setattr(workbook_edit, "edit_workbook", slow)

    async def go():
        first = asyncio.create_task(ws.save_file_as_xlsx(_request(TENANT, json.dumps(
            {"path": str(book), "operations": _EDITS, "base_revision": _rev(book)}).encode())))
        while not entered.is_set():
            await asyncio.sleep(0.01)
        first.cancel()
        try:
            await first
        except BaseException:
            pass
        held = set(ws._grid_saves)
        release.set()
        while ws._grid_saves:
            await asyncio.sleep(0.02)
        return held

    held = asyncio.run(go())
    assert held == {TENANT}
    assert ws._grid_saves == set()


def test_the_parse_and_the_chat_check_run_off_the_loop(tree, monkeypatch):
    """The JSON parse of up to 512 KB and the chat's ownership check (a load of the chat's
    file) run in the worker thread, behind the account's slot, never on the event loop: the
    loop never stalls for the parse's 0.5 s. MUTATION: parse in the handler again - red."""
    from vaf.harness import web_server as ws
    book = _book(tree)
    real = ws.FileSaveXlsxRequest.model_validate_json.__func__

    def slow(cls, raw):
        time.sleep(0.5)
        return real(cls, raw)

    monkeypatch.setattr(ws.FileSaveXlsxRequest, "model_validate_json", classmethod(slow))
    monkeypatch.setattr("vaf.core.workbook_edit.edit_workbook",
                        lambda *a, **k: pytest.fail("stop here"))
    stamps = []

    async def go():
        async def ticker():
            while True:
                stamps.append(time.monotonic())
                await asyncio.sleep(0.02)

        t = asyncio.create_task(ticker())
        await asyncio.sleep(0.05)
        try:
            await ws.save_file_as_xlsx(_request(TENANT, json.dumps(
                {"path": str(book), "operations": _EDITS,
                 "base_revision": _rev(book)}).encode()))
        except BaseException:
            pass
        t.cancel()

    asyncio.run(go())
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert gaps and max(gaps) < 0.3, max(gaps)
