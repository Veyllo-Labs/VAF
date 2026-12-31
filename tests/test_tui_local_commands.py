# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a terminal does itself, whoever runs the agent (vaf/cli/tui_app/local_commands.py).

Voice input, `repair`, `undo`, `export` and the sub-agent tasks line need no agent: they work
on this machine's stores and devices. Both bridges inherit them, so most tests here run once
per lane: `AgentBridge` (the agent in this process) and `ServiceBridge` (attached to the
service, `attach_harness.FakeService`). No microphone, no Docker, no real home. Each test
names the mutation it catches.
"""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from attach_harness import Recorder, press
from test_tui_service_bridge import (  # noqa: F401 (the fixtures)
    CHAT, _notes, _run, _settle, _start, _until, attached_app, boot, live_service)

ROOT = Path(__file__).resolve().parents[1]


class _Agent:
    """What `AgentBridge` touches of an agent in these tests."""
    current_session_id = CHAT
    tools: dict = {}

    def get_token_usage(self):
        return 1, 2

    def set_event_sink(self, sink):
        pass

    def shutdown(self):
        pass


def _in_process(events):
    from vaf.cli.tui_app.agent_bridge import AgentBridge
    return AgentBridge(_Agent(), SimpleNamespace(id=CHAT, name="", messages=[]), None, events)


@pytest.fixture(params=["in process", "attached"])
def lane(request, boot):  # noqa: F811
    """A bridge of either lane with a recorder: what `LocalCommands` does is the same."""
    if request.param == "attached":
        bridge, events = boot.run(CHAT)
        yield SimpleNamespace(bridge=bridge, events=events, service=boot.service)
        return
    events = Recorder()
    bridge = _in_process(events)
    yield SimpleNamespace(bridge=bridge, events=events, service=None)
    bridge.shutdown()


# ── repair ──────────────────────────────────────────────────────────────────────────

@pytest.fixture
def stack(monkeypatch):
    """`repair_service_stack` as a stand-in that waits for `go`: no Docker is asked."""
    import vaf.core.service_health as health
    state = SimpleNamespace(runs=0, go=threading.Event(), result={
        "ok": True, "degraded": [], "status_after": {"docker": {"available": True},
                                                      "stack_root": "/stack"}})

    def _repair(progress=None, **_k):
        state.runs += 1
        progress({"step": "memory", "ok": True, "message": "started"})
        assert state.go.wait(5)
        return state.result
    monkeypatch.setattr(health, "repair_service_stack", _repair)
    yield state
    state.go.set()


def test_repair_runs_here_once(lane, stack):
    """Each step is a note as it finishes, a second repair is refused while the first runs,
    and a third may start after it. MUTATION: drop the single-run flag - red."""
    bridge, events = lane.bridge, lane.events
    bridge.repair_stack()
    assert _until(lambda: ("[ok] memory: started",) in events.of("system_note"))
    bridge.repair_stack()
    assert ("Repair", "a repair is already running", "warning") in events.of("event_note")
    stack.go.set()
    assert _until(lambda: ("Repair", "the service stack is healthy", "success")
                  in events.of("event_note"))
    assert events.of("system_note") == [("checking the Docker services...",),
                                        ("[ok] memory: started",), ("Docker: reachable",)]
    assert stack.runs == 1
    assert _until(lambda: not bridge._repair_running)
    bridge.repair_stack()
    assert _until(lambda: stack.runs == 2)


# ── undo ────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def folder(tmp_path, monkeypatch):
    """The folder the terminal was started in, with one tracked and then changed file."""
    from vaf.core.snapshot import Snapshot
    work = tmp_path / "project"
    work.mkdir()
    monkeypatch.chdir(work)
    (work / "a.py").write_text("before", encoding="utf-8")
    assert Snapshot().track()
    (work / "a.py").write_text("after", encoding="utf-8")
    return work


def test_undo_acts_in_the_terminals_folder(lane, folder):
    """The real snapshot store, no agent asked; attached, the note names the folder, which is
    not the service's. MUTATION: hand `Snapshot` another folder; drop `_undo_place` - red."""
    where = f" in {folder}" if lane.service else ""
    lane.bridge.undo_last_change()
    assert _until(lambda: (f"rolled back to the last snapshot{where} (1 file)",)
                  in lane.events.of("system_note"))
    assert (folder / "a.py").read_text(encoding="utf-8") == "before"


def test_undo_names_what_it_left_alone_and_what_it_refused(lane, folder):
    """The snapshot's own sentence instead of the success line, and the folder before it when
    attached. MUTATION: drop the look at `problem` - red."""
    import json
    where = f"in {folder}: " if lane.service else ""
    store = folder / ".vaf" / "snapshots"
    listed = next(store.glob("*/metadata.json"))
    # The same sign for the terminal in one character: Windows allows no ESC in a file name.
    sign = "\x9b" if os.name == "nt" else "\x1b["
    listed.write_text(json.dumps({"files": ["a.py", f"gone[red]{sign}2J.py"]}), encoding="utf-8")
    lane.bridge.undo_last_change()
    told = "Restored 1 file. Left alone: `gone[red].py` (not in the snapshot)."
    assert _until(lambda: ("Undo", f"{where}{told}", "warning")
                  in lane.events.of("event_note"))
    assert (folder / "a.py").read_text(encoding="utf-8") == "before"
    (folder / "a.py").write_text("after", encoding="utf-8")
    listed.write_text(json.dumps({"files": ["a.py", "../a.py"]}), encoding="utf-8")
    lane.bridge.undo_last_change()
    told = ("Nothing was restored: the snapshot list in this folder is damaged or was not "
            "written by VAF (`../a.py`).")
    assert _until(lambda: ("Undo", f"{where}{told}", "warning")
                  in lane.events.of("event_note"))
    assert (folder / "a.py").read_text(encoding="utf-8") == "after"
    assert not any("rolled back" in str(note) for note in lane.events.of("system_note"))


def test_undo_in_a_git_project_names_the_commit(lane, tmp_path, monkeypatch):
    """MUTATION: drop `came_back` from the note - red."""
    import shutil
    import subprocess
    from vaf.core.snapshot import Snapshot
    if shutil.which("git") is None:
        pytest.skip("needs git")
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    for args in (["init", "-q"], ["config", "user.name", "T"],
                 ["config", "user.email", "t@example.org"], ["config", "maintenance.auto", "false"]):
        subprocess.run(["git", *args], cwd=work, check=True, capture_output=True)
    (work / "a.py").write_text("before", encoding="utf-8")
    commit = Snapshot().track()
    (work / "a.py").write_text("after", encoding="utf-8")
    where = f" in {work}" if lane.service else ""
    lane.bridge.undo_last_change()
    assert _until(lambda: (f"rolled back to the last snapshot{where} (git put the project's "
                           f"files back to commit {commit})",) in lane.events.of("system_note"))
    assert (work / "a.py").read_text(encoding="utf-8") == "before"


def test_undo_with_no_snapshot_says_so(lane, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    where = f" in {tmp_path}" if lane.service else ""
    lane.bridge.undo_last_change()
    assert _until(lambda: ("Undo", f"no snapshot available{where}", "warning")
                  in lane.events.of("event_note"))


# ── voice ───────────────────────────────────────────────────────────────────────────

@pytest.fixture
def microphone(monkeypatch):
    """The speech module as a stand-in: `listen` returns `text` once `spoken` is set."""
    state = SimpleNamespace(text="turn on the light", spoken=threading.Event(), heard=0,
                            enabled=True, narrate="", capture=True, ended=threading.Event())

    def _listen(timeout=10, on_state=None, should_stop=None, **_k):
        state.heard += 1
        on_state("recording", 0, 300)
        while not state.spoken.wait(0.02):
            if should_stop():
                state.ended.set()
                return None
        if state.narrate:
            from vaf.core.narration import Narration
            Narration.error(state.narrate)
            return None
        return state.text
    manager = SimpleNamespace(is_stt_enabled=lambda: state.enabled, stop=lambda: None,
                              ensure_stt_capture=lambda: state.capture, listen=_listen)
    monkeypatch.setitem(sys.modules, "vaf.core.speech",
                        SimpleNamespace(get_speech_manager=lambda: manager))
    yield state
    state.spoken.set()


def _chat_frames(service):
    return [f["content"] for f in service.sent if f["type"] == "chat"]


def _users(app):
    from vaf.cli.tui_app.widgets import UserMessage
    return len(app.query(UserMessage))


async def _recording(app, pilot, microphone):
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.screens import VoiceScreen
    assert await _settle(pilot, lambda: _users(app) == 1)       # the chat's own message
    app.run_command(parse("l"))
    assert await _settle(pilot, lambda: isinstance(app.screen, VoiceScreen)
                         and microphone.heard == 1)


def test_attached_voice_is_sent_like_a_typed_message(attached_app, microphone):  # noqa: F811
    """The overlay is up while the terminal records; the text goes out as one `chat` frame,
    with its "You" bubble. MUTATION: submit from the capture thread - red (no bubble)."""
    from vaf.cli.tui_app.screens import VoiceScreen
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        await _recording(app, pilot, microphone)
        microphone.spoken.set()
        assert await _settle(pilot, lambda: _chat_frames(service) == ["turn on the light"])
        assert await _settle(pilot, lambda: _users(app) == 2)
        assert not isinstance(app.screen, VoiceScreen)
    _run(app, drive)
    assert _chat_frames(service) == ["turn on the light"]


def test_attached_voice_with_review_lands_in_the_box(attached_app, microphone,  # noqa: F811
                                                     monkeypatch):
    """MUTATION: ignore `ux_voice_review` - red."""
    from vaf.cli.tui_app.widgets import PromptBox
    from vaf.core.config import Config
    app, service = attached_app.app, attached_app.service
    real = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, *a, **kw: True if k == "ux_voice_review" else real(cls, k, *a, **kw)))

    async def drive(pilot):
        await _recording(app, pilot, microphone)
        microphone.spoken.set()
        box = app.query_one("#promptbox", PromptBox)
        assert await _settle(pilot, lambda: box.text == "turn on the light")
        assert _users(app) == 1
    _run(app, drive)
    assert _chat_frames(service) == []


def test_attached_voice_esc_sends_nothing(attached_app, microphone):  # noqa: F811
    """MUTATION: keep the capture running when the overlay closes - red."""
    app, service, bridge = attached_app.app, attached_app.service, attached_app.bridge

    async def drive(pilot):
        await _recording(app, pilot, microphone)
        await pilot.press("escape")
        assert await _settle(pilot, lambda: bridge._listen_stop is None)
        microphone.spoken.set()
        await pilot.pause()
        assert _users(app) == 1
    _run(app, drive)
    assert _chat_frames(service) == []


def test_attached_voice_switched_off_says_where(attached_app, microphone):  # noqa: F811
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.widgets import EventNote
    app = attached_app.app
    microphone.enabled = microphone.capture = False

    async def drive(pilot):
        await pilot.pause()
        app.run_command(parse("/listen"))
        assert await _settle(pilot, lambda: any(
            "Speech input is disabled" in str(n.render()) for n in app.query(EventNote)))
    _run(app, drive)
    assert microphone.heard == 0


def test_voice_after_the_connection_ended_returns_the_text(attached_app,  # noqa: F811
                                                           microphone):
    """What was said while the connection ended is in the input box, not shown as sent.
    MUTATION: send without `_send_user` - red."""
    from vaf.cli.tui_app.widgets import PromptBox
    app, service, bridge = attached_app.app, attached_app.service, attached_app.bridge

    async def drive(pilot):
        await _recording(app, pilot, microphone)
        service.close()
        assert await _settle(pilot, lambda: bridge._closed)
        microphone.spoken.set()
        box = app.query_one("#promptbox", PromptBox)
        assert await _settle(pilot, lambda: box.text == "turn on the light")
        assert _users(app) == 1
    _run(app, drive)
    assert _chat_frames(service) == []


def test_a_change_of_the_input_box_that_arrives_at_the_end_is_no_error(attached_app):  # noqa: F811
    """A text put into the box just before the app ends is told to the app when its widgets are
    gone already, and the app went down with a traceback. MUTATION: look the box up again - red."""
    from vaf.cli.tui_app.widgets import PromptBox
    app = attached_app.app

    async def drive(pilot):
        await pilot.pause()
        box = app.query_one("#promptbox", PromptBox)
        await app.query("#promptbox, #completion").remove()
        app.post_message(PromptBox.Changed(box))
        await pilot.pause()
    _run(app, drive)


def test_a_microphone_error_reaches_the_attached_transcript(boot, microphone,  # noqa: F811
                                                            monkeypatch):
    """What `listen` narrates in this process is one line of the transcript, through the real
    `run_tui`, and the listener goes with the app. "no speech detected" does not follow it: a
    device that failed heard nobody. MUTATION: add the listener only when not attached; say
    "no speech detected" for every end without a text - red."""
    from vaf.cli.tui_app import app as app_mod
    from vaf.cli.tui_app.widgets import EventNote
    from vaf.core import agent_events
    before = agent_events._listeners
    lines = []
    microphone.narrate = "Microphone error: no input device"

    def _headless(app):
        async def drive(pilot):
            await _recording(app, pilot, microphone)
            microphone.spoken.set()

            def _told():
                lines[:] = [str(n.render()) for n in app.query(EventNote)]
                return any("no input device" in line for line in lines)
            assert await _settle(pilot, _told)
            await pilot.pause(0.2)
            _told()
        _run(app, drive)
    monkeypatch.setattr(app_mod.VafApp, "run", _headless)
    app_mod.run_tui(session_id=CHAT, attach=True)
    assert len(lines) == 1, "said once, and not that nobody spoke"
    assert agent_events._listeners == before


@pytest.mark.parametrize("missing", ["package", "device"])
def test_voice_that_cannot_record_says_what_is_missing(lane, microphone, monkeypatch, missing):
    """No microphone or no package is said with what helps, before anything is recorded, on
    both lanes. MUTATION: do not ask `ensure_stt_capture` before listening - red."""
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: (
        (None if missing == "package" else object()) if name == "pyaudio"
        else object() if name == "speech_recognition" else real(name, *a)))
    microphone.capture = False
    lane.bridge.listen_voice()
    assert _until(lambda: lane.events.of("voice_done"))
    assert lane.events.of("voice_done") == [(None, {
        "package": 'Voice input needs pyaudio, not installed here. Run `pip install '
                   '"vaf[speech]"`, then start the terminal again.',
        "device": "No microphone found on this machine. Connect one, or pick another under "
                  "Settings › Voice."}[missing])]
    assert microphone.heard == 0


@pytest.mark.parametrize("way", ["begin_stopping", "shutdown"])
def test_quitting_ends_a_recording(lane, microphone, way):
    """Nobody is left to read it, and what is said after the quit must not be transcribed.
    MUTATION: drop `cancel_listen` from `begin_stopping` of either bridge; end `shutdown`
    without it - red."""
    lane.bridge.listen_voice()
    assert _until(lambda: microphone.heard == 1)
    getattr(lane.bridge, way)()
    assert microphone.ended.wait(5)


# ── the other commands in the attached app ──────────────────────────────────────────

def test_attached_repair_asks_and_runs_after_the_connection_ended(attached_app,  # noqa: F811
                                                                  stack):
    """MUTATION: put `repair` back into the refusals - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.screens import ConfirmScreen
    app, service, bridge = attached_app.app, attached_app.service, attached_app.bridge
    stack.go.set()

    async def drive(pilot):
        await pilot.pause()
        service.close()
        assert await _settle(pilot, lambda: bridge._closed)
        app.run_command(parse("/repair"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert stack.runs == 0
        await press(pilot, "y")
        assert await _settle(pilot, lambda: any("[ok] memory" in n for n in _notes(app)))
    _run(app, drive)
    assert stack.runs == 1


def _question(app):
    from vaf.cli.tui_app.screens import ConfirmScreen
    return app.screen._question if isinstance(app.screen, ConfirmScreen) else ""


def test_undo_waits_for_the_reply(attached_app, folder):  # noqa: F811
    """While a reply is written, `undo` says so before any question, and a reply that starts
    while the question is open stops the undo too: no file changes. The question names the
    folder. MUTATION: drop the check in `command_refusal`; do not ask again in the undo
    itself; drop the check in `run_command` - red."""
    from vaf.cli.commands import parse
    app, service, bridge = attached_app.app, attached_app.service, attached_app.bridge
    told = "A reply is being written; undo once it has ended (esc stops it)."
    asked = f"Undo the last snapshot in {folder}? Files there are rewritten."

    async def drive(pilot):
        assert await _settle(pilot, lambda: _users(app) == 1)
        app.run_command(parse("/undo"))
        assert await _settle(pilot, lambda: _question(app) == asked)
        service.push({"type": "agent_message_update", "sessionId": CHAT, "content": "hm",
                      "round": 1})
        assert await _settle(pilot, lambda: bridge.turn_running)
        await press(pilot, "y")
        assert await _settle(pilot, lambda: sum(told in n for n in _notes(app)) == 1)
        app.run_command(parse("/undo"))
        assert await _settle(pilot, lambda: sum(told in n for n in _notes(app)) == 2)
        assert not _question(app)
        assert (folder / "a.py").read_text(encoding="utf-8") == "after"

        service.push({"type": "message_complete", "sessionId": CHAT, "content": "hm"})
        assert await _settle(pilot, lambda: not bridge.turn_running)
        app.run_command(parse("/undo"))
        assert await _settle(pilot, lambda: _question(app) == asked)
        await press(pilot, "y")
        assert await _settle(pilot, lambda: (folder / "a.py").read_text(encoding="utf-8")
                             == "before")
    _run(app, drive)


def test_undo_waits_for_a_reply_in_a_chat_left_behind(boot, folder):  # noqa: F811
    """`clear` leaves a running reply to the service, and it may write in this folder: `undo`
    names its chat until it has ended. MUTATION: look at the chat on screen only - red."""
    bridge, events = boot.run(CHAT)
    boot.service.titles[CHAT] = "Kitchen plans"
    _start(bridge)
    bridge.submit_turn("a long task")
    bridge.clear_conversation()
    assert _until(lambda: any(_CLEARED in n[0] for n in events.of("system_note")))
    assert bridge.command_refusal("undo") == (
        'A reply is being written in chat "Kitchen plans"; undo once it has ended (esc there '
        "stops it).")
    bridge.undo_last_change()
    assert _until(lambda: any("Kitchen plans" in n[0] for n in events.of("system_note")))
    assert (folder / "a.py").read_text(encoding="utf-8") == "after"
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "done"})
    assert _until(lambda: bridge.command_refusal("undo") == "")


def test_undo_after_a_connection_lost_mid_reply_says_the_reply_may_go_on(boot):  # noqa: F811
    """The service goes on without this terminal, which never hears the end: the question says
    so, and nothing of the kind when no reply ran. MUTATION: forget what ran when the
    connection ends - red."""
    warning = "The connection ended while a reply was being written"
    bridge, _events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("a long task")
    assert warning not in bridge.command_question("undo")
    boot.service.close()
    assert _until(lambda: bridge._closed and not bridge.busy)
    assert bridge.command_refusal("undo") == ""
    assert warning in bridge.command_question("undo")


def test_undo_does_not_wait_for_a_reply_whose_chat_was_deleted(boot, folder):  # noqa: F811
    """A chat deleted in the browser mid-reply: the service sends its end to nobody, and the
    chat list is all that says so. `undo` is free again, and its question says that the reply
    may still be writing. MUTATION: keep the messages of a chat that left the list - red."""
    bridge, _events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("a long task")
    bridge.clear_conversation()
    assert _until(lambda: bridge._shown_id == boot.service.new_id)
    assert "A reply is being written" in bridge.command_refusal("undo")
    del boot.service.chats[CHAT]
    boot.service.push({"type": "session_list", "sessions": boot.service.rows()})
    assert _until(lambda: bridge.command_refusal("undo") == "")
    assert bridge.command_question("undo").endswith(
        " A chat was deleted while its reply was being written; it may still be writing there.")


def test_a_deleted_chat_on_screen_still_counts_until_it_is_left(boot):  # noqa: F811
    """While it is on screen its frames still arrive, so its reply is waited for; left, no end
    comes any more. MUTATION: drop it while on screen; look only when a list arrives - red."""
    bridge, _events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("a long task")
    del boot.service.chats[CHAT]
    boot.service.push({"type": "session_list", "sessions": boot.service.rows()})
    boot.service.push({"type": "chat_queued", "sessionId": "none", "turnId": "x"})
    assert _until(lambda: not bridge._rows)
    assert bridge.busy
    bridge.new_session()
    assert _until(lambda: bridge._shown_id == boot.service.new_id)
    assert bridge.command_refusal("undo") == ""


def test_a_chat_no_list_ever_showed_is_not_taken_for_deleted(boot):  # noqa: F811
    """The list leaves out some chats (a messenger's), which are no deleted ones. MUTATION:
    take every chat missing from the list for deleted - red."""
    bridge, _events = boot.run(CHAT)
    bridge._listed.clear()
    del boot.service.chats[CHAT]
    _start(bridge)
    bridge.submit_turn("a long task")
    bridge.new_session()
    assert _until(lambda: bridge._shown_id == boot.service.new_id)
    assert "A reply is being written" in bridge.command_refusal("undo")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows does not delete a folder a process runs in")
def test_a_deleted_start_folder_never_ends_the_app(attached_app, tmp_path,  # noqa: F811
                                                   monkeypatch):
    """The folder the terminal was started in was deleted: `undo` says so before its question,
    `export` with a relative path too, a whole path still works, and typing `@` completes.
    Asked for without a guard, the folder raised on the app's thread and ended the app.
    MUTATION: ask for the folder with no guard in `start_folder` or in the completion; let
    the export meet the system's own error - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.widgets import CompletionPopup, EventNote, PromptBox
    app, bridge = attached_app.app, attached_app.bridge
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()

    async def drive(pilot):
        await pilot.pause()
        app.run_command(parse("/undo"))
        assert await _settle(pilot, lambda: any(
            "The folder this terminal was started in no longer exists; there is nothing to "
            "undo." in n for n in _notes(app)))
        assert not _question(app)
        assert bridge.command_question("undo").startswith("Undo the last snapshot? ")
        app.run_command(parse("/export chat.md"))
        assert await _settle(pilot, lambda: any(
            "no longer exists; give a whole path" in str(n.render())
            for n in app.query(EventNote)))
        await pilot.press("@")
        assert await _settle(pilot, lambda: app.query_one(CompletionPopup).is_open)
        await pilot.press("x", "tab")
        await pilot.pause()
        assert app.query_one("#promptbox", PromptBox).text.startswith("@x")
    _run(app, drive)


def test_clear_after_the_connection_ended_refuses_before_its_question(attached_app):  # noqa: F811
    """MUTATION: ask first - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.service_bridge import CLOSED_NOTE, LOST_NOTE
    app, service, bridge = attached_app.app, attached_app.service, attached_app.bridge

    async def drive(pilot):
        assert await _settle(pilot, lambda: _users(app) == 1)
        service.close()
        assert await _settle(pilot, lambda: sum(LOST_NOTE in n for n in _notes(app)) == 1)
        app.run_command(parse("/clear"))
        assert await _settle(pilot, lambda: sum(CLOSED_NOTE in n for n in _notes(app)) == 1)
        assert not _question(app) and _users(app) == 1
    _run(app, drive)


def test_a_command_behind_another_says_so_and_keeps_its_chat(boot, stored_chat,  # noqa: F811
                                                             tmp_path):
    """An export given in one chat writes that chat, also when it had to wait and another one
    is on screen by then. MUTATION: read the chat on screen when the export runs; wait
    without a word - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    target = tmp_path / "asked.md"
    with bridge._local_lock:
        bridge.export_session(str(target))
        assert _until(lambda: ("This runs once the `undo` or `export` before it has finished.",)
                      in events.of("system_note"))
        bridge.new_session()
        assert _until(lambda: bridge._shown_id == boot.service.new_id)
        assert not target.exists()
    assert _until(target.exists)
    assert _until(lambda: "Kitchen plans" in target.read_text(encoding="utf-8"))


@pytest.fixture
def stored_chat():
    """The chat on screen, as the service stored it: one more message than the frames
    showed."""
    from vaf.core.session import Session, SessionManager
    manager = SessionManager()
    chat = Session(id=CHAT, name="Kitchen plans")
    chat.add_message("user", "first question")
    chat.add_message("assistant", "the stored answer")
    path = Path(manager.save(chat))
    yield path
    path.unlink(missing_ok=True)


def test_attached_export_writes_the_stored_chat(boot, stored_chat, tmp_path):  # noqa: F811
    """The store's text, not the bridge's copy of it; JSON by extension; a clause while a
    reply is written; the chat's file is untouched. MUTATION: export `self.session`; drop the
    clause; save after loading - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    before = (stored_chat.read_bytes(), stored_chat.stat().st_mtime_ns)
    target = tmp_path / "chat.md"
    bridge.export_session(str(target))
    assert _until(lambda: (f"Exported to: {target}",) in events.of("system_note"))
    text = target.read_text(encoding="utf-8")
    assert "# Kitchen plans" in text and "the stored answer" in text

    bridge.submit_turn("and now?")
    as_json = tmp_path / "chat.JSON"
    bridge.export_session(str(as_json))
    assert _until(lambda: (f"Exported to: {as_json} · The reply being written is not in it "
                           "yet.",) in events.of("system_note"))
    assert json.loads(as_json.read_text(encoding="utf-8"))["id"] == CHAT
    assert (stored_chat.read_bytes(), stored_chat.stat().st_mtime_ns) == before


def test_an_export_that_waited_says_what_is_true_when_it_ran(boot, stored_chat,  # noqa: F811
                                                              tmp_path):
    """The reply ended while the export waited behind another command: the note does not say
    that it is missing. MUTATION: ask whether a reply runs when the command is given - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("and now?")
    target = tmp_path / "chat.md"
    with bridge._local_lock:
        bridge.export_session(str(target))
        assert _until(lambda: any("This runs once" in n[0] for n in events.of("system_note")))
        boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "done"})
        assert _until(lambda: not bridge.busy)
    assert _until(lambda: any("Exported to:" in n[0] for n in events.of("system_note")))
    assert (f"Exported to: {target}",) in events.of("system_note")


def test_an_export_that_cannot_write_says_why(boot, stored_chat, tmp_path,  # noqa: F811
                                              monkeypatch):
    """A folder, a missing folder, and a relative path, which is named whole. MUTATION: drop
    the two checks (the system's own error is shown); show the path as typed - red."""
    monkeypatch.chdir(tmp_path)
    bridge, events = boot.run(CHAT)
    bridge.export_session("no/such/chat.md")
    assert _until(lambda: ("Export", f"failed: the folder {tmp_path / 'no' / 'such'} does not "
                           "exist", "error") in events.of("event_note"))
    bridge.export_session(".")
    assert _until(lambda: ("Export", f"failed: {tmp_path} is a folder; give a file name",
                           "error") in events.of("event_note"))
    bridge.export_session("chat.md")
    assert _until(lambda: (f"Exported to: {tmp_path / 'chat.md'}",) in events.of("system_note"))


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows itself drops '..' before it follows a link")
def test_an_export_through_a_link_writes_the_file_that_was_named(boot, stored_chat,  # noqa: F811
                                                                 tmp_path, monkeypatch):
    """`link/../chat.md` is the file beside the link's target, as every other program reads it,
    and the one beside the link keeps its content. MUTATION: `os.path.abspath` - red."""
    work, archive = tmp_path / "work", tmp_path / "archive"
    (archive / "sub").mkdir(parents=True)
    work.mkdir()
    (work / "link").symlink_to(archive / "sub", target_is_directory=True)
    (work / "chat.md").write_text("not this one", encoding="utf-8")
    monkeypatch.chdir(work)
    bridge, events = boot.run(CHAT)
    bridge.export_session("link/../chat.md")
    assert _until(lambda: (f"Exported to: {work}/link/../chat.md",) in events.of("system_note"))
    assert "Kitchen plans" in (archive / "chat.md").read_text(encoding="utf-8")
    assert (work / "chat.md").read_text(encoding="utf-8") == "not this one"


_NOTHING = "Nothing to export yet: no message of this chat is stored."


@pytest.mark.parametrize("gone", [False, True])
def test_a_new_chat_has_nothing_to_export_yet(boot, tmp_path, gone):  # noqa: F811
    """Stored empty, or not in the store (any more): one plain sentence without the chat's id,
    no file, and while the first reply is written, when it can be exported. MUTATION: write
    the empty chat; let the store's own error through; drop the running half - red."""
    from vaf.core.session import SessionManager
    bridge, events = boot.run(None)
    if gone:
        SessionManager().delete(bridge.session.id)
    target = tmp_path / "chat.md"
    bridge.export_session(str(target))
    assert _until(lambda: ("Export", _NOTHING, "warning") in events.of("event_note"))
    bridge.submit_turn("hello")
    bridge.export_session(str(target))
    assert _until(lambda: ("Export", _NOTHING + " The service stores a message together with "
                           "its reply; export once the reply has ended.", "warning")
                  in events.of("event_note"))
    assert not target.exists()


def test_a_new_chat_of_the_real_server_is_stored_at_once(live_service, tmp_path):  # noqa: F811
    """What `FakeService` plays: the real `/ws` handler stores a new chat before it answers, so
    an export there finds an empty chat rather than none. MUTATION: do not save the new chat
    in the handler - red."""
    from vaf.cli.tui_app.service_bridge import ServiceBridge
    from vaf.core.session import SessionManager
    from vaf.harness.ws_client import ServiceSocket
    base, token = live_service
    events = Recorder()
    bridge = ServiceBridge(ServiceSocket.connect(token, base=base, open_timeout=10), events)
    try:
        bridge.open_chat(None)
        stored = SessionManager().load(bridge.session.id, restore_state=False, repoint=False)
        assert stored.messages == []
        bridge.export_session(str(tmp_path / "chat.md"))
        assert _until(lambda: ("Export", _NOTHING, "warning") in events.of("event_note"), 10)
    finally:
        bridge.shutdown()


def test_a_failed_local_command_is_a_note(boot, monkeypatch):  # noqa: F811
    """MUTATION: let the exception end the thread without a word - red."""
    import vaf.core.snapshot as snapshot_mod
    bridge, events = boot.run(CHAT)

    def _broken():
        raise OSError("read-only folder")
    monkeypatch.setattr(snapshot_mod, "Snapshot", _broken)
    bridge.undo_last_change()
    assert _until(lambda: ("Error", "the command failed: read-only folder", "error")
                  in events.of("event_note"))


# ── the sub-agent tasks line ────────────────────────────────────────────────────────

_QUEUE = """
import sys
from vaf.core import data_files
from vaf.core.subagent_ipc import PausedWorkflow, get_ipc
data_files.encryption_enabled = lambda: False
ipc = get_ipc()
for chat in sys.argv[1:]:
    task = ipc.create_task("coding_agent", "work", session_id=chat)
    ipc.mark_task_running(task)
    done = ipc.create_task("librarian_agent", "read", session_id=chat)
    ipc.mark_task_running(done)
    ipc.complete_task(done, "a result nobody has fetched")
    ipc.pause_workflow(PausedWorkflow(
        workflow_id="wf", waiting_for_task_id=task, current_step_index=0, outputs={},
        variables={}, steps_data=[], workflow_name="research_" + chat[-4:],
        created_at="2026-12-01T10:00:00", session_id=chat))
    print(task)
"""


def test_the_tasks_line_reads_the_shared_queue(attached_app, tmp_path,  # noqa: F811
                                               monkeypatch):
    """Tasks another process queued for the chat on screen, never another chat's, and reading
    changes no file of the queue (the service delivers the results). MUTATION: return an empty
    list; read every chat's tasks; complete a result while reading - red."""
    import vaf.core.subagent_ipc as ipc_mod
    from vaf.cli.tui_app.widgets import TasksLine
    from vaf.core import data_files
    app, bridge = attached_app.app, attached_app.bridge
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(ipc_mod, "_ipc_instance", None)
    # The suite gives each test a data key of its own, which the other process has not.
    monkeypatch.setattr(data_files, "allow_plaintext_at_rest", lambda: True)
    made = subprocess.run([sys.executable, "-c", _QUEUE, CHAT, "web_chat-other-0002"],
                          capture_output=True, text=True, timeout=60, cwd=ROOT,
                          env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert made.returncode == 0, made.stderr
    mine, other = made.stdout.split()[-2:]

    def _files():
        folder = tmp_path / ".vaf" / "subagent_queue"
        return {p.name: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    before = _files()
    assert b"nobody has fetched" in before["completed_results.json"]
    rows = bridge.tasks_snapshot()
    assert [(r[0], r[1], r[2]) for r in rows] == [
        ("[>]", "coding_agent", mine[:8]), ("[||]", "research_0001", mine[:8])]

    async def drive(pilot):
        line = app.query_one("#tasksline", TasksLine)
        assert await _settle(pilot, lambda: mine[:8] in line._shown)
        assert other[:8] not in line._shown and line.display
    _run(app, drive)
    assert _files() == before


# ── the tool list ───────────────────────────────────────────────────────────────────

_TOOLS = [{"name": "web_search", "description": "Search the web", "category": "web"},
          {"name": "update_intent", "description": "internal", "category": "general"},
          {"name": "coding_agent", "description": "Writes code", "category": "code"}]


def test_attached_tools_open_from_the_frame(attached_app):  # noqa: F811
    """`tools` asks the service and shows its list; a list nobody asked for (the service sends
    one at the connect) opens nothing. MUTATION: handle `tools_list` after the chat check; open
    every list that arrives - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tool_catalog import describe_entries
    from vaf.cli.tui_app.screens import ToolsScreen
    app, service = attached_app.app, attached_app.service
    service.tools = _TOOLS
    service.push({"type": "tools_list", "tools": _TOOLS})

    async def drive(pilot):
        assert await _settle(pilot, lambda: _users(app) == 1 and service._inbox.empty())
        await pilot.pause(0.2)
        assert not isinstance(app.screen, ToolsScreen)
        app.run_command(parse("/tools"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ToolsScreen))
        assert app.screen._rows == describe_entries(_TOOLS)
        assert {"web_search", "coding_agent"} <= {r.name for r in app.screen._rows}
        assert "update_intent" not in {r.name for r in app.screen._rows}
    _run(app, drive)
    assert service.sent_types().count("get_tools") == 1


@pytest.mark.parametrize("answer", ["error", "nothing", "malformed"])
def test_a_tool_list_that_failed_says_so(boot, answer):  # noqa: F811
    """MUTATION: show the empty list; let a malformed entry end the frame - red."""
    bridge, events = boot.run(CHAT)
    boot.service.tools, boot.service.tools_error = {
        "error": (_TOOLS, "boom"), "nothing": ([], ""),
        "malformed": ([{"description": "no name"}], "")}[answer]
    _start(bridge)
    bridge.show_tools()
    assert _until(lambda: ("The VAF service could not list its tools.",)
                  in events.of("system_note"))
    assert events.of("tool_rows") == []


def test_a_tool_list_that_never_comes_says_so(boot, monkeypatch):  # noqa: F811
    """Said after the wait, and an answer that comes later opens nothing. MUTATION: wait
    without an end; keep the request open after it - red."""
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "TOOLS_TIMEOUT_S", 0.05)
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("get_tools")
    _start(bridge)
    bridge.show_tools()
    assert _until(lambda: ("The VAF service did not answer with its tools. Try again.",)
                  in events.of("system_note"))
    boot.service.push({"type": "tools_list", "tools": _TOOLS})
    boot.service.push({"type": "new_log", "sessionId": CHAT, "entry": {
        "source": "Router", "message": "after it", "level": "info"}})
    assert _until(lambda: ("Router", "after it", "info") in events.of("event_note"))
    assert events.of("tool_rows") == []


def test_an_answered_tool_list_does_not_end_the_next_wait(boot):  # noqa: F811
    """`tools` answered, then `tools` again: the first request's timer is cancelled with its
    answer, and one that had run out by then (a cancel does not stop it any more) ends its own
    request only. MUTATION: do not cancel the timer; let it end any request - red."""
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("get_tools")
    _start(bridge)
    bridge.show_tools()
    first = bridge._waits["tools"]["timer"]
    boot.service.push({"type": "tools_list", "tools": _TOOLS})
    assert _until(lambda: len(events.of("tool_rows")) == 1)
    assert first.finished.is_set()
    bridge.show_tools()
    second = bridge._waits["tools"]
    first.function(*first.args)
    assert bridge._waits["tools"] is second
    assert not any("did not answer" in n[0] for n in events.of("system_note"))
    boot.service.push({"type": "tools_list", "tools": _TOOLS})
    assert _until(lambda: len(events.of("tool_rows")) == 2)


def test_one_tool_list_at_a_time(boot):  # noqa: F811
    """A second `tools` while the first waits asks for nothing more, and the end of the
    connection ends the wait. MUTATION: ask again each time; leave the wait running - red."""
    bridge, _events = boot.run(CHAT)
    boot.service.silent.add("get_tools")
    _start(bridge)
    bridge.show_tools()
    bridge.show_tools()
    assert boot.service.sent_types().count("get_tools") == 1
    boot.service.close()
    assert _until(lambda: "tools" not in bridge._waits)


# ── clear ───────────────────────────────────────────────────────────────────────────

_CLEARED = ("Started a new chat with an empty context. The one before stays in the sessions "
            "panel (ctrl+s).")


def test_attached_clear_opens_a_new_chat(attached_app):  # noqa: F811
    """Asked first, with what happens to this chat; the new chat is on screen, empty, with the
    note; the old one is not deleted and its running reply is no longer drawn, which the note
    says. MUTATION: send `delete_session`; ask the registry's question; drop the reply's
    clause; count the clear as one of this terminal's own agent - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.widgets import AgentMessage
    app, service, bridge = attached_app.app, attached_app.service, attached_app.bridge

    async def drive(pilot):
        assert await _settle(pilot, lambda: _users(app) == 1)
        app._send_user("a long task")
        assert await _settle(pilot, lambda: _users(app) == 2)
        app.run_command(parse("/clear"))
        assert await _settle(pilot, lambda: _question(app) == (
            "Open a new chat with an empty context? This chat stays in the sessions panel "
            "(ctrl+s)."))
        assert "new_session" not in service.sent_types()
        await press(pilot, "y")
        assert await _settle(pilot, lambda: any(
            _CLEARED + " Its reply goes on there." in n for n in _notes(app)))
        assert bridge.session.id == service.new_id
        service.push({"type": "agent_message_update", "sessionId": CHAT, "content": "still",
                      "round": 1})
        await pilot.pause(0.2)
        assert _users(app) == 0 and not app.query(AgentMessage)
        assert bridge.send_refusal() == ""
        # No reset is announced here, so none may be waited for: replies would stay hidden.
        assert app._clears_due == 0
    _run(app, drive)
    assert "delete_session" not in service.sent_types()
    assert "stop_generation" not in service.sent_types()


def test_a_refused_clear_keeps_the_screen(attached_app):  # noqa: F811
    """Another chat is still opening: said, and nothing else changes. MUTATION: clear the
    transcript in `_cmd_clear` - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.widgets import EventNote
    app, service, bridge = attached_app.app, attached_app.service, attached_app.bridge
    service.silent.add("load_session")

    async def drive(pilot):
        assert await _settle(pilot, lambda: _users(app) == 1)
        bridge.load_session("web_chat-slow-0003")
        app.run_command(parse("/clear"))
        assert await _settle(pilot, lambda: bool(_question(app)))   # refused after the answer
        await press(pilot, "y")
        assert await _settle(pilot, lambda: any(
            "still opening the chat" in str(n.render()) for n in app.query(EventNote)))
        assert _users(app) == 1 and bridge.session.id == CHAT
        assert not any("Started a new chat" in n for n in _notes(app))
    _run(app, drive)
    assert "new_session" not in service.sent_types()


def test_the_clear_note_is_the_clears_own(boot):  # noqa: F811
    """`/session new` does not say it, and a `clear` in a chat nobody wrote in, which the
    service removes when it is left, does not promise that it stays. MUTATION: say the note
    for every new chat; always promise - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.new_session()
    assert _until(lambda: bridge.session.id == boot.service.new_id
                  and bridge.send_refusal() == "")
    assert not any("Started a new chat" in n[0] for n in events.of("system_note"))
    boot.service.new_id = "web_chat-new-0002"
    assert bridge.command_question("clear") == "Open a new chat with an empty context?"
    bridge.clear_conversation()
    assert _until(lambda: ("Started a new chat with an empty context.",)
                  in events.of("system_note"))


def test_the_clear_note_mentions_no_reply_that_is_not_running(boot):  # noqa: F811
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.clear_conversation()
    assert _until(lambda: (_CLEARED,) in events.of("system_note"))


# ── the question on a narrow screen ─────────────────────────────────────────────────

def test_the_question_is_whole_on_a_narrow_screen(attached_app, folder):  # noqa: F811
    """At 40 columns every word of the question is on screen. MUTATION: let the box keep its
    64 columns - red."""
    from vaf.cli.commands import parse
    app = attached_app.app

    async def drive(pilot):
        await pilot.pause()
        app.run_command(parse("/clear"))
        assert await _settle(pilot, lambda: bool(_question(app)))
        await pilot.pause()
        shown = " ".join(" ".join(
            "".join(s.text for s in strip) for strip in app.screen._compositor.render_strips()
        ).split())
        for word in _question(app).split():
            assert word in shown, word
        assert app.screen.query_one("#confirm-box").region.right <= 40
    _run(app, drive, size=(40, 24))


# ── what waits for a turn ───────────────────────────────────────────────────────────

def test_no_queued_line_while_attached(attached_app):  # noqa: F811
    """The service runs the agent, so a command here waits for no turn. MUTATION: drop the
    attached check in `run_command` - red."""
    from vaf.cli.commands import parse
    app, bridge = attached_app.app, attached_app.bridge

    async def drive(pilot):
        assert await _settle(pilot, lambda: _users(app) == 1)
        bridge.submit_turn("a turn runs")
        assert bridge.busy
        app.run_command(parse("/session current"))
        assert await _settle(pilot, lambda: any(f"id {CHAT}" in n for n in _notes(app)))
        assert not any("queued" in n for n in _notes(app))
    _run(app, drive)


def test_the_queued_line_stays_in_process():
    """In process the command does wait for the reply. MUTATION: never say it - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.app import TuiEvents, VafApp
    events = TuiEvents()
    bridge = _in_process(events)
    app = VafApp(bridge, theme_key="vaf")
    events.bind(app)
    release = threading.Event()

    def reply():
        with bridge._reply():
            release.wait(10)

    async def drive(pilot):
        assert await _settle(pilot, lambda: not bridge._busy)
        bridge._submit(reply)
        assert await _settle(pilot, lambda: bridge.busy)
        app.run_command(parse("/session current"))
        assert await _settle(pilot, lambda: any(
            "/session: queued, runs after the current turn" in n for n in _notes(app)))
        release.set()
        assert await _settle(pilot, lambda: any(f"id {CHAT}" in n for n in _notes(app)))
    try:
        _run(app, drive)
    finally:
        release.set()
        bridge.shutdown()


# ── one home, light imports, the start's microphone check ───────────────────────────

def test_shared_members_have_one_home():
    """MUTATION: define one of them in a bridge again - red."""
    from vaf.cli.tui_app.agent_bridge import AgentBridge
    from vaf.cli.tui_app.local_commands import LocalCommands
    from vaf.cli.tui_app.service_bridge import ServiceBridge
    hooks = {"_run_local", "_export_source"}
    optional = {"command_refusal", "command_question", "queued_line", "_undo_place"}
    shared = {n for n in vars(LocalCommands) if not n.startswith("__")} - hooks - optional
    assert {"listen_voice", "cancel_listen", "repair_stack", "undo_last_change",
            "export_session", "tasks_snapshot", "on_console_event"} <= shared
    for bridge in (AgentBridge, ServiceBridge):
        assert issubclass(bridge, LocalCommands)
        assert shared & set(vars(bridge)) == set(), bridge.__name__
        assert hooks <= set(vars(bridge)), bridge.__name__


def test_import_stays_light():
    """The module loads neither textual nor the agent, and with speech input off (the
    default) the check loads no speech. MUTATION: import the agent at module level; drop the
    condition in `check_microphone` - red."""
    probe = ("import sys\n"
             "from vaf.cli.tui_app.local_commands import check_microphone\n"
             "for mod in ('textual', 'vaf.core.agent'):\n"
             "    assert mod not in sys.modules, mod\n"
             "check_microphone(None)\n"
             "assert 'vaf.core.speech' not in sys.modules\n"
             "print('clean')\n")
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                          timeout=120, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert done.returncode == 0, done.stderr
    assert "clean" in done.stdout


@pytest.mark.parametrize("found", [True, False])
def test_the_microphone_check_says_what_it_found(monkeypatch, found):
    import importlib.util
    said = []
    ui = SimpleNamespace(event=lambda name, text, style="": said.append(text),
                         warning=lambda text: said.append(text))
    monkeypatch.setitem(sys.modules, "vaf.core.speech", SimpleNamespace(
        get_speech_manager=lambda: SimpleNamespace(ensure_stt_capture=lambda: found)))
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    from vaf.cli.tui_app.local_commands import check_microphone
    check_microphone(ui, {"stt_enabled": True})
    assert said == ["Checking STT microphone...", "STT microphone ready" if found
                    else "No microphone found on this machine. Connect one, or pick another "
                         "under Settings › Voice."]


def test_attached_boot_checks_the_microphone_before_the_token(boot, monkeypatch):  # noqa: F811
    """After the door, before the mint, and before the lane owns anything, so a Ctrl+C during
    the check ends a start that has nothing to end. MUTATION: call it after `mint_token`, or
    after `guard.owning` - red."""
    from vaf.cli.tui_app import service_bridge as sb
    bridge, _events = boot.run(CHAT)
    assert boot.mic == [(1, 0)] and boot.minted == 1
    owning = []
    with sb.exit_on_signals() as guard:
        monkeypatch.setattr(sb, "check_microphone", lambda ui: owning.append(guard.owning))
        second = sb.boot_service_bridge(Recorder(), "vaf", CHAT, guard=guard)
        second.shutdown()
    assert owning == [False]
