# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Stopping a reply of the terminal app's own agent (`AgentBridge.stop_turn`): esc and
`interrupt` in `vaf run --local`, or in `vaf run` when no service runs. The attached terminal's
half is tests/test_tui_stop_turn.py.

A real `AgentBridge` and a real engine on `vaf.ScriptedBackend`: only the model's words are
scripted, no server is started and nothing leaves the process. A press lands at a named point of
the reply, not after a time: `Screen.hold` stops the agent's lane inside the event the test names
and goes on when the test says so. Each test names the mutation it catches.
"""
import os
import random
import threading
from types import SimpleNamespace

import pytest

import vaf
import vaf.cli.cmd.run as run_mod           # on the main thread: it installs a signal handler
from vaf.cli.tui_app import agent_bridge
from vaf.cli.tui_app.agent_bridge import STOPPED_WAKES_DROPPED_NOTE, AgentBridge
from vaf.cli.tui_app.service_bridge import (ALREADY_STOPPING_NOTE, NOTHING_RUNNING_NOTE,
                                            STOPPED_DROPPED_NOTE, STOPPED_KEPT_NOTE,
                                            STOPPED_NOTE)
from vaf.core.session import SessionManager, TurnStatus
from vaf.core.task_queue import TaskQueue
from vaf.markers import GENERATION_STOPPED

from attach_harness import Recorder
from test_stop_flag_lifetime import tq  # noqa: F401  (fixture)
from test_tui_service_bridge import _notes, _run, _settle, _until

LONG = "Here is a very long story about the sea that goes on and on and on for a while."
SB = vaf.ScriptedBackend
WAIT_S = 60


class Screen(Recorder):
    """The app's events, recorded. `hold(name, n)` stops the caller inside the n-th next call
    of `name` until the test sets `go`; `on(name, fn)` runs `fn` in front of every one."""

    def __init__(self):
        super().__init__()
        self.holds = []
        self.hooks = {}

    def hold(self, name, n=1):
        held = SimpleNamespace(name=name, left=n, reached=threading.Event(), go=threading.Event())
        self.holds.append(held)
        return held

    def on(self, name, fn):
        self.hooks[name] = fn

    def __getattr__(self, name):
        record = super().__getattr__(name)

        def _call(*args, **kwargs):
            if name in self.hooks:
                self.hooks[name](*args)
            record(*args, **kwargs)
            for held in self.holds:
                if held.name == name and held.left:
                    held.left -= 1
                    if not held.left:
                        held.reached.set()
                        assert held.go.wait(WAIT_S), f"nobody let {name} go on"
        return _call

    def said(self, name="agent_chunk"):
        return "".join(str(args[0]) for args in self.of(name))

    def notes(self):
        return [args[0] for args in self.of("system_note")]


class Look(vaf.BaseTool):
    name = "look_at_the_sea"
    description = "Look at the sea and say what it does."
    parameters = {"type": "object", "properties": {}}
    permission_level = "read"

    def run(self, **kwargs):
        return "calm"


@pytest.fixture
def lane(tmp_path, monkeypatch, tq):  # noqa: F811
    """`make(replies)` builds a bridge on a stored chat; its lanes end with the test."""
    import vaf.core.speech as speech_mod
    from vaf.core.backend import ServerManager

    def _no_server(self, *a, **k):
        raise AssertionError("a test started a model server")
    monkeypatch.setattr(ServerManager, "start_server", _no_server)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    monkeypatch.setattr(speech_mod, "get_speech_manager",
                        lambda: SimpleNamespace(stop=lambda: None))
    found = []                                  # what the sub-agent drain finds next
    monkeypatch.setattr(run_mod, "_check_subagent_results",
                        lambda tui, agent: [found.pop(0)] if found else [])
    built = []

    def make(replies, events=None):
        facade = vaf.Agent(backend=SB(replies))
        facade.add_tool(Look())
        chat = facade.new_session()
        agent = facade.core
        agent.load_session_context(chat)
        manager = SessionManager()
        session = manager.load(chat, restore_state=False)
        events = events or Screen()
        bridge = AgentBridge(agent, session, manager, events)
        agent.set_event_sink(bridge.on_sink_event)
        built.append(bridge)
        return SimpleNamespace(bridge=bridge, events=events, agent=agent, chat=chat, tq=tq,
                               session=session, found=found, asked=lambda: _asked(agent),
                               stored=lambda: [(m.role, m.content.rstrip()) for m in manager.load(
                                   chat, restore_state=False).messages])
    yield make
    for bridge in built:
        for held in getattr(bridge.events, "holds", ()):
            held.go.set()
        bridge._queue.put(None)
        bridge._worker.join(WAIT_S)
        bridge.agent.shutdown()


def _asked(agent):
    """What the model was asked, one entry per streamed round: the last user message."""
    return [next(str(m["content"]) for m in reversed(r.messages) if m["role"] == "user")
            for r in agent.api_backend.requests if r.streamed]


def _errors(events):
    return [args for args in events.of("event_note") if args[2] == "error"]


def _reached(held):
    assert held.reached.wait(WAIT_S), f"{held.name} never came"


def _idle(bridge):
    """Everything handed to the lane so far has run."""
    done = threading.Event()
    bridge._queue.put(done.set)
    assert done.wait(WAIT_S), "the lane never came to rest"


def _press(bridge, *, from_key=True):
    """A press whose stop call has done its work when this returns."""
    bridge.stop_turn(from_key=from_key)
    assert bridge._current.stop.done.wait(WAIT_S)


# ── the reply ends, and only that one ────────────────────────────────────────────────

def test_a_stop_ends_the_reply_and_the_next_message_is_answered(lane):
    """The reply ends at its next chunk with one stop notice, "Stopped." follows the closed
    bubble, the flag is down and the next message is answered in full. MUTATION: do not call
    `stop_session` in `stop_turn` - red."""
    a = lane([LONG, "Second answer."])
    held = a.events.hold("agent_chunk", 2)
    a.bridge.submit_turn("tell me about the sea")
    _reached(held)
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)

    said = a.events.said()
    text, notice, rest = said.partition(GENERATION_STOPPED)
    assert notice and not rest.strip() and text.strip() and LONG.startswith(text.rstrip())
    assert len(text.rstrip()) < len(LONG)
    assert a.events.notes() == [STOPPED_NOTE]
    names = a.events.names()
    assert names.index("agent_message_done") < names.index("system_note")
    assert a.stored()[-1] == ("assistant", said.rstrip())
    assert not a.tq.should_stop(a.chat)

    a.bridge.submit_turn("and now?")
    _idle(a.bridge)
    assert a.stored()[-1] == ("assistant", "Second answer.")
    assert a.events.notes() == [STOPPED_NOTE]


def test_on_screen_the_stopped_reply_stays_one_bubble(lane, monkeypatch):
    """The app, esc pressed while the reply grows: one bubble with the text and the notice, the
    bar says "stopping", and "Stopped." stands below. MUTATION: draw a note at the press - red."""
    from vaf.cli.tui_app.app import TuiEvents, VafApp
    from vaf.cli.tui_app.widgets import AgentMessage, SystemNote, TopBar
    monkeypatch.setattr(AgentBridge, "tasks_snapshot", lambda self: [])
    events = TuiEvents()
    held = SimpleNamespace(left=2, reached=threading.Event(), go=threading.Event())
    feed = events.agent_chunk

    def _chunk(text):
        feed(text)
        held.left -= 1
        if held.left == 0:
            held.reached.set()
            held.go.wait(WAIT_S)
    events.agent_chunk = _chunk
    bridge = lane([LONG], events).bridge
    app = VafApp(bridge, theme_key="vaf")
    events.bind(app)

    def _below():
        # From the reply on: "queued" may stand in front of it when a poll held the lane.
        kids = list(app.transcript.children)
        return kids[next(i for i, w in enumerate(kids) if isinstance(w, AgentMessage)):]

    async def drive(pilot):
        app._send_user("tell me about the sea")
        assert await _settle(pilot, held.reached.is_set)
        await pilot.press("escape")
        assert await _settle(pilot, lambda: app.query_one("#topbar", TopBar).stopping)
        assert [type(w) for w in _below()] == [AgentMessage]
        assert await _settle(pilot, bridge._current.stop.done.is_set)
        held.go.set()
        assert await _settle(pilot, lambda: len(_below()) == 2)
        assert [type(w) for w in _below()] == [AgentMessage, SystemNote]
        assert STOPPED_NOTE in str(_below()[1].render())
        assert await _settle(pilot, lambda: not app.query_one("#topbar", TopBar).working)
        assert not app.query_one("#topbar", TopBar).stopping
    try:
        _run(app, drive)
    finally:
        held.go.set()


def test_the_bar_says_stopping_until_the_reply_has_ended(lane):
    """A stop while a tool runs: the tool's end and the turn's end still send their states, and
    the bar keeps "stopping", then idle, never the success of a finished turn. MUTATION: send
    `tool_end`'s state past `_presence`; keep `_ended_in_success` of a stopped turn - red."""
    a = lane([SB.tool_call(Look.name, {}, text="I look."), "It is calm."])
    held = a.events.hold("tool_end")
    a.bridge.submit_turn("what does the sea do?")
    _reached(held)
    before = len(a.events.of("presence"))
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    states = [args[0] for args in a.events.of("presence")][before:]
    assert len(states) > 2 and set(states[:-1]) == {"stopping"} and states[-1] == "idle", states
    assert len(a.asked()) == 1


def test_a_state_sent_just_as_the_stop_is_pressed_does_not_cover_it(lane):
    """The lane has decided to say "talking" when the press shows "stopping": the bar ends on
    "stopping". MUTATION: do not ask again behind the event in `_presence` - red."""
    a = lane([LONG])
    seen = []

    def _press_first(state, detail=""):
        if state == "talking" and not seen:
            seen.append(state)
            _press(a.bridge)
    a.events.on("presence", _press_first)
    a.bridge.submit_turn("tell me about the sea")
    _idle(a.bridge)
    states = [args[0] for args in a.events.of("presence")]
    at = states.index("talking")
    assert states[at - 1] == states[at + 1] == "stopping", states
    assert set(states[at + 1:-1]) == {"stopping"} and states[-1] == "idle", states


def test_the_settling_of_a_finished_reply_leaves_later_work_alone(lane, monkeypatch):
    """A reply that used a tool shows its success and settles to idle a moment later. That comes
    on the lane, so it never lands inside a later reply, and is dropped when the lane has worked
    since. MUTATION: send it from the timer's thread; send it whatever ran since - red."""
    timers = []
    monkeypatch.setattr(agent_bridge.threading, "Timer", lambda delay, fn: timers.append(fn) or
                        SimpleNamespace(start=lambda: None, daemon=True))
    look = SB.tool_call(Look.name, {}, text="I look.")
    a = lane([look, "It is calm.", look, "Still calm.", LONG])

    def _states():
        return [args[0] for args in a.events.of("presence")]
    a.bridge.submit_turn("one")
    _idle(a.bridge)
    assert _states()[-1] == "success" and len(timers) == 1
    senders = []
    a.events.on("presence", lambda *args: senders.append(threading.current_thread()))
    timers[0]()
    _idle(a.bridge)
    assert _states()[-1] == "idle" and senders == [a.bridge._worker]

    a.bridge.submit_turn("two")
    _idle(a.bridge)
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("three")
    _reached(held)
    _press(a.bridge)
    before = _states()
    timers[1]()
    assert _states() == before and before[-1] == "stopping"
    held.go.set()
    _idle(a.bridge)
    after = _states()
    assert after[-1] == "idle" and after[-2] == "stopping"


def test_a_reply_that_breaks_after_the_press_still_ends_the_stop(lane, monkeypatch):
    """MUTATION: end the reply without the `finally` in `_reply` - red."""
    a = lane(["Fine again."])
    real = run_mod._process_agent_message

    def _breaks(*args, **kwargs):
        _press(a.bridge)
        raise RuntimeError("broken")
    monkeypatch.setattr(run_mod, "_process_agent_message", _breaks)
    monkeypatch.setattr(agent_bridge, "_write_crash_log", lambda: None)
    a.bridge._bubble_open = True
    a.bridge.submit_turn("one")
    _idle(a.bridge)
    assert a.events.notes() == [STOPPED_NOTE] and not a.bridge._bubble_open
    assert a.bridge._current is None and not a.tq.should_stop(a.chat)
    monkeypatch.setattr(run_mod, "_process_agent_message", real)
    a.bridge.submit_turn("two")
    _idle(a.bridge)
    assert a.stored()[-1] == ("assistant", "Fine again.")


# ── what waits behind the reply ──────────────────────────────────────────────────────

def test_waiting_messages_are_dropped_and_a_later_one_runs(lane):
    """Two messages wait at the press: neither runs nor fails, and the closing note says so. One typed
    after the press runs, also when the key is pressed again before the first stop is over.
    MUTATION: leave the waiting ones; do not mark them dropped; let the second press act - red."""
    a = lane([LONG, "About the wind."])
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.bridge.submit_turn("the land")
    a.bridge.submit_turn("the sky")
    _press(a.bridge)
    a.bridge.submit_turn("the wind")
    a.bridge.stop_turn(from_key=True)
    a.bridge.stop_turn()
    held.go.set()
    _idle(a.bridge)
    asked = a.asked()
    assert len(asked) == 2 and "the sea" in asked[0] and "the wind" in asked[1], asked
    assert a.events.notes() == [STOPPED_NOTE + STOPPED_DROPPED_NOTE]
    assert [c for r, c in a.stored() if r == "user"] == ["the sea", "the wind"]
    assert a.stored()[-1] == ("assistant", "About the wind.")
    assert a.bridge._waiting == [] and _errors(a.events) == []


def test_waiting_commands_still_run(lane):
    """MUTATION: empty the lane's queue at a stop - red."""
    a = lane([LONG])
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.bridge.describe_session()
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    notes = a.events.notes()
    assert notes[0] == STOPPED_NOTE and notes[1].startswith(f"id {a.chat}") and len(notes) == 2


@pytest.mark.parametrize("texts, said", [
    (["the sea"], "Your waiting message was dropped and will not run. The up arrow brings it "
                  "back."),
    (["the sea", "the land"], "Your 2 waiting messages were dropped and will not run. The up "
                              "arrow brings them back, one after the other."),
])
def test_a_message_just_submitted_is_found_by_a_stop(lane, texts, said):
    """The lane is busy with a command, or has not taken the message yet: it never runs, and the
    note says that and never that the command was stopped. MUTATION: decide by `_busy` or
    `_current` alone; say "Stopped."; one wording for one and for several - red."""
    a = lane(["never"])
    held = threading.Event()
    a.bridge._queue.put(lambda: held.wait(WAIT_S))
    for text in texts:
        a.bridge.submit_turn(text)
    assert not a.bridge._busy
    a.bridge.stop_turn(from_key=True)
    assert a.events.notes() == [said]
    held.set()
    _idle(a.bridge)
    assert a.asked() == [] and a.stored() == [] and a.events.of("agent_message_start") == []


def test_the_up_arrow_brings_dropped_messages_back(lane, monkeypatch):
    """What the note promises, in the app: the newest dropped message first, then the one before
    it. MUTATION: do not remember a sent message in `VafApp._send_user` - red."""
    from vaf.cli.tui_app.app import TuiEvents, VafApp
    monkeypatch.setattr(AgentBridge, "tasks_snapshot", lambda self: [])
    events, go = TuiEvents(), threading.Event()
    bridge = lane(["never"], events).bridge
    app = VafApp(bridge, theme_key="vaf")
    events.bind(app)

    async def drive(pilot):
        bridge._queue.put(lambda: go.wait(WAIT_S))
        app._send_user("tell me about the sea")
        app._send_user("tell me about the land")
        box = app.query_one("#promptbox")
        box.focus()
        await pilot.press("escape")
        assert await _settle(pilot, lambda: any("2 waiting messages" in n for n in _notes(app)))
        await pilot.press("up")
        assert box.text == "tell me about the land"
        await pilot.press("up")
        assert box.text == "tell me about the sea"
    try:
        _run(app, drive)
    finally:
        go.set()


# ── a stop outside the model's stream ────────────────────────────────────────────────

def test_a_stop_in_the_summary_stops_the_message_behind_it(lane):
    """Sub-agent results are summarized in front of the typed message. A stop there is used up
    by the summary, and still no model is asked for the message, which the chat keeps with the
    notice. MUTATION: drop the `request_stop` in `_answer` - red."""
    a = lane([LONG, "never"])
    a.found.append("Sub-Agent 'research_agent' completed:\nthe sea is deep")
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("how deep is it?")
    _reached(held)
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    assert len(a.asked()) == 1 and "the sea is deep" in a.asked()[0]
    assert a.stored() == [("user", "how deep is it?"), ("assistant", GENERATION_STOPPED)]
    assert a.events.notes() == [STOPPED_NOTE]
    assert not a.tq.should_stop(a.chat)


def test_a_stop_before_the_model_is_asked_leaves_no_empty_reply(lane):
    """MUTATION: no `stop_notice_after` in `_process_agent_message` - red."""
    a = lane(["never"])
    held = a.events.hold("agent_message_start")
    a.bridge.submit_turn("the sea")
    _reached(held)
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    assert a.asked() == []
    assert a.events.said() == GENERATION_STOPPED
    assert a.stored() == [("user", "the sea"), ("assistant", GENERATION_STOPPED)]


def test_a_stop_between_two_rounds_ends_the_text_with_the_notice(lane):
    """The model's text in front of a tool call stays, and the notice stands apart from it.
    MUTATION: say the notice only when nothing was streamed; without the blank line - red."""
    a = lane([SB.tool_call(Look.name, {}, text="I look."), "never"])
    held = a.events.hold("tool_end")
    a.bridge.submit_turn("the sea")
    _reached(held)
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    assert a.stored()[-1] == ("assistant", "I look.\n\n" + GENERATION_STOPPED)


@pytest.mark.parametrize("streamed, stopped, stored", [
    ("<think>let me see", True, f"<think>let me see</think>\n\n{GENERATION_STOPPED}"),
    (f"<think>It says {GENERATION_STOPPED}", True,
     f"<think>It says {GENERATION_STOPPED}</think>\n\n{GENERATION_STOPPED}"),
    (f"Text\n\n{GENERATION_STOPPED}", True, f"Text\n\n{GENERATION_STOPPED}"),
    ("A plain answer.", False, "A plain answer."),
])
def test_the_notice_comes_once_outside_the_reasoning_and_only_for_a_stop(
        lane, streamed, stopped, stored):
    """MUTATION: do not close open reasoning; say the notice twice; say it without a stop -
    red."""
    a = lane([])
    events = Screen()

    def _step(text, stream_callback=None, **kwargs):
        stream_callback(streamed)
        return "x"
    agent = SimpleNamespace(chat_step=_step, last_turn=TurnStatus(stopped=stopped),
                            get_token_usage=lambda **k: (1, 2))
    bridge = SimpleNamespace(events=events, note_streaming_started=lambda: None,
                             _presence=lambda *a: None)
    run_mod._process_agent_message(agent, "hi", agent_bridge._StreamSurface(bridge), a.session)
    assert a.stored()[-1] == ("assistant", stored)
    assert (GENERATION_STOPPED in events.said()) is stopped
    assert events.said("agent_think").count(GENERATION_STOPPED) == (
        streamed.count(GENERATION_STOPPED) if "<think>" in streamed else 0)


# ── replies nobody typed ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", ["summary", "timer"])
def test_a_reply_nobody_typed_can_be_stopped(lane, kind):
    """A summary the drain timer starts and a timer's turn. MUTATION: no `_reply` around the
    summary in `_drain_once` - red."""
    a = lane([LONG])
    held = a.events.hold("agent_chunk")
    if kind == "summary":
        a.found.append("Sub-Agent 'research_agent' completed:\nthe sea is deep")
        a.bridge.drain_tick()
    else:
        a.tq.add(a.chat, "look at the sea", source="web", metadata={"timer": True})
        a.bridge.queue_tick()
    _reached(held)
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    assert GENERATION_STOPPED in a.events.said() and LONG not in a.events.said()
    assert a.events.notes() == [STOPPED_NOTE]
    assert not a.tq.should_stop(a.chat) and not a.tq.is_busy()


def test_the_note_says_what_else_the_stop_did(lane, monkeypatch):
    """A timer of this chat that waits in the queue goes with the stop; a sub-agent goes on.
    MUTATION: drop either clause of the note - red."""
    real = vaf.stop_session
    monkeypatch.setitem(vars(vaf), "stop_session",
                        lambda *a, **k: dict(real(*a, **k), subagents_kept=True))
    a = lane([LONG])
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.tq.add(a.chat, "wake up", source="web", metadata={"timer": True})
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    assert a.events.notes() == [STOPPED_NOTE + STOPPED_WAKES_DROPPED_NOTE + STOPPED_KEPT_NOTE]


@pytest.mark.parametrize("where", ["agent_message_start", "tool_end"])
def test_a_summary_stopped_outside_its_stream_ends_with_the_notice(lane, where):
    """Stopped before a model is asked there is a bubble with the notice, stopped after a tool the
    text in front of it does not pass for the whole summary. No summary is stored. MUTATION: no
    `stop_notice_after` in `_summarize_results` - red."""
    a = lane([SB.tool_call(Look.name, {}, text="I look."), "never"])
    a.found.append("Sub-Agent 'research_agent' completed:\nthe sea is deep")
    held = a.events.hold(where)
    a.bridge.drain_tick()
    _reached(held)
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    before = "" if where == "agent_message_start" else "I look.\n\n"
    assert a.events.said() == before + GENERATION_STOPPED
    names = a.events.names()
    last = len(names) - 1 - names[::-1].index("agent_chunk")
    assert last < names.index("agent_message_done") < names.index("system_note")
    assert a.events.notes() == [STOPPED_NOTE] and a.stored() == []


def test_a_second_command_says_that_a_stop_is_under_way_unless_a_bubble_is_open(lane):
    """Before the first word, and after a tool's card closed the bubble, `interrupt` answers; esc
    is silent, and while a bubble grows so is the command, whose note would split it. MUTATION:
    say nothing at all; ignore the open bubble; answer the key too - red."""
    a = lane([LONG, SB.tool_call(Look.name, {}, text="I look."), "never"])

    def _stop_at(where, count=1):
        held = a.events.hold(where, count)
        a.bridge.submit_turn("the sea")
        _reached(held)
        _press(a.bridge)
        before = len(a.events.notes())
        a.bridge.stop_turn(from_key=True)
        assert len(a.events.notes()) == before
        a.bridge.stop_turn()
        said = a.events.notes()[before:]
        held.go.set()
        _idle(a.bridge)
        return said
    assert _stop_at("agent_message_start") == [ALREADY_STOPPING_NOTE]
    assert _stop_at("agent_chunk") == []
    assert _stop_at("tool_end") == [ALREADY_STOPPING_NOTE]


# ── nothing to stop ──────────────────────────────────────────────────────────────────

def test_with_nothing_running_the_command_says_so_and_the_key_is_silent(lane, monkeypatch):
    """Also while a poll holds the lane, which writes no reply. MUTATION: decide by `_busy`;
    a note for an idle esc - red."""
    a = lane([])
    polling, go = threading.Event(), threading.Event()

    def _poll(tui, agent):
        polling.set()
        go.wait(WAIT_S)
        return []
    monkeypatch.setattr(run_mod, "_check_subagent_results", _poll)
    a.bridge.stop_turn(from_key=True)
    assert a.events.notes() == []
    a.bridge.stop_turn()
    assert a.events.notes() == [NOTHING_RUNNING_NOTE]
    a.bridge.drain_tick()
    assert polling.wait(WAIT_S) and a.bridge._busy
    a.bridge.stop_turn(from_key=True)
    a.bridge.stop_turn()
    go.set()
    _idle(a.bridge)
    assert a.events.notes() == [NOTHING_RUNNING_NOTE] * 2
    assert "stopping" not in [args[0] for args in a.events.of("presence")]


# ── the stop call ────────────────────────────────────────────────────────────────────

def test_the_stop_call_keeps_the_sub_agents_and_leaves_the_ui_thread(lane, monkeypatch):
    """MUTATION: call `stop_session` directly in `stop_turn`; leave `include_subagents` out -
    red."""
    calls = []
    real = vaf.stop_session

    def _spy(*args, **kwargs):
        calls.append((threading.current_thread(), args, kwargs))
        return real(*args, **kwargs)
    monkeypatch.setitem(vars(vaf), "stop_session", _spy)
    a = lane([LONG])
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    [(thread, args, kwargs)] = calls
    assert args == (a.chat,) and kwargs == {"include_subagents": False}
    assert thread not in (threading.current_thread(), a.bridge._worker) and thread.daemon


def test_a_stop_call_that_comes_late_cannot_stop_the_next_message(lane, monkeypatch):
    """The call hangs until the reply has ended by itself. The lane waits for it, so the next
    message starts after it and is answered in full. No clock decides: the call goes on once the
    lane waits for it, or once the next message has started, which only a lane that does not wait
    gets to. MUTATION: do not wait for the call in `_end_reply` - red."""
    a = lane(["First answer.", LONG])
    real, decided = vaf.stop_session, threading.Event()

    def _late(*args, **kwargs):
        assert decided.wait(WAIT_S)
        return real(*args, **kwargs)
    monkeypatch.setitem(vars(vaf), "stop_session", _late)
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    second = a.events.hold("agent_message_start")
    a.bridge.stop_turn(from_key=True)
    stop = a.bridge._current.stop
    wait = stop.done.wait

    def _seen_waiting(timeout=None):
        decided.set()
        return wait(timeout)
    stop.done.wait = _seen_waiting
    a.bridge.submit_turn("the land")
    held.go.set()
    _reached(second)
    decided.set()
    assert wait(WAIT_S)
    second.go.set()
    _idle(a.bridge)
    assert a.stored()[-1] == ("assistant", LONG)
    assert not a.tq.should_stop(a.chat)


@pytest.mark.parametrize("how", ["the call raises", "no thread"])
def test_a_stop_that_could_not_be_made_is_taken_back(lane, monkeypatch, how):
    """Nobody reads "Stopped." for a reply that goes on: the note says so, the waiting message
    still runs in its place, and the next press stops the reply. MUTATION: no `_stop_failed`;
    keep the messages dropped; keep the failed stop - red."""
    a = lane([LONG, "About the land.", "About the wind."])
    real, thread = vaf.stop_session, threading.Thread
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.bridge.submit_turn("the land")

    def _fails(*args, **kwargs):
        a.bridge.submit_turn("the wind")            # typed while the stop is under way
        raise RuntimeError("can't start new thread" if how == "no thread" else "no queue")
    if how == "no thread":
        monkeypatch.setattr(agent_bridge.threading, "Thread",
                            lambda *args, **kwargs: SimpleNamespace(start=_fails))
    else:
        monkeypatch.setitem(vars(vaf), "stop_session", _fails)
    a.bridge.stop_turn(from_key=True)
    assert _until(lambda: a.events.of("event_note"))
    assert a.events.of("event_note") == [("Stop", agent_bridge.STOP_FAILED_NOTE, "error")]
    assert a.events.of("presence")[-1][0] == "thinking"
    assert a.events.notes() == [] and len(a.bridge._waiting) == 2
    monkeypatch.setattr(agent_bridge.threading, "Thread", thread)
    monkeypatch.setitem(vars(vaf), "stop_session", real)
    second = a.events.hold("agent_chunk", 2)
    held.go.set()
    _reached(second)
    _press(a.bridge)
    second.go.set()
    _idle(a.bridge)
    assert a.events.notes() == [STOPPED_NOTE + STOPPED_DROPPED_NOTE]
    assert len(a.asked()) == 1 and LONG not in a.events.said()


def test_messages_of_a_failed_stop_run_in_their_order(lane, monkeypatch):
    """The reply ends by itself while the failing call is under way. MUTATION: say "Stopped."
    anyway in `_end_reply`; keep the messages dropped - red."""
    a = lane(lambda request: LONG)
    go = threading.Event()

    def _fails(*args, **kwargs):
        assert go.wait(WAIT_S)
        raise RuntimeError("no queue")
    monkeypatch.setitem(vars(vaf), "stop_session", _fails)
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.bridge.submit_turn("the land")
    a.bridge.stop_turn(from_key=True)
    a.bridge.submit_turn("the wind")
    a.events.on("turn_finished", lambda ran: go.set())
    held.go.set()
    _idle(a.bridge)
    assert a.events.notes() == []
    assert [c for r, c in a.stored() if r == "user"] == ["the sea", "the land", "the wind"]
    assert a.bridge._waiting == [] and a.bridge._current is None


def test_a_call_that_hangs_on_the_sub_agent_file_takes_nothing_from_the_next_reply(
        lane, monkeypatch):
    """Longer than the lane waits: the call has armed the flag and dropped the queue before it
    reads that file, so the next reply and a timer that fires meanwhile stay. MUTATION: read the
    file first in `vaf.stop_session` - red."""
    from vaf.core import subagent_ipc
    monkeypatch.setattr(agent_bridge, "STOP_CALL_WAIT_S", 0.01)
    real, go, callers = subagent_ipc.get_ipc, threading.Event(), []

    def _hangs():
        if threading.current_thread().name == "vaf-tui-stop":
            callers.append(threading.current_thread())
            assert go.wait(2 * WAIT_S)
        return real()
    monkeypatch.setattr(subagent_ipc, "get_ipc", _hangs)
    a = lane([LONG, LONG])
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.bridge.stop_turn(from_key=True)
    stop = a.bridge._current.stop
    assert _until(lambda: callers)
    held.go.set()
    _idle(a.bridge)
    assert LONG not in a.events.said()
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the land")
    _reached(held)
    timer = a.tq.add(a.chat, "wake up", source="web", metadata={"timer": True})
    go.set()
    assert stop.done.wait(WAIT_S)
    held.go.set()
    _idle(a.bridge)
    assert a.stored()[-1] == ("assistant", LONG)
    assert a.tq.get(timeout=0) is timer
    a.tq.task_done(task=timer)


@pytest.mark.parametrize("stands", ["for good", "until the lane has waited"])
def test_a_stop_thread_that_is_late_cannot_reach_the_next_reply(lane, monkeypatch, stands):
    """The thread stands still in front of the call. When the lane has gone on, the call is not
    made at all; when it is made at the end of the wait, the lane waits for it anew. MUTATION:
    call without asking for the current reply; do not wait anew - red."""
    monkeypatch.setattr(agent_bridge, "STOP_CALL_WAIT_S", 0.01)
    real, thread = vaf.stop_session, threading.Thread
    run, made, go_on = threading.Event(), threading.Event(), threading.Event()

    def _late_thread(*args, **kwargs):
        if kwargs.get("name") == "vaf-tui-stop":
            target = kwargs["target"]
            kwargs["target"] = lambda: run.wait(WAIT_S) and target()
        return thread(*args, **kwargs)

    def _spy(*args, **kwargs):
        made.set()
        assert go_on.wait(WAIT_S)
        return real(*args, **kwargs)
    monkeypatch.setattr(agent_bridge.threading, "Thread", _late_thread)
    monkeypatch.setitem(vars(vaf), "stop_session", _spy)
    a = lane(["First answer.", LONG])
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.bridge.stop_turn(from_key=True)
    stop, waits = a.bridge._current.stop, []
    wait = stop.done.wait

    def _times_out(timeout=None):
        waits.append(timeout)
        if stands == "for good":
            return wait(timeout)
        if len(waits) == 1:                     # over just as the call begins
            run.set()
            assert made.wait(WAIT_S)
            return False
        go_on.set()
        return wait(WAIT_S)
    stop.done.wait = _times_out
    second = a.events.hold("agent_message_start")
    a.bridge.submit_turn("the land")
    held.go.set()
    _reached(second)
    run.set()
    go_on.set()
    assert wait(WAIT_S)
    second.go.set()
    _idle(a.bridge)
    assert a.stored()[-1] == ("assistant", LONG)
    assert made.is_set() == (stands != "for good")
    assert a.events.notes() == [STOPPED_NOTE]


def test_a_press_right_after_a_failed_stop_keeps_the_bar_on_stopping(lane, monkeypatch):
    """The failed stop is taken back, the next press comes in front of its "thinking". MUTATION:
    send "thinking" past `_presence` in `_stop_failed` - red."""
    a = lane([LONG])
    real, stops = vaf.stop_session, []

    def _fails_once(*args, **kwargs):
        stops.append(a.bridge._current.stop)
        if len(stops) == 1:
            raise RuntimeError("no queue")
        return real(*args, **kwargs)
    monkeypatch.setitem(vars(vaf), "stop_session", _fails_once)
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)

    def _press_again(state, detail=""):
        if state == "thinking":
            a.events.hooks.clear()
            a.bridge.stop_turn(from_key=True)
    a.events.on("presence", _press_again)
    a.bridge.stop_turn(from_key=True)
    assert _until(lambda: a.events.of("event_note"))
    assert _until(lambda: len(stops) == 2) and stops[1].done.wait(WAIT_S)
    assert a.events.of("presence")[-1][0] == "stopping"
    held.go.set()
    _idle(a.bridge)
    assert a.events.notes() == [STOPPED_NOTE]


@pytest.mark.parametrize("broken", ["vaf.core.subagent_ipc.get_ipc",
                                    "vaf.core.confirmation_store.cancel_gate"])
def test_a_stop_that_breaks_after_it_dropped_a_timer_still_says_so(lane, monkeypatch, broken):
    """`vaf.stop_session` never raises, so a step that fails behind the first is no failed stop:
    nobody reads "nothing was dropped". MUTATION: let either step raise in `stop_session` -
    red."""
    a = lane([LONG])
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.tq.add(a.chat, "wake up", source="web", metadata={"timer": True})
    broke = []

    def _breaks(*args, **kwargs):
        broke.append(1)
        raise OSError("unreadable")
    with monkeypatch.context() as patch:
        patch.setattr(broken, _breaks)
        _press(a.bridge)
    held.go.set()
    _idle(a.bridge)
    assert broke and _errors(a.events) == []
    assert a.events.notes() == [STOPPED_NOTE + STOPPED_WAKES_DROPPED_NOTE]
    assert LONG not in a.events.said()


def test_a_stop_call_that_hangs_does_not_hold_the_lane(lane, monkeypatch):
    """MUTATION: wait without a bound in `_end_reply` - red (the lane never comes to rest)."""
    monkeypatch.setattr(agent_bridge, "STOP_CALL_WAIT_S", 0.01)
    go = threading.Event()
    monkeypatch.setitem(vars(vaf), "stop_session", lambda *a, **k: go.wait(2 * WAIT_S) and {})
    a = lane(["First answer.", "Second answer."])
    held = a.events.hold("agent_chunk")
    a.bridge.submit_turn("the sea")
    _reached(held)
    a.bridge.stop_turn(from_key=True)
    held.go.set()
    try:
        a.bridge.submit_turn("the land")
        _idle(a.bridge)
        assert a.stored()[-1] == ("assistant", "Second answer.")
        assert a.events.notes() == [STOPPED_NOTE]
    finally:
        go.set()


# ── fuzz: any order of messages, presses, commands and steps of the lane ─────────────

class _ByHand(AgentBridge):
    """The bridge without its thread: the test takes the lane's steps itself."""

    def _lane_loop(self):
        return


class _FuzzAgent:
    """The engine's stop contract on the real task queue, and more of the random operations in
    the middle of every reply."""

    current_session_id = "chat-fuzz"
    LANGUAGE_NAMES_NATIVE = {}
    history = ()

    def __init__(self):
        self.last_turn = TurnStatus()
        self.answered = []
        self.inside = lambda: None

    def get_token_usage(self):
        return 1, 2

    def chat_step(self, text, **kwargs):
        queue = TaskQueue()
        if queue.should_stop(self.current_session_id):
            queue.clear_stop(self.current_session_id)
            self.last_turn = TurnStatus(stopped=True)
            return
        self.last_turn = TurnStatus()
        self.answered.append(text)
        self.inside()
        if queue.should_stop(self.current_session_id):
            queue.clear_stop(self.current_session_id)
            self.last_turn = TurnStatus(stopped=True)


def _sequence(seed, monkeypatch):
    """One seeded sequence against a model of what has to happen. Returns what went wrong."""
    rng = random.Random(seed)
    agent, events = _FuzzAgent(), Recorder()
    session = SimpleNamespace(id=agent.current_session_id, add_message=lambda *a, **k: None)
    bridge = _ByHand(agent, session, None, events)
    pending, expected, commands, ran = [], [], [], []
    now = SimpleNamespace(text=None, stopped=False, count=0, results=False)
    problems = []

    def _submit():
        now.count += 1
        pending.append(f"m{now.count}")
        bridge.submit_turn(pending[-1])

    def _command():
        now.count += 1
        commands.append(now.count)
        bridge._submit(lambda n=now.count: ran.append(n))

    def _press():
        if now.text is not None:
            if now.stopped:
                bridge.stop_turn(from_key=True)
                return
            now.stopped = True
        pending.clear()
        bridge.stop_turn(from_key=True)
        if now.text is not None and rng.random() < 0.7:
            bridge._current.stop.done.wait(WAIT_S)      # else the call races the turn's end

    def _found(tui, _agent):
        found, now.results = now.results, False
        return ["result"] if found else []

    def _summarize(found, surface):
        # The summary's own chat_step, without its prompt.
        now.text = now.text or "summary"
        agent.chat_step("summary")

    def _reply(agent_, text, surface, session_, *, typed=None):
        agent.chat_step(text)

    def _inside():
        for _ in range(rng.randrange(4)):
            rng.choice((_submit, _press, _command))()
    agent.inside = _inside
    monkeypatch.setattr(run_mod, "_check_subagent_results", _found)
    monkeypatch.setattr(run_mod, "_process_agent_message", _reply)
    bridge._summarize_results = _summarize
    answer = bridge._answer

    def _answer(text, **kwargs):
        # A typed message starts: the oldest one no press has dropped, and only that one.
        if not pending or pending.pop(0) != text:
            problems.append(f"{text} started")
        now.text, now.stopped = text, False
        answer(text, **kwargs)
        expected.append(text)
    bridge._answer = _answer

    def _step():
        if not bridge._queue.empty():
            bridge._queue.get_nowait()()
            now.text, now.stopped = None, False
            if bridge._current is not None or TaskQueue().should_stop(session.id):
                problems.append("something was left behind a step")

    def _results():
        now.results = True
        bridge._submit(bridge._drain_and_summarize)

    for _ in range(rng.randrange(4, 16)):
        rng.choice((_submit, _press, _command, _step, _step, _results))()
        if [t for t in bridge._waiting if t.dropped] or len(bridge._waiting) != len(pending):
            problems.append(f"waiting: {len(bridge._waiting)}, not {len(pending)}")
    agent.inside = lambda: None
    while not bridge._queue.empty():
        _step()
    if _errors(events):
        problems.append(f"errors: {_errors(events)}")
    if pending or bridge._waiting or ran != commands or len(set(expected)) != len(expected):
        problems.append(f"at rest: {pending} {bridge._waiting} {ran} {commands} {expected}")
    if [t for t in agent.answered if t != "summary" and t not in expected]:
        problems.append("a message was answered that never started")
    return problems


def test_any_order_of_messages_presses_and_steps(tq, monkeypatch):  # noqa: F811
    """A message submitted before an effective press and not started never runs, one submitted
    after it runs once, commands always run, and at rest nothing is left and the flag is down.
    Seed 6940, 200 sequences here; VAF_FUZZ_TUI_STOP=<n> for more. MUTATION: leave the waiting
    messages; let a second press act; empty the queue at a stop - red."""
    import vaf.core.speech as speech_mod
    from vaf.core import subagent_ipc
    monkeypatch.setattr(speech_mod, "get_speech_manager",
                        lambda: SimpleNamespace(stop=lambda: None))
    monkeypatch.setattr(subagent_ipc, "get_ipc",
                        lambda: SimpleNamespace(get_active_tasks=lambda **k: []))
    count = int(os.environ.get("VAF_FUZZ_TUI_STOP", "200"))
    bad = {}
    for seed in range(6940, 6940 + count):
        problems = _sequence(seed, monkeypatch)
        if problems:
            bad[seed] = problems
    assert not bad, f"{len(bad)} of {count}: {list(bad.items())[:3]}"
