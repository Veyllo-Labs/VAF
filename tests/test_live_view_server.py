# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The live record where it is written and where it is read.

Written: a socket that moved from chat A to chat B receives nothing more of A (display
isolation), and every event A emits is still recorded for A, including the room lanes that
bypass `broadcast_to_session`. Read: `load_session` sends the transcript and then ONE
`live_replay`, only after the ownership gate; another account asking for the chat gets
neither; the connect-time auto-load sends the same pair marked `autoLoad`; a running turn's
transcript ends with its prompt as typed.
"""
import asyncio
import contextlib
import json
import threading
import time

import pytest

from vaf.harness.live_view import LiveViewLedger
from vaf.core.task_queue import TaskQueue
from server_app import shared_app

BOB = "ab12cd34-0000-4000-8000-000000000001"
ALICE = "ab12cd34-0000-4000-8000-000000000002"
SID = "web-chat-0031"
OLDER = "web-chat-0030"


class _Sock:
    def __init__(self):
        self.sent = []

    async def send_text(self, text):
        self.sent.append(json.loads(text))


def _fresh_manager():
    from vaf.harness.web_interface import WebInterfaceManager
    m = object.__new__(WebInterfaceManager)
    m.initialized = False
    m.__init__()
    return m


LIVE_TYPES = ("agent_message_update", "tool_update", "coder_state", "file_created",
              "subagent_update")


def _events_for(sid):
    return [
        {"type": "agent_message_update", "content": "streamed", "round": 1, "turnId": "t1"},
        {"type": "tool_update", "subType": "start", "toolId": "c1", "name": "read_file", "data": "{}"},
        {"type": "coder_state", "loop": 1},
        {"type": "file_created", "filePath": "/w/report.md", "title": "report.md", "turnId": "t1"},
        {"type": "subagent_update", "presence": "online", "agentName": "Coder"},
    ]


# ── recorded where it is delivered ─────────────────────────────────────────────────────────

def test_a_chat_left_behind_is_still_recorded_and_only_for_itself():
    """MUTATION: no record in broadcast_to_session - red."""
    m = _fresh_manager()
    sock = _Sock()
    m.active_connections.append(sock)
    m.subscribe_to_session(sock, "A")
    m.subscribe_to_session(sock, "B")          # the switch
    for ev in _events_for("A"):
        asyncio.run(m.broadcast_to_session("A", ev))
    assert sock.sent == [], "a chat left behind must not paint into the open one"
    recorded = [e["type"] for e in m.live_view.snapshot("A", active=True)["events"]]
    assert recorded == list(LIVE_TYPES)
    assert m.live_view.snapshot("B", active=True)["events"] == []
    # The terminal event takes the owner lane, and is recorded there too: the turn is over,
    # and stays on record until the runner says it left the queue (it is stored then).
    asyncio.run(m.broadcast_to_session_and_owner("A", None, {"type": "message_complete",
                                                              "turnId": "t1"}))
    assert [e["type"] for e in m.live_view.snapshot("A", active=True)["events"]][-1] == "message_complete"
    m.turn_left_queue("A", "t1")
    assert [e["type"] for e in m.live_view.snapshot("A", active=True)["events"]] == [
        "coder_state", "subagent_update"]


def test_the_room_lane_records_for_the_chat(monkeypatch):
    """The room reroute sends per user and never through broadcast_to_session.
    MUTATION: drop the record in either room branch of _push_session_update - red."""
    m = _fresh_manager()
    monkeypatch.setattr(m, "_http_fallback_push", lambda data: None)
    monkeypatch.setattr(m, "_get_dispatch_loop", lambda: None)

    class _Agent:
        _room_turn = {"room_id": "room-1"}
        _current_user_scope_id = BOB
    m.agent_instance = _Agent()
    m._push_session_update("A", {"type": "tool_update", "subType": "start", "toolId": "r1"})
    m.agent_instance = None
    monkeypatch.setattr(m, "room_route_for_session", lambda sid: ("room-1", BOB))
    m._push_session_update("A", {"type": "coder_state", "loop": 3})
    events = m.live_view.snapshot("A", active=True)["events"]
    assert [(e["type"], e.get("roomId")) for e in events] == [("tool_update", "room-1"),
                                                             ("coder_state", "room-1")]


def test_the_stream_endpoint_room_branches_record(monkeypatch):
    """MUTATION: drop the record in a room branch of /api/subagent/stream - red."""
    import vaf.harness.web_server as server
    m = _fresh_manager()

    async def _to_user(scope, data):
        return None
    monkeypatch.setattr(m, "broadcast_to_user", _to_user)
    monkeypatch.setattr(m, "room_audience", lambda rid: BOB)
    monkeypatch.setattr(m, "room_route_for_session", lambda sid: ("room-2", BOB))
    monkeypatch.setattr(server, "manager", m)
    asyncio.run(server.receive_subagent_stream(server.SubAgentStreamUpdate(
        type="subagent_update", sessionId="A", roomId="room-1", status="one"), _caller={}))
    asyncio.run(server.receive_subagent_stream(server.SubAgentStreamUpdate(
        type="subagent_output_stream", sessionId="A", line="two"), _caller={}))
    events = m.live_view.snapshot("A", active=True)["events"]
    assert [e["type"] for e in events] == ["subagent_update", "subagent_output_stream"]


def test_record_failure_never_costs_the_delivery(monkeypatch):
    m = _fresh_manager()
    sock = _Sock()
    m.active_connections.append(sock)
    m.subscribe_to_session(sock, "A")

    def _boom(*a, **k):
        raise RuntimeError("record broke")
    monkeypatch.setattr(m.live_view, "record", _boom)
    asyncio.run(m.broadcast_to_session("A", {"type": "coder_state"}))
    assert [e["type"] for e in sock.sent] == ["coder_state"]


# ── the preview place ──────────────────────────────────────────────────────────────────────

def test_preview_place_on_the_upload_socket_is_recorded_and_cleared(monkeypatch):
    import vaf.harness.web_server as server
    m = _fresh_manager()
    monkeypatch.setattr(server, "manager", m)
    got = []

    async def _send(payload):
        got.append(payload)
    notify = server._recording_notify(_send, "A")
    asyncio.run(notify({"type": "document_preview_wait", "name": "a.docx", "position": 3}))
    assert [e["position"] for e in m.live_view.snapshot("A", active=False)["events"]] == [3]
    asyncio.run(notify({"type": "document_preview_wait", "name": "a.docx", "position": 0}))
    assert m.live_view.snapshot("A", active=False)["events"] == []
    assert [g["position"] for g in got] == [3, 0]       # the socket still gets both


# ── read after the gate, through the real /ws handler ──────────────────────────────────────

@pytest.fixture(autouse=True)
def _fresh_queue():
    TaskQueue._instance = None  # type: ignore[attr-defined]
    tq = TaskQueue()
    tq._legacy_mode = True  # type: ignore[attr-defined]
    yield tq
    TaskQueue._instance = None  # type: ignore[attr-defined]


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Bob's two chats on disk (SID the newest), a fresh live record, the real handler."""
    import vaf.auth.crypto as crypto
    import vaf.auth.permissions as permissions
    import vaf.core.session as session_mod
    import vaf.core.task_queue as tq_mod
    import vaf.harness.web_server as server

    sessions_dir = tmp_path / "ws-sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: sessions_dir)
    mgr = session_mod.SessionManager(storage_dir=str(sessions_dir))
    monkeypatch.setattr(server, "session_mgr", mgr)
    for sid in (OLDER, SID):
        s = mgr.new(name="Bobs Chat", user_scope_id=BOB)
        s.id = sid
        s.messages = [session_mod.Message(role="user", content="earlier question"),
                      session_mod.Message(role="assistant", content="earlier answer")]
        mgr.save(s)
        time.sleep(0.01)                      # SID is the newest, the one auto-loaded

    async def _unknown(scope):
        return ("unknown", "")
    monkeypatch.setattr(permissions, "account_standing_async", _unknown)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    monkeypatch.setattr(tq_mod, "enqueue_system_command", lambda command, **k: None)
    owners = {OLDER: BOB, SID: BOB}
    monkeypatch.setattr(server.manager, "live_view",
                        LiveViewLedger(owner_of=lambda sid: owners.get(sid)))
    return server


@contextlib.contextmanager
def _connect(server, scope, name):
    import jwt
    from starlette.testclient import TestClient
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": name, "user_scope_id": scope, "username": name, "role": "user"},
                       "s" * 32, algorithm="HS256")
    with TestClient(shared_app(), client=("127.0.0.1", 40002)).websocket_connect(
            f"/ws?token={token}") as ws:
        yield ws


def _send(ws, frame):
    ws.send_text(json.dumps(frame))


def _until(ws, kind, timeout=10.0):
    seen = []

    def read():
        try:
            while True:
                msg = ws.receive_json()
                seen.append(msg)
                if msg.get("type") == kind:
                    return
        except Exception:
            return

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    assert seen and seen[-1].get("type") == kind, f"no {kind}: {[m.get('type') for m in seen]}"
    return seen


def _replay_of(ws, sid):
    """Frames up to and including the live_replay of `sid` (the auto-load sends its own pair)."""
    frames = _until(ws, "live_replay")
    while frames[-1].get("sessionId") != sid:
        frames += _until(ws, "live_replay")
    return frames


def _busy(tq, sid):
    """A turn of `sid` taken by a worker: the queue says the chat is active."""
    task = tq.add(session_id=sid, input_text="running", source="web",
                  metadata={"enqueue_user_scope_id": BOB})
    assert tq.get(timeout=0.0, worker_id="w1") is not None
    return task


def _record(server, sid):
    for ev in _events_for(sid):
        server.manager.live_view.record(sid, dict(ev, sessionId=sid))


def test_load_session_sends_history_then_one_replay(world, _fresh_queue):
    """MUTATION: send the replay before the history_update - red."""
    server = world
    task = _busy(_fresh_queue, OLDER)
    server.manager.live_view.set_prompt(OLDER, task.turn_id,
                                        {"role": "user", "content": "what now?",
                                         "timestamp": "2999-01-01T00:00:00"}, owner=BOB)
    _record(server, OLDER)
    with _connect(server, BOB, "bob") as ws:
        _replay_of(ws, SID)                       # the auto-load of the newest chat
        _send(ws, {"type": "load_session", "id": OLDER})
        frames = _replay_of(ws, OLDER)
        mine = [f for f in frames if f.get("sessionId") == OLDER
                and f.get("type") in ("history_update", "live_replay")]
        assert [f["type"] for f in mine] == ["history_update", "live_replay"]
        history, replay = mine
        assert history["live"] is True and history["isActive"] is True
        assert history["messages"][-1] == {"role": "user", "content": "what now?",
                                           "timestamp": "2999-01-01T00:00:00",
                                           "turnId": task.turn_id}
        assert [e["type"] for e in replay["events"]] == list(LIVE_TYPES)
        assert all(e["sessionId"] == OLDER for e in replay["events"])


def test_a_finished_turn_is_not_replayed_and_not_live(world):
    """The queue says idle: the turn's events and its prompt stay out; the worker view stays."""
    server = world
    server.manager.live_view.set_prompt(OLDER, "t1", {"role": "user", "content": "q"})
    _record(server, OLDER)
    with _connect(server, BOB, "bob") as ws:
        _replay_of(ws, SID)
        _send(ws, {"type": "load_session", "id": OLDER})
        frames = _replay_of(ws, OLDER)
        history = [f for f in frames if f.get("type") == "history_update"
                   and f.get("sessionId") == OLDER][-1]
        assert history["live"] is False and history["isActive"] is False
        assert history["messages"][-1]["content"] == "earlier answer"
        assert [e["type"] for e in frames[-1]["events"]] == ["coder_state", "subagent_update"]


def test_another_account_gets_neither_history_nor_replay(world, _fresh_queue):
    """Rule 4.4: Alice asks for Bob's running chat by id.
    MUTATION: send the replay before the ownership gate - red."""
    server = world
    _busy(_fresh_queue, OLDER)
    server.manager.live_view.set_prompt(OLDER, "t1", {"role": "user", "content": "bob's secret"})
    _record(server, OLDER)
    with _connect(server, ALICE, "alice") as ws:
        first = _until(ws, "live_replay")          # her own (new) chat
        assert all(f.get("sessionId") != OLDER for f in first)
        _send(ws, {"type": "load_session", "id": OLDER})
        _send(ws, {"type": "get_sessions"})
        frames = _until(ws, "session_list")
        assert {"type": "error", "code": "access_denied", "message": "Access denied",
                "command": "load_session"} in frames
        leaked = [f for f in frames if f.get("type") in ("history_update", "live_replay")
                  or f.get("sessionId") == OLDER]
        assert leaked == [], leaked
        assert "bob's secret" not in json.dumps(frames)


def test_the_auto_load_sends_the_pair_marked(world, _fresh_queue):
    """MUTATION: no autoLoad on the connect-time history_update - red; no replay there - red."""
    server = world
    _busy(_fresh_queue, SID)
    _record(server, SID)
    with _connect(server, BOB, "bob") as ws:
        frames = _until(ws, "live_replay")
        pair = [f for f in frames if f.get("type") in ("history_update", "live_replay")]
        assert [(f["type"], f["sessionId"]) for f in pair] == [("history_update", SID),
                                                               ("live_replay", SID)]
        assert pair[0]["autoLoad"] is True and pair[0]["live"] is True


@contextlib.contextmanager
def _asking(sid, tool):
    """The chat `sid` waits for an answer about `tool`; yields the question's frame."""
    from vaf.core import confirmation_store as store
    gate = store.open_gate(sid, {"type": "gate_required", "tool": tool, "reason": "because"})
    assert gate
    try:
        yield store.pending_confirmation(sid)
    finally:
        store.answer_confirmation(sid, "cancel", gate_id=gate)
        store._pending.pop(sid, None)


def test_an_open_question_comes_with_the_chat_at_connect(world, _fresh_queue):
    """A page that connects while its chat waits for an answer is asked right away, behind the
    transcript and the live record, without a second load; `load_session` brings the same frame.
    MUTATIONS: no question at connect; the question before the history - red."""
    server = world
    _busy(_fresh_queue, SID)
    with _asking(SID, "send_note") as question, _connect(server, BOB, "bob") as ws:
        frames = _until(ws, "gate_required")
        kinds = [f["type"] for f in frames if f["type"] in ("history_update", "live_replay",
                                                              "gate_required")]
        assert kinds == ["history_update", "live_replay", "gate_required"]
        assert frames[-1] == question and question["sessionId"] == SID
        _send(ws, {"type": "load_session", "id": SID})
        assert _until(ws, "gate_required")[-1] == question


def test_no_account_gets_another_accounts_open_question(world, _fresh_queue):
    """Alice connects and asks for Bob's chat while it waits for his answer; Bob, whose newest
    chat is another one, gets no question of the older chat either.
    MUTATION: send whatever question is open - red."""
    server = world
    with _asking(OLDER, "send_note"):
        for scope, name in ((ALICE, "alice"), (BOB, "bob")):
            with _connect(server, scope, name) as ws:
                frames = _until(ws, "live_replay")
                if name == "alice":
                    _send(ws, {"type": "load_session", "id": OLDER})
                _send(ws, {"type": "get_sessions"})
                frames += _until(ws, "session_list")
                assert not [f for f in frames if f["type"] == "gate_required"], name


def test_an_empty_record_still_sends_one_empty_replay(world):
    """The page draws a running chat's transcript together with its replay, so the replay
    always comes, empty when nothing is on record."""
    server = world
    with _connect(server, BOB, "bob") as ws:
        _replay_of(ws, SID)
        _send(ws, {"type": "load_session", "id": OLDER})
        frames = _replay_of(ws, OLDER)
        replays = [f for f in frames if f.get("type") == "live_replay"]
        assert replays == [{"type": "live_replay", "sessionId": OLDER, "events": []}]


def test_a_running_turns_prompt_is_kept_as_typed(world, _fresh_queue):
    """The chat frame's text as typed, never the editor block the server prepends for the model.
    MUTATION: record the prompt from the editor-prefixed content - red."""
    server = world
    with _connect(server, BOB, "bob") as ws:
        _replay_of(ws, SID)
        _send(ws, {"type": "chat", "content": "fix the intro", "sessionId": OLDER,
                   "editorDocument": {"name": "Draft", "content": "Once upon a time"}})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not _fresh_queue.is_busy_for_session(OLDER):
            time.sleep(0.02)
        assert _fresh_queue.is_busy_for_session(OLDER)
        _send(ws, {"type": "load_session", "id": OLDER})
        frames = _until(ws, "history_update")
        while frames[-1].get("sessionId") != OLDER:
            frames = _until(ws, "history_update")
        history = frames[-1]
        prompt = history["messages"][-1]
        assert prompt["role"] == "user" and prompt["content"] == "fix the intro"
        assert history["live"] is True


def test_deleting_or_hiding_a_chat_forgets_its_record():
    """Source pin: the record goes with the chat."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    delete = src[src.index('elif type == "delete_session":'):src.index('elif type == "hide_session":')]
    hide = src[src.index('elif type == "hide_session":'):src.index('elif type == "new_session":')]
    assert "manager.live_view.forget(sid)" in delete
    assert "manager.live_view.forget(sid)" in hide
    # A forgotten credential is replaced in the record (the listener), and the forget repaint
    # no longer drops every queued prompt of the chat.
    forget = src[src.index("def _refresh_after_forget("):src.index("def _send_to_chat_viewers(")]
    assert "drop_prompt" not in forget


def test_the_record_is_a_forget_sink(monkeypatch):
    """A value the agent stores mid-turn (forget_secrets.forget) leaves the record at once, and a
    later event of the chat is scrubbed on write. MUTATION: no forget listener - red."""
    from vaf.core import forget_secrets
    monkeypatch.setattr(forget_secrets, "_by_session", {})
    m = _fresh_manager()
    secret = "ftp-pass-0123456789"
    m.live_view.set_prompt("A", "t1", {"role": "user", "content": f"the password is {secret}"},
                           owner="bob")
    m.record_live("A", {"type": "tool_update", "subType": "end", "toolId": "c1", "data": secret})
    forget_secrets.forget({"FTP_PASS": secret}, session_id="A")
    m.record_live("A", {"type": "agent_message_update", "content": f"stored {secret}", "turnId": "t1"})
    out = json.dumps(m.live_view.snapshot("A", active=True, owner="bob"))
    assert secret not in out and out.count("[FTP_PASS]") == 3


def test_an_ended_turn_not_yet_stored_is_shown_ended(world, _fresh_queue):
    """The runner sends message_complete and saves the chat later; the queue still says busy
    in between. A chat opened in that window shows the prompt, the answer and the end.
    MUTATION: clear the turn on message_complete again - red."""
    server = world
    task = _busy(_fresh_queue, OLDER)
    led = server.manager.live_view
    led.set_prompt(OLDER, task.turn_id, {"role": "user", "content": "the question"}, owner=BOB)
    led.record(OLDER, {"type": "agent_message_update", "content": "the answer", "round": 1,
                       "turnId": task.turn_id, "sessionId": OLDER})
    led.record(OLDER, {"type": "message_complete", "content": "the answer",
                       "turnId": task.turn_id, "sessionId": OLDER})
    with _connect(server, BOB, "bob") as ws:
        _replay_of(ws, SID)
        _send(ws, {"type": "load_session", "id": OLDER})
        frames = _replay_of(ws, OLDER)
        history = [f for f in frames if f.get("type") == "history_update"
                   and f.get("sessionId") == OLDER][-1]
        assert history["messages"][-1]["content"] == "the question"
        assert [e["type"] for e in frames[-1]["events"]] == ["agent_message_update", "message_complete"]


def test_a_stored_prompt_is_recognised_by_its_turn_not_its_text():
    """Two identical questions queued in a row are two turns: the stored first one must not
    hide the second. MUTATION: match by text again - red."""
    import vaf.harness.web_server as server
    from vaf.core.session import TURN_ID_KEY, Message, Session
    s = Session(id="x", name="x")
    s.messages = [Message(role="user", content="again?", metadata={TURN_ID_KEY: "t1"}),
                  Message(role="assistant", content="yes", metadata={TURN_ID_KEY: "t1"})]
    prompts = [{"role": "user", "content": "again?", "turnId": "t1"},
               {"role": "user", "content": "again?", "turnId": "t2"}]
    assert server._unstored_prompts(prompts, s) == [prompts[1]]


# ── the readers pass the owner, the stream event names its turn ────────────────────────────

@pytest.mark.parametrize("reader", ["history", "replay"])
def test_each_reader_refuses_a_record_kept_for_another_account(monkeypatch, reader, _fresh_queue):
    """A record stamped for Bob on a chat that now belongs to Alice (the id was freed and
    claimed). Each of the two readers is asked on its own, because the first one drops the
    record: tested together, the second would never see it.
    MUTATION: drop owner= from _look_at_turns, which both ask - red twice."""
    import vaf.harness.web_server as server
    from vaf.core.session import Session
    sid = "web-chat-0099"
    led = LiveViewLedger(owner_of=lambda s: BOB)
    monkeypatch.setattr(server.manager, "live_view", led)
    _busy(_fresh_queue, sid)
    led.set_prompt(sid, "t1", {"role": "user", "content": "bob's prompt"}, owner=BOB)
    led.record(sid, {"type": "coder_state", "code": "bob's code"})
    loaded = Session(id=sid, name="Alices Chat")
    loaded.metadata["user_scope_id"] = ALICE
    if reader == "history":
        out = server._live_history_update(loaded, sid)
    else:
        stored = server._Stored(loaded, sid)
        with led.keep_leaving(sid, ALICE) as kept:
            out = server._live_view_text(stored, server._Look(True, {"events": []}), kept)
    assert "bob's" not in json.dumps(out)


def test_tool_update_names_its_turn(monkeypatch):
    """MUTATION: drop turnId from emit_tool_update - red."""
    import vaf.harness.web_interface as wi_mod
    m = _fresh_manager()
    sent = []
    monkeypatch.setattr(m, "_push_session_update", lambda sid, data: sent.append(data))
    monkeypatch.setattr(wi_mod, "_current_turn_id", lambda: "t7")
    m.emit_tool_update("start", "read_file", "c1", data="{}", session_id="A")
    assert sent[0]["turnId"] == "t7"


def test_a_dropped_message_is_not_replayed_while_a_later_turn_runs(world, monkeypatch):
    """Two messages wait, a Stop drops them, and the chat's next message runs: a view that
    opens the chat then gets that prompt alone. MEASURED BEFORE: the dropped prompts stood in
    the replay as unanswered messages. The listener hears the real queue. MUTATION: announce
    no dropped turn (`stop_chat`) - red."""
    import vaf
    from vaf.core import agent_events
    from vaf.core.session import SessionManager
    from vaf.core.task_queue import TaskQueue
    from vaf.harness import web_interface
    server = world
    monkeypatch.setattr(TaskQueue, "_instance", None)
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: server.manager)
    queue = TaskQueue()

    def _ask(text):
        task = queue.add(SID, text)
        server.manager.live_view.set_prompt(SID, task.turn_id, server._prompt_entry(
            text, "2026-01-01T10:00:00", []), owner=BOB)
        return task
    _ask("one dropped")
    _ask("two dropped")
    assert vaf.stop_session(SID)["dropped"] == 2
    four = _ask("four")
    assert queue.get(timeout=0, worker_id="w1") is four
    loaded = SessionManager(storage_dir=str(server.session_mgr.storage_dir)).load(SID)
    shown = server._live_history_update(loaded, SID)["messages"]
    assert [m["content"] for m in shown if m.get("turnId")] == ["four"]
    queue.task_done(worker_id="w1")
    assert not [m for m in server._live_history_update(loaded, SID)["messages"] if m.get("turnId")]


def test_a_stored_question_keeps_naming_its_turn(world, monkeypatch):
    """The runner stores a turn's messages before the turn leaves the queue, so for a while the
    question is no waiting prompt any more although the queue still holds its turn. A client
    that opens the chat then finds its message by the turn: the stored question names it, also
    when no answer is stored beside it. MEASURED BEFORE: only the answer named the turn. The
    stored turn is over for this view, so the chat is not active by it. MUTATION: project
    `turnId` for the answer alone - red."""
    from vaf.core.session import TURN_ID_KEY, Message
    from vaf.core.task_queue import TaskQueue
    server = world
    monkeypatch.setattr(TaskQueue, "_instance", None)
    queue = TaskQueue()
    task = queue.add(SID, "still running?")
    server.manager.live_view.set_prompt(SID, task.turn_id, server._prompt_entry(
        "still running?", "2026-01-01T10:00:00", []), owner=BOB)
    queue.get(timeout=0, worker_id="w1")
    loaded = server.session_mgr.load(SID)
    loaded.messages.append(Message(role="user", content="still running?",
                                   metadata={TURN_ID_KEY: task.turn_id}))
    frame = server._live_history_update(loaded, SID)
    assert queue.is_busy_for_session(SID)
    assert frame["isActive"] is False and frame["live"] is False
    named = [(m["role"], m["content"]) for m in frame["messages"]
             if m.get("turnId") == task.turn_id]
    assert named == [("user", "still running?")]


def test_a_refused_turn_stores_its_turn_id(tmp_path, monkeypatch):
    """The refused turn's question is stored too; with its turn id the record's prompt is
    recognised as stored. MUTATION: store it without the turn id - red."""
    import types
    from vaf.core import headless_runner as hr
    from vaf.core.session import TURN_ID_KEY, SessionManager
    monkeypatch.setattr("vaf.harness.web_interface.get_web_interface", lambda: types.SimpleNamespace(
        emit_agent_message=lambda *a, **k: None, emit_message_complete=lambda *a, **k: None))
    mgr = SessionManager(storage_dir=str(tmp_path))
    task = types.SimpleNamespace(session_id="green123456", input_text="hello", turn_id="t5",
                                 metadata={"username": "alice", "user_scope_id": "ab12cd34"})
    hr.refuse_turn_without_backend(task, "no model", mgr)
    asked = [m for m in mgr.load("green123456").messages if m.role == "user"][0]
    assert asked.metadata[TURN_ID_KEY] == "t5"


# ── the socket says whose it is ──────────────────────────────────────────────────

def test_the_first_frame_names_the_connections_account(world):
    """A reconnecting page compares this with its first connect and reloads on a change.
    MUTATION: drop accountId from the frame - red; send it after the initial state - red."""
    server = world
    with _connect(server, BOB, "bob") as ws:
        first = ws.receive_json()
        assert first["type"] == "auth_state" and first["accountId"] == BOB
    with _connect(server, ALICE, "alice") as ws:
        first = ws.receive_json()
        assert first["type"] == "auth_state" and first["accountId"] == ALICE


# ── the protocol's gate, through the real /ws handler ──────────────────────────────────────

def test_the_first_frame_names_the_protocol_version(world):
    """Every connection opens with `auth_state`, and it carries the registry's version.
    MUTATION: drop `protocolVersion` from the greeting - red."""
    from vaf.harness import ws_protocol
    with _connect(world, BOB, "bob") as ws:
        first = ws.receive_json()
    assert first["type"] == "auth_state"
    assert first["protocolVersion"] == ws_protocol.PROTOCOL_VERSION == 1


def test_a_malformed_or_unknown_frame_is_answered_and_the_socket_stays(world):
    """Text that is no JSON, JSON nested past the parser's limit, JSON that is no object: one
    `bad_frame` each. An object whose type is a list, missing, or not registered: one
    `unknown_type` each. In that order, nothing of the frame echoed, and the next command is
    answered as always. MUTATION: remove the gate (silence, and `[1]` closes the socket) - red;
    test `type in CLIENT_TYPES` without the string check (the list type closes the socket) -
    red."""
    with _connect(world, BOB, "bob") as ws:
        _replay_of(ws, SID)                       # the auto-load's pair
        for raw in ("not json", "[1]", "[" * 100000, json.dumps({"type": ["chat"]}), "{}",
                    json.dumps({"type": "no_such_probe"})):
            ws.send_text(raw)
        _send(ws, {"type": "get_sessions"})
        frames = _until(ws, "session_list")
    errors = [f for f in frames if f.get("type") == "error"]
    assert [e["code"] for e in errors] == ["bad_frame"] * 3 + ["unknown_type"] * 3, errors
    assert all(set(e) == {"type", "code", "message"} for e in errors), errors
    assert "no_such_probe" not in json.dumps(errors)


# ── a refused command of another account's chat is answered ────────────────────────────────

ALICE_CHAT = "web-chat-0040"


@pytest.fixture
def recorders(world, monkeypatch, tmp_path):
    """Every side effect the five commands can have, recorded instead of done: a stop, a gate
    answer, a browser lease started or stopped, a cancel flag written. Alice owns one chat of
    her own on disk, with one learning task; Bob's chat has another."""
    import vaf
    import vaf.core.browser_interactive as browser_interactive
    import vaf.core.session as session_mod
    import vaf.core.subagent_ipc as subagent_ipc
    import vaf.tools.learn_job as learn_job

    mine = world.session_mgr.new(name="Alices Chat", user_scope_id=ALICE)
    mine.id = ALICE_CHAT
    mine.messages = [session_mod.Message(role="user", content="hi")]
    world.session_mgr.save(mine)
    calls = {"stop": [], "answer": [], "lease": [], "cancel": []}

    def _stop(session_id, include_subagents=False):
        calls["stop"].append(session_id)
        return {"dropped": 0, "killed": 0, "subagents_kept": 0}

    def _answer(session_id, decision, gate_id=None):
        calls["answer"].append((session_id, decision, gate_id))
        return True

    def _manager(*args, **kwargs):
        calls["lease"].append(args)
        raise AssertionError("a browser manager was asked for")

    def _flag(task_id):
        calls["cancel"].append(task_id)
        return tmp_path / f"{task_id}.cancel"

    class _Task:
        def __init__(self, task_id):
            self.task_id = task_id

    class _Ipc:
        def get_active_tasks(self, session_id=None):
            return {OLDER: [_Task("learn-bob")], ALICE_CHAT: [_Task("learn-alice")]}.get(session_id, [])

    monkeypatch.setitem(vars(vaf), "stop_session", _stop)
    monkeypatch.setitem(vars(vaf), "answer_confirmation", _answer)
    monkeypatch.setattr(browser_interactive, "get_manager_for_scope", _manager)
    monkeypatch.setattr(browser_interactive, "get_manager_for_stop", _manager)
    monkeypatch.setattr(learn_job, "cancel_flag_path", _flag)
    monkeypatch.setattr(subagent_ipc, "get_ipc", lambda: _Ipc())
    return calls


def _answers_to(ws, frame):
    """The error frames that answer `frame`: everything up to the session_list a following
    get_sessions brings, so a command that answers nothing returns an empty list."""
    _send(ws, frame)
    _send(ws, {"type": "get_sessions"})
    return [f for f in _until(ws, "session_list") if f.get("type") == "error"]


def _denied(command):
    return [{"type": "error", "code": "access_denied", "message": "Access denied",
             "command": command}]


@pytest.mark.parametrize("frame", [
    {"type": "stop_generation", "sessionId": OLDER},
    {"type": "gate_response", "decision": "allow_once", "gate_id": "g-1", "sessionId": OLDER},
    {"type": "browser_interactive_start", "sessionId": OLDER},
    {"type": "browser_interactive_stop", "sessionId": OLDER},
    {"type": "learn_document_cancel", "sessionId": OLDER, "taskId": "learn-bob"},
], ids=lambda f: f["type"])
def test_a_command_for_another_accounts_chat_is_refused_out_loud(world, recorders, frame):
    """Alice names Bob's chat: exactly one access_denied that names her command, and nothing of
    Bob's chat changes (no stop, no gate answered, no browser lease, no cancel flag).
    MUTATION: drop one of the five new sends - red (no frame); send it before the ownership
    check - red (the own-chat controls below get one too)."""
    with _connect(world, ALICE, "alice") as ws:
        _until(ws, "live_replay")
        assert _answers_to(ws, frame) == _denied(frame["type"])
    assert recorders == {"stop": [], "answer": [], "lease": [], "cancel": []}


def test_her_own_chat_is_stopped_and_answered_without_an_error(world, recorders):
    """The controls: the same commands for her own chat do what they do and send no error.
    MUTATION: send the refusal before the ownership check - red."""
    with _connect(world, ALICE, "alice") as ws:
        _until(ws, "live_replay")
        assert _answers_to(ws, {"type": "stop_generation", "sessionId": ALICE_CHAT}) == []
        assert _answers_to(ws, {"type": "gate_response", "decision": "allow_once",
                                "gate_id": "g-1", "sessionId": ALICE_CHAT}) == []
        assert _answers_to(ws, {"type": "learn_document_cancel", "sessionId": ALICE_CHAT,
                                "taskId": "learn-alice"}) == []
    assert recorders["stop"] == [ALICE_CHAT]
    assert recorders["answer"] == [(ALICE_CHAT, "allow_once", "g-1")]
    assert recorders["cancel"] == ["learn-alice"]


def _texts_until(ws, kind, timeout=10.0):
    """The frames up to and including the first of `kind`, as the text the socket carried."""
    seen = []

    def read():
        try:
            while True:
                text = ws.receive_text()
                seen.append(text)
                if json.loads(text).get("type") == kind:
                    return
        except Exception:
            return

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    assert seen and json.loads(seen[-1]).get("type") == kind, f"no {kind}: {seen}"
    return seen


def test_the_browser_lease_reply_keeps_its_bytes_and_its_receiver(world, recorders,
                                                                   monkeypatch):
    """The server's direct reply to a browser start and stop: the frame type, the chat, then
    the lease state the manager answered, byte for byte, to the asking connection only.
    MUTATIONS: spread `**_bi_result` before `"sessionId"` - red; answer a full pool with
    `lease_state("busy", "pool-exhausted")` - red; send the reply to every connection - red
    (Bob gets one)."""
    import vaf.core.browser_interactive as browser_interactive
    from vaf.core.browser_pool import PoolExhausted

    class _Full:
        def start(self, *args, **kwargs):
            raise PoolExhausted("no dedicated instance")

    class _Held:
        def stop(self, reason, requester_scope=None):
            return browser_interactive.lease_state("busy", "not_owner")

    monkeypatch.setattr(browser_interactive, "get_manager_for_scope", lambda scope: _Full())
    monkeypatch.setattr(browser_interactive, "get_manager_for_stop",
                        lambda scope, sid=None: _Held())
    from starlette.testclient import TestClient
    import jwt

    def token(scope, name):
        return jwt.encode({"type": "access", "is_2fa_verified": True,
                           "sub": name, "user_scope_id": scope, "username": name,
                           "role": "user"}, "s" * 32, algorithm="HS256")
    client = TestClient(shared_app(), client=("127.0.0.1", 40002))
    with client.websocket_connect(f"/ws?token={token(BOB, 'bob')}") as bob, \
            client.websocket_connect(f"/ws?token={token(ALICE, 'alice')}") as ws:
        _until(bob, "live_replay")
        _until(ws, "live_replay")
        _send(ws, {"type": "browser_interactive_start", "sessionId": ALICE_CHAT})
        _send(ws, {"type": "browser_interactive_stop", "sessionId": ALICE_CHAT})
        _send(ws, {"type": "get_sessions"})
        frames = _texts_until(ws, "session_list")
        _send(bob, {"type": "get_sessions"})
        bobs = _texts_until(bob, "session_list")
    replies = [text for text in frames if '"browser_interactive_state"' in text]
    assert replies == [
        '{"type":"browser_interactive_state","sessionId":"web-chat-0040","status":"busy",'
        '"reason":"pool_exhausted","saving":false,"streamPath":""}',
        '{"type":"browser_interactive_state","sessionId":"web-chat-0040","status":"busy",'
        '"reason":"not_owner","saving":false,"streamPath":""}',
    ]
    assert not [text for text in bobs if "browser_interactive" in text], bobs
    assert recorders["lease"] == []


def test_learn_cancel_says_what_was_wrong_and_tells_nothing_about_other_tasks(world, recorders):
    """Without a taskId: invalid_command. A task of another chat, and one that does not exist,
    named for her own chat: the same access_denied, so the answer tells her nothing about Bob's
    task ids. MUTATION: answer a missing task `not_found` - red; leave out the taskId check -
    red."""
    with _connect(world, ALICE, "alice") as ws:
        _until(ws, "live_replay")
        assert _answers_to(ws, {"type": "learn_document_cancel", "sessionId": ALICE_CHAT}) == [
            {"type": "error", "code": "invalid_command", "message": "A taskId is required",
             "command": "learn_document_cancel"}]
        foreign = _answers_to(ws, {"type": "learn_document_cancel", "sessionId": ALICE_CHAT,
                                   "taskId": "learn-bob"})
        missing = _answers_to(ws, {"type": "learn_document_cancel", "sessionId": ALICE_CHAT,
                                   "taskId": "learn-nobody"})
        assert foreign == missing == _denied("learn_document_cancel")
    assert recorders["cancel"] == []


def test_a_failed_artifact_save_answers_failed(world, monkeypatch):
    """A save that fails on the server is answered with ONE coded error naming its command
    and the chat it was for (a page saves for chats it has left), and no echo; a save that works still echoes; another account's save is refused before
    anything is written. MUTATION: drop the new answer - red (no error frame); broadcast
    before the save - red (an echo of the failed code); answer `failed` before the ownership
    check - red (Alice gets `failed`); drop the chat from either answer - red."""
    server = world
    real_save = server.session_mgr.save
    saves = []

    def _broken(session, **kw):
        saves.append("broken")
        raise OSError("disk full")
    with _connect(server, BOB, "bob") as ws:
        _replay_of(ws, SID)
        monkeypatch.setattr(server.session_mgr, "save", _broken)
        _send(ws, {"type": "artifact_edit", "sessionId": SID, "file": "a.py", "code": "lost",
                   "source": "web"})
        frames = _until(ws, "error")
        assert [f for f in frames if f.get("type") == "error"] == [
            {"type": "error", "code": "failed", "message": "The artifact could not be saved",
             "command": "artifact_edit", "sessionId": SID}]
        monkeypatch.setattr(server.session_mgr, "save", real_save)
        _send(ws, {"type": "artifact_edit", "sessionId": SID, "file": "a.py", "code": "kept",
                   "source": "web"})
        frames += _until(ws, "artifact_update")
        echoes = [f for f in frames if f.get("type") == "artifact_update"]
        assert [e["code"] for e in echoes] == ["kept"], echoes
        assert [f for f in frames if f.get("type") == "error"][1:] == []
    assert saves == ["broken"]
    stored = server.session_mgr.load(SID, repoint=False)
    assert stored.get_provider_state("artifact")["code"] == "kept"

    with _connect(server, ALICE, "alice") as ws:
        _until(ws, "live_replay")
        monkeypatch.setattr(server.session_mgr, "save", _broken)
        _send(ws, {"type": "artifact_edit", "sessionId": SID, "file": "a.py", "code": "hers"})
        frames = _until(ws, "error")
        assert [f for f in frames if f.get("type") == "error"] == [
            {"type": "error", "code": "access_denied", "message": "Access denied",
             "command": "artifact_edit", "sessionId": SID}]
    assert saves == ["broken"]
