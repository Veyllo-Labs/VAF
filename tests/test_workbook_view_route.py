# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The spreadsheet viewer's server half: GET /api/file/xlsx-model, the attachment lane that
no longer converts a workbook it has a path for, and the document_editor tool's words.

MUTATIONS, each turns the named test red:
- drop the first_row pass-through, or max_cols=50 -> test_route_reads_one_page_of_250_by_100;
- drop the no-store header -> test_route_serves_the_screenshot_model;
- drop locale from the read_workbook call -> test_the_ui_language_reaches_the_formatter;
- read Path(path) without _allowed_file_path -> test_another_account_is_refused_and_its_owner_reads;
- drop the suffix check -> test_a_docx_is_refused;
- map OfficeFileUnreadable to 500, or answer str(e) -> test_errors_answer_with_a_code;
- pass queue_key=None -> test_the_load_runs_off_the_loop_under_the_callers_scope;
- remove the skip, or skip also without a path -> the three attachment tests;
- keep the old sentence for a workbook -> test_document_editor_names_the_viewer_for_a_workbook.
"""
import asyncio
import base64
import functools
import re
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from workbook_packages import cache_value, saved

openpyxl = pytest.importorskip("openpyxl")

from openpyxl.styles import Font, PatternFill  # noqa: E402
from openpyxl.styles.colors import Color  # noqa: E402

OTHER = "ffff0000-0000-0000-0000-000000000000"
OWNER = "ab12cd34-0000-0000-0000-000000000000"
ROUTE = "/api/file/xlsx-model"


@pytest.fixture(autouse=True)
def _in_this_process():
    """The route's logic, in this process: the worker runs the same model function, and
    tests/test_workbook_worker.py proves both give the same model. One test below goes
    through the worker on purpose."""
    with pytest.MonkeyPatch.context() as own:
        own.setenv("VAF_WORKBOOK_WORKERS", "0")
        yield


def _cash_book(extra_rows: int = 0) -> bytes:
    """The picture the viewer is built for: a merged bold 16 pt title, a filled bold header,
    a euro amount, an italic note, a cached total, a wide column A, frozen at A4, a second
    sheet and a hidden third. ``extra_rows`` pads the first sheet for paging."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Overview 2026"
    ws["A1"] = "Cash book 2026"
    ws["A1"].font = Font(bold=True, size=16)
    ws.merge_cells("A1:C1")
    header = PatternFill("solid", fgColor=Color(theme=0, tint=-0.1499984740745262))
    for ref, text in (("A3", "Item"), ("B3", "Amount"), ("C3", "Note")):
        ws[ref] = text
        ws[ref].font = Font(bold=True)
        ws[ref].fill = header
    ws["A4"] = "Rent"
    ws["B4"] = 1798.25
    ws["B4"].number_format = '#,##0.00\\ "€"'
    ws["C4"] = "paid in cash"
    ws["C4"].font = Font(italic=True)
    ws["A5"] = "Total"
    ws["B5"] = "=SUM(B4:B4)"
    ws["B5"].number_format = '#,##0.00\\ "€"'
    ws["A6"] = "Tagged"
    ws["B6"] = 1798.25
    ws["B6"].number_format = '[$-407]#,##0.00'
    for i in range(extra_rows):
        ws.cell(row=7 + i, column=1, value=f"row {7 + i}")
    ws.column_dimensions["A"].width = 38
    ws.freeze_panes = "A4"
    wb.create_sheet("Months")["A1"] = "March"
    wb.create_sheet("Archive").sheet_state = "hidden"
    return cache_value(saved(wb), "B5", "1798.25")


def _client(tmp_path, monkeypatch, name="book.xlsx", data=None):
    from fastapi.testclient import TestClient

    from vaf.core.platform import Platform
    from server_app import shared_app
    app = shared_app()

    home = tmp_path / "home-ab12cd34"
    docs = home / "Documents"
    docs.mkdir(parents=True, exist_ok=True)
    target = docs / name
    target.write_bytes(_cash_book() if data is None else data)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(Platform, "served_file_roots", staticmethod(lambda: [docs.resolve()]))
    monkeypatch.setattr("vaf.api.user_routes.caller_is_admin", lambda request: True)
    return TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 50000)), target, home


def _cells(model) -> dict:
    return {c["ref"]: c for c in model["sheet"]["cells"]}


def test_route_serves_the_screenshot_model(tmp_path, monkeypatch):
    client, target, _ = _client(tmp_path, monkeypatch)
    answer = client.get(ROUTE, params={"path": str(target)})
    assert answer.status_code == 200, answer.text[:300]
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["x-vaf-page-rows"] == "250"
    model = answer.json()
    assert [(s["name"], s["state"]) for s in model["sheets"]] == [
        ("Overview 2026", "visible"), ("Months", "visible"), ("Archive", "hidden")]
    window = model["sheet"]
    assert window["frozen_rows"] == 3
    assert [(m["min_row"], m["min_col"], m["max_row"], m["max_col"]) for m in window["merges"]] == [(1, 1, 1, 3)]
    cells = _cells(model)
    assert cells["B4"]["display"] == "1,798.25 €" and cells["B4"]["align"] == "right"
    assert cells["B5"]["formula"] == "=SUM(B4:B4)" and cells["B5"]["display"] == "1,798.25 €"
    assert model["styles"][cells["A1"]["style"]]["bold"]
    assert model["styles"][cells["B3"]["style"]]["fill_color"] == "#D9D9D9"
    assert model["styles"][cells["C4"]["style"]]["italic"]


def test_the_ui_language_reaches_the_formatter(tmp_path, monkeypatch):
    """The viewer passes the UI language; a locale tag in the format wins over it."""
    client, target, _ = _client(tmp_path, monkeypatch)
    shown = {}
    for locale in (None, "en", "de", "de-DE", "tr"):
        params = {"path": str(target)}
        if locale:
            params["locale"] = locale
        model = client.get(ROUTE, params=params).json()
        cells = _cells(model)
        shown[locale] = (model["locale"], cells["B4"]["display"], cells["B6"]["display"])
    assert shown[None] == shown["en"] == ("en", "1,798.25 €", "1.798,25")
    assert shown["de"] == shown["de-DE"] == ("de", "1.798,25 €", "1.798,25")
    assert shown["tr"] == ("tr", "1.798,25 €", "1.798,25")
    refused = client.get(ROUTE, params={"path": str(target), "locale": "de;rm -rf"})
    assert refused.status_code == 422


def test_sheet_and_first_row_select_the_window(tmp_path, monkeypatch):
    client, target, _ = _client(tmp_path, monkeypatch, data=_cash_book(extra_rows=700))
    second = client.get(ROUTE, params={"path": str(target), "sheet": 1}).json()
    assert second["sheet"]["name"] == "Months"
    page = client.get(ROUTE, params={"path": str(target), "first_row": 501}).json()["sheet"]
    assert (page["first_row"], page["last_row"], page["max_row"], page["truncated"]) == (501, 706, 706, True)
    first = client.get(ROUTE, params={"path": str(target)}).json()["sheet"]
    assert (first["first_row"], first["last_row"]) == (1, 250)
    assert client.get(ROUTE, params={"path": str(target), "first_row": 0}).status_code == 422
    assert client.get(ROUTE, params={"path": str(target), "sheet": -1}).status_code == 422


def test_route_reads_one_page_of_250_by_100(tmp_path, monkeypatch):
    import vaf.core.workbook_model as wm
    client, target, _ = _client(tmp_path, monkeypatch)
    seen = {}
    real = wm.read_workbook

    def spy(path, **kwargs):
        seen.update(kwargs)
        return real(path, **kwargs)

    monkeypatch.setattr(wm, "read_workbook", spy)
    answer = client.get(ROUTE, params={"path": str(target), "sheet": 1, "first_row": 7, "locale": "de"})
    assert answer.status_code == 200, answer.text[:300]
    assert seen == {"sheet": 1, "first_row": 7, "max_rows": 250, "max_cols": 100, "locale": "de",
                    "queue_key": None, "calculate": "on"}


def _request(scope_id, role="user"):
    req = Request({"type": "http", "method": "GET", "path": ROUTE, "headers": []})
    req.state.user = {"user_id": "1", "username": "alice", "role": role, "user_scope_id": scope_id}
    return req


def _call(request, path, **kw):
    from vaf.harness.web_server import get_file_xlsx_model
    params = {"sheet": None, "first_row": 1, "locale": None, "calculate": "on"}
    params.update(kw)
    return asyncio.run(get_file_xlsx_model(request, path=path, **params))


@pytest.fixture
def project_book(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    target = tmp_path / "Documents" / "VAF_Projects" / "ab12cd34" / "book.xlsx"
    target.parent.mkdir(parents=True)
    target.write_bytes(_cash_book())
    return target


def test_another_account_is_refused_and_its_owner_reads(project_book):
    with pytest.raises(HTTPException) as refused:
        _call(_request(OTHER), str(project_book))
    assert refused.value.status_code == 403
    assert str(project_book.parent) not in str(refused.value.detail)
    assert _call(_request(OWNER), str(project_book)).status_code == 200
    assert _call(_request(OTHER, role="admin"), str(project_book)).status_code == 200


def test_a_docx_is_refused(project_book):
    other = project_book.with_name("letter.docx")
    other.write_bytes(project_book.read_bytes())
    with pytest.raises(HTTPException) as refused:
        _call(_request(OWNER), str(other))
    assert refused.value.status_code == 400
    assert refused.value.detail == "Only .xlsx and .xlsm can be shown here"
    xlsm = project_book.with_name("macro.xlsm")
    xlsm.write_bytes(project_book.read_bytes())
    assert _call(_request(OWNER), str(xlsm)).status_code == 200


def _raising(error):
    def fake(*args, **kwargs):
        raise error
    return fake


def _ole2() -> bytes:
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600


@pytest.mark.parametrize("case, status, code", [
    ("not_a_zip", 422, "invalid"),
    ("xls", 422, "xls"),
    ("cell_cap", 422, "too_many_cells"),
    ("unpacked_cap", 422, "too_large"),
    ("no_sheet", 404, "no_sheet"),
    ("not_installed", 503, "not_installed"),
    ("busy", 503, "reader_busy"),
    ("unavailable", 503, "reader_unavailable"),
    ("os_error", 500, "error"),
])
def test_errors_answer_with_a_code(tmp_path, monkeypatch, case, status, code):
    import vaf.core.workbook_model as wm
    from vaf.core.fair_queue import QueueBusy
    from vaf.core.workbook_pool import ReaderUnavailable

    data = {"not_a_zip": b"plain text, not a zip", "xls": _ole2()}.get(case)
    client, target, home = _client(tmp_path, monkeypatch, data=data)
    real = wm.read_workbook
    patched = {
        "cell_cap": functools.partial(real, max_cells=5),
        "unpacked_cap": functools.partial(real, max_unpacked_bytes=2_000),
        "not_installed": _raising(ImportError("openpyxl is missing: pip install vaf[docs]")),
        "busy": _raising(QueueBusy("workbook", "timeout", waited_s=15.0)),
        "unavailable": _raising(ReaderUnavailable("the workbook reader could not start here")),
        "os_error": _raising(PermissionError(13, "Permission denied", str(target))),
    }.get(case)
    if patched:
        monkeypatch.setattr(wm, "read_workbook", patched)
    params = {"path": str(target)}
    if case == "no_sheet":
        params["sheet"] = 9
    answer = client.get(ROUTE, params=params)
    assert answer.status_code == status, answer.text[:300]
    detail = answer.json()["detail"]
    assert detail["code"] == code and isinstance(detail["message"], str) and detail["message"]
    assert str(home) not in answer.text and str(home.resolve()) not in answer.text


def test_the_load_runs_off_the_loop_under_the_callers_scope(project_book, monkeypatch):
    import vaf.core.workbook_model as wm
    seen = {}

    def spy(path, **kwargs):
        try:
            asyncio.get_running_loop()
            seen["on_loop"] = True
        except RuntimeError:
            seen["on_loop"] = False
        seen["key"] = kwargs.get("queue_key")
        return wm.WorkbookModel()

    monkeypatch.setattr(wm, "read_workbook", spy)
    _call(_request(OWNER), str(project_book))
    assert seen == {"on_loop": False, "key": OWNER}


def test_the_route_goes_through_the_worker(project_book, monkeypatch):
    """With the worker on (the shipped setting), the page is read in the worker process and
    waits in the framework's workbook queue."""
    from vaf.core import workbook_pool
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    leases = []
    queue = workbook_pool._queue()
    real_lease = queue.lease

    def lease(key, **kw):
        leases.append(key)
        return real_lease(key, **kw)

    monkeypatch.setattr(queue, "lease", lease)
    answer = _call(_request(OWNER), str(project_book), locale="de")
    import json
    model = json.loads(answer.body)
    assert _cells(model)["B4"]["display"] == "1.798,25 €"
    assert leases == [OWNER]


def test_one_registration_of_the_workbook_queue():
    """The framework registered the queue; a second registration with other numbers raises."""
    vaf_dir = Path(__file__).resolve().parents[1] / "vaf"
    found = []
    for p in vaf_dir.rglob("*.py"):
        text = p.read_bytes().decode("utf-8", "replace")
        found += [p.relative_to(vaf_dir).as_posix() for _ in re.finditer(r'resource_queue\(\s*"workbook"', text)]
    assert found == ["core/workbook_pool.py"], found


# ---- the attachment lane ----------------------------------------------------------------

def _upload(name, data):
    return [{"name": name, "data": base64.b64encode(data).decode("ascii"),
             "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}]


@pytest.fixture
def converters(tmp_path, monkeypatch):
    from vaf.core import session
    from vaf.harness import web_server
    calls = []
    monkeypatch.setattr(web_server, "_office_to_pdf_via_gotenberg",
                        lambda *a, **k: calls.append("gotenberg"))
    monkeypatch.setattr(web_server, "_docx_to_pdf_via_libreoffice",
                        lambda *a, **k: calls.append("libreoffice"))
    real_html = web_server._xlsx_to_html
    monkeypatch.setattr(web_server, "_xlsx_to_html",
                        lambda *a, **k: (calls.append("xlsx_html"), real_html(*a, **k))[1])
    attach = tmp_path / "attachments"
    monkeypatch.setattr(session, "get_session_attachments_dir",
                        lambda sid, scope=None, create=False: (attach.mkdir(exist_ok=True), attach)[1])
    return calls


@pytest.mark.parametrize("name", ["book.xlsx", "macro.xlsm"])
def test_a_workbook_attached_with_a_session_is_not_converted(converters, name):
    from vaf.harness.web_server import process_files_to_sidebar_list
    data = _cash_book()
    (entry,) = asyncio.run(process_files_to_sidebar_list(_upload(name, data), session_id="s1",
                                                         user_scope_id=OWNER))
    assert converters == []
    path = Path(entry["path"])
    assert path.is_absolute() and path.read_bytes() == data
    assert base64.b64decode(entry["data"]) == data
    assert entry["mimeType"].startswith("application/vnd.openxmlformats")
    assert "htmlContent" not in entry


def test_a_workbook_without_a_session_keeps_the_preview(converters):
    from vaf.harness.web_server import process_files_to_sidebar_list
    (entry,) = asyncio.run(process_files_to_sidebar_list(_upload("book.xlsx", _cash_book()),
                                                     user_scope_id=None))
    assert converters == ["gotenberg", "xlsx_html"]
    assert entry["path"] == "Hochgeladen über Web-UI (kein lokaler Pfad)"
    assert "htmlContent" in entry


def test_a_docx_with_a_session_still_converts(converters, tmp_path):
    docx = pytest.importorskip("docx")
    from vaf.harness.web_server import process_files_to_sidebar_list
    target = tmp_path / "letter.docx"
    docx.Document().save(target)
    asyncio.run(process_files_to_sidebar_list(_upload("letter.docx", target.read_bytes()),
                                              session_id="s1", user_scope_id=OWNER))
    assert converters[0] == "gotenberg"


def test_the_librarian_reads_an_xlsm_as_a_workbook(tmp_path):
    """An .xlsm is attachable now; the agent must get its cells, not the zip's bytes as text.
    MUTATION: drop '.xlsm' from the librarian's Excel branch."""
    from vaf.tools.librarian import LibrarianTool
    target = tmp_path / "home-ab12cd34" / "macro.xlsm"
    target.parent.mkdir()
    target.write_bytes(_cash_book())
    text = LibrarianTool()._read_file(target, True)
    assert "Overview 2026" in text and "Rent" in text, text[:300]
    assert "PK\x03\x04" not in text and "[Content_Types]" not in text, text[:300]


# ---- the document_editor tool -----------------------------------------------------------

@pytest.mark.parametrize("name, words", [
    ("book.xlsx", 'Announced "book.xlsx" to this chat. VAF\'s web interface can open it in '
                  'the spreadsheet editor, where the user edits its cells, while the chat is '
                  'open there and if the file lies where the web interface may read it; other '
                  'interfaces show nothing.'),
    ("macro.XLSM", 'Announced "macro.XLSM" to this chat. VAF\'s web interface can open it in '
                   'the spreadsheet editor, where the user edits its cells, while the chat is '
                   'open there and if the file lies where the web interface may read it; '
                   'other interfaces show nothing.'),
    ("letter.docx", 'Announced "letter.docx" to this chat. VAF\'s web interface can open it '
                    'in the Document Editor while the chat is open there and if the file lies '
                    'where the web interface may read it; other interfaces show nothing.'),
])
def test_document_editor_tool_names_the_spreadsheet_editor(tmp_path, monkeypatch, name, words):
    from vaf.core import agent_events, subagent_ipc
    from vaf.tools.document_viewer import DocumentEditorTool
    target = tmp_path / name
    target.write_bytes(b"PK")
    opened = []
    monkeypatch.setattr(subagent_ipc, "get_current_session_id", lambda: "s1")
    monkeypatch.setattr(agent_events, "announce_document",
                        lambda sid, path, title=None: opened.append((sid, path, title)))
    assert DocumentEditorTool().run(path=str(target)) == words
    assert opened == [("s1", str(target.resolve()), name)]
    assert ("An Excel workbook (.xlsx, .xlsm) opens in the spreadsheet editor; to change it "
            "yourself use edit_spreadsheet." in DocumentEditorTool.description)
    assert "read-only" not in DocumentEditorTool.description


def test_the_route_serves_calculated_values_with_the_files_revision(tmp_path, monkeypatch):
    """``calculate`` is ``on`` by default and ``cached`` on request; any other value is refused
    by the query's validation. The model's ``calculation`` goes out in the JSON, and
    ``X-VAF-Revision`` stays the SHA-256 of the file itself, the base the grid editor's save
    names, while the cells show calculated values. MUTATION: send the calculated bytes'
    SHA-256 as the revision - red; drop calculate from the call - red."""
    from test_workbook_calculated_read import _book
    from workbook_packages import fake_recalculator

    from vaf.core.file_revision import revision_of
    fake_recalculator(monkeypatch)
    client, target, _ = _client(tmp_path, monkeypatch, data=_book())
    before = target.read_bytes()
    pending = client.get(ROUTE, params={"path": str(target), "calculate": "cached"})
    assert pending.status_code == 200, pending.text[:300]
    assert pending.json()["calculation"]["state"] == "pending"
    assert _cells(pending.json())["B3"]["display"] == ""
    answer = client.get(ROUTE, params={"path": str(target), "locale": "de"})
    assert answer.status_code == 200, answer.text[:300]
    model = answer.json()
    assert model["calculation"]["state"] == "calculated"
    assert _cells(model)["B3"]["display"] == "42,00 €"
    assert answer.headers["x-vaf-revision"] == revision_of(target)
    assert target.read_bytes() == before
    for bad in ("x", "off", "ON", ""):
        assert client.get(ROUTE, params={"path": str(target), "calculate": bad}).status_code == 422
