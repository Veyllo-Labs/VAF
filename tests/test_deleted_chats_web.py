# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Deleted chats over the service: the message `delete_session`, the routes under
/api/archive, and the runner's save of a turn whose chat was deleted while it ran.

The store itself is in test_deleted_chats.py. Every test names the mutation that turns it red."""
import json
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

import test_deleted_chat_drafts as drafts
from test_checked_file_is_opened import accounts  # noqa: F401 - a fixture
from test_deleted_chat_drafts import world  # noqa: F401 - the scratch store and accounts
from vaf.core import deleted_chats
from vaf.core.config import Config, get_local_admin_scope_id
from vaf.core.session import SessionManager

ALICE, BOB, CHAT = drafts.ALICE, drafts.BOB, drafts.CHAT


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch, world):  # noqa: F811
    """A store of its own for every test."""
    from vaf.core import session
    folder = tmp_path / "sessions-of-this-test"
    monkeypatch.setattr(session, "default_sessions_dir", lambda: folder)
    monkeypatch.setattr(session, "_manager", None)
    monkeypatch.setattr(deleted_chats, "_deleted_here", {})


def _chat(sid=CHAT, scope=ALICE):
    return drafts._chat(sid, scope)


def _client(scope=ALICE, role="user"):
    from vaf.api import config_routes
    app = FastAPI()

    class _As(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            if scope:
                request.state.user = {"user_id": "1", "username": "somebody", "role": role,
                                      "user_scope_id": scope}
            return await call_next(request)
    app.add_middleware(_As)
    app.include_router(config_routes.router)
    client = TestClient(app, client=("127.0.0.1", 40000))
    return client


def _get(client, path):
    answer = client.get(path)
    assert answer.status_code == 200, answer.text
    return answer.json()


# ── the message ───────────────────────────────────────────────────────────────

def test_an_earlier_interface_gets_what_it_got(monkeypatch):
    """The frame as it was sent before: every old field with its old meaning, one new one beside
    them. MUTATION: rename a field; answer `deleted` False for a chat that can come back."""
    _chat()
    asked, gone = drafts._ws(monkeypatch, ALICE, [{}, {"confirmed": True}])
    assert {k: asked[k] for k in ("id", "deleted", "needsConfirm")} == {
        "id": CHAT, "deleted": False, "needsConfirm": True}
    assert {k: gone[k] for k in ("id", "deleted", "needsConfirm")} == {
        "id": CHAT, "deleted": True, "needsConfirm": False}
    [row] = SessionManager().list_deleted(ALICE)
    assert gone["recoverable_until"] == row["until"]


@pytest.mark.parametrize("frame,kept,archived", [
    ({"for_good": True}, 0, 0), ({"for_good": False}, 1, 0), ({"for_good": "yes"}, 1, 0),
    ({"for_good": True, "archive": True}, 0, 1)])
def test_for_good_over_the_message(monkeypatch, frame, kept, archived):
    """Only the plain `true` is the word for it, and a copy asked for is kept. MUTATION: take any
    true value; drop the field; remove for good although a copy was asked for."""
    manager = _chat()
    [gone] = drafts._ws(monkeypatch, ALICE, [{"confirmed": True, **frame}])
    assert gone["deleted"] is True and (gone["recoverable_until"] is not None) is bool(kept)
    assert len(manager.list_deleted(ALICE)) == kept and len(manager.list_archived(ALICE)) == archived
    assert len(list(deleted_chats.files(manager))) == kept


def test_a_deletion_stops_what_runs_in_the_chat(monkeypatch):
    """After the chat left the list, in a thread. MUTATION: drop the call; stop before the
    removal."""
    manager = _chat()
    seen = []
    monkeypatch.setattr("vaf.core.revocation.stop_session", lambda sid: seen.append(
        (sid, bool(list(manager.storage_dir.glob(f"{CHAT}.json"))), threading.current_thread().name)))
    drafts._ws(monkeypatch, ALICE, [{}, {"confirmed": True}])
    [(sid, there, thread)] = seen
    assert sid == CHAT and there is False and "MainThread" != thread


@pytest.fixture
def queue(monkeypatch):
    from vaf.core.task_queue import TaskQueue
    monkeypatch.setattr(TaskQueue, "_instance", None)
    return TaskQueue()


def _ask(queue, scope, text="Tell me about the sea"):
    return queue.add(CHAT, text, source="web", metadata={
        "user_scope_id": scope, "username": "somebody", "role": "user", "enqueue_session_id": CHAT,
        "task_class": "interactive"})


@pytest.mark.parametrize("stored", [True, False], ids=["an empty record", "no record yet"])
def test_a_chat_with_a_waiting_message_is_not_empty(monkeypatch, queue, stored):
    """The server asks, and the message goes with the chat. MUTATIONS: judge the record alone; let
    nobody but an administrator delete a chat without a file."""
    manager = SessionManager()
    if stored:
        chat = manager.new(name="Empty", user_scope_id=ALICE)
        chat.id = CHAT
        manager.save(chat)
    _ask(queue, ALICE)
    asked, gone = drafts._ws(monkeypatch, ALICE, [{}, {"confirmed": True}])
    assert (asked["deleted"], asked["needsConfirm"]) == (False, True)
    assert gone["deleted"] is True and gone["recoverable_until"]
    [row] = manager.list_deleted(ALICE)
    assert row["message_count"] == 1


def test_another_accounts_first_message_is_no_way_in(monkeypatch, queue):
    """The same answer as for any foreign chat. MUTATION: take any waiting turn as leave to delete."""
    _ask(queue, BOB)
    [refused] = drafts._ws(monkeypatch, ALICE, [{"confirmed": True}])
    assert refused["type"] == "error" and SessionManager().list_deleted(BOB) == []


@pytest.mark.parametrize("archive", [True, False])
def test_a_chat_that_cannot_go_now_says_so(monkeypatch, archive):
    """One answer, with a code an interface can read, and a copy that was asked for is not
    replaced by a deletion. MUTATION: fall through from the refused archive to `delete`."""
    from vaf.core.session import ChatNotRemoved
    manager = _chat()

    def busy(*_a, **_k):
        raise ChatNotRemoved("Try again in a moment.")
    monkeypatch.setattr(SessionManager, "archive" if archive else "delete", busy)
    [said] = drafts._ws(monkeypatch, ALICE, [{"confirmed": True, "archive": archive}])
    assert (said["type"], said["deleted"], said["needsConfirm"], said["code"]) == (
        "session_delete_result", False, False, "busy")
    assert "Try again" in said["error"] and said["recoverable_until"] is None
    assert list(manager.storage_dir.glob(f"{CHAT}.json"))


@pytest.mark.parametrize("archive", [True, False])
@pytest.mark.parametrize("busy", ["the chat", "the deleted chats"])
def test_a_deletion_does_not_hold_up_the_server(monkeypatch, archive, busy):
    """Everybody's messages are read by the same loop, so it waits a moment and no longer.
    MUTATION: drop `wait` in the handler."""
    import vaf.core.session as session_module
    manager = _chat()
    took = []
    name = "archive" if archive else "delete"
    real = getattr(SessionManager, name)

    def timed(*a, **k):
        start = time.monotonic()
        try:
            return real(*a, **k)
        finally:
            took.append(time.monotonic() - start)
    monkeypatch.setattr(SessionManager, name, timed)
    with session_module._append_lock(CHAT) if busy == "the chat" else deleted_chats._lock(manager):
        [said] = drafts._ws(monkeypatch, ALICE, [{"confirmed": True, "archive": archive}])
    assert said["code"] == "busy" and len(took) == 1 and took[0] < 1
    assert list(manager.storage_dir.glob(f"{CHAT}.json"))


def test_a_deletion_ends_the_helpers_of_the_chat(monkeypatch):
    """MUTATION: call `stop_session` with `include_subagents=False`."""
    from types import SimpleNamespace
    from vaf.core.platform import Platform
    _chat()
    stopped = []
    helper = SimpleNamespace(task_id="t1")
    monkeypatch.setattr("vaf.core.subagent_ipc.get_ipc", lambda: SimpleNamespace(
        get_active_tasks=lambda session_id=None: [helper] if session_id == CHAT else [],
        fail_task=lambda task, reason: stopped.append(task)))
    monkeypatch.setattr(Platform, "stop_webui_subagent_processes",
                        staticmethod(lambda sid, *_a, **_k: stopped.append(sid) or 1))
    drafts._ws(monkeypatch, ALICE, [{"confirmed": True}])
    assert stopped == [CHAT, "t1"]


# ── the routes ────────────────────────────────────────────────────────────────

def test_a_route_that_cannot_act_now_says_so(monkeypatch):
    """409, and nothing was changed. MUTATION: let the exception through."""
    import contextlib
    manager, client = _chat(), _client()
    manager.archive(CHAT)
    _chat("red654321")
    manager.delete("red654321")
    [row] = manager.list_deleted(ALICE)
    monkeypatch.setattr(deleted_chats, "_lock", lambda *_a, **_k: contextlib.nullcontext(False))
    for path in (f"/api/archive/chats/{CHAT}", f"/api/archive/deleted/{row['entry']}", "/api/archive/deleted"):
        answer = client.delete(path)
        assert answer.status_code == 409 and "Try again" in answer.json()["detail"], path
    assert len(manager.list_archived(ALICE)) == len(manager.list_deleted(ALICE)) == 1


def test_the_unreadable_ones_are_an_administrators_and_a_number():
    """MUTATIONS: drop `require_admin` on one of the two; answer more than the number."""
    manager = _chat()
    (manager.storage_dir / f"{CHAT}.json").write_text("{broken", encoding="utf-8")
    manager.delete(CHAT)
    member, admin = _client(), _client(get_local_admin_scope_id(), "admin")
    assert member.get("/api/archive/unreadable").status_code == 403
    assert member.delete("/api/archive/unreadable").status_code == 403
    assert _get(admin, "/api/archive/unreadable") == {"count": 1}
    assert admin.delete("/api/archive/unreadable").json() == {"removed": 1}
    assert _get(admin, "/api/archive/unreadable") == {"count": 0}


def test_a_member_learns_the_days():
    """The delete dialog of every account names them. MUTATION: leave the key out in
    `Config.config_for_user`."""
    assert Config.config_for_user({deleted_chats.SETTING: 0}, ALICE, "user")[deleted_chats.SETTING] == 0


def test_the_routes_delete_and_bring_back():
    """MUTATIONS: answer without `recoverable_until`; ignore `for_good`; leave a field out."""
    manager, client = _chat(), _client()
    manager.delete(CHAT)
    said = _get(client, "/api/archive/deleted")
    assert said["keep_days"] == 30
    [row] = said["chats"]
    assert set(row) == {"entry", "name", "deleted_at", "until", "message_count", "readable"}
    assert client.post(f"/api/archive/deleted/{row['entry']}/restore").json() == {"restored": CHAT}
    assert _get(client, "/api/archive/deleted")["chats"] == []

    manager.archive(CHAT)
    assert client.post(f"/api/archive/chats/{CHAT}/restore").json() == {"restored": CHAT}
    manager.archive(CHAT)
    gone = client.delete(f"/api/archive/chats/{CHAT}").json()
    assert gone["deleted"] == CHAT and gone["recoverable_until"]
    [row] = _get(client, "/api/archive/deleted")["chats"]
    assert client.delete(f"/api/archive/deleted/{row['entry']}").json() == {"removed": 1}
    _chat()
    manager.archive(CHAT)
    gone = client.delete(f"/api/archive/chats/{CHAT}?for_good=true").json()
    assert gone == {"deleted": CHAT, "recoverable_until": None}
    for sid in (CHAT, "red654321"):
        _chat(sid)
        manager.delete(sid)
    assert client.delete("/api/archive/deleted").json() == {"removed": 2}
    assert client.delete("/api/archive/deleted").json() == {"removed": 0}


@pytest.mark.parametrize("who", ["another account", "an administrator", "this machine"])
def test_deleted_chats_are_private_over_the_routes(who):
    """The same answer as for an entry that does not exist, to an administrator too. MUTATIONS:
    take the scope from the query; let an administrator through."""
    manager = _chat(scope=BOB)
    manager.delete(CHAT)
    _chat("red654321", scope=BOB)
    manager.archive("red654321")
    [theirs] = manager.list_deleted(BOB)
    client = {"another account": lambda: _client(), "an administrator": lambda: _client(role="admin"),
              "this machine": lambda: _client(scope=None)}[who]()
    assert _get(client, f"/api/archive/deleted?user_scope_id={BOB}")["chats"] == []
    for method, path in (("post", "/api/archive/deleted/{}/restore"), ("delete", "/api/archive/deleted/{}")):
        foreign = client.request(method, path.format(theirs["entry"]))
        missing = client.request(method, path.format("20270101T000000000000Z-abcdef"))
        assert (foreign.status_code, foreign.json()) == (missing.status_code, missing.json()) == (
            404, {"detail": "Not found"})
    foreign = client.post("/api/archive/chats/red654321/restore")
    missing = client.post("/api/archive/chats/yellow012345/restore")
    assert (foreign.status_code, foreign.json()) == (missing.status_code, missing.json()) == (
        404, {"detail": "Not found"})
    assert client.delete("/api/archive/deleted").json() == {"removed": 0}
    assert len(manager.list_deleted(BOB)) == 1 and len(manager.list_archived(BOB)) == 1


def test_a_chat_that_cannot_be_read_says_so_over_the_route():
    """409 with the reason, not "not found": it is there. MUTATION: answer 404."""
    manager = _chat()
    manager.delete(CHAT)
    next(deleted_chats.files(manager)).write_text("{broken", encoding="utf-8")
    client = _client()
    [row] = _get(client, "/api/archive/deleted")["chats"]
    assert row["readable"] is False
    answer = client.post(f"/api/archive/deleted/{row['entry']}/restore")
    assert answer.status_code == 409 and "cannot be read" in answer.json()["detail"]


def test_the_number_before_the_time_is_shortened():
    """Of the whole installation, and for administrators. MUTATIONS: drop `require_admin`; count
    the caller's own alone."""
    manager = _chat()
    _chat("red654321", scope=BOB)
    manager.delete(CHAT)
    manager.delete("red654321")
    admin = _client(get_local_admin_scope_id(), "admin")
    assert _get(admin, "/api/archive/deleted/preview?days=0") == {"count": 2}
    assert _get(admin, "/api/archive/deleted/preview?days=10") == {"count": 0}
    assert _client().get("/api/archive/deleted/preview?days=0").status_code == 403
    for wrong in ("-1", "366", "x", ""):
        assert admin.get(f"/api/archive/deleted/preview?days={wrong}").status_code == 422


@pytest.mark.parametrize("lane", ["patch", "ws"])
def test_only_an_admin_sets_the_time(tmp_path, monkeypatch, lane):
    """MUTATION: put the key on the list of what an account may set itself."""
    import test_messenger_subkeys_route_owned as settings
    from vaf.core import migrations
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "_filelock", None)
    told = []
    monkeypatch.setattr(deleted_chats, "setting_changed", lambda *change: told.append(change))
    Config.CONFIG_FILE.write_text(json.dumps({
        "config_format_version": migrations.CONFIG_FORMAT_VERSION,
        "local_admin_scope_id": settings.LOCAL_ADMIN_SCOPE, deleted_chats.SETTING: 30}), encoding="utf-8")
    settings._save(lane, monkeypatch, settings.NON_ADMIN, {deleted_chats.SETTING: 0})
    assert deleted_chats.keep_days() == 30 and told == []
    settings._save(lane, monkeypatch, settings.SECOND_ADMIN, {deleted_chats.SETTING: 7})
    assert deleted_chats.keep_days() == 7 and told == [(deleted_chats.SETTING, 7, 30)]
    settings._save(lane, monkeypatch, settings.SECOND_ADMIN, {"default_language": "de"})
    assert len(told) == 1
