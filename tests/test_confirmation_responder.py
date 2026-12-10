# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Who answers "allow this tool?", and who is never asked.

The framework owns the question: an agent has a registered responder
(`set_confirmation_responder`), and without one an agent bound to a chat puts the question on
the store of open questions (`vaf.wait_for_confirmation`), which any surface answers through
`vaf.answer_confirmation`. Three defects this pins closed:

- a run nobody can answer (an automation, background thinking, another agent's request, a
  non-interactive agent, no chat at all) pushed its dialog anyway; with no chat the push took
  the global lane and reached every connected account's browser;
- the engine prompted stdin from inside the agent when no chat was bound;
- a responder that raised escaped the funnel as an exception instead of a cancelled call.

Every call runs through the real chat stages (`bind_chat_stages`) on a duck-typed agent.
Each test names the mutation it catches.
"""
import ast
import inspect
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from conftest import bind_chat_stages
from vaf.core.agent import Agent
from vaf.tools.base import BaseTool

SESSION = "web_chat-responder"
OTHER = "web_chat-responder-other"
SCOPE = "ab12cd34-0000-4000-8000-0000000000f6"
REFUSED = "[ERROR] Tool 'danger_probe' requires confirmation"
ROOT = Path(__file__).resolve().parents[1]


class _Danger(BaseTool):
    name = "danger_probe"
    description = "probe"
    permission_level = "dangerous"
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}}

    def __init__(self):
        super().__init__()
        self.runs = []

    def run(self, **kwargs):
        self.runs.append(kwargs)
        return "RAN"


@pytest.fixture
def world(monkeypatch, tmp_path):
    """An empty trust store, nobody bypassed, no open question, and every notice the store
    sends recorded."""
    from vaf.core import confirmation_store, tool_dispatch
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "config_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(tool_dispatch, "_confirmation_bypass_resolver", None)
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    for sid in (SESSION, OTHER):
        confirmation_store._pending.pop(sid, None)
    heard = []
    confirmation_store.add_confirmation_listener(heard.append)
    yield SimpleNamespace(store=confirmation_store, heard=heard)
    confirmation_store.remove_confirmation_listener(heard.append)
    for sid in (SESSION, OTHER):
        confirmation_store.cancel_gate(sid)
        confirmation_store._pending.pop(sid, None)


def _agent(**over):
    events = []
    base = dict(
        tools={"danger_probe": _Danger()}, _event_sink=events.append,
        _noninteractive=False, _confirmation_responder=None,
        _current_turn_thinking_mode=False, _current_chat_source="web",
        current_session_id=SESSION, _current_user_scope_id=SCOPE, _current_user_role="user",
        _current_username="tenant", _run_kind="chat", _ww_training=False,
        _active_tools=set(), _turn_ran_progress_tool=False, _session_workspace=None,
        history=[], main_persistence=None, _record_tool_used=lambda n: None,
        _plan_gate_decision=lambda n, t, tool_args=None: None,
        _working_memory_note_gate=lambda tool_args: None,
        _proactive_reply_gate_decision=lambda n, t, a: None,
        _ask_first_gate_decision=lambda n, t: None,
        _room_mode_gate_decision=lambda n, t, a=None: None,
        get_live_session_subagents=lambda: [], _extract_subagent_goal=lambda a: "",
        model_display_name="probe",
    )
    base.update(over)
    fake = bind_chat_stages(SimpleNamespace(**base))
    fake.events = events
    return fake


def _call(agent, command="rm -rf build"):
    with patch("vaf.core.config.Config.get", side_effect=lambda key, default=None: default):
        return Agent.execute_tool(agent, "danger_probe", {"command": command})


class _Recorder:
    def __init__(self, answer="allow_once"):
        self.calls = []
        self.answer = answer

    def __call__(self, tool_name, reason):
        self.calls.append((tool_name, reason))
        return self.answer


def _answer_when_open(store, session_id, decision="allow_once"):
    """A surface that answers the open question of a chat by its id, from another thread."""
    def _tab():
        end = time.monotonic() + 10
        while time.monotonic() < end:
            shown = store.pending_confirmation(session_id)
            if shown:
                store.answer_confirmation(session_id, decision, gate_id=shown["gate_id"])
                return
            time.sleep(0.02)
    t = threading.Thread(target=_tab, daemon=True)
    t.start()
    return t


# ── AC 2: the store moved, nothing left behind ─────────────────────────────────────────

def test_the_web_module_keeps_no_gate():
    """MUTATION: re-add a `resolve_gate` wrapper on WebInterfaceManager - red."""
    from vaf.core.web_interface import WebInterfaceManager, get_web_interface
    web = get_web_interface()
    for name in ("_pending_gates", "_gate_lock", "open_gate", "wait_gate", "resolve_gate",
                 "pending_gate", "cancel_gate"):
        assert not hasattr(WebInterfaceManager, name) and not hasattr(web, name), name
    for name in ("_ask_user_about_gate", "_push_gate_to_websocket"):
        assert not hasattr(Agent, name), name


# ── AC 5: a responder answers, even under the embedded default ────────────────────────

def test_a_responder_answers_under_the_embedded_default(world):
    """MUTATION: keep `interactive` tied to `not self._noninteractive` - red (refused)."""
    responder = _Recorder()
    agent = _agent(_noninteractive=True, _confirmation_responder=responder)
    assert _call(agent) == "RAN"
    assert len(responder.calls) == 1 and responder.calls[0][0] == "danger_probe"
    assert agent.tools["danger_probe"].runs == [{"command": "rm -rf build"}]


def test_the_responder_gets_the_keywords_it_declares(world):
    """MUTATION: drop `session_id` (or `user_scope_id`, `event`) from the extras - red."""
    seen = []

    def responder(tool_name, reason, *, preview=None, choices=None, gate_id=None, args=None,
                  question=None, session_id=None, user_scope_id=None, event=None):
        seen.append(dict(tool_name=tool_name, reason=reason, preview=preview, choices=choices,
                         gate_id=gate_id, args=args, question=question,
                         session_id=session_id, user_scope_id=user_scope_id, event=event))
        return "allow_once"

    agent = _agent(_noninteractive=True, _confirmation_responder=responder)
    assert _call(agent) == "RAN"
    (got,) = seen
    asked = next(e for e in agent.events if e["type"] == "gate_required")
    assert got["tool_name"] == "danger_probe" and got["reason"] == asked["reason"]
    assert got["session_id"] == SESSION and got["user_scope_id"] == SCOPE
    assert got["gate_id"] == asked["gate_id"] and got["event"] == asked
    assert got["args"] == {"command": "rm -rf build"} and got["question"] == ""
    assert got["choices"] == ("allow_once", "allow_chat", "allow_always", "cancel")
    assert got["preview"]["text"] == asked["args_preview"]


def test_a_two_argument_responder_still_works(world):
    responder = _Recorder()
    assert _call(_agent(_confirmation_responder=responder)) == "RAN"
    assert len(responder.calls) == 1


def test_mutating_event_does_not_touch_the_sink(world):
    """MUTATION: pass `event` without copying it - red."""
    def responder(tool_name, reason, event=None):
        event["tool"] = "something_else"
        event["injected"] = True
        return "allow_once"

    agent = _agent(_confirmation_responder=responder)
    assert _call(agent) == "RAN"
    asked = next(e for e in agent.events if e["type"] == "gate_required")
    assert asked["tool"] == "danger_probe" and "injected" not in asked


# ── AC 6: who answers first ────────────────────────────────────────────────────────────

def test_who_answers_first(world, monkeypatch):
    """A confirmed app card, then a device turn's card, then the agent's own responder, then
    the store default (only with a chat and an interactive agent). MUTATION: put the own
    responder before the device card - red."""
    import vaf.core.agent as agent_module
    import vaf.core.agent_origin as agent_origin

    # The agent's own responder wins over the store default, and opens nothing there.
    own = _Recorder()
    assert _call(_agent(_confirmation_responder=own)) == "RAN"
    assert len(own.calls) == 1 and world.heard == []

    # The store default: a chat and an interactive agent; answered by a surface.
    tab = _answer_when_open(world.store, SESSION)
    assert _call(_agent()) == "RAN"
    tab.join(timeout=5)
    assert [n.type for n in world.heard] == ["gate_required", "gate_decision"]
    assert world.heard[0].session_id == SESSION and world.heard[0].user_scope_id == SCOPE
    world.heard.clear()

    # No store default for a non-interactive agent: refused at once, nothing opened.
    assert _call(_agent(_noninteractive=True)).startswith(REFUSED)
    assert world.heard == []

    # A device turn's card answers before the own responder.
    monkeypatch.setattr(agent_module, "_is_holder_device_session", lambda source, sid: True)
    device, own = [], _Recorder(answer="cancel")
    agent = _agent(_confirmation_responder=own, _turn_is_human=True,
                   _ask_on_device=lambda name, args=None, question=None:
                   device.append(name) or ("allow_once", ""))
    assert _call(agent) == "RAN"
    assert device == ["danger_probe"] and own.calls == []
    monkeypatch.setattr(agent_module, "_is_holder_device_session", lambda source, sid: False)

    # The card the person confirmed answers before the own responder.
    monkeypatch.setattr(agent_origin, "confirmed_call_pending", lambda name, args: True)
    monkeypatch.setattr(agent_origin, "confirmed_call_question", lambda: "")
    own = _Recorder(answer="cancel")
    agent = _agent(_confirmation_responder=own, _turn_asked_by_agent={"kind": "probe"},
                   _agent_request_gate=lambda name, tool, args: (True, None),
                   _agent_request_gate_decision=lambda *a, **k: None)
    assert _call(agent) == "RAN"
    assert own.calls == [] and world.heard == []


# ── AC 7: a background run never asks ─────────────────────────────────────────────────

_BACKGROUND = {
    "thinking": dict(_run_kind="thinking"),
    "automation": dict(_run_kind="automation"),
    "background_flag": dict(_background_run=True),
}


@pytest.mark.parametrize("lane", ["own_responder", "store_default"])
@pytest.mark.parametrize("kind", sorted(_BACKGROUND))
def test_a_background_run_never_asks(world, kind, lane):
    """MUTATION: delete the `_background` term - red (the responder is asked, or the store
    opens a question the chat's tabs would show)."""
    responder = _Recorder() if lane == "own_responder" else None
    agent = _agent(_confirmation_responder=responder, **_BACKGROUND[kind])
    out = _call(agent)
    assert out.startswith(REFUSED), out
    assert responder is None or responder.calls == []
    assert world.store.pending_confirmation(SESSION) is None and world.heard == []
    assert agent.tools["danger_probe"].runs == []


# ── AC 8: default-deny ─────────────────────────────────────────────────────────────────

def test_nobody_to_ask_is_refused_without_reading_stdin(world, monkeypatch):
    """No responder and no chat: refused at once; the engine never prompts a terminal.
    MUTATION: re-add the terminal prompt as the no-session fallback - red."""
    from vaf.cli.ui import UI
    read = []

    def _no_stdin(*a, **k):
        read.append(a)
        raise AssertionError("the engine read stdin")

    monkeypatch.setattr(UI, "prompt", staticmethod(_no_stdin))
    out = _call(_agent(current_session_id=None))
    assert out.startswith(REFUSED), out
    assert read == [] and world.heard == []


def test_a_raising_responder_is_a_cancel(world):
    """MUTATION: remove the try/except around `decide` - red (the exception escapes)."""
    def responder(tool_name, reason):
        raise RuntimeError("the UI went away")

    agent = _agent(_confirmation_responder=responder)
    out = _call(agent)
    assert isinstance(out, str) and out.startswith("[CANCELLED]"), out
    decided = [e for e in agent.events if e["type"] == "gate_decision"]
    assert [e["decision"] for e in decided] == ["cancel"]
    assert agent.tools["danger_probe"].runs == []


def test_an_unknown_answer_is_a_cancel(world):
    agent = _agent(_confirmation_responder=_Recorder(answer="yes please"))
    assert _call(agent).startswith("[CANCELLED]")
    assert agent.tools["danger_probe"].runs == []


def test_the_store_wait_ends_on_its_deadline(world):
    """Nobody answers: the wait ends "cancel" on its deadline (at least one second) and
    leaves no open question behind."""
    assert world.store.wait_for_confirmation("danger_probe", "r", session_id=SESSION,
                                             timeout=0.1) == "cancel"
    assert world.store.pending_confirmation(SESSION) is None
    assert [(n.type, n.payload.get("decision")) for n in world.heard] == [
        ("gate_required", None), ("gate_decision", "cancel")]


# ── AC 9: no dialog to nobody ──────────────────────────────────────────────────────────

@pytest.fixture
def browsers(monkeypatch):
    """The real web manager with a live loop, every push lane recorded on the INSTANCE (the
    manager is a singleton; a class patch is shadowed by an instance attribute)."""
    import asyncio

    from vaf.core.web_interface import get_web_interface
    web = get_web_interface()
    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    pushed = []

    async def _nothing():
        return None

    monkeypatch.setattr(web, "_server_loop", loop)
    monkeypatch.setattr(web, "agent_instance", None)
    monkeypatch.setattr(web, "push_update", lambda data: pushed.append(("push_update", data)))
    monkeypatch.setattr(web, "_push_session_update",
                        lambda sid, data: pushed.append(("_push_session_update", sid, data)))
    monkeypatch.setattr(web, "broadcast",
                        lambda message: pushed.append(("broadcast", message)) or _nothing())
    yield pushed
    loop.call_soon_threadsafe(loop.stop)
    runner.join(timeout=5)
    loop.close()


def test_an_automation_call_puts_no_dialog_in_any_browser(world, browsers):
    """The measured leak: an automation run without a chat pushed `gate_required` through
    the global lane to every connected account. MUTATION: hand the funnel a pushing
    `on_gate_required` again - red."""
    agent = _agent(_noninteractive=True, _background_run=True, _run_kind="automation",
                   current_session_id=None)
    out = _call(agent)
    assert out.startswith(REFUSED), out
    assert browsers == []
    assert world.store.pending_confirmation(SESSION) is None and world.heard == []


_NOBODY = {
    "non_interactive": dict(_noninteractive=True),
    "asked_by_agent": dict(_turn_asked_by_agent={"kind": "probe"},
                           _agent_request_gate=lambda name, tool, args: (False, None),
                           _agent_request_gate_decision=lambda *a, **k: None),
    "background": dict(_run_kind="thinking"),
    "no_session": dict(current_session_id=None),
}


@pytest.mark.parametrize("case", sorted(_NOBODY))
def test_a_non_interactive_call_opens_no_question(world, browsers, case):
    """MUTATION: let the store default apply without a chat (drop `sid and`) - red for the
    session-less case; delete the `_background` term - red for the background case."""
    agent = _agent(**_NOBODY[case])
    out = _call(agent)
    assert out.startswith(REFUSED), out
    assert browsers == [] and world.heard == []
    for sid in (SESSION, OTHER):
        assert world.store.pending_confirmation(sid) is None


def test_the_store_responder_opens_nothing_without_a_chat(world):
    """MUTATION: let `wait_for_confirmation` open a question without a session - red. The
    short timeout keeps a mutated build from holding the suite for the default wait."""
    assert world.store.wait_for_confirmation("danger_probe", "r", session_id=None,
                                             timeout=1) == "cancel"
    assert world.store.wait_for_confirmation("danger_probe", "r", session_id="  ",
                                             timeout=1) == "cancel"
    assert world.heard == [] and world.store._pending.get("") is None


def test_a_question_is_heard_asked_before_it_is_heard_answered(world):
    """A second surface can answer from the stored question (a replay) while the listeners
    are still being told it was asked; no listener may hear it closed before it was opened,
    or a dialog would open for a question that is already answered. MUTATION: drop the wait
    for the question's notice in resolve_gate - red (the answer is heard first)."""
    from timing import settle
    order, answerers = [], []

    def slow_ui(notice):
        if notice.type == "gate_required":
            answer = threading.Thread(target=world.store.answer_confirmation, daemon=True,
                                      args=(SESSION, "allow_once"),
                                      kwargs={"gate_id": notice.gate_id})
            answer.start()
            answerers.append(answer)
            settle(0.3)                    # no answer may be heard while this one is told
            order.append("asked")
        else:
            order.append("answered")

    world.store.add_confirmation_listener(slow_ui)
    try:
        world.store.open_gate(SESSION, {"type": "gate_required", "tool": "danger_probe"})
        answerers[0].join(5)
    finally:
        world.store.remove_confirmation_listener(slow_ui)
    assert order == ["asked", "answered"]


# ── AC 10: isolation ───────────────────────────────────────────────────────────────────

def test_one_session_cannot_answer_another(world):
    gid = world.store.open_gate(SESSION, {"type": "gate_required", "tool": "danger_probe"})
    assert world.store.answer_confirmation(OTHER, "allow_always", gate_id=gid) is False
    assert world.store.pending_confirmation(SESSION)["gate_id"] == gid
    assert [n.type for n in world.heard] == ["gate_required"]


def test_an_answer_needs_the_open_questions_id(world):
    """MUTATION: accept `gate_id=""` in answer_confirmation - red."""
    gid = world.store.open_gate(SESSION, {"type": "gate_required", "tool": "danger_probe"})
    assert world.store.answer_confirmation(SESSION, "allow_once", gate_id="") is False
    assert world.store.answer_confirmation(SESSION, "allow_once", gate_id=None) is False
    assert world.store.answer_confirmation(SESSION, "allow_once", gate_id="not-open") is False
    assert world.store.answer_confirmation(SESSION, "approve", gate_id=gid) is False
    assert world.store.answer_confirmation("", "allow_once", gate_id=gid) is False
    assert world.store.pending_confirmation(SESSION)["gate_id"] == gid
    assert world.store.answer_confirmation(SESSION, "allow_once", gate_id=gid) is True
    assert world.store.answer_confirmation(SESSION, "allow_always", gate_id=gid) is False


def test_the_web_listens_once(world, monkeypatch):
    """Two constructions of the web manager register one listener, and it pushes only to the
    question's own chat. MUTATION: drop the dedupe in add_confirmation_listener - red."""
    from vaf.core import confirmation_store
    from vaf.core.web_interface import WebInterfaceManager, get_web_interface
    web = get_web_interface()
    # A fresh registration as a new process would make it, done twice.
    monkeypatch.setattr(confirmation_store, "_listeners", [])
    monkeypatch.setattr(web, "initialized", False)
    WebInterfaceManager()
    monkeypatch.setattr(web, "initialized", False)
    WebInterfaceManager()
    mine = [fn for fn in confirmation_store._listeners
            if getattr(fn, "__self__", None) is web]
    assert len(mine) == 1
    pushed = []
    monkeypatch.setattr(web, "_push_session_update",
                        lambda sid, data: pushed.append((sid, data["type"])))
    monkeypatch.setattr(web, "_get_dispatch_loop", lambda: object())
    gid = confirmation_store.open_gate(SESSION, {"type": "gate_required", "tool": "danger_probe"})
    confirmation_store.answer_confirmation(SESSION, "cancel", gate_id=gid)
    assert pushed == [(SESSION, "gate_required"), (SESSION, "gate_decision")]


# ── AC 13: only the classic lane asks on the terminal ─────────────────────────────────

def test_only_the_classic_lane_asks_on_the_terminal(monkeypatch):
    """MUTATION: set the terminal responder unconditionally in `_make_cli_agent` - red."""
    import vaf.cli.cmd.run as run_mod
    from vaf.cli.terminal_confirm import terminal_confirmation

    class _FakeAgent:
        def __init__(self, *a, **k):
            self.responders = []

        def set_confirmation_responder(self, responder):
            self.responders.append(responder)

    monkeypatch.setattr(run_mod, "Agent", _FakeAgent)
    assert run_mod._make_cli_agent().responders == []
    assert run_mod._make_cli_agent(ask_on_terminal=True).responders == [terminal_confirmation]

    # Every agent build of the classic lane asks for it, and no other lane does.
    tree = ast.parse((ROOT / "vaf" / "cli" / "cmd" / "run.py").read_text(encoding="utf-8"))
    builds = {}
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef):
            for node in ast.walk(fn):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "_make_cli_agent"):
                    asks = any(k.arg == "ask_on_terminal" and isinstance(k.value, ast.Constant)
                               and k.value.value is True for k in node.keywords)
                    builds.setdefault(fn.name, []).append(asks)
    assert builds["_run_classic"] == [True, True, True, True]
    assert not any(any(v) for name, v in builds.items() if name != "_run_classic")
    # The engine itself never prompts a terminal for a confirmation.
    engine = inspect.getsource(Agent._execute_tool_outcome)
    assert "vaf.cli" not in engine
