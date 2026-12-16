# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Supervisor watchdog authorization: unit payloads carry user-authored task
text and task_ids enable /cancel, so a non-admin must only ever see and kill
units of sessions their own scope owns. Admin (and tokenless localhost, which
resolves to the local admin) keeps the unfiltered watchdog view."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

import vaf.api.supervisor_routes as srv


class _Task:
    def __init__(self, task_id, session_id, desc):
        self.task_id = task_id
        self.agent_type = "coding"
        self.session_id = session_id
        self.status = "running"
        self.task_description = desc
        self.created_at = datetime.now().isoformat()
        self.last_heartbeat = datetime.now().isoformat()


class _FakeIpc:
    def __init__(self, tasks):
        self._tasks = tasks
        self.failed = []

    def get_active_tasks(self, session_id=None):
        return [t for t in self._tasks if not session_id or t.session_id == session_id]

    def fail_task(self, task_id, msg):
        self.failed.append(task_id)


@pytest.fixture()
def fake_ipc(monkeypatch):
    ipc = _FakeIpc([_Task("t1", "s1", "alice private prompt"), _Task("t2", "s2", "bob private prompt")])
    import vaf.core.subagent_ipc as ipc_mod
    monkeypatch.setattr(ipc_mod, "get_ipc", lambda: ipc)
    monkeypatch.setattr(srv, "_owned_session_ids",
                        lambda scope, ids: {"s1"} & set(ids) if scope == "scope1" else set())

    async def no_names(_ids):
        return {}
    monkeypatch.setattr(srv, "_usernames_for_sessions", no_names)
    return ipc


def _req(user):
    return SimpleNamespace(state=SimpleNamespace(user=user))


def test_non_admin_sees_only_own_sessions(fake_ipc):
    req = _req({"role": "user", "user_scope_id": "scope1", "username": "alice"})
    out = asyncio.run(srv.supervisor_status(req, session=None))
    assert [u["task_id"] for u in out["units"]] == ["t1"]


def test_non_admin_forged_session_gets_empty(fake_ipc):
    req = _req({"role": "user", "user_scope_id": "scope1", "username": "alice"})
    out = asyncio.run(srv.supervisor_status(req, session="s2"))
    assert out["units"] == []


def test_admin_keeps_full_watchdog_view(fake_ipc):
    req = _req({"role": "admin", "user_scope_id": "adm", "username": "root"})
    out = asyncio.run(srv.supervisor_status(req, session=None))
    assert {u["task_id"] for u in out["units"]} == {"t1", "t2"}


def test_tokenless_localhost_resolves_to_admin(fake_ipc):
    out = asyncio.run(srv.supervisor_status(_req(None), session=None))
    assert {u["task_id"] for u in out["units"]} == {"t1", "t2"}


def test_non_admin_cannot_cancel_foreign_unit(fake_ipc):
    req = _req({"role": "user", "user_scope_id": "scope1", "username": "alice"})
    out = srv.supervisor_cancel(srv.CancelBody(task_id="t2"), req)
    assert out["ok"] is False and fake_ipc.failed == []


def test_non_admin_can_cancel_own_unit(fake_ipc, monkeypatch):
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "stop_webui_subagent_process_by_task", staticmethod(lambda tid: 0))
    req = _req({"role": "user", "user_scope_id": "scope1", "username": "alice"})
    out = srv.supervisor_cancel(srv.CancelBody(task_id="t1"), req)
    assert out["ok"] is True and fake_ipc.failed == ["t1"]


def test_supervisor_owned_ids_read_the_real_store(monkeypatch, tmp_path):
    """The ownership filter itself, on a real store and without the mock above. It read the
    owner from the row's top level, where `list()` rows carry none (it sits under
    `metadata`), so a non-admin owned nothing and never saw or stopped a unit of their own.
    A listing would not do either: the bounded walks skip a chat file above their size cap,
    so each unit's chat is checked on its own by the ownership gate.

    MUTATIONS: restore the top-level `user_scope_id` read, or filter through `list_owned`
    again -> red (the empty set; the large chat missing)."""
    import vaf.core.session as session_module
    from vaf.core.session import Session, SessionManager

    alice, bob = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d", "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_module, "_manager", None)

    def seed(sid, scope=None, source=None, text="hi"):
        session = Session(id=sid, name=sid)
        if scope:
            session.metadata["user_scope_id"] = scope
        if source:
            session.metadata["source"] = source
        session.add_message(role="user", content=text)
        SessionManager().save(session, sync_state=False)

    seed("green123456", alice)                       # her web chat
    seed("telegram_42", alice)                       # her messenger chat: sub-agents run there too
    seed("thinking_ab12cd34_1", alice, "thinking")   # her thinking run
    seed("web-large-chat", alice, text="x" * 2_100_000)   # above the bounded walks' size cap
    seed("red654321", bob)
    seed("legacy-ab12cd34")                          # no owner: nobody's under the strict rule

    every = ["green123456", "telegram_42", "thinking_ab12cd34_1", "web-large-chat",
             "red654321", "legacy-ab12cd34", "missing-chat", "../escape", None, ""]
    assert srv._owned_session_ids(alice, every) == {
        "green123456", "telegram_42", "thinking_ab12cd34_1", "web-large-chat"}
    assert srv._owned_session_ids(bob, every) == {"red654321"}

    # A chat archived while its unit runs stays its owner's, and only its owner's.
    seed("web-archived-chat", alice)
    assert SessionManager().archive("web-archived-chat", user_scope_id=alice)
    assert srv._owned_session_ids(alice, ["web-archived-chat"]) == {"web-archived-chat"}
    assert srv._owned_session_ids(bob, ["web-archived-chat"]) == set()
    # A file of Bob's placed in Alice's archive directory is not hers: the gate reads the
    # owner recorded in the file.
    seed("web-stray-chat", bob)
    assert SessionManager().archive("web-stray-chat", user_scope_id=alice)
    assert srv._owned_session_ids(alice, ["web-stray-chat"]) == set()
    # An archived id is free in the live store and can be handed out again. Once Bob's live
    # chat holds it, the live file decides: Alice's archived copy makes Bob's units hers
    # neither for the view nor for cancel.
    seed("web-reused-chat", alice)
    assert SessionManager().archive("web-reused-chat", user_scope_id=alice)
    seed("web-reused-chat", bob)
    assert srv._owned_session_ids(alice, ["web-reused-chat"]) == set()
    assert srv._owned_session_ids(bob, ["web-reused-chat"]) == {"web-reused-chat"}
    assert srv._owned_session_ids("", every) == set()
    assert srv._owned_session_ids(alice, []) == set()
