# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The event port (`vaf/core/agent_events.py`): one stream of stamped events per agent that
any number of listeners hear, with the agent's sink as its first and unchanged subscriber.

Three kinds of test. The registry and the delivery are driven directly on stand-in agents
(the order, the copies, the errors, the registration rules). The engine is driven through the
REAL ``Agent.chat_step`` with only the model replaced: the stamps a chat turn, a room turn and
an automation carry, the tool cards it publishes, and that the sink still hears exactly its
own vocabulary. And two static guards: the UI event types are produced only through the
port, and the converted sites reach no web module.

The process-wide list is emptied for every test here, so VAF's own web listener (registered
when any test imported the web module) is not part of what these tests count.
"""
import ast
import asyncio
import contextvars
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import agent_events
from vaf.core.platform import Platform

ROOT = Path(__file__).resolve().parents[1]
SESSION = "green123456"
SCOPE = "ab12cd34-0000-4000-8000-00000000000a"
UI_TYPES = ("tool_update", "context_status", "context_checkpoint", "real_context_payload",
            "cross_chat_hints")


@pytest.fixture(autouse=True)
def _no_process_listeners(monkeypatch):
    monkeypatch.setattr(agent_events, "_listeners", ())


def _agent_ns(**attrs):
    return SimpleNamespace(**attrs)


# ── the module ──────────────────────────────────────────────────────────────────

def test_the_module_is_stdlib_only():
    """MUTATION: import vaf.core.subagent_ipc (or the web module) at the module top - red."""
    code = ("import sys, vaf.core.agent_events\n"
            "bad = [m for m in ('vaf.core.agent', 'vaf.core.web_interface', 'fastapi',\n"
            "                   'vaf.core.subagent_ipc') if m in sys.modules]\n"
            "print(','.join(bad))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=60, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", f"importing the port loaded: {out.stdout.strip()}"


def test_the_event_fields_in_order():
    """MUTATION: swap two fields of AgentEvent - red."""
    import dataclasses
    assert [f.name for f in dataclasses.fields(agent_events.AgentEvent)] == [
        "type", "data", "session_id", "user_scope_id", "turn_id", "tool_call_id", "room_id",
        "run_kind", "background"]
    event = agent_events.AgentEvent("tool_start", {}, None, None, None, None, None, None, False)
    with pytest.raises(dataclasses.FrozenInstanceError):
        event.type = "other"


# ── registration ────────────────────────────────────────────────────────────────

class _AsyncCall:
    async def __call__(self, event):
        return None


async def _async_listener(event):
    return None


@pytest.mark.parametrize("bad", [None, 42, "listener", _async_listener, _AsyncCall()])
def test_registration_refuses_what_cannot_be_called(bad):
    """Three doors, one rule. MUTATION: drop the coroutine check - red for the two async
    shapes on every door."""
    import vaf
    with pytest.raises(TypeError):
        agent_events.add_event_listener(bad)
    with pytest.raises(TypeError):
        agent_events.add_agent_listener(_agent_ns(), bad)
    facade = vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"})
    with pytest.raises(TypeError):
        facade.add_event_listener(bad)
    assert agent_events._listeners == ()


def test_adding_twice_delivers_once():
    """MUTATION: append unconditionally in either add - red."""
    heard = []
    agent = _agent_ns()
    agent_events.add_event_listener(heard.append)
    agent_events.add_event_listener(heard.append)
    agent_events.add_agent_listener(agent, heard.append)
    agent_events.add_agent_listener(agent, heard.append)
    agent_events.emit(agent, {"type": "round_start", "round": 1})
    # Once as the agent's listener and once as the process's: two registrations, not four.
    assert len(heard) == 2
    agent_events.remove_event_listener(heard.append)
    agent_events.remove_event_listener(heard.append)          # absent now: no error
    agent_events.remove_agent_listener(agent, heard.append)
    agent_events.remove_agent_listener(_agent_ns(), heard.append)
    agent_events.emit(agent, {"type": "round_start", "round": 2})
    assert len(heard) == 2


def test_a_listener_removed_during_delivery_hears_nothing_later():
    """A listener that removes itself costs the others nothing. MUTATION: deliver from a
    list that the remove edits in place - the second listener misses the event - red."""
    first, second = [], []

    def once(event):
        first.append(event.data["n"])
        agent_events.remove_event_listener(once)

    agent_events.add_event_listener(once)
    agent_events.add_event_listener(lambda e: second.append(e.data["n"]))
    agent = _agent_ns()
    agent_events.emit(agent, {"type": "round_start", "n": 1})
    agent_events.emit(agent, {"type": "round_start", "n": 2})
    assert first == [1]
    assert second == [1, 2]


# ── delivery ────────────────────────────────────────────────────────────────────

def test_order_slot_agent_process():
    """MUTATION: process listeners before the agent's - red."""
    order = []
    evt = {"type": "tool_start", "tool": "read_file", "args": {"path": "a"}}
    agent = _agent_ns(_event_sink=lambda e: order.append(("slot", e)))
    agent_events.add_agent_listener(agent, lambda e: order.append(("agent", e.type)))
    agent_events.add_agent_listener(agent, lambda e: order.append(("agent2", e.type)))
    agent_events.add_event_listener(lambda e: order.append(("process", e.type)))
    agent_events.emit(agent, evt)
    assert [o[0] for o in order] == ["slot", "agent", "agent2", "process"]
    assert order[0][1] is evt, "the slot gets the original dict object"


def test_each_listener_gets_its_own_copy():
    """MUTATION: hand every listener the same copy, or take the copy after the slot - red."""
    seen = []
    evt = {"type": "tool_start", "tool": "t", "args": {"nested": {"v": [1]}}}

    def slot(e):
        e["args"]["nested"]["v"].append("slot")

    def mutate(e):
        seen.append(json.dumps(e.data))
        e.data["args"]["nested"]["v"].append("first")

    agent = _agent_ns(_event_sink=slot)
    agent_events.add_agent_listener(agent, mutate)
    agent_events.add_event_listener(lambda e: seen.append(json.dumps(e.data)))
    agent_events.emit(agent, evt)
    expected = json.dumps({"tool": "t", "args": {"nested": {"v": [1]}}})
    assert seen == [expected, expected]


def test_a_raising_listener_stops_nothing():
    """MUTATION: remove the per-listener try - red (the second listener and the caller)."""
    heard = []

    def boom(event):
        raise RuntimeError("broken listener")

    def broken_slot(evt):
        raise RuntimeError("broken sink")

    agent = _agent_ns(_event_sink=broken_slot)
    agent_events.add_agent_listener(agent, boom)
    agent_events.add_event_listener(boom)
    agent_events.add_event_listener(heard.append)
    agent_events.emit(agent, {"type": "round_start", "round": 1})
    agent_events.publish(agent, "context_status", {"stats": {}}, session_id="s")
    assert [e.type for e in heard] == ["round_start", "context_status"]


def test_the_slot_never_hears_a_port_type():
    """MUTATION: let publish call the slot - red."""
    slot, heard = [], []
    agent = _agent_ns(_event_sink=slot.append)
    agent_events.add_agent_listener(agent, heard.append)
    for t in UI_TYPES:
        agent_events.publish(agent, t, {"x": 1})
    assert slot == []
    assert [e.type for e in heard] == list(UI_TYPES)


def test_nobody_listening_costs_no_copy_and_no_stamp(monkeypatch):
    """The fast path: no listener, so publish returns at once and emit only calls the slot."""
    monkeypatch.setattr(agent_events, "_stamp", lambda *a: pytest.fail("stamped for nobody"))
    monkeypatch.setattr(agent_events, "_copy", lambda *a: pytest.fail("copied for nobody"))
    slot = []
    agent = _agent_ns(_event_sink=slot.append)
    agent_events.publish(agent, "tool_update", {"subType": "start"})
    agent_events.emit(agent, {"type": "round_start", "round": 1})
    assert slot == [{"type": "round_start", "round": 1}]


# ── stamps ──────────────────────────────────────────────────────────────────────

def test_a_bare_namespace_stamps_nothing():
    heard = []
    agent = _agent_ns()
    agent_events.add_agent_listener(agent, heard.append)
    contextvars.copy_context().run(agent_events.emit, agent, {"type": "round_start", "round": 1})
    (event,) = heard
    assert (event.session_id, event.user_scope_id, event.turn_id, event.tool_call_id,
            event.room_id, event.run_kind, event.background) == (
            None, None, None, None, None, None, False)


def test_explicit_routing_overrides_the_agents_own():
    heard = []
    agent = _agent_ns(current_session_id="own", _current_user_scope_id="own-scope")
    agent_events.add_agent_listener(agent, heard.append)
    agent_events.publish(agent, "context_checkpoint", {}, session_id=None)
    agent_events.publish(agent, "cross_chat_hints", {}, user_scope_id="other")
    assert (heard[0].session_id, heard[0].user_scope_id) == (None, "own-scope")
    assert (heard[1].session_id, heard[1].user_scope_id) == ("own", "other")


def test_a_room_turn_carries_its_room():
    """The PRODUCING agent's room, read from that agent. MUTATION: stamp the room from
    anywhere else (the web interface's registered agent) - red."""
    heard = []
    agent = _agent_ns(_room_turn={"room_id": "room-7", "query": "q"}, current_session_id=None)
    agent_events.add_agent_listener(agent, heard.append)
    agent_events.publish(agent, "tool_update", {"subType": "start"})
    agent._room_turn = None
    agent_events.publish(agent, "tool_update", {"subType": "end"})
    assert [e.room_id for e in heard] == ["room-7", None]


@pytest.mark.parametrize("attrs, background", [
    ({"_background_run": True}, True),
    ({"_run_kind": "automation"}, True),
    ({"_run_kind": "thinking"}, True),
    ({"_run_kind": "chat"}, False),
    ({}, False),
])
def test_a_background_agent_is_stamped_background(attrs, background):
    """MUTATION: compute background from _background_run only - red for the run kinds."""
    heard = []
    agent = _agent_ns(**attrs)
    agent_events.add_agent_listener(agent, heard.append)
    agent_events.emit(agent, {"type": "round_start", "round": 1})
    assert heard[0].background is background
    assert heard[0].run_kind == attrs.get("_run_kind")


# ── the real engine ─────────────────────────────────────────────────────────────

@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    import vaf.core.log_helper as log_helper
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(log_helper, "get_app_log_dir", lambda: tmp_path / "logs")
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    return tmp_path


def _make_agent(run_kind="chat"):
    from vaf.core.agent import Agent
    a = Agent(register_signals=False, run_kind=run_kind,
              config_overrides={"provider": "openai", "api_key_openai": "sk-test"})
    a.current_session_id = SESSION
    a._current_chat_source = "web"
    a.init_chat()
    a._active_tools = None
    return a


class _Model:
    """Round 1 calls list_workflows (reads, no path: the account's file jail is not this
    test's subject), round 2 answers."""

    def __init__(self):
        self.main = 0

    def __call__(self, messages=None, **kw):
        if not kw.get("tools"):
            yield "ok"
            return
        self.main += 1
        if self.main > 1:
            yield "Fertig."
            return
        call = {"index": 0, "id": "call-1", "type": "function",
                "function": {"name": "list_workflows", "arguments": json.dumps({})}}
        yield json.dumps({"tool_calls": [call]})
        yield json.dumps({"finish_reason": "tool_calls"})


def _turn(agent, turn_id="turn-1"):
    from vaf.core.subagent_ipc import set_current_turn_id
    agent.api_backend.chat_completion = _Model()

    def run():
        set_current_turn_id(turn_id)
        agent._current_user_scope_id = SCOPE
        return agent.chat_step(user_input="Was liegt im Ordner?", stream_callback=lambda t: None)

    return contextvars.copy_context().run(run)


def test_a_chat_turn_is_stamped(isolated):
    heard = []
    agent = _make_agent()
    agent.add_event_listener(heard.append)
    _turn(agent)
    funnel = [e for e in heard if e.type in ("tool_start", "tool_end")]
    assert [e.type for e in funnel] == ["tool_start", "tool_end"]
    for event in heard:
        if event.type in ("round_start", "tool_start", "tool_end", "tool_update"):
            assert event.session_id == SESSION, event
            assert event.turn_id == "turn-1", event
            assert event.run_kind == "chat" and event.background is False
    assert {e.user_scope_id for e in funnel} == {agent._current_user_scope_id}
    assert agent._current_user_scope_id, "the turn ran with an account"
    assert [e.tool_call_id for e in funnel] == ["call-1", "call-1"]


def test_listeners_hear_the_slot_vocabulary(isolated):
    """The sink's vocabulary reaches a listener with the same fields; the sink hears none of
    the UI types; and the lines stream-json prints for a turn with a tool call are exactly
    the sink's events, as before. MUTATION: let publish call the slot - red."""
    from vaf.core.terminal_text import terminal_json
    slot, heard = [], []
    agent = _make_agent()
    agent.set_event_sink(slot.append)
    agent.add_event_listener(heard.append)
    _turn(agent)
    assert [e["type"] for e in slot] == ["round_start", "tool_start", "tool_end", "round_start"]
    same = [e for e in heard if e.type in ("round_start", "tool_start", "tool_end")]
    assert [(e.type, e.data) for e in same] == [
        (s["type"], {k: v for k, v in s.items() if k != "type"}) for s in slot]
    assert not [e for e in slot if e["type"] in UI_TYPES]
    for evt in slot:
        assert json.loads(terminal_json(evt)) == evt


def test_publishing_imports_no_web_module():
    """An embedder's agent publishes the UI events without the web stack. MUTATION: import
    get_web_interface inside publish - red."""
    code = (
        "import sys, types, vaf\n"
        "heard = []\n"
        "vaf.add_event_listener(heard.append)\n"
        "from vaf.core import agent_events\n"
        "agent = types.SimpleNamespace(current_session_id='s', _current_user_scope_id='u')\n"
        f"for t in {UI_TYPES!r}:\n"
        "    agent_events.publish(agent, t, {'x': 1})\n"
        "assert [e.type for e in heard] == list(" + repr(UI_TYPES) + "), heard\n"
        "bad = [m for m in ('vaf.core.web_interface', 'fastapi', 'vaf.core.agent')\n"
        "       if m in sys.modules]\n"
        "print(','.join(bad))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=60, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", f"publishing loaded: {out.stdout.strip()}"


def test_an_asyncio_ui_hands_the_event_to_its_loop():
    """The documented hand-off for an asyncio UI works as written in EMBEDDING.md."""
    received = []

    async def main():
        loop = asyncio.get_running_loop()
        done = asyncio.Event()

        def on_event(event):
            loop.call_soon_threadsafe(lambda: (received.append(event.type), done.set()))

        agent_events.add_event_listener(on_event)
        import threading
        t = threading.Thread(target=agent_events.publish,
                             args=(_agent_ns(), "context_status", {"stats": {}}))
        t.start()
        await asyncio.wait_for(done.wait(), 5)
        t.join()

    asyncio.run(main())
    assert received == ["context_status"]
