# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A chat attachment is never written: its edit goes to the chat's own copy.

The agent's spreadsheet tool already put the edit of an attachment into
``<workspace>/<stem> (bearbeitet)<ext>``, with the rule written inline in the tool. The grid
editor's save is the second lane with the same need, so the rule lives once in vaf/core
(`session.chat_attachment_workspace`, `file_revision.workspace_copy_path`) and both lanes
call it. The route is called with a real body through the real workbook worker under a
scratch home; each test names the mutation it catches.
"""
import asyncio
import json
import os
from pathlib import Path

import pytest
from fastapi import HTTPException

openpyxl = pytest.importorskip("openpyxl")

from test_file_routes_account_jail import TENANT  # noqa: E402
from test_xlsx_grid_save_route import _measured, _request, _rev  # noqa: E402

SESSION = "green123456"
OTHER = "ffff0000-0000-0000-0000-000000000000"
ROOT = Path(__file__).resolve().parents[1]
_EDITS = [{"op": "set_values", "sheet": "Overview 2026", "start": "B4", "values": [[2000.5]]}]


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A scratch home with the tenant's chat, its attachment, and the chip and the session
    owner check stubbed: the chat belongs to the tenant, and no other one."""
    import vaf.tools.filesystem as fs
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)
    fs._shared_room_roots_cache.clear()
    workspace = home / "Documents" / "VAF_Projects" / "ab12cd34" / SESSION
    attachment = _measured(workspace / "attachments" / "budget.xlsx")
    chips = []
    monkeypatch.setattr("vaf.core.agent_events.announce_file",
                        lambda session_id, path, title=None, **k: chips.append(
                            (session_id, str(path), title)))
    owners = {SESSION: TENANT}

    def access(manager, session_id, *, user_scope_id, is_admin, allow_missing=False):
        return (owners.get(session_id) == user_scope_id or is_admin, None)

    monkeypatch.setattr("vaf.core.session.session_access_allowed", access)
    return {"home": home, "workspace": workspace, "attachment": attachment, "chips": chips,
            "copy": workspace / "budget (bearbeitet).xlsx"}


def _post(scope=TENANT, **body):
    from vaf.harness import web_server as ws
    return asyncio.run(ws.save_file_as_xlsx(_request(scope, json.dumps(body).encode())))


def _refused(scope=TENANT, **body) -> HTTPException:
    with pytest.raises(HTTPException) as refused:
        _post(scope, **body)
    return refused.value


@pytest.mark.parametrize("variant", ["plain", "as_copy", "lossy"])
def test_attachment_edit_goes_to_chat_copy(chat, monkeypatch, variant):
    """MUTATION: write the attachment when nothing is lost - red; name the copy beside the
    attachment (`edit_copy_path(target)`) - red."""
    if variant == "lossy":
        from vaf.core import workbook_edit
        real = workbook_edit.edit_workbook

        def lossy(*a, **k):
            edit = real(*a, **k)
            edit.lost = ["shapes"]
            return edit

        monkeypatch.setattr(workbook_edit, "edit_workbook", lossy)
    attachment = chat["attachment"]
    before = attachment.read_bytes()
    out = _post(path=str(attachment), operations=_EDITS, base_revision=_rev(attachment),
                session_id=SESSION, as_copy=variant == "as_copy")
    assert attachment.read_bytes() == before
    assert out["redirected"] is True and out["attachment_copy"] is True
    assert Path(out["path"]) == chat["copy"]
    assert out["lost"] == (["shapes"] if variant == "lossy" else [])
    assert openpyxl.load_workbook(chat["copy"])["Overview 2026"]["B4"].value == 2000.5
    assert not (attachment.parent / "budget (bearbeitet).xlsx").exists()


def test_copy_is_announced_once(chat):
    """MUTATION: skip the chip - red."""
    _post(path=str(chat["attachment"]), operations=_EDITS, session_id=SESSION,
          base_revision=_rev(chat["attachment"]))
    assert chat["chips"] == [(SESSION, str(chat["copy"]), "budget (bearbeitet).xlsx")]


def test_second_save_edits_the_copy_in_place(chat):
    first = _post(path=str(chat["attachment"]), operations=_EDITS, session_id=SESSION,
                  base_revision=_rev(chat["attachment"]))
    second = _post(path=first["path"], session_id=SESSION, base_revision=first["revision"],
                   operations=[{"op": "set_values", "sheet": "Overview 2026", "start": "C4",
                                "values": [["second"]]}])
    assert second["redirected"] is False and "attachment_copy" not in second
    assert Path(second["path"]) == chat["copy"]
    names = sorted(p.name for p in chat["workspace"].rglob("budget*"))
    assert names == ["budget (bearbeitet).xlsx", "budget.xlsx"]
    assert len(chat["chips"]) == 1


def test_existing_attachment_copy_refused(chat):
    chat["copy"].write_bytes(b"earlier edits")
    refusal = _refused(path=str(chat["attachment"]), operations=_EDITS, session_id=SESSION,
                       base_revision=_rev(chat["attachment"]))
    assert refusal.status_code == 409 and refusal.detail["code"] == "copy_exists"
    assert Path(refusal.detail["path"]) == chat["copy"]
    assert chat["copy"].read_bytes() == b"earlier edits" and chat["chips"] == []


def test_an_attachment_without_its_chat_is_never_written(chat):
    before = chat["attachment"].read_bytes()
    refusal = _refused(path=str(chat["attachment"]), operations=_EDITS,
                       base_revision=_rev(chat["attachment"]))
    assert refusal.status_code == 400
    assert refusal.detail["code"] == "attachment_without_chat"
    assert chat["attachment"].read_bytes() == before


def test_a_stale_attachment_save_is_refused_like_any_other(chat, monkeypatch):
    """The edits were made against the attachment as it was loaded: a changed attachment
    answers 409 like any file, before any worker, and no copy is written.
    MUTATION: skip the revision check for an attachment - red (the worker runs)."""
    from vaf.core import workbook_edit
    real = workbook_edit.edit_workbook
    ran = []
    monkeypatch.setattr(workbook_edit, "edit_workbook", lambda *a, **k: ran.append(1) or real(*a, **k))
    opened = _rev(chat["attachment"])
    wb = openpyxl.load_workbook(chat["attachment"])
    wb["Months"]["B1"] = "changed"
    wb.save(chat["attachment"])
    refusal = _refused(path=str(chat["attachment"]), operations=_EDITS, session_id=SESSION,
                       base_revision=opened)
    assert refusal.status_code == 409 and refusal.detail["code"] == "conflict"
    assert ran == [] and not chat["copy"].exists() and chat["chips"] == []
    # Overwrite names the current revision: the cells go into the chat's copy.
    out = _post(path=str(chat["attachment"]), operations=_EDITS, session_id=SESSION,
                base_revision=_rev(chat["attachment"]))
    assert out["attachment_copy"] is True and chat["copy"].is_file()


def test_copy_name_equals_the_tools(chat):
    """The grid's copy is the copy the agent's edit_spreadsheet makes of the same
    attachment, so either lane finds the other's."""
    from vaf.tools.spreadsheet import EditSpreadsheetTool
    out = EditSpreadsheetTool().run(path=str(chat["attachment"]), operations=_EDITS,
                                    session_id=SESSION, user_scope_id=TENANT, user_role="user")
    assert out.startswith("Saved budget (bearbeitet).xlsx, a copy"), out[:200]
    tool_copy = chat["copy"].read_bytes()
    chat["copy"].unlink()
    _post(path=str(chat["attachment"]), operations=_EDITS, session_id=SESSION,
          base_revision=_rev(chat["attachment"]))
    assert chat["copy"].is_file() and len(tool_copy) > 0


def test_other_accounts_chat_id_is_not_an_attachment(chat):
    """The other account's attachment, named with its own chat id: the folder is built from
    the CALLER's scope, so the file is no attachment of the caller's, and the write jail
    refuses the other account's file. A chat id that is not the caller's is refused before
    anything. MUTATION: build the root from the session's owner instead of the caller - red."""
    from vaf.core.session import chat_attachment_workspace, is_chat_attachment
    theirs = _measured(chat["home"] / "Documents" / "VAF_Projects" / "ffff0000" / "red654321"
                       / "attachments" / "budget.xlsx")
    before = theirs.read_bytes()
    assert not is_chat_attachment(theirs, user_scope_id=TENANT)
    assert is_chat_attachment(theirs, user_scope_id=OTHER)
    assert chat_attachment_workspace(theirs, SESSION, user_scope_id=TENANT) is None
    assert _refused(path=str(theirs), operations=_EDITS, session_id=SESSION,
                    base_revision=_rev(theirs)).status_code == 403
    assert _refused(path=str(chat["attachment"]), operations=_EDITS, session_id="red654321",
                    base_revision=_rev(chat["attachment"])).status_code == 403
    assert theirs.read_bytes() == before and chat["chips"] == []


def test_an_upload_spelled_in_another_case_is_still_an_attachment(chat, monkeypatch):
    """``ATTACHMENTS/x.xlsx`` counts as an upload on both kinds of volume, the safe direction
    (a copy instead of a write). The test asks the volume: on a case-insensitive one
    (macOS's default, or the CASELESS TEMP run of ``scripts/hostile_env.py``) the spelling
    names the fixture's own upload, which is checked as that same file and never written,
    and so does the whole path spelled otherwise above the chat (``realpath`` keeps the
    typed spelling there, so only the folders themselves can tell); on a case-sensitive
    one it is a folder of its own, made here. MUTATION: compare the folder name without
    ``casefold()`` in ``is_chat_attachment`` - red on both; compare as paths only in
    ``_relative_in`` (no ``samefile``) - red on a case-insensitive one."""
    from vaf.core.session import is_chat_attachment
    upper = chat["workspace"] / "ATTACHMENTS" / "budget.xlsx"
    before = chat["attachment"].read_bytes()
    if upper.parent.exists():
        assert os.path.samefile(upper, chat["attachment"])
        below = chat["attachment"].relative_to(chat["home"] / "Documents" / "VAF_Projects")
        respelled = chat["home"] / "DOCUMENTS" / "vaf_projects" / below
        assert os.path.samefile(respelled, chat["attachment"])
        assert is_chat_attachment(respelled, user_scope_id=TENANT)
    else:
        upper.parent.mkdir()
        upper.write_bytes(b"x")
    assert is_chat_attachment(upper, user_scope_id=TENANT)
    assert chat["attachment"].read_bytes() == before
    assert not is_chat_attachment(chat["workspace"] / "budget.xlsx", user_scope_id=TENANT)
    nested = chat["workspace"] / "project" / "attachments" / "x.xlsx"
    assert not is_chat_attachment(nested, user_scope_id=TENANT)


def test_the_tool_without_a_chat_id_still_never_writes_an_attachment(chat, monkeypatch):
    """A workflow step (declared identity), a sub-agent or an automation calls the tool with
    no session_id while VAF_SESSION_ID names the chat, so the workspace still resolves to
    it. The attachment is never written there either: the edit is the chat's copy.
    MUTATION: decide "own" by the chat id again (chat_attachment_workspace(...) is None) -
    red."""
    from vaf.tools.spreadsheet import EditSpreadsheetTool
    monkeypatch.setenv("VAF_SESSION_ID", SESSION)
    before = chat["attachment"].read_bytes()
    out = EditSpreadsheetTool().run(path=str(chat["attachment"]), operations=_EDITS,
                                    session_id=None, user_scope_id=TENANT, user_role="user")
    assert chat["attachment"].read_bytes() == before, out[:200]
    assert out.startswith("Saved budget (bearbeitet).xlsx, a copy"), out[:200]
    assert chat["copy"].is_file()


def test_a_legacy_flat_chat_folder_is_an_attachment_folder_too(chat):
    """A chat from before the per-account folders keeps its uploads in
    VAF_Projects/<chat>/attachments; a scoped caller who may write there (an admin) never
    writes such an upload in place. MUTATION: check only the account's own root - red."""
    from vaf.core.session import is_chat_attachment
    flat = chat["home"] / "Documents" / "VAF_Projects" / "legacy-chat" / "attachments" / "x.xlsx"
    assert is_chat_attachment(flat, user_scope_id=TENANT)
    assert is_chat_attachment(flat, user_scope_id=None)
    other = chat["home"] / "Documents" / "VAF_Projects" / "ffff0000" / "red654321" / "attachments" / "x.xlsx"
    assert not is_chat_attachment(other, user_scope_id=TENANT)


def test_one_copy_naming_expression():
    """The copy's name is written once in vaf/: `workspace_copy_path`. MUTATION: keep the
    tool's inline expression, or write a second `(bearbeitet)` literal - red."""
    import ast
    hits, literals = [], []
    for path in (ROOT / "vaf").rglob("*.py"):
        text = path.read_bytes().decode("utf-8")
        hits += [path.name] * text.count("edit_copy_path(Path(")
        tree = ast.parse(text)
        docs = {id(node.body[0].value) for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef))
                and node.body and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)}
        literals += [path.name for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str)
                     and "(bearbeitet)" in node.value and id(node) not in docs]
    assert hits == ["file_revision.py"]
    assert literals == ["file_revision.py"], literals


def test_tool_uses_the_shared_rule():
    src = (ROOT / "vaf/tools/spreadsheet.py").read_text(encoding="utf-8")
    assert "not is_chat_attachment(real, user_scope_id=scope)" in src
    assert "workspace_copy_path(real, real_workspace)" in src
    assert '"attachments"' not in src
    server = (ROOT / "vaf/harness/web_server.py").read_text(encoding="utf-8")
    route = server[server.index('@router.post("/api/file/save-xlsx")'):
                   server.index('@router.post("/api/file/save-pptx")')]
    assert "chat_attachment_workspace(target, session_id, user_scope_id=scope)" in route
    assert "workspace_copy_path(target, workspace)" in route


def test_an_attachment_is_not_copied_into_a_linked_chat_folder(chat, tmp_path):
    """The attachment of one chat, saved from another whose folder is a link: the grid editor says
    so and nothing is written there. MUTATION, one each - red: None instead of the refusal in
    `chat_attachment_workspace`; no answer for it in the route."""
    from vaf.core.path_jail import PathEscape
    from vaf.core.session import chat_attachment_workspace
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    moved = chat["workspace"].with_name("first")
    chat["workspace"].rename(moved)
    try:
        chat["workspace"].symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    attachment = moved / "attachments" / "budget.xlsx"
    before = attachment.read_bytes()
    with pytest.raises(PathEscape):
        chat_attachment_workspace(attachment, SESSION, user_scope_id=TENANT)
    refusal = _refused(path=str(attachment), operations=_EDITS, session_id=SESSION,
                       base_revision=_rev(attachment))
    assert refusal.status_code == 409 and "is a link" in str(refusal.detail)
    assert attachment.read_bytes() == before and not list(elsewhere.iterdir())
    assert chat["chips"] == []
