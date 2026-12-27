# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A chat that cannot be opened is answered at once, over the real `/ws`.

MEASURED BEFORE: `load_session` answered nothing for a chat that was missing, damaged, or whose
history could not be built or sent (an administrator's own, and an account's own when only the
building failed), and in the last case the connection was moved to it without a word. Every
client then waited for its own time limit. Now each of them gets an `error` that names
`load_session`, before the answer to its next command, and stays on the chat it had. An account
that is no administrator still cannot tell a foreign chat from a missing or a damaged one.
"""
import json
import os
import random
import time

import jwt
import pytest

import timing

from test_tui_service_bridge import live_service  # noqa: F401
from vaf.core.session import Message, existing_session_files

BOB = "ab12cd34-0000-4000-8000-000000000001"
DENIED = {"type": "error", "code": "access_denied", "message": "Access denied",
          "command": "load_session"}


@pytest.fixture
def service(live_service, monkeypatch, tmp_path):  # noqa: F811
    """The real server over a chat store of its own."""
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core.session import SessionManager
    from vaf.harness import web_server
    from vaf.harness.live_view import LiveViewLedger
    base, admin = live_service
    store = SessionManager(storage_dir=str(tmp_path / "chats"))
    monkeypatch.setattr(web_server, "session_mgr", store)
    monkeypatch.setattr(web_server.manager, "live_view", LiveViewLedger(
        owner_of=web_server.manager._session_owner_scope))
    here = _Service(base, web_server, store, str(get_local_admin_scope_id()), admin)
    yield here
    here.close()


class _Service:
    def __init__(self, base, server, store, admin_scope, admin_token):
        self.base, self.server, self.store, self.sockets = base, server, store, []
        self.clock = time.time() - 10_000
        self.scopes = {"admin": admin_scope, "bob": BOB}
        self.tokens = {"admin": admin_token, "bob": jwt.encode(
            {"sub": "2", "user_scope_id": BOB, "username": "bob", "role": "user",
             "type": "access", "is_2fa_verified": True}, "s" * 32, algorithm="HS256")}

    def chat(self, who, name="chat"):
        chat = self.store.new(user_scope_id=self.scopes[who], name=name)
        chat.messages = [Message(role="user", content=f"question in {name}"),
                         Message(role="assistant", content="answer")]
        self.store.save(chat)
        # The list goes by the file's time, and some file systems keep it in whole seconds.
        self.clock += 10
        os.utime(self.file(chat.id), (self.clock, self.clock))
        return chat.id

    def file(self, sid):
        return existing_session_files(self.store.storage_dir, sid)[0]

    def stored(self, sid, who, **fields):
        """The chat's file with these fields, as another program could have written it."""
        self.file(sid).write_text(json.dumps({
            "id": sid, "name": "odd", "updated_at": "2026-01-01T00:00:00",
            "metadata": {"user_scope_id": self.scopes[who]}, **fields}), encoding="utf-8")

    def connect(self, who):
        """A client that has read everything the connect sends."""
        client = _Client(self, who)
        self.sockets.append(client)
        return client

    def close(self):
        for client in self.sockets:
            client.sock.close()


class _Client:
    def __init__(self, service, who):
        from vaf.harness.ws_client import ServiceSocket
        self.manager = service.server.manager
        others = set(self.manager.active_connections)
        self.sock = ServiceSocket.connect(service.tokens[who], base=service.base, open_timeout=10)
        self.first = self.until("tools_list", then="live_replay")
        self.connection = next(c for c in self.manager.active_connections if c not in others)
        self.ask("get_tools")

    def until(self, *kinds, then=None):
        """The frames up to the first of `kinds`, or up to `then` behind it."""
        frames = []
        while True:
            frame = self.sock.recv(timeout=10)
            assert frame is not None, "the server closed the connection"
            frames.append(frame)
            if frame["type"] in kinds:
                if then is None:
                    return frames
                kinds, then = (then,), None

    def ask(self, kind, **fields):
        self.sock.send(kind, **fields)
        return self.until("tools_list" if kind == "get_tools" else "live_replay", "error")

    def load(self, sid):
        """What a load is answered with, up to the answer of the next command."""
        self.sock.send("load_session", id=sid)
        self.sock.send("get_tools")
        return [f for f in self.until("tools_list") if f["type"] in (
            "history_update", "live_replay", "error")]

    @property
    def chat(self):
        return self.manager.connection_sessions.get(self.connection)


def _damage(service, sid, how):
    path = service.file(sid)
    data = path.read_bytes()
    path.write_bytes({
        "empty": b"", "cut": data[:len(data) // 2],
        "one byte changed": data[:-5] + bytes([data[-5] ^ 0xFF]) + data[-4:],
        "no object": b"[1, 2]", "nested too deep": b"[" * 200_000,
        "messages null": json.dumps({"id": sid, "messages": None}).encode()}[how])


DAMAGED = ("empty", "cut", "one byte changed", "no object", "nested too deep", "messages null")


@pytest.mark.parametrize("how", ["gone", "unbuildable", *DAMAGED])
def test_every_load_is_answered(service, monkeypatch, how):
    """An administrator's own chat that is gone, damaged, or whose history cannot be built: one
    `error`, before the answer to the next command, and the connection stays. The answer names
    neither the chat nor the reason; the log has both. MUTATIONS: send nothing for any of the
    kinds; subscribe before the frame is text; put the exception into the message - red."""
    logged = []
    monkeypatch.setattr(service.server, "append_domain_log",
                        lambda domain, line: logged.append((domain, line)))
    chat, before = service.chat("admin"), service.chat("admin", "newest")
    if how == "gone":
        service.file(chat).unlink()
    elif how == "unbuildable":
        service.stored(chat, "admin", messages=[
            {"role": "user", "content": "x"},
            {"role": "user", "content": "y", "metadata": {"images": 5}}])
    else:
        _damage(service, chat, how)
    client = service.connect("admin")
    assert client.chat == before
    answer = client.load(chat)
    assert answer == [{
        "type": "error", "command": "load_session", **(
            {"code": "not_found", "message": "This chat does not exist any more."}
            if how == "gone" else
            {"code": "failed", "message": "This chat's file is there, but VAF cannot read it. "
                                          "VAF's log usually names the reason."})}]
    assert client.chat == before
    lines = [line for domain, line in logged if f"load_session {chat} failed" in line]
    assert len(lines) == 1 and "Error" in lines[0], logged
    assert [f["type"] for f in client.load(before)] == ["history_update", "live_replay"]


def test_an_account_cannot_tell_a_foreign_chat_from_a_missing_one(service):
    """Byte for byte the same refusal for a chat that is missing, another account's, another
    account's and damaged, its own and damaged, and an id that names no chat. MUTATION: say
    `not_found` for a missing chat without asking the gate - red."""
    mine, foreign, broken = service.chat("bob"), service.chat("admin"), service.chat("admin")
    own = service.chat("bob", "damaged")
    missing = service.chat("admin", "gone")
    service.file(missing).unlink()
    _damage(service, broken, "cut")
    _damage(service, own, "cut")
    client = service.connect("bob")
    seen = {}
    for name, sid in (("missing", missing), ("foreign", foreign), ("foreign and damaged", broken),
                      ("own and damaged", own), ("no id", None), ("a path", "../x"),
                      ("an object", {"a": 1})):
        client.sock.send("load_session", id=sid)
        client.sock.send("get_tools")
        seen[name] = [json.dumps(f) for f in client.until("tools_list") if f["type"] != "tools_list"]
        assert client.chat == mine
    assert set(map(tuple, seen.values())) == {(json.dumps(DENIED),)}, seen


def test_an_accounts_own_chat_that_cannot_be_shown_is_said(service):
    """The gate knew its owner, so the owner is told; another account is not."""
    chat, _mine = service.chat("bob"), service.chat("bob", "newest")
    service.stored(chat, "bob", messages=[{"role": "user", "content": "y",
                                           "metadata": {"images": 5}}])
    assert [f["code"] for f in service.connect("bob").load(chat)] == ["failed"]


HALF = "x \ud83d y"


def test_a_chat_with_half_a_character_opens(service):
    """Half a surrogate pair in a stored file, which no text frame can carry as it is. MEASURED
    BEFORE: no answer, and the connection had moved. MUTATION: `send_json` for the history -
    red."""
    chat, _newest = service.chat("bob"), service.chat("bob", "newest")
    service.stored(chat, "bob", messages=[{"role": "user", "content": HALF}])
    client = service.connect("bob")
    history, replay = client.load(chat)
    assert (history["type"], replay["type"]) == ("history_update", "live_replay")
    assert history["messages"][0]["content"] == HALF and client.chat == chat


def test_a_live_event_with_half_a_character_does_not_cost_the_replay(service):
    """MEASURED BEFORE: the history went out and the replay never came. MUTATION: `send_json`
    for the replay - red."""
    from vaf.core.task_queue import TaskQueue
    chat, _newest = service.chat("bob"), service.chat("bob", "newest")
    turn = TaskQueue().add(chat, "running", metadata={"enqueue_user_scope_id": BOB}).turn_id
    record = service.server.manager.live_view
    record.set_prompt(chat, turn, {"role": "user", "content": "running", "timestamp": "t"},
                      owner=BOB)
    record.record(chat, {"type": "tool_update", "subType": "end", "toolId": "c1", "name": "n",
                         "data": HALF, "turnId": turn})
    history, replay = service.connect("bob").load(chat)
    assert history["live"] is True
    assert [e["data"] for e in replay["events"]] == [HALF]


@pytest.mark.parametrize("broken", ["live record", "artifact", "question", "documents"])
def test_a_part_that_fails_costs_only_itself(service, monkeypatch, broken):
    """Behind the history nothing takes the chat away again: one `live_replay` always follows,
    and each further part stands for itself. MUTATION: drop the guard of the replay, or of the
    parts - red."""
    def _fails(*_a, **_k):
        raise RuntimeError("broken")
    chat, _newest = service.chat("bob"), service.chat("bob", "newest")
    client = service.connect("bob")
    loaded = service.store.load(chat)
    loaded.runtime_state = {"sidebar_documents": [{"name": "a.txt", "data": "QQ=="}],
                            "providers": {"artifact": {"state": {"file": "a.html", "code": "<p>"}}}}
    service.store.save(loaded)
    monkeypatch.setattr(service.server, {
        "live record": "_replay_events", "artifact": "_build_artifact_payload",
        "question": "_open_question", "documents": "_sidebar_restored"}[broken], _fails)
    client.sock.send("load_session", id=chat)
    client.sock.send("get_tools")
    kinds = [f["type"] for f in client.until("tools_list")]
    assert kinds[:2] == ["history_update", "live_replay"] and "error" not in kinds
    assert ("artifact_update" in kinds) is (broken != "artifact")
    assert ("sidebar_documents_restored" in kinds) is (broken != "documents")
    assert client.chat == chat


def test_a_command_that_cannot_be_queued_does_not_cost_the_chat(service, monkeypatch):
    """The runner's `LOAD_SESSION`. And a refused load does not move the runner. MUTATION: queue
    it before the chat is sent - red."""
    from vaf.core import task_queue
    queued = []
    chat, _newest = service.chat("admin"), service.chat("admin", "newest")
    client = service.connect("admin")
    monkeypatch.setattr(task_queue, "enqueue_system_command",
                        lambda command, **_k: queued.append(command))
    _damage(service, broken := service.chat("admin", "broken"), "cut")
    assert [f["code"] for f in client.load(broken)] == ["failed"] and queued == []
    client.load(chat)
    assert queued == [f"LOAD_SESSION:{chat}"]

    def _full(*_a, **_k):
        raise RuntimeError("no queue")
    monkeypatch.setattr(task_queue, "enqueue_system_command", _full)
    assert [f["type"] for f in client.load(chat)] == ["history_update", "live_replay"]


# ── a message into such a chat ───────────────────────────────────────────────────────

@pytest.mark.parametrize("who, how", [("admin", "cut"), ("admin", "unbuildable"),
                                      ("bob", "unbuildable")])
def test_a_message_into_a_chat_that_cannot_be_opened_is_refused(service, who, how):
    """The same answer as to a load of it, for the message (`command`): nothing is queued or
    stored, and the connection stays on the chat it had. MEASURED BEFORE: it was taken, and the
    turn ended in the chat with the inner text of an exception. MUTATIONS: take the message;
    refuse it after the connection has moved - red."""
    from vaf.core.task_queue import TaskQueue
    chat, shown = service.chat(who), service.chat(who, "newest")
    if how == "cut":
        _damage(service, chat, "cut")
    else:
        service.stored(chat, who, messages=[{"role": "user", "content": "y",
                                             "metadata": {"images": 5}}])
    before = service.file(chat).read_bytes()
    client = service.connect(who)
    client.sock.send("chat", content="hello", sessionId=chat,
                     client_id="11111111-1111-4111-8111-111111111111")
    client.sock.send("get_tools")
    answer = [f for f in client.until("tools_list") if f["type"] in ("error", "chat_queued")]
    assert answer == [{"type": "error", "code": "failed", "command": "chat",
                       "message": service.server.CHAT_UNREADABLE}]
    assert not TaskQueue().pending_for_session(chat) and client.chat == shown
    assert service.file(chat).read_bytes() == before
    # A chat without a file is no damaged one: the first message makes it, and a stored one goes on.
    fresh = service.store.new(user_scope_id=None).id
    for sid in (fresh, shown):
        client.sock.send("chat", content="hello", sessionId=sid)
        assert client.until("chat_queued", "error")[-1]["type"] == "chat_queued"


@pytest.mark.parametrize("how", ["whole", "cut"])
def test_a_chat_of_somebody_else_that_appears_behind_the_gate_is_not_told_apart(
        service, monkeypatch, how):
    """The gate lets an account through for a free id, and another account's chat stands under it
    a moment later: refused like any foreign chat, whether it can be read or not. MUTATION: load
    the file whatever the gate saw - red."""
    service.chat("bob", "newest")
    client = service.connect("bob")
    gate, taken = service.server._ws_session_owner_ok, []

    def _gate(ws, sid, **kw):
        answer = gate(ws, sid, **kw)
        if kw.get("allow_missing") and answer == (True, None) and not taken:
            foreign = service.store.new(user_scope_id=service.scopes["admin"], name="foreign")
            foreign.id = sid
            foreign.messages = [Message(role="user", content="theirs")]
            service.store.save(foreign)
            if how == "cut":
                _damage(service, sid, "cut")
            taken.append(sid)
        return answer
    monkeypatch.setattr(service.server, "_ws_session_owner_ok", _gate)
    free = service.store.new(user_scope_id=None).id
    client.sock.send("chat", content="hello", sessionId=free)
    answer = client.until("chat_queued", "error")[-1]
    assert taken and answer == dict(DENIED, command="chat")


# ── a room command that fails ────────────────────────────────────────────────────────

@pytest.mark.parametrize("command", ["open_room", "open_app_room", "room_say",
                                     "accept_room_invite", "invite_account"])
def test_a_room_command_that_fails_is_answered(service, monkeypatch, command):
    """Each of the five handlers meets an error nobody foresaw: the person is told, and the
    connection goes on. MEASURED BEFORE: the line for the log raised an error of its own, which
    closed the whole connection. MUTATION: `log` without a level - red."""
    import vaf.core.app_link.room as app_room
    import vaf.core.session as session

    def _breaks(*_a, **_k):
        raise RuntimeError("something nobody foresaw")
    client = service.connect("bob")
    monkeypatch.setattr(app_room, "view", _breaks)
    monkeypatch.setattr(session, "_room_rows", _breaks)
    monkeypatch.setattr(session, "member_room_ids", _breaks)
    client.sock.send(command, room_id="room-1", text="hello", account="alice")
    answer = client.until("error")[-1]
    assert (answer["code"], answer["command"]) == ("room_failed", command)
    assert "foresaw" not in answer["message"]
    client.sock.send("get_tools")
    assert client.until("tools_list")


def test_a_log_line_can_carry_a_level(monkeypatch, tmp_path):
    """MUTATION: drop the level from the line - red."""
    from vaf import startup_logger
    from vaf.core import log_helper
    monkeypatch.setattr(log_helper, "is_debug_logging_enabled", lambda: True)
    monkeypatch.setattr(startup_logger, "_get_startup_log_path", lambda: tmp_path / "trace.txt")
    startup_logger.log("API", "it broke", "ERROR")
    startup_logger.log("API", "it runs")
    broke, runs = (tmp_path / "trace.txt").read_text(encoding="utf-8").splitlines()
    assert broke.endswith("] [API] [ERROR] it broke") and runs.endswith("] [API] it runs")


# ── a connection that is closed keeps its account to the end ─────────────────────────

class _Stall:
    """The server's side of one connection takes nothing until `go`: its live frames and its
    close wait. What a handler answers itself still arrives, so a test can read it."""

    def __init__(self, client):
        import asyncio
        self.loop = client.manager._server_loop
        self.go = asyncio.Event()
        self.on = client.connection
        self._send, self._close = self.on.send_text, self.on.close
        self.on.close = self._waits(self._close)

    def _waits(self, real):
        async def later(*a, **kw):
            await self.go.wait()
            await real(*a, **kw)
        return later

    def run(self, work, wait=True):
        import asyncio
        future = asyncio.run_coroutine_threadsafe(work, self.loop)
        return future.result(10) if wait else future

    def end(self):
        self.loop.call_soon_threadsafe(self.go.set)


STORING = (("chat", {"content": "whose?"}), ("new_session", {}),
           ("create_automation_note", {"content": "whose?"}))


def _keeps_sending(client, chat):
    """A client that does not know yet that it is shut out. The server ends the line at the first
    command it does not take, so a later one may find it gone, which is just as much a refusal."""
    from websockets.exceptions import ConnectionClosed
    for number, (kind, fields) in enumerate(STORING):
        try:
            client.sock.send(kind, **fields, **({"sessionId": chat} if kind == "chat" else {}))
        except ConnectionClosed:
            assert number, "the line was gone before the first command"
            return


def _nobody_ran(service, chat, before):
    """Whatever was queued or stored belongs to the account of the connection."""
    from vaf.core.automation_planner import list_notes
    from vaf.core.task_queue import TaskQueue
    for task in TaskQueue().pending_for_session(chat):
        assert (task.metadata.get("user_scope_id"), task.metadata.get("role")) == (
            BOB, "user"), task.metadata
    for path in set(service.store.storage_dir.glob("*.json")) - before:
        made = service.store.load(path.stem)
        assert made.metadata.get("user_scope_id") == BOB, made.metadata
    owner = service.scopes["admin"]
    for scope in (None, owner):
        assert "whose?" not in str(list_notes(scope))


def test_a_connection_closed_as_too_slow_gives_no_command(service):
    """The chat is open, the connection stops reading, the chat goes on until the limit is
    passed. No command is carried out from then on. MUTATIONS: take the identity away with the
    connection, and take commands from a connection that is being closed; keep what waited - red."""
    chat = service.chat("bob")
    client = service.connect("bob")
    before = set(service.store.storage_dir.glob("*.json"))
    manager, stall = client.manager, _Stall(client)
    replayed = []

    async def _send(text):
        kind = json.loads(text)["type"]
        if replayed:
            await stall.go.wait()
        await stall._send(text)
        if kind == "live_replay":       # one more event while it is on its way: it waits
            replayed.append(kind)
            await manager.broadcast_to_session(chat, {"type": "tool_update", "toolId": "first"})
    client.connection.send_text = _send
    assert [f["type"] for f in client.load(chat)] == ["history_update", "live_replay"]

    view = manager._opening[client.connection]
    async def _goes_on():
        for number in range(30):
            await manager.broadcast_to_session(chat, {
                "type": "tool_update", "toolId": f"k{number}", "data": "x" * 400_000})
    stall.run(_goes_on())
    assert len(view.waiting) == 0, "what nobody gets any more is kept in memory"
    assert manager.is_closing(client.connection) and client.connection not in manager.active_connections
    assert manager.get_connection_user(client.connection) == BOB
    _keeps_sending(client, chat)
    timing.settle(0.5)              # nothing of it happens
    _nobody_ran(service, chat, before)
    stall.end()
    _nobody_ran(service, chat, before)


@pytest.mark.parametrize("why", ["revoked", "signed out", "a send that failed"])
def test_whoever_ends_a_connection_shuts_it_out_before_it_is_closed(service, why):
    """The close waits for a client that takes its time: no frame goes out and no command is
    taken from the first moment on. MUTATION: shut it out after its close - red."""
    chat = service.chat("bob")
    client = service.connect("bob")
    before = set(service.store.storage_dir.glob("*.json"))
    manager, stall = client.manager, _Stall(client)
    if why == "a send that failed":
        async def _broken(_text):
            raise RuntimeError("the line is down")
        client.load(chat)
        client.connection.send_text = _broken
        stall.run(manager.broadcast_to_session(chat, {"type": "status_update", "status": "x"}))
    else:
        manager.set_connection_token(client.connection, "one token")
        closing = manager.close_scope_connections(BOB) if why == "revoked" else (
            manager.close_token_connections("one token"))
        stall.run(closing, wait=False)
        assert timing.wait_until(lambda: manager.is_closing(client.connection), 10)
    assert manager.is_closing(client.connection) and client.connection not in manager.active_connections
    _keeps_sending(client, chat)
    timing.settle(0.5)              # nothing of it happens
    from vaf.core.task_queue import TaskQueue
    assert TaskQueue().pending_for_session(chat) == []
    assert set(service.store.storage_dir.glob("*.json")) == before
    stall.end()


@pytest.mark.parametrize("kind, fields", STORING, ids=[kind for kind, _fields in STORING])
def test_a_connection_that_lost_its_account_is_nobody(service, kind, fields):
    """However it came about: the connection was opened for an account and has none now, so every
    command is refused. MUTATION: do not ask before the command - red."""
    chat = service.chat("bob")
    client = service.connect("bob")
    before = set(service.store.storage_dir.glob("*.json"))
    for kept in (client.manager.connection_users, client.manager.connection_roles,
                 client.manager.connection_usernames):
        kept.pop(client.connection)
    client.sock.send(kind, **fields, **({"sessionId": chat} if kind == "chat" else {}))
    answer = client.until("error", "chat_queued", "session_list", f"{kind}_result")[-1]
    assert answer == dict(DENIED, command=kind)
    _nobody_ran(service, chat, before)
    assert set(service.store.storage_dir.glob("*.json")) == before


def test_an_account_that_goes_while_a_command_runs_is_not_the_owners(service, monkeypatch):
    """The message reads its file, and the account is gone behind that. MUTATION: let the getters
    answer None - red."""
    from vaf.core.task_queue import TaskQueue
    chat = service.chat("bob")
    client = service.connect("bob")

    async def _slow(*_a, **_k):
        for kept in (client.manager.connection_users, client.manager.connection_roles):
            kept.pop(client.connection, None)
        return "the text of the file"
    monkeypatch.setattr(service.server, "process_uploaded_files", _slow)
    client.sock.send("chat", content="read", sessionId=chat, files=[
        {"name": "a.txt", "mimeType": "text/plain", "data": "QQ=="}])
    assert timing.wait_until(
        lambda: client.connection not in client.manager.active_connections, 10)
    assert TaskQueue().pending_for_session(chat) == []


def test_a_connection_without_an_account_from_the_start_is_what_it_was(service):
    """The trust in this machine is decided at the connect and stays as it is: such a connection
    never had an account, and nothing is refused for that. MUTATION: refuse every connection
    without an account - red."""
    manager = service.server.manager

    class _Socket:
        pass
    plain, blank = _Socket(), _Socket()
    manager.set_connection_user(blank, "")
    for ws in (plain, blank):
        assert not manager.identity_lost(ws)
        assert not manager.get_connection_user(ws) and manager.get_connection_user_role(ws) is None
    manager.disconnect(blank)


def test_a_frame_for_an_account_without_a_name_goes_to_nobody(service):
    """MUTATION: compare the blank name with connections that have none - red."""
    client = service.connect("bob")
    client.manager.connection_users[client.connection] = " "
    _Stall(client).run(client.manager.broadcast_to_user("  ", {"type": "app_room_changed"}))
    client.manager.connection_users[client.connection] = BOB
    client.sock.send("get_tools")
    assert "app_room_changed" not in [f["type"] for f in client.until("tools_list")]


# ── the chat the server opens itself ─────────────────────────────────────────────────

@pytest.mark.parametrize("broken, opens", [(1, "the next one"), (2, "the next one"),
                                           (3, "a new one"), ("all", "a new one")])
def test_the_connect_always_opens_a_chat(service, monkeypatch, broken, opens):
    """The newest chats cannot be shown: the client still gets what it was promised, one
    `history_update` with `autoLoad` and one `live_replay`, no `error` for something it did not
    ask for, and the connection is on that chat. MEASURED BEFORE: the chat list and then
    nothing, and the connection was on the chat that never came. MUTATIONS: no loop; no new
    chat behind it; subscribe before the frame is built - red."""
    older = None if broken == "all" else service.chat("bob", "older")
    refused = [service.chat("bob", f"broken {n}") for n in range(2 if broken == "all" else broken)]
    build = service.server._live_history_update

    def _broken(loaded, sid, **kw):
        if sid in refused:
            raise ValueError("cannot be shown")
        return build(loaded, sid, **kw)
    monkeypatch.setattr(service.server, "_live_history_update", _broken)
    client = service.connect("bob")
    view = [f for f in client.first if f["type"] in ("history_update", "live_replay", "error")]
    assert [f["type"] for f in view] == ["history_update", "live_replay"]
    assert view[0]["autoLoad"] is True and view[0]["sessionId"] == view[1]["sessionId"]
    assert client.chat == view[0]["sessionId"] not in refused
    if opens == "the next one":
        assert client.chat == older
    else:
        assert view[0]["messages"] == [] and client.chat != older
        assert service.file(client.chat)
        listed = [f for f in client.first if f["type"] == "session_list"][-1]
        assert client.chat in [row["id"] for row in listed["sessions"]]


def test_the_chat_opened_at_the_connect_is_judged_by_the_gate(service, monkeypatch):
    """The chat's id belongs to another account by the time it is read: it is passed over like
    one that cannot be shown. MUTATION: open what the list named without asking - red."""
    mine, taken = service.chat("bob", "mine"), service.chat("bob", "taken")
    load = service.store.load

    def _load(sid, *a, **kw):
        loaded = load(sid, *a, **kw)
        if sid == taken:
            loaded.metadata["user_scope_id"] = service.scopes["admin"]
        return loaded
    monkeypatch.setattr(service.store, "load", _load)
    client = service.connect("bob")
    assert client.chat == mine
    assert taken not in json.dumps([f for f in client.first if f["type"] != "session_list"])


def test_a_new_chat_that_cannot_be_shown_leaves_the_connection_standing(service, monkeypatch):
    """MUTATION: no guard around it - red."""
    from vaf.harness.ws_client import ServiceSocket

    def _broken(*_a, **_k):
        raise ValueError("cannot be shown")
    monkeypatch.setattr(service.server, "_live_history_update", _broken)
    sock = ServiceSocket.connect(service.tokens["bob"], base=service.base, open_timeout=10)
    try:
        sock.send("get_workflows")
        while sock.recv(timeout=10)["type"] != "workflows_list":
            pass
    finally:
        sock.close()


# ── the order of the reads, over the socket ──────────────────────────────────────────

@pytest.mark.parametrize("opened_by", ["load_session", "the connect"])
def test_a_turn_stored_while_its_chat_is_read_is_shown(service, monkeypatch, opened_by):
    """The runner stores a turn and the queue lets it go right after the server read the chat.
    MEASURED BEFORE: the answer was nowhere until the next reload. MUTATIONS: read the turns on
    record after the chat, in `load_session` or at the connect; do not read the chat again -
    red. (Every order of the two: tests/test_turn_shown_once.py.)"""
    from vaf.core.session import TURN_ID_KEY, SessionManager
    from vaf.core.task_queue import TaskQueue
    chat = service.chat("bob")
    if opened_by == "load_session":
        service.chat("bob", "newest")
        client = service.connect("bob")
    queue = TaskQueue()
    turn = queue.add(chat, "the question", metadata={"enqueue_user_scope_id": BOB}).turn_id
    assert queue.get(timeout=0, worker_id="w1").turn_id == turn
    record = service.server.manager.live_view
    record.set_prompt(chat, turn, {"role": "user", "content": "the question", "timestamp": "t"},
                      owner=BOB)
    load, runs = service.store.load, [turn]

    def _load(sid, *a, **kw):
        loaded = load(sid, *a, **kw)
        if sid == chat and runs:
            runs.clear()
            other = SessionManager(storage_dir=str(service.store.storage_dir))
            stored = other.load(chat)
            for role, text in (("user", "the question"), ("assistant", "the answer")):
                stored.add_message(role=role, content=text, metadata={TURN_ID_KEY: turn})
            other.save(stored)
            record.turn_left_queue(chat, turn)
            queue.task_done(worker_id="w1")
        return loaded
    monkeypatch.setattr(service.store, "load", _load)
    if opened_by == "load_session":
        history = client.load(chat)[0]
    else:
        history = next(f for f in service.connect("bob").first if f["type"] == "history_update")
    assert history["sessionId"] == chat and history["isActive"] is False
    assert [m["content"] for m in history["messages"]][-2:] == ["the question", "the answer"]


# ── the text of a frame ──────────────────────────────────────────────────────────────

def test_the_text_of_a_frame():
    """300 drawn frames: the text can be sent, reads back as what was meant, and is byte for
    byte what `send_json` sends whenever that can be sent. MUTATION: always write escapes -
    red; never - red."""
    from vaf.harness.web_server import _frame_text
    rng = random.Random(812)
    letters = "aZ \"\\\n\t\u00e4\u20ac\u2028\U0001f600"
    halves = "\ud83d\ude00\udfff"
    split = 0
    for _ in range(300):
        pool = letters + (halves if rng.random() < 0.5 else "")
        text = "".join(rng.choice(pool) for _ in range(rng.randint(0, 40)))
        frame = {"type": "live_replay", "events": [{"content": text, text[:3]: [1.5, None, True]}]}
        sent = _frame_text(frame)
        plain = json.dumps(frame, separators=(",", ":"), ensure_ascii=False)
        sent.encode("utf-8")
        # Two halves that meet read back as the character they make.
        meant = json.loads(json.dumps(frame))
        assert json.loads(sent) == meant
        if any(half in text for half in halves):
            split += 1
        else:
            assert sent == plain
    assert split > 50
