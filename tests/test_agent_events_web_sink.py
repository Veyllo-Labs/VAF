# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's web interface as a listener of the event port: what it maps, where it delivers, and
that every frame is byte for byte the one the engine's direct call produced before.

The frames are compared against the OLD path itself, not against a written expectation: the
same manager method the engine used to call (`emit_tool_update`, `_push_session_update`,
`push_update_to_user`, `push_update`, `broadcast_to_user`) is called with the same arguments, and the text a subscribed socket
receives is compared key by key and in order. Driven through a real manager with a live loop
on its own thread and sockets that keep the raw text they were sent.
"""
import ast
import asyncio
import contextvars
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.harness.web_interface as web_interface
# Imported here, before any fixture patches get_web_interface: the server module binds its
# `manager` to the manager singleton at its first import, and a first import inside a test
# that replaced the getter would bind it to that test's fake for every later test.
import vaf.harness.web_server as web_server
from vaf.core import agent_events

from _value_types import assert_conforms

CHAT_A = "web-chat-a"
CHAT_B = "web-chat-b"
ALICE = "ab12cd34-0000-4000-8000-00000000000a"
BOB = "ab12cd34-0000-4000-8000-00000000000b"


class _Sock:
    def __init__(self):
        self.raw = []

    async def send_text(self, text):
        self.raw.append(text)


@pytest.fixture
def web(monkeypatch):
    """A fresh manager with a running loop, served as THE manager, and only the web
    listener on the process list."""
    m = object.__new__(web_interface.WebInterfaceManager)
    m.initialized = False
    m.__init__()
    loop = asyncio.new_event_loop()
    # Yielded only once the loop runs: a publish before that would find the loop not
    # running, and the manager drops a loop that is not running.
    running = threading.Event()
    loop.call_soon(running.set)
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    assert running.wait(5), "the dispatch loop did not start"
    m._server_loop = loop
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: m)
    monkeypatch.setattr(m, "room_route_for_session", lambda sid: None)
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    socks = {}
    for name, session, user in (("a", CHAT_A, ALICE), ("b", CHAT_B, BOB),
                                ("a2", CHAT_B, ALICE)):
        sock = _Sock()
        m.active_connections.append(sock)
        m.subscribe_to_session(sock, session)
        m.set_connection_user(sock, user)
        socks[name] = sock
    m.socks = socks
    yield m
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()


def _drain(m):
    """Wait until everything scheduled on the manager's loop so far has run."""
    asyncio.run_coroutine_threadsafe(asyncio.sleep(0), m._server_loop).result(5)
    time.sleep(0.02)
    asyncio.run_coroutine_threadsafe(asyncio.sleep(0), m._server_loop).result(5)


def _take(m):
    _drain(m)
    out = {name: list(s.raw) for name, s in m.socks.items()}
    for s in m.socks.values():
        s.raw.clear()
    return out


def _agent(**attrs):
    base = {"current_session_id": CHAT_A, "_current_user_scope_id": ALICE}
    base.update(attrs)
    return SimpleNamespace(**base)


def _pairs(raw):
    return json.loads(raw, object_pairs_hook=list)


# ── registration ────────────────────────────────────────────────────────────────

def test_the_sink_is_registered_once_at_import():
    """MUTATION: register a bound method in the manager's __init__ instead - red."""
    import vaf
    listeners = agent_events._listeners
    assert listeners.count(web_interface._deliver_agent_event) == 1
    assert web_interface.add_event_listener is vaf.add_event_listener
    source = web_interface.__file__
    with open(source, encoding="utf-8") as fh:
        text = fh.read()
    assert "from vaf import add_event_listener" in text


# ── mapping ─────────────────────────────────────────────────────────────────────

def _recorder(monkeypatch, loop=True):
    """A manager that records what it is asked to do: in the server process (``loop``), or
    in one without a server loop, where a file frame is posted instead."""
    calls = []
    fake = SimpleNamespace(
        emit_tool_update=lambda *a, **k: calls.append(("emit_tool_update", a, k)),
        _push_session_update=lambda sid, data: calls.append(("_push_session_update", sid, data)),
        push_update_to_user=lambda uid, data: calls.append(("push_update_to_user", uid, data)),
        push_update=lambda data: calls.append(("push_update", data)),
        broadcast=lambda data: calls.append(("broadcast", data)),
        # The room the tests prove: ROOM_PROVEN has a tenant, any other room has none.
        room_audience=_room_audience,
        _server_loop=object() if loop else None,
    )
    fake._get_dispatch_loop = lambda: fake._server_loop
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: fake)
    monkeypatch.setattr("vaf.core.session.record_created_file",
                        lambda sid, path, entry=None: calls.append(("record", sid, path, entry)))
    import requests
    monkeypatch.setattr(requests.Session, "post", lambda self, url, json=None, timeout=None: calls.append(
        ("post", url, json, timeout)))
    return calls


ROOM_PROVEN = "room-7"


def _room_audience(room):
    """`WebInterfaceManager.room_audience` for the proven room: the account producing the
    line while its own room turn runs (the event's stamp, `_LISTENER_ROUTE`), else the room's
    owner, Alice. Any other room cannot be proven."""
    if room != ROOM_PROVEN:
        return None
    turn_room, acting = web_interface._LISTENER_ROUTE.get() or (None, None)
    if str(turn_room or "").strip() == room and str(acting or "").strip():
        return str(acting).strip()
    return ALICE


def _event(event_type, data, session_id=CHAT_A, user_scope_id=ALICE, room_id=None):
    return agent_events.AgentEvent(event_type, data, session_id, user_scope_id, "t1", None,
                                   room_id, "chat", False)


_FILE = {"filePath": "/home/user/VAF_Projects/ab12cd34/web-chat-a/out.csv", "title": "out.csv",
         "turnId": "t1", "toolId": "c1"}
_DOC = {"filePath": "/home/user/VAF_Projects/ab12cd34/web-chat-a/report.md",
        "title": "report.md", "openMode": "editor"}


def test_the_sink_maps_exactly_the_framework_vocabulary(monkeypatch):
    """The listener maps `vaf.UI_EVENT_TYPES` and nothing else: the seventeen UI and signal
    types, a delivered sub-agent result's output block, the narration line, the ten live views,
    the seven of the chat turn, the ten session view commands, the two of a model download and
    a turn leaving the task queue. The set is the framework's, imported: web_interface.py
    holds no list of event names of its own beside its routing classes.
    MUTATION: put the literal union back in web_interface.py and filter by it without
    `tool_update` - red; remove one type from `_VIEW_COMMAND_FRAMES`, or send context_status
    with its keys reordered - red."""
    import ast
    from pathlib import Path

    import vaf
    from vaf.core.progress import VAF_LIVE_VIEW_TYPES
    turn = {"agent_message_update", "agent_message_append", "clear_last_assistant",
            "message_complete", "stats", "model_state", "status_update"}
    views = {"workflow_start", "workflow_update", "workflow_output_stream", "workflow_done",
             "workflow_created", "workflows_list", "sidebar_documents_set", "editor_apply_edit",
             "cursor_animation", "subagent_output_stream"}
    assert web_interface._VIEW_COMMAND_FRAMES == frozenset(views)
    assert vaf.UI_EVENT_TYPES == frozenset({
        "tool_update", "context_status", "context_checkpoint", "real_context_payload",
        "cross_chat_hints", "file_created", "document_ready",
        "inbox_changed", "rooms_changed", "calendar_changed", "app_room_changed",
        "notification", "speaker_confirm_pending", "rag_results", "memory_learning",
        "session_unread", "outbound_held", "subagent_output", "new_log",
        "model_download_progress", "model_download_done", "turn_left_queue",
        "coder_output"}) | (VAF_LIVE_VIEW_TYPES | turn | views)
    assert len(vaf.UI_EVENT_TYPES) == 50
    assert web_interface.UI_EVENT_TYPES is vaf.UI_EVENT_TYPES
    # No module-level set or list of event names in the listener beyond its routing classes,
    # the largest of which names ten: a second copy of the vocabulary (the 22 literal names
    # this replaced) is what the facade name exists to remove. A map from a type to what it
    # needs (`_REQUIRED_FIELD`) is routing data, not a list of types, and is not counted.
    tree = ast.parse(Path(web_interface.__file__).read_bytes())
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        values = {e.value for c in ast.walk(node.value) if isinstance(c, (ast.Set, ast.List, ast.Tuple))
                  for e in c.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        assert len(values & vaf.UI_EVENT_TYPES) <= 12, (
            f"web_interface.py:{node.lineno} lists event names of its own; filter by "
            "vaf.UI_EVENT_TYPES instead")
    assert web_interface._ACCOUNT_FRAMES == frozenset({
        "real_context_payload", "cross_chat_hints", "inbox_changed", "rooms_changed",
        "calendar_changed", "app_room_changed", "notification", "speaker_confirm_pending",
        "rag_results"})
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    for slot_type in ("round_start", "tool_start", "tool_end", "gate_bypassed", "llm_start",
                      "llm_end", "something_new", "file_changed", "document_opened"):
        deliver(_event(slot_type, dict(_FILE)))
    assert calls == []
    deliver(_event("tool_update", {"subType": "end", "toolId": "c1", "name": "read_file",
                                   "data": "ok", "aborted": "stopped"}))
    deliver(_event("context_status", {"stats": {"tokens": 1}}))
    deliver(_event("context_checkpoint", {"old_count": 9, "new_count": 3}, session_id=None))
    deliver(_event("real_context_payload", {"system": "s", "rag_preview": "", "history": []}))
    deliver(_event("cross_chat_hints", {"hints": []}))
    assert calls == [
        ("emit_tool_update", ("end", "read_file", "c1"),
         {"data": "ok", "session_id": CHAT_A, "aborted": "stopped"}),
        ("_push_session_update", CHAT_A, {"type": "context_status", "stats": {"tokens": 1}}),
        ("_push_session_update", None, {"type": "context_checkpoint", "old_count": 9,
                                        "new_count": 3}),
        ("push_update_to_user", ALICE, {"type": "real_context_payload", "system": "s",
                                        "rag_preview": "", "history": []}),
        ("push_update_to_user", ALICE, {"type": "cross_chat_hints", "hints": []}),
    ]
    assert [list(c[2]) for c in calls[1:]] == [
        ["type", "stats"], ["type", "old_count", "new_count"],
        ["type", "system", "rag_preview", "history"], ["type", "hints"]]
    calls.clear()
    deliver(_event("file_created", dict(_FILE)))
    deliver(_event("document_ready", dict(_DOC)))
    file_frame = {"type": "file_created", "sessionId": CHAT_A, **_FILE}
    doc_frame = {"type": "document_ready", "sessionId": CHAT_A, **_DOC}
    assert calls == [("_push_session_update", CHAT_A, file_frame),
                     ("_push_session_update", CHAT_A, doc_frame)]
    assert [list(c[-1]) for c in calls] == [
        ["type", "sessionId", "filePath", "title", "turnId", "toolId"],
        ["type", "sessionId", "filePath", "title", "openMode"]]


# ── the machine's model downloads, and a turn leaving the task queue ───────────────

_DOWNLOAD_EVENTS = (
    ("model_download_progress", {"repo_id": "org/repo", "progress_pct": 12.5,
                                 "bytes_done": 125, "bytes_total": 1000,
                                 "speed_str": "1.0 MB/s"}),
    ("model_download_done", {"success": True, "models": ["m.gguf"]}),
    ("model_download_done", {"success": False}),
)


@pytest.mark.parametrize("stamp", [(None, None), (CHAT_A, ALICE)])
def test_a_download_goes_to_every_connection(monkeypatch, stamp):
    """Machine level, like `model_state`: the frame is `{"type": t, **data}` to every
    connection, never a chat's lane, whatever the stamp says.
    MUTATION: route the download frames with `_push_session_update` - red."""
    calls = _recorder(monkeypatch)
    for event_type, data in _DOWNLOAD_EVENTS:
        web_interface._deliver_agent_event(
            _event(event_type, dict(data), session_id=stamp[0], user_scope_id=stamp[1]))
    assert calls == [("push_update", {"type": t, **data}) for t, data in _DOWNLOAD_EVENTS]
    assert [list(c[1]) for c in calls] == [["type", *data] for _, data in _DOWNLOAD_EVENTS]


def test_download_frames_are_byte_identical(web):
    """The text every socket receives for a published download event equals what the deleted
    direct push sent (`push_update({"type": t, ...})`): same sockets, keys, order and values.
    MUTATION: build the frame as {**data, "type": t} - red."""
    for event_type, data in _DOWNLOAD_EVENTS:
        web.push_update({"type": event_type, **data})
        before = _take(web)
        agent_events.publish_declared(event_type, dict(data), session_id=None)
        after = _take(web)
        assert all(len(v) == 1 for v in before.values()), "every connection gets it"
        assert after == before, (event_type, before, after)


def test_a_turn_leaving_the_queue_reaches_its_chats_connections_only(web, monkeypatch):
    """`turn_left_queue`, from the real queue: the listener first clears the turn from the
    chat's live record, then every connection subscribed to that chat gets the frame, and none
    on another chat, also not one of the same account. Without a chat it does nothing; an
    event whose data the masking withheld clears the record and sends no frame. MUTATIONS:
    put the type back into NOT_ON_THE_WIRE's branch (send nothing) - red; send it with
    `push_update` - red; send it to the owner too (TERMINAL_SESSION_EVENTS) - red; drop the
    turn id - red."""
    from vaf.core.task_queue import TaskQueue
    monkeypatch.setattr(TaskQueue, "_instance", None)
    queue = TaskQueue()
    second = _Sock()
    web.active_connections.append(second)
    web.subscribe_to_session(second, CHAT_A)
    web.set_connection_user(second, BOB)        # an administrator who watches Alice's chat
    web.socks["watcher"] = second
    left = []
    monkeypatch.setattr(web, "turn_left_queue", lambda sid, tid: left.append((sid, tid)))
    ran, dropped = queue.add(CHAT_A, "one"), queue.add(CHAT_A, "two")
    queue.get(timeout=0, worker_id="w1")
    queue.stop_chat(CHAT_A)
    queue.task_done(worker_id="w1")
    assert left == [(CHAT_A, dropped.turn_id), (CHAT_A, ran.turn_id)]
    frames = [{"type": "turn_left_queue", "turnId": task.turn_id, "dropped": gone,
               "sessionId": CHAT_A} for task, gone in ((dropped, True), (ran, False))]
    sent = _take(web)
    assert [json.loads(raw) for raw in sent["a"]] == frames
    for frame in frames:
        assert_conforms(frame)
    assert sent["watcher"] == sent["a"] and sent["b"] == [] and sent["a2"] == []
    agent_events.publish_declared("turn_left_queue", {"turnId": "t1", "dropped": True},
                                  session_id=None)
    web_interface._deliver_agent_event(_event("turn_left_queue", {}))
    assert left[2:] == [(CHAT_A, None)]
    assert _take(web) == {name: [] for name in web.socks}


@pytest.mark.parametrize("lane", ("the loop", "a posted frame", "the queue in a room turn"))
def test_a_rooms_worker_does_not_widen_it(web, monkeypatch, lane):
    """While a room's worker runs in the chat, the chat's frames go to every screen of the
    chat's owner (`room_route_for_session`). This one stays with the chat's own connections,
    pushed on the server's loop or posted by a process without one; also when a room turn
    drops the chat's messages (the thread declares the room, the registered agent runs its
    turn), because the event names no room. MUTATION: drop CHAT_ONLY_EVENTS from either lane -
    red for it."""
    monkeypatch.setattr(web, "room_route_for_session", lambda sid: (ROOM_PROVEN, ALICE))
    frame = {"type": "turn_left_queue", "turnId": "t1", "dropped": True}
    if lane == "the loop":
        web._push_session_update(CHAT_A, dict(frame))
    elif lane == "the queue in a room turn":
        from vaf.core.subagent_ipc import set_current_room_id
        from vaf.core.task_queue import TaskQueue
        monkeypatch.setattr(TaskQueue, "_instance", None)
        monkeypatch.setattr(web, "agent_instance", _agent(_room_turn={"room_id": ROOM_PROVEN}))

        def _drop():
            set_current_room_id(ROOM_PROVEN)
            frame["turnId"] = TaskQueue().add(CHAT_A, "x").turn_id
            with agent_events.producing(web.agent_instance):
                TaskQueue().stop_chat(CHAT_A)
        contextvars.copy_context().run(_drop)
    else:
        monkeypatch.setattr(web_server, "manager", web)
        asyncio.run_coroutine_threadsafe(web_server.receive_subagent_stream(
            web_server.SubAgentStreamUpdate(**frame, sessionId=CHAT_A), {}),
            web._server_loop).result(5)
    sent = _take(web)
    assert [json.loads(raw) for raw in sent["a"]] == [{**frame, "sessionId": CHAT_A}]
    assert sent["b"] == [] and sent["a2"] == []


def test_the_coders_output_sends_nothing(web):
    """`coder_output` is the coder's display for a terminal: no socket of any chat receives
    anything, in the server, with or without a chat (the browser's Sub-Agent window has
    `coder_state`). MUTATION: drop `coder_output` from NOT_ON_THE_WIRE - red
    (tests/test_ws_protocol.py)."""
    for data in ({"kind": "start", "runId": "r1", "task": "t"},
                 {"kind": "line", "runId": "r1", "line": "said"}, {"kind": "end", "runId": "r1"}):
        agent_events.publish_declared("coder_output", dict(data), session_id=CHAT_A)
        agent_events.publish_declared("coder_output", dict(data), session_id=None)
        agent_events.publish(_agent(), "coder_output", dict(data))
    assert _take(web) == {name: [] for name in web.socks}


@pytest.mark.parametrize("loop", [True, False])
def test_the_coders_output_is_neither_pushed_nor_posted(monkeypatch, loop):
    """Nothing is pushed in the server, nothing posted from a sub-agent child. MUTATION: let
    the listener deliver `coder_output` as a live view - red."""
    calls = _recorder(monkeypatch, loop=loop)
    for data in ({"kind": "start", "runId": "r1", "task": "t"},
                 {"kind": "line", "runId": "r1", "line": "said"}):
        web_interface._deliver_agent_event(_event("coder_output", dict(data)))
        web_interface._deliver_agent_event(_event("coder_output", dict(data), session_id=None,
                                                  user_scope_id=None, room_id=ROOM_PROVEN))
    assert calls == []


# ── files and documents ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("loop", [True, False])
def test_a_file_without_a_session_sends_nothing(monkeypatch, loop):
    """A file belongs to one chat; and an event whose masking withheld its data carries no
    path. Neither produces a frame, a post or a record. MUTATION: drop the session check -
    red."""
    calls = _recorder(monkeypatch, loop=loop)
    for t, data in (("file_created", _FILE), ("document_ready", _DOC)):
        web_interface._deliver_agent_event(_event(t, dict(data), session_id=None))
        web_interface._deliver_agent_event(_event(t, {}))
    assert calls == []


@pytest.mark.parametrize("loop", [True, False])
def test_the_listener_does_not_record(monkeypatch, loop):
    """The record is the announcer's (`announce_file`, from the path as written): the
    listener only shows the frame it hears, which is the masked observer copy, in the server
    and in a process that posts it. MUTATION: put the record_created_file call back into
    _deliver_file_frame - red."""
    calls = _recorder(monkeypatch, loop=loop)
    web_interface._deliver_agent_event(_event("file_created", dict(_FILE, purpose="check")))
    for mode in ("editor", "viewer"):
        web_interface._deliver_agent_event(_event("document_ready", dict(_DOC, openMode=mode)))
    assert [c[0] for c in calls] == (["_push_session_update"] * 3 if loop else ["post"] * 3)
    assert calls[0][-2 if not loop else -1]["purpose"] == "check"


@pytest.mark.parametrize("tls, port", [(False, 8001), (True, 8005)])
def test_without_a_loop_the_file_is_posted(monkeypatch, tls, port):
    """A sub-agent or the terminal has no browser: the frame goes to the server, which
    shows it there, also while the local API counts as down. MUTATION: skip the post while
    LOCAL_API_DOWN holds a pause - red."""
    from vaf.core.config import Config
    from vaf.core.outage import OutageMemory
    real_get = Config.get
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: tls if k == "local_network_tls_enabled" else real_get(k, d)))
    down = OutageMemory(60.0)
    down.failed(web_interface.internal_api_base())
    monkeypatch.setattr(web_interface, "LOCAL_API_DOWN", down)
    calls = _recorder(monkeypatch, loop=False)
    web_interface._deliver_agent_event(_event("file_created", dict(_FILE)))
    web_interface._deliver_agent_event(_event("document_ready", dict(_DOC, openMode="viewer")))
    url = f"http://127.0.0.1:{port}/api/workflow/update"
    assert calls == [
        ("post", url, {"type": "file_created", "sessionId": CHAT_A, **_FILE}, 1),
        ("post", url, {"type": "document_ready", "sessionId": CHAT_A, **_DOC,
                       "openMode": "viewer"}, 1)]
    assert list(calls[0][2]) == ["type", "sessionId", "filePath", "title", "turnId", "toolId"]


def test_a_gate_event_produces_no_frame(monkeypatch):
    """The confirmation dialog has its own lane: mapped here too, it would show twice.
    MUTATION: map gate_required - red."""
    calls = _recorder(monkeypatch)
    for t in ("gate_required", "gate_decision"):
        web_interface._deliver_agent_event(_event(t, {"gate_id": "g1", "tool": "bash"}))
    assert calls == []


def test_the_sink_never_raises(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("no manager")

    monkeypatch.setattr(web_interface, "get_web_interface", broken)
    web_interface._deliver_agent_event(_event("context_status", {"stats": {}}))
    web_interface._deliver_agent_event(_event("tool_update", {}))   # missing keys
    web_interface._deliver_agent_event(_event("file_created", dict(_FILE)))
    web_interface._deliver_agent_event(object())
    for t, data in _SIGNAL_DATA.items():
        web_interface._deliver_agent_event(_event(t, dict(data)))
    # A push that fails, and a post that fails.
    import requests
    for loop in (True, False):
        _recorder(monkeypatch, loop=loop)
        fake = web_interface.get_web_interface()
        fake._push_session_update = broken
        monkeypatch.setattr(requests.Session, "post", broken)
        web_interface._deliver_agent_event(_event("file_created", dict(_FILE)))
        web_interface._deliver_agent_event(_event("document_ready", dict(_DOC)))
        fake.push_update_to_user = fake.push_update = broken
        for t, data in _SIGNAL_DATA.items():
            web_interface._deliver_agent_event(_event(t, dict(data)))
            web_interface._deliver_agent_event(_event(t, dict(data), session_id=None,
                                                      user_scope_id=None))


# ── account and chat signals ────────────────────────────────────────────────────

_NOTE = {"id": "n1", "kind": "room_invite", "title": "Bob invited you into \"Plan\"",
         "status": "success", "timestamp": "2026-01-01T00:00:00+00:00", "summary": "Open it.",
         "sessionId": None, "channel": None, "task_name": None, "run_id": None,
         "room_id": "room-7", "invitation_id": "i1"}
_SOURCES = [{"text": "owner fact", "full_text": "owner fact", "score": 0.8,
             "metadata": {"source": "chat"}}]
# What each new type carries, in the order its producer builds it.
_SIGNAL_DATA = {
    "inbox_changed": {}, "rooms_changed": {}, "calendar_changed": {}, "app_room_changed": {},
    "notification": {"notification": _NOTE},
    "speaker_confirm_pending": {"confirmId": "c1", "question": "Bist du Alice?",
                                "audioPath": "/home/user/clip.wav", "score": 0.61},
    "rag_results": {"sources": _SOURCES},
    "memory_learning": {"status": "completed", "session_id": CHAT_A, "memories_saved": 2,
                        "message": "Saved 2 memories."},
    "session_unread": {},
    "outbound_held": {},
}
_ACCOUNT_TYPES = ("app_room_changed", "calendar_changed", "inbox_changed", "notification",
                  "rag_results", "rooms_changed", "speaker_confirm_pending")


def test_account_frames_go_only_to_the_account(monkeypatch):
    """Every account type reaches push_update_to_user with the event's account, with or
    without a chat on the stamp, and nothing at all without an account: never a chat's lane,
    never a broadcast. MUTATION: route rag_results through _push_session_update, send an
    account frame on push_update, or route account types on event.session_id - red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    for t in _ACCOUNT_TYPES:
        for session in (CHAT_A, None):
            deliver(_event(t, dict(_SIGNAL_DATA[t]), session_id=session, user_scope_id=ALICE))
            deliver(_event(t, dict(_SIGNAL_DATA[t]), session_id=session, user_scope_id=None))
    expected = []
    for t in _ACCOUNT_TYPES:
        expected += [("push_update_to_user", ALICE, {"type": t, **_SIGNAL_DATA[t]})] * 2
    assert calls == expected
    assert all(list(c[2])[0] == "type" for c in calls), "the type leads the frame"


@pytest.fixture
def stored_chats(monkeypatch, tmp_path):
    """Real chat files: CHAT_A is ALICE's, CHAT_B is BOB's, `web-chat-old` names no account
    (the local admin's), and `web-chat-torn` holds no readable JSON."""
    import vaf.core.config as config
    from vaf.core import session as session_mod
    store = session_mod.SessionManager(storage_dir=str(tmp_path / "sessions"))
    monkeypatch.setattr(session_mod, "get_manager", lambda: store)
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: ALICE)
    for sid, owner in ((CHAT_A, ALICE), (CHAT_B, BOB), ("web-chat-old", None),
                       ("web-chat-torn", BOB)):
        chat = store.new(name=sid)
        chat.id = sid
        chat.metadata.pop("user_scope_id", None)
        if owner:
            chat.metadata["user_scope_id"] = owner
        store.save(chat)
    (torn,) = session_mod.existing_session_files(store.storage_dir, "web-chat-torn", first=True)
    Path(torn).write_bytes(b'{"id": "web-chat-torn", "metad')
    return store


def test_session_unread_goes_to_the_chats_owner(web, stored_chats):
    """The mark reaches every screen of the account the STORED chat belongs to, whatever chat
    each shows, and nobody else, also when the event names no account or another one. Without a
    chat, or for a chat that is gone or cannot be read, it reaches nobody. MUTATIONS: send it
    with `push_update`; send it to `event.user_scope_id` - red."""
    _add_bob_elsewhere(web)
    alice, bob = {"a", "a2"}, {"b", "c"}
    for chat, stamp, expected in ((CHAT_A, ALICE, alice), (CHAT_A, None, alice),
                                  (CHAT_A, BOB, alice), (CHAT_B, None, bob),
                                  (CHAT_B, ALICE, bob), ("web-chat-old", None, alice),
                                  ("web-chat-torn", BOB, set()), ("web-chat-gone", ALICE, set()),
                                  (None, ALICE, set())):
        web_interface._deliver_agent_event(
            _event("session_unread", {}, session_id=chat, user_scope_id=stamp))
        out = _take(web)
        assert {name for name, raw in out.items() if raw} == expected, (chat, stamp)
        for name in expected:
            assert [_pairs(raw) for raw in out[name]] == [
                [("type", "session_unread"), ("sessionId", chat)]]


def test_memory_learning_needs_a_session(monkeypatch):
    """The banner belongs to its chat. MUTATION: drop the session condition, or send it
    with push_update_to_user - red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    data = _SIGNAL_DATA["memory_learning"]
    deliver(_event("memory_learning", dict(data)))
    deliver(_event("memory_learning", dict(data), session_id=None))
    assert calls == [("_push_session_update", CHAT_A, {"type": "memory_learning", **data})]
    assert list(calls[0][2]) == ["type", "status", "session_id", "memories_saved", "message"]


def test_outbound_held_goes_to_its_chat_its_room_or_its_account(monkeypatch):
    """A held draft of a room turn has no chat and takes the room lane of
    _push_session_update; one with neither goes to the person's screens, and nowhere without an
    account. MUTATIONS: require a session for outbound_held; send the last two through
    `push_update` - red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    deliver(_event("outbound_held", {}))
    deliver(_event("outbound_held", {}, session_id=None, room_id=ROOM_PROVEN))
    deliver(_event("outbound_held", {}, session_id=None))
    deliver(_event("outbound_held", {}, session_id=None, user_scope_id=None))
    assert calls == [("_push_session_update", CHAT_A, {"type": "outbound_held"}),
                     ("_push_session_update", None, {"type": "outbound_held"}),
                     ("push_update_to_user", ALICE, {"type": "outbound_held"})]


@pytest.mark.parametrize("event_type", ["notification", "speaker_confirm_pending",
                                        "rag_results", "memory_learning"])
def test_a_withheld_frame_is_not_sent(monkeypatch, event_type):
    """An event whose masking failed arrives with empty data: a bell entry without its entry,
    a question without its id, snippets without sources, a banner without its status show
    nothing, so nothing is sent. MUTATION: drop _REQUIRED_FIELD - red."""
    calls = _recorder(monkeypatch)
    web_interface._deliver_agent_event(_event(event_type, {}))
    partial = {k: v for k, v in _SIGNAL_DATA[event_type].items()
               if k != web_interface._REQUIRED_FIELD[event_type]}
    web_interface._deliver_agent_event(_event(event_type, partial))
    assert calls == []


def _signal_cases(m):
    """(the call the deleted path made, the publish that replaces it), per new type."""
    def on_loop(coro):
        return lambda: asyncio.run_coroutine_threadsafe(coro(), m._server_loop).result(5)

    cases = []
    for signal in ("inbox_changed", "rooms_changed", "calendar_changed"):
        # notify_user_signal: broadcast_to_user on the loop with {"type": signal}.
        cases.append((signal, on_loop(lambda s=signal: m.broadcast_to_user(ALICE, {"type": s})),
                      lambda s=signal: agent_events.announce_change(ALICE, s)))
    cases += [
        ("app_room_changed", lambda: m.push_update_to_user(ALICE, {"type": "app_room_changed"}),
         lambda: agent_events.announce_change(ALICE, "app_room_changed")),
        ("notification", lambda: m.push_update_to_user(ALICE, {"type": "notification",
                                                                "notification": dict(_NOTE)}),
         lambda: agent_events.announce_to_account(ALICE, "notification",
                                                  {"notification": dict(_NOTE)})),
        ("speaker_confirm_pending", lambda: m.push_update_to_user(ALICE, {
            "type": "speaker_confirm_pending", "confirmId": "c1", "question": "Bist du Alice?",
            "audioPath": "/home/user/clip.wav", "score": 0.61}),
         lambda: agent_events.announce_to_account(ALICE, "speaker_confirm_pending", {
             "confirmId": "c1", "question": "Bist du Alice?",
             "audioPath": "/home/user/clip.wav", "score": 0.61})),
        ("rag_results", lambda: m.push_update_to_user(ALICE, {"type": "rag_results",
                                                               "sources": list(_SOURCES)}),
         lambda: agent_events.announce_to_account(ALICE, "rag_results",
                                                  {"sources": list(_SOURCES)})),
        ("session_unread", lambda: m.push_update_to_user(ALICE, {"type": "session_unread",
                                                                 "sessionId": CHAT_A}),
         lambda: agent_events.publish(None, "session_unread", {}, session_id=CHAT_A,
                                      user_scope_id=ALICE)),
        ("memory_learning", lambda: m._push_session_update(CHAT_A, {
            "type": "memory_learning", "status": "completed", "session_id": CHAT_A,
            "memories_saved": 2, "message": "Saved 2 memories."}),
         lambda: agent_events.publish(None, "memory_learning", {
             "status": "completed", "session_id": CHAT_A, "memories_saved": 2,
             "message": "Saved 2 memories."}, session_id=CHAT_A, user_scope_id=ALICE)),
        ("memory_learning", lambda: m._push_session_update(CHAT_A, {
            "type": "memory_learning", "status": "started", "session_id": CHAT_A,
            "message": "Memory Learning in progress..."}),
         lambda: agent_events.publish(None, "memory_learning", {
             "status": "started", "session_id": CHAT_A,
             "message": "Memory Learning in progress..."}, session_id=CHAT_A,
             user_scope_id=ALICE)),
        ("outbound_held", lambda: m._push_session_update(CHAT_A, {"type": "outbound_held"}),
         lambda: agent_events.publish(_agent(), "outbound_held", {}, session_id=CHAT_A,
                                      user_scope_id=ALICE)),
    ]
    return cases


def _add_bob_elsewhere(m):
    """A fourth socket: the other account, subscribed to a chat of its own."""
    sock = _Sock()
    m.active_connections.append(sock)
    m.subscribe_to_session(sock, "web-chat-c")
    m.set_connection_user(sock, BOB)
    m.socks["c"] = sock


@pytest.mark.parametrize("index", range(11))
def test_signal_frames_are_byte_identical(web, stored_chats, index):
    """For each of the ten new types (memory_learning with and without memories_saved) the
    text every socket receives through the port equals what the deleted path sent: same
    sockets, same keys, order and values. MUTATION: build the frame as {**data, "type": t}, drop
    session_id from the memory_learning data, or send session_unread to everybody - red."""
    _add_bob_elsewhere(web)
    name, old_call, new_call = _signal_cases(web)[index]
    old_call()
    before = _take(web)
    new_call()
    after = _take(web)
    assert any(before.values()), f"{name}: the old call reached nobody, the case proves nothing"
    assert after == before, (name, before, after)
    if name in web_interface._ACCOUNT_FRAMES or name == "session_unread":
        assert before["b"] == [] and before["c"] == [], f"{name} reached the other account"
    if name == "session_unread":
        assert len(before["a"]) == len(before["a2"]) == 1, "every screen of the owner gets it"


def test_the_ten_types_are_all_covered():
    assert {c[0] for c in _signal_cases(SimpleNamespace())} == set(_SIGNAL_DATA)
    assert len(_signal_cases(SimpleNamespace())) == 11


def test_an_account_frame_never_crosses_accounts(web):
    """Even while the server's agent runs a room turn (the room lane is up), an account
    frame for BOB reaches BOB's connections only, and one for ALICE never BOB's. MUTATION:
    route account types through _push_session_update - red."""
    _add_bob_elsewhere(web)
    web.agent_instance = SimpleNamespace(_room_turn={"room_id": "room-7"},
                                         _current_user_scope_id=ALICE)
    try:
        for t in _ACCOUNT_TYPES:
            agent_events.announce_to_account(BOB, t, dict(_SIGNAL_DATA[t]))
            out = _take(web)
            assert out["a"] == [] and out["a2"] == [], t
            assert [json.loads(x)["type"] for x in out["b"]] == [t]
            assert [json.loads(x)["type"] for x in out["c"]] == [t]
            agent_events.announce_to_account(ALICE, t, dict(_SIGNAL_DATA[t]))
            out = _take(web)
            assert out["b"] == [] and out["c"] == [], t
            assert "roomId" not in out["a"][0], "an account frame is not a room's"
    finally:
        web.agent_instance = None


# ── an event that names neither chat nor room ───────────────────────────────────

# Every type that belongs to a chat, a room or an account, with data as the engine sends it.
_ADDRESSED = {
    "tool_update": {"subType": "end", "toolId": "c1", "name": "read_file", "data": "private"},
    "context_checkpoint": {"old_count": 9, "new_count": 3},
    "outbound_held": {},
    "agent_message_update": {"role": "assistant", "content": "private"},
    "agent_message_append": {"role": "assistant", "content": "private"},
    "clear_last_assistant": {"round": 1},
    "message_complete": {"content": "private"},
}


def _types(out):
    """Which socket got which types."""
    return {name: [json.loads(x)["type"] for x in raw] for name, raw in out.items() if raw}


_MACHINE_TYPES = {"model_state", "stats", "maintenance_progress", "tts_state",
                  "model_download_progress", "model_download_done"}


def _wire_types():
    """Every frame type the server may send, from the frozen wire contract."""
    contract = json.loads((Path(__file__).parent / "fixtures" / "wire_contract"
                           / "ws_types.json").read_bytes())
    return sorted({t for group in contract["server_to_client"].values() for t in group})


def test_only_the_machines_figures_go_to_every_connection():
    """MUTATION: add `subagent_update` to `_EVERY_CONNECTION`, or take `model_state` out - red."""
    assert web_interface._EVERY_CONNECTION == _MACHINE_TYPES
    assert _MACHINE_TYPES <= set(_wire_types())
    assert not _MACHINE_TYPES & set(_ADDRESSED)


def test_an_unaddressed_frame_of_the_contract_reaches_nobody(web, monkeypatch):
    """Every type of the wire contract and one nobody knows, without chat, room or account,
    through both internal endpoints and through `push_update`: the machine's figures reach every
    connection, all others none, and each refusal is logged. MUTATIONS: add `subagent_update` to
    `_EVERY_CONNECTION`; take `model_state` out - red."""
    _add_bob_elsewhere(web)
    monkeypatch.setattr(web_server, "manager", web)
    dropped = []
    for module in (web_interface, web_server):
        monkeypatch.setattr(module, "append_domain_log",
                            lambda lane, text: dropped.append(text) if "[DROP]" in text else None)

    def post(handler, model, frame):
        asyncio.run_coroutine_threadsafe(handler(model(**frame), _caller={}),
                                         web._server_loop).result(5)

    lanes = (
        web.push_update,
        lambda d: post(web_server.receive_subagent_stream, web_server.SubAgentStreamUpdate, d),
        lambda d: post(web_server.receive_workflow_update, web_server.WorkflowUpdate, d),
    )
    types = _wire_types()
    assert len(types) > 100
    for event_type in [*types, "my_own_frame"]:
        dropped.clear()
        for lane in lanes:
            lane({"type": event_type})
        out = _types(_take(web))
        if event_type in _MACHINE_TYPES:
            assert out == {name: [event_type] * 3 for name in web.socks}, event_type
            assert dropped == []
        else:
            assert out == {}, event_type
            assert len(dropped) == 3 and all(event_type in line for line in dropped), event_type


def test_stats_of_an_account_alone_go_to_that_account_only(web):
    """ALICE's agent answers without a chat: her screens hear it, and it is not kept for the next
    connection. With neither, the figures are the machine's. MUTATIONS: send every `stats` through
    `emit_stats`; keep them in `last_stats` - red."""
    _add_bob_elsewhere(web)
    hers = {"used": 4711, "total": 9999, "percent": 47.1, "api": True}
    agent_events.publish(_agent(current_session_id=None), "stats", {"stats": hers})
    out = _take(web)
    assert _types(out) == {"a": ["stats"], "a2": ["stats"]}
    assert json.loads(out["a"][0]) == {"type": "stats", "stats": hers}
    assert web.last_stats is None
    agent_events.publish(_agent(), "stats", {"stats": hers}, session_id=None, user_scope_id=None)
    assert set(_types(_take(web))) == {"a", "a2", "b", "c"}
    assert web.last_stats == hers


class _NewSock(_Sock):
    async def accept(self):
        pass


def test_a_new_connection_gets_no_figures_of_another_accounts_turn(web, monkeypatch):
    """After a turn of ALICE's, in a chat or in a room without one, a connection that arrives
    is told neither how full her chat is nor that a turn runs; the machine's figures it does
    get. MUTATIONS: store the stats of every chat; store them for a room; send `latest_state`
    as it is - red."""
    machine = {"used": 0, "total": 1000, "percent": 0.0, "api": True}
    hers = {"used": 4711, "total": 9999, "percent": 47.1, "api": True}
    monkeypatch.setattr(web, "room_owner_scope", lambda room: None)
    web_interface._deliver_agent_event(_event("stats", {"stats": machine}, session_id=None,
                                              user_scope_id=None))
    web.update_status("thinking", session_id=CHAT_A)
    for address in ({"session_id": CHAT_A}, {"session_id": None, "room_id": "room-1"}):
        web_interface._deliver_agent_event(
            _event("stats", {"stats": hers}, user_scope_id=ALICE, **address))
    assert [json.loads(raw) for raw in _take(web)["b"]] == [{"type": "stats", "stats": machine}]
    assert web.last_stats == machine
    late = _NewSock()
    asyncio.run_coroutine_threadsafe(web.connect(late), web._server_loop).result(5)
    (full,) = [json.loads(raw) for raw in late.raw]
    assert (full["type"], full["data"]["status"]) == ("state_full", "idle")
    assert web.latest_state["status"] == "thinking"


def test_the_loudspeakers_frame_carries_no_text(web):
    """What VAF speaks is one person's, and `tts_state` reaches every connection. The callbacks
    are the ones the server registers at its start. MUTATION: put `text` back into the
    `playing` frame - red."""
    source = ast.parse(Path(web_server.__file__).read_bytes())
    (start,) = [n for n in ast.walk(source) if getattr(n, "name", "") == "_start_process_services"]
    callbacks = [n for n in start.body if getattr(n, "name", "").startswith("on_tts_")]
    assert len(callbacks) == 3
    space = {"manager": web, "asyncio": asyncio}
    exec(compile(ast.Module(callbacks, []), "callbacks", "exec"), space)
    space["on_tts_loading"]()
    space["on_tts_start"]("the text of a private answer")
    space["on_tts_end"]()
    frames = [{"type": "tts_state", "status": s} for s in ("loading", "playing", "stopped")]
    for raw in _take(web).values():
        assert [json.loads(text) for text in raw] == frames


def test_reading_a_chats_owner_leaves_the_current_chat_alone(web, stored_chats):
    """MUTATION: `load(session_id)` in `_session_owner_scope` - red."""
    current = stored_chats.load(CHAT_A)
    assert web._session_owner_scope(CHAT_B) == BOB
    assert stored_chats.current is current


@pytest.mark.parametrize("account", [ALICE, None])
@pytest.mark.parametrize("event_type", sorted(_ADDRESSED))
def test_an_event_without_chat_or_room_never_reaches_another_account(web, event_type, account):
    """A held draft's signal goes to the screens of the account it names, whatever chat they
    show; every other type goes nowhere, also when the event names an account: a page draws a
    frame without a chat into the chat on screen. MUTATIONS: add the type to
    `_EVERY_CONNECTION` (the three that pass the listener); send `outbound_held` through
    `push_update` - red."""
    _add_bob_elsewhere(web)
    agent_events.publish(_agent(current_session_id=None, _current_user_scope_id=account),
                         event_type, dict(_ADDRESSED[event_type]))
    out = _take(web)
    assert out["b"] == out["c"] == [], "the event reached the other account"
    held = event_type == "outbound_held" and account == ALICE
    assert _types(out) == ({"a": [event_type], "a2": [event_type]} if held else {})
    if held:
        assert json.loads(out["a"][0]) == {"type": "outbound_held"}


@pytest.mark.parametrize("event_type", sorted(_ADDRESSED))
def test_no_global_lane_carries_an_addressed_type(web, monkeypatch, event_type):
    """The same rule for whoever calls the manager directly or posts to the two internal
    endpoints: all of them end in `broadcast`, which refuses the type, and its log line names the
    type and none of the data. A machine frame through the same lanes is the control: every
    connection gets it. MUTATION: check the type in the listener instead of in `broadcast` -
    red."""
    _add_bob_elsewhere(web)
    monkeypatch.setattr(web_server, "manager", web)
    dropped = []
    monkeypatch.setattr(web_interface, "append_domain_log",
                        lambda lane, text: dropped.append(text) if "[DROP]" in text else None)

    def on_loop(coro):
        asyncio.run_coroutine_threadsafe(coro, web._server_loop).result(5)

    lanes = (
        lambda d: on_loop(web.broadcast(d)),
        lambda d: on_loop(web.broadcast_to_session(None, d)),
        web.push_update,
        lambda d: web._push_session_update(None, d),
        lambda d: on_loop(web_server.receive_subagent_stream(
            web_server.SubAgentStreamUpdate(**d), _caller={})),
        lambda d: on_loop(web_server.receive_workflow_update(
            web_server.WorkflowUpdate(**d), _caller={})),
    )
    for lane in lanes:
        lane({"type": event_type, **_ADDRESSED[event_type]})
        assert _types(_take(web)) == {}
        lane({"type": "model_state", "loaded": True})
        assert _types(_take(web)) == {name: ["model_state"] for name in web.socks}
    assert dropped == [f"[DROP] {event_type} with no address"] * len(lanes)


def _real_agent(steps, **kwargs):
    """A whole agent on a scripted model: no provider, no model server, no network."""
    import vaf
    from vaf.core.agent import Agent
    return Agent(register_signals=False, backend=vaf.ScriptedBackend(steps, aside="no"), **kwargs)


def _heard_by(agent, *types):
    heard = []
    agent_events.add_agent_listener(
        agent, lambda e: heard.append(e) if e.type in types else None)
    return heard


@pytest.mark.parametrize("account", [ALICE, None])
def test_a_real_turn_without_a_chat_shows_its_steps_to_nobody(web, account):
    """The real `chat_step` of an agent that was never put on a chat, as a background run whose
    chat could not be loaded: its tool call's name, input and result reach no connection. Its own
    listeners hear the events, so they were published. MUTATION: add `tool_update` to
    `_EVERY_CONNECTION` - red."""
    import vaf
    from vaf.core.identity_binding import Identity, bind_identity
    _add_bob_elsewhere(web)
    agent = _real_agent([vaf.ScriptedBackend.tool_call(
        "update_working_memory", {"add_notes": ["the contract ends in March"]}), "Done."],
        run_kind="thinking")
    bind_identity(agent, Identity(scope=account, username="u"))
    agent.init_chat()
    heard = _heard_by(agent, "tool_update")
    agent.chat_step(user_input="Look around", raw_user_input="Look around",
                    stream_callback=lambda text: None)
    assert [e.data["subType"] for e in heard] == ["start", "end"]
    assert {(e.session_id, e.room_id, e.user_scope_id) for e in heard} == {(None, None, account)}
    out = _types(_take(web))
    assert not [t for types in out.values() for t in types if t in _ADDRESSED], out


def test_a_real_automations_checkpoint_reaches_nobody(web, monkeypatch, tmp_path):
    """The real `run_task`, as the scheduler calls it in the server process: a run without a
    chat whose model shortens its own conversation. MUTATION: add `context_checkpoint` to
    `_EVERY_CONNECTION` - red."""
    import vaf
    import vaf.core.agent as agent_mod
    from vaf.core import automation
    from vaf.core.lock_manager import LockManager
    monkeypatch.setattr("vaf.memory.rag.turn_memory_context", lambda *a, **k: "")
    monkeypatch.setattr("vaf.core.revocation.account_stands", lambda scope: True)
    monkeypatch.setattr(LockManager, "acquire", lambda lock_id: True)
    monkeypatch.setattr(LockManager, "release", lambda lock_id: None)
    monkeypatch.setattr(automation, "_push_result_to_web_ui", lambda *a, **k: None)
    monkeypatch.setattr(automation.AutomationManager, "_sync_workspace_automation_state",
                        lambda *a, **k: None)
    _add_bob_elsewhere(web)
    heard, real = [], agent_mod.Agent
    call = vaf.ScriptedBackend.tool_call

    def _make(*args, run_kind=None, **kwargs):
        agent = real(register_signals=False, run_kind=run_kind, backend=vaf.ScriptedBackend(
            [call("update_working_memory", {"plan": ["Read", "Write"]}),
             call("checkpoint_context", {"summary": "half done"}), "Done."], aside="no"))
        monkeypatch.setattr(agent, "load_model", lambda *a, **k: None)
        agent_events.add_agent_listener(
            agent, lambda e: heard.append(e) if e.type == "context_checkpoint" else None)
        return agent

    monkeypatch.setattr(agent_mod, "Agent", _make)
    store = str(tmp_path / "tasks")
    automation.AutomationManager(storage_dir=store).create(automation.AutomationTask(
        id="0c0e0001", name="report", prompt="Write the report.", frequency="daily",
        time="06:00", user_scope_id=ALICE))
    manager = automation.AutomationManager(storage_dir=store)
    _run_on_a_thread(lambda: manager.run_task(manager.get("0c0e0001"), new_terminal=False))
    assert [(e.session_id, e.room_id, e.user_scope_id) for e in heard] == [(None, None, ALICE)]
    out = _types(_take(web))
    assert not [t for types in out.values() for t in types if t in _ADDRESSED], out


def _run_on_a_thread(fn):
    """`fn()` on a fresh thread with an empty context, the way the scheduler runs a task."""
    box = {}

    def _target():
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            box["error"] = exc

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(60)
    assert not thread.is_alive()
    if "error" in box:
        raise box["error"]


@pytest.mark.parametrize("account", [ALICE, None])
def test_a_real_held_send_without_a_chat_tells_its_account_only(web, account):
    """The agent's own announcement of a parked draft, from an agent on no chat and in no room.
    MUTATION: send `outbound_held` through `push_update`, or through `_push_session_update` -
    red."""
    from vaf.core.outbound_hold import HELD_PREFIX
    _add_bob_elsewhere(web)
    agent = _real_agent(["ok"])
    agent.current_session_id, agent._current_user_scope_id = None, account
    heard = _heard_by(agent, "outbound_held")
    agent._announce_held_send(f"{HELD_PREFIX} The message to Bob is a draft.")
    assert [(e.session_id, e.user_scope_id) for e in heard] == [(None, account)]
    assert _types(_take(web)) == (
        {"a": ["outbound_held"], "a2": ["outbound_held"]} if account else {})


# ── the wire, byte for byte ─────────────────────────────────────────────────────

def _strip_time(pairs):
    return [(k, "<present>" if k == "timestamp" else v) for k, v in pairs]


def test_each_frame_is_byte_identical(web):
    """For each of the five tool and context types the frame through the port equals the
    frame of the call the engine used to make; the file and document frames have their own
    test, test_file_frames_are_byte_identical. MUTATION: build {**d, "type": t}, or drop the
    aborted forwarding - red."""
    m = web
    cases = [
        (lambda: m.emit_tool_update("start", "read_file", "c1", data='{"path": "a"}',
                                    session_id=CHAT_A),
         lambda a: agent_events.publish(a, "tool_update", {
             "subType": "start", "toolId": "c1", "name": "read_file", "data": '{"path": "a"}'},
             session_id=CHAT_A)),
        (lambda: m.emit_tool_update("end", "read_file", "c1", data="ok\n[…+5 chars]",
                                    session_id=CHAT_A, aborted="stopped"),
         lambda a: agent_events.publish(a, "tool_update", {
             "subType": "end", "toolId": "c1", "name": "read_file", "data": "ok\n[…+5 chars]",
             "aborted": "stopped"}, session_id=CHAT_A)),
        (lambda: m.emit_tool_update("error", "read_file", "c1", data="Error: x",
                                    session_id=CHAT_A, aborted=None),
         lambda a: agent_events.publish(a, "tool_update", {
             "subType": "error", "toolId": "c1", "name": "read_file", "data": "Error: x"},
             session_id=CHAT_A)),
        (lambda: m._push_session_update(CHAT_A, {"type": "context_status", "stats": {
            "tokens": 10, "max_tokens": 100, "percent": 10.0, "message_count": 3}}),
         lambda a: agent_events.publish(a, "context_status", {"stats": {
             "tokens": 10, "max_tokens": 100, "percent": 10.0, "message_count": 3}},
             session_id=CHAT_A)),
        (lambda: m._push_session_update(CHAT_A, {"type": "context_checkpoint", "old_count": 40,
                                                 "new_count": 12}),
         lambda a: agent_events.publish(a, "context_checkpoint",
                                        {"old_count": 40, "new_count": 12}, session_id=CHAT_A)),
        (lambda: m.push_update_to_user(ALICE, {"type": "real_context_payload", "system": "sys",
                                               "rag_preview": "r", "history": [
                                                   {"role": "user", "content": "ü"}]}),
         lambda a: agent_events.publish(a, "real_context_payload", {
             "system": "sys", "rag_preview": "r",
             "history": [{"role": "user", "content": "ü"}]}, user_scope_id=ALICE)),
        (lambda: m.push_update_to_user(ALICE, {"type": "cross_chat_hints", "hints": [
            {"session_id": "s1", "session_name": "Plan", "age": "2d", "score": 3, "text": "t"}]}),
         lambda a: agent_events.publish(a, "cross_chat_hints", {"hints": [
             {"session_id": "s1", "session_name": "Plan", "age": "2d", "score": 3,
              "text": "t"}]}, user_scope_id=ALICE)),
    ]
    agent = _agent()
    for old_call, new_call in cases:
        old_call()
        before = _take(m)
        new_call(agent)
        after = _take(m)
        assert {k: len(v) for k, v in after.items()} == {k: len(v) for k, v in before.items()}
        assert any(before.values()), "the old call reached nobody: the case proves nothing"
        for name in before:
            for old_raw, new_raw in zip(before[name], after[name]):
                assert _strip_time(_pairs(new_raw)) == _strip_time(_pairs(old_raw)), name
                if "timestamp" not in old_raw:
                    assert new_raw == old_raw, name


# ── isolation ───────────────────────────────────────────────────────────────────

def test_a_card_reaches_only_its_chat(web):
    agent_events.publish(_agent(), "tool_update", {"subType": "start", "toolId": "c1",
                                                   "name": "read_file", "data": "{}"},
                         session_id=CHAT_A)
    out = _take(web)
    assert len(out["a"]) == 1 and out["b"] == [] and out["a2"] == []
    assert json.loads(out["a"][0])["sessionId"] == CHAT_A


def test_user_panels_reach_only_the_owner(web):
    """MUTATION: drop the scope condition (or send through a broadcast) - red."""
    for t, data in (("real_context_payload", {"system": "s", "rag_preview": "", "history": []}),
                    ("cross_chat_hints", {"hints": []})):
        agent_events.publish(_agent(), t, data, user_scope_id=BOB)
        out = _take(web)
        assert out["a"] == [] and out["a2"] == []
        assert [json.loads(x)["type"] for x in out["b"]] == [t]


def test_no_scope_no_frame(web, monkeypatch):
    """The listener drops an account-scoped panel without an account before it reaches the
    manager. MUTATION: drop the scope condition in the sink - red (the manager is called;
    its own falsy-scope return is a second line, not the one pinned here)."""
    pushed, to_user = [], []
    web.push_update = lambda data: pushed.append(data)
    monkeypatch.setattr(web, "push_update_to_user", lambda uid, data: to_user.append(uid))
    for t in ("real_context_payload", "cross_chat_hints"):
        agent_events.publish(_agent(), t, {"hints": []}, user_scope_id=None)
    out = _take(web)
    assert all(v == [] for v in out.values()) and pushed == [] and to_user == []


def test_no_session_no_gauge(web):
    """MUTATION: drop the session condition for context_status - red."""
    pushed = []
    web.push_update = lambda data: pushed.append(data)
    agent_events.publish(_agent(), "context_status", {"stats": {}}, session_id=None)
    out = _take(web)
    assert all(v == [] for v in out.values()) and pushed == []


# ── files and documents on the wire ─────────────────────────────────────────────

@pytest.fixture
def no_record(monkeypatch):
    records = []
    monkeypatch.setattr("vaf.core.session.record_created_file",
                        lambda sid, path, entry=None: records.append((sid, path)))
    return records


def _file_cases(m, tmp_path):
    """(the call the engine used to make, the announcement that replaces it)."""
    from vaf.core.subagent_ipc import set_current_turn_id, tool_call_context
    out = tmp_path / "out.csv"
    shot = tmp_path / "render_check_1.png"
    doc = tmp_path / "report.md"
    resolved = {p: p.resolve().as_posix() for p in (out, shot, doc)}

    def in_step(fn):
        def run():
            set_current_turn_id("t1")
            with tool_call_context("c1"):
                fn()
        return lambda: contextvars.copy_context().run(run)

    return [
        (lambda: m._push_session_update(CHAT_A, {
            "type": "file_created", "sessionId": CHAT_A, "filePath": resolved[out],
            "title": "out.csv", "turnId": "t1", "toolId": "c1"}),
         in_step(lambda: agent_events.announce_file(CHAT_A, str(out), title=out.name))),
        (lambda: m._push_session_update(CHAT_A, {
            "type": "file_created", "sessionId": CHAT_A, "filePath": resolved[shot],
            "title": "render_check_1.png", "turnId": "t1", "toolId": "c1", "purpose": "check"}),
         in_step(lambda: agent_events.announce_file(CHAT_A, shot, purpose="check"))),
        (lambda: m._push_session_update(CHAT_A, {
            "type": "file_created", "sessionId": CHAT_A, "filePath": resolved[shot],
            "title": "photo.png", "turnId": "turn-next", "toolId": None}),
         lambda: agent_events.announce_file(CHAT_A, shot, title="photo.png",
                                            turn_id="turn-next")),
        (lambda: m._push_session_update(CHAT_A, {
            "type": "document_ready", "sessionId": CHAT_A, "filePath": resolved[doc],
            "title": "Entwurf", "openMode": "editor"}),
         lambda: agent_events.announce_document(CHAT_A, str(doc), title="Entwurf")),
        (lambda: m._push_session_update(CHAT_A, {
            "type": "document_ready", "sessionId": CHAT_A, "filePath": resolved[doc],
            "title": "report.md", "openMode": "viewer"}),
         lambda: agent_events.announce_document(CHAT_A, doc, open_mode="viewer")),
    ]


def _same_frames(m, cases):
    for old_call, new_call in cases:
        old_call()
        before = _take(m)
        new_call()
        after = _take(m)
        assert any(before.values()), "the old call reached nobody: the case proves nothing"
        assert after == before, (before, after)


def test_file_frames_are_byte_identical(web, no_record, tmp_path):
    """For a file (with and without a purpose, with an explicit turn) and a document (editor
    and viewer), the text a subscribed socket receives through the port equals what the
    engine's old direct call sent, in key order. MUTATION: build the payload as
    {**data, "type": t, "sessionId": sid}, or drop toolId - red."""
    _same_frames(web, _file_cases(web, tmp_path))
    assert len(no_record) == 3, "every announced file was recorded once"


def test_a_file_reaches_only_its_chat(web, no_record, tmp_path):
    """Not the other account's chat, and not the same account's other chat. MUTATION: route
    file_created through push_update (to everyone) - red."""
    agent_events.announce_file(CHAT_A, tmp_path / "a.txt")
    agent_events.announce_document(CHAT_A, tmp_path / "a.md")
    out = _take(web)
    assert [json.loads(x)["type"] for x in out["a"]] == ["file_created", "document_ready"]
    assert out["b"] == [] and out["a2"] == []


def test_a_room_file_takes_the_room_lane(web, no_record, tmp_path):
    """A file of an agent that runs a room turn (the producer's stamp) goes to that room's
    account with its room, exactly as the old call sent it while the server's agent ran the
    turn; never to another account. A file of ANOTHER agent goes to its own chat, even while
    the server's registered agent runs a room turn, and a direct call afterwards still reads
    the registered agent. MUTATION: read the registered agent instead of the stamp in
    `_push_session_update` - red."""
    room_agent = _agent(_room_turn={"room_id": "room-7"})
    web.agent_instance = SimpleNamespace(_room_turn={"room_id": "room-7"},
                                         _current_user_scope_id=ALICE)
    try:
        cases = [(old, lambda new=new: _as_producer(room_agent, new))
                 for old, new in _file_cases(web, tmp_path)]
        _same_frames(web, cases)
        cases[0][1]()
        out = _take(web)
        assert out["b"] == []
        assert out["a"] and out["a2"], "the room lane reaches the account's connections"
        assert {json.loads(x)["roomId"] for x in out["a"] + out["a2"]} == {"room-7"}
        # Another agent's file while the registered one runs the room turn: its chat only.
        _file_cases(web, tmp_path)[0][1]()
        out = _take(web)
        assert len(out["a"]) == 1 and out["a2"] == [] and out["b"] == []
        assert "roomId" not in json.loads(out["a"][0])
        # A direct call after the delivery still reads the registered agent.
        web._push_session_update(CHAT_A, {"type": "status_update", "status": "x"})
        assert json.loads(_take(web)["a2"][0])["roomId"] == "room-7"
    finally:
        web.agent_instance = None


def _as_producer(agent, call):
    with agent_events.producing(agent):
        call()


# ── the live views ──────────────────────────────────────────────────────────────

# One state per live view, in the shape its producer builds it.
_VIEWS = {
    "coder_state": {"fileTree": [{"name": "a.py", "size": 3, "status": "W"}],
                    "git": {"branch": "main", "dirty": False, "commits": []},
                    "taskProgress": "Task 1/3", "loop": 2},
    "subagent_update": {"file": "a.py", "code": "print('ü')"},
    "research_state": {"topic": "Lichtjahr", "stage": "writing",
                       "sections": [{"title": "Intro", "status": "done"}]},
    "document_state": {"title": "Kaufvertrag", "format": "docx", "sections": []},
    "librarian_state": {"stage": "scanning", "task": "find the invoices"},
    "learn_state": {"docName": "a.pdf", "batch": 1, "batchesTotal": 3, "phase": "learning"},
    "browser_state": {"task": "open it", "step": 1, "url": "https://example.org"},
    "browser_frame_update": {"frame": "aGVsbG8=", "url": "https://example.org",
                             "timestamp": "2026-01-01T00:00:00"},
    "browser_step_update": {"line": "Step 1: navigate"},
    "browser_interactive_state": {"status": "active", "reason": "", "saving": False,
                                  "streamPath": "/s/t1/", "viewerConnected": False},
}


@pytest.fixture
def local(monkeypatch):
    """This process is not a sub-agent child, and no child room is set."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_ROOM_ID", raising=False)


@pytest.fixture
def relayed(monkeypatch):
    """A sub-agent child: what the listener hands the relay, with its keyword arguments."""
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    monkeypatch.delenv("VAF_ROOM_ID", raising=False)
    sent = []
    monkeypatch.setattr(web_interface, "relay", lambda payload, **kw: sent.append((payload, kw)))
    return sent


def test_every_live_view_has_a_sample():
    from vaf.core.progress import VAF_LIVE_VIEW_TYPES
    assert set(_VIEWS) == set(VAF_LIVE_VIEW_TYPES)


@pytest.mark.parametrize("view", sorted(_VIEWS))
def test_live_views_go_to_the_session(monkeypatch, local, view):
    """Each view with a chat is one push to that chat, type first, the state as published.
    MUTATION: drop the live-view branch, or build {**data, "type": t} - red."""
    calls = _recorder(monkeypatch)
    web_interface._deliver_agent_event(_event(view, dict(_VIEWS[view])))
    assert calls == [("_push_session_update", CHAT_A, {"type": view, **_VIEWS[view]})]
    assert list(calls[0][2]) == ["type", *_VIEWS[view]]


@pytest.mark.parametrize("view", sorted(_VIEWS))
def test_a_sessionless_view_takes_only_a_proven_room(monkeypatch, local, view):
    """Without a chat a view reaches only a room whose tenant is proven: to that tenant's
    connections, with that room, the tenant asked once; without one it reaches nobody,
    never every connection. MUTATION: call _push_session_update(None, ...) unconditionally,
    or send to the room through _push_session_update(None, ...) again - red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    for room in (None, "", "room-unknown"):
        deliver(_event(view, dict(_VIEWS[view]), session_id=None, room_id=room))
    assert calls == []
    deliver(_event(view, dict(_VIEWS[view]), session_id=None, room_id=ROOM_PROVEN))
    assert calls == [("push_update_to_user", ALICE,
                      {"type": view, **_VIEWS[view], "roomId": ROOM_PROVEN})]


@pytest.mark.parametrize("view, field", [("browser_frame_update", "frame"),
                                         ("browser_step_update", "line")])
def test_a_live_frame_without_its_content_is_not_sent(monkeypatch, view, field):
    """A frame without its picture or a step without its line (the masking withheld the
    event) shows nothing, locally and from a child. MUTATION: drop the two _REQUIRED_FIELD
    rows - red."""
    calls = _recorder(monkeypatch)
    sent = []
    monkeypatch.setattr(web_interface, "relay", lambda payload, **kw: sent.append(payload))
    partial = {k: v for k, v in _VIEWS[view].items() if k != field}
    for child in ("", "1"):
        monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", child)
        web_interface._deliver_agent_event(_event(view, {}))
        web_interface._deliver_agent_event(_event(view, dict(partial)))
    assert calls == [] and sent == []


@pytest.mark.parametrize("view", sorted(_VIEWS))
def test_a_child_relays_the_view(monkeypatch, relayed, view):
    """In a sub-agent child the view is relayed to the server's stream endpoint (the relay's
    default path and timeout), stamped with the chat, and with the child's room when the
    state carries none. Nothing is pushed locally.
    MUTATION: stamp sessionId before the data, or overwrite a roomId the state carries -
    red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    deliver(_event(view, dict(_VIEWS[view])))
    monkeypatch.setenv("VAF_ROOM_ID", " room-r3 ")
    deliver(_event(view, dict(_VIEWS[view])))
    deliver(_event(view, dict(_VIEWS[view], roomId="room-own"), session_id=None))
    assert relayed == [
        ({"type": view, **_VIEWS[view], "sessionId": CHAT_A}, {}),
        ({"type": view, **_VIEWS[view], "sessionId": CHAT_A, "roomId": "room-r3"}, {}),
        ({"type": view, **_VIEWS[view], "roomId": "room-own"}, {}),
    ]
    assert list(relayed[1][0]) == ["type", *_VIEWS[view], "sessionId", "roomId"]
    assert calls == []


@pytest.mark.parametrize("room", [None, "", " "])
def test_a_child_without_an_address_relays_nothing(monkeypatch, relayed, room):
    """Neither a chat nor a room: the endpoint would broadcast it to every connection, so it
    is not sent at all. MUTATION: relay without an address - red."""
    if room is not None:
        monkeypatch.setenv("VAF_ROOM_ID", room)
    calls = _recorder(monkeypatch)
    for view in _VIEWS:
        web_interface._deliver_agent_event(_event(view, dict(_VIEWS[view]), session_id=None))
        web_interface._deliver_agent_event(_event(view, dict(_VIEWS[view]), session_id=""))
    assert relayed == [] and calls == []


def test_live_view_frames_are_byte_identical(web, local):
    """For each of the ten views the text every socket receives through the port equals the
    text of the old path's body, `_push_session_update(sid, {"type": t, **state})`: same
    sockets (another chat's and another account's get nothing), keys, order and values. And
    a chatless view of a room turn takes the room lane with the same roomId.
    MUTATION: build {**data, "type": t}, or route by user_scope_id - red."""
    _add_bob_elsewhere(web)
    for view, state in _VIEWS.items():
        web._push_session_update(CHAT_A, {"type": view, **json.loads(json.dumps(state))})
        before = _take(web)
        agent_events.publish(None, view, state, session_id=CHAT_A)
        after = _take(web)
        assert before["a"], f"{view}: the old call reached nobody, the case proves nothing"
        assert before["b"] == before["a2"] == before["c"] == []
        assert after == before, (view, before, after)
    web.agent_instance = SimpleNamespace(_room_turn={"room_id": ROOM_PROVEN},
                                         _current_user_scope_id=ALICE)
    producer = _agent(current_session_id=None, _room_turn={"room_id": ROOM_PROVEN})
    try:
        for view, state in _VIEWS.items():
            web._push_session_update(None, {"type": view, **json.loads(json.dumps(state))})
            before = _take(web)
            with agent_events.producing(producer):
                agent_events.publish(None, view, state, session_id=None)
            after = _take(web)
            assert before["a"] and before["a2"], f"{view}: the room lane reached nobody"
            assert before["b"] == before["c"] == []
            assert after == before, (view, before, after)
            assert json.loads(after["a"][0])["roomId"] == ROOM_PROVEN
    finally:
        web.agent_instance = None


@pytest.mark.parametrize("tls, port", [(False, 8001), (True, 8005)])
def test_child_post_is_byte_identical(monkeypatch, tls, port):
    """In a child the POST is the one the deleted bridge sent: the stream endpoint at the
    internal address, `{"type": t, **state, "sessionId": sid}` plus the child's room, in that
    order, timeout 1.5. MUTATION: post to /api/workflow/update, or change the relay's
    default timeout - red."""
    from vaf.core import parent_relay
    from vaf.core.config import Config
    import requests
    real_get = Config.get
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: tls if k == "local_network_tls_enabled" else real_get(k, d)))
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    monkeypatch.setenv("VAF_ROOM_ID", "room-r3")
    # The pool's worker runs the post inline, so the test reads it without waiting.
    monkeypatch.setattr(parent_relay, "_POOL",
                        SimpleNamespace(submit=lambda fn, *a, **k: fn(*a, **k)))
    posts = []
    monkeypatch.setattr(requests.Session, "post", lambda self, url, json=None, timeout=None: posts.append(
        (url, json, timeout)))
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    for view, state in _VIEWS.items():
        agent_events.publish(None, view, state, session_id=CHAT_A)
    url = f"http://127.0.0.1:{port}/api/subagent/stream"
    assert posts == [(url, {"type": view, **state, "sessionId": CHAT_A, "roomId": "room-r3"},
                      1.5) for view, state in _VIEWS.items()]
    assert [list(body) for _, body, _ in posts] == [
        ["type", *state, "sessionId", "roomId"] for state in _VIEWS.values()]


def test_a_child_view_for_a_dead_room_reaches_nobody(web, monkeypatch):
    """End to end in the child lane: the real listener relays a chatless view stamped with
    the child's room, and the real endpoint delivers it. A room that cannot be proven (deleted
    or unreadable while its child streams) reaches no connection of any account; a proven
    room reaches its tenant's connections only.
    MUTATION: let receive_subagent_stream fall through to manager.broadcast for an
    unprovable room without a session - red."""
    ws_mod = web_server
    _add_bob_elsewhere(web)
    monkeypatch.setattr(ws_mod, "manager", web)
    monkeypatch.setattr(web, "room_owner_scope",
                        lambda rid: ALICE if rid == ROOM_PROVEN else None)
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")

    def relay_to_endpoint(payload, **_kw):
        update = ws_mod.SubAgentStreamUpdate(**payload)
        asyncio.run(ws_mod.receive_subagent_stream(update, _caller={}))

    monkeypatch.setattr(web_interface, "relay", relay_to_endpoint)
    monkeypatch.setenv("VAF_ROOM_ID", "room-gone")
    for view, state in _VIEWS.items():
        agent_events.publish(None, view, state, session_id=None)
    assert all(v == [] for v in _take(web).values()), "a dead room's view reached someone"
    monkeypatch.setenv("VAF_ROOM_ID", ROOM_PROVEN)
    for view, state in _VIEWS.items():
        agent_events.publish(None, view, state, session_id=None)
    out = _take(web)
    assert out["b"] == [] and out["c"] == [], "a room view reached another account"
    assert len(out["a"]) == len(out["a2"]) == len(_VIEWS)
    assert {json.loads(x)["roomId"] for x in out["a"]} == {ROOM_PROVEN}
    # The coder's own publisher, room-only (no chat, no producing agent): the same audience.
    from vaf.core.progress import StatePublisher
    assert StatePublisher("coder_state").publish({"loop": 1}, session_id="") is True
    out = _take(web)
    assert out["b"] == [] and out["c"] == [] and len(out["a"]) == len(out["a2"]) == 1
    assert json.loads(out["a"][0]) == {"type": "coder_state", "loop": 1, "roomId": ROOM_PROVEN}


def test_a_flagged_server_relays_the_events_own_room(monkeypatch, relayed):
    """The child flag raised inside the server for an in-process workflow step, where a room
    turn's agent produces the view: no VAF_ROOM_ID, so the event's own room addresses it, and
    the endpoint proves it. The process's room still wins when there is one.
    MUTATION: read only VAF_ROOM_ID in the child branch - red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    view, state = "browser_state", _VIEWS["browser_state"]
    deliver(_event(view, dict(state), session_id=None, room_id="room-turn"))
    monkeypatch.setenv("VAF_ROOM_ID", "room-env")
    deliver(_event(view, dict(state), session_id=None, room_id="room-turn"))
    assert relayed == [({"type": view, **state, "roomId": "room-turn"}, {}),
                       ({"type": view, **state, "roomId": "room-env"}, {})]
    assert calls == []


def test_a_blank_stamp_is_no_address_at_the_listener(monkeypatch, relayed):
    """The listener reads the address as the endpoint does (parent_relay.address): a chat or
    a room of spaces is none, so such a view is not relayed, and what is relayed is stripped.
    MUTATION: test the raw values (payload.get) instead of the stripped address - red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    view, state = "coder_state", _VIEWS["coder_state"]
    deliver(_event(view, dict(state, roomId=" "), session_id=None))
    deliver(_event(view, dict(state, roomId=" "), session_id=" "))
    monkeypatch.setenv("VAF_ROOM_ID", "  ")
    deliver(_event(view, dict(state), session_id=" "))
    assert relayed == [] and calls == []
    deliver(_event(view, dict(state, roomId=" room-own "), session_id=" chat-x "))
    assert relayed == [({"type": view, **state, "roomId": "room-own", "sessionId": "chat-x"}, {})]


def test_a_local_room_view_asks_the_room_once(web, local):
    """A chatless local view goes to the room's tenant the listener proved, directly: a room
    whose answer changes right after (the manifest cache ran out, the room was closed) can
    never send the view to every connection. MUTATION: send it through
    _push_session_update(None, ...) again, which asks the room a second time - red."""
    _add_bob_elsewhere(web)
    answers = iter([ALICE])
    web.room_audience = lambda room: next(answers, None)
    producer = _agent(current_session_id=None, _room_turn={"room_id": ROOM_PROVEN})
    with agent_events.producing(producer):
        agent_events.publish(None, "browser_frame_update", _VIEWS["browser_frame_update"],
                             session_id=None)
    out = _take(web)
    assert out["b"] == [] and out["c"] == [], "a room view reached another account"
    assert len(out["a"]) == len(out["a2"]) == 1
    assert json.loads(out["a"][0])["roomId"] == ROOM_PROVEN


# ── narration (new_log, vaf/core/narration.py) ──────────────────────────────────────

_ENTRY = {"timestamp": "2026-01-01T10:00:00", "message": "RAG: 2 hit(s)", "level": "info",
          "source": "System"}


def _line(session_id=CHAT_A, user_scope_id=ALICE, room_id=None, entry=None):
    return _event("new_log", {"entry": dict(entry or _ENTRY)}, session_id=session_id,
                  user_scope_id=user_scope_id, room_id=room_id)


def test_a_narration_line_reaches_its_chat_as_the_log_frame(web):
    """The frame is the one `WebInterfaceManager.log` sent, key for key and in order:
    `type`, `entry` (timestamp, message, level, source), `sessionId`; only the chat's
    sockets get it. MUTATION: send the entry under another key - red."""
    from vaf.core import subagent_ipc as ipc
    from vaf.core.narration import narrate
    token = ipc._session_ctx.set(CHAT_A)
    try:
        narrate("System", "RAG: 2 hit(s)")
    finally:
        ipc._session_ctx.reset(token)
    out = _take(web)
    assert out["b"] == [] and out["a2"] == []
    (raw,) = out["a"]
    pairs = _pairs(raw)
    assert [k for k, _ in pairs] == ["type", "entry", "sessionId"]
    frame = json.loads(raw)
    assert frame == {"type": "new_log", "entry": {
        "timestamp": frame["entry"]["timestamp"], "message": "RAG: 2 hit(s)",
        "level": "info", "source": "System"}, "sessionId": CHAT_A}
    assert [k for k, _ in dict(pairs)["entry"]] == ["timestamp", "message", "level", "source"]


class _Clock:
    """The listener's clock, moved by hand: `monotonic` is the window's, `time` the wall clock
    the window must not read. Every other name of the time module is the real one."""

    def __init__(self, monkeypatch, start=1000.0):
        self.mono = start
        self.wall = 1_700_000_000.0
        real = {name: getattr(time, name) for name in dir(time) if not name.startswith("_")}
        real.update(monotonic=lambda: self.mono, time=lambda: self.wall)
        monkeypatch.setattr(web_interface, "time", SimpleNamespace(**real))


def _sent(calls):
    """Who was sent a line, in order: the chat or the account the frame went to."""
    return [(c[0], c[1]) for c in calls if c[0] in ("_push_session_update", "push_update_to_user")]


def test_narration_lines_are_throttled_per_audience(monkeypatch):
    """Two lines of one chat inside `LOG_PUSH_THROTTLE_SEC` give one frame; a line for another
    account's chat inside that window gets its own; a line that reaches nobody takes no
    window; after the window the same chat gets its next line, at the window's exact edge (a
    clock from 0, so 0.35 - 0 is 0.35 in float). MUTATION: drop the window check - red; one
    constant key for every audience - red; `<=` for `<` - red."""
    calls = _recorder(monkeypatch)
    clock = _Clock(monkeypatch, start=0.0)
    deliver = web_interface._deliver_agent_event
    deliver(_line(session_id=None, user_scope_id=None))
    assert web_interface._log_windows == {}, "a line that reached nobody took a window"
    deliver(_line())
    deliver(_line(entry=dict(_ENTRY, message="second")))
    deliver(_line(session_id=CHAT_B, user_scope_id=BOB))
    deliver(_line(session_id=None, user_scope_id=BOB))
    assert _sent(calls) == [("_push_session_update", CHAT_A), ("_push_session_update", CHAT_B),
                            ("push_update_to_user", BOB)]
    assert calls[0][2]["entry"]["message"] == "RAG: 2 hit(s)"
    clock.mono = web_interface.LOG_PUSH_THROTTLE_SEC - 0.01
    deliver(_line(entry=dict(_ENTRY, message="third")))
    assert len(_sent(calls)) == 3
    clock.mono = web_interface.LOG_PUSH_THROTTLE_SEC
    deliver(_line(entry=dict(_ENTRY, message="fourth")))
    assert _sent(calls)[-1] == ("_push_session_update", CHAT_A)
    assert calls[-1][2]["entry"]["message"] == "fourth"


def test_a_room_line_takes_its_rooms_window(monkeypatch):
    """A room's tenant view has its own window, apart from the tenant's account: a room line
    and an account line of the same person inside one window are both sent. MUTATION: key a
    room line by its tenant's account - red."""
    calls = _recorder(monkeypatch)
    _Clock(monkeypatch)
    deliver = web_interface._deliver_agent_event
    deliver(_line(session_id=None, room_id=ROOM_PROVEN))
    deliver(_line(session_id=None, room_id=ROOM_PROVEN))
    deliver(_line(session_id=None, user_scope_id=ALICE))
    assert _sent(calls) == [("push_update_to_user", ALICE), ("push_update_to_user", ALICE)]
    assert calls[0][2]["roomId"] == ROOM_PROVEN and "roomId" not in calls[1][2]


def test_the_window_reads_the_monotonic_clock(monkeypatch):
    """A wall clock stepped back by an hour between two lines of one chat, with the monotonic
    clock one second on, does not block the second line. MUTATION: read `time.time()` in the
    window - red."""
    calls = _recorder(monkeypatch)
    clock = _Clock(monkeypatch)
    deliver = web_interface._deliver_agent_event
    deliver(_line())
    clock.wall -= 3600
    clock.mono += 1.0
    deliver(_line(entry=dict(_ENTRY, message="after the step")))
    assert [c[2]["entry"]["message"] for c in calls] == ["RAG: 2 hit(s)", "after the step"]


def test_the_window_store_stays_bounded(monkeypatch):
    """Lines for 5000 distinct chats, the clock past the window between batches of 100: the
    store keeps at most `_LOG_WINDOWS_PRUNE_AT` + 100 keys. MUTATION: delete the prune - red."""
    calls = _recorder(monkeypatch)
    clock = _Clock(monkeypatch)
    deliver = web_interface._deliver_agent_event
    peak = 0
    for batch in range(50):
        for n in range(100):
            deliver(_line(session_id=f"chat-{batch}-{n}"))
            peak = max(peak, len(web_interface._log_windows))
        clock.mono += web_interface.LOG_PUSH_THROTTLE_SEC
    assert len(calls) == 5000
    assert peak <= web_interface._LOG_WINDOWS_PRUNE_AT + 100, peak


@pytest.mark.parametrize("distinct", [False, True])
def test_one_window_is_taken_once_across_threads(monkeypatch, distinct):
    """Eight threads, 200 lines each, at one frozen instant: one frame for one chat, one frame
    per chat for eight chats. The gap between a thread's check and its record is a few
    bytecodes that a real thread switch rarely meets, so the store and the lock open it on
    purpose: a thread that found no window waits on each release of the lock until another
    thread holds it, and on its record until another thread checked (50 ms at most each).
    With check and record under one hold of the lock, nobody can check in between and the
    waits just end. MUTATION: check and record in two separate lock blocks, or no lock at all
    - red (two threads take one window)."""
    import sys
    calls = []
    lock = threading.Lock()

    class _Store(dict):
        def __init__(self):
            super().__init__()
            self.checked = threading.Event()
            self.recording = None
            self.found_none = set()

        def get(self, key, default=None):
            if self.recording not in (None, threading.get_ident()):
                self.checked.set()
            value = super().get(key, default)
            if value is None:
                self.found_none.add(threading.get_ident())
            return value

        def __setitem__(self, key, value):
            self.checked.clear()
            self.recording = threading.get_ident()
            self.checked.wait(0.05)
            self.recording = None
            super().__setitem__(key, value)

    class _Lock:
        def __init__(self, store):
            self.lock = threading.Lock()
            self.store = store
            self.taken = threading.Event()

        def __enter__(self):
            self.lock.acquire()
            self.taken.set()
            return self

        def __exit__(self, *exc):
            me = threading.get_ident()
            waiting = me in self.store.found_none
            self.store.found_none.discard(me)
            if waiting:
                self.taken.clear()
            self.lock.release()
            if waiting:
                self.taken.wait(0.05)
            return False

    store = _Store()
    monkeypatch.setattr(web_interface, "_log_windows", store)
    monkeypatch.setattr(web_interface, "_log_windows_lock", _Lock(store))

    def push(sid, data):
        with lock:
            calls.append(sid)

    calls_rec = _recorder(monkeypatch)
    fake = web_interface.get_web_interface()
    fake._push_session_update = push
    _Clock(monkeypatch)
    start = threading.Barrier(8)

    def run(i):
        start.wait()
        for _ in range(200):
            web_interface._deliver_agent_event(_line(session_id=f"chat-{i}" if distinct else CHAT_A))

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=run, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
    finally:
        sys.setswitchinterval(interval)
    assert calls_rec == []
    if distinct:
        assert sorted(calls) == sorted(f"chat-{i}" for i in range(8))
    else:
        assert calls == [CHAT_A]


def test_one_busy_chat_no_longer_silences_another_account(monkeypatch):
    """Chat A narrates 20 lines a second, chat B of another account one line a second, for 60
    simulated seconds (B offset by 0.137 s): B gets every one of its 60 lines, where the
    process-wide window gave it none. MUTATION: one window for the whole process - red (B 0 of
    60)."""
    calls = _recorder(monkeypatch)
    clock = _Clock(monkeypatch, start=0.0)
    deliver = web_interface._deliver_agent_event
    events = [(i * 0.05, CHAT_A, ALICE) for i in range(1200)]
    events += [(0.137 + i * 1.0, CHAT_B, BOB) for i in range(60)]
    for at, chat, account in sorted(events):
        clock.mono = at
        deliver(_line(session_id=chat, user_scope_id=account))
    sent = [c[1] for c in _sent(calls)]
    assert sent.count(CHAT_B) == 60
    assert 0 < sent.count(CHAT_A) < 1200


def test_a_room_turns_chat_line_shares_the_rooms_window(monkeypatch):
    """A room turn's line with a chat goes to the room's view of the acting account, as a
    chatless line of that room does: one window for the two, so the room's step list gets
    one line per window. A plain line of the same chat has the chat's own. MUTATION: key a
    chat line by its chat always - red."""
    calls = _recorder(monkeypatch)
    _Clock(monkeypatch)
    deliver = web_interface._deliver_agent_event
    deliver(_line(room_id=ROOM_PROVEN))
    deliver(_line(session_id=None, room_id=ROOM_PROVEN))
    deliver(_line())
    assert _sent(calls) == [("_push_session_update", CHAT_A), ("_push_session_update", CHAT_A)]
    assert ("room", ROOM_PROVEN, ALICE) in web_interface._log_windows


def test_two_accounts_in_one_room_have_a_window_each(monkeypatch):
    """Chatless lines of Alice's and Bob's room turns in one shared room go to each producer's
    own screen: Bob's line inside Alice's window is still sent. MUTATION: key a room line by
    the room alone - red."""
    calls = _recorder(monkeypatch)
    _Clock(monkeypatch)
    deliver = web_interface._deliver_agent_event
    deliver(_line(session_id=None, room_id=ROOM_PROVEN, user_scope_id=ALICE))
    deliver(_line(session_id=None, room_id=ROOM_PROVEN, user_scope_id=BOB))
    deliver(_line(session_id=None, room_id=ROOM_PROVEN, user_scope_id=BOB))
    assert _sent(calls) == [("push_update_to_user", ALICE), ("push_update_to_user", BOB)]


def test_the_window_starts_when_the_line_is_admitted(monkeypatch):
    """The room's owner may be a disk read: a lookup that took 0.4 s must not let the next
    line in 0.01 s after the first was sent. The clock is read at admission, under the lock.
    MUTATION: read the clock before the audience is resolved - red."""
    calls = _recorder(monkeypatch)
    clock = _Clock(monkeypatch)
    fake = web_interface.get_web_interface()
    slow = [0.4]

    def lookup(room):
        clock.mono += slow.pop() if slow else 0.0
        return ALICE if room == ROOM_PROVEN else None

    fake.room_audience = lookup
    deliver = web_interface._deliver_agent_event
    deliver(_line(session_id=None, room_id=ROOM_PROVEN))
    clock.mono += 0.01
    deliver(_line(session_id=None, room_id=ROOM_PROVEN))
    assert _sent(calls) == [("push_update_to_user", ALICE)]


def test_a_line_that_cannot_leave_takes_no_window(monkeypatch):
    """Without the server's loop a room or account line is sent nowhere, and a chat line only
    by the post to the server while that post is not paused: such a line takes no window, so
    the first line after the loop is back is sent. MUTATION: take the window whether or not
    the line can leave - red."""
    from vaf.core.outage import OutageMemory
    calls = _recorder(monkeypatch, loop=False)
    _Clock(monkeypatch)
    fake = web_interface.get_web_interface()
    down = OutageMemory(60.0)
    down.failed(web_interface.internal_api_base())
    monkeypatch.setattr(web_interface, "LOCAL_API_DOWN", down)
    deliver = web_interface._deliver_agent_event
    deliver(_line(session_id=None, user_scope_id=BOB))
    deliver(_line(session_id=None, room_id=ROOM_PROVEN))
    deliver(_line())
    assert calls == [] and web_interface._log_windows == {}
    monkeypatch.setattr(web_interface, "LOCAL_API_DOWN", OutageMemory(60.0))
    deliver(_line())
    assert _sent(calls) == [("_push_session_update", CHAT_A)]
    fake._server_loop = object()
    deliver(_line(session_id=None, user_scope_id=BOB))
    deliver(_line(session_id=None, room_id=ROOM_PROVEN))
    assert _sent(calls)[1:] == [("push_update_to_user", BOB), ("push_update_to_user", ALICE)]


def test_a_posted_line_is_admitted_once_by_its_own_process(web, monkeypatch):
    """A line is admitted by the process that produced it and not again at the server's
    endpoint. The server itself posts to its endpoint while its loop is gone: the line took
    its chat's window on the way out, and a second admission there refused it in the same
    store. A child's line within the window of the server's own line is delivered too (one
    line per window from each process, the named boundary of `_admit_step_line`). A posted
    line with no address is dropped and logged, never sent to every connection.
    MUTATION: admit a posted `new_log` at the endpoint as well - red; let an addressless one
    through - red (every connection)."""
    from vaf.core import subagent_ipc as ipc
    from vaf.core.narration import narrate
    from vaf.core.outage import OutageMemory
    _Clock(monkeypatch)
    monkeypatch.setattr(web_server, "manager", web)
    dropped = []
    monkeypatch.setattr(web_server, "append_domain_log",
                        lambda lane, text: dropped.append(text) if "[DROP]" in text else None)

    def post(body):
        update = web_server.SubAgentStreamUpdate(**body)
        asyncio.run(web_server.receive_subagent_stream(update, _caller={}))

    monkeypatch.setattr(web_interface, "send",
                        lambda path, body, timeout=None, base=None: post(body))
    monkeypatch.setattr(web_interface, "LOCAL_API_DOWN", OutageMemory(60.0))
    loop = web._server_loop
    token = ipc._session_ctx.set(CHAT_A)
    web._server_loop = None
    try:
        narrate("System", "posted to its own endpoint")
    finally:
        web._server_loop = loop
        ipc._session_ctx.reset(token)
    out = _take(web)
    assert [json.loads(x)["entry"]["message"] for x in out["a"]] == ["posted to its own endpoint"]
    assert ("chat", CHAT_A) in web_interface._log_windows
    line = {"type": "new_log", "entry": dict(_ENTRY, message="from a child")}
    post(dict(line, sessionId=CHAT_A))
    assert [json.loads(x)["entry"]["message"] for x in _take(web)["a"]] == ["from a child"]
    before = dict(web_interface._log_windows)
    post(dict(line))
    post(dict(line, sessionId="  "))
    assert all(v == [] for v in _take(web).values()), "a line of nobody reached a connection"
    assert web_interface._log_windows == before
    assert len(dropped) == 2 and "new_log with no address" in dropped[0]


def _window_model(events):
    """The reference the listener must match: a plain dict of the last line sent per audience
    key; a line goes out when its audience's last one is at least the window old."""
    last, out = {}, []
    for at, session, room, account in events:
        session, room, account = session.strip(), room.strip(), account.strip()
        if session:
            # A room turn's chat line goes to the room's view of the acting account.
            key = ("room", room, account) if room and account else ("chat", session)
            target = ("_push_session_update", session)
        elif room == ROOM_PROVEN:
            scope = account or ALICE
            key, target = ("room", room, scope), ("push_update_to_user", scope)
        elif account:
            key, target = ("account", account), ("push_update_to_user", account)
        else:
            continue
        if key in last and at - last[key] < web_interface.LOG_PUSH_THROTTLE_SEC:
            continue
        last[key] = at
        out.append(target)
    return out


def test_the_window_matches_its_reference_model_fuzz(monkeypatch):
    """Seeded random sequences of up to 60 lines (time steps of 0 to 0.8 s; six chats, two
    rooms, three accounts and nobody): the frames sent equal the reference model's, line by
    line. `VAF_FUZZ_DRAWS` raises the draw count outside the suite."""
    import os
    import random
    calls = _recorder(monkeypatch)
    clock = _Clock(monkeypatch)
    deliver = web_interface._deliver_agent_event
    chats = ["", "  ", "c1", "c2", "c3", "c4", "c5", "c6"]
    rooms = ["", ROOM_PROVEN, "room-unproven"]
    accounts = ["", ALICE, BOB, "ab12cd34-0000-4000-8000-00000000000c"]
    rng = random.Random(633)
    draws = int(os.environ.get("VAF_FUZZ_DRAWS") or 300)
    for draw in range(draws):
        web_interface._log_windows.clear()
        calls.clear()
        at, events = 0.0, []
        for _ in range(rng.randint(1, 60)):
            at += rng.choice([0.0, 0.0, 0.1, 0.34, 0.35, 0.36, rng.uniform(0, 0.8)])
            # The absolute instant, so the model subtracts the same floats as the listener.
            events.append((1000.0 + at, rng.choice(chats), rng.choice(rooms),
                           rng.choice(accounts)))
        for at, session, room, account in events:
            clock.mono = at
            deliver(_line(session_id=session or None, room_id=room or None,
                          user_scope_id=account or None))
        assert _sent(calls) == _window_model(events), (draw, events)


def test_narration_routes_chat_then_room_then_account_then_nobody(monkeypatch):
    """A line names search queries, file names and tool output: it goes to its chat, else its
    room's proven tenant, else its account, else nowhere, and never to every connection.
    MUTATION: send a line with no address through `push_update` - red; drop the account
    lane - red."""
    calls = _recorder(monkeypatch)
    fake = web_interface.get_web_interface()
    deliver = web_interface._deliver_agent_event
    frame = {"type": "new_log", "entry": dict(_ENTRY)}
    cases = [
        (_line(), [("_push_session_update", CHAT_A, frame)]),
        (_line(session_id=None, room_id=ROOM_PROVEN),
         [("push_update_to_user", ALICE, dict(frame, roomId=ROOM_PROVEN))]),
        (_line(session_id=None, user_scope_id=BOB, room_id="room-unproven"),
         [("push_update_to_user", BOB, frame)]),
        (_line(session_id=None, user_scope_id=BOB),
         [("push_update_to_user", BOB, frame)]),
        (_line(session_id=None, user_scope_id=None), []),
        (_line(session_id="  ", user_scope_id="  ", room_id="  "), []),
    ]
    for event, expected in cases:
        web_interface._log_windows.clear()
        calls.clear()
        deliver(event)
        assert calls == expected, event
    assert not [c for c in calls if c[0] in ("push_update", "broadcast")]


def test_a_narration_line_without_its_entry_is_not_sent(monkeypatch):
    """The masking withheld the event (empty data): nothing to show, nothing sent."""
    calls = _recorder(monkeypatch)
    web_interface._deliver_agent_event(_event("new_log", {}))
    web_interface._deliver_agent_event(_event("new_log", {"entry": "x"}))
    assert calls == []


def test_a_line_follows_its_own_chat_not_the_registered_agents_room(web):
    """While the server's registered agent runs a room turn of Alice, a line a thread
    declares for chat B with Bob's account reaches chat B's subscribers, never Alice's
    sockets. MUTATION: deliver `new_log` without setting `_LISTENER_ROUTE` - red."""
    from vaf.core import log_helper
    from vaf.core import subagent_ipc as ipc
    from vaf.core.narration import narrate
    web.agent_instance = SimpleNamespace(_room_turn={"room_id": ROOM_PROVEN},
                                         _current_user_scope_id=ALICE)
    # Declared and then reset by token: a declared None would outlive the test and hide
    # VAF_SESSION_ID from the next one.
    tokens = [(ipc._session_ctx, ipc._session_ctx.set(CHAT_B)),
              (ipc._room_ctx, ipc._room_ctx.set(None)),
              (log_helper._log_scope_ctx, log_helper._log_scope_ctx.set(BOB))]
    try:
        narrate("System", "BOB7Q line")
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
    out = _take(web)
    assert out["a"] == [], "the line followed the registered agent's room to Alice"
    assert len(out["b"]) == 1 and len(out["a2"]) == 1
    assert "roomId" not in json.loads(out["b"][0])


@pytest.mark.parametrize("level", ["normal", "highlight", "dim", "info"])
def test_every_narration_level_reaches_the_chat(monkeypatch, level):
    """The listener checks the entry, not its level: a line of any of the seven levels (a style
    such as "bold red" arrives as "normal") is sent. MUTATION: send only info, warning and
    error - red."""
    calls = _recorder(monkeypatch)
    web_interface._deliver_agent_event(_line(entry=dict(_ENTRY, level=level)))
    assert [(c[0], c[2]["entry"]["level"]) for c in calls] == [("_push_session_update", level)]
