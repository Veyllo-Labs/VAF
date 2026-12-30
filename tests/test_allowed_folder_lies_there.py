# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An allowed folder below VAF_Projects counts only where it really lies.

`vaf.core.session.folder_where_it_lies` is the one rule. The file jail asks it for every allowed
and every shared root, a room for its shared folder, and the lanes that start at an account's own
root ask the jail for that root. A Documents or home folder reached through a link stays usable,
and an administrator is not confined.
"""
import asyncio
import os
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import vaf.tools.filesystem as fs
from vaf.core.session import folder_where_it_lies, get_user_projects_root

ALICE = "ab12cd34-0000-0000-0000-000000000000"
BOB = "ffff0000-0000-0000-0000-000000000000"
MODES = ("read", "write")


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    projects = home / "Documents" / "VAF_Projects"
    for folder in ("ab12cd34/chat1", "ab12cd34/room-1", "ffff0000/chat2"):
        (projects / folder).mkdir(parents=True)
    (projects / "ab12cd34" / "chat1" / "own.txt").write_text("alice's words")
    (projects / "ab12cd34" / "room-1" / "shared.txt").write_text("the room's words")
    (projects / "ffff0000" / "chat2" / "other.txt").write_text("bob's words")
    (home / "private").mkdir()
    (home / "private" / "diary.txt").write_text("the owner's words")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [])
    return home


def _link(link: Path, target: Path) -> None:
    """``link`` in the place of the folder of that name."""
    if link.is_dir():
        link.rename(link.with_name(link.name + "-before"))
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")


def _projects(home: Path) -> Path:
    return home / "Documents" / "VAF_Projects"


def _allows(path, scope=ALICE, mode="read", role=None) -> bool:
    return fs.jail_allows(str(path), user_scope_id=scope, user_role=role, mode=mode)


@pytest.mark.parametrize("mode", MODES)
def test_the_own_tree_and_a_rooms_folder_stay_usable(home, mode, monkeypatch):
    room = _projects(home) / "ab12cd34" / "room-1"
    assert _allows(_projects(home) / "ab12cd34" / "chat1" / "own.txt", mode=mode)
    assert _allows(_projects(home) / "ab12cd34" / "chat1" / "new.txt", mode=mode)
    assert not _allows(room / "shared.txt", BOB, mode)
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [room] if scope == BOB else [])
    assert _allows(room / "shared.txt", BOB, mode), "a member reaches the room in its opener's tree"
    assert not _allows(room.parent / "chat1" / "own.txt", BOB, mode)


@pytest.mark.parametrize("mode", MODES)
def test_an_accounts_folder_counts_only_where_it_lies(home, mode):
    """MUTATION: use the resolved root."""
    own = _projects(home) / "ab12cd34"
    _link(own, home / "private")
    assert not _allows(own / "diary.txt", mode=mode)
    assert not _allows(home / "private" / "diary.txt", mode=mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("target", ["Documents/VAF_Projects/ffff0000/chat2", "private"])
def test_a_rooms_folder_counts_only_where_it_lies(home, mode, target, monkeypatch):
    """Named as an allowed and as a shared root. MUTATION: use the resolved root, in either."""
    room = _projects(home) / "ab12cd34" / "room-1"
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [room])
    _link(room, home / target)
    name = next((home / target).iterdir()).name
    assert not _allows(room / name, mode=mode)
    assert not _allows(home / target / name, mode=mode)


def test_the_shared_roots_are_judged_on_their_own(home):
    """The cross-account clause asks the same rule as the allow-list under it.
    MUTATION: the resolved root in the ``shared_roots`` line only."""
    room = _projects(home) / "ab12cd34" / "room-1"
    chat = _projects(home) / "ffff0000" / "chat2"
    _link(room, chat)
    info = {"is_admin": False, "uid8": "ab12cd34", "allowed_roots": [chat], "shared_roots": [room]}
    assert not fs._jail_info_allows(info, str(chat / "other.txt"))
    assert fs._jail_info_allows({**info, "shared_roots": [chat]}, str(chat / "other.txt"))


def test_the_tools_and_a_turn_confined_to_a_room_follow_the_rule(home, monkeypatch):
    room = _projects(home) / "ab12cd34" / "room-1"
    chat = _projects(home) / "ffff0000" / "chat2"
    who = {"user_scope_id": ALICE, "user_role": "user"}
    assert "the room's words" in str(fs.ReadFileTool().run(path=str(room / "shared.txt"), **who))
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [room])
    _link(room, chat)
    for path in (room / "other.txt", chat / "other.txt"):
        assert "bob's words" not in str(fs.ReadFileTool().run(path=str(path), **who))
        with fs.narrowed_jail([room]):
            assert not fs._librarian_jail_ok(str(path))
    fs.WriteFileTool().run(path=str(room / "new.txt"), content="x", **who)
    assert sorted(p.name for p in chat.iterdir()) == ["other.txt"]


@pytest.mark.parametrize("level", ["home", "Documents", "Documents/VAF_Projects"])
def test_a_home_or_documents_folder_behind_a_link_stays_usable(home, tmp_path, level, monkeypatch):
    """A moved Documents folder, a home under /var on macOS. MUTATION: compare with the
    unresolved VAF_Projects; know VAF_Projects by one of its two spellings only."""
    folder = home if level == "home" else home / level
    real = tmp_path / "elsewhere"
    folder.rename(real)
    _link(folder, real)
    room = _projects(home) / "ab12cd34" / "room-1"
    real_own = _projects(home).resolve() / "ab12cd34"
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [room] if scope == BOB else [])
    for mode in MODES:
        for spelled in (_projects(home), _projects(home).resolve()):
            assert _allows(spelled / "ab12cd34" / "chat1" / "own.txt", mode=mode)
            assert _allows(spelled / "ab12cd34" / "room-1" / "shared.txt", BOB, mode)
            assert not _allows(spelled / "ffff0000" / "chat2" / "other.txt", mode=mode)
    _link(_projects(home) / "ab12cd34" / "chat1", tmp_path)
    for spelled in (_projects(home), _projects(home).resolve()):
        assert folder_where_it_lies(spelled / "ab12cd34") == real_own
        assert folder_where_it_lies(spelled / "ab12cd34" / "chat1") is None


def test_an_administrator_is_not_confined(home):
    own = _projects(home) / "ab12cd34"
    _link(own, home / "private")
    for mode in MODES:
        assert _allows(own / "diary.txt", mode=mode, role="admin")
        assert _allows(_projects(home) / "ffff0000" / "chat2" / "other.txt", mode=mode, role="admin")


def test_a_folder_outside_vaf_projects_is_taken_as_it_resolves(home):
    """A skill's folder may be a link: it is not an account's to replace."""
    skill = home / "skill"
    _link(skill, home / "private")
    assert folder_where_it_lies(skill) == (home / "private").resolve()
    info = {"is_admin": False, "uid8": "ab12cd34", "allowed_roots": [skill]}
    assert fs._jail_info_allows(info, str(skill / "diary.txt"))


def test_a_folder_not_made_yet_has_an_answer(home):
    new = _projects(home) / "ab12cd34" / "new"
    assert folder_where_it_lies(new) == _projects(home).resolve() / "ab12cd34" / "new"


def test_a_room_has_no_folder_where_its_name_leads_elsewhere(home, tmp_path):
    """What the browser, a remote seat and a prompt are handed. MUTATION: no question in
    `Room.workspace_dir`."""
    from vaf.core.a2a.room import Room
    room = Room.create(kind="round", owner_scope=ALICE, base=tmp_path / "rooms", room_id="room-1")
    folder = _projects(home) / "ab12cd34" / "room-1"
    assert room.workspace_dir() == folder
    _link(folder, _projects(home) / "ffff0000" / "chat2")
    assert room.workspace_dir() is None
    assert room.workspace_dir(create=True) is None


def test_the_page_renderer_starts_at_the_own_folder_only(home):
    from vaf.core.browser_render import _file_target_relpath
    own = _projects(home) / "ab12cd34"
    assert _file_target_relpath(str(own / "chat1" / "own.txt"), ALICE) == "chat1/own.txt"
    _link(own, home / "private")
    assert _file_target_relpath(str(home / "private" / "diary.txt"), ALICE) is None


def _request(scope=ALICE, role="user") -> Request:
    req = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    req.state.user = {"user_id": "1", "username": "alice", "role": role, "user_scope_id": scope}
    return req


@pytest.fixture
def web(home, monkeypatch):
    import vaf.harness.web_server as ws

    class NoSessions:
        def load(self, _sid):
            raise FileNotFoundError

        def list(self, **_kw):
            return []
    monkeypatch.setattr(ws, "session_mgr", NoSessions())
    monkeypatch.setattr(ws, "_resolve_room_workspace", lambda *a, **k: "")
    return ws


def _calls(ws, request, chat):
    """What each route of the workspace explorer answers for ``chat``."""
    def answer(call):
        try:
            return asyncio.run(call)
        except HTTPException as e:
            return e.status_code
    found = answer(ws.search_my_workspaces(request, q="words"))["results"]
    listed = answer(ws.list_my_workspaces(request))["workspaces"]
    window = answer(ws.get_session_workspace(request, sessionId=chat, subpath=""))
    renamed = answer(ws.rename_my_workspace(ws.WorkspaceLabelRequest(sessionId=chat, label="L"), request))
    deleted = answer(ws.delete_my_workspace(ws.WorkspaceFolderDeleteRequest(sessionId=chat), request))
    return {"found": sorted(found), "listed": sorted(w["sessionId"] for w in listed),
            "files": [f["name"] for f in window["files"]], "renamed": renamed, "deleted": deleted}


def test_the_explorer_shows_the_own_folder(web, home):
    got = _calls(web, _request(), "chat1")
    assert got["found"] == ["chat1", "room-1"] and got["listed"] == ["chat1", "room-1"]
    assert got["files"] == ["own.txt"]
    assert got["renamed"]["ok"] and got["deleted"]["ok"]
    assert not (_projects(home) / "ab12cd34" / "chat1").exists()


def test_the_explorer_has_nothing_where_the_own_folder_leads_elsewhere(web, home):
    """MUTATION: no question in `_own_workspace_path`."""
    other = _projects(home) / "ffff0000"
    _link(_projects(home) / "ab12cd34", other)
    got = _calls(web, _request(), "chat2")
    assert got == {"found": [], "listed": [], "files": [], "renamed": 404, "deleted": 404}
    assert [p.name for p in (other / "chat2").iterdir()] == ["other.txt"]


def test_the_workspace_window_opens_no_chat_folder_that_leads_elsewhere(web, home):
    _link(_projects(home) / "ab12cd34" / "chat9", _projects(home) / "ffff0000" / "chat2")
    got = asyncio.run(web.get_session_workspace(_request(), sessionId="chat9", subpath=""))
    assert got["files"] == []


def test_the_explorer_of_an_administrator_follows_the_link(web, home):
    _link(_projects(home) / "ab12cd34", _projects(home) / "ffff0000")
    got = asyncio.run(web.list_my_workspaces(_request(role="admin")))
    assert [w["sessionId"] for w in got["workspaces"]] == ["chat2"]


def test_a_workflows_cleanup_stays_in_the_own_folder(home):
    from vaf.workflows.engine import remove_temp_intermediates
    own = _projects(home) / "ab12cd34"
    (own / "chat1" / "step.py").write_text("x")
    assert remove_temp_intermediates(str(own / "chat1"), user_scope_id=ALICE) == 1
    foreign = home / "private" / "project"
    foreign.mkdir()
    (foreign / "step.py").write_text("x")
    _link(own, home / "private")
    for path in (foreign, own / "project"):
        assert remove_temp_intermediates(str(path), user_scope_id=ALICE) == 0
    assert (foreign / "step.py").exists()
