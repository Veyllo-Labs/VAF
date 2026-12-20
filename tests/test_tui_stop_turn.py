# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Stopping the reply from the terminal app: esc and `interrupt`.

Attached (`vaf run --attach`, vaf/cli/tui_app/service_bridge.py), the bridge sends the
service's `stop_generation` for the chat on screen, only while a turn runs there, and takes
`generation_stopped` as the acknowledgement it is: busy ends, the bubble stays open, and the
stopped turn's own frames end it. In-process (`vaf run`) a reply cannot be stopped yet, and
the bridge says so and changes nothing. `attach_harness.FakeService` plays the service; one
test runs the real server. Each test names the mutation it catches.
"""
from pathlib import Path
from types import SimpleNamespace

from test_tui_service_bridge import (  # noqa: F401  (fixtures used by name)
    CHAT, _notes, _run, _settle, _start, _until, attached_app, boot, live_service)


ROOT = Path(__file__).resolve().parents[1]


def _stops(service):
    return [f for f in service.sent if f["type"] == "stop_generation"]


def _running(boot, bridge, events):
    """A turn of the chat on screen that this terminal sent and the service has not ended."""
    _start(bridge)
    bridge.submit_turn("write me a long answer")
    assert bridge.busy


# ── sending the stop ────────────────────────────────────────────────────────────────

def test_stop_sends_once_for_the_shown_chat(boot):
    """One frame with exactly the chat's id, no `scope`; the bar says "stopping", no note is
    drawn. A second press before the answer sends nothing: the command says so (no reply
    bubble is open), the key says nothing. MUTATION: drop the stops-sent check; send `scope:
    "all"`; send no `sessionId`; say a note on the press - red."""
    from vaf.cli.tui_app.service_bridge import ALREADY_STOPPING_NOTE
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("stop_generation")
    _running(boot, bridge, events)
    bridge.stop_turn()
    assert _stops(boot.service) == [{"type": "stop_generation", "sessionId": CHAT}]
    assert events.of("presence")[-1] == ("stopping", "")
    assert events.of("system_note") == []
    bridge.stop_turn()
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 1
    assert events.of("system_note") == [(ALREADY_STOPPING_NOTE,)]


def test_stop_for_a_turn_a_browser_started(boot):
    """No turn of this terminal's, but the chat on screen streams one: it can be stopped. Once
    that turn ended, nothing is sent. MUTATION: ignore the turns seen running; keep a turn
    seen after its end - red."""
    from vaf.cli.tui_app.service_bridge import NOTHING_RUNNING_NOTE
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("stop_generation")
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "thinking"})
    assert _until(lambda: bridge.turn_running)
    assert not bridge.busy
    bridge.stop_turn()
    assert _stops(boot.service) == [{"type": "stop_generation", "sessionId": CHAT}]
    boot.service.push({"type": "generation_stopped", "sessionId": CHAT, "subagentsKept": False})
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "partial"})
    assert _until(lambda: bridge.turn_running)
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "partial"})
    assert _until(lambda: not bridge.turn_running)
    bridge.stop_turn()
    assert len(_stops(boot.service)) == 1
    assert (NOTHING_RUNNING_NOTE,) in events.of("system_note")


def test_a_second_press_while_the_stopped_round_winds_down_sends_nothing(boot):
    """Acknowledged, but the stopped round still sends frames: the chat stays stopping until
    that round ends, so a second press sends no second stop (the runner cleared the flag
    when it stopped; a second stop would set it again for the next message). The bar keeps
    saying "stopping" through the round's frames; once the round ended, the next turn can
    be stopped again. MUTATION: end the stopping state with the acknowledgement; let the
    round's frames take the bar back to "talking"; keep the chat stopping after the round's
    end - red."""
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello"})
    assert _until(lambda: events.of("agent_chunk"))
    bridge.stop_turn()
    assert _until(lambda: not bridge.busy)
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello there"})
    boot.service.push({"type": "tool_update", "sessionId": CHAT, "subType": "start",
                       "name": "web_search", "toolId": "c1"})
    assert _until(lambda: events.of("tool_start"))
    assert bridge.turn_running
    assert events.of("presence")[-1] == ("stopping", "")
    bridge.stop_turn(from_key=True)
    bridge.stop_turn()
    assert len(_stops(boot.service)) == 1
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Hello there"})
    assert _until(lambda: events.of("turn_finished"))
    # Emitted after `turn_finished`: waited for, not read at once.
    assert _until(lambda: events.of("presence")[-1:] == [("idle", "")])
    assert not bridge.turn_running
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "thinking"})
    assert _until(lambda: bridge.turn_running)
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 2


def test_a_message_sent_after_the_stop_survives_its_acknowledgement(boot):
    """The service handles one connection's frames in order: a message sent after the stop
    is queued after the stop dropped the queue, so the service keeps it. Its count and its
    refusal record survive the acknowledgement. MUTATION: end every turn of the chat with the
    acknowledgement; drop every message request of the chat - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("stop_generation")
    _running(boot, bridge, events)
    bridge.stop_turn()
    bridge.submit_turn("do this instead")
    boot.service.push({"type": "generation_stopped", "sessionId": CHAT, "subagentsKept": False})
    assert _until(lambda: (STOPPED_NOTE,) in events.of("system_note"))
    assert bridge.busy
    boot.service.push({"type": "error", "code": "access_denied", "message": "Access denied",
                       "command": "chat"})
    assert _until(lambda: any("refused that message" in n[1] for n in events.of("event_note")))
    assert not bridge.busy


def test_the_stopped_rounds_end_takes_nothing_off_a_later_message(boot):
    """The stop is acknowledged while its round still streams, a message is sent after the
    stop, then the stopped round ends: that end belongs to the stopped turn, whose count the
    acknowledgement already ended, so the later message stays counted and its request
    stays. MUTATION: let the stopped round's end take one turn off the count - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello"})
    assert _until(lambda: events.of("agent_chunk"))
    boot.service.silent.add("stop_generation")
    bridge.stop_turn()
    bridge.submit_turn("do this instead")
    boot.service.push({"type": "generation_stopped", "sessionId": CHAT, "subagentsKept": False})
    boot.service.push({"type": "message_complete", "sessionId": CHAT,
                       "content": "Hello\n\n*[Generation stopped]*"})
    assert _until(lambda: (STOPPED_NOTE,) in events.of("system_note"))
    assert bridge.busy
    # The later message waits for its own turn: the bar says so, not "ready".
    assert _until(lambda: events.of("presence")[-1:] == [("thinking", "")])
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Done."})
    assert _until(lambda: not bridge.busy)


# ── a stop pressed before any frame of its turn was seen ────────────────────────────

def test_the_stop_notices_are_the_runners():
    """The bridge knows a stopped turn's late frames by the runner's notice: the literals it
    matches are the ones the runner sends. MUTATION: change `RUNNER_STOP_NOTICE` - red."""
    from vaf.cli.tui_app.service_bridge import RUNNER_STOP_NOTICE
    from vaf.markers import GENERATION_STOPPED
    runner = (ROOT / "vaf" / "core" / "headless_runner.py").read_text(encoding="utf-8")
    assert runner.count(f'"{RUNNER_STOP_NOTICE}"') >= 2
    assert f'"content": "{GENERATION_STOPPED}"' in runner


def test_a_late_notice_keeps_a_stop_pressed_before_any_frame(boot):
    """Stop pressed while the turn showed nothing yet: acknowledged and "Stopped." at once.
    The turn had left the queue, so its notice frame follows: the chat is stopping again
    until that turn's end, a second press sends nothing (the runner already cleared its
    flag; a second stop would stop the next message), and its end takes nothing off a later
    message's count. MUTATION: ignore the late notice; absorb no end of an unseen stop -
    red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    bridge.stop_turn()
    assert _until(lambda: (STOPPED_NOTE,) in events.of("system_note"))
    assert not bridge.busy and not bridge.turn_running
    bridge.submit_turn("do this instead")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "*[Generation stopped]*"})
    assert _until(lambda: events.of("agent_chunk"))
    assert _until(lambda: events.of("presence")[-1:] == [("stopping", "")])
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 1
    boot.service.push({"type": "message_complete", "sessionId": CHAT,
                       "content": "*[Generation stopped]*"})
    assert _until(lambda: events.of("turn_finished"))
    assert bridge.busy, "the stopped turn's end took the later message's count"
    assert events.of("system_note").count((STOPPED_NOTE,)) == 1
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 2, "the later message can be stopped again"


def test_a_turn_stopped_before_it_began_is_known_by_its_marker(boot):
    """The runner's start check answers a dequeued, stopped turn with the marker and its end.
    Only the end arrives here (an update whose text the service withheld is not sent; its
    end always is): that end is the stopped turn's, known by the marker it carries, and the
    later message stays counted. MUTATION: match only the runner's notice, not the marker;
    leave the end of a stop pressed before any frame unrecognised - red."""
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    bridge.stop_turn()
    assert _until(lambda: not bridge.busy)
    bridge.submit_turn("do this instead")
    boot.service.push({"type": "message_complete", "sessionId": CHAT,
                       "content": "[Generation stopped by user]"})
    assert _until(lambda: events.of("turn_finished"))
    assert bridge.busy


def test_a_dropped_turn_sends_nothing_and_the_next_one_is_its_own(boot):
    """The stopped turn was still queued and the service dropped it: nothing of it follows.
    The later message's frames are its own (no notice): the chat is not stopping (so esc
    stops that message), and its end ends its count. MUTATION: take any frame after such a
    stop for the stopped turn's; absorb any end after such a stop - red."""
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    bridge.stop_turn()
    assert _until(lambda: not bridge.busy)
    bridge.submit_turn("do this instead")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Sure, here"})
    assert _until(lambda: events.of("agent_chunk"))
    assert _until(lambda: events.of("presence")[-1:] == [("talking", "")])
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Sure, here."})
    assert _until(lambda: events.of("turn_finished"))
    assert _until(lambda: not bridge.busy)


def test_leaving_a_stopping_chat_resets_the_bar(boot):
    """Stopping in A, then B (idle) is opened: the bar shows B, not A's stop. MUTATION: send
    no presence on a switch - red."""
    other = "web_chat-other-0002"
    boot.service.chats[other] = []
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("stop_generation")
    _running(boot, bridge, events)
    bridge.stop_turn()
    assert events.of("presence")[-1] == ("stopping", "")
    bridge.load_session(other)
    assert _until(lambda: bridge.session.id == other and bridge.send_refusal() == "")
    assert _until(lambda: events.of("presence")[-1:] == [("idle", "")])


def test_a_stop_goes_only_to_the_chat_on_screen(boot):
    """The reader moved the bridge to another chat the screen does not show yet: a stop is not
    sent, the command says why, the key says nothing. MUTATION: drop the shown-chat check -
    red."""
    from vaf.cli.tui_app.service_bridge import STOP_CHAT_CHANGED_NOTE
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    bridge._shown_id = "web_chat-shown-0003"
    bridge.stop_turn(from_key=True)
    bridge.stop_turn()
    assert _stops(boot.service) == []
    assert events.of("system_note") == [(STOP_CHAT_CHANGED_NOTE,)]


def test_an_error_answering_a_stop_ends_it(boot):
    """An error frame other than a refusal that names `stop_generation` ends that stop: no
    acknowledgement follows, so the chat must not stay stopping. MUTATION: ignore `command`
    on such a frame - red."""
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("stop_generation")
    _running(boot, bridge, events)
    bridge.stop_turn()
    boot.service.push({"type": "error", "code": "invalid_command", "command": "stop_generation",
                       "message": "That did not work"})
    assert _until(lambda: ("That did not work",) in events.of("system_note"))
    assert _until(lambda: events.of("presence")[-1] == ("thinking", ""))
    bridge.stop_turn()
    assert len(_stops(boot.service)) == 2


def test_nothing_running_sends_nothing(boot):
    """The command says nothing runs, the key says nothing; neither sends a frame (a stop
    while nothing runs would stop the next message). MUTATION: send whenever asked; note on
    the key too - red."""
    from vaf.cli.tui_app.service_bridge import NOTHING_RUNNING_NOTE
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.stop_turn(from_key=True)
    assert events.of("system_note") == []
    bridge.stop_turn()
    assert events.of("system_note") == [(NOTHING_RUNNING_NOTE,)]
    assert _stops(boot.service) == []


# ── the acknowledgement ─────────────────────────────────────────────────────────────

def test_acknowledgement_is_not_the_end(boot):
    """A running turn and a queued one; round 1 shows "Hello", the stop is acknowledged, the
    round's last frame brings the stop notice and the turn ends. Busy ends with the
    acknowledgement; the reply is shown once, in one bubble, ended once; "Stopped." with the
    dropped clause is said after the bubble closed, never inside the round. MUTATION: map
    `generation_stopped` back to the turn's end; reset the feed on the acknowledgement; take
    one turn off the count instead of all; say the note with the acknowledgement - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_DROPPED_NOTE, STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    bridge.submit_turn("and then this")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello"})
    assert _until(lambda: events.of("agent_chunk"))
    bridge.stop_turn()
    assert _until(lambda: not bridge.busy)
    assert events.of("presence")[-1] == ("stopping", "")
    assert events.of("system_note") == []
    assert events.of("turn_finished") == [] and events.of("agent_message_done") == []
    final = "Hello wor\n\n*[Generation stopped]*"
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": final})
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": final})
    assert _until(lambda: events.of("turn_finished"))
    assert "".join(c[0] for c in events.of("agent_chunk")) == final
    assert len(events.of("agent_message_start")) == 1
    assert len(events.of("agent_message_done")) == 1
    assert events.of("turn_finished") == [(False,)]
    assert not bridge.busy and not bridge.turn_running
    assert _until(lambda: events.of("system_note"))
    assert events.of("system_note") == [(STOPPED_NOTE + STOPPED_DROPPED_NOTE,)]
    names = events.names()
    assert names.index("system_note") > names.index("turn_finished")
    assert _until(lambda: events.of("presence")[-1:] == [("idle", "")])


def test_subagents_kept_clause(boot):
    """MUTATION: drop the sub-agent clause; say the dropped clause for one turn - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_KEPT_NOTE, STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    boot.service.subagents_kept = True
    _running(boot, bridge, events)
    bridge.stop_turn()
    assert _until(lambda: (STOPPED_NOTE + STOPPED_KEPT_NOTE,) in events.of("system_note"))
    assert not bridge.busy


def test_ack_for_another_chat_draws_nothing(boot):
    """Stop in A, open B, A's acknowledgement arrives: nothing is drawn, A's count is cleared
    and so is its stop (back in A, a turn seen running can be stopped again). MUTATION:
    handle it like the chat on screen; leave A's count - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_NOTE
    other = "web_chat-other-0002"
    boot.service.chats[other] = []
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("stop_generation")
    _running(boot, bridge, events)
    bridge.stop_turn()
    bridge.load_session(other)
    assert _until(lambda: bridge.session.id == other and bridge.send_refusal() == "")
    seen = len(events.calls)
    boot.service.push({"type": "generation_stopped", "sessionId": CHAT, "subagentsKept": False})
    boot.service.push({"type": "status_update", "sessionId": other, "status": "idle"})
    assert _until(lambda: ("idle", "") in events.of("presence")[-1:])
    later = events.calls[seen:]
    assert not any(c[0] == "system_note" and STOPPED_NOTE in c[1] for c in later)
    bridge.load_session(CHAT)
    assert _until(lambda: bridge.session.id == CHAT and bridge.send_refusal() == "")
    assert not bridge.busy
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "thinking"})
    assert _until(lambda: bridge.turn_running)
    bridge.stop_turn()
    assert len(_stops(boot.service)) == 2


# ── the keys in the app ─────────────────────────────────────────────────────────────

def test_escape_stops_in_the_attached_app(attached_app):
    """esc on the main screen, a turn running: one stop, and the top bar says "stopping".
    MUTATION: drop the app's esc binding; drop the bar's stopping state - red."""
    from vaf.cli.tui_app.widgets import TopBar
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    service.silent.add("stop_generation")

    async def drive(pilot):
        await pilot.pause()
        bridge.submit_turn("go on")
        await pilot.press("escape")
        assert await _settle(pilot, lambda: _stops(service))
        top = app.query_one("#topbar", TopBar)
        assert await _settle(pilot, lambda: "stopping" in top._shown_left)
        assert _stops(service) == [{"type": "stop_generation", "sessionId": CHAT}]
    _run(app, drive)


def test_a_stopped_reply_stays_one_bubble_on_screen(attached_app):
    """The stop lands while the round streams: on screen the reply stays ONE bubble (one
    "VAF" header), no note is drawn inside it, and "Stopped." stands below it once the round
    ended. The bridge's recorder cannot see the app's rule that a note seals the live bubble;
    this test runs that rule. MUTATION: say "Stopped." with the acknowledgement; draw a note
    when esc is pressed - red."""
    from vaf.cli.tui_app.widgets import AgentMessage, SystemNote, UserMessage
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service

    def after_question():
        kids = list(app.transcript.children)
        users = [i for i, w in enumerate(kids) if isinstance(w, UserMessage)]
        return kids[users[-1] + 1:] if users else []

    async def drive(pilot):
        await pilot.pause()
        app._send_user("tell me about the sea")
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 2)
        service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                      "role": "assistant", "content": "Once upon a time, the sea was"})
        assert await _settle(pilot, lambda: any(isinstance(w, AgentMessage)
                                                for w in after_question()))
        await pilot.press("escape")
        assert await _settle(pilot, lambda: _stops(service) and not bridge.busy)
        await pilot.pause(0.2)
        final = "Once upon a time, the sea was calm\n\n*[Generation stopped]*"
        service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                      "role": "assistant", "content": final})
        service.push({"type": "message_complete", "sessionId": CHAT, "content": final})
        assert await _settle(pilot, lambda: any(isinstance(w, SystemNote)
                                                for w in after_question()))
        await pilot.pause(0.2)
        kids = after_question()
        assert [type(w).__name__ for w in kids] == ["AgentMessage", "SystemNote"], kids
        assert "Stopped." in str(kids[1].render())
    _run(app, drive)


def test_a_bubble_mounted_while_stopping_breathes(attached_app):
    """esc before any text: the bubble that opens during the stop gets the same "waiting"
    animation as a live one, never the raw state the avatar cannot draw. MUTATION: hand the
    raw presence to a newly mounted bubble - red."""
    from vaf.cli.tui_app.widgets import AgentMessage
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    service.silent.add("stop_generation")

    async def drive(pilot):
        await pilot.pause()
        before = len(app.query(AgentMessage))
        bridge.submit_turn("go on")
        await pilot.press("escape")
        assert await _settle(pilot, lambda: _stops(service))
        service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                      "role": "assistant", "content": "Once"})
        assert await _settle(pilot, lambda: len(app.query(AgentMessage)) == before + 1)
        assert app.query(AgentMessage).last().avatar._state == "waiting"
    _run(app, drive)


def test_the_state_word_stays_on_a_narrow_bar(attached_app):
    """At 40 columns the bar keeps "stopping" visible: the model chip gives way, and a long
    session name is cut. MUTATION: keep the chip whatever the width; never cut the name -
    red."""
    import re

    from rich.cells import cell_len
    from vaf.cli.tui_app.widgets import TopBar
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    service.silent.add("stop_generation")

    def plain(markup):
        return re.sub(r"\[[^\]]*\]", "", markup)

    async def drive(pilot):
        await pilot.pause()
        top = app.query_one("#topbar", TopBar)
        top.session_name = "A rather long chat name about the sea and the shore"
        bridge.submit_turn("go on")
        await pilot.press("escape")
        assert await _settle(pilot, lambda: "stopping" in top._shown_left)
        left = plain(top._shown_left)
        assert left.rstrip().endswith("stopping") and "…" in left
        assert top._shown_right == ""
        assert cell_len(left) <= top._left.size.width, (left, top._left.size.width)
    _run(app, drive, size=(40, 24))


def test_escape_keeps_its_other_meanings(attached_app):
    """With a turn running, esc closes the completion popup, a modal question and the focused
    sessions panel, and clears a text selection, and sends no stop for any of them; then, on
    the main screen, it does. MUTATION: bind esc with `priority=True`; remove the popup's
    `event.stop()` in PromptBox; drop the selection check in `action_interrupt_turn` - red."""
    from textual.selection import Selection
    from vaf.cli.tui_app.screens import ConfirmScreen, SessionsPanel
    from vaf.cli.tui_app.widgets import CompletionPopup, SystemNote
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    service.silent.add("stop_generation")
    answers = []

    async def drive(pilot):
        await pilot.pause()
        bridge.submit_turn("go on")
        popup = app.query_one("#completion", CompletionPopup)
        await pilot.press("slash", "s", "e")
        assert await _settle(pilot, lambda: popup.is_open)
        await pilot.press("escape")
        assert await _settle(pilot, lambda: not popup.is_open)
        assert _stops(service) == []

        app.push_screen(ConfirmScreen("Really?"), answers.append)
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("escape")
        assert await _settle(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
        assert _stops(service) == []

        panel = app.query_one("#sessions", SessionsPanel)
        app.action_toggle_sessions()
        assert await _settle(pilot, lambda: panel.has_class("visible")
                             and panel.has_focus_within)
        await pilot.press("escape")
        assert await _settle(pilot, lambda: not panel.has_class("visible"))
        assert _stops(service) == []

        app.add_system_note("text to copy")
        assert await _settle(pilot, lambda: bool(app.query(SystemNote)))
        app.screen.selections = {app.query(SystemNote).last(): Selection(None, None)}
        await pilot.press("escape")
        assert await _settle(pilot, lambda: not app.screen.selections)
        await pilot.pause()
        assert _stops(service) == []

        await pilot.press("escape")
        assert await _settle(pilot, lambda: len(_stops(service)) == 1)
    _run(app, drive)
    assert answers and not answers[0]


# ── the in-process lane ─────────────────────────────────────────────────────────────

def test_in_process_stop_is_a_note(monkeypatch):
    """`vaf run`: a running reply gets the note and nothing else (no stop flag, no
    `stop_session`); idle, the command says nothing runs and the key says nothing.
    MUTATION: call `vaf.stop_session` in-process; note on an idle esc - red."""
    import vaf
    import vaf.core.revocation as revocation
    from vaf.cli.tui_app.agent_bridge import AgentBridge
    from vaf.cli.tui_app.service_bridge import IN_PROCESS_STOP_NOTE, NOTHING_RUNNING_NOTE
    from vaf.core.task_queue import TaskQueue
    from attach_harness import Recorder

    calls = []
    monkeypatch.setattr(vaf, "stop_session", lambda *a, **k: calls.append(("vaf", a)))
    monkeypatch.setattr(revocation, "stop_session", lambda *a, **k: calls.append(("rev", a)))
    monkeypatch.setattr(TaskQueue, "request_stop", lambda self, *a: calls.append(("tq", a)))
    events = Recorder()
    bridge = AgentBridge(SimpleNamespace(), SimpleNamespace(id="sess-tui-test", messages=[]),
                         None, events)
    try:
        bridge.stop_turn(from_key=True)
        assert events.of("system_note") == []
        bridge.stop_turn()
        assert events.of("system_note") == [(NOTHING_RUNNING_NOTE,)]
        bridge._busy = True
        bridge.stop_turn(from_key=True)
        bridge.stop_turn()
        assert events.of("system_note")[1:] == [(IN_PROCESS_STOP_NOTE,)] * 2
        assert calls == []
    finally:
        bridge._busy = False
        bridge._queue.put(None)
        bridge._worker.join(5)


# ── the real server ─────────────────────────────────────────────────────────────────

def test_stop_over_a_real_server(live_service):
    """The real client and the real `/ws` handler: a message queued in the server's task queue
    (no runner) makes the bridge busy; `interrupt` sends `stop_generation`, the service's
    `vaf.stop_session` drops the queued turn and answers, busy ends with "Stopped.".
    MUTATION: treat the acknowledgement as unknown - red. (The frame's `sessionId` is pinned
    by `test_stop_sends_once_for_the_shown_chat`: without it this server stops the
    connection's chat, which here is the same one.)"""
    from attach_harness import Recorder
    from vaf.cli.tui_app.service_bridge import STOPPED_NOTE, ServiceBridge
    from vaf.core.task_queue import TaskQueue
    from vaf.harness.ws_client import ServiceSocket
    base, token = live_service
    events = Recorder()
    sock = ServiceSocket.connect(token, base=base, open_timeout=10)
    bridge = ServiceBridge(sock, events)
    sid = ""
    try:
        bridge.open_chat(None)
        sid = str(bridge.session.id)
        bridge.start()
        bridge.submit_turn("hello")
        assert _until(lambda: TaskQueue().has_queued(sid), 10), "the chat was not queued"
        assert bridge.busy
        bridge.stop_turn()
        assert _until(lambda: (STOPPED_NOTE,) in events.of("system_note"), 10)
        assert not bridge.busy
        assert events.of("presence")[-1] == ("idle", "")
        assert not TaskQueue().has_queued(sid)
        assert TaskQueue().should_stop(sid)
    finally:
        if sid:
            TaskQueue().clear_stop(sid)
        bridge.shutdown()
