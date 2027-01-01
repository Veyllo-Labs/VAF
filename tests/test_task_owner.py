# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A sub-agent's task says whose it is (`SubAgentTask.user_scope_id`, `task_owner`): its owner sees
and stops it also when its chat is gone, and nobody else does."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from vaf.api import security_routes, supervisor_routes
from vaf.core import config, data_files, revocation, session as session_mod, subagent_ipc
from vaf.core.platform import Platform
from vaf.core.session import Session, SessionManager

OWNER = "11111111-2222-4333-8444-555555555555"
ALICE = "aaaaaaaa-2222-4333-8444-555555555555"
BOB = "bbbbbbbb-2222-4333-8444-555555555555"
CHAT = "green123456"


@pytest.fixture
def ipc(tmp_path, monkeypatch):
    for name in ("vaf_dir", "data_dir"):
        monkeypatch.setattr(Platform, name, staticmethod(lambda: tmp_path))
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(session_mod, "_manager", None)
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: OWNER)
    for name in ("VAF_SESSION_ID", "VAF_IN_SUBAGENT_TERMINAL", "VAF_USER_SCOPE_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(subagent_ipc, "_ipc_instance", None)
    monkeypatch.setattr(Platform, "stop_webui_subagent_process_by_task", staticmethod(lambda t: 1))

    async def no_names():                       # the admin's list asks the account store for them
        return {}
    monkeypatch.setattr(security_routes, "_scope_username_map", no_names)
    queue = subagent_ipc.get_ipc()
    assert str(queue.active_file).startswith(str(tmp_path))
    return queue


def _chat(sid, scope):
    meta = {"user_scope_id": scope} if scope else {}
    SessionManager().save(Session(id=sid, name=sid, metadata=meta), sync_state=False)


def _run(ipc, sid=None, scope=None, text="private words"):
    task = ipc.create_task("coding_agent", text, session_id=sid, user_scope_id=scope)
    ipc.mark_task_running(task)
    return task


def _stored(ipc, task):
    return next(t for t in ipc.get_active_tasks() + ipc.get_pending_tasks() if t.task_id == task)


def _as(scope, role="user"):
    return SimpleNamespace(state=SimpleNamespace(
        user={"role": role, "user_scope_id": scope, "username": "x"}))


def _seen(scope, role="user"):
    answer = asyncio.run(supervisor_routes.supervisor_status(_as(scope, role), session=None))
    return {u["task_id"] for u in answer["units"]}


def _stop(scope, task):
    return supervisor_routes.supervisor_cancel(
        supervisor_routes.CancelBody(task_id=task), _as(scope))["ok"]


# ── whose a new task is ───────────────────────────────────────────────────────

def test_named_by_its_creator_else_by_its_chat(ipc):
    """MUTATION: ask the chat first - red."""
    _chat(CHAT, ALICE), _chat("red654321", None)
    assert _stored(ipc, _run(ipc, CHAT)).user_scope_id == ALICE
    assert _stored(ipc, _run(ipc, CHAT, BOB)).user_scope_id == BOB
    assert _stored(ipc, _run(ipc, "red654321")).user_scope_id == OWNER
    assert _stored(ipc, _run(ipc, "yellow012345")).user_scope_id is None
    assert _stored(ipc, _run(ipc)).user_scope_id is None


def test_a_blank_account_is_none_given(ipc):
    """MUTATION: take the blanks for an account - red."""
    _chat(CHAT, ALICE)
    assert _stored(ipc, _run(ipc, CHAT, "  ")).user_scope_id == ALICE
    assert _stored(ipc, _run(ipc, CHAT, f" {BOB} ")).user_scope_id == BOB


def test_the_servers_environment_names_nobody(ipc, monkeypatch):
    """A helper's own process works for one account, the server for all of them.
    MUTATION: read the variable in every process - red."""
    _chat(CHAT, ALICE)
    monkeypatch.setenv("VAF_USER_SCOPE_ID", BOB)
    assert _stored(ipc, _run(ipc, CHAT)).user_scope_id == ALICE
    assert _stored(ipc, _run(ipc)).user_scope_id is None
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    assert _stored(ipc, _run(ipc, CHAT)).user_scope_id == BOB


def test_the_spawn_hands_the_account_on(ipc, monkeypatch):
    """MUTATION: do not pass it to `create_task` - red."""
    from vaf.core.subagent_spawn import spawn_subagent
    monkeypatch.setattr(Platform, "open_new_terminal", staticmethod(lambda *a, **k: True))
    spawned = spawn_subagent("coding_agent", "build it", extra_env={"VAF_USER_SCOPE_ID": ALICE})
    assert _stored(ipc, spawned.task_id).user_scope_id == ALICE


@pytest.mark.parametrize("value, kept", [(None, None), ("", None), ("  ", None), (7, "7"),
                                         (f" {ALICE} ", ALICE)])
def test_what_is_stored_is_text(value, kept):
    task = subagent_ipc.SubAgentTask.from_dict(
        {"task_id": "t", "agent_type": "a", "task_description": "", "status": "running",
         "created_at": "", "user_scope_id": value})
    assert task.user_scope_id == kept


# ── who sees and stops it ─────────────────────────────────────────────────────

@pytest.mark.parametrize("chat", ["there", "gone", "none", "somebody else's by now"])
def test_its_owner_and_nobody_else(ipc, chat):
    """MUTATION: go by the chat alone - red."""
    sid = None if chat == "none" else CHAT
    if sid:
        _chat(sid, ALICE)
    task = _run(ipc, sid, ALICE)
    if chat == "gone":
        SessionManager().delete(sid)
    elif chat == "somebody else's by now":
        SessionManager().delete(sid)
        _chat(sid, BOB)
    assert _seen(ALICE) == {task} and _seen(BOB) == set()
    assert _seen(OWNER, "admin") == {task}
    assert not _stop(BOB, task)
    assert _stored(ipc, task)
    assert _stop(ALICE, task)
    assert ipc.get_active_tasks() == []


def _as_before(ipc):
    records = ipc._read_json(ipc.active_file)
    for record in records:
        del record["user_scope_id"]
    ipc._write_json(ipc.active_file, records)


def test_a_record_from_before_goes_by_its_chat(ipc):
    _chat(CHAT, ALICE), _chat("red654321", BOB)
    hers, his, nobodys = _run(ipc, CHAT), _run(ipc, "red654321"), _run(ipc, "yellow012345")
    _as_before(ipc)
    assert _seen(ALICE) == {hers} and _seen(BOB) == {his}
    assert _seen(OWNER, "admin") == {hers, his, nobodys}


def test_the_automation_names_it_too(ipc):
    task = SimpleNamespace(user_scope_id=None, automation={"user_scope_id": ALICE})
    assert subagent_ipc.task_owner(task) == ALICE
    assert subagent_ipc.is_task_of(task, ALICE) and not subagent_ipc.is_task_of(task, BOB)
    assert subagent_ipc.is_task_of(SimpleNamespace(), ALICE) is None


@pytest.mark.parametrize("owner", [OWNER, "default"])
def test_the_machine_owner_is_one(ipc, owner):
    task = SimpleNamespace(user_scope_id=owner)
    assert subagent_ipc.is_task_of(task, OWNER) and not subagent_ipc.is_task_of(task, ALICE)


def test_the_cards_of_a_room(ipc):
    from vaf.harness.web_server import _viewer_agent_workers
    _run(ipc, None, ALICE, "hers"), _run(ipc, "yellow012345", BOB, "his")
    assert [c["task"] for c in _viewer_agent_workers(ALICE)] == ["hers"]
    assert [c["task"] for c in _viewer_agent_workers(BOB)] == ["his"]


def test_no_client_hears_the_account(ipc, monkeypatch):
    """The administrator's view names the person, never the id. MUTATION: put the field into the
    answer - red."""
    from vaf.harness.web_server import _viewer_agent_workers

    async def names():
        return {ALICE: "alice"}
    monkeypatch.setattr(security_routes, "_scope_username_map", names)
    _run(ipc, None, ALICE)
    answer = asyncio.run(supervisor_routes.supervisor_status(_as(OWNER, "admin"), session=None))
    assert [u["username"] for u in answer["units"]] == ["alice"]
    assert set(answer["units"][0]) == {
        "task_id", "agent_type", "session_id", "status", "task", "runtime_s", "heartbeat_age_s",
        "stale", "username"}
    for told in (answer, _viewer_agent_workers(ALICE)):
        assert ALICE not in json.dumps(told)


# ── an account whose access ends ──────────────────────────────────────────────

def test_the_end_of_an_account_ends_its_tasks_without_a_chat(ipc):
    """MUTATION: leave `_stop_own_tasks` out - red."""
    hers = _run(ipc, None, ALICE), _run(ipc, "yellow012345", ALICE)
    waiting = ipc.create_task("coding_agent", "not started", user_scope_id=ALICE)
    his = _run(ipc, None, BOB)
    assert revocation.stop_account_work(ALICE)["processes"] == 3
    assert [t.task_id for t in ipc.get_active_tasks()] == [his] and ipc.get_pending_tasks() == []
    ended = {r["task_id"]: r["error"] for r in ipc._read_json(ipc.results_file)}
    assert set(ended) == {*hers, waiting}
    assert all("ACCESS_REVOKED" in error for error in ended.values())


def test_the_queue_stays_sealed(ipc):
    _run(ipc, None, ALICE)
    raw = ipc.active_file.read_bytes()
    assert ALICE.encode() not in raw and ALICE in data_files.decrypt_bytes(raw).decode()
