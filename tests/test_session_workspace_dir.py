# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Tests for the shared per-chat workspace resolver.

Every file-creating sub-agent (documents, research, coder projects) routes its
output through this resolver so all artifacts of a chat land in the chat's own
folder (VAF_Projects/<uid[:8]>/<session_id>/) and show up in the WebUI
workspace browser.
"""
import json
import shutil
from pathlib import Path

import pytest

from vaf.core import path_jail
from vaf.core.platform import Platform
from vaf.core.session import (
    SessionManager,
    get_session_workspace_dir,
    resolve_agent_output_dir,
)


@pytest.fixture
def session(monkeypatch):
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    mgr = SessionManager()
    sess = mgr.new(name="ws-resolver-test", user_scope_id="cafe1234-0000-0000-0000-000000000000")
    mgr.save(sess, sync_state=False)
    chat_dir = Platform.documents_dir() / "VAF_Projects" / "cafe1234" / sess.id
    yield sess, chat_dir
    if chat_dir.exists():
        shutil.rmtree(chat_dir)


def test_resolver_returns_none_without_session(monkeypatch):
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: None)
    assert get_session_workspace_dir() is None


def test_resolver_without_create_requires_existing_dir(session):
    sess, chat_dir = session
    assert get_session_workspace_dir(sess.id) is None  # not created yet
    chat_dir.mkdir(parents=True)
    assert get_session_workspace_dir(sess.id) == chat_dir


def test_resolver_create_builds_user_scoped_chat_dir(session):
    sess, chat_dir = session
    result = get_session_workspace_dir(sess.id, create=True)
    assert result == chat_dir
    assert chat_dir.is_dir()


def test_resolver_uses_env_session_id(session, monkeypatch):
    sess, chat_dir = session
    chat_dir.mkdir(parents=True)
    monkeypatch.setenv("VAF_SESSION_ID", sess.id)
    assert get_session_workspace_dir() == chat_dir


def test_agent_output_dir_prefers_workspace(session, monkeypatch):
    sess, chat_dir = session
    monkeypatch.setenv("VAF_SESSION_ID", sess.id)
    default = Path("/tmp/vaf_legacy_docs_test")
    out = resolve_agent_output_dir(default)
    assert out == chat_dir
    assert chat_dir.is_dir()


def test_agent_output_dir_falls_back_to_default(monkeypatch, tmp_path):
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: None)
    default = tmp_path / "VAF_Documents"
    out = resolve_agent_output_dir(default)
    assert out == default
    assert default.is_dir()


# ── a chat whose folder does not exist yet is still told its own folder ───────
# A chat on a lane that opens no workspace chip (CLI, messenger, app, a bare /ws
# client) has no folder until its first saved file. Its prompt used to say
# "VAF_Projects/<this-chat>/", and the model listed VAF_Projects and opened the
# newest folder, the user's previous chat.

@pytest.fixture
def documents(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: docs))
    return docs / "VAF_Projects"


@pytest.fixture
def fresh_chat(documents, session):
    """`documents` first, so the session fixture's chat_dir lands under tmp."""
    sess, chat_dir = session
    assert chat_dir == documents / "cafe1234" / sess.id
    return sess, chat_dir


@pytest.fixture(params=[True, False], ids=["handles", "by path"])
def handles(request, monkeypatch):
    if request.param and not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    monkeypatch.setattr(path_jail, "_DIR_FD", request.param)


def _link(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=not target.is_file())
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")


@pytest.mark.parametrize("where", ["account", "chat"])
def test_no_chat_folder_is_made_behind_a_link(handles, fresh_chat, tmp_path, where):
    """MUTATION: `target.mkdir` in `get_session_workspace_dir` - red for the account's folder.
    MUTATION: no raise in `resolve_agent_output_dir` - red (the default folder appears)."""
    from vaf.core.path_jail import PathEscape
    sess, chat_dir = fresh_chat
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _link(*((chat_dir.parent, elsewhere) if where == "account"
            else (chat_dir, elsewhere / "missing")))
    assert get_session_workspace_dir(sess.id, create=True) is None
    default = tmp_path / "docs" / "VAF_Documents"
    with pytest.raises(PathEscape, match="Replace the link with an ordinary folder"):
        resolve_agent_output_dir(default, session_id=sess.id)
    assert not default.exists() and list(elsewhere.iterdir()) == []


def test_a_linked_projects_folder_takes_new_chats(handles, fresh_chat, documents, tmp_path):
    """MUTATION: judge VAF_Projects itself in `chat_folder_for_write` - red."""
    sess, chat_dir = fresh_chat
    disk = tmp_path / "disk"
    disk.mkdir()
    _link(documents, disk)
    assert get_session_workspace_dir(sess.id, create=True) == chat_dir
    assert (disk / "cafe1234" / sess.id).is_dir()
    assert resolve_agent_output_dir(tmp_path / "unused", session_id=sess.id) == chat_dir


def test_an_existing_folder_is_answered_by_its_name(fresh_chat, tmp_path):
    """MUTATION: judge an existing folder as well in `get_session_workspace_dir` - red."""
    sess, chat_dir = fresh_chat
    (tmp_path / "elsewhere" / sess.id).mkdir(parents=True)
    _link(chat_dir.parent, tmp_path / "elsewhere")
    assert get_session_workspace_dir(sess.id, create=True) == chat_dir


def test_a_chats_own_older_folder_comes_before_the_default(fresh_chat, documents, tmp_path):
    """MUTATION: no answer for an existing folder in `resolve_agent_output_dir` - red."""
    sess, chat_dir = fresh_chat
    older = documents / sess.id
    older.mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    _link(chat_dir.parent, tmp_path / "elsewhere")
    default = tmp_path / "docs" / "VAF_Documents"
    assert resolve_agent_output_dir(default, session_id=sess.id) == older
    assert not default.exists()


def _workspace_line(session_id):
    from vaf.core.system_prompt import SystemPromptManager
    text = SystemPromptManager(tools=[], agent_instance=None).build_prompt(
        username=None, session_id=session_id)
    lines = [ln for ln in text.splitlines()
             if "this chat's workspace (agent files & projects):" in ln]
    assert len(lines) == 1, lines
    return text, lines[0]


def test_planned_names_the_folder_create_would_make_without_making_it(fresh_chat):
    sess, chat_dir = fresh_chat
    planned = get_session_workspace_dir(sess.id, create=False, planned=True)
    assert planned == chat_dir
    assert not chat_dir.exists(), "planned must not create the folder"
    assert get_session_workspace_dir(sess.id) is None, "the default stays existing-only"
    assert get_session_workspace_dir(sess.id, create=True) == planned


def test_planned_returns_the_existing_folder_first(fresh_chat, documents):
    sess, chat_dir = fresh_chat
    # Only the legacy flat folder exists: a scoped chat whose folder name IS its id
    # keeps it, so planned must not jump to the per-account folder.
    assert sess.id.isalnum()
    legacy = documents / sess.id
    legacy.mkdir(parents=True)
    assert get_session_workspace_dir(sess.id) == legacy
    assert get_session_workspace_dir(sess.id, create=False, planned=True) == legacy
    # Once the per-account folder exists it wins, as without planned.
    chat_dir.mkdir(parents=True)
    assert get_session_workspace_dir(sess.id, create=False, planned=True) == chat_dir
    assert get_session_workspace_dir(sess.id) == chat_dir


def test_fresh_chat_prompt_names_its_own_folder(fresh_chat):
    sess, chat_dir = fresh_chat
    text, line = _workspace_line(sess.id)
    assert str(chat_dir) in line
    assert "<this-chat>" not in text
    assert not chat_dir.exists(), "building a prompt must not create the folder"


def test_workspace_line_is_stable_when_the_folder_appears(fresh_chat):
    sess, chat_dir = fresh_chat
    _, before = _workspace_line(sess.id)
    chat_dir.mkdir(parents=True)
    (chat_dir / "report.txt").write_bytes(b"x")
    _, after = _workspace_line(sess.id)
    assert before == after
    # True for a full folder too: the line is printed on every turn of every chat.
    assert "no files" not in after


def test_prompt_ignores_a_newer_sibling_chat_folder(fresh_chat, documents):
    import os
    import time
    sess, chat_dir = fresh_chat
    sibling = documents / "cafe1234" / "green123456"
    sibling.mkdir(parents=True)
    future = time.time() + 3600
    os.utime(sibling, (future, future))
    os.utime(sibling.parent, (future, future))
    text, line = _workspace_line(sess.id)
    assert str(chat_dir) in line
    assert "green123456" not in text
    assert ("The other folders under VAF_Projects belong to the user's other chats: "
            "use one only when the user names it or a tool's output gives its path.") in text


def test_promptless_session_keeps_the_placeholder(documents):
    text, line = _workspace_line(None)
    assert "VAF_Projects/<this-chat>/" in line
    assert line.rstrip().endswith("VAF_Projects/<this-chat>/")


def test_added_prompt_text_has_no_em_dash(fresh_chat):
    sess, _ = fresh_chat
    text, line = _workspace_line(sess.id)
    rule = next(ln for ln in text.splitlines() if ln.startswith("Never invent or shorten"))
    assert "\u2014" not in line and "\u2014" not in rule


# ── a chat with no record yet: the caller's scope, and only then ──────────────
# A messenger chat's session file is written at the end of its first turn. On that
# turn the resolver found no owner and the prompt named the flat VAF_Projects/<sid>,
# and from the second turn on VAF_Projects/<uid8>/<sid>: the line changed mid-chat.

UNSAVED = "telegram_123456"
OTHER_SCOPE = "beef5678-0000-0000-0000-000000000000"


def _workspace_line_for(session_id, user_scope_id):
    from vaf.core.system_prompt import SystemPromptManager
    text = SystemPromptManager(tools=[], agent_instance=None).build_prompt(
        username=None, user_scope_id=user_scope_id, session_id=session_id)
    lines = [ln for ln in text.splitlines()
             if "this chat's workspace (agent files & projects):" in ln]
    assert len(lines) == 1, lines
    return lines[0]


def test_unsaved_chat_uses_the_callers_scope_and_keeps_it_once_saved(documents, monkeypatch):
    from vaf.core.session import Session
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    scope = "cafe1234-0000-0000-0000-000000000000"
    own = documents / "cafe1234" / UNSAVED
    first = _workspace_line_for(UNSAVED, scope)
    assert str(own) in first
    assert str(documents / UNSAVED) not in first
    assert not own.exists() and not (documents / UNSAVED).exists()
    # The end of the first turn saves the chat with the caller's scope.
    chat = Session(id=UNSAVED, name="Telegram 123456")
    chat.metadata["user_scope_id"] = scope
    mgr = SessionManager()
    mgr.save(chat, sync_state=False)
    try:
        assert _workspace_line_for(UNSAVED, scope) == first
    finally:
        mgr.delete(UNSAVED)


def test_a_recorded_owner_wins_over_the_callers_scope(fresh_chat):
    sess, chat_dir = fresh_chat
    line = _workspace_line_for(sess.id, OTHER_SCOPE)
    assert str(chat_dir) in line
    assert "beef5678" not in line


def test_a_recorded_chat_without_owner_gets_no_callers_scope(documents, monkeypatch):
    from vaf.core.session import Session
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    mgr = SessionManager()
    mgr.save(Session(id=UNSAVED, name=UNSAVED), sync_state=False)
    try:
        assert get_session_workspace_dir(
            UNSAVED, create=False, planned=True, unsaved_scope_id=OTHER_SCOPE) == documents / UNSAVED
    finally:
        mgr.delete(UNSAVED)


def test_an_unreadable_record_gets_no_callers_scope(documents, monkeypatch):
    import vaf.core.session as session_mod

    class _Unreadable:
        def load(self, sid):
            raise ValueError("the record could not be decrypted")

    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.setattr(session_mod, "get_manager", lambda: _Unreadable())
    assert get_session_workspace_dir(
        UNSAVED, create=False, planned=True, unsaved_scope_id=OTHER_SCOPE) == documents / UNSAVED


# ── the first turn's write lands where the prompt points ─────────────────────
# The dispatcher injects write_file's `_session_workspace`. Resolved without the
# caller's scope on an unsaved chat, it made the flat VAF_Projects/<sid>, and the
# prompt's existing-folder-first lookup named that folder from the second turn on.

@pytest.fixture
def chat_agent(documents, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    from vaf.core.agent import Agent
    return Agent(register_signals=False, run_kind="chat",
                 config_overrides={"provider": "openai", "api_key_openai": "sk-test"})


def _injected_workspace(agent, session_id, scope):
    agent.current_session_id = session_id
    agent._current_user_scope_id = scope
    args = {"path": "notes.txt", "content": "x"}
    assert agent._chat_session_plumbing("write_file", args) is None
    return Path(args["_session_workspace"])


def test_first_turn_write_lands_in_the_folder_the_prompt_names(chat_agent, documents):
    from vaf.core.session import Session
    from vaf.tools.filesystem import WriteFileTool
    scope = "cafe1234-0000-0000-0000-000000000000"
    own = documents / "cafe1234" / UNSAVED
    before = _workspace_line_for(UNSAVED, scope)

    workspace = _injected_workspace(chat_agent, UNSAVED, scope)
    assert workspace == own
    out = WriteFileTool().run(path="notes.txt", content="x", _session_workspace=str(workspace),
                              user_scope_id=scope, user_role="user")
    assert (own / "notes.txt").is_file(), out
    assert not (documents / UNSAVED).exists(), "the flat folder was made"
    after_write = _workspace_line_for(UNSAVED, scope)

    chat = Session(id=UNSAVED, name="Telegram 123456")
    chat.metadata["user_scope_id"] = scope
    mgr = SessionManager()
    mgr.save(chat, sync_state=False)
    try:
        assert before == after_write == _workspace_line_for(UNSAVED, scope)
    finally:
        mgr.delete(UNSAVED)


def test_a_recorded_owner_wins_for_the_write_too(chat_agent, fresh_chat):
    sess, chat_dir = fresh_chat
    assert _injected_workspace(chat_agent, sess.id, OTHER_SCOPE) == chat_dir


# ── messenger and mail chats in the workspace window ──────────────────────────

ALICE, BOB = "cafe1234-0000-4000-8000-000000000000", "b0b01234-0000-4000-8000-000000000000"
LONG = "whatsapp_christopher.mueller_49170123456"


@pytest.fixture
def window(documents, tmp_path, monkeypatch):
    """The workspace routes as the page calls them, over this test's chats."""
    import asyncio

    import vaf.core.session as session_mod
    import vaf.harness.web_server as ws
    from fastapi import HTTPException
    from starlette.requests import Request
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(session_mod, "_manager", None)
    monkeypatch.setattr(ws, "session_mgr", session_mod.get_manager())

    def call(route, *args, scope=ALICE, **kwargs):
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
        request.state.user = {"user_id": "1", "username": "u", "role": "user", "user_scope_id": scope}
        try:
            return asyncio.run(getattr(ws, route)(*args, request=request, **kwargs))
        except HTTPException as e:
            return e.status_code

    def chat(sid, title, scope=ALICE, before=False):
        from vaf.core.session import Session
        manager = session_mod.get_manager()
        made = Session(id=sid, name=title, metadata={"user_scope_id": scope})
        if before:                      # a record as the product wrote it before the rule
            manager.storage_dir.mkdir(parents=True, exist_ok=True)
            (manager.storage_dir / f"{sid}.json").write_text(json.dumps(made.to_dict()), encoding="utf-8")
        else:
            manager.save(made, sync_state=False)
        folder = get_session_workspace_dir(sid, create=True)
        (folder / f"{title}.txt").write_text(title, encoding="utf-8")
        return folder
    call.chat = chat
    return call


def _shown(window, **kwargs):
    return {w["sessionId"]: w["displayName"] for w in window("list_my_workspaces", **kwargs)["workspaces"]}


def test_the_window_names_every_chat_and_reaches_its_folder(window):
    """Three contacts of one long account name. What the list calls a workspace opens, renames and
    deletes that one. MUTATION: look the chats up by their id again - red."""
    import vaf.harness.web_server as ws
    folders = {title: window.chat(LONG + tail, title) for title, tail in
               (("Ann", "1"), ("Ben", "2"), ("Cem", "3"))}
    assert len(set(folders.values())) == 3
    assert _shown(window) == {folder.name: title for title, folder in folders.items()}
    for title, folder in folders.items():
        for name in (folder.name, LONG + str(1 + ["Ann", "Ben", "Cem"].index(title))):
            opened = window("get_session_workspace", sessionId=name, subpath="")
            assert [f["name"] for f in opened["files"]] == [f"{title}.txt"]
    window("rename_my_workspace", ws.WorkspaceLabelRequest(sessionId=folders["Ben"].name, label="Work"))
    assert _shown(window)[folders["Ben"].name] == "Work"
    window("delete_my_workspace", ws.WorkspaceFolderDeleteRequest(sessionId=folders["Ann"].name))
    assert sorted(f.name for f in folders["Cem"].parent.iterdir()) == sorted(
        (folders["Ben"].name, folders["Cem"].name))


def test_a_folder_that_cannot_be_opened_now_is_not_an_empty_one(window, monkeypatch):
    """The reason, and a status no page takes for "it is gone". MUTATIONS: answer without a folder;
    an empty view of the chat - red each."""
    import vaf.harness.web_server as ws
    from fastapi import HTTPException
    from vaf.core import session
    from vaf.core.account_names import AccountFolderUndecided
    window.chat("green123456", "Mine")

    def undecided(_scope):
        raise AccountFolderUndecided("Try again later")
    monkeypatch.setattr(session, "get_user_projects_root", undecided)
    for route, args in (("list_my_workspaces", ()),
                        ("rename_my_workspace", (ws.WorkspaceLabelRequest(sessionId="green123456", label="x"),)),
                        ("delete_my_workspace", (ws.WorkspaceFolderDeleteRequest(sessionId="green123456"),))):
        assert window(route, *args) == 503
    with pytest.raises(HTTPException, match="Try again later"):
        ws._own_workspace_path(_request_of(ALICE))
    # The chat's own view as well.
    assert window("get_session_workspace", sessionId="green123456", subpath="") == 503


def _request_of(scope):
    from starlette.requests import Request
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    request.state.user = {"user_id": "1", "username": "u", "role": "user", "user_scope_id": scope}
    return request


def test_chats_that_share_an_old_folder_are_listed_once(window):
    """Neither is an orphan: the folder is the older chats', and the newest names it."""
    first, second = (window.chat(LONG + tail, title, before=True)
                     for title, tail in (("Ann", "1"), ("Ben", "2")))
    assert first == second and first.name == "whatsapp_christophermueller_4917"
    [only] = window("list_my_workspaces")["workspaces"]
    assert only["orphan"] is False and only["liveTitle"] in ("Ann", "Ben")
    opened = window("get_session_workspace", sessionId=only["sessionId"], subpath="")
    assert sorted(f["name"] for f in opened["files"]) == ["Ann.txt", "Ben.txt"]


@pytest.mark.parametrize("name", ["../b0b01234/green123456", "..", ".", "", "a/b", "a\\b", "C:x",
                                  "/etc", "green123456/..", "nul", "x\x00y"])
def test_a_path_is_no_workspace(window, name):
    """MUTATION: take any name for a folder's - red."""
    import vaf.harness.web_server as ws
    theirs = window.chat("green123456", "Theirs", scope=BOB)
    window.chat("yellow012345", "Mine")
    for answer in (window("rename_my_workspace", ws.WorkspaceLabelRequest(sessionId=name, label="x")),
                   window("delete_my_workspace", ws.WorkspaceFolderDeleteRequest(sessionId=name))):
        assert answer in (400, 404) or answer.get("ok") is False or answer.get("success") is False, answer
    opened = window("get_session_workspace", sessionId=name, subpath="")
    assert opened in (400, 403, 404) or not opened["files"]
    assert (theirs / "Theirs.txt").is_file() and len(_shown(window)) == 1


def test_everything_that_writes_for_a_chat_finds_the_same_folder(window, monkeypatch):
    """The first turn, before the chat is stored, and then the chat itself, its attachments, the
    coder and a workflow. MUTATION: cut the id by hand in one of them - red."""
    from vaf.core.session import get_session_attachments_dir
    from vaf.tools.coder import CodingAgentTool
    from vaf.workflows.engine import WorkflowEngine, WorkflowStep
    sid = LONG + "7"
    monkeypatch.setenv("VAF_SESSION_ID", sid)
    planned = get_session_workspace_dir(sid, planned=True, unsaved_scope_id=ALICE)

    def places():
        given = []

        class Shell:
            parameters = {"type": "object", "properties": {"command": {"type": "string"}}}

            def run(self, **kwargs):
                given.append(kwargs.get("base_dir"))
                return "ok"
        engine = WorkflowEngine(tools={"bash": Shell()}, callback=lambda *_a, **_k: None,
                                user_scope_id=ALICE, username="alice", user_role="user")
        assert engine.execute([WorkflowStep(tool="bash", input_template="", output_name="a",
                                            args_template={"command": "ls"})], variables={}).success
        coder = CodingAgentTool.__new__(CodingAgentTool)._generate_project_directory(
            "a small website", owner_scope=ALICE, owner_role="user")
        return {"attachments": get_session_attachments_dir(sid, ALICE).parent,
                "coder": Path(coder).parent, "workflow": Path(given[0]).parent}

    first = places()
    folder = window.chat(sid, "Dana")
    assert planned == folder and folder.name != sid[:32]
    for found in (first, places()):
        assert {k: str(v.resolve()) for k, v in found.items()} == dict.fromkeys(found, str(folder.resolve()))
