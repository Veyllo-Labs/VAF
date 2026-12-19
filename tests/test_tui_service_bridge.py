# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The full-screen app attached to the running service (vaf/cli/tui_app/service_bridge.py).

The bridge owns no agent: the boot runs the door, mints the terminal's token, opens the
service's `/ws` and the chosen chat, and nothing else of the in-process boot. Frames become
the app's `TuiEvents` calls; a round's growing text is fed by what it adds, split on the
reasoning marks, never taking back what was shown. `attach_harness.FakeService` plays the
service where the frames are the point; one test runs the real server on a free loopback
port with the real client and the real web listener. Each test names the mutation it catches.
"""
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from attach_harness import FakeService, Recorder

ROOT = Path(__file__).resolve().parents[1]
CHAT = "web_chat-attached-0001"


def _until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


@pytest.fixture
def boot(monkeypatch):
    """`boot_service_bridge` with the door open, a token that records its end and a
    `FakeService` behind the socket."""
    import vaf.cli.gate as gate
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.harness import ws_client

    state = SimpleNamespace(ended=0, minted=0, door=0, service=FakeService(
        {CHAT: [{"role": "user", "content": "first question", "timestamp": "2026-12-01T09:15:00"},
                {"role": "assistant", "content": "first answer", "timestamp": "2026-12-01T09:16:00"},
                {"role": "tool", "content": "tool output"}]}))

    def _door(*a, **k):
        state.door += 1
        return True
    monkeypatch.setattr(gate, "require_admin_password", _door)

    def _end():
        state.ended += 1

    def _mint():
        state.minted += 1
        return "tok", _end
    monkeypatch.setattr(sb, "mint_token", _mint)
    monkeypatch.setattr(ws_client.ServiceSocket, "connect",
                        classmethod(lambda cls, token, **k: state.service))
    bridges = []

    def run(session_id=None, events=None):
        events = events or Recorder()
        bridge = sb.boot_service_bridge(events, "vaf", session_id)
        bridges.append(bridge)
        return bridge, events
    state.run = run
    yield state
    for bridge in bridges:
        bridge.shutdown()


# ── the boot ────────────────────────────────────────────────────────────────────────

def test_agent_command_refused_before_mint(monkeypatch):
    """A command VAF started for the agent is refused at the door, before any token or socket.
    MUTATION: mint before the door - red."""
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.core.processes import AGENT_COMMAND_ENV
    from vaf.harness import ws_client
    seen = []
    monkeypatch.setenv(AGENT_COMMAND_ENV, "1")
    monkeypatch.setattr(sb, "mint_token", lambda: seen.append("mint") or ("t", lambda: None))
    monkeypatch.setattr(ws_client.ServiceSocket, "connect",
                        classmethod(lambda cls, *a, **k: seen.append("connect")))
    with pytest.raises(SystemExit) as caught:
        sb.boot_service_bridge(Recorder(), "vaf", None)
    assert caught.value.code == 1 and seen == []


def test_attach_boot_builds_no_agent_and_starts_nothing(boot, monkeypatch):
    """No agent, no stack, no queue sweep, no wake runner, no session declaration, no
    heartbeat, no listening socket. MUTATION: call any one of them in the boot - red."""
    import psutil

    import vaf.cli.cmd.run as run_mod
    import vaf.core.service_stack as stack_mod
    import vaf.core.subagent_ipc as ipc_mod
    import vaf.core.task_queue as tq_mod
    from vaf import CoreAgent
    called = []

    def _spy(name):
        return lambda *a, **k: called.append(name)
    monkeypatch.setattr(CoreAgent, "__init__", lambda self, *a, **k: called.append("agent"))
    monkeypatch.setattr(stack_mod, "start_service_stack_in_background", _spy("stack"))
    monkeypatch.setattr(ipc_mod, "cleanup_other_sessions", _spy("cleanup"))
    # The facade resolves this name from the module on every access: patching the facade
    # itself would leave the real function pinned on it after the undo.
    monkeypatch.setattr(ipc_mod, "set_current_session_id", _spy("set_sid"))
    monkeypatch.setattr(tq_mod, "declare_wake_runner", _spy("wake_runner"))
    monkeypatch.setattr(run_mod, "_heartbeat_loop", _spy("heartbeat"))
    me = psutil.Process()
    listening = {c.laddr for c in me.net_connections("inet") if c.status == psutil.CONN_LISTEN}
    threads_before = set(threading.enumerate())
    bridge, events = boot.run()
    bridge.request_transcript_replay()          # what the app's mount does: the reader starts
    assert called == []
    assert bridge.agent is None and bridge.attached is True
    started = {t.name for t in set(threading.enumerate()) - threads_before}
    assert started <= {"vaf-attach-reader"}, started
    assert {c.laddr for c in me.net_connections("inet")
            if c.status == psutil.CONN_LISTEN} == listening
    assert boot.door == 1 and boot.minted == 1


def test_session_option_replays_and_ignores_autoload(boot):
    """The chosen chat is the one on screen, never the one the service opened at connect.
    MUTATION: accept the `autoLoad` frame as the chat - red."""
    bridge, events = boot.run(CHAT)
    assert bridge.session.id == CHAT
    assert boot.service.sent_types() == ["load_session"]
    bridge.request_transcript_replay()
    replay = events.of("transcript_replay")
    assert replay == [([("user", "first question", "09:15"),
                        ("assistant", "first answer", "09:16")], False)]
    # A frame of the auto-loaded chat reaches nothing.
    boot.service.push({"type": "agent_message_update", "sessionId": "web_chat-auto-0009",
                       "role": "assistant", "content": "not yours", "round": 1})
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "thinking"})
    assert _until(lambda: ("thinking", "") in events.of("presence"))
    assert events.of("agent_chunk") == []


def test_access_denied_exits_before_screen(boot):
    """A chat the account may not open ends the boot (exit 1) and the token. MUTATION:
    continue on `access_denied` - red."""
    boot.service.denied.add(CHAT)
    with pytest.raises(SystemExit) as caught:
        boot.run(CHAT)
    assert caught.value.code == 1 and boot.ended == 1
    assert boot.service.closed.is_set()


@pytest.mark.parametrize("autoload_messages", [None, []])
def test_new_chat_is_the_chat_frames_name(boot, autoload_messages):
    """Without --session the service creates a chat; the turn names it. For an account with
    no chat the service's auto-load is itself a new, empty chat, and only `autoLoad` tells the
    two apart. MUTATION: accept the `autoLoad` frame; send `chat` for the auto-loaded chat -
    red."""
    boot.service = FakeService(autoload_messages=autoload_messages)
    bridge, events = boot.run(None)
    assert bridge.session.id == boot.service.new_id
    bridge.submit_turn("hello there")
    chat = [f for f in boot.service.sent if f["type"] == "chat"]
    assert chat == [{"type": "chat", "content": "hello there", "sessionId": boot.service.new_id}]
    assert bridge.busy and events.of("turn_started") == [("hello there",)]


def test_at_file_inlines_like_the_in_process_lane(boot, tmp_path):
    note = tmp_path / "note.txt"
    note.write_text("the file's words", encoding="utf-8")
    bridge, _events = boot.run(None)
    bridge.submit_turn(f"read @{note}")
    sent = [f for f in boot.service.sent if f["type"] == "chat"][0]["content"]
    assert "the file's words" in sent and sent.startswith("read ")
    assert bridge.history[-1][1] == f"read @{note}"


# ── a turn ──────────────────────────────────────────────────────────────────────────

def _frames(sid, *specs):
    out = []
    for kind, fields in specs:
        out.append(dict(fields, type=kind, sessionId=sid))
    return out


def _start(bridge):
    bridge.start()
    return bridge


def test_a_streamed_turn_with_rounds_reasoning_and_a_tool(boot):
    """MUTATION: feed the whole content per frame instead of the suffix; ignore `round`; route
    the `<think>` text to the reply - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("go")
    for frame in _frames(CHAT,
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "<think>plan"}),
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "<think>plan it</th"}),
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "<think>plan it</think>Hel"}),
                         ("tool_update", {"subType": "start", "name": "web_search",
                                          "toolId": "c1", "data": json.dumps({"query": "vaf"}),
                                          "timestamp": "2026-12-01T10:00:00"}),
                         ("tool_update", {"subType": "end", "name": "web_search", "toolId": "c1",
                                          "data": "3 results",
                                          "timestamp": "2026-12-01T10:00:01.500000"}),
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "<think>plan it</think>Hello"}),
                         ("agent_message_update", {"role": "assistant", "round": 2,
                                                   "content": "Done."}),
                         ("message_complete", {"content": "Hello\n\nDone."})):
        boot.service.push(frame)
    assert _until(lambda: "turn_finished" in events.names())
    shown = [c for c in events.calls if c[0] in (
        "agent_message_start", "agent_think", "agent_chunk", "agent_round", "tool_start",
        "tool_end", "agent_message_done", "turn_finished")]
    assert shown == [
        ("agent_message_start",), ("agent_think", "plan"), ("agent_think", " it"),
        ("agent_chunk", "Hel"), ("tool_start", "web_search", "query=vaf"),
        ("tool_end", "web_search", True, "1.5s", "3 results"), ("agent_chunk", "lo"),
        ("agent_round", 2), ("agent_chunk", "Done."), ("agent_message_done",),
        ("turn_finished", True)]
    assert not bridge.busy


def test_nothing_shown_is_taken_back_and_a_retraction_starts_below(boot):
    """A shorter or different text feeds nothing; `clear_last_assistant` starts the round
    over in a bubble below, without removing anything. MUTATION: feed a non-extending frame;
    ignore the retraction (the retry's text would never show) - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for frame in _frames(CHAT,
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "First try"}),
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "First"}),
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "Other text"}),
                         ("clear_last_assistant", {"round": 1}),
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "Second try"}),
                         ("message_complete", {"content": "Second try"})):
        boot.service.push(frame)
    assert _until(lambda: "turn_finished" in events.names())
    assert events.of("agent_chunk") == [("First try",), ("Second try",)]
    assert ("agent_round", 1) in events.calls
    assert not [n for n in events.names() if "clear" in n or "remove" in n]


def test_a_turn_with_nothing_streamed_shows_its_final_text(boot):
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.push({"type": "message_complete", "sessionId": CHAT,
                       "content": "<think>r</think>Started a sub-agent."})
    assert _until(lambda: "turn_finished" in events.names())
    assert events.of("agent_chunk") == [("Started a sub-agent.",)]
    assert events.of("agent_think") == [("r",)]


def test_a_standalone_message_and_a_wake_card(boot):
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.push({"type": "agent_message_append", "sessionId": CHAT, "role": "user",
                       "kind": "timer", "content": "Timer: stretch"})
    boot.service.push({"type": "agent_message_append", "sessionId": CHAT,
                       "role": "assistant", "kind": "automation", "content": "Report ready."})
    assert _until(lambda: "agent_message_done" in events.names())
    assert events.of("wake_message") == [("Timer: stretch", "timer")]
    assert events.of("agent_chunk") == [("Report ready.",)]


def test_narration_and_the_context_gauge(boot):
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.push({"type": "new_log", "sessionId": CHAT,
                       "entry": {"source": "Router", "message": "web tools", "level": "info"}})
    boot.service.push({"type": "new_log", "sessionId": "web_chat-other-0003",
                       "entry": {"source": "Router", "message": "not mine", "level": "info"}})
    boot.service.push({"type": "context_status", "sessionId": CHAT,
                       "stats": {"tokens": 1200, "max_tokens": 32768}})
    assert _until(lambda: events.of("context"))
    assert events.of("event_note") == [("Router", "web tools", "info")]
    assert events.of("context") == [(1200, 32768)]


# ── the gate ────────────────────────────────────────────────────────────────────────

def test_gate_round_trip(boot):
    """The question's choices as in-process (the same branch), the answer with ITS id, the
    decision closes the screen, an expired question says so. MUTATION: send the answer
    without `gate_id`; ignore `offer_standing` - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.push({"type": "gate_required", "sessionId": CHAT, "gate_id": "g-7",
                       "tool": "host_bash", "reason": "runs on the host",
                       "args_preview": "ls", "offer_standing": False,
                       "always_trusts_folder": False, "args_preview_redacted": 1})
    assert _until(lambda: events.of("gate_required"))
    i = [c[0] for c in events.calls].index("gate_required")
    assert events.calls[i] == ("gate_required", "host_bash", "runs on the host", "ls",
                               "1 secret(s) redacted")
    assert events.kwargs[i] == {"offer_standing": False, "trusts_folder": False}
    bridge.answer_gate("once")
    assert boot.service.sent[-1] == {"type": "gate_response", "decision": "allow_once",
                                     "gate_id": "g-7", "sessionId": CHAT}
    boot.service.push({"type": "gate_decision", "sessionId": CHAT, "gate_id": "g-7",
                       "decision": "allow_once"})
    boot.service.push({"type": "gate_expired", "sessionId": CHAT, "gate_id": "g-old"})
    assert _until(lambda: events.of("system_note"))
    assert events.of("gate_decision") == [("allow_once",)]
    from vaf.cli.tui_app.service_bridge import GATE_GONE_NOTE
    assert (GATE_GONE_NOTE,) in events.of("system_note")


# ── the sessions panel ──────────────────────────────────────────────────────────────

def test_sessions_panel_over_socket(boot):
    """List, load, new, rename, delete; the chat on screen is refused for delete. MUTATION:
    send `delete_session` for the open chat - red."""
    other = "web_chat-other-0002"
    boot.service.chats[other] = [{"role": "user", "content": "older"}]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.request_session_list()
    assert _until(lambda: events.of("session_list"))
    rows = events.of("session_list")[-1][0]
    assert {r["id"] for r in rows} == {CHAT, other}
    assert all({"id", "name", "message_count", "updated_at", "kind"} <= set(r) for r in rows)

    bridge.load_session(other)
    # The replay is the switch's last effect: waited for itself, not for an earlier one.
    assert _until(lambda: ([("user", "older", "")], True) in events.of("transcript_replay"))
    assert bridge.session.id == other

    bridge.new_session()
    assert _until(lambda: bridge.session.id == boot.service.new_id
                  and bridge.send_refusal() == "")

    bridge.rename_session(other, "  Trip   plans ")
    assert {"type": "rename_session", "id": other, "newName": "Trip plans"} in boot.service.sent
    assert _until(lambda: ("session renamed to Trip plans",) in events.of("system_note"))

    sent_before = len(boot.service.sent)
    bridge.delete_session(boot.service.new_id)
    assert len(boot.service.sent) == sent_before
    assert ("Session", "cannot delete the session you are in - switch to another one first",
            "warning") in events.of("event_note")
    bridge.delete_session(other)
    assert boot.service.sent[-1] == {"type": "delete_session", "id": other, "confirmed": True}
    boot.service.push({"type": "session_delete_result", "id": other, "deleted": True,
                       "needsConfirm": False})
    assert _until(lambda: (f"session {other[:12]} deleted",) in events.of("system_note"))


def test_an_untouched_chat_it_created_is_left_to_the_service_to_remove(boot):
    """Leaving (or quitting) a chat this terminal created and nobody wrote in asks the
    service to remove it, without `confirmed`: the service removes only an untouched one."""
    bridge, events = boot.run(None)
    _start(bridge)
    made = bridge.session.id
    bridge.load_session(CHAT)
    assert _until(lambda: {"type": "delete_session", "id": made} in boot.service.sent)
    assert bridge.session.id == CHAT


# ── what has no wire equivalent yet ────────────────────────────────────────────────

_IMPLEMENTED = {
    "agent", "answer_gate", "begin_stopping", "busy", "cancel_listen", "delete_session",
    "describe_session", "drain_tick", "farewell", "history", "load_session", "new_session",
    "on_console_event", "queue_tick", "refresh_context", "rename_session",
    "request_session_list", "request_transcript_replay", "session", "shutdown",
    "submit_turn", "tasks_snapshot", "unavailable",
}
_UNPORTED = {
    "apply_provider_change": ("openai", "gpt"), "apply_engine": ("vllm",),
    "apply_local_model": ("model.gguf",), "engine_state": (), "list_local_models": (),
    "clear_conversation": (), "undo_last_change": (), "restore_context": (),
    "show_context": (), "export_session": ("out.md",), "repair_stack": (),
    "listen_voice": (), "stop_speech": (),
}


def _members_the_app_calls():
    """The same measure as the split: every `bridge.<member>` the app and its screens use."""
    found = set()
    for name in ("app.py", "screens.py"):
        text = (ROOT / "vaf" / "cli" / "tui_app" / name).read_text(encoding="utf-8")
        found |= set(re.findall(r"(?<![A-Za-z0-9])_bridge\.([a-zA-Z_]+)", text))
        found |= set(re.findall(r"\bbridge\.([a-zA-Z_]+)", text))
    return found


def test_every_member_the_app_calls_is_classified():
    """A member the app starts to call must be decided here: implemented over the wire or
    answering the note."""
    unknown = _members_the_app_calls() - _IMPLEMENTED - set(_UNPORTED) - {"on_sink_event"}
    assert unknown == set(), f"classify these bridge members: {sorted(unknown)}"


# The queries whose callers render the answer and catch `AttachedUnavailable` (the Settings
# engine menu, the local model menu); every other member is called with no handler around it
# and must return normally.
_RAISES = {"engine_state", "list_local_models"}


@pytest.mark.parametrize("member", sorted(_UNPORTED))
def test_unported_members_answer_the_note(boot, member):
    """MUTATION: let one member raise, or do nothing silently - red."""
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE, AttachedUnavailable
    bridge, events = boot.run(CHAT)
    sent_before = list(boot.service.sent)
    if member in _RAISES:
        with pytest.raises(AttachedUnavailable) as caught:
            getattr(bridge, member)(*_UNPORTED[member])
        assert str(caught.value) == ATTACH_NOTE
    else:
        getattr(bridge, member)(*_UNPORTED[member])
    assert events.of("system_note") == [(ATTACH_NOTE,)]
    assert boot.service.sent == sent_before


def test_the_quiet_speech_stop_of_every_message_says_nothing(boot):
    bridge, events = boot.run(CHAT)
    bridge.stop_speech(announce=False)
    assert events.of("system_note") == []


# ── the connection ends ─────────────────────────────────────────────────────────────

def test_closed_connection_note_and_quit_ends_token(boot):
    """MUTATION: drop the reader's close handling; skip `end_session` after a close - red."""
    from vaf.cli.tui_app.service_bridge import CLOSED_NOTE
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("one")
    boot.service.close()
    assert _until(lambda: (CLOSED_NOTE,) in events.of("system_note"))
    assert ("disconnected", "") in events.of("presence") and not bridge.busy
    assert bridge.send_refusal() == CLOSED_NOTE
    sent_before = len(boot.service.sent)
    bridge.submit_turn("two")
    assert len(boot.service.sent) == sent_before
    assert events.of("system_note").count((CLOSED_NOTE,)) == 2
    bridge.shutdown()
    bridge.shutdown()
    assert boot.ended == 1


# ── the app, headless ───────────────────────────────────────────────────────────────

@pytest.fixture
def attached_app(boot, monkeypatch):
    import vaf.core.task_queue as tq_mod
    from vaf.cli.tui_app.app import TuiEvents, VafApp
    declared = []
    monkeypatch.setattr(tq_mod, "declare_wake_runner", lambda *a: declared.append(a))
    events = TuiEvents()
    bridge, _ = boot.run(CHAT, events=events)
    app = VafApp(bridge, theme_key="vaf")
    events.bind(app)
    return SimpleNamespace(app=app, bridge=bridge, declared=declared, service=boot.service)


def _run(app, drive, size=(110, 32)):
    import asyncio

    async def _go():
        async with app.run_test(size=size) as pilot:
            await drive(pilot)
    asyncio.run(_go())


async def _settle(pilot, pred, timeout=6.0):
    import asyncio
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        await pilot.pause()
        if pred():
            return True
        await asyncio.sleep(0.05)
    return pred()


def _notes(app):
    from vaf.cli.tui_app.widgets import SystemNote
    return [str(getattr(w, "_text", "") or w.render()) for w in app.query(SystemNote)]


def test_tools_and_settings_write_with_no_agent(attached_app):
    """The tool list says the note; a setting the running agent holds as a snapshot says it is
    saved and when it applies, not that it is unavailable. MUTATION: remove the None check in
    `action_tools` (the tool screen opens for no agent) or in the settings write - red."""
    from vaf.cli.tui_app.screens import SettingsScreen, ToolsScreen
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE, SNAPSHOT_SAVED_NOTE
    app = attached_app.app

    async def drive(pilot):
        app.action_tools()
        await pilot.pause()
        assert not isinstance(app.screen, ToolsScreen)
        SettingsScreen._sync_live_agent(SimpleNamespace(app=app, _AGENT_SNAPSHOT_KEYS=(
            "persist_server",)), "persist_server", True)
        assert await _settle(pilot, lambda: sum(ATTACH_NOTE in n for n in _notes(app)) == 1
                             and sum(SNAPSHOT_SAVED_NOTE in n for n in _notes(app)) == 1)
    _run(app, drive)


def test_attached_app_skips_the_drain_queue_and_wake_runner(attached_app, monkeypatch):
    """The service drains, consumes its queue and runs the wake turns. MUTATION: declare the
    wake runner, or start the drain timer, in attach mode - red."""
    from vaf.cli.tui_app.widgets import AgentMessage, UserMessage
    app, bridge = attached_app.app, attached_app.bridge
    ticks = []
    monkeypatch.setattr(type(bridge), "drain_tick", lambda self: ticks.append("drain"))
    monkeypatch.setattr(type(bridge), "queue_tick", lambda self: ticks.append("queue"))

    async def drive(pilot):
        # The replay of the chosen chat is under the banner.
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1
                             and len(app.query(AgentMessage)) == 1)
        await pilot.pause(2.8)
    _run(app, drive)
    assert attached_app.declared == [] and ticks == []


def test_clear_keeps_the_transcript_and_says_why(attached_app):
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE
    from vaf.cli.tui_app.widgets import UserMessage
    app = attached_app.app

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1)
        app.run_command(parse("/clear"))
        assert await _settle(pilot, lambda: any(ATTACH_NOTE in n for n in _notes(app)))
        assert len(app.query(UserMessage)) == 1
    _run(app, drive)


def test_unavailable_commands_answer_before_any_question(attached_app):
    """Every command attached cannot do says so first: no confirmation question that promises
    an action, no picker, no tool list, no voice overlay, no "queued" line, nothing sent. The
    commands that ask first are classified: each is unavailable or works attached. MUTATION:
    drop the check in `run_command` (`/repair` and `/undo` ask first) - red."""
    from vaf.cli.commands import COMMANDS, parse
    from vaf.cli.tui_app.screens import ConfirmScreen
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE, ServiceBridge
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    unavailable = ServiceBridge.unavailable_commands
    asking = {c.word for c in COMMANDS if c.confirm}
    assert asking - unavailable == {"restart"}, "classify the commands that ask first"
    assert unavailable <= {c.word for c in COMMANDS}

    async def drive(pilot):
        await pilot.pause()
        bridge.submit_turn("keep me busy")             # a "queued" line would come now
        base = app.screen
        sent = len(service.sent)
        for word in sorted(unavailable):
            before = sum(ATTACH_NOTE in n for n in _notes(app))
            app.run_command(parse(f"/{word}"))
            assert await _settle(pilot, lambda: sum(ATTACH_NOTE in n for n in _notes(app))
                                 == before + 1), word
            assert app.screen is base and not isinstance(app.screen, ConfirmScreen), word
        assert not any("queued" in n for n in _notes(app))
        assert len(service.sent) == sent
    _run(app, drive)


def test_the_banner_says_the_terminal_is_attached(attached_app):
    app = attached_app.app
    rows, _hint = app._banner_facts()
    assert ("mode", "attached to the VAF service") in rows


def test_a_message_that_cannot_go_out_is_not_shown_as_sent(attached_app):
    """Connection ended: the message goes back into the input box, no "You" bubble, the top
    bar reads disconnected. MUTATION: drop the refusal check in `_send_user` - red."""
    from vaf.cli.tui_app.service_bridge import CLOSED_NOTE
    from vaf.cli.tui_app.widgets import PromptBox, TopBar, UserMessage
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1)
        service.close()
        assert await _settle(pilot, lambda: app.query_one("#topbar", TopBar).disconnected)
        app._send_user("are you there?")
        assert await _settle(pilot, lambda: sum(CLOSED_NOTE in n for n in _notes(app)) == 2)
        assert len(app.query(UserMessage)) == 1
        assert app.query_one("#promptbox", PromptBox).text == "are you there?"
        assert "disconnected" in app.query_one("#topbar", TopBar)._shown_left
    _run(app, drive)


def test_the_engine_menus_show_the_reason_and_promise_nothing(attached_app, monkeypatch):
    """No toast promising progress, no `after`, and the Settings engine menu shows the note
    rather than "try again". MUTATION: drop the attached check in `switch_engine` /
    `choose_local_engine`; catch only Exception in `_load_engine_state` - red."""
    from vaf.cli.tui_app import screens
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE
    app = attached_app.app
    toasts, after = [], []
    monkeypatch.setattr(type(app), "notify", lambda self, message, **k: toasts.append(message))

    async def drive(pilot):
        await pilot.pause()
        screens.switch_engine(app, "llama", state={"engine": "llama"},
                              after=lambda: after.append(1))
        screens.choose_local_engine(app, "vllm", after=lambda: after.append(1))
        holder = SimpleNamespace(app=app, _engine_state=None)
        screens.SettingsScreen._load_engine_state(holder)
        assert holder._engine_state == ATTACH_NOTE
        assert await _settle(pilot, lambda: sum(ATTACH_NOTE in n for n in _notes(app)) == 3)
    _run(app, drive)
    assert toasts == [] and after == []


def test_the_model_picker_does_not_open(attached_app):
    """It would ask for an API key for a switch that cannot follow."""
    from vaf.cli.tui_app.screens import ModelScreen
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE
    app = attached_app.app

    async def drive(pilot):
        await pilot.pause()
        app.action_model(True)
        assert await _settle(pilot, lambda: any(ATTACH_NOTE in n for n in _notes(app)))
        assert not isinstance(app.screen, ModelScreen)
    _run(app, drive)


def test_the_voice_key_says_the_note_and_closes_its_overlay(attached_app):
    from vaf.cli.tui_app.screens import VoiceScreen
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE
    app = attached_app.app

    async def drive(pilot):
        await pilot.pause()
        app.action_voice()
        assert await _settle(pilot, lambda: not isinstance(app.screen, VoiceScreen)
                             and any(ATTACH_NOTE in n for n in _notes(app)))
    _run(app, drive)


# ── the real server ─────────────────────────────────────────────────────────────────

@pytest.fixture
def live_service(monkeypatch, tmp_path):
    """VAF's own app on a free loopback port (uvicorn, no lifespan), its web listener
    dispatching on that server's loop; yields (base, token). Nothing dials 8001."""
    import asyncio

    import jwt
    import uvicorn

    import vaf.auth.crypto as crypto
    import vaf.auth.permissions as permissions
    import vaf.auth.sessions as sessions
    from door_harness import serving
    from server_app import shared_app
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core.task_queue import TaskQueue
    from vaf.harness.web_interface import get_web_interface

    async def _unknown(scope):
        return ("unknown", "")

    async def _live(*a, **k):
        return sessions.LIVE

    monkeypatch.setattr(permissions, "account_standing_async", _unknown)
    monkeypatch.setattr(sessions, "session_standing_async", _live)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    monkeypatch.setattr(TaskQueue, "_instance", None)
    monkeypatch.setenv("VAF_WEBUI_ACTIVE", "0")
    manager = get_web_interface()
    monkeypatch.setattr(manager, "_server_loop", manager._server_loop)
    monkeypatch.setattr(manager, "tools_cache", [{"name": "probe", "description": ""}])
    token = jwt.encode({"sub": "1", "user_scope_id": str(get_local_admin_scope_id()),
                        "username": "admin", "role": "admin", "type": "access",
                        "is_2fa_verified": True, "this_machine": True},
                       "s" * 32, algorithm="HS256")
    loops = []

    def _loop():
        loop = asyncio.new_event_loop()
        loops.append(loop)
        return loop
    config = uvicorn.Config(shared_app(), lifespan="off", log_level="error")
    with serving(config, _loop) as (port, _server):
        manager.set_server_loop(loops[0])
        yield f"http://127.0.0.1:{port}", token
        manager._server_loop = None


def test_turn_over_a_real_server(live_service):
    """The real client, the real `/ws` handler and the real web listener: a scripted turn
    published on the event port reaches the app's events as reasoning, reply, a tool card,
    a second round and the turn's end; a question asked on the framework's store is answered
    over the wire with its id. MUTATION: feed the whole content per frame; ignore `round`;
    route the `<think>` text to the reply - red."""
    from vaf import wait_for_confirmation
    from vaf.cli.tui_app.service_bridge import ServiceBridge, split_reasoning
    from vaf.core import agent_events
    from vaf.core.task_queue import TaskQueue
    from vaf.harness.ws_client import ServiceSocket
    base, token = live_service
    events = Recorder()
    sock = ServiceSocket.connect(token, base=base, open_timeout=10)
    bridge = ServiceBridge(sock, events)
    try:
        bridge.open_chat(None)
        sid = bridge.session.id
        assert sid and sid != "web_chat-auto-0009"
        bridge.start()
        bridge.submit_turn("hello")
        assert _until(lambda: TaskQueue().get_queue_size() >= 1, 10), "the chat was not queued"

        def publish(kind, data, effect):
            count = len(events.calls)
            agent_events.publish(None, kind, data, session_id=sid)
            assert _until(lambda: effect(events.calls[count:]), 10), (kind, data)

        def has(name):
            return lambda calls: any(c[0] == name for c in calls)

        round1 = "<think>plan it</think>Hello"
        publish("agent_message_update", {"role": "assistant", "round": 1,
                                         "content": "<think>plan"}, has("agent_think"))
        publish("agent_message_update", {"role": "assistant", "round": 1,
                                         "content": "<think>plan it</think>Hel"}, has("agent_chunk"))
        publish("tool_update", {"subType": "start", "name": "web_search", "toolId": "c1",
                                "data": json.dumps({"query": "vaf"})}, has("tool_start"))
        publish("tool_update", {"subType": "end", "name": "web_search", "toolId": "c1",
                                "data": "3 results"}, has("tool_end"))
        publish("agent_message_update", {"role": "assistant", "round": 1, "content": round1},
                has("agent_chunk"))
        publish("agent_message_update", {"role": "assistant", "round": 2, "content": "Done."},
                has("agent_round"))
        box = {}
        asker = threading.Thread(target=lambda: box.update(answer=wait_for_confirmation(
            "host_bash", "runs on the host", session_id=sid, timeout=15)), daemon=True)
        asker.start()
        assert _until(lambda: events.of("gate_required"), 10)
        bridge.answer_gate("once")
        asker.join(10)
        assert box.get("answer") == "allow_once"
        publish("message_complete", {"content": "Hello\n\nDone."}, has("turn_finished"))
    finally:
        bridge.shutdown()
    shown = [c for c in events.calls if c[0] in (
        "agent_message_start", "agent_think", "agent_chunk", "agent_round", "tool_start",
        "tool_end", "turn_finished")]
    names = [c[0] for c in shown]
    assert names[0] == "agent_message_start" and names[-1] == "turn_finished"
    assert names.index("tool_start") < names.index("tool_end") < names.index("agent_round")
    round1_reply = "".join(c[1] for c in shown[:names.index("agent_round")]
                           if c[0] == "agent_chunk")
    assert round1_reply == split_reasoning(round1)[0] == "Hello"
    assert "".join(c[1] for c in shown if c[0] == "agent_think") == "plan it"
    assert shown[names.index("agent_round") + 1] == ("agent_chunk", "Done.")
    assert shown[-1] == ("turn_finished", True)


# ── the stream feed, fuzzed ─────────────────────────────────────────────────────────

_ALPHABET = ["a", "b", " ", "\n", "ä", "日", "😀", "<", ">", "/", "t", "h", "i", "n", "k",
             "<think>", "</think>", "<thi", "nk>", "</th", "ink>"]


def _random_text(rnd):
    return "".join(rnd.choice(_ALPHABET) for _ in range(rnd.randint(0, 40)))


class _Attributed:
    """An events object that files each piece under the round the feed has open when it
    arrives, and checks that a piece of another round than the last one comes after a new
    bubble (`agent_message_start` or `agent_round`)."""

    def __init__(self):
        self.feed = None
        self.reply, self.think = {}, {}
        self._last = object()
        self._boundary = False

    def agent_message_start(self):
        self._boundary = True

    def agent_round(self, _number):
        self._boundary = True

    def agent_chunk(self, text):
        self._piece(self.reply, text)

    def agent_think(self, text):
        self._piece(self.think, text)

    def _piece(self, bucket, text):
        key = self.feed._open
        assert text, "an empty piece was fed"
        if key != self._last:
            assert self._boundary, f"round {key} went on in the bubble of round {self._last}"
        self._boundary = False
        self._last = key
        bucket[key] = bucket.get(key, "") + text


def _feed_once(rnd):
    """One draw: 1 to 4 rounds, each cut into growing prefixes, interleaved, with shrunken
    and foreign frames mixed in. Returns (finals, events)."""
    from vaf.cli.tui_app.service_bridge import StreamFeed
    rounds = rnd.randint(1, 4)
    finals = {n: _random_text(rnd) for n in range(1, rounds + 1)}
    queues = {}
    for n, text in finals.items():
        cuts = sorted(set(rnd.randint(0, len(text)) for _ in range(rnd.randint(1, 6))) | {len(text)})
        queues[n] = [text[:c] for c in cuts]
    events = _Attributed()
    feed = StreamFeed(events)
    events.feed = feed
    while any(queues.values()):
        n = rnd.choice([k for k, q in queues.items() if q])
        frame = queues[n].pop(0)
        feed.update(n, frame)
        if rnd.random() < 0.2 and frame:
            assert feed.update(n, frame[:rnd.randint(0, len(frame) - 1)]) is False  # shrunken
        if rnd.random() < 0.1:
            foreign = "x" + _random_text(rnd)
            if not foreign.startswith(frame):
                assert feed.update(n, foreign) is False                          # foreign
    feed.finish()
    return finals, events


def test_stream_feed_fuzz():
    """Per round: the reply fed is the round's final text without its reasoning, the reasoning
    fed is its reasoning, by the split applied to the whole text at once; nothing twice, no
    empty piece, a round's pieces never in another round's bubble. 300 seeded draws here;
    `VAF_FUZZ_DRAWS` runs more. MUTATION: feed the whole content per frame; flush the held
    mark at every frame; keep one split state for all rounds - red."""
    from vaf.cli.tui_app.service_bridge import split_reasoning
    seed = int(os.environ.get("VAF_FUZZ_SEED", "573"))
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
    rnd = random.Random(seed)
    for draw in range(draws):
        finals, events = _feed_once(rnd)
        for n, text in finals.items():
            want_reply, want_think = split_reasoning(text)
            assert events.reply.get(n, "") == want_reply, (seed, draw, n, text)
            assert events.think.get(n, "") == want_think, (seed, draw, n, text)


def test_a_frame_costs_what_it_adds_not_the_whole_round():
    """A frame carries the round's whole text, and the bridge splits only the part it adds: in
    the same 2,000 frames, ten times the text costs about twice as much (the prefix comparison
    is a memory compare), where splitting the whole text on every frame costs ten times as
    much. By CPU time, best of three (`command_cost`); measured 2.2 against 11.5, and the bound
    of 6 sits between them. MUTATION: split the whole content on every frame - red."""
    from command_cost import best_cpu_time, cpu_clock_step

    from vaf.cli.tui_app.service_bridge import StreamFeed

    def round_of(size):
        text = ("word <think>why</think> " * (size // 20 + 1))[:size]
        step = size // 2000

        def run():
            feed = StreamFeed(Recorder())
            for end in range(step, size + step, step):
                feed.update(1, text[:end])
            feed.finish()
        return run

    short = max(best_cpu_time(round_of(2_000)), 4 * cpu_clock_step())
    long = best_cpu_time(round_of(20_000), bound=6 * short)
    assert long <= 6 * short, f"20,000 characters: {long:.4f} s against {short:.4f} s"


# ── round 1: the turn's end, busy, switches, rename, the gate id ───────────────────

def test_the_final_text_adds_what_the_stream_did_not_show(boot):
    """A stream of reasoning only, then the completion with the reply: the reply shows. A
    round whose last frame did not extend what was shown: the rest of the final text shows.
    MUTATION: drop the remainder at the turn's end - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for frame in _frames(CHAT,
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "<think>work</think>"}),
                         ("message_complete", {"content": "<think>work</think>Done"})):
        boot.service.push(frame)
    assert _until(lambda: events.names().count("turn_finished") == 1)
    assert events.of("agent_chunk") == [("Done",)] and events.of("agent_think") == [("work",)]
    for frame in _frames(CHAT,
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "Hello wor"}),
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "HELLO"}),
                         ("message_complete", {"content": "Hello world!"})):
        boot.service.push(frame)
    assert _until(lambda: events.names().count("turn_finished") == 2)
    assert events.of("agent_chunk")[1:] == [("Hello wor",), ("ld!",)]


def test_a_held_mark_start_is_shown_when_the_turn_ends(boot):
    """A reply ending in "<" waits for the next frame; the turn's end gives it back even when
    the completion carries no text. MUTATION: drop `finish()` from the turn's end - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for frame in _frames(CHAT,
                         ("agent_message_update", {"role": "assistant", "round": 1,
                                                   "content": "a < b and b <"}),
                         ("message_complete", {"content": ""})):
        boot.service.push(frame)
    assert _until(lambda: "turn_finished" in events.names())
    assert "".join(c[0] for c in events.of("agent_chunk")) == "a < b and b <"


def test_an_idle_status_does_not_end_a_running_turn(boot):
    """MUTATION: show idle for every `idle` status, busy or not - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("go")
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "idle"})
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "thinking"})
    assert _until(lambda: events.of("presence").count(("thinking", "")) >= 2)
    assert ("idle", "") not in events.of("presence")


def test_a_turn_of_a_chat_left_ends_its_own_count(boot):
    """Submit in A, switch to B before A's turn ends: A's end (it reaches every connection
    of the account) brings A's count down, and B was never busy. MUTATION: count turns for
    the whole terminal; drop the turn ends of other chats - red."""
    other = "web_chat-other-0002"
    boot.service.chats[other] = []
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("in A")
    assert bridge.busy
    bridge.load_session(other)
    assert _until(lambda: bridge.session.id == other and bridge.send_refusal() == "")
    assert not bridge.busy
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "A done"})
    bridge.load_session(CHAT)
    assert _until(lambda: bridge.session.id == CHAT and bridge.send_refusal() == "")
    assert not bridge.busy


def test_one_switch_at_a_time(boot):
    """An empty chat opened and a chat created read alike: while one switch is open a second
    is refused, so an answer is never taken for the other's. MUTATION: let a switch replace
    the one still open (B is then taken for the new chat and removed as untouched) - red."""
    empty = "web_chat-empty-0003"
    boot.service.chats[empty] = []
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("load_session")
    bridge.load_session(empty)
    bridge.new_session()
    assert ("Session", "still opening the chat picked before; try again in a moment",
            "warning") in events.of("event_note")
    assert boot.service.sent_types().count("new_session") == 0
    assert bridge.send_refusal() == bridge.send_refusal() != ""


def test_a_switch_the_service_does_not_answer_ends_with_a_note(boot, monkeypatch):
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "OPEN_TIMEOUT_S", 0.05)
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("load_session")
    bridge.load_session("web_chat-gone-0004")
    assert _until(lambda: events.of("event_note"))
    assert events.of("event_note")[-1][0] == "Session"
    assert "did not open chat web_chat-gone-0004" in events.of("event_note")[-1][1]
    assert bridge.send_refusal() == ""


def test_a_rename_is_reported_only_when_the_list_shows_it(boot):
    """MUTATION: report the rename when the request goes out - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.rename_session("web_chat-missing-0005", "Plans")
    assert _until(lambda: any("cannot rename" in n[1] for n in events.of("event_note")))
    assert not any("renamed" in n[0] for n in events.of("system_note"))
    boot.service.denied.add(CHAT)
    bridge.rename_session(CHAT, "Mine")
    assert _until(lambda: any("may not change it" in n[1] for n in events.of("event_note")))
    assert bridge.session.name != "Mine"


def test_the_turn_is_recorded_for_the_chat_it_was_sent_to(boot):
    """The reader finishes a switch while `send` has not returned: the message is recorded in
    the chat it went to, and that chat's count and empty-chat mark are the ones changed.
    MUTATION: record after the send against `self.session` - red."""
    bridge, events = boot.run(None)
    made = bridge.session
    other = SimpleNamespace(id="web_chat-other-0002", name="", messages=[])

    def _switch_during_send(frame):
        if frame["type"] == "chat":
            bridge.session = other
    boot.service.on_send = _switch_during_send
    bridge.submit_turn("hello")
    assert made.messages == [{"role": "user", "content": "hello"}]
    assert other.messages == []
    assert made.id not in bridge._husks
    assert bridge._pending == {made.id: 1}


def test_an_answer_typed_at_once_names_the_question_on_screen(boot):
    """The gate screen answers from inside its own opening: the id is already recorded.
    MUTATION: record the id after the screen opened - red."""
    events = Recorder()
    bridge, _ = boot.run(CHAT, events=events)

    def _answer_now(*a, **k):
        bridge.answer_gate("once")
    events.gate_required = _answer_now
    bridge._on_frame({"type": "gate_required", "sessionId": CHAT, "gate_id": "g-new",
                      "tool": "host_bash", "reason": "r"})
    assert boot.service.sent[-1]["gate_id"] == "g-new"


def test_the_boot_says_which_chat_it_waits_for(boot, capsys):
    boot.run(CHAT)
    assert f"Opening chat {CHAT} ..." in " ".join(capsys.readouterr().out.split())


# ── round 1: signals and the abandoned mint ────────────────────────────────────────

def test_a_signal_ends_the_lane_by_who_owns_its_teardown():
    """The boot (nothing owns the bridge): the first signal ends the start, a second one is
    only recorded. The bridge handed over, or the app built and its loop not running: only
    recorded (the app's mount reads `exit_requested`). The loop runs: the app is asked to
    exit through the loop. The teardown begun: recorded. The previous handlers come back.
    MUTATION: raise for every signal - red."""
    import asyncio
    import signal

    from vaf.cli.tui_app.service_bridge import AttachFailed, exit_on_signals
    before = signal.getsignal(signal.SIGTERM)
    with exit_on_signals() as guard:
        handler = signal.getsignal(signal.SIGTERM)
        assert handler is not before
        with pytest.raises(AttachFailed):
            handler(signal.SIGTERM, None)
        handler(signal.SIGTERM, None)                   # a second one: recorded
    with exit_on_signals() as guard:
        handler = signal.getsignal(signal.SIGTERM)
        guard.bridge = object()
        handler(signal.SIGTERM, None)
        assert guard.signalled
        asked = []
        app = SimpleNamespace(exit=lambda: asked.append("exit"), exit_requested=False)
        guard.app = app
        handler(signal.SIGTERM, None)
        assert app.exit_requested is True and asked == []

        async def _in_the_loop():
            handler(signal.SIGTERM, None)
            await asyncio.sleep(0)
        asyncio.run(_in_the_loop())
        assert asked == ["exit"]
        guard.stopping = True
        guard.app = None
        guard.bridge = None
        handler(signal.SIGTERM, None)                   # tearing down: never raises
    assert signal.getsignal(signal.SIGTERM) is before


def _child(tmp_path, body):
    """`body` in a Python process of its own (scratch home), so a signal that is not handled
    ends that process, never the test runner. Returns (returncode, stdout lines)."""
    import os
    import subprocess
    import sys
    import textwrap
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "c"), XDG_DATA_HOME=str(tmp_path / "d"),
               XDG_CACHE_HOME=str(tmp_path / "k"), XDG_STATE_HOME=str(tmp_path / "s"),
               PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT),
                                                         os.environ.get("PYTHONPATH")))))
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(body)], env=env,
                          capture_output=True, text=True, timeout=180)
    return done.returncode, done.stdout.split()


_ATTACHED_LANE = """
    import asyncio, os, signal, threading
    from types import SimpleNamespace
    import vaf.cli.cmd.run as run_mod
    import vaf.cli.tui as tui_mod
    from vaf.cli.tui_app import app as app_mod, service_bridge as sb

    run_mod._cleanup_before_exit = lambda: print("SWEPT", flush=True)

    def shutdown():
        SLOW_END()
        print("ENDED", flush=True)
    bridge = SimpleNamespace(shutdown=shutdown, farewell="", on_console_event=lambda e: None)

    def boot(*a, guard=None, **k):
        guard.bridge = bridge
        return bridge
    sb.boot_service_bridge = boot

    class App:
        def __init__(self, *a, **k):
            self._suggester = SimpleNamespace(flush=lambda: None)
            self.exit_requested = False
            self._done = None

        def exit(self):
            self._done.set()

        def run(self):
            print("RAN", flush=True)
            async def main():
                self._done = asyncio.Event()
                os.kill(os.getpid(), signal.SIGHUP)
                await asyncio.wait_for(self._done.wait(), 20)
            asyncio.run(main())
    app_mod.VafApp = App
"""


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGHUP"), reason="no SIGHUP here")
def test_closing_the_window_ends_the_token(tmp_path):
    """SIGHUP while the app runs: the app exits through its loop, the teardown ends the token,
    the store's empty chats are not swept, and the process ends normally. In a child process:
    a regression kills that one, not the test runner. MUTATION: drop `exit_on_signals` from
    `run_tui` - red."""
    code, out = _child(tmp_path, "\n    SLOW_END = lambda: None\n" + _ATTACHED_LANE + """
    app_mod.run_tui(attach=True)
    print("DONE", flush=True)
    """)
    assert code == 0 and out == ["RAN", "ENDED", "DONE"], (code, out)


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGHUP"), reason="no SIGHUP here")
def test_a_second_signal_never_cuts_through_the_tokens_end(tmp_path):
    """The window closes, then a SIGTERM arrives while the token's end is still being written
    (a slow store): recorded, and the end completes. MUTATION: raise for a signal during the
    teardown - red."""
    code, out = _child(tmp_path, """
    import os, signal, threading
    def SLOW_END():
        os.kill(os.getpid(), signal.SIGTERM)
        threading.Event().wait(0.3)
    """ + _ATTACHED_LANE + """
    app_mod.run_tui(attach=True)
    print("DONE", flush=True)
    """)
    assert code == 0 and out == ["RAN", "ENDED", "DONE"], (code, out)


def test_a_signal_before_the_app_runs_still_ends_the_token(tmp_path):
    """A SIGTERM after the bridge exists and before the app's loop runs: the app does not
    run, and the teardown ends the token. MUTATION: set up the app outside the try that ends
    the bridge - red."""
    code, out = _child(tmp_path, "\n    SLOW_END = lambda: None\n" + _ATTACHED_LANE + """
    real_mode = tui_mod.UI.set_app_mode
    def set_app_mode(on):
        if on:
            os.kill(os.getpid(), signal.SIGTERM)
        real_mode(on)
    tui_mod.UI.set_app_mode = set_app_mode
    app_mod.run_tui(attach=True)
    print("DONE", flush=True)
    """)
    assert code == 0 and out == ["ENDED", "DONE"], (code, out)


def test_a_mint_the_process_left_behind_is_ended_before_it_exits(tmp_path):
    """The start stops waiting for the store and the process exits at once: the exit waits
    for the mint still running and ends what it committed. MUTATION: drop the wait at exit
    (the daemon worker dies with its token) - red."""
    code, out = _child(tmp_path, """
    import asyncio, contextlib, sys
    import vaf.auth.database as database
    from vaf.cli.tui_app import service_bridge as sb

    @contextlib.asynccontextmanager
    async def _db(*a, **k):
        yield None
    database.get_auth_db = _db

    async def slow_mint(db):
        await asyncio.sleep(0.5)
        return ("late-token", "row")
    try:
        sb._run_auth(slow_mint, timeout=0.05,
                     on_abandoned=lambda late: print("ENDED", late[0], flush=True))
    except TimeoutError:
        print("TIMEOUT", flush=True)
    sys.exit(1)
    """)
    assert out == ["TIMEOUT", "ENDED", "late-token"], (code, out)


def test_a_signal_during_the_mint_ends_its_token(monkeypatch):
    """A SIGTERM while the start waits for the mint ends the start; the token the worker then
    commits is ended by the worker. MUTATION: let a signal end the wait without abandoning
    the result - red."""
    import contextlib
    import os
    import signal

    import vaf.auth.database as database
    from vaf.cli.tui_app import service_bridge as sb

    @contextlib.asynccontextmanager
    async def _db(*a, **k):
        yield None
    monkeypatch.setattr(database, "get_auth_db", _db)
    release = threading.Event()
    ended = []

    async def _mint(db):
        import asyncio
        os.kill(os.getpid(), signal.SIGTERM)      # the main thread waits in join: it raises
        await asyncio.get_running_loop().run_in_executor(None, release.wait, 5)
        return ("tok", "row")

    with sb.exit_on_signals():
        with pytest.raises(sb.AttachFailed):
            sb._run_auth(_mint, timeout=10, on_abandoned=ended.append)
    release.set()
    assert _until(lambda: ended == [("tok", "row")])


def test_a_mint_that_arrived_before_the_signal_is_ended(monkeypatch):
    """The result arrived, then a signal ended the wait before the caller took it: nobody
    holds the token, so it is handed over. MUTATION: hand over only a result that arrives
    later - red."""
    import contextlib

    import vaf.auth.database as database
    from vaf.cli.tui_app import service_bridge as sb

    @contextlib.asynccontextmanager
    async def _db(*a, **k):
        yield None
    monkeypatch.setattr(database, "get_auth_db", _db)

    class _JoinThenSignal(threading.Thread):
        def join(self, timeout=None):
            super().join(timeout)
            raise KeyboardInterrupt                 # what a signal does right after the join

    monkeypatch.setattr(sb, "threading", SimpleNamespace(
        Thread=_JoinThenSignal, Lock=threading.Lock, Event=threading.Event,
        current_thread=threading.current_thread))
    ended = []

    async def _mint(db):
        return ("tok", "row")

    with pytest.raises(KeyboardInterrupt):
        sb._run_auth(_mint, timeout=10, on_abandoned=ended.append)
    assert _until(lambda: ended == [("tok", "row")])


def test_a_mint_the_start_stopped_waiting_for_is_ended(monkeypatch):
    """The store answers after the start gave up: the worker that made the token ends it.
    MUTATION: drop the late hand-over in `_run_auth` - red."""
    import contextlib

    import vaf.auth.database as database
    from vaf.cli.tui_app import service_bridge as sb

    @contextlib.asynccontextmanager
    async def _db(*a, **k):
        yield None
    monkeypatch.setattr(database, "get_auth_db", _db)
    release = threading.Event()
    ended = []

    async def _slow_mint(db):
        import asyncio
        await asyncio.get_running_loop().run_in_executor(None, release.wait, 5)
        return ("late-token", "row")

    with pytest.raises(TimeoutError):
        sb._run_auth(_slow_mint, timeout=0.05, on_abandoned=lambda late: ended.append(late))
    release.set()
    assert _until(lambda: ended == [("late-token", "row")])


def test_a_refused_sign_in_is_one_sentence_from_the_real_server(live_service):
    """The handler closes before it accepts, which reaches the client as HTTP 403 at the
    handshake, never as a close code. MUTATION: map only the close codes - red."""
    from vaf.harness.ws_client import REFUSED_AT_HANDSHAKE, ServiceRefused, ServiceSocket
    base, _token = live_service
    for token in ("not-a-token", ""):
        with pytest.raises(ServiceRefused) as caught:
            ServiceSocket.connect(token, base=base, open_timeout=10)
        assert caught.value.reason == REFUSED_AT_HANDSHAKE


def test_marks_dense_text_costs_by_its_length():
    """One text of nothing but reasoning marks, fed at once (a completion with nothing
    streamed): ten times the text costs about ten times as much, by CPU time. Cutting the
    rest off after every mark grew with the square (measured 17 to 20 times per four times
    the text). MUTATION: re-slice the rest after every mark - red."""
    from command_cost import best_cpu_time, cpu_clock_step

    from vaf.cli.tui_app.service_bridge import ThinkSplit

    def split_of(size):
        text = ("<think>a</think>" * (size // 16 + 1))[:size]
        return lambda: ThinkSplit().feed(text)

    short = max(best_cpu_time(split_of(20_000)), 4 * cpu_clock_step())
    long = best_cpu_time(split_of(200_000), bound=40 * short)
    assert long <= 40 * short, f"200,000 characters: {long:.4f} s against {short:.4f} s"


def test_the_in_process_gate_records_its_id_before_the_screen_opens():
    """The same order in the in-process bridge. MUTATION: record the id after the screen
    opened - red."""
    from vaf.cli.tui_app.agent_bridge import AgentBridge
    events = Recorder()
    bridge = AgentBridge(SimpleNamespace(), SimpleNamespace(id=CHAT), None, events)
    seen = []
    events.gate_required = lambda *a, **k: seen.append(bridge._shown_gate_id)
    try:
        bridge.on_sink_event({"type": "gate_required", "gate_id": "g-in", "tool": "t",
                              "reason": "r"})
    finally:
        bridge._queue.put(None)
        bridge._worker.join(5)
    assert seen == ["g-in"]


# ── round 2: answers matched to their requests, a message that did not go out ──────

def test_a_late_answer_of_an_empty_chat_never_becomes_the_new_chat(boot, monkeypatch):
    """Loading empty chat B outlasts its wait, a new chat is asked for, and B's late answer
    arrives first (the service answers in order): B is not taken for the new chat and is not
    marked for removal; the new chat's answer opens the new chat. MUTATION: match the new
    chat by "empty and not on screen" alone - red."""
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "OPEN_TIMEOUT_S", 0.05)
    empty = "web_chat-empty-0003"
    boot.service.chats[empty] = []
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.request_session_list()
    assert _until(lambda: any(r["id"] == empty for r in bridge.list_sessions()))
    boot.service.silent |= {"load_session", "new_session"}
    bridge.load_session(empty)
    assert _until(lambda: bridge.send_refusal() == "")          # the wait ran out
    bridge.new_session()
    made = "web_chat-made-0007"
    boot.service.push({"type": "history_update", "sessionId": empty, "messages": []})
    boot.service.push({"type": "session_list", "sessions": boot.service.rows() + [
        {"id": made, "title": "New Chat", "date": "", "messageCount": 0, "kind": "chat"}]})
    boot.service.push({"type": "history_update", "sessionId": made, "messages": []})
    assert _until(lambda: bridge.session.id == made)
    assert empty not in bridge._husks and made in bridge._husks
    assert not any(f.get("id") == empty for f in boot.service.sent
                   if f["type"] == "delete_session")


def test_a_late_answer_alone_is_shown_after_all(boot, monkeypatch):
    """The service opens the chat after the wait ran out and nothing newer was asked: it is
    the chat the service now sends, so it is shown, said out loud. MUTATION: drop late
    answers - red."""
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "OPEN_TIMEOUT_S", 0.05)
    other = "web_chat-other-0002"
    boot.service.chats[other] = [{"role": "user", "content": "older"}]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("load_session")
    bridge.load_session(other)
    assert _until(lambda: bridge.send_refusal() == "")
    boot.service.push({"type": "history_update", "sessionId": other,
                       "messages": [{"role": "user", "content": "older"}]})
    assert _until(lambda: (f"chat {other[:12]} opened after all",) in events.of("system_note"))
    assert bridge.session.id == other


def test_a_refused_message_is_ended_whatever_was_sent_after_it(boot):
    """A message, then a list request, then the service's refusal of the message: the
    message's turn ends. MUTATION: give the refusal to the latest frame sent - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("hello")
    bridge.request_session_list()
    boot.service.push({"type": "error", "code": "access_denied", "message": "Access denied"})
    assert _until(lambda: any("refused that message" in n[1] for n in events.of("event_note")))
    assert not bridge.busy


def test_a_refused_load_is_the_loads_not_the_messages(boot):
    """A message and a load of another account's chat wait; the refusal is the load's: the
    switch ends with its note, the message's turn keeps running. MUTATION: give the refusal
    to the oldest request whatever it is - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("load_session")
    bridge.submit_turn("hello")
    bridge.load_session("web_chat-foreign-0008")
    boot.service.push({"type": "error", "code": "access_denied", "message": "Access denied"})
    assert _until(lambda: any("cannot open web_chat-for" in n[1]
                              for n in events.of("event_note")))
    assert bridge.busy and bridge.send_refusal() == ""


def test_a_send_that_fails_takes_the_message_back(attached_app):
    """The connection ends between the check and the send: no "You" bubble, the text back in
    the input box, said. MUTATION: ignore the result of `submit_turn` - red."""
    from vaf.cli.tui_app.service_bridge import BACK_IN_BOX
    from vaf.cli.tui_app.widgets import PromptBox, UserMessage
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1)
        service.send_fails = True
        app._send_user("lost in the wire")
        assert await _settle(pilot, lambda: any(BACK_IN_BOX in n for n in _notes(app)))
        assert len(app.query(UserMessage)) == 1
        assert app.query_one("#promptbox", PromptBox).text == "lost in the wire"
    _run(app, drive)


def test_a_message_not_sent_never_replaces_what_was_typed_since(attached_app):
    """The box holds new text: it stays, and the note says the message was not sent rather
    than promising it is back. MUTATION: say it is back in the box either way - red."""
    from vaf.cli.tui_app.service_bridge import BACK_IN_BOX, NOT_SENT
    from vaf.cli.tui_app.widgets import PromptBox
    app = attached_app.app

    async def drive(pilot):
        await pilot.pause()
        box = app.query_one("#promptbox", PromptBox)
        box.text = "typed since"
        app._unsent("the first message", "")
        assert await _settle(pilot, lambda: any(NOT_SENT in n for n in _notes(app)))
        assert box.text == "typed since"
        assert not any(BACK_IN_BOX in n for n in _notes(app))
    _run(app, drive)


def test_the_voice_key_opens_no_overlay(attached_app, monkeypatch):
    """MUTATION: drop the check in `action_voice` (the overlay flashes) - red."""
    from vaf.cli.tui_app.screens import VoiceScreen
    app = attached_app.app
    pushed = []
    real_push = type(app).push_screen
    monkeypatch.setattr(type(app), "push_screen",
                        lambda self, screen, *a, **k: (pushed.append(screen),
                                                       real_push(self, screen, *a, **k))[1])

    async def drive(pilot):
        await pilot.pause()
        app.action_voice()
        await pilot.pause()
    _run(app, drive)
    assert not any(isinstance(s, VoiceScreen) for s in pushed)


def test_the_saved_setting_is_said_where_the_person_looks(attached_app, monkeypatch):
    """The Settings modal covers the transcript: the note is a toast too."""
    from vaf.cli.tui_app.screens import SettingsScreen
    from vaf.cli.tui_app.service_bridge import SNAPSHOT_SAVED_NOTE
    app = attached_app.app
    toasts = []
    monkeypatch.setattr(type(app), "notify", lambda self, message, **k: toasts.append(message))

    async def drive(pilot):
        await pilot.pause()
        SettingsScreen._sync_live_agent(SimpleNamespace(app=app, _AGENT_SNAPSHOT_KEYS=(
            "persist_server",)), "persist_server", True)
        await pilot.pause()
    _run(app, drive)
    assert toasts == [SNAPSHOT_SAVED_NOTE]


def test_an_app_asked_to_exit_before_its_loop_ran_exits_at_mount(attached_app, monkeypatch):
    """A signal between the build and the loop sets `exit_requested`; the mount honours it.
    MUTATION: drop the check in `on_mount` - red."""
    app = attached_app.app
    exits = []
    real_exit = type(app).exit
    monkeypatch.setattr(type(app), "exit", lambda self, *a, **k: (exits.append(1),
                                                                    real_exit(self, *a, **k))[1])
    app.exit_requested = True

    async def drive(pilot):
        await pilot.pause()
    _run(app, drive)
    assert exits


def test_the_boot_hands_its_bridge_to_the_guard(boot):
    """From the boot's return on, a signal is only recorded and the caller's teardown ends
    the token: the guard must know the bridge before the caller does. MUTATION: return the
    bridge without handing it over - red."""
    from vaf.cli.tui_app import service_bridge as sb
    guard = SimpleNamespace(bridge=None)
    bridge = sb.boot_service_bridge(Recorder(), "vaf", None, guard=guard)
    try:
        assert guard.bridge is bridge
    finally:
        bridge.shutdown()


def test_an_empty_chat_the_terminal_knows_is_never_the_new_chat(boot):
    """While a new chat is asked for, an answer for an empty chat that was already on the list
    (not the answer of any switch) is not taken for it; the new chat's own answer is. MUTATION:
    take any empty chat not on screen for the new one - red."""
    empty = "web_chat-empty-0003"
    boot.service.chats[empty] = []
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.request_session_list()
    assert _until(lambda: any(r["id"] == empty for r in bridge.list_sessions()))
    boot.service.silent.add("new_session")
    bridge.new_session()
    boot.service.push({"type": "history_update", "sessionId": empty, "messages": []})
    boot.service.push({"type": "history_update", "sessionId": "web_chat-made-0007",
                       "messages": []})
    assert _until(lambda: bridge.session.id == "web_chat-made-0007")
    assert empty not in bridge._husks
