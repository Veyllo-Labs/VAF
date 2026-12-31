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
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import vaf.harness.web_server as ws
from vaf.core import path_jail
from vaf.core.a2a.room import Room
from vaf.core.session import folder_where_it_lies, get_session_workspace_dir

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
CHAT = {"sessionId": "chat1"}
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


# ── a link that was there from the start ────────────────────────────────────

def _request_as(role) -> Request:
    req = _request()
    req.state.user["role"] = role
    return req


WRITES = {
    "upload": lambda r: ws.upload_session_workspace_file(ws.WorkspaceUploadRequest(
        **CHAT, filename="f.txt", content_base64="eA=="), r),
    "mkdir": lambda r: ws.create_session_workspace_folder(
        ws.WorkspaceMkdirRequest(**CHAT, name="new"), r),
    "delete": lambda r: ws.delete_session_workspace_entry(
        ws.WorkspaceDeleteRequest(**CHAT, name="f.txt"), r),
    "rename": lambda r: ws.rename_my_workspace(
        ws.WorkspaceLabelRequest(**CHAT, label="new"), r),
    "delete a workspace": lambda r: ws.delete_my_workspace(
        ws.WorkspaceFolderDeleteRequest(**CHAT), r),
}


@pytest.fixture(params=[True, False], ids=["handles", "by path"])
def chat(request, tmp_path, monkeypatch):
    """``make(home, at, to)``: the folder the chat records, with a link ``at`` "chat" or
    "account" leading "inside" the account's tree or "outside", and the folder it leads to."""
    if request.param and not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    monkeypatch.setattr(path_jail, "_DIR_FD", request.param)

    def make(home="home", at=None, to=None):
        real = (tmp_path / "home").resolve()
        real.mkdir(exist_ok=True)
        try:
            if home != "home":
                (tmp_path / home).symlink_to(real, target_is_directory=True)
            for var in ("HOME", "USERPROFILE"):
                monkeypatch.setenv(var, str(tmp_path / home))
            account = tmp_path / home / "Documents" / "VAF_Projects" / "ab12cd34"
            folder = account / "chat1"
            target = folder
            if at:
                base = tmp_path / "outside" if to == "outside" else account
                target = base / "kept"
                target.mkdir(parents=True)
                account.mkdir(parents=True, exist_ok=True)
                link = folder
                if at == "account":
                    target = target / "chat1"
                    account.rmdir()
                    link = account
                link.symlink_to(base / "kept", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("no links on this host")
        target.mkdir(parents=True, exist_ok=True)
        (target / "f.txt").write_text(MINE)
        record = SimpleNamespace(id="chat1", name="chat", project_path=str(folder),
                                 runtime_state={}, metadata={"user_scope_id": ALICE})
        (tmp_path / "chat1.json").write_text("{}")
        monkeypatch.setattr(ws, "session_mgr", SimpleNamespace(
            storage_dir=tmp_path, load=lambda _sid: record, list=lambda **_kw: []))
        monkeypatch.setattr("vaf.core.session.get_session_workspace_dir",
                            lambda *_a, **_k: folder if folder.is_dir() else None)
        return folder, target
    return make


@pytest.mark.parametrize("route", WRITES)
@pytest.mark.parametrize("role, at, to", [("user", "chat", "inside"), ("admin", "chat", "outside"),
                                          ("admin", "account", "outside")])
def test_nothing_is_written_behind_a_link_in_the_folders_place(chat, route, role, at, to):
    """MUTATION, one each - red: no `_written_where_it_lies` in the resolver, or in
    `_own_workspace_path`; ``write=True`` left out at any of the five routes."""
    folder, target = chat(at=at, to=to)
    before = _tree(target)
    said = _answer(WRITES[route](_request_as(role)))
    # The rename and the delete of a workspace refuse a linked entry of the root themselves.
    own = {"rename": "500", "delete a workspace": "400"}.get(route) if at == "chat" else None
    assert said.startswith(own or "409"), said
    assert _tree(target) == before and (folder / "f.txt").read_text() == MINE


@pytest.mark.parametrize("route", ["upload", "mkdir", "window"])
@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize("at", ["chat", "account"])
def test_no_missing_folder_is_made_behind_a_link(chat, tmp_path, monkeypatch, route, role, at):
    """The chat has no folder yet, and a link stands in its place or in the account's.
    MUTATION, one each - red: `target.mkdir` in `get_session_workspace_dir`; no judgement
    before the folder is made in `_resolve_session_workspace` (404 for an administrator)."""
    folder, _target = chat()
    monkeypatch.setattr("vaf.core.session.get_session_workspace_dir", get_session_workspace_dir)
    monkeypatch.setattr("vaf.core.session.get_manager", lambda: ws.session_mgr)
    outside = tmp_path / "outside"
    outside.mkdir()
    (folder / "f.txt").unlink()
    folder.rmdir()
    if at == "account":
        folder.parent.rmdir()
    try:
        (folder if at == "chat" else folder.parent).symlink_to(
            outside / "missing" if at == "chat" else outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    if route == "window":
        said = _answer(ws.get_session_workspace(_request_as(role), sessionId="chat1", subpath=""))
        assert "'path': ''" in said
    else:
        said = _answer(WRITES[route](_request_as(role)))
        assert said == ("404 Session has no workspace" if role == "user" else
                        "409 This folder, or one above it, is a link. Replace the link with an "
                        "ordinary folder.")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("route", ["upload", "mkdir"])
@pytest.mark.parametrize("home", ["home", "linked home"])
def test_a_missing_folder_is_made_where_its_name_says(chat, monkeypatch, route, home):
    folder, _target = chat(home=home)
    monkeypatch.setattr("vaf.core.session.get_session_workspace_dir", get_session_workspace_dir)
    monkeypatch.setattr("vaf.core.session.get_manager", lambda: ws.session_mgr)
    (folder / "f.txt").unlink()
    folder.rmdir()
    assert "'ok': True" in _answer(WRITES[route](_request()))
    assert [p.name for p in folder.iterdir()] == ["f.txt" if route == "upload" else "new"]


@pytest.mark.parametrize("route", WRITES)
@pytest.mark.parametrize("home", ["home", "linked home", "two slashes"])
def test_a_home_behind_a_link_takes_writes(chat, monkeypatch, route, home):
    """MUTATION, one each - red: compare the name itself with the real path in
    `_written_where_it_lies`; screen the folder VAF built like a typed one."""
    folder, _target = chat(home="linked home" if home == "linked home" else "home")
    if home == "two slashes":
        if os.name == "nt":
            pytest.skip("a share of that name does not exist")
        for var in ("HOME", "USERPROFILE"):
            monkeypatch.setenv(var, "/" + str(folder.parents[3]))
        monkeypatch.setattr("vaf.core.session.get_session_workspace_dir",
                            lambda *_a, **_k: "/" + str(folder))
        ws.session_mgr.load("chat1").project_path = ""
    assert "'ok': True" in _answer(WRITES[route](_request()))
    if route == "upload":
        assert (folder / "f.txt").read_text() == "x"


@pytest.mark.parametrize("route", ["upload", "mkdir", "delete"])
@pytest.mark.parametrize("role", ["user", "admin"])
def test_a_home_that_resolves_to_a_share_takes_writes(chat, monkeypatch, route, role):
    """A drive letter mapped to a share: only the real path is spelled like one.
    MUTATION: judge the real path whatever its spelling - red."""
    if path_jail._DIR_FD:
        pytest.skip("the branch of a host with drive letters")
    if os.name == "nt":
        pytest.skip("only POSIX finds the same folder under a second leading slash")
    folder, _target = chat()
    home, real = str(folder.parents[3]), os.path.realpath

    def realpath(path, **kwargs):
        found = real(path, **kwargs)
        return "/" + found if found.startswith(home) else found
    monkeypatch.setattr(os.path, "realpath", realpath)
    # Python 3.10's pathlib keeps the realpath it found at import.
    monkeypatch.setattr(Path, "resolve",
                        lambda self, strict=False: Path(realpath(self, strict=strict)))
    assert "'ok': True" in _answer(WRITES[route](_request_as(role)))


def test_a_typed_share_is_no_workspace(chat, monkeypatch):
    """MUTATION: no screen of the recorded folder's name - red."""
    chat()
    monkeypatch.setattr("vaf.core.session.get_session_workspace_dir", lambda *_a, **_k: None)
    ws.session_mgr.load("chat1").project_path = "//server/share/x"
    asked = []
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, **k: asked.append(str(p)) or real(p, **k))
    _answer(ws.get_session_workspace(_request_as("admin"), sessionId="chat1", subpath=""))
    assert not [p for p in asked if p[:2] in ("//", r"\\")]


# ── the resolvers answer the real path ──────────────────────────────────────

@pytest.mark.parametrize("which", ["chat", "room", "seat"])
def test_each_resolver_answers_the_real_path(chat, tmp_path, monkeypatch, which):
    """MUTATION, one each - red: answer the folder as it is named in
    `_resolve_session_workspace`, `_resolve_room_workspace` or `_a2a_workspace_for_seat`."""
    from vaf.core import session
    folder, _target = chat(home="linked home")
    if which == "chat":
        got = ws._resolve_session_workspace("chat1", _request())
    else:
        folder = folder.with_name("room-1")
        folder.mkdir()
        room = Room.create(kind="round", owner_scope=ALICE, base=tmp_path / "rooms",
                           room_id="room-1")
        monkeypatch.setattr(Room, "open", staticmethod(lambda _id: room))
        monkeypatch.setattr(Room, "redeem_seat", lambda *_a: None)
        monkeypatch.setattr(session, "member_room_ids", lambda _scope: {"room-1"})
        got = (ws._resolve_room_workspace("room-1", _request()) if which == "room"
               else ws._a2a_workspace_for_seat("room-1", SEAT, _request())[1])
    assert str(got) == os.path.realpath(folder) != str(folder)


def test_the_answer_of_a_push_names_no_host_path(folders, monkeypatch):
    """The folder is replaced right after the write. MUTATION: resolve the folder again for the
    answer - red."""
    mine, other = folders
    before, real = _tree(other), ws.open_for_write

    class Closing:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self.f.__enter__()

        def __exit__(self, *exc):
            done = self.f.__exit__(*exc)
            _swap(mine, other)
            return done
    monkeypatch.setattr(ws, "open_for_write", lambda *a, **k: Closing(real(*a, **k)))
    assert "'path': 'new.txt'" in _answer(ROUTES["push"]())
    assert mine.is_symlink() and _tree(other) == before


def test_a_junction_is_deleted_as_a_link(folders, monkeypatch):
    """`islink` says no to a junction, its reparse tag tells it, simulated here on a link.
    MUTATION: ask `os.path.islink` in the route - red."""
    mine, _other = folders
    try:
        (mine / "again").symlink_to(mine / "sub", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    islink, lstat = os.path.islink, os.lstat
    monkeypatch.setattr(os.path, "islink", lambda p: islink(p) and Path(p).name != "again")
    monkeypatch.setattr(path_jail.os, "lstat", lambda p, **k: SimpleNamespace(
        st_mode=0o40755, st_reparse_tag=path_jail._JUNCTION_TAG)
        if Path(os.fspath(p)).name == "again" else lstat(p, **k))
    said = _answer(ws.delete_session_workspace_entry(
        ws.WorkspaceDeleteRequest(**SESSION, name="again"), _request()))
    monkeypatch.undo()
    assert "'ok': True" in said, said
    assert not (mine / "again").is_symlink() and (mine / "sub" / "g.txt").is_file()
