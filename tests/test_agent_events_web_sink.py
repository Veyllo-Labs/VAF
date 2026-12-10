# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's web interface as a listener of the event port: what it maps, where it delivers, and
that every frame is byte for byte the one the engine's direct call produced before.

The frames are compared against the OLD path itself, not against a written expectation: the
same manager method the engine used to call (`emit_tool_update`, `_push_session_update`,
`push_update_to_user`) is called with the same arguments, and the text a subscribed socket
receives is compared key by key and in order. Driven through a real manager with a live loop
on its own thread and sockets that keep the raw text they were sent.
"""
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

import vaf.core.web_interface as web_interface
from vaf.core import agent_events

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

def _recorder(monkeypatch):
    calls = []
    fake = SimpleNamespace(
        emit_tool_update=lambda *a, **k: calls.append(("emit_tool_update", a, k)),
        _push_session_update=lambda sid, data: calls.append(("_push_session_update", sid, data)),
        push_update_to_user=lambda uid, data: calls.append(("push_update_to_user", uid, data)),
    )
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: fake)
    return calls


def _event(event_type, data, session_id=CHAT_A, user_scope_id=ALICE):
    return agent_events.AgentEvent(event_type, data, session_id, user_scope_id, "t1", None,
                                   None, "chat", False)


def test_the_sink_maps_exactly_five_types(monkeypatch):
    """MUTATION: map any other type, or send context_status with its keys reordered - red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    for slot_type in ("round_start", "tool_start", "tool_end", "gate_bypassed", "llm_start",
                      "llm_end", "file_created", "something_new"):
        deliver(_event(slot_type, {"x": 1}))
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


def test_a_gate_event_produces_no_frame(monkeypatch):
    """The confirmation dialog has its own lane: mapped here too, it would show twice.
    MUTATION: map gate_required - red."""
    calls = _recorder(monkeypatch)
    for t in ("gate_required", "gate_decision"):
        web_interface._deliver_agent_event(_event(t, {"gate_id": "g1", "tool": "bash"}))
    assert calls == []


def test_the_sink_never_raises(monkeypatch):
    def broken():
        raise RuntimeError("no manager")

    monkeypatch.setattr(web_interface, "get_web_interface", broken)
    web_interface._deliver_agent_event(_event("context_status", {"stats": {}}))
    web_interface._deliver_agent_event(_event("tool_update", {}))   # missing keys
    web_interface._deliver_agent_event(object())


# ── the wire, byte for byte ─────────────────────────────────────────────────────

def _strip_time(pairs):
    return [(k, "<present>" if k == "timestamp" else v) for k, v in pairs]


def test_each_frame_is_byte_identical(web):
    """For each of the five types the frame through the port equals the frame of the call
    the engine used to make. MUTATION: build {**d, "type": t}, or drop the aborted
    forwarding - red."""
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
