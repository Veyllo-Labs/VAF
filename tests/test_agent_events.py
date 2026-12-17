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
            "cross_chat_hints", "file_created", "document_ready",
            "inbox_changed", "rooms_changed", "calendar_changed", "app_room_changed",
            "notification", "speaker_confirm_pending", "rag_results", "memory_learning",
            "session_unread", "outbound_held",
            # A delivered sub-agent result's output block (VAF's runner).
            "subagent_output",
            # The live views of the sub-agents and the browsers (progress.VAF_LIVE_VIEW_TYPES).
            "coder_state", "subagent_update", "research_state", "document_state",
            "librarian_state", "learn_state", "browser_state", "browser_frame_update",
            "browser_step_update", "browser_interactive_state",
            # The chat turn as a UI shows it.
            "agent_message_update", "agent_message_append", "clear_last_assistant",
            "message_complete", "stats", "model_state",
            # The terminal's turn state.
            "status_update",
            # The session view commands: the Workflow Runtime panel, the document panel and a
            # piped sub-agent's output lines.
            "workflow_start", "workflow_update", "workflow_output_stream", "workflow_done",
            "workflow_created", "workflows_list", "sidebar_documents_set", "editor_apply_edit",
            "cursor_animation", "subagent_output_stream",
            # VAF's narration (vaf/core/narration.py).
            "new_log",
            # The machine's model downloads (vaf/core/model_download_state.py) and VAF's
            # runner's turn leaving the queue.
            "model_download_progress", "model_download_done", "turn_left_queue")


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


def test_a_late_llm_end_keeps_the_stamp_of_the_call_that_made_it():
    """A model call abandoned by its deadline ends on its worker after the agent moved on to
    another chat and account: both events of the call carry the stamp read when it started.
    Driven through the real APIBackendManager.chat_completion. MUTATION: let for_call read
    the stamp per event, or let chat_completion emit through the backend's own sink - red."""
    from vaf.core.api_backend import APIBackendManager
    heard = []
    agent = _agent_ns(current_session_id="chat-a", _current_user_scope_id="scope-a")
    agent_events.add_agent_listener(agent, heard.append)
    mgr = APIBackendManager("openai", config={}, caller_config={"api_key_openai": "test-key"})
    mgr.event_sink = agent_events.backend_emitter(agent)

    def impl(*a, **k):
        yield "x"
        agent.current_session_id, agent._current_user_scope_id = "chat-b", "scope-b"
        yield "y"

    mgr._chat_completion_impl = impl
    assert list(mgr.chat_completion([{"role": "user", "content": "hi"}])) == ["x", "y"]
    assert [(e.type, e.session_id, e.user_scope_id) for e in heard] == [
        ("llm_start", "chat-a", "scope-a"), ("llm_end", "chat-a", "scope-a")]
    mgr.event_sink({"type": "llm_start"})                 # a plain call: read now
    assert (heard[-1].session_id, heard[-1].user_scope_id) == ("chat-b", "scope-b")


def test_a_listener_added_during_a_call_hears_its_end_under_the_calls_stamp():
    """The stamp is bound when the call starts whether or not anyone listens then.
    MUTATION: bind it only when a listener exists at the start - red."""
    heard = []
    agent = _agent_ns(current_session_id="chat-a", _current_user_scope_id="scope-a")
    sink = agent_events.backend_emitter(agent).for_call()
    sink({"type": "llm_start", "provider": "p", "model": None})
    agent_events.add_agent_listener(agent, heard.append)
    agent.current_session_id, agent._current_user_scope_id = "chat-b", "scope-b"
    sink({"type": "llm_end", "provider": "p", "model": None})
    assert [(e.type, e.session_id, e.user_scope_id) for e in heard] == [
        ("llm_end", "chat-a", "scope-a")]


def test_a_broken_web_module_is_reported_and_a_missing_one_is_not(monkeypatch, caplog):
    """Only a missing module is a slim install. MUTATION: catch every ImportError silently,
    or let a broken module's ImportError escape - red."""
    import builtins
    import logging

    import vaf.cli.cmd.run as run

    class _Stub:
        def __init__(self, **kw):
            pass

    monkeypatch.setattr(run, "Agent", _Stub)
    real_import = builtins.__import__
    for error, logged in ((ModuleNotFoundError("No module named 'fastapi'"), False),
                          (ImportError("cannot import name 'x'"), True)):
        def fake_import(name, *a, _error=error, **k):
            if name == "vaf.core.web_interface":
                raise _error
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="vaf.cli"):
            assert isinstance(run._make_cli_agent(), _Stub)
        monkeypatch.setattr(builtins, "__import__", real_import)
        warned = [r for r in caplog.records if "web UI listener not installed" in r.message]
        assert bool(warned) is logged, (error, warned)


def test_every_cli_lane_installs_the_web_listener_before_its_first_turn():
    """The CLI's one agent factory imports the web module, so the web UI's listener exists
    before the agent publishes anything, whichever lane runs. MUTATION: drop that import in
    _make_cli_agent - red."""
    code = (
        "import sys\n"
        "import vaf.cli.cmd.run as run\n"
        "assert 'vaf.core.web_interface' not in sys.modules, 'imported before the factory'\n"
        "class _Stub:\n"
        "    def __init__(self, **kw): pass\n"
        "run.Agent = _Stub\n"
        "run._make_cli_agent()\n"
        "installed = 'vaf.core.web_interface' in sys.modules\n"
        "from vaf.core import agent_events\n"
        "import vaf.core.web_interface as wi\n"
        "print(installed and wi._deliver_agent_event in agent_events._listeners)\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=120, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "True"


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


def test_a_turn_publishes_its_cards(isolated):
    """MUTATION: publish only one of the two cards, or drop the masked arguments - red."""
    heard = []
    agent = _make_agent()
    agent.add_event_listener(heard.append)
    _turn(agent)
    cards = [e for e in heard if e.type == "tool_update"]
    assert [c.data["subType"] for c in cards] == ["start", "end"], cards[-1].data
    assert [list(c.data) for c in cards] == [["subType", "toolId", "name", "data"]] * 2
    assert all(c.data["toolId"] == "call-1" and c.data["name"] == "list_workflows"
               for c in cards)
    assert json.loads(cards[0].data["data"]) == {}
    assert cards[1].data["data"], "the end card carries the result"
    assert all(c.session_id == SESSION and c.tool_call_id == "call-1" for c in cards)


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


def test_an_automation_publishes_no_card_but_is_heard_as_background(isolated, monkeypatch):
    """MUTATION: drop the _background_run gate at either card site - red."""
    import vaf.core.agent as agent_mod
    lines = []
    real_log = agent_mod.append_domain_log
    monkeypatch.setattr(agent_mod, "append_domain_log",
                        lambda domain, msg: (lines.append(msg), real_log(domain, msg)))
    heard = []
    agent = _make_agent(run_kind="automation")
    agent._background_run = True
    agent_events.add_event_listener(heard.append)
    _turn(agent)
    assert not [e for e in heard if e.type == "tool_update"]
    starts = [e for e in heard if e.type == "tool_start"]
    assert starts and all(e.background and e.run_kind == "automation" for e in starts)
    silent = [m for m in lines if m.startswith("[SILENT-RUN] tool_update")]
    assert len(silent) == 2, silent


# ── the six sites and the guard ─────────────────────────────────────────────────

AGENT_PY = ROOT / "vaf" / "core" / "agent.py"


def _publish_sites(tree):
    sites = []
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "publish"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "agent_events"):
            scope = parents.get(node)
            while scope is not None and not isinstance(scope, (ast.Try, ast.FunctionDef)):
                scope = parents.get(scope)
            sites.append((node.args[1].value, scope))
    return sites


def test_the_engine_sites_reach_no_web_module():
    """Each UI event of the engine goes through the port, and the block around it no longer
    calls the web interface: the six of the tool cards and the context panels, and the
    retraction. MUTATION: put one get_web_interface().emit_tool_update back, or call
    emit_clear_last_assistant in `_clear_last_assistant_ui` again - red."""
    tree = ast.parse(AGENT_PY.read_text(encoding="utf-8"))
    sites = _publish_sites(tree)
    assert sorted(t for t, _ in sites) == sorted(
        ["tool_update", "tool_update", "context_status", "context_checkpoint",
         "real_context_payload", "cross_chat_hints", "clear_last_assistant"])
    for event_type, scope in sites:
        names = {n.id for n in ast.walk(scope) if isinstance(n, ast.Name)}
        names |= {n.attr for n in ast.walk(scope) if isinstance(n, ast.Attribute)}
        assert "get_web_interface" not in names, f"{event_type}: still reaches the web module"
        assert "emit_tool_update" not in names and "push_update_to_user" not in names
        assert "emit_clear_last_assistant" not in names


_ENGINE_DIRS = ("vaf/core", "vaf/tools", "vaf/memory", "vaf/workflows")
_WEB_MODULES = {"vaf/core/web_interface.py", "vaf/core/web_server.py"}


# What the engine and the CLI once called on the web interface instead of publishing.
_WEB_CALLS = ("emit_tool_update", "notify_file_created", "notify_document_created",
              "notify_inbox_changed", "notify_rooms_changed", "notify_calendar_changed",
              "notify_user_signal", "emit_session_unread", "push_update_to_user",
              "emit_agent_state", "emit_browser_frame", "emit_browser_step",
              "emit_browser_state", "emit_browser_interactive_state", "emit_learn_state",
              "emit_coder_code", "emit_research_state", "emit_document_state",
              "emit_librarian_state", "emit_coder_state",
              # The chat turn's display.
              "emit_agent_message", "emit_agent_message_append", "emit_clear_last_assistant",
              "emit_message_complete", "emit_stats",
              # The document editor's edit.
              "emit_editor_apply_edit",
              # A frame pushed to a chat by hand.
              "_push_session_update")

# The calls above that stay outside the web modules, per file, shrink-only, with their reason.
# The terminal (run.py) publishes its turn; its turn-end block still pushes the session list
# through its own getter, which moves with the sessions. The router's tool-selection line,
# once the agent's one direct push to a chat, is narration now. The workflow panel, the
# document panel and the learning cursor publish their frames; the headless runner has none
# left, and the confirmation dialog reaches the web interface through the store's listener
# (`vaf.add_confirmation_listener`).
_WEB_CALL_ALLOWED = {
    ("vaf/cli/cmd/run.py", "push_update_to_user"): 1,
}


def _engine_files():
    files = [ROOT / "vaf" / "framework.py"]
    for d in _ENGINE_DIRS:
        files += sorted((ROOT / d).rglob("*.py"))
    return [f for f in files if f.relative_to(ROOT).as_posix() not in _WEB_MODULES]


def test_the_ui_types_are_produced_only_through_the_port():
    """No engine, CLI or API route file builds a UI frame or a live view by hand or calls the
    web interface's card, file, signal, per-account or live-view emitters: the frame is the
    web listener's business. MUTATION: add {"type": "context_status"} to any file under
    vaf/tools, {"type": "document_ready"} to vaf/cli/cmd/workflow.py, {"type":
    "inbox_changed"} to vaf/api/inbox_routes.py, {"type": "coder_state"} to
    vaf/tools/librarian.py, a third subagent_update dict to vaf/cli/cmd/subagent.py, a call
    of emit_session_unread to vaf/core/automation.py, or a call of emit_message_complete to
    a tool or to the headless runner, a `_push_session_update` call to the runner, a
    {"type": "subagent_output"} dict to a tool, {"type": "workflow_done"} to
    vaf/cli/cmd/workflow.py, a subagent_update dict to vaf/cli/cmd/subagent.py, or a call of
    emit_editor_apply_edit to vaf/tools/document_viewer.py - red. There is no exception for a
    frame literal: every one of these types is built by the web listener alone."""
    offenders, allowed = [], {}
    for path in (_engine_files() + sorted((ROOT / "vaf" / "cli").rglob("*.py"))
                 + sorted((ROOT / "vaf" / "api").rglob("*.py"))):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if (isinstance(key, ast.Constant) and key.value == "type"
                            and isinstance(value, ast.Constant) and value.value in UI_TYPES):
                        offenders.append(f"{rel}:{node.lineno} {value.value}")
            elif isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                if name in _WEB_CALLS:
                    if (rel, name) in _WEB_CALL_ALLOWED:
                        allowed[(rel, name)] = allowed.get((rel, name), 0) + 1
                    else:
                        offenders.append(f"{rel}:{node.lineno} {name}")
    assert not offenders, offenders
    assert allowed == _WEB_CALL_ALLOWED, "an allowed call moved or went: update the allowlist"


_RELAY_SENDS = frozenset({"post", "send", "relay"})
# The only files that hand something to the server themselves: the web listener (its push
# fallback, its file frames and the live views it relays), the port (a sub-agent child's
# created-file record) and the IPC (the wake that a result is ready).
_RELAY_CALLERS = frozenset({"vaf/core/web_interface.py", "vaf/core/agent_events.py",
                            "vaf/core/subagent_ipc.py"})


def _relay_calls(tree: ast.Module) -> list:
    """The calls of `parent_relay`'s post, send and relay in one module: through a name
    imported from it (aliases included) or through the module itself."""
    names, mods = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "vaf.core.parent_relay":
                names |= {a.asname or a.name for a in node.names if a.name in _RELAY_SENDS}
            elif node.module == "vaf.core":
                mods |= {a.asname or a.name for a in node.names if a.name == "parent_relay"}
        elif isinstance(node, ast.Import):
            mods |= {a.asname or a.name for a in node.names
                     if a.name == "vaf.core.parent_relay"}
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in names:
            calls.append(node.lineno)
        elif (isinstance(func, ast.Attribute) and func.attr in _RELAY_SENDS
              and ast.unparse(func.value) in mods):
            calls.append(node.lineno)
    return calls


def test_only_the_listener_posts_to_the_server():
    """What a browser shows reaches the server through the port's web listener: no tool, no
    spawn and no CLI command posts a frame of its own (`parent_relay.post`, `send`,
    `relay`). Outside the listener, the port and the IPC's wake nothing calls them.
    MUTATION: put the completion post back into vaf/cli/cmd/subagent.py, or relay research's
    progress line from vaf/tools/research_agent.py - red."""
    offenders = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in _RELAY_CALLERS:
            continue
        for line in _relay_calls(ast.parse(path.read_bytes())):
            offenders.append(f"{rel}:{line}")
    assert not offenders, offenders
    # The scan sees each kind of reach: the control, so a scan that finds nothing proves
    # something.
    probe = ast.parse("from vaf.core.parent_relay import post as p\n"
                      "from vaf.core import parent_relay as pr\n"
                      "import vaf.core.parent_relay\n"
                      "p('/x', {}, timeout=1)\npr.relay({})\nvaf.core.parent_relay.send('/x', {})\n")
    assert _relay_calls(probe) == [4, 5, 6]
    for rel in _RELAY_CALLERS:
        assert _relay_calls(ast.parse((ROOT / rel).read_bytes())), f"{rel} no longer sends"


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
