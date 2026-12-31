# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The chat turn on the event port: the engine's retraction, and the headless runner's turn
text, standalone bubble, completion, context figures and model state, each an event that VAF's
web interface turns into the frame the runner used to send itself (vaf/core/agent_events.py,
"a chat turn"). And the routing of every frame the web listener makes by the event's stamp,
never by the agent the server registered.

The frames are compared against the OLD call itself, through a real manager with a live loop
and sockets that keep the raw text (the `web` fixture of test_agent_events_web_sink.py).
"""
import ast
import contextvars
import inspect
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.harness.web_interface as web_interface
from app_link_client import link
from app_link_env import SCOPE_A, SCOPE_B, app_link_home, open_app_turn  # noqa: F401  (fixture)
from test_agent_events_web_sink import (ALICE, BOB, CHAT_A, _add_bob_elsewhere, _Sock, _take,
                                        web)  # noqa: F401  (fixture)
from test_turn_rounds import (ASK, _engine_stop, _run_one_turn,
                              runner_world)  # noqa: F401  (fixture)
from vaf import ScriptedBackend
from vaf.core import agent_events
from vaf.core.agent_events import AgentEvent

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "vaf" / "core" / "headless_runner.py"
NARRATION = ROOT / "vaf" / "core" / "narration.py"
CHAT_C = "web-chat-c"
CAROL = "ab12cd34-0000-4000-8000-00000000000c"


def _agent(**attrs):
    base = {"current_session_id": CHAT_A, "_current_user_scope_id": ALICE}
    base.update(attrs)
    return SimpleNamespace(**base)


def _retracting(rounds=(1, 2), **attrs):
    """An agent in the middle of a turn that ran `rounds`, as the retraction reads it."""
    return _agent(_turn_rounds=[{"round": r} for r in rounds], **attrs)


def _clear(agent, session_id):
    from vaf.core.agent import Agent
    Agent._clear_last_assistant_ui(agent, session_id)


# ── the engine's retraction ─────────────────────────────────────────────────────

def test_retraction_is_published_with_its_round(monkeypatch):
    """One `clear_last_assistant` with the newest round (None without rounds) for the retry's
    chat, the agent's own when the thread names none; nothing in the web module is called.
    MUTATION: call get_web_interface().emit_clear_last_assistant again, drop `round` from the
    data, or pass the missing chat on as None - red."""
    monkeypatch.setattr(agent_events, "_listeners", ())
    called = []
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: called.append(1))
    heard = []
    with_rounds, without = _retracting(), _retracting(rounds=())
    for agent in (with_rounds, without):
        agent_events.add_agent_listener(agent, heard.append)
    _clear(with_rounds, "web-chat-b")
    _clear(without, "web-chat-b")
    _clear(with_rounds, None)
    assert [(e.type, e.data, e.session_id, e.user_scope_id) for e in heard] == [
        ("clear_last_assistant", {"round": 2}, "web-chat-b", ALICE),
        ("clear_last_assistant", {"round": None}, "web-chat-b", ALICE),
        ("clear_last_assistant", {"round": 2}, CHAT_A, ALICE)]
    assert called == []


def test_the_retraction_frame_is_the_old_one(web):
    """The browser gets byte for byte what the engine's direct call sent: with `round`, and
    without the key for None."""
    for rounds, old in (((1, 2), lambda: web.emit_clear_last_assistant(CHAT_A, round=2)),
                        ((), lambda: web.emit_clear_last_assistant(CHAT_A))):
        old()
        before = _take(web)
        _clear(_retracting(rounds), CHAT_A)
        after = _take(web)
        assert before["a"], "the old call reached nobody: the case proves nothing"
        assert after == before
    assert [json.loads(x) for x in before["a"]] == [{"type": "clear_last_assistant",
                                                    "sessionId": CHAT_A}]


def test_no_retraction_in_a_thinking_run_or_automation(monkeypatch):
    """Rule 4.2: a background pass only appends. MUTATION: remove the `_emit_to_web_ui()` gate
    in `_clear_last_assistant_ui` - red."""
    from vaf.core.subagent_ipc import BackgroundRun, set_current_background_run
    monkeypatch.setattr(agent_events, "_listeners", ())
    heard = []
    agent = _retracting()
    agent_events.add_agent_listener(agent, heard.append)

    def in_a_run(kind):
        set_current_background_run(BackgroundRun(kind=kind))
        _clear(agent, CHAT_A)

    for kind in ("thinking", "automation"):
        contextvars.copy_context().run(in_a_run, kind)
    assert heard == []
    _clear(agent, CHAT_A)
    assert len(heard) == 1, "the control: a foreground retraction is published"


@pytest.mark.parametrize("marks", [{"_run_kind": "thinking"}, {"_run_kind": "automation"},
                                   {"_background_run": True}])
def test_a_background_agent_takes_nothing_back(monkeypatch, marks):
    """An agent that is itself a background run (built as a thinking or automation agent,
    or marked as one) publishes no retraction, also on a thread that declared no run:
    the stamp would say `background`, but only after every listener had the event. MUTATION: drop the instance check in
    `_clear_last_assistant_ui` - red."""
    monkeypatch.setattr(agent_events, "_listeners", ())
    heard = []
    agent = _retracting(**marks)
    agent_events.add_agent_listener(agent, heard.append)
    _clear(agent, CHAT_A)
    assert heard == []
    assert agent_events.runs_in_background(agent)
    assert not agent_events.runs_in_background(_retracting(_run_kind="chat"))


def _recorder(monkeypatch):
    calls = []
    fake = SimpleNamespace(
        emit_clear_last_assistant=lambda sid, round=None: calls.append(("clear", sid, round)),
        emit_agent_message=lambda **k: calls.append(("update", k)),
        emit_agent_message_append=lambda **k: calls.append(("append", k)),
        emit_message_complete=lambda content, session_id=None: calls.append(
            ("complete", content, session_id)),
        emit_stats=lambda stats, session_id=None: calls.append(("stats", stats, session_id)),
        push_update=lambda data: calls.append(("push", data)))
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: fake)
    return calls


def _event(event_type, data, session_id=CHAT_A, background=False):
    return AgentEvent(event_type, data, session_id, ALICE, "t1", None, None, "chat", background)


def test_a_background_clear_is_never_sent(monkeypatch):
    """A retraction stamped `background` (an automation's agent, whatever its process
    environment says) erases nothing. MUTATION: remove the listener's background check - red."""
    calls = _recorder(monkeypatch)
    deliver = web_interface._deliver_agent_event
    deliver(_event("clear_last_assistant", {"round": 2}, background=True))
    deliver(_event("clear_last_assistant", {"round": None}, background=True))
    assert calls == []
    deliver(_event("clear_last_assistant", {"round": 2}))
    assert calls == [("clear", CHAT_A, 2)]


def test_a_clear_without_round_is_not_sent(monkeypatch):
    """A retraction whose data the masking withheld (`{}`) retracts nothing, through the
    listener and through the port. MUTATION: make `round` optional in the listener - red."""
    calls = _recorder(monkeypatch)
    web_interface._deliver_agent_event(_event("clear_last_assistant", {}))
    assert calls == []
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    monkeypatch.setattr(agent_events, "_hidden", lambda agent, data, session_id: {})
    _clear(_retracting(), CHAT_A)
    assert calls == []


def test_withheld_text_sends_nothing_but_completion_closes(web, monkeypatch):
    """A turn frame whose data the masking withheld shows nothing, but the turn still ends:
    `message_complete` goes out with no text (and no Auto-TTS). MUTATION: put
    message_complete in `_REQUIRED_FIELD`, or drop `content` from the update's required
    field - red."""
    monkeypatch.setattr(agent_events, "_hidden", lambda agent, data, session_id: {})
    agent = _agent()
    for event_type, data in (("agent_message_update", {"role": "assistant", "content": "x"}),
                             ("agent_message_append", {"role": "assistant", "content": "x",
                                                       "kind": "timer"}),
                             ("stats", {"stats": {"used": 1}}),
                             ("model_state", {"loaded": True, "persistent": False,
                                              "provider": "local"}),
                             ("clear_last_assistant", {"round": 1})):
        agent_events.publish(agent, event_type, data, session_id=CHAT_A)
        assert all(v == [] for v in _take(web).values()), event_type
    web.emit_message_complete("", session_id=CHAT_A)
    before = _take(web)
    agent_events.publish(agent, "message_complete", {"content": "secret"}, session_id=CHAT_A)
    assert _take(web) == before and before["a"]


# ── the runner's sites, frame for frame ─────────────────────────────────────────

_STATS6 = {"used": 300, "total": 1000, "percent": 30.0, "api": True, "input_tokens": 12,
           "output_tokens": 7}
_STATS4 = {"used": 300, "total": 1000, "percent": 30.0, "api": True}


def _site_cases(m, agent, machine=True):
    """(the call the runner used to make, the publish that replaces it), one per shape of the
    converted sites; the round stream through the runner's own `_ChatTurnStream._send`. With
    `machine` the three chatless machine frames too, which the runner sends only outside a
    turn (an agent's start, RELOAD_CONFIG, a model load before the turn binds a room)."""
    from vaf.core.headless_runner import _ChatTurnStream
    from vaf.core.terminal_text import file_link
    stream = _ChatTurnStream(CHAT_A, agent=agent)
    pub = agent_events.publish
    linked = f"Fertig: {file_link('/home/user/VAF_Projects/report.md')} liegt bereit."
    return [
        (lambda: m.emit_agent_message("assistant", "Hallo.", session_id=CHAT_A),
         lambda: pub(agent, "agent_message_update", {"role": "assistant", "content": "Hallo."},
                     session_id=CHAT_A)),
        (lambda: m.emit_agent_message(role="assistant", content=linked, session_id=CHAT_A),
         lambda: pub(agent, "agent_message_update", {"role": "assistant", "content": linked},
                     session_id=CHAT_A)),
        (lambda: m.emit_agent_message(role="assistant", content="R1", session_id=CHAT_A,
                                      round=1, answer=None),
         lambda: stream._send("R1", 1, None)),
        (lambda: m.emit_agent_message(role="assistant", content="R1", session_id=CHAT_A,
                                      round=1, answer=False),
         lambda: stream._send("R1", 1, False)),
        (lambda: m.emit_agent_message(role="assistant", content="R2", session_id=CHAT_A,
                                      round=2, answer=True),
         lambda: stream._send("R2", 2, True)),
        (lambda: m.emit_agent_message_append(content="Timer!", session_id=CHAT_A, role="user",
                                             kind="timer"),
         lambda: pub(agent, "agent_message_append", {"role": "user", "content": "Timer!",
                                                     "kind": "timer"}, session_id=CHAT_A)),
        (lambda: m.emit_clear_last_assistant(CHAT_A),
         lambda: pub(agent, "clear_last_assistant", {"round": None}, session_id=CHAT_A)),
        (lambda: m.emit_message_complete(content=linked, session_id=CHAT_A),
         lambda: pub(agent, "message_complete", {"content": linked}, session_id=CHAT_A)),
        (lambda: m.emit_message_complete(content="", session_id=CHAT_A),
         lambda: pub(agent, "message_complete", {"content": ""}, session_id=CHAT_A)),
        (lambda: m.emit_stats(dict(_STATS6), session_id=CHAT_A),
         lambda: pub(agent, "stats", {"stats": dict(_STATS6)}, session_id=CHAT_A)),
    ] + ([] if not machine else [
        (lambda: m.emit_stats(dict(_STATS6)),
         lambda: pub(agent, "stats", {"stats": dict(_STATS6)}, session_id=None,
                     user_scope_id=None)),
        (lambda: m.emit_stats(dict(_STATS4)),
         lambda: pub(agent, "stats", {"stats": dict(_STATS4)}, session_id=None,
                     user_scope_id=None)),
        (lambda: m.push_update({"type": "model_state", "loaded": True, "persistent": False,
                                "provider": "local"}),
         lambda: pub(agent, "model_state", {"loaded": True, "persistent": False,
                                            "provider": "local"},
                     session_id=None, user_scope_id=None)),
    ])


def _in_turn(call):
    """`call` inside a turn, as the runner runs it: the turn id is declared on the thread."""
    def run():
        from vaf.core.subagent_ipc import set_current_turn_id
        set_current_turn_id("turn-9")
        call()
    return lambda: contextvars.copy_context().run(run)


@pytest.mark.parametrize("room", [False, True])
def test_each_converted_site_sends_the_old_frame(web, monkeypatch, room):
    """For every shape the runner publishes, the text every socket receives equals what the
    old direct call sent: type, fields and their order, `sessionId`, `turnId`, `round`,
    `answer`, `kind`, the owner lane of `message_complete` (an owner connection on another
    chat gets it), the room lane of a room turn, and a machine frame on every connection.
    MUTATION: drop `answer` or `kind` from a published data, change the listener's `role`
    default, or send `stats` to the global lane - red."""
    _add_bob_elsewhere(web)
    monkeypatch.setattr(web, "_session_owner_scope", lambda sid: ALICE)
    agent = _agent(_room_turn={"room_id": "room-7"}) if room else _agent()
    if room:
        web.agent_instance = SimpleNamespace(_room_turn={"room_id": "room-7"},
                                             _current_user_scope_id=ALICE)
    try:
        for old_call, new_call in _site_cases(web, agent, machine=not room):
            for old, new in ((old_call, new_call), (_in_turn(old_call), _in_turn(new_call))):
                old()
                before = _take(web)
                new()
                after = _take(web)
                assert any(before.values()), "the old call reached nobody: the case proves nothing"
                assert after == before, (before, after)
    finally:
        web.agent_instance = None


# The sub-agent drain's sites: the Sub-Agent window line and the output block of a result.
_WINDOW_KEYS = ("agentName", "status", "presence", "provider", "model", "file", "code", "steps")
_OUTPUT_KEYS = ("taskId", "agentType", "status", "output")
_STEPS = [{"id": "t-1", "title": "Coding Agent", "description": "build the page",
           "status": "completed", "actions": []}]


def _window(status, presence, steps):
    return {"agentName": "Sub-Agent", "status": status, "presence": presence,
            "provider": "openai", "model": "gpt-x", "file": "", "code": "", "steps": steps}


def _output(status, text):
    return {"taskId": "t-1", "agentType": "coding_agent", "status": status, "output": text}


def _drain_cases(m, agent):
    """(the call the drain used to make, what it does now), one per site of the drain, in the
    drain's order: the window line of a result, the four output blocks, the summary stream,
    the final message, the fallback, the three periodic window lines and the failure notice
    (through the runner's own `drain_failure_notice`)."""
    from vaf.core.headless_runner import drain_failure_notice
    from vaf.core.terminal_text import file_link
    pub = agent_events.publish
    linked = f"Fertig: {file_link('/home/user/VAF_Projects/report.md')} liegt bereit."
    cases = [(lambda: m._push_session_update(CHAT_A, {"type": "subagent_update",
                                                      **_window("Completed", "idle", _STEPS)}),
              lambda: pub(agent, "subagent_update", _window("Completed", "idle", _STEPS),
                          session_id=CHAT_A))]
    for status, text in (("completed", "Die Seite steht.\n... [Output Truncated]\n"),
                         ("timeout", "Sub-Agent stopped/cancelled by user."),
                         ("failed", "Traceback: boom"), ("timeout", "Sub-Agent timed out.")):
        cases.append((
            lambda s=status, t=text: m._push_session_update(
                CHAT_A, {"type": "subagent_output", **_output(s, t)}),
            lambda s=status, t=text: pub(agent, "subagent_output", _output(s, t),
                                         session_id=CHAT_A)))
    for text in ("Die Zusam", linked):
        cases.append((lambda t=text: m.emit_agent_message("assistant", t, session_id=CHAT_A),
                      lambda t=text: pub(agent, "agent_message_update",
                                         {"role": "assistant", "content": t},
                                         session_id=CHAT_A)))
        cases.append((lambda t=text: m.emit_message_complete(content=t, session_id=CHAT_A),
                      lambda t=text: pub(agent, "message_complete", {"content": t},
                                         session_id=CHAT_A)))
    for window in (_window("Running sub-agent tasks... (heartbeat 3s ago)", "online", _STEPS),
                   _window("Completed", "idle", _STEPS), _window("Idle", "idle", [])):
        cases.append((
            lambda w=window: m._push_session_update(CHAT_A, {"type": "subagent_update", **w}),
            lambda w=window: pub(agent, "subagent_update", w, session_id=CHAT_A,
                                 user_scope_id=None)))
    notice = "Sub-Agent completed - summary could not be generated (RuntimeError)."
    cases.append((lambda: (m.emit_agent_message("assistant", notice, session_id=CHAT_A),
                           m.emit_message_complete(content=notice, session_id=CHAT_A)),
                  lambda: drain_failure_notice(CHAT_A, RuntimeError("boom"))))
    return cases


@pytest.mark.parametrize("room", [False, True])
def test_each_drain_site_sends_the_old_frame(web, monkeypatch, room):
    """For every site of the sub-agent drain, the text every socket receives through the port
    equals what the drain's direct call sent, in the same order: type, fields and their order,
    `sessionId`, `turnId`, the owner lane of `message_complete`, and, for a chat whose task
    record names an ordering room (`room_route_for_session`), the per-user lane with `roomId`.
    MUTATION: build the listener's payload as `{**data, "type": t}`, or send `subagent_output`
    with `push_update` - red."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    _add_bob_elsewhere(web)
    monkeypatch.setattr(web, "_session_owner_scope", lambda sid: ALICE)
    monkeypatch.setattr(web, "room_route_for_session",
                        lambda sid: ("room-7", ALICE) if room and sid == CHAT_A else None)
    agent = _agent(_room_turn=None)
    for old_call, new_call in _drain_cases(web, agent):
        for old, new in ((old_call, new_call), (_in_turn(old_call), _in_turn(new_call))):
            old()
            before = _take(web)
            new()
            after = _take(web)
            assert any(before.values()), "the old call reached nobody: the case proves nothing"
            assert after == before, (before, after)
            if room:
                assert {json.loads(x).get("roomId") for v in before.values() for x in v} == {
                    "room-7"}


def test_subagent_output_goes_to_its_chat_only(web, monkeypatch):
    """A result's output block reaches the sockets of its chat and nobody else; without a chat
    it goes nowhere, and one whose `output` the masking withheld is not sent. It is not a live
    view: also in a process that counts as a sub-agent child it is pushed to its chat, never
    relayed. MUTATION: drop the session check in the listener's branch, drop the
    `_REQUIRED_FIELD` row, or add the type to `VAF_LIVE_VIEW_TYPES` - red."""
    from vaf.core.progress import VAF_LIVE_VIEW_TYPES
    _add_bob_elsewhere(web)
    agent = _agent()
    block = _output("completed", "Die Seite steht.")
    agent_events.publish(agent, "subagent_output", dict(block), session_id=CHAT_A)
    out = _take(web)
    assert _received(out) == {"a"}, out
    assert json.loads(out["a"][0]) == {"type": "subagent_output", **block, "sessionId": CHAT_A}
    agent_events.publish(agent, "subagent_output", dict(block), session_id=None)
    assert _received(_take(web)) == set(), "an output block without a chat went out"
    with monkeypatch.context() as patched:
        patched.setattr(agent_events, "_hidden", lambda agent, data, session_id: {})
        agent_events.publish(agent, "subagent_output", dict(block), session_id=CHAT_A)
        assert _received(_take(web)) == set(), "a withheld output block was sent"
    relayed = []
    monkeypatch.setattr(web_interface, "in_subagent_process", lambda: True)
    monkeypatch.setattr(web_interface, "relay", lambda payload, **k: relayed.append(payload))
    agent_events.publish(agent, "subagent_output", dict(block), session_id=CHAT_A)
    assert _received(_take(web)) == {"a"} and relayed == []
    assert "subagent_output" not in VAF_LIVE_VIEW_TYPES


def test_sub_agent_output_hides_a_typed_credential(web, monkeypatch):
    """A password typed in the chat that a sub-agent repeats, in its output block or in its
    task line in the window, reaches the browser as `[redacted]`, like the chat's own text.
    MUTATION: hand the listeners the data unmasked in `agent_events.publish` - red."""
    from vaf.core import forget_secrets as fs
    monkeypatch.setattr(fs, "_held_by_session", {})
    value = "Qx7#tiger-Long99"
    fs.hold_typed(CHAT_A, f"pw: {value}")
    agent = _agent()
    steps = [dict(_STEPS[0], description=f"log in with {value}")]
    agent_events.publish(agent, "subagent_output",
                         _output("completed", f"Logged in with {value}."), session_id=CHAT_A)
    agent_events.publish(agent, "subagent_update", _window("Completed", "idle", steps),
                         session_id=CHAT_A)
    raw = _take(web)["a"]
    assert len(raw) == 2, raw
    assert value not in "".join(raw)
    output, window = (json.loads(x) for x in raw)
    assert output["output"] == "Logged in with [redacted]."
    assert window["steps"][0]["description"] == "log in with [redacted]"


def test_the_frames_turn_is_the_events_stamp(web):
    """The web listener builds a turn frame on the publishing thread, inside `publish`
    (`agent_events._deliver`), so the `turnId` the emitter reads from the thread is the turn
    the event was stamped with. That holds because no publisher of a chat-text type names
    its own turn (`turn_id=`): checked over the whole product. MUTATION: pass `turn_id=` to a
    runner publish - red."""
    stamped = []
    agent = _agent(_event_listeners=(stamped.append,))
    for event_type, data in (("agent_message_update", {"role": "assistant", "content": "x"}),
                             ("agent_message_append", {"role": "assistant", "content": "x",
                                                       "kind": "timer"}),
                             ("message_complete", {"content": "x"})):
        _in_turn(lambda: agent_events.publish(agent, event_type, dict(data),
                                              session_id=CHAT_A))()
        frame = json.loads(_take(web)["a"][0])
        assert frame["turnId"] == stamped[-1].turn_id == "turn-9", (event_type, frame)
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "publish"
                    and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value in web_interface._CHAT_TEXT_FRAMES):
                assert "turn_id" not in {k.arg for k in node.keywords}, \
                    f"{path.relative_to(ROOT).as_posix()}:{node.lineno} names its own turn"


def _runner_publishes():
    """Every `agent_events.publish(...)` call of the runner: (type, its data keys or None for
    data that is not a literal, the call). With the runner's own calls go those of
    `narrate_failed_turn` (vaf/core/narration.py), the turn's end `answer_failed_load`
    publishes through for a chat that did not load. The helper's calls count only while the
    runner calls it, which is checked first."""
    runner = ast.parse(RUNNER.read_text(encoding="utf-8"))
    assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
               and node.func.id == "narrate_failed_turn" for node in ast.walk(runner)), \
        "the runner no longer closes a failed load with narrate_failed_turn"
    [helper] = [node for node in ast.walk(ast.parse(NARRATION.read_text(encoding="utf-8")))
                if isinstance(node, ast.FunctionDef) and node.name == "narrate_failed_turn"]
    out = []
    for node in [*ast.walk(runner), *ast.walk(helper)]:
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "publish"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "agent_events"):
            data = node.args[2]
            keys = (tuple(k.value for k in data.keys) if isinstance(data, ast.Dict) else None)
            out.append((node.args[1].value, keys, node))
    return out


def test_the_runner_publishes_these_shapes():
    """The shapes the frame tests cover (above, and the drain's below) are the ones the runner
    publishes, and nothing else: a key dropped from a site (the wake card's `kind`) or a new
    site is red here. The round stream's data is built in `_ChatTurnStream._send` (the one
    non-literal). The drain's fifteen: four window lines, four output blocks, the summary
    stream, its final message and fallback (two each) and the failure notice (two). The
    turn's end of a chat that did not load is `narrate_failed_turn`'s (its line and that end
    in tests/test_narration_port.py, their order in the runner in
    tests/test_session_switch_context_state.py). `turn_left_queue` is the queue's own to
    publish (tests/test_turn_left_queue.py); the correction pass's one end and its text are
    covered in tests/test_stop_flag_lifetime.py."""
    shapes = Counter((t, keys) for t, keys, _ in _runner_publishes())
    assert shapes == Counter({
        ("agent_message_update", ("role", "content")): 10,
        ("agent_message_update", None): 1,
        ("agent_message_append", ("role", "content", "kind")): 1,
        ("message_complete", ("content",)): 8,
        ("clear_last_assistant", ("round",)): 1,
        ("stats", ("stats",)): 4,
        ("model_state", ("loaded", "persistent", "provider")): 1,
        ("subagent_update", _WINDOW_KEYS): 4,
        ("subagent_output", _OUTPUT_KEYS): 4,
    })


def test_every_runner_publish_names_its_chat():
    """No turn frame of the runner takes the agent's default chat: after a failed load the
    agent names none, and the agent of the next turn may serve another. The three machine
    frames name no account either, so no account of an earlier turn is stamped on them. Three
    chat frames name their chat and no account, for the same reason: the Sub-Agent window
    lines the loop sends between turns. MUTATION: remove `session_id=` from one publish, or
    `user_scope_id=None` from a chatless one - red."""
    sites = _runner_publishes()
    assert len(sites) == 34
    chatless, chat_without_account = [], []
    for event_type, _keys, call in sites:
        kwargs = {k.arg: k.value for k in call.keywords}
        assert "session_id" in kwargs, f"{event_type} at line {call.lineno} names no chat"
        value = kwargs["session_id"]
        if isinstance(value, ast.Constant) and value.value is None:
            chatless.append(event_type)
            scope = kwargs.get("user_scope_id")
            assert isinstance(scope, ast.Constant) and scope.value is None, call.lineno
        elif (isinstance(kwargs.get("user_scope_id"), ast.Constant)
              and kwargs["user_scope_id"].value is None):
            chat_without_account.append(event_type)
    assert sorted(chatless) == ["model_state", "stats", "stats"]
    assert sorted(chat_without_account) == ["subagent_update"] * 3


# ── the round stream ────────────────────────────────────────────────────────────

def test_the_held_back_tail_waits_for_the_turns_agent():
    """A chat without a session (an agent that holds its typed values itself): the growing
    round holds back the start of the value the AGENT holds, the one the port masks with.
    MUTATION: call `open_tail` without the agent - red."""
    from vaf.core import forget_secrets as fs
    from vaf.core.headless_runner import _ChatTurnStream
    agent = SimpleNamespace()
    fs.hold_typed(None, "pw: Qx7#tiger-Long99", agent=agent)
    sent = []
    stream = _ChatTurnStream(None, emit=lambda text, n, a: sent.append(text),
                             clock=lambda: 1000.0, throttle=0.0, agent=agent)
    stream("Wir sehen uns um Qx7")
    assert sent == ["Wir sehen uns um "], sent


def test_the_stream_publishes_each_round_as_the_agents_event(monkeypatch):
    """Without an emit the stream publishes `agent_message_update` with its round, for its
    chat, as an event of the turn's agent; `answer` only once known. MUTATION: publish
    without `round`, or as an event of no agent - red."""
    from vaf.core.headless_runner import _ChatTurnStream
    monkeypatch.setattr(agent_events, "_listeners", ())
    heard = []
    agent = _agent()
    agent_events.add_agent_listener(agent, heard.append)
    stream = _ChatTurnStream("web-chat-b", agent=agent, clock=lambda: 1000.0)
    stream("Ich schaue nach.")
    stream.on_event(AgentEvent("round_start", {"round": 2}, None, None, None, None, None,
                               None, False))
    stream("Fertig.")
    stream.emit_rounds([SimpleNamespace(round=1, answer=False),
                        SimpleNamespace(round=2, answer=True)])
    assert [(e.type, e.data, e.session_id, e.user_scope_id) for e in heard] == [
        ("agent_message_update", {"role": "assistant", "content": "Ich schaue nach.",
                                  "round": 1}, "web-chat-b", ALICE),
        ("agent_message_update", {"role": "assistant", "content": "Ich schaue nach.",
                                  "round": 1}, "web-chat-b", ALICE),
        ("agent_message_update", {"role": "assistant", "content": "Ich schaue nach.",
                                  "round": 1, "answer": False}, "web-chat-b", ALICE),
        ("agent_message_update", {"role": "assistant", "content": "Fertig.", "round": 2,
                                  "answer": True}, "web-chat-b", ALICE)]


def _listeners_of_a_stream(agent):
    from vaf.core.headless_runner import _ChatTurnStream
    return [x for x in agent._event_listeners
            if isinstance(getattr(x, "__self__", None), _ChatTurnStream)]


def test_the_round_listener_comes_off_when_the_turn_raises(runner_world, monkeypatch):
    """The turn's round listener is on the agent while chat_step runs and off after a turn
    that raised; the runner never takes the agent's sink. MUTATION: remove the
    `remove_event_listener` in the turn's `finally` - red."""
    from vaf.core.agent import Agent
    seen = []

    def chat_step(self, *a, **k):
        seen.append(len(_listeners_of_a_stream(self)))
        raise RuntimeError("the model broke")

    monkeypatch.setattr(Agent, "chat_step", chat_step)
    # chat_step itself is replaced, so the model is never asked.
    run = _run_one_turn(monkeypatch, runner_world, ASK, ScriptedBackend())
    assert seen == [1], "the round listener was not on the agent during the turn"
    assert run.agent._event_listeners == run.listeners_before
    assert run.sinks == []
    assert [n for n, _, _ in run.web.events].count("emit_message_complete") == 1


def test_the_round_listener_comes_off_when_the_turn_is_stopped(runner_world, monkeypatch):
    """Stop pressed while the stream runs: the listener comes off on that exit too.
    MUTATION: remove the `remove_event_listener` in the turn's `finally` - red."""
    state = {"stop": False}
    _engine_stop(monkeypatch, state)

    def first_round(request):
        state["stop"] = True
        return "Ich fange an."

    run = _run_one_turn(monkeypatch, runner_world, ASK, ScriptedBackend([first_round], aside="ok"))
    assert run.agent._event_listeners == run.listeners_before
    assert run.sinks == []
    updates = [kw for n, _, kw in run.web.events if n == "emit_agent_message"]
    assert updates[-1]["content"].strip() == "[Generation stopped by user]"


# ── the context figures ─────────────────────────────────────────────────────────

def test_stats_frames_unchanged():
    """One builder for the four stats frames: the figures the runner's three copies built,
    and the RELOAD_CONFIG frame's four keys without the request's tokens. MUTATION: add the
    token keys to the RELOAD_CONFIG frame - red."""
    from vaf.core.agent_events import context_stats
    from vaf.core.headless_runner import _handle_command
    usage = {"input_tokens": 12, "output_tokens": 7}
    api = SimpleNamespace(get_token_usage=lambda: (300, 1000),
                          api_backend=SimpleNamespace(last_request_usage=usage))
    local = SimpleNamespace(get_token_usage=lambda: (0, 0), api_backend=None)
    assert list(context_stats(api).items()) == list(_STATS6.items())
    assert context_stats(local) == {"used": 0, "total": 0, "percent": 0.0, "api": False,
                                    "input_tokens": 0, "output_tokens": 0}
    assert list(context_stats(api, request_tokens=False).items()) == list(_STATS4.items())
    source = inspect.getsource(_handle_command)
    reload_block = source[source.index("RELOAD_CONFIG"):]
    assert "agent_events.context_stats(agent, request_tokens=False)" in reload_block
    assert "context_stats(agent)" not in reload_block
    runner = RUNNER.read_text(encoding="utf-8")
    assert runner.count("agent_events.context_stats(agent)") == 3


def test_a_settings_change_tells_nobody_how_full_the_last_chat_was(web, monkeypatch):
    """The agent still holds the chat it answered last when RELOAD_CONFIG arrives, and the
    frame goes to every connection: only the window's size is the machine's. MUTATION: publish
    `context_stats(...)` as it is - red."""
    import vaf.core.agent as agent_module
    from vaf.core.headless_runner import _handle_command
    monkeypatch.setattr(agent_module, "reload_all_api_backends", lambda force: 1)
    _add_bob_elsewhere(web)
    agent = SimpleNamespace(provider="local", config={}, api_backend=object(),
                            get_token_usage=lambda: (300, 1000))
    _handle_command("__CMD__:RELOAD_CONFIG", agent, None)
    out = _take(web)
    assert set(out) == {"a", "a2", "b", "c"}
    for raw in out.values():
        assert [json.loads(text) for text in raw] == [{"type": "stats", "stats": {
            "used": 0, "total": 1000, "percent": 0.0, "api": True}}]


# ── Rule 4.3 and delivery ───────────────────────────────────────────────────────

def _drain_block() -> str:
    """The sub-agent drain of the runner, from its first comment to the end of the sub-agent
    window update."""
    text = RUNNER.read_bytes().decode("utf-8").replace("\r\n", "\n")
    start = text.index("# Background maintenance runs only on primary worker")
    end_marker = 'print(f"[Headless] Sub-agent UI update error: {e}")'
    return text[start:text.index(end_marker, start) + len(end_marker)]


def _calls_named(tree) -> Counter:
    counts = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            counts[func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)] += 1
    return counts


def test_the_drain_calls_no_web_interface():
    """What the drain shows is published on the port: neither the drain block nor
    `drain_failure_notice` reaches the web interface, and the runner as a whole calls none of
    the three methods the drain used. MUTATION: restore one
    `get_web_interface()._push_session_update(...)` in the periodic window - red."""
    from vaf.core.headless_runner import drain_failure_notice
    notice = inspect.getsource(drain_failure_notice).replace("\r\n", "\n")
    for name, text in (("drain", _drain_block()), ("notice", notice)):
        assert "get_web_interface" not in text, name
        assert "_push_session_update" not in text, name
    counts = _calls_named(ast.parse(RUNNER.read_text(encoding="utf-8")))
    assert {n: counts[n] for n in ("_push_session_update", "emit_agent_message",
                                   "emit_message_complete")} == {
        "_push_session_update": 0, "emit_agent_message": 0, "emit_message_complete": 0}


def _window_publishes():
    """The `subagent_update` publishes of the periodic Sub-Agent window (after its comment)."""
    text = RUNNER.read_text(encoding="utf-8")
    offset = text[:text.index("# Periodically update the Sub-Agent window state")].count("\n") + 1
    return [call for event_type, _keys, call in _runner_publishes()
            if event_type == "subagent_update" and call.lineno > offset]


def test_the_idle_window_claims_no_account():
    """Outside any turn the agent's account is whatever the last turn left, so the three
    periodic window publishes stamp none. MUTATION: drop `user_scope_id=None` from one of
    them - red."""
    calls = _window_publishes()
    assert len(calls) == 3
    for call in calls:
        kwargs = {k.arg: k.value for k in call.keywords}
        scope = kwargs.get("user_scope_id")
        assert isinstance(scope, ast.Constant) and scope.value is None, call.lineno


def test_delivery_calls_stay_where_they_were():
    """The turn's display moved; its delivery did not: the device's `done`, the messenger
    replies and every save are called as often as before, and nothing streams to the device
    or takes the agent's sink by hand. MUTATION: remove one `finish_reply` call - red."""
    counts = Counter()
    for node in ast.walk(ast.parse(RUNNER.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            func = node.func
            counts[func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)] += 1
    assert {n: counts[n] for n in ("finish_reply", "_close_app_reply", "_deliver_channel_reply",
                                   "reply_to_chat", "save", "stream_round", "set_event_sink",
                                   "turn_started")} == {
        "finish_reply": 4, "_close_app_reply": 1, "_deliver_channel_reply": 1,
        "reply_to_chat": 3, "save": 11, "stream_round": 0, "set_event_sink": 0,
        "turn_started": 1}
    assert "_app_link_emit" not in RUNNER.read_text(encoding="utf-8")


# ── rooms by the stamp ──────────────────────────────────────────────────────────

def _add_carol(m):
    """A fifth socket: a third account, the proven tenant of room-B."""
    sock = _Sock()
    m.active_connections.append(sock)
    m.subscribe_to_session(sock, "web-chat-d")
    m.set_connection_user(sock, CAROL)
    m.socks["d"] = sock


@pytest.fixture
def rooms(web, monkeypatch):
    """The worker the server registered (Alice's agent) runs a turn of room-A; Bob's chat is
    CHAT_C (socket c; socket b is Bob's on another chat); room-B's tenant is Carol (d)."""
    _add_bob_elsewhere(web)
    _add_carol(web)
    tenants = {"room-A": ALICE, "room-B": CAROL}
    monkeypatch.setattr(web, "room_owner_scope", lambda rid: tenants.get(str(rid)))
    monkeypatch.setattr(web, "_session_owner_scope", lambda sid: BOB if sid == CHAT_C else None)
    worker_1 = SimpleNamespace(_room_turn={"room_id": "room-A"}, _current_user_scope_id=ALICE,
                               current_session_id=None)
    web.agent_instance = worker_1
    yield web
    web.agent_instance = None


def _received(out):
    return {name for name, raw in out.items() if raw}


def test_two_workers_room_turn_does_not_take_another_accounts_frames(rooms, tmp_path,
                                                                     monkeypatch):
    """With two chat workers: while the registered worker runs Alice's room turn, Bob's
    agent answers Bob's chat. Every frame Bob's agent publishes (turn text, completion, tool
    card, live view, file chip) reaches Bob's chat lane and no connection of Alice; a frame
    of the room-turn agent reaches Alice's connections with its room, as before.
    MUTATION: read `self.agent_instance` instead of the route in `_push_session_update`, or
    never set the route - red."""
    monkeypatch.setattr("vaf.core.session.record_created_file", lambda *a, **k: None)
    bob = SimpleNamespace(current_session_id=CHAT_C, _current_user_scope_id=BOB, _room_turn=None)
    frames = [
        lambda a: agent_events.publish(a, "agent_message_update",
                                       {"role": "assistant", "content": "Hi Bob", "round": 1},
                                       session_id=CHAT_C),
        lambda a: agent_events.publish(a, "message_complete", {"content": "Hi Bob"},
                                       session_id=CHAT_C),
        lambda a: agent_events.publish(a, "tool_update", {"subType": "start", "toolId": "c1",
                                                          "name": "read_file", "data": "{}"},
                                       session_id=CHAT_C),
        lambda a: agent_events.publish(a, "coder_state", {"loop": 1}, session_id=CHAT_C),
    ]
    for frame in frames:
        frame(bob)
        out = _take(rooms)
        assert _received(out) <= {"b", "c"} and "c" in _received(out), out
        assert not [x for x in out["c"] if "roomId" in json.loads(x)]
    with agent_events.producing(bob):
        agent_events.announce_file(CHAT_C, tmp_path / "bob.txt")
    out = _take(rooms)
    assert _received(out) == {"c"}
    alice = SimpleNamespace(current_session_id=CHAT_A, _current_user_scope_id=ALICE,
                            _room_turn={"room_id": "room-A"})
    frames[0](alice)
    out = _take(rooms)
    assert _received(out) == {"a", "a2"}
    assert {json.loads(x)["roomId"] for x in out["a"] + out["a2"]} == {"room-A"}


def _expected(room, scope, session):
    """Who gets a chat's text, from its stamp alone: the room lane needs the stamp's room and
    account; a chatless frame of a room without an account goes to the room's proven tenant;
    a chat frame otherwise to the chat's subscribers; text with neither chat nor room belongs
    to no person and goes to nobody."""
    if room and scope:
        return {"b", "c"}, "room-B"
    if session:
        return {"c"}, None
    if room:
        return {"d"}, "room-B"
    return set(), None


@pytest.mark.parametrize("registered_in_room", [True, False])
@pytest.mark.parametrize("session", [CHAT_C, None])
@pytest.mark.parametrize("scope", [BOB, None])
@pytest.mark.parametrize("room", ["room-B", None])
def test_listener_routing_table(rooms, room, scope, session, registered_in_room):
    """All sixteen combinations of the stamp's room, the stamp's account, the chat and
    whether the registered agent runs a room turn: the recipients follow from the stamp
    alone, so the registered agent's turn never changes them, Alice's connections never get
    one of Bob's frames, and text with neither chat nor room reaches nobody. MUTATION: read
    the registered agent instead of the route, or let chat text without chat or room pass
    the listener - red."""
    if not registered_in_room:
        rooms.agent_instance = SimpleNamespace(_room_turn=None, _current_user_scope_id=ALICE)
    producer = SimpleNamespace(current_session_id=None, _current_user_scope_id=scope,
                               _room_turn={"room_id": room} if room else None)
    agent_events.publish(producer, "agent_message_update",
                         {"role": "assistant", "content": "Bob's text"}, session_id=session)
    out = _take(rooms)
    who, room_id = _expected(room, scope, session)
    assert _received(out) == who, (room, scope, session, out)
    if who:
        assert {json.loads(x).get("roomId") for name in who for x in out[name]} == {room_id}


@pytest.mark.parametrize("event_type, data", [
    ("agent_message_update", {"role": "assistant", "content": "Bob's text"}),
    ("message_complete", {"content": "Bob's text"}),
    ("tool_update", {"subType": "start", "toolId": "c1", "name": "read_file", "data": "{}"}),
    ("outbound_held", {}),
])
def test_a_frame_of_a_room_nobody_can_prove_reaches_nobody(rooms, event_type, data):
    """A chatless frame of an agent event whose room has no provable tenant (deleted,
    unreadable) goes to nobody, never to every connection, as a live view of such a room.
    And a chat's text with neither chat nor room goes nowhere either. MUTATION: drop the
    unproven-room return in `_push_session_update`, or the chat-text check in the
    listener - red."""
    gone = SimpleNamespace(current_session_id=None, _current_user_scope_id=None,
                           _room_turn={"room_id": "room-gone"})
    agent_events.publish(gone, event_type, dict(data), session_id=None, user_scope_id=None)
    assert _received(_take(rooms)) == set()
    if event_type in ("agent_message_update", "message_complete"):
        nobody = SimpleNamespace(current_session_id=None, _current_user_scope_id=None,
                                 _room_turn=None)
        agent_events.publish(nobody, event_type, dict(data), session_id=None,
                             user_scope_id=None)
        assert _received(_take(rooms)) == set()


def test_the_machine_frames_still_reach_every_connection(rooms):
    """`stats` and `model_state` with neither chat nor account are the machine's figures:
    every connection, as always, also while the registered agent runs a room turn."""
    machine = SimpleNamespace(current_session_id=None, _current_user_scope_id=None,
                              _room_turn=None)
    for event_type, data in (("stats", {"stats": dict(_STATS4)}),
                             ("model_state", {"loaded": True, "persistent": False,
                                              "provider": "local"})):
        agent_events.publish(machine, event_type, data, session_id=None, user_scope_id=None)
        assert _received(_take(rooms)) == {"a", "a2", "b", "c", "d"}, event_type


def test_the_route_ends_with_the_delivery(rooms):
    """A direct call after a listener delivery on the same thread reads the registered agent
    again, as every caller that sends without an event does. MUTATION: drop the reset of
    `_LISTENER_ROUTE` in `_deliver_agent_event` - red."""
    bob = SimpleNamespace(current_session_id=CHAT_C, _current_user_scope_id=BOB, _room_turn=None)
    agent_events.publish(bob, "message_complete", {"content": "x"}, session_id=CHAT_C)
    _take(rooms)
    assert web_interface._LISTENER_ROUTE.get() is None
    rooms._push_session_update(CHAT_A, {"type": "status_update", "status": "thinking"})
    out = _take(rooms)
    assert _received(out) == {"a", "a2"}
    assert json.loads(out["a"][0])["roomId"] == "room-A"


# ── the Veyllo App link as a listener ───────────────────────────────────────────

@pytest.mark.parametrize("module, name", [("vaf.harness.web_interface", "_deliver_agent_event"),
                                          ("vaf.core.app_link.bridge", "_on_agent_event")])
def test_importing_the_module_registers_its_listener(module, name):
    """In a fresh interpreter, where no test fixture can put a listener back: importing the
    web interface puts its listener on the port, and so does importing the app link. Each
    module alone, so neither is the other's reason. MUTATION: remove the module's
    `add_event_listener` line - red."""
    code = ("import importlib\n"
            "from vaf.core import agent_events\n"
            f"listener = getattr(importlib.import_module({module!r}), {name!r})\n"
            "assert agent_events._listeners.count(listener) == 1, agent_events._listeners\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=120, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr[-2000:]


def _app_task(row, scope=None):
    from vaf.core.app_link import devices
    scope = scope or row["user_scope_id"]
    meta = {"user_scope_id": scope, "username": "alice", "app_device_id": row["device_id"],
            "app_message_id": "0f8fad5b-d9cb-469f-a165-70867728950e"}
    return SimpleNamespace(source="veyllo_app", metadata=meta,
                           session_id=devices.chat_session_id(scope))


def test_app_ignores_untagged_other_chat_other_account_and_after_done(app_link_home):
    """The device gets a round of its own chat's turn, stamped with its account, and nothing
    else: no untagged update, no other chat's round, no round stamped with another account,
    and once the reply is done the chat streams to nothing. MUTATION: drop the scope check,
    drop the `round` filter, or keep the `_live_turns` entry after `finish_reply` - red."""
    import vaf.core.headless_runner as hr
    from vaf.core.app_link import bridge, devices
    client, _pipe, row = link(SCOPE_A)
    task = _app_task(row)
    emit = open_app_turn(task)
    chat = task.session_id
    pub = agent_events.publish
    pub(None, "agent_message_update", {"role": "assistant", "content": "untagged"},
        session_id=chat, user_scope_id=SCOPE_A)
    pub(None, "agent_message_update", {"role": "assistant", "content": "other chat", "round": 1},
        session_id=devices.chat_session_id(SCOPE_B), user_scope_id=SCOPE_A)
    pub(None, "agent_message_update", {"role": "assistant", "content": "other account",
                                       "round": 1}, session_id=chat, user_scope_id=SCOPE_B)
    pub(None, "agent_message_update", {"role": "user", "content": "a wake", "round": 1},
        session_id=chat, user_scope_id=SCOPE_A)
    client.pump()
    assert client.of("delta") == []
    emit("Mine.", 1)
    client.pump()
    assert [d["text"] for d in client.of("delta")] == ["Mine."]
    assert chat in bridge._live_turns
    hr._deliver_channel_reply(task, "Mine.")
    assert chat not in bridge._live_turns
    emit("Mine. And more.", 1)
    client.pump()
    assert [d["text"] for d in client.of("delta")] == ["Mine."]
    assert client.of("done")[0]["final_text"] == "Mine."


def test_app_deltas_hide_a_typed_credential(app_link_home):
    """A value the person typed in a credential phrase in the app chat streams as
    `[redacted]`: the deltas are the masked copy every listener gets. MUTATION: hand the
    listeners the data unmasked in `agent_events.publish` - red."""
    import vaf.core.headless_runner as hr
    from vaf.core import forget_secrets as fs
    client, _pipe, row = link(SCOPE_A)
    task = _app_task(row)
    value = "Qx7#tiger-Long99"
    fs.hold_typed(task.session_id, f"pw: {value}")
    emit = open_app_turn(task)
    emit(f"Gespeichert: {value}. Fertig.", 1)
    hr._deliver_channel_reply(task, "Fertig.")
    client.pump()
    deltas = "".join(d["text"] for d in client.of("delta"))
    assert value not in deltas and "[redacted]" in deltas, deltas
