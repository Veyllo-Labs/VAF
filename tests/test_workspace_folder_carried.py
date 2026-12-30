# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The workspace and room routes work in the folder they judged.

The folder's real path is taken once and carried: every lookup, walk, open and delete compares
with that text (`_in_workspace`, `_workspace_walk`, `remove_below`). Here another folder stands in
its place from one fixed moment on, right after the judgement or right after the lookup below it,
so nothing depends on timing."""
import asyncio
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import vaf.harness.web_server as ws
from vaf.core import path_jail
from vaf.core.a2a.room import Room
from vaf.core.session import folder_where_it_lies

ALICE = "ab12cd34-0000-0000-0000-000000000000"
MINE, OTHER = "OWNWORDS", "OTHERWORDS"


def _request() -> Request:
    req = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    req.state.user = {"user_id": "1", "username": "alice", "role": "user", "user_scope_id": ALICE}
    return req


@pytest.fixture(params=[True, False], ids=["handles", "by path"])
def folders(request, tmp_path, monkeypatch):
    """(the folder of the chat and room, another account's with the same names in it)."""
    if request.param and not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    monkeypatch.setattr(path_jail, "_DIR_FD", request.param)
    home = (tmp_path / "home").resolve()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    projects = home / "Documents" / "VAF_Projects"
    mine, other = projects / "ab12cd34" / "room-1", projects / "cafe1234" / "room-1"
    for folder, words in ((mine, MINE), (other, OTHER)):
        (folder / "sub").mkdir(parents=True)
        for name in ("f.txt", f"{words}.txt", "sub/g.txt", f"sub/{words}.txt"):
            (folder / name).write_text(words)
        (folder / ".vaf_workspace.json").write_text(json.dumps({"label": words}))
    (other.parent / OTHER).mkdir()
    room = Room.create(kind="round", owner_scope=ALICE, base=tmp_path / "rooms", room_id="room-1")

    class NoSessions:
        def load(self, _sid):
            raise FileNotFoundError

        def list(self, **_kw):
            return []
    monkeypatch.setattr(ws, "session_mgr", NoSessions())
    monkeypatch.setattr(ws, "_resolve_room_workspace", lambda *_a, **_k: str(
        folder_where_it_lies(room.workspace_dir()) or ""))
    monkeypatch.setattr(Room, "open", staticmethod(lambda _id: room))
    monkeypatch.setattr(Room, "redeem_seat", lambda *_a: None)
    return mine, other


def _swap(folder: Path, other: Path) -> None:
    if folder.is_symlink():
        return
    folder.rename(folder.with_name(folder.name + "-kept"))
    try:
        folder.symlink_to(other, target_is_directory=other.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")


def _answer(call) -> str:
    try:
        got = asyncio.run(call)
        return repr(getattr(got, "body", got))
    except HTTPException as e:
        return f"{e.status_code} {e.detail}"


SEAT = Room.SEAT_PREFIX + "x"
SESSION = {"sessionId": "room-1"}
ROUTES = {
    "fetch": lambda: ws.a2a_workspace_fetch("room-1", _request(), seat=SEAT, path="f.txt"),
    "list": lambda: ws.a2a_workspace_list("room-1", _request(), seat=SEAT),
    "push": lambda: ws.a2a_workspace_push("room-1", _Body(), seat=SEAT, path="new.txt"),
    "window": lambda: ws.get_session_workspace(_request(), sessionId="room-1", subpath=""),
    "window below": lambda: ws.get_session_workspace(_request(), sessionId="room-1", subpath="sub"),
    "upload": lambda: ws.upload_session_workspace_file(ws.WorkspaceUploadRequest(
        **SESSION, filename="new.txt", content_base64="eA=="), _request()),
    "mkdir": lambda: ws.create_session_workspace_folder(
        ws.WorkspaceMkdirRequest(**SESSION, name="new"), _request()),
    "delete a file": lambda: ws.delete_session_workspace_entry(
        ws.WorkspaceDeleteRequest(**SESSION, name="f.txt"), _request()),
    "delete a folder": lambda: ws.delete_session_workspace_entry(
        ws.WorkspaceDeleteRequest(**SESSION, name="sub"), _request()),
}
EXPLORER = {
    "explorer": lambda: ws.list_my_workspaces(_request()),
    "search": lambda: ws.search_my_workspaces(_request(), q="words"),
    "rename": lambda: ws.rename_my_workspace(
        ws.WorkspaceLabelRequest(sessionId="room-1", label="new"), _request()),
    "delete a workspace": lambda: ws.delete_my_workspace(
        ws.WorkspaceFolderDeleteRequest(sessionId="room-1"), _request()),
}


def _Body():
    async def receive():
        return {"type": "http.request", "body": b"x", "more_body": False}
    req = _request()
    return Request({**req.scope, "client": ("127.0.0.1", 1)}, receive)


def _tree(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.is_file() and p.read_text()
            for p in folder.rglob("*")}


def _after(monkeypatch, name, act):
    """``ws.<name>`` with ``act`` right after it answered."""
    real = getattr(ws, name)

    def then_act(*args, **kwargs):
        answer = real(*args, **kwargs)
        act()
        return answer
    monkeypatch.setattr(ws, name, then_act)


@pytest.mark.parametrize("route", [*ROUTES, *EXPLORER])
def test_the_own_folder_answers(folders, route):
    mine, other = folders
    before = _tree(other)
    said = _answer({**ROUTES, **EXPLORER}[route]())
    assert not said[:3].isdigit(), said
    if route not in ("push", "upload", "mkdir", "rename") and "delete" not in route:
        assert MINE in said
    now = _tree(mine) if mine.exists() else {}
    assert ("f.txt" in now) == (route not in ("delete a file", "delete a workspace"))
    assert ("sub" in now) == (route not in ("delete a folder", "delete a workspace"))
    assert ("new.txt" in now or "new" in now) == (route in ("push", "upload", "mkdir"))
    assert _tree(other) == before


JUDGED = {route: "_a2a_workspace_for_seat" if route in ("fetch", "list", "push")
          else "_resolve_session_workspace" for route in ROUTES}


@pytest.mark.parametrize("route, moment", [
    *JUDGED.items(), *((route, "_in_workspace") for route in ROUTES if route != "list")])
def test_a_folder_replaced_after_the_judgement_is_not_used(folders, monkeypatch, route, moment):
    """MUTATION, one each - red: leave out the comparison in `_in_workspace`; resolve ``root`` in
    `_workspace_walk`; read by path in the fetch; `shutil.rmtree`, `os.remove` or `os.mkdir` by
    path in the delete and the new folder."""
    mine, other = folders
    before = _tree(other)
    lookups = iter([lambda: None] if "delete" in route and moment == "_in_workspace" else [])
    _after(monkeypatch, moment, lambda: next(lookups, lambda: _swap(mine, other))())
    said = _answer(ROUTES[route]())
    assert mine.is_symlink() and OTHER not in said, said
    assert _tree(other) == before


@pytest.mark.parametrize("level", ["the folder", "the account's"])
@pytest.mark.parametrize("route, moment", [
    *((route, "_own_workspace_path") for route in EXPLORER),
    ("explorer", "_workspace_entries"), ("search", "_workspace_entries")])
def test_the_explorer_keeps_to_the_folder_it_judged(folders, monkeypatch, route, moment, level):
    """MUTATION, one each - red: `root.iterdir()` in the list; `os.walk` by name in the search;
    `shutil.rmtree` in the delete; the label read by path in `read_workspace_label`."""
    mine, other = folders
    before = _tree(other)
    pair = folders if level == "the folder" else (mine.parent, other.parent)
    _after(monkeypatch, moment, lambda: _swap(*pair))
    said = _answer(EXPLORER[route]())
    assert pair[0].is_symlink() and OTHER not in said, said
    assert _tree(other) == before


def test_the_list_refuses_cleanly(folders, monkeypatch):
    """MUTATION: let the walk's `PathEscape` through - red."""
    mine, other = folders
    _after(monkeypatch, "_a2a_workspace_for_seat", lambda: _swap(mine, other))
    assert _answer(ROUTES["list"]()) == "404 this room has no workspace"


def test_a_deleted_link_goes_and_what_it_leads_to_stays(folders):
    """MUTATION: delete the resolved path - red."""
    mine, _other = folders
    try:
        (mine / "again.txt").symlink_to(mine / "f.txt")
        (mine / "again").symlink_to(mine / "sub", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    for name in ("again.txt", "again"):
        said = _answer(ws.delete_session_workspace_entry(
            ws.WorkspaceDeleteRequest(**SESSION, name=name), _request()))
        assert "'ok': True" in said and not (mine / name).is_symlink()
    assert (mine / "f.txt").is_file() and (mine / "sub" / "g.txt").is_file()
