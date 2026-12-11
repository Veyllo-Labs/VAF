# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Tests for the shared per-chat workspace resolver.

Every file-creating sub-agent (documents, research, coder projects) routes its
output through this resolver so all artifacts of a chat land in the chat's own
folder (VAF_Projects/<uid[:8]>/<session_id>/) and show up in the WebUI
workspace browser.
"""
import shutil
from pathlib import Path

import pytest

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
    _, after = _workspace_line(sess.id)
    assert before == after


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
