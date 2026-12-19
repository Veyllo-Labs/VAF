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
    assert _until(lambda: events.of("session_switched"))
    assert bridge.session.id == other
    assert events.of("transcript_replay")[-1] == ([("user", "older", "")], True)

    bridge.new_session()
    assert _until(lambda: bridge.session.id == boot.service.new_id)

    bridge.rename_session(other, "  Trip   plans ")
    assert boot.service.sent[-1] == {"type": "rename_session", "id": other,
                                     "newName": "Trip plans"}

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
    assert _until(lambda: bridge.session.id == CHAT)
    assert {"type": "delete_session", "id": made} in boot.service.sent


# ── what has no wire equivalent yet ────────────────────────────────────────────────

_IMPLEMENTED = {
    "agent", "answer_gate", "begin_stopping", "busy", "cancel_listen", "delete_session",
    "describe_session", "drain_tick", "farewell", "history", "load_session", "new_session",
    "on_console_event", "queue_tick", "refresh_context", "rename_session",
    "request_session_list", "request_transcript_replay", "session", "shutdown",
    "submit_turn", "tasks_snapshot",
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


@pytest.mark.parametrize("member", sorted(_UNPORTED))
def test_unported_members_answer_the_note(boot, member):
    """MUTATION: let one member raise something else, or do nothing silently - red."""
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE, AttachedUnavailable
    bridge, events = boot.run(CHAT)
    sent_before = list(boot.service.sent)
    try:
        getattr(bridge, member)(*_UNPORTED[member])
    except AttachedUnavailable as exc:
        assert str(exc) == ATTACH_NOTE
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
    assert ("idle", "") in events.of("presence") and not bridge.busy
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
    """MUTATION: remove the None check in `action_tools` (the tool screen opens for no
    agent) or in the settings write - red."""
    from vaf.cli.tui_app.screens import SettingsScreen, ToolsScreen
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE
    app = attached_app.app

    async def drive(pilot):
        app.action_tools()
        await pilot.pause()
        assert not isinstance(app.screen, ToolsScreen)
        SettingsScreen._sync_live_agent(SimpleNamespace(app=app, _AGENT_SNAPSHOT_KEYS=(
            "persist_server",)), "persist_server", True)
        assert await _settle(pilot, lambda: sum(ATTACH_NOTE in n for n in _notes(app)) == 2)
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
    from vaf.cli.tui_app.service_bridge import ATTACH_NOTE
    from vaf.cli.tui_app.widgets import UserMessage
    app = attached_app.app

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1)
        app._cmd_clear([])
        assert await _settle(pilot, lambda: any(ATTACH_NOTE in n for n in _notes(app)))
        assert len(app.query(UserMessage)) == 1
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
