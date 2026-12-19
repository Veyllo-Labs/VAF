# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The agent bridge: the classic turn machinery driven through duck surfaces.

The load-bearing claim of the full-screen lane is that there is NO second turn
implementation: the REAL `_process_agent_message` (think-state machine, web
mirroring, session persistence) runs against `_StreamSurface`, and the summary
turn runs with the classic flag set. These tests therefore drive the real
imported functions with a FakeAgent and assert what arrives on the events
contract - if the classic function changes shape, they fail here first, which
is exactly the early warning the port needs.
"""
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.cli.tui_app.agent_bridge import AgentBridge, _inline_attachments
from vaf.core.session import TurnStatus


def _wait_for(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


class Recorder:
    """The events contract, verbatim - a missing method here means the bridge
    grew a callback the app does not implement yet."""

    def __init__(self):
        self.calls = []

    def _rec(self, name, *args):
        self.calls.append((name, args))

    def turn_started(self, text):            self._rec("turn_started", text)
    def agent_message_start(self):           self._rec("agent_message_start")
    def agent_chunk(self, text):             self._rec("agent_chunk", text)
    def agent_think(self, text):             self._rec("agent_think", text)
    def agent_message_done(self):            self._rec("agent_message_done")
    def agent_round(self, number):           self._rec("agent_round", number)
    def turn_finished(self, tools_ran):      self._rec("turn_finished", tools_ran)
    def event_note(self, t, m, s):           self._rec("event_note", t, m, s)
    def system_note(self, text):             self._rec("system_note", text)
    def renderable(self, obj):               self._rec("renderable", obj)
    def tool_start(self, tool, preview):     self._rec("tool_start", tool, preview)
    def tool_end(self, tool, ok, duration, output=""):
        self._rec("tool_end", tool, ok, duration, output)
    def gate_required(self, tool, reason, preview="", notes="", offer_standing=True,
                      trusts_folder=True):
        self._rec("gate_required", tool, reason, preview, notes, offer_standing, trusts_folder)
    def gate_decision(self, decision):       self._rec("gate_decision", decision)
    def presence(self, state, detail=""):    self._rec("presence", state)
    def context(self, used, total):          self._rec("context", used, total)

    def names(self):
        return [c[0] for c in self.calls]

    def texts(self, name):
        return "".join(str(a[0]) for n, a in self.calls if n == name and a)


class FakeSession:
    def __init__(self):
        self.id = "sess-tui-test"
        self.messages = []

    def add_message(self, role, content, **kwargs):
        self.messages.append((role, content))


class FakeAgent:
    def __init__(self, script="Hello world"):
        self.script = script
        self.history = []
        self.last_turn = TurnStatus()                 # the engine's public turn reading
        self.current_session_id = "sess-tui-test"
        self.seen_inputs = []
        self.seen_kwargs = []
        self.LANGUAGE_NAMES_NATIVE = {"en": "English", "de": "Deutsch"}

    def _detect_user_language(self, text):
        return "en"

    def chat_step(self, user_input, stream_callback=None, **kwargs):
        self.seen_inputs.append(user_input)
        self.seen_kwargs.append(kwargs)
        if callable(self.script):
            return self.script(stream_callback)
        if isinstance(self.script, list):             # tags arrive as whole tokens,
            if stream_callback:                       # the way the engine emits them
                for chunk in self.script:
                    stream_callback(chunk)
            return "".join(self.script)
        if stream_callback:
            for i in range(0, len(self.script), 7):   # chunked like a real stream
                stream_callback(self.script[i:i + 7])
        return self.script

    def get_token_usage(self):
        return 10, 100

    def set_event_sink(self, sink):
        self.sink = sink

    def shutdown(self):
        pass


class FakeWeb:
    """Everything `_process_agent_message` mirrors to, as no-ops."""

    def update_status(self, *a, **k): pass
    def log(self, *a, **k): pass
    def emit_agent_message(self, *a, **k): pass
    def emit_message_complete(self, *a, **k): pass
    def emit_stats(self, *a, **k): pass
    def push_update(self, *a, **k): pass
    def register_agent(self, *a, **k): pass


@pytest.fixture()
def quiet_run_module(monkeypatch, tmp_path):
    """Point the classic function's side channels at stubs: web mirror, the
    session save, speech, and the real IPC drain."""
    import vaf.cli.cmd.run as run_mod
    import vaf.core.session as session_mod
    import vaf.core.speech as speech_mod

    web = FakeWeb()
    monkeypatch.setattr(run_mod, "get_web_interface", lambda: web)

    saved = []

    class _StubMgr:
        def __init__(self, *a, **k): pass
        def save(self, session, **k): saved.append(session)
        def list(self, limit=50, **k): return []

    monkeypatch.setattr(session_mod, "SessionManager", _StubMgr)
    monkeypatch.setattr(speech_mod, "get_speech_manager",
                        lambda: SimpleNamespace(stop=lambda: None))
    monkeypatch.setattr(run_mod, "_check_subagent_results", lambda tui, agent: [])
    return SimpleNamespace(web=web, saved=saved)


def _make_bridge(agent, events):
    return AgentBridge(agent, FakeSession(), None, events)


# ── the real _process_agent_message through _StreamSurface ──────────────────────────

def test_think_and_answer_split_through_the_real_classic_function(quiet_run_module):
    """The whole routing contract is one word: the classic think machine prints
    style="dim" for think text and "bold ..." for answer text."""
    events = Recorder()
    bridge = _make_bridge(FakeAgent(
        ["<think>", "pondering deeply", "</think>", "The answer."]), events)

    bridge.submit_turn("hi")
    assert _wait_for(lambda: "turn_finished" in events.names())

    assert "pondering deeply" in events.texts("agent_think")
    assert "The answer." in events.texts("agent_chunk")
    assert "pondering" not in events.texts("agent_chunk")
    bridge.shutdown()


def test_turn_lifecycle_order_and_session_persistence(quiet_run_module):
    events = Recorder()
    agent = FakeAgent("Plain reply")
    bridge = _make_bridge(agent, events)

    bridge.submit_turn("hello there")
    assert _wait_for(lambda: "turn_finished" in events.names())

    names = events.names()
    assert names.index("turn_started") < names.index("agent_message_start")
    assert names.index("agent_message_start") < names.index("agent_message_done")
    assert names.index("agent_message_done") <= names.index("turn_finished")

    # Caller-side contract: the USER message is the bridge's job, the assistant
    # message is `_process_agent_message`'s (with think tags preserved as XML).
    assert ("user", "hello there") in bridge.session.messages
    assert any(r == "assistant" and "Plain reply" in c
               for r, c in bridge.session.messages)
    assert ("context", (10, 100)) in events.calls
    bridge.shutdown()


def test_async_ack_reply_reaches_the_transcript(quiet_run_module):
    """[ASYNC_ACK] bypasses streaming; the classic function prints it directly,
    so it must arrive as a chunk, not vanish."""
    events = Recorder()
    bridge = _make_bridge(FakeAgent(lambda cb: "[ASYNC_ACK] Task started."), events)

    bridge.submit_turn("go")
    assert _wait_for(lambda: "turn_finished" in events.names())

    assert "Task started." in events.texts("agent_chunk")
    bridge.shutdown()


def test_a_crashing_turn_becomes_an_error_note_not_a_dead_lane(quiet_run_module):
    events = Recorder()

    def _boom(cb):
        raise RuntimeError("backend fell over")

    bridge = _make_bridge(FakeAgent(_boom), events)
    bridge.submit_turn("hi")
    assert _wait_for(lambda: "turn_finished" in events.names())

    assert any(n == "event_note" and a[0] == "Error" and "backend fell over" in a[1]
               for n, a in events.calls)
    assert not bridge.busy

    # The lane survives: a second turn still runs.
    bridge.agent.script = "recovered"
    bridge.submit_turn("again")
    assert _wait_for(lambda: "recovered" in events.texts("agent_chunk"))
    bridge.shutdown()


def test_at_file_references_are_inlined_before_the_agent_sees_them(quiet_run_module, tmp_path):
    note = tmp_path / "note.txt"
    note.write_text("the secret ingredient")

    events = Recorder()
    agent = FakeAgent("ok")
    bridge = _make_bridge(agent, events)
    bridge.submit_turn(f"summarize @{note}")
    assert _wait_for(lambda: "turn_finished" in events.names())

    # Classic wrapper, byte-faithful: full user-typed path, classic delimiters.
    assert any("the secret ingredient" in i and f"--- FILE: {note} ---" in i
               for i in agent.seen_inputs)
    bridge.shutdown()


def test_failed_attachment_reports_and_keeps_the_token(quiet_run_module):
    """Classic behavior: a failed read is a VISIBLE error and the literal
    @token stays in the message - never a silent drop."""
    events = Recorder()
    agent = FakeAgent("ok")
    bridge = _make_bridge(agent, events)
    bridge.submit_turn("see @/nonexistent/nope.txt")
    assert _wait_for(lambda: "turn_finished" in events.names())

    assert any(n == "event_note" and a[0] == "Error" and "Failed to attach" in a[1]
               for n, a in events.calls)
    assert any("@/nonexistent/nope.txt" in i for i in agent.seen_inputs)
    bridge.shutdown()


def test_inline_attachments_leaves_nonfiles_alone():
    assert _inline_attachments("ping @nonexistent/path.txt") == "ping @nonexistent/path.txt"
    assert _inline_attachments("no at-sign here") == "no at-sign here"


def test_tool_turns_end_in_success_then_settle_to_idle(quiet_run_module):
    """The success ring must actually render: the lane's final idle is deferred
    past the avatar's one-shot window instead of overwriting success in the
    same tick."""
    events = Recorder()
    agent = FakeAgent("placeholder")
    bridge = _make_bridge(agent, events)

    def _script(cb):
        bridge.on_sink_event({"type": "tool_start", "tool": "x", "args": {}})
        bridge.on_sink_event({"type": "tool_end", "tool": "x", "ok": True})
        cb("ok")
        return "ok"

    agent.script = _script
    bridge.submit_turn("go")
    assert _wait_for(lambda: "turn_finished" in events.names())
    time.sleep(0.3)

    presences = [a[0] for n, a in events.calls if n == "presence"]
    assert presences[-1] == "success", presences
    assert _wait_for(
        lambda: [a[0] for n, a in events.calls if n == "presence"][-1] == "idle",
        timeout=4)
    bridge.shutdown()


def test_first_answer_chunk_flips_presence_to_talking(quiet_run_module):
    events = Recorder()
    bridge = _make_bridge(FakeAgent("A reply."), events)
    bridge.submit_turn("hi")
    assert _wait_for(lambda: "turn_finished" in events.names())

    presences = [a[0] for n, a in events.calls if n == "presence"]
    assert "talking" in presences
    bridge.shutdown()


# ── the drain summary turn ──────────────────────────────────────────────────────────

def test_drain_summary_runs_with_the_classic_flags(quiet_run_module, monkeypatch):
    """Found results trigger the summary turn EXACTLY like run.py:1264-1307:
    workflows disabled, tools enabled, results embedded in the instruction."""
    import vaf.cli.cmd.run as run_mod
    monkeypatch.setattr(run_mod, "_check_subagent_results",
                        lambda tui, agent: ["research finding one"])

    events = Recorder()
    agent = FakeAgent("Summary: done.")
    bridge = _make_bridge(agent, events)

    bridge.drain_tick()
    assert _wait_for(lambda: "Summary: done." in events.texts("agent_chunk"))

    instruction = agent.seen_inputs[-1]
    kwargs = agent.seen_kwargs[-1]
    assert "research finding one" in instruction
    assert kwargs.get("disable_workflows") is True
    assert kwargs.get("disable_tools") is False
    assert ("context", (10, 100)) in events.calls
    bridge.shutdown()


def test_drain_tick_never_interleaves_with_a_running_turn(quiet_run_module):
    """Rule 4.3 territory: the drain must not run while a turn holds the lane."""
    events = Recorder()
    bridge = _make_bridge(FakeAgent("x"), events)
    submitted = []
    bridge._submit = lambda fn: submitted.append(fn)

    bridge._busy = True
    bridge.drain_tick()
    assert submitted == []

    bridge._busy = False
    bridge.drain_tick()
    assert len(submitted) == 1


# ── the engine event sink ───────────────────────────────────────────────────────────

def test_sink_events_dispatch_to_ui_events(quiet_run_module):
    events = Recorder()
    bridge = _make_bridge(FakeAgent(), events)

    bridge.on_sink_event({"type": "tool_start", "tool": "web_search",
                          "args": {"query": "x" * 50}})
    bridge.on_sink_event({"type": "tool_end", "tool": "web_search",
                          "ok": True, "duration_ms": 1500,
                          "result": "17 results found"})
    bridge.on_sink_event({"type": "gate_required", "tool": "run_command",
                          "reason": "shell access",
                          "args_preview": '{"command": "rm -rf ./x [U+202E]"}',
                          "args_preview_neutralized": 1,
                          "command_categories": ["destructive_removal"]})
    bridge.on_sink_event({"type": "gate_decision", "decision": "allow_once"})
    bridge.on_sink_event({"type": "llm_start"})                 # enrichment only
    bridge.on_sink_event({"type": "no_such_event", "x": object()})  # never raises

    assert ("tool_start", ("web_search", "query=" + "x" * 24)) in events.calls
    assert ("tool_end", ("web_search", True, "1.5s", "17 results found")) in events.calls
    # The modal must show WHAT is being approved: the bridge used to drop the
    # arguments and hand the screen a tool name only.
    _gate = [c for c in events.calls if c[0] == "gate_required"][0][1]
    assert _gate[0] == "run_command" and _gate[1] == "shell access"
    assert "rm -rf ./x" in _gate[2], "the arguments no longer reach the gate screen"
    assert "hidden char" in _gate[3] and "destructive_removal" in _gate[3]
    assert ("gate_decision", ("allow_once",)) in events.calls
    assert bridge._tools_ran is True


def test_round_start_reaches_the_app(quiet_run_module):
    """A new generation of the turn (`round_start`) reaches the app, so its reasoning and text
    open a bubble of their own. The first round needs none: the turn's bubble is still to come.
    MUTATION: drop the round_start branch from `on_sink_event` - red."""
    events = Recorder()
    bridge = _make_bridge(FakeAgent(), events)
    bridge.on_sink_event({"type": "round_start", "round": 1})
    bridge.on_sink_event({"type": "round_start", "round": 2})
    bridge.on_sink_event({"type": "round_start", "round": "x"})   # never raises
    assert [c for c in events.calls if c[0] == "agent_round"] == [("agent_round", (2,))]


def _port_event(event_type, data):
    from vaf.core import agent_events
    return agent_events.AgentEvent(event_type, data, None, None, None, None, None, None, False)


def test_console_sink_events_become_event_notes(quiet_run_module):
    """A narration line of the event port (`new_log`) becomes an event note with its source,
    message and level; any other event type is not the note's, and a broken one never
    raises. MUTATION: drop the type check in `on_console_event` - red."""
    events = Recorder()
    bridge = _make_bridge(FakeAgent(), events)
    bridge.on_console_event(_port_event("new_log", {"entry": {
        "timestamp": "2026-01-01T00:00:00", "message": "3 tools selected", "level": "warning",
        "source": "Router"}}))
    bridge.on_console_event(_port_event("tool_update", {"entry": {
        "message": "not narration", "source": "Tool", "level": "info"}}))
    bridge.on_console_event(_port_event("new_log", {"entry": "broken"}))
    bridge.on_console_event(None)
    notes = [c for c in events.calls if c[0] == "event_note"]
    assert notes == [("event_note", ("Router", "3 tools selected", "warning"))]


def test_the_coders_lines_become_coder_notes(quiet_run_module):
    """Under the app the coder's panel does not draw: its lines and its finished files are
    `Coder` notes, and its other events are none. MUTATION: ignore `coder_output` in
    `on_console_event` - red."""
    events = Recorder()
    bridge = _make_bridge(FakeAgent(), events)
    for data in ({"kind": "start", "runId": "r1", "task": "t"},
                 {"kind": "line", "runId": "r1", "line": "  wrote three files  "},
                 {"kind": "partial", "runId": "r1", "text": "typing"},
                 {"kind": "line", "runId": "r1", "line": "   "},
                 {"kind": "file_status", "runId": "r1", "name": "a.py", "status": "done",
                  "size": 1234},
                 {"kind": "file_status", "runId": "r1", "name": "b.py", "status": "error"},
                 {"kind": "end", "runId": "r1"}):
        bridge.on_console_event(_port_event("coder_output", data))
    bridge.on_console_event(_port_event("coder_output", None))
    notes = [c for c in events.calls if c[0] == "event_note"]
    assert notes == [("event_note", ("Coder", "wrote three files", "dim")),
                     ("event_note", ("Coder", "Written: a.py (1,234 bytes)", "dim"))]


def test_the_app_listens_on_the_port_and_leaves_it(monkeypatch):
    """`run_tui` adds the bridge's narration listener to the event port before the app runs
    and removes it on the way out, with app mode around the run. MUTATION: drop the
    `remove_event_listener` in the `finally` - red."""
    import vaf.cli.tui_app.app as app_mod
    import vaf.cli.tui_app.agent_bridge as bridge_mod
    from vaf.cli.tui import UI
    from vaf.core import agent_events

    monkeypatch.setattr(agent_events, "_listeners", ())
    seen = {}

    class _Bridge:
        farewell = ""

        def on_console_event(self, event):
            pass

        def shutdown(self):
            pass

    bridge = _Bridge()

    class _App:
        def __init__(self, *a, **k):
            self._suggester = SimpleNamespace(flush=lambda: None)

        def run(self):
            seen["listening"] = bridge.on_console_event in agent_events._listeners
            seen["app_mode"] = UI.app_mode_active()

    monkeypatch.setattr(bridge_mod, "boot_bridge", lambda *a, **k: bridge)
    monkeypatch.setattr(app_mod, "VafApp", _App)
    monkeypatch.setattr(app_mod.TuiEvents, "bind", lambda self, app: None)
    app_mod.run_tui()
    assert seen == {"listening": True, "app_mode": True}
    assert bridge.on_console_event not in agent_events._listeners
    assert UI.app_mode_active() is False


# ── the gate responder ──────────────────────────────────────────────────────────────

@pytest.fixture()
def gate_store():
    """The framework's store of open questions, empty for the agent's chat, with every
    answer it accepts recorded as (session, decision, gate id)."""
    from vaf.core import confirmation_store
    answered = []

    def _heard(notice):
        if notice.type == "gate_decision":
            answered.append((notice.session_id, notice.payload["decision"], notice.gate_id))

    confirmation_store._pending.pop("sess-tui-test", None)
    confirmation_store.add_confirmation_listener(_heard)
    yield SimpleNamespace(store=confirmation_store, answered=answered)
    confirmation_store.remove_confirmation_listener(_heard)
    confirmation_store._pending.pop("sess-tui-test", None)


def _show(bridge, gate_id):
    bridge.on_sink_event({"type": "gate_required", "gate_id": gate_id, "tool": "host_bash",
                          "reason": "runs on the host"})


def test_gate_answer_resolves_through_the_web_contract_with_retry(quiet_run_module, gate_store,
                                                                  monkeypatch):
    """The screen shows the question (the sink event) a moment BEFORE the engine opens it on
    the store: the answer retries until it lands, and it answers THAT question by its id.
    MUTATION: answer with no gate id - red (nothing is answered)."""
    from timing import wait_until
    attempts = []
    real_answer = gate_store.store.answer_confirmation
    monkeypatch.setattr(gate_store.store, "answer_confirmation",
                        lambda *a, **k: attempts.append(k.get("gate_id")) or real_answer(*a, **k))
    events = Recorder()
    bridge = AgentBridge(FakeAgent(), FakeSession(), None, events)
    _show(bridge, "g-screen")
    bridge.answer_gate("always")
    assert wait_until(lambda: len(attempts) >= 2)      # retried before the question opened
    gate_store.store.open_gate("sess-tui-test", {"type": "gate_required", "gate_id": "g-screen",
                                                 "tool": "host_bash"})
    assert _wait_for(lambda: gate_store.answered)
    assert gate_store.answered == [("sess-tui-test", "allow_always", "g-screen")]


def test_a_stale_screen_answers_nothing(quiet_run_module, gate_store):
    """A word typed on a screen whose question is no longer open (Stop, another surface
    answered) must not answer the question asked next. MUTATION: answer whatever is open
    (no id) - red."""
    events = Recorder()
    bridge = AgentBridge(FakeAgent(), FakeSession(), None, events)
    _show(bridge, "g-old")
    gate_store.store.open_gate("sess-tui-test", {"type": "gate_required", "gate_id": "g-new",
                                                 "tool": "host_bash"})
    bridge.answer_gate("always")
    from timing import settle
    settle(2.3)                            # the whole retry window: an absence
    assert gate_store.answered == []
    assert gate_store.store.pending_confirmation("sess-tui-test")["gate_id"] == "g-new"


def test_shutdown_cancels_an_open_question(quiet_run_module, gate_store):
    """Quitting while the agent waits on a question answers it "cancel", so the lane is not
    held for the whole wait. MUTATION: drop the cancel from shutdown() - red."""
    events = Recorder()
    bridge = AgentBridge(FakeAgent(), FakeSession(), None, events)
    gate_store.store.open_gate("sess-tui-test", {"type": "gate_required", "gate_id": "g-quit",
                                                 "tool": "host_bash"})
    bridge.shutdown()
    assert gate_store.answered == [("sess-tui-test", "cancel", "g-quit")]


def test_gate_words_map_to_the_engine_decisions(quiet_run_module):
    assert AgentBridge.DECISIONS == {"once": "allow_once",
                                     "chat": "allow_chat",
                                     "always": "allow_always",
                                     "cancel": "cancel"}
    # Every word the bridge can send is an answer the engine accepts.
    from typing import get_args

    from vaf.core.trust import Decision
    assert set(AgentBridge.DECISIONS.values()) <= set(get_args(Decision))
    assert AgentBridge.DECISIONS.get("garbage", "cancel") == "cancel"


# ── chrome data ─────────────────────────────────────────────────────────────────────

def test_tasks_snapshot_builds_the_three_marker_kinds(quiet_run_module, monkeypatch):
    from datetime import datetime, timedelta
    import vaf.core.subagent_ipc as ipc_mod

    t0 = (datetime.now() - timedelta(seconds=90)).isoformat()
    # The stand-ins carry the progress fields because the real record always does.
    # Leaving them off is not a lenient fixture, it is a different shape: the reader
    # builds its rows inside one broad except, so a single missing attribute does not
    # drop one row - it empties the whole task line, silently.
    fake_ipc = SimpleNamespace(
        get_active_tasks_for_current_session=lambda: [
            SimpleNamespace(task_id="aaaabbbbcccc", agent_type="librarian_agent",
                            created_at=t0, progress_done=None, progress_total=None),
            SimpleNamespace(task_id="ddddeeeeffff", agent_type="workflow:deep_research",
                            created_at=t0, progress_done=2, progress_total=5),
        ],
        get_paused_workflows_for_session=lambda sid: [
            SimpleNamespace(waiting_for_task_id="11112222333344",
                            workflow_name="deep_research", created_at=t0),
        ],
    )
    monkeypatch.setattr(ipc_mod, "get_ipc", lambda: fake_ipc)
    monkeypatch.setattr(ipc_mod, "get_current_session_id", lambda: "sess-tui-test")

    bridge = _make_bridge(FakeAgent(), Recorder())
    rows = bridge.tasks_snapshot()

    # An agent that reports no counts renders an empty column, never "0/0" or "0%".
    assert ("[>]", "librarian_agent", "aaaabbbb", "1m 30s", "") in rows
    assert ("[>>]", "deep_research", "ddddeeee", "1m 30s", "2/5") in rows
    assert ("[||]", "deep_research", "11112222", "1m 30s", "") in rows


def test_quitting_mid_turn_never_blocks_process_exit():
    """The freeze this pins: a ThreadPoolExecutor lane is joined by an atexit
    hook, so quitting during a blocked turn (a gate wait, a slow request)
    froze the closed terminal until the turn finished - up to 300 s. With the
    daemon lane, the interpreter must exit promptly even while a turn sleeps.
    Runs as a subprocess because the defect IS interpreter-exit behavior."""
    import subprocess
    import sys
    import time as _time

    probe = r'''
import sys, time
from types import SimpleNamespace
import vaf.cli.cmd.run as rm
import vaf.core.session as sm
import vaf.core.speech as sp

class W:
    def resolve_gate(self, sid, d): return True
    def __getattr__(self, n): return lambda *a, **k: None
rm.get_web_interface = lambda: W()
rm._check_subagent_results = lambda t, a: []
sm.SessionManager = type("M", (), {"__init__": lambda s, *a, **k: None,
                                   "save": lambda s, x, **k: None,
                                   "list": lambda s, **k: []})
sp.get_speech_manager = lambda: SimpleNamespace(stop=lambda: None)

from vaf.cli.tui_app.agent_bridge import AgentBridge
class A:
    LANGUAGE_NAMES_NATIVE = {}
    history = []
    current_session_id = "s"
    def _detect_user_language(self, t): return "en"
    def chat_step(self, *a, **k): time.sleep(60); return ""
    def get_token_usage(self): return 0, 1
    def set_event_sink(self, s): pass
    def shutdown(self): pass
names = ("turn_started","agent_message_start","agent_chunk","agent_think",
         "agent_message_done","turn_finished","event_note","system_note",
         "renderable","tool_start","tool_end","gate_required","gate_decision",
         "presence","context")
ev = SimpleNamespace(**{n: (lambda *a, **k: None) for n in names})
sess = SimpleNamespace(id="s", messages=[], add_message=lambda *a, **k: None)
mgr = SimpleNamespace(save=lambda s, **k: None)
b = AgentBridge(A(), sess, mgr, ev)
b.submit_turn("x")
time.sleep(0.7)                 # the turn is now blocked inside chat_step
b.shutdown()
print("MAIN-DONE", flush=True)
'''
    start = _time.monotonic()
    result = subprocess.run([sys.executable, "-c", probe],
                            capture_output=True, text=True, timeout=30)
    elapsed = _time.monotonic() - start
    assert result.returncode == 0, result.stderr
    assert "MAIN-DONE" in result.stdout
    assert elapsed < 25, f"interpreter exit took {elapsed:.1f}s - the lane blocked it"


def test_shutdown_saves_the_session_and_detaches_the_sink(quiet_run_module):
    events = Recorder()
    agent = FakeAgent()
    saved = []
    mgr = SimpleNamespace(save=lambda s, **k: saved.append(s.id),
                          list=lambda **k: [])
    bridge = AgentBridge(agent, FakeSession(), mgr, events)
    bridge.shutdown()

    assert saved == ["sess-tui-test"]
    assert agent.sink is None


# ── sessions (round 7) ──────────────────────────────────────────────────────────────

def test_loading_a_session_uses_the_complete_swap(quiet_run_module):
    """`load_session_context` replays tool_calls and images; the classic lane's
    hand-rolled loop drops both, and copying it was explicitly refused."""
    events = Recorder()
    agent = FakeAgent()
    swapped = []
    agent.load_session_context = lambda sid, **kw: swapped.append(sid)

    target = FakeSession()
    target.id = "target-session"
    target.messages = [("user", "a"), ("assistant", "b")]
    mgr = SimpleNamespace(load=lambda sid: target, list=lambda **k: [])

    bridge = AgentBridge(agent, FakeSession(), mgr, events)
    bridge.load_session("target-session")
    assert _wait_for(lambda: swapped == ["target-session"])
    assert bridge.session is target
    bridge.shutdown()


def test_a_missing_session_reports_instead_of_dying(quiet_run_module):
    events = Recorder()
    mgr = SimpleNamespace(load=_raise_not_found, list=lambda **k: [])
    bridge = AgentBridge(FakeAgent(), FakeSession(), mgr, events)

    bridge.load_session("no-such-session")
    assert _wait_for(lambda: any(
        n == "event_note" and a[0] == "Session" for n, a in events.calls))
    assert bridge.session.id == "sess-tui-test", "the live session was replaced"
    bridge.shutdown()


def _raise_not_found(session_id):
    raise FileNotFoundError(session_id)


def test_the_farewell_survives_quitting_mid_turn(quiet_run_module):
    """The finalizer may run on a daemon thread when a turn is in flight, so
    the text has to be composed before it - or the user quits with no id."""
    import threading

    events = Recorder()
    release = threading.Event()
    agent = FakeAgent(lambda cb: release.wait(timeout=5))
    session = FakeSession()
    session.messages = [("user", "hi")]
    mgr = SimpleNamespace(save=lambda s, **k: "/tmp/session.json", list=lambda **k: [])

    bridge = AgentBridge(agent, session, mgr, events)
    bridge.submit_turn("blocking")
    assert _wait_for(lambda: bridge.busy)

    bridge.shutdown()
    assert "sess-tui-test" in bridge.farewell
    assert "vaf run --session" in bridge.farewell
    release.set()


def test_an_empty_session_says_nothing_on_the_way_out(quiet_run_module):
    """Nothing was said, nothing to come back to - the classic lane printed
    "No messages to save." and stopped there."""
    events = Recorder()
    mgr = SimpleNamespace(save=lambda s, **k: "/tmp/x.json", list=lambda **k: [])
    bridge = AgentBridge(FakeAgent(), FakeSession(), mgr, events)
    bridge.shutdown()
    assert bridge.farewell == ""


# ── abandoned sessions (round 9) ────────────────────────────────────────────────────

def test_a_session_nobody_wrote_in_is_discarded_on_exit(quiet_run_module):
    """Starting `vaf run` and closing it again used to leave a husk in the
    session list - one more empty row every time, forever."""
    events = Recorder()
    deleted, saved = [], []
    mgr = SimpleNamespace(delete=lambda sid: deleted.append(sid),
                          save=lambda s, **k: saved.append(s.id) or "/tmp/x.json",
                          list=lambda **k: [])

    session = FakeSession()          # no messages at all
    bridge = AgentBridge(FakeAgent(), session, mgr, events)
    bridge.shutdown()

    assert deleted == ["sess-tui-test"]
    assert saved == [], "an abandoned session was written to disk"
    assert bridge.farewell == "", "nothing to come back to, so nothing to say"


def test_a_session_with_a_real_message_is_kept(quiet_run_module):
    events = Recorder()
    deleted, saved = [], []
    mgr = SimpleNamespace(delete=lambda sid: deleted.append(sid),
                          save=lambda s, **k: saved.append(s.id) or "/tmp/x.json",
                          list=lambda **k: [])

    session = FakeSession()
    session.messages = [SimpleNamespace(role="user", content="hello")]
    bridge = AgentBridge(FakeAgent(), session, mgr, events)
    bridge.shutdown()

    assert saved == ["sess-tui-test"]
    assert deleted == [], "a real conversation was thrown away"


def test_only_a_user_message_counts_as_touched(quiet_run_module):
    """The framework's definition, not a copy of it. This lane carried its own
    for a while and the two drifted exactly as predicted - see
    tests/test_session_untouched.py for what the shared one now decides."""
    from vaf.core.session import is_untouched

    only_system = SimpleNamespace(id="x", messages=[
        SimpleNamespace(role="system", content="you are ...")])
    assert is_untouched(only_system) is True

    with_user = SimpleNamespace(id="x", messages=[
        SimpleNamespace(role="system", content="..."),
        SimpleNamespace(role="user", content="hi")])
    assert is_untouched(with_user) is False


def test_switching_away_from_an_empty_session_discards_it(quiet_run_module):
    events = Recorder()
    deleted = []
    target = FakeSession()
    target.id = "target-session"
    target.messages = [SimpleNamespace(role="user", content="older talk")]
    mgr = SimpleNamespace(load=lambda sid: target,
                          delete=lambda sid: deleted.append(sid),
                          list=lambda **k: [])

    agent = FakeAgent()
    agent.load_session_context = lambda sid, **kw: None
    bridge = AgentBridge(agent, FakeSession(), mgr, events)

    bridge.load_session("target-session")
    assert _wait_for(lambda: bridge.session is target)
    assert deleted == ["sess-tui-test"], "the abandoned session was left behind"
    bridge.shutdown()


def test_switching_away_from_a_used_session_keeps_it(quiet_run_module):
    events = Recorder()
    deleted = []
    target = FakeSession()
    target.id = "target-session"
    mgr = SimpleNamespace(load=lambda sid: target,
                          delete=lambda sid: deleted.append(sid),
                          save=lambda s, **k: "/tmp/x.json", list=lambda **k: [])

    current = FakeSession()
    current.messages = [SimpleNamespace(role="user", content="real work")]
    agent = FakeAgent()
    agent.load_session_context = lambda sid, **kw: None
    bridge = AgentBridge(agent, current, mgr, events)

    bridge.load_session("target-session")
    assert _wait_for(lambda: bridge.session is target)
    assert deleted == [], "a session with real content was deleted on switch"
    bridge.shutdown()


_RUN_PY = Path(__file__).resolve().parent.parent / "vaf" / "cli" / "cmd" / "run.py"

def test_a_windows_absolute_path_is_recognised_as_one_reference():
    """The drive colon used to end the match: "@C:\\Users\\me\\note.txt" captured only
    "C", so on Windows an @-reference to an absolute path silently attached nothing and
    left the rest of the path in the prompt. Pinned here rather than in the tmp_path test
    above, because tmp_path has no drive letter on Linux and the bug is invisible there.

    The same regex exists twice more in the classic lane (vaf/cli/cmd/run.py); the guard
    below keeps the three copies from drifting apart again."""
    import re

    from vaf.cli.tui_app.agent_bridge import _ATTACH_RE

    assert _ATTACH_RE.search(r"@C:\Users\me\note.txt").group(1) == r"C:\Users\me\note.txt"
    # POSIX shapes are untouched...
    assert _ATTACH_RE.search("@./docs/README.md").group(1) == "./docs/README.md"
    assert _ATTACH_RE.search("@/home/user/note.txt").group(1) == "/home/user/note.txt"
    # ...and a colon that is NOT a drive letter must not widen the match.
    assert _ATTACH_RE.search("ping @alice:bob").group(1) == "alice"

    classic = re.findall(r"re\.sub\(r'(@[^']+)'", Path(_RUN_PY).read_text(encoding="utf-8"))
    assert classic, "the classic lane's @-inliner moved - re-anchor this guard"
    assert set(classic) == {_ATTACH_RE.pattern}, (
        f"the @-file regex drifted between the lanes: {set(classic)} vs {_ATTACH_RE.pattern}"
    )
