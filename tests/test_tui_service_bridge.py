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
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from attach_harness import FakeService, Recorder

ROOT = Path(__file__).resolve().parents[1]
CHAT = "web_chat-attached-0001"


def _until(pred, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


@pytest.fixture
def boot(monkeypatch):
    """`boot_service_bridge` with the door open, a token that records its end and a
    `FakeService` behind the socket. `running`: what a search for the service finds, nothing
    until a test says so, and never the one of this machine; `looked`: the ports asked for
    whether it listens there; `tokens`: what each connection was opened with."""
    import vaf.cli.gate as gate
    import vaf.core.instance as instance
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.harness import ws_client

    state = SimpleNamespace(ended=0, minted=0, door=0, mic=[], running=None, looked=[], tokens=[],
                            refuses=None, serving=instance.SERVING, service=FakeService(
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
    # The start's microphone check, with what had happened by then: no test opens a device.
    monkeypatch.setattr(sb, "check_microphone",
                        lambda ui: state.mic.append((state.door, state.minted)))

    def _connect(cls, token, **k):
        if state.refuses is not None:
            raise state.refuses
        if k.get("look") is not None:
            k["look"]()                     # the port has answered, nothing is sent yet
        state.tokens.append((token, k.get("base")))
        return state.service
    monkeypatch.setattr(ws_client.ServiceSocket, "connect", classmethod(_connect))
    monkeypatch.setattr(instance, "find_service", lambda: state.running)
    monkeypatch.setattr(instance, "wait_until_serving", lambda service, port, **k: (
        state.looked.append((service.pid, port)), state.serving)[1])
    monkeypatch.setattr(sb, "_has_file", lambda sid: sid in state.service.chats)
    monkeypatch.setattr(sb, "SAY_LOST_S", 0.0)          # its own test: test_the_pauses
    monkeypatch.setattr(sb, "RETRY_S", 0.02)
    monkeypatch.setattr(sb, "RETRY_LONG_S", 0.02)
    bridges = []

    def run(session_id=None, events=None):
        events = events or Recorder()
        bridge = sb.boot_service_bridge(events, "vaf", session_id, service=state.running)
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


@pytest.mark.parametrize("how, said", [
    ("refused", "refused to open chat"), ("gone", "does not exist any more"),
    ("failed", "VAF's log usually names the reason")])
def test_a_chat_that_cannot_be_opened_exits_before_screen(boot, how, said):
    """A chat the account may not open, one that is gone and one the service cannot read each
    end the boot at once (exit 1), with the reason, and the token. MEASURED BEFORE: only the
    first did, the others after ten seconds and without a reason. MUTATION: continue on
    `access_denied`; wait on for any other code - red."""
    if how == "gone":
        boot.service.chats.pop(CHAT, None)
    else:
        (boot.service.denied if how == "refused" else boot.service.unloadable).add(CHAT)
    with pytest.raises(SystemExit) as caught:
        boot.run(CHAT)
    assert caught.value.code == 1 and boot.ended == 1
    assert boot.service.closed.is_set()
    # A wait that ran out names no reason, only that the chat did not open.
    assert said in caught.value.reason and "Chat 0001" in caught.value.reason
    # An agent in this terminal is no way out: VAF runs, only this chat does not open.
    assert caught.value.about_chat is True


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
    client_id = chat[0].pop("client_id")
    assert str(uuid.UUID(client_id)) == client_id
    assert chat == [{"type": "chat", "content": "hello there", "sessionId": boot.service.new_id,
                     "workFolder": os.getcwd()}]
    assert bridge.busy and events.of("turn_started") == [("hello there",)]


def _sent_chat(boot):
    return [f for f in boot.service.sent if f["type"] == "chat"][-1]


def test_a_message_carries_its_folder_and_its_files(boot, tmp_path, monkeypatch):
    """The line goes out as typed, with the folder the terminal was started in and the text of
    the file it names, read here. MUTATION: send the expanded text as `content`; leave out
    either field - red."""
    (tmp_path / "note.txt").write_text("the file's words", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    assert bridge.submit_turn("read @note.txt and @missing.txt")
    sent = _sent_chat(boot)
    assert sent["content"] == bridge.history[-1][1] == "read @note.txt and @missing.txt"
    assert sent["atFiles"] == [{"path": "note.txt", "content": "the file's words"}]
    assert sent["workFolder"] == os.getcwd()
    assert [n for n in events.of("event_note") if "Failed to attach missing.txt" in n[1]]
    assert bridge.submit_turn("nothing attached") and "atFiles" not in _sent_chat(boot)
    assert events.of("system_note") == []


def test_an_older_service_gets_the_expanded_text(boot, tmp_path, monkeypatch):
    """A service that names no `chatFields` would drop both fields without a word: the agent
    still gets the file, no folder is sent, and the terminal says once what helps. MUTATION:
    ignore `chatFields` - red."""
    from vaf.cli.tui_app.service_bridge import OLDER_SERVICE_NOTE
    from vaf.core.at_files import inline_at_files
    (tmp_path / "note.txt").write_text("the file's words", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    boot.service.legacy = True
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for _ in range(2):
        bridge.request_transcript_replay()
        bridge.submit_turn("read @note.txt")
    sent = _sent_chat(boot)
    assert sent["content"] == inline_at_files("read @note.txt", {"note.txt": "the file's words"})
    assert "atFiles" not in sent and "workFolder" not in sent
    assert events.of("system_note") == [(OLDER_SERVICE_NOTE,)]
    names = [c[0] for c in events.calls]
    assert names.index("transcript_replay") < names.index("system_note"), "below the chat"


@pytest.mark.parametrize("folder, why", [("", "it does not exist"),
                                         ("/srv/a\nb", "characters that cannot be shown")])
def test_a_folder_the_agent_cannot_work_in_is_said_once(boot, monkeypatch, folder, why):
    """MUTATION: send the folder without judging it - red."""
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "start_folder", lambda: folder)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.request_transcript_replay()
    bridge.submit_turn("hello")
    [(note,)] = events.of("system_note")
    assert why in note and "full paths" in note and "another folder" in note
    assert _sent_chat(boot)["workFolder"] == "", "the agent is to learn it as well"


def test_files_too_large_to_send_stay_with_the_person(boot, tmp_path, monkeypatch):
    """The message is not sent and comes back into the box. MUTATION: drop the check - red."""
    from vaf.cli.tui_app.service_bridge import FILES_TOO_LARGE_NOTE
    from vaf.core import at_files
    monkeypatch.setattr(at_files, "AT_FILES_LIMIT", 1000)
    (tmp_path / "big.txt").write_text("x" * 600, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    bridge, events = boot.run(CHAT)
    assert bridge.submit_turn("@big.txt @big.txt") is False
    assert not [f for f in boot.service.sent if f["type"] == "chat"] and not bridge.busy
    assert events.of("system_note") == [(FILES_TOO_LARGE_NOTE,)]
    assert bridge.submit_turn("@big.txt")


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

@pytest.mark.parametrize("offers, trusts, shown", [
    (True, True, "/srv/typed-in"), (False, True, ""), (True, False, "")])
def test_the_gate_names_the_folder_always_trusts(boot, offers, trusts, shown):
    """The question can be of a browser's turn, which works in another folder than this
    terminal: the one named is the question's. MUTATION: hand over the terminal's folder, or
    the question's when "always" would not trust it - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.push({"type": "gate_required", "sessionId": CHAT, "gate_id": "g-8",
                       "tool": "host_bash", "reason": "runs on the host", "args_preview": "ls",
                       "cwd": "/srv/typed-in", "offer_standing": offers,
                       "always_trusts_folder": trusts})
    assert _until(lambda: events.of("gate_required"))
    i = [c[0] for c in events.calls].index("gate_required")
    assert events.kwargs[i]["folder"] == shown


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
    assert events.kwargs[i] == {"offer_standing": False, "trusts_folder": False, "folder": "",
                                "question": (CHAT, "g-7")}
    bridge.answer_gate("once", events.kwargs[i]["question"])
    assert boot.service.sent[-1] == {"type": "gate_response", "decision": "allow_once",
                                     "gate_id": "g-7", "sessionId": CHAT}
    boot.service.push({"type": "gate_decision", "sessionId": CHAT, "gate_id": "g-7",
                       "decision": "allow_once"})
    boot.service.push({"type": "gate_expired", "sessionId": CHAT, "gate_id": "g-old"})
    assert _until(lambda: events.of("system_note"))
    assert events.of("gate_decision")[0] == ("allow_once", "g-7")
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


# ── what this terminal does not do ─────────────────────────────────────────────────

_IMPLEMENTED = {
    "agent", "answer_gate", "apply_provider_change", "begin_stopping", "busy", "cancel_listen",
    "clear_conversation",
    "delete_session", "describe_session", "drain_tick", "export_session", "farewell",
    "history", "list_sessions", "listen_voice", "load_session", "new_session", "on_console_event",
    "command_question", "command_refusal", "queue_tick", "refresh_context", "rename_session",
    "repair_stack",
    "request_session_list", "request_transcript_replay", "save_service_setting", "session",
    "show_tools", "shutdown", "start_notes", "stop_turn", "submit_turn", "tasks_snapshot", "undo_last_change",
}
_ENGINE = ("Not from this terminal yet. Switch the engine or the local model in the browser: "
           "Settings, AI & Model.")
_CONTEXT = ("Not from this terminal yet. The browser shows it: open this chat there and click "
            "the tokens line at the message box.")
_RESTORE = ("Not from this terminal yet. The service keeps every message of this chat, but once "
            "the context was shortened, the agent goes on with the shortened one.")
_HALT = "Nothing speaks in this terminal while it is attached to the VAF service."
# The member, a call of it, and the sentence it answers.
_UNPORTED = {
    "apply_engine": (("vllm",), _ENGINE),
    "apply_local_model": (("model.gguf",), _ENGINE), "engine_state": ((), _ENGINE),
    "list_local_models": ((), _ENGINE), "restore_context": ((), _RESTORE),
    "show_context": ((), _CONTEXT), "stop_speech": ((), _HALT),
}
_REFUSED_WORDS = {"context": _CONTEXT, "restore": _RESTORE, "halt": _HALT}


def _members_the_app_calls():
    """The same measure as the split: every `bridge.<member>` the app and its screens use."""
    found = set()
    for name in ("app.py", "screens.py"):
        text = (ROOT / "vaf" / "cli" / "tui_app" / name).read_text(encoding="utf-8")
        found |= set(re.findall(r"(?<![A-Za-z0-9])_bridge\.([a-zA-Z_]+)", text))
        found |= set(re.findall(r"\bbridge\.([a-zA-Z_]+)", text))
    return found


def test_every_member_the_app_calls_is_classified():
    """A member the app starts to call must be decided here: implemented, or answering its
    sentence."""
    unknown = _members_the_app_calls() - _IMPLEMENTED - set(_UNPORTED) - {"on_sink_event"}
    assert unknown == set(), f"classify these bridge members: {sorted(unknown)}"


# The queries whose callers render the answer and catch `AttachedUnavailable` (the Settings
# engine menu, the local model menu); every other member is called with no handler around it
# and must return normally.
_RAISES = {"engine_state", "list_local_models"}


@pytest.mark.parametrize("member", sorted(_UNPORTED))
def test_unported_members_answer_their_sentence(boot, member):
    """MUTATION: let one member raise, or do nothing silently; swap two sentences - red."""
    from vaf.cli.tui_app.service_bridge import AttachedUnavailable
    bridge, events = boot.run(CHAT)
    sent_before = list(boot.service.sent)
    args, sentence = _UNPORTED[member]
    if member in _RAISES:
        with pytest.raises(AttachedUnavailable) as caught:
            getattr(bridge, member)(*args)
        assert str(caught.value) == sentence
    else:
        getattr(bridge, member)(*args)
    assert events.of("system_note") == [(sentence,)]
    assert boot.service.sent == sent_before


def test_the_quiet_speech_stop_of_every_message_says_nothing(boot):
    bridge, events = boot.run(CHAT)
    bridge.stop_speech(announce=False)
    assert events.of("system_note") == []


# ── the connection ends ─────────────────────────────────────────────────────────────

def test_closed_connection_note_and_quit_ends_token(boot):
    """MUTATION: drop the reader's close handling; skip `end_session` after a close - red."""
    from vaf.cli.tui_app.service_bridge import CLOSED_NOTE, LOST_NOTE
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("one")
    boot.service.close()
    assert _until(lambda: (LOST_NOTE,) in events.of("system_note"))
    assert events.of("presence")[-1] == ("connecting", "") and not bridge.busy
    assert bridge.send_refusal() == CLOSED_NOTE
    sent_before = len(boot.service.sent)
    bridge.submit_turn("two")
    assert len(boot.service.sent) == sent_before
    assert events.of("system_note").count((CLOSED_NOTE,)) == 1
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


def _run(app, drive, size=(110, 32), limit=300):
    """`drive(pilot)` on the running app, at most `limit` seconds: an app that ended hangs a drive
    that waits for it."""
    import asyncio

    async def _go():
        async with app.run_test(size=size) as pilot:
            await asyncio.wait_for(drive(pilot), limit)
    asyncio.run(_go())


async def _settle(pilot, pred, timeout=30.0):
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


def test_start_notes_stand_below_the_conversation(attached_app):
    """What the start says is read in the app, once, below the opened chat. MUTATION: say it
    before the replay, or on every replay - red."""
    from vaf.cli.tui_app.widgets import AgentMessage, SystemNote
    app, bridge = attached_app.app, attached_app.bridge
    bridge.start_notes = ["the first line", "the second line"]

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(_notes(app)) == 2)
        assert _notes(app) == ["· the first line", "· the second line"]
        shown = [type(w) for w in app.transcript.children if isinstance(w, (AgentMessage, SystemNote))]
        assert shown == [AgentMessage, SystemNote, SystemNote]
        bridge.request_transcript_replay()
        await pilot.pause()
        assert len(_notes(app)) == 2
    _run(app, drive)


def test_restart_question(attached_app):
    """Attached, `restart` ends no reply, leaves the service alone, asks for the password and comes
    back to the chat, and says so. MUTATION: ask the registry's question; leave out the reply that
    runs - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.screens import ConfirmScreen
    app = attached_app.app

    async def drive(pilot):
        app.run_command(parse("/restart"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        asked = ("Restart only this terminal, not VAF? It asks for the password and opens this "
                 "chat again.")
        assert app.screen._question == asked
        app.pop_screen()
        app._send_user("a long task")
        app.run_command(parse("/restart"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert app.screen._question == asked + " The reply being written goes on."
        app.pop_screen()
        attached_app.bridge.session.messages.clear()
        assert "opens a new chat" in attached_app.bridge.command_question("restart")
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


def test_unavailable_commands_answer_before_any_question(attached_app):
    """Every command attached cannot do says its own sentence first: no confirmation question
    that promises an action, no picker, no "queued" line, nothing sent. The commands that ask
    first are classified: each is refused or works attached (`undo` is refused only while a
    reply runs: test_tui_local_commands; `model` too: test_tui_attached_switch). MUTATION: swap two sentences; refuse `repair` - red."""
    from vaf.cli.commands import COMMANDS, parse
    from vaf.cli.tui_app.screens import ConfirmScreen
    from vaf.cli.tui_app.service_bridge import ServiceBridge
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    assert ServiceBridge.unavailable_commands == _REFUSED_WORDS
    asking = {c.word for c in COMMANDS if c.confirm}
    assert asking - set(_REFUSED_WORDS) == {"clear", "repair", "restart", "undo"}, (
        "classify the commands that ask first")
    assert set(_REFUSED_WORDS) <= {c.word for c in COMMANDS}

    async def drive(pilot):
        await pilot.pause()
        bridge.submit_turn("keep me busy")             # a "queued" line would come now
        base = app.screen
        sent = len(service.sent)
        for word, sentence in _REFUSED_WORDS.items():
            app.run_command(parse(f"/{word}"))
            assert await _settle(pilot, lambda: sum(sentence in n for n in _notes(app))
                                 == 1), word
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
    bar reads connecting. MUTATION: drop the refusal check in `_send_user` - red."""
    from vaf.cli.tui_app.service_bridge import CLOSED_NOTE
    from vaf.cli.tui_app.widgets import PromptBox, TopBar, UserMessage
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1)
        service.close()
        assert await _settle(pilot, lambda: app.query_one("#topbar", TopBar).connecting)
        app._send_user("are you there?")
        assert await _settle(pilot, lambda: sum(CLOSED_NOTE in n for n in _notes(app)) == 1)
        assert len(app.query(UserMessage)) == 1
        assert app.query_one("#promptbox", PromptBox).text == "are you there?"
        assert "connecting" in app.query_one("#topbar", TopBar)._shown_left
    _run(app, drive)


def test_the_engine_menus_show_the_reason_and_promise_nothing(attached_app, monkeypatch):
    """No toast promising progress, no `after`, and the Settings engine menu shows the reason
    rather than "try again". MUTATION: drop the attached check in `switch_engine` /
    `choose_local_engine`; catch only Exception in `_load_engine_state` - red."""
    from vaf.cli.tui_app import screens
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
        assert holder._engine_state == _ENGINE
        assert await _settle(pilot, lambda: sum(_ENGINE in n for n in _notes(app)) == 3)
    _run(app, drive)
    assert toasts == [] and after == []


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
        asked = [k for c, k in zip(events.calls, events.kwargs) if c[0] == "gate_required"][-1]
        assert asked["question"][0] == sid
        bridge.answer_gate("once", asked["question"])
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
    assert [(m["role"], m["content"]) for m in made.messages] == [("user", "hello")]
    assert other.messages == []
    assert made.id not in bridge._husks
    assert list(bridge._unfinished) == [made.id] and len(bridge._unfinished[made.id]) == 1


def test_an_answer_names_the_question_and_the_chat_it_was_asked_in(boot):
    """Whatever chat this terminal has moved to since. MUTATION: send the chat on screen - red."""
    events = Recorder()
    bridge, _ = boot.run(CHAT, events=events)

    def _answer_now(*a, **k):
        bridge.session = SimpleNamespace(id="web_chat-other-0002", name="", messages=[])
        bridge.answer_gate("once", k["question"])
    events.gate_required = _answer_now
    bridge._on_frame({"type": "gate_required", "sessionId": CHAT, "gate_id": "g-new",
                      "tool": "host_bash", "reason": "r"})
    sent = [f for f in boot.service.sent if f["type"] == "gate_response"]
    assert [(f["gate_id"], f["sessionId"]) for f in sent] == [("g-new", CHAT)]


def test_the_boot_says_which_chat_it_waits_for(boot, capsys):
    boot.run(CHAT)
    assert f"Opening chat {CHAT} ..." in " ".join(capsys.readouterr().out.split())


# The token's lifecycle under signals: tests/test_attach_token_lifecycle.py.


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


def test_the_in_process_question_carries_its_chat_and_id():
    """MUTATION: leave out either - red."""
    from vaf.cli.tui_app.agent_bridge import AgentBridge
    events = Recorder()
    bridge = AgentBridge(SimpleNamespace(current_session_id=CHAT), SimpleNamespace(id=CHAT), None,
                         events)
    seen = []
    events.gate_required = lambda *a, **k: seen.append(k["question"])
    try:
        bridge.on_sink_event({"type": "gate_required", "gate_id": "g-in", "tool": "t",
                              "reason": "r"})
    finally:
        bridge._queue.put(None)
        bridge._worker.join(5)
    assert seen == [(CHAT, "g-in")]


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
    # The session first, the empty-chat record right after it: both are waited for.
    assert _until(lambda: bridge.session.id == made and made in bridge._husks)
    assert empty not in bridge._husks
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
    bridge.request_session_list()                     # the panel's list: the chat's title
    assert _until(lambda: any(r["id"] == other for r in bridge.list_sessions()))
    boot.service.silent.add("load_session")
    bridge.load_session(other)
    assert _until(lambda: bridge.send_refusal() == "")
    boot.service.push(boot.service.history(other))
    # The chat's title, not the start of its id: the person knows chats by their titles.
    assert _until(lambda: ('chat "Chat 0002" opened after all',) in events.of("system_note"))
    assert bridge.session.id == other


def test_a_refused_message_is_ended_whatever_was_sent_after_it(boot):
    """A message, then a list request, then the service's refusal of the message: the
    message's turn ends. MUTATION: give the refusal to the latest frame sent - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("chat")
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
    assert _until(lambda: any("cannot open chat" in n[1]
                              for n in events.of("event_note")))
    assert bridge.busy and bridge.send_refusal() == ""


def _denied(command=None):
    frame = {"type": "error", "code": "access_denied", "message": "Access denied"}
    if command is not None:
        frame["command"] = command
    return frame


def _session_notes(events, text):
    return [n for n in events.of("event_note") if text in n[1]]


def test_refused_message_with_command_is_the_messages(boot):
    """A message and a load wait; a refusal that names `chat` ends the message's turn and
    leaves the load waiting, whatever else waits. MUTATION: ignore `command` (the oldest
    load, rename or delete guess gives the message's refusal to the load) - red."""
    from vaf.cli.tui_app.service_bridge import SWITCHING_NOTE
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.update(("load_session", "chat"))
    bridge.submit_turn("hello")
    bridge.load_session("web_chat-foreign-0008")
    boot.service.push(_denied("chat"))
    assert _until(lambda: _session_notes(events, "refused that message"))
    assert not bridge.busy
    assert bridge.send_refusal() == SWITCHING_NOTE
    assert not _session_notes(events, "cannot open")


def test_refused_load_with_command_is_the_oldest_load(boot):
    """A message waits behind two deletes and a load: each refusal goes to the oldest request
    of the kind it names, the message keeps running. MUTATION: take the newest of the kind
    instead of the oldest - red."""
    first, second = "web_chat-first-0011", "web_chat-second-0012"
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("load_session")
    bridge.submit_turn("hello")
    bridge.delete_session(first)
    bridge.delete_session(second)
    bridge.load_session("web_chat-foreign-0008")
    boot.service.push(_denied("delete_session"))
    assert _until(lambda: _session_notes(events, "cannot delete"))
    assert _session_notes(events, "cannot delete") == [
        ("Session", f"cannot delete {first[:12]}: this account may not delete it", "warning")]
    boot.service.push(_denied("load_session"))
    assert _until(lambda: _session_notes(events, "cannot open chat"))
    boot.service.push(_denied("delete_session"))
    assert _until(lambda: len(_session_notes(events, "cannot delete")) == 2)
    assert _session_notes(events, "cannot delete")[1][1].startswith(f"cannot delete {second[:12]}")
    assert bridge.busy and bridge.send_refusal() == ""


def test_refused_stop_and_gate_name_themselves(boot):
    """A refused stop says so and may be sent again; a refused `gate_response` says the gate
    note; neither ends the running message. MUTATION: drop the `stop` or the `gate` branch;
    keep the chat in the stops sent - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("hello")
    boot.service.denied.add(CHAT)
    bridge.stop_turn()
    assert _until(lambda: _session_notes(events, "refused to stop this chat"))
    assert _session_notes(events, "refused to stop") == [
        ("Session", "the VAF service refused to stop this chat for this account", "warning")]
    assert bridge.busy
    bridge.stop_turn()
    assert boot.service.sent_types().count("stop_generation") == 2
    assert events.of("presence").count(("stopping", "")) == 2
    assert _until(lambda: len(_session_notes(events, "refused to stop")) == 2)
    boot.service.push(_denied("gate_response"))
    assert _until(lambda: _session_notes(events, "refused that answer"))
    assert _session_notes(events, "refused that answer") == [
        ("Session", "the VAF service refused that answer for this account", "error")]
    assert bridge.busy


def test_unknown_command_consumes_nothing(boot):
    """A refusal naming a type this bridge never sends takes no request: the message and the
    delete still get their own refusals after it. MUTATION: consume an outstanding request
    for an unknown `command` - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("chat")
    bridge.submit_turn("hello")
    bridge.delete_session("web_chat-first-0011")
    boot.service.push(_denied("set_sidebar_documents"))
    assert _until(lambda: _session_notes(events, "refused that for this account"))
    assert bridge.busy
    boot.service.push(_denied("chat"))
    assert _until(lambda: _session_notes(events, "refused that message"))
    assert not bridge.busy
    boot.service.push(_denied("delete_session"))
    assert _until(lambda: _session_notes(events, "cannot delete web_chat-fir"))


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



# ── after round 2: the chat on screen, one rename, the refusal of an expired load ─────

def test_a_message_goes_only_to_the_chat_on_screen(boot, monkeypatch):
    """The bridge has moved to another chat the screen does not show yet (a late switch's
    answer), or moves while the message's files are read: the message is not sent, and the
    app gets it back. MUTATION: send to whatever chat the bridge holds - red."""
    from vaf.cli.tui_app.service_bridge import CHAT_CHANGED_NOTE
    from vaf.core import at_files
    bridge, events = boot.run(CHAT)
    other = SimpleNamespace(id="web_chat-other-0002", name="", messages=[])
    bridge.session = other                          # held, not shown yet
    assert bridge.submit_turn("to A") is False
    assert not [f for f in boot.service.sent if f["type"] == "chat"]
    bridge.session = SimpleNamespace(id=CHAT, name="", messages=[])
    monkeypatch.setattr(at_files, "read_at_files",
                        lambda text, on_error=None: (setattr(bridge, "session", other), {})[1])
    assert bridge.submit_turn("read @x") is False
    assert not [f for f in boot.service.sent if f["type"] == "chat"]
    assert events.of("system_note").count((CHAT_CHANGED_NOTE,)) == 2
    assert not bridge.busy


@pytest.mark.parametrize("legacy", [False, True], ids=["command", "no-command"])
def test_an_expired_load_does_not_take_a_later_refusal(boot, monkeypatch, legacy):
    """A chat the service cannot load gets no answer; its wait runs out. A later load of a
    chat this account may not open is refused: the refusal is that load's, named by its
    `command` or, from a service older than that field, by the oldest-request order.
    MUTATION: keep the expired load's ask; delete the fallback for a frame without
    `command` - red."""
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "OPEN_TIMEOUT_S", 0.05)
    boot.service.legacy = legacy
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("load_session")
    bridge.load_session("web_chat-gone-0004")
    assert _until(lambda: bridge.send_refusal() == "")
    boot.service.silent.discard("load_session")
    boot.service.denied.add("web_chat-foreign-0008")
    bridge.load_session("web_chat-foreign-0008")
    assert _until(lambda: any("cannot open chat" in n[1]
                              for n in events.of("event_note")))
    assert bridge.send_refusal() == ""


def test_one_rename_at_a_time(boot):
    """The confirmation is a chat list, which names no request. MUTATION: let a second rename
    replace the first one's record - red."""
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("rename_session")
    bridge.rename_session(CHAT, "First")
    bridge.rename_session(CHAT, "Second")
    assert [f["newName"] for f in boot.service.sent if f["type"] == "rename_session"] == ["First"]
    assert any("still renaming" in n[1] for n in events.of("event_note"))


def test_a_queued_note_only_for_a_message_on_its_way(attached_app):
    """MUTATION: say "queued" before the send - red."""
    from vaf.cli.tui_app.widgets import UserMessage
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1)
        bridge.submit_turn("a turn runs")
        service.send_fails = True
        app._send_user("this one fails")
        await pilot.pause()
        assert not any("queued" in n for n in _notes(app))
    _run(app, drive)


def test_a_failed_send_leaves_no_reply_running(boot):
    """That the connection is over is the reader's to find. MUTATION: leave the presence at
    "thinking" when the send fails - red."""
    bridge, events = boot.run(CHAT)
    boot.service.send_fails = True
    assert bridge.submit_turn("hello") is False
    assert events.of("presence")[-1] == ("idle", "") and not bridge._closed


def test_an_answer_a_load_waits_for_is_never_the_new_chat(boot, monkeypatch):
    """A new chat was asked for and its wait ran out; then an empty chat the terminal did not
    know was loaded. That chat's answer is the load's, not the new chat's. MUTATION: drop the
    check against the chats loads wait for - red."""
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "OPEN_TIMEOUT_S", 0.05)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent |= {"new_session", "load_session"}
    bridge.new_session()
    assert _until(lambda: bridge.send_refusal() == "")
    bridge.load_session("web_chat-unlisted-0009")
    boot.service.push({"type": "history_update", "sessionId": "web_chat-unlisted-0009",
                       "messages": []})
    assert _until(lambda: bridge.session.id == "web_chat-unlisted-0009")
    assert "web_chat-unlisted-0009" not in bridge._husks



def test_a_chat_that_did_not_open_is_named_by_its_title():
    from vaf.cli.tui_app.service_bridge import _not_opened
    assert _not_opened("web_chat-x-0001", "Trip plans").startswith(
        'The VAF service did not open chat "Trip plans".')
    assert "web_chat-x-0001" in _not_opened("web_chat-x-0001")
