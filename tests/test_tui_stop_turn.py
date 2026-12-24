# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Stopping the reply from the terminal app: esc and `interrupt`.

Attached to the service (vaf/cli/tui_app/service_bridge.py), the bridge sends the
service's `stop_generation` for the chat on screen, only while a turn runs there, and takes
`generation_stopped` as the acknowledgement it is: the bubble stays open, and the stopped
turn's own frames end it. The bridge knows the turn of each message it sent (`chat_queued`),
so a message ends with ITS turn's `message_complete` or `turn_left_queue` and with no other's.
What a turn is doing is read from the frames' types and ids, never from the text the model
writes. In-process (`vaf run`) a reply cannot be stopped yet, and
the bridge says so and changes nothing. `attach_harness.FakeService` plays the service; one
test runs the real server. Each test names the mutation it catches.
"""
import itertools
import json
import os
import random
from collections import deque
from types import SimpleNamespace

import pytest

from attach_harness import press
from test_tui_service_bridge import (  # noqa: F401  (fixtures used by name)
    CHAT, _notes, _run, _settle, _start, _until, attached_app, boot, live_service)
from test_agent_events_web_sink import web  # noqa: F401  (fixture)
from test_runner_turn_binding import (OWNER_SCOPE, OWNER_SESSION, _Provider, _run_loop,
                                      world)  # noqa: F401  (fixture)
from test_stop_flag_lifetime import _add, tq  # noqa: F401  (fixture)


# How the runner ends a stopped turn's text: both are also text a model can write.
NOTICES = ("*[Generation stopped]*", "[Generation stopped by user]")
_barriers = itertools.count(1)


def _handled(service, events, sid=CHAT):
    """Wait until the bridge has handled every frame pushed so far, to its last event: the
    reader takes frames one after another, so the note of a frame pushed now comes after all
    of them. `sid`: the chat on screen once those frames were handled."""
    mark = f"barrier {next(_barriers)}"
    service.push({"type": "new_log", "sessionId": sid,
                  "entry": {"source": "test", "message": mark}})
    assert _until(lambda: any(note[1] == mark for note in events.of("event_note")))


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
    that round ends, so a second press sends no second stop (it would drop a message sent
    after the first). The bar keeps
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
    _handled(boot.service, events)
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
    _handled(boot.service, events)
    assert events.of("turn_finished") == [(True,)]
    assert events.of("presence")[-1] == ("idle", "")
    assert not bridge.turn_running
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "thinking"})
    assert _until(lambda: bridge.turn_running)
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 2


def test_a_message_sent_after_the_stop_survives_it(boot):
    """The service handles one connection's frames in order: a message sent after the stop
    is queued after the stop dropped the queue, so the service keeps it. It stays counted and
    keeps its refusal record while the stop ends what it was pressed for. MUTATION: end every
    message of the chat with the stop; drop every message request of the chat - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("stop_generation")
    _running(boot, bridge, events)
    bridge.stop_turn()
    boot.service.silent.add("chat")
    bridge.submit_turn("do this instead")
    boot.service.push({"type": "generation_stopped", "sessionId": CHAT, "subagentsKept": False})
    boot.service.drop_waiting(CHAT)
    assert _until(lambda: (STOPPED_NOTE,) in events.of("system_note"))
    assert bridge.busy
    boot.service.push({"type": "error", "code": "access_denied", "message": "Access denied",
                       "command": "chat"})
    assert _until(lambda: any("refused that message" in n[1] for n in events.of("event_note")))
    assert not bridge.busy


def test_the_stopped_rounds_end_takes_nothing_off_a_later_message(boot):
    """The stop is acknowledged while its round still streams, a message is sent after the
    stop, then the stopped round ends: that end names the stopped turn, so the later message
    stays counted. MUTATION: let any end end the oldest message - red."""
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
    _handled(boot.service, events)
    assert (STOPPED_NOTE,) in events.of("system_note")
    assert bridge.busy
    # The later message waits for its own turn: the bar says so, not "ready".
    assert events.of("presence")[-1] == ("thinking", "")
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Done."})
    assert _until(lambda: not bridge.busy)


# ── a stop pressed before any frame of its turn was seen ────────────────────────────

@pytest.mark.parametrize("notice", NOTICES)
def test_a_reply_that_quotes_a_stop_notice_changes_nothing(boot, notice):
    """A stop acknowledged before any frame, then the next message's reply ends, mid-stream
    and at its end, in the text the runner ends a stopped turn with: the model wrote it, so
    the chat is not stopping (esc still stops that reply), the count stays until the turn's
    end, and that end takes it off. MUTATION: put the chat back to stopping on a text that
    ends in a notice; let an end that carries a notice take nothing off - red."""
    bridge, events = boot.run(CHAT)
    text = f"The log line reads: {notice}"
    _running(boot, bridge, events)
    bridge.stop_turn()
    _handled(boot.service, events)
    assert not bridge.busy
    bridge.submit_turn("what does the log say?")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": text})
    _handled(boot.service, events)
    assert bridge.busy and events.of("presence")[-1] == ("talking", "")
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": text})
    _handled(boot.service, events)
    assert not bridge.busy and not bridge.turn_running
    assert events.of("presence")[-1] == ("idle", "")

    bridge.submit_turn("and the first line?")
    bridge.stop_turn()
    _handled(boot.service, events)
    bridge.submit_turn("again, please")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": text})
    _handled(boot.service, events)
    assert len(_stops(boot.service)) == 2
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 3, "the reply could not be stopped any more"


def test_a_stop_before_the_first_frame_waits_for_the_turns_real_end(boot):
    """The stopped turn had left the queue without a frame seen: the chat stays "stopping" past
    the acknowledgement, a message sent meanwhile stays counted through that turn's late
    notice and end, "Stopped." is said below them, and the new message can be stopped.
    MUTATION: end the stop with the acknowledgement; end a message by count - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    boot.service.take(CHAT)
    bridge.stop_turn()
    _handled(boot.service, events)
    assert events.of("system_note") == [] and bridge.busy
    assert events.of("presence")[-1] == ("stopping", "")
    bridge.submit_turn("do this instead")
    for kind in ("agent_message_update", "message_complete"):
        boot.service.push({"type": kind, "sessionId": CHAT, "role": "assistant",
                           "content": NOTICES[1]})
    _handled(boot.service, events)
    assert events.of("system_note") == [(STOPPED_NOTE,)]
    names = events.names()
    assert names.index("system_note") > names.index("turn_finished")
    assert bridge.busy and events.of("presence")[-1] == ("thinking", "")
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 2, "the new message could not be stopped"
    _handled(boot.service, events)
    assert not bridge.busy and not bridge.turn_running
    assert events.of("system_note") == [(STOPPED_NOTE,)] * 2


def test_opening_the_stopping_chat_again_keeps_the_bar(boot):
    """The chat on screen is opened again while its reply is being stopped: the bar keeps
    saying "stopping". MUTATION: draw the opened chat's presence past `_presence` - red."""
    bridge, events = boot.run(CHAT)
    boot.service.silent.add("stop_generation")
    _running(boot, bridge, events)
    bridge.stop_turn()
    bridge.load_session(CHAT)
    _handled(boot.service, events)
    assert events.of("session_switched")
    assert events.of("presence")[-1] == ("stopping", "")


def test_an_earlier_stops_answer_is_not_the_new_ones(boot):
    """The chat is being opened again when esc is pressed; the service had found it idle, so
    the opened chat is no longer stopping. The next message is stopped too, and only then does
    the first stop's answer arrive: it acknowledges the first stop, not this one, so the new
    message stays counted until its own. MUTATION: take any acknowledgement for the stop at
    hand - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    boot.service.silent.update(("load_session", "stop_generation", "chat"))
    bridge.load_session(CHAT)
    bridge.stop_turn()
    boot.service.push({"type": "history_update", "sessionId": CHAT, "isActive": False,
                       "messages": []})
    _handled(boot.service, events)
    assert not bridge.busy and events.of("presence")[-1] == ("idle", "")
    bridge.submit_turn("next")
    bridge.stop_turn()
    ack = {"type": "generation_stopped", "sessionId": CHAT, "subagentsKept": False}
    boot.service.push(ack)
    _handled(boot.service, events)
    assert bridge.busy and events.of("presence")[-1] == ("stopping", "")
    assert events.of("system_note") == []
    boot.service.push({"type": "chat_queued", "sessionId": CHAT, "turnId": "t-next",
                       "client_id": boot.service.sent[-2]["client_id"]})
    boot.service.push(ack)
    boot.service.left(CHAT, "t-next", dropped=True)
    _handled(boot.service, events)
    assert not bridge.busy and events.of("system_note") == [(STOPPED_NOTE,)]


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


def test_a_stopped_chat_left_before_its_end_is_not_stopping_on_return(boot):
    """Stop, acknowledged while the round streams, then another chat is opened and the
    stopped round ends off the screen, where nothing waits for it: back in the chat, the bar
    says it is idle and its next turn can be stopped. MUTATION: keep the chat stopping when it
    is left (`_stop_sent` in `_on_history`) - red."""
    other = "web_chat-other-0002"
    boot.service.chats[other] = []
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello"})
    _handled(boot.service, events)
    bridge.stop_turn()
    _handled(boot.service, events)
    assert events.of("presence")[-1] == ("stopping", "")
    bridge.load_session(other)
    _handled(boot.service, events, other)
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Hello"})
    bridge.load_session(CHAT)
    _handled(boot.service, events)
    assert bridge.session.id == CHAT
    assert events.of("presence")[-1] == ("idle", "")
    bridge.submit_turn("go on")
    assert events.of("presence")[-1] == ("thinking", "")
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 2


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
    drops whatever waits in the chat, a browser's message included). MUTATION: send
    whenever asked; note on the key too - red."""
    from vaf.cli.tui_app.service_bridge import NOTHING_RUNNING_NOTE
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.stop_turn(from_key=True)
    assert events.of("system_note") == []
    bridge.stop_turn()
    assert events.of("system_note") == [(NOTHING_RUNNING_NOTE,)]
    assert _stops(boot.service) == []


# ── a message ends with its own turn ───────────────────────────────────────────────

def test_a_stop_from_elsewhere_that_drops_a_message(boot):
    """A browser's Stop: this terminal's running reply winds down and its two waiting
    messages leave the queue. Once the reply ended the bar says "ready", nothing is counted,
    esc sends nothing, and the drop is said once, below the closed bubble. MUTATION: ignore
    `turn_left_queue`; say the note inside the round; say it per message - red."""
    from vaf.cli.tui_app.service_bridge import DROPPED_ELSEWHERE_NOTE
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello"})
    for text in ("and then this", "and that"):
        bridge.submit_turn(text)
    boot.service.drop_waiting(CHAT)
    _handled(boot.service, events)
    assert events.of("system_note") == [] and bridge.busy
    final = "Hello\n\n*[Generation stopped]*"
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": final})
    _handled(boot.service, events)
    assert events.of("system_note") == [(DROPPED_ELSEWHERE_NOTE,)]
    names = events.names()
    assert names.index("system_note") > names.index("turn_finished")
    assert not bridge.busy and not bridge.turn_running
    assert events.of("presence")[-1] == ("idle", "")
    bridge.stop_turn(from_key=True)
    assert _stops(boot.service) == []


def test_two_stops_from_elsewhere_are_two_notes(boot):
    """Two waiting messages dropped at once, new ones sent and dropped too: each burst is said
    once, at once, since no reply is open. MUTATIONS: say the note once per chat - red; say it
    per message - red."""
    from vaf.cli.tui_app.service_bridge import DROPPED_ELSEWHERE_NOTE
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for told in (1, 2):
        bridge.submit_turn("hello")
        bridge.submit_turn("and this")
        boot.service.drop_waiting(CHAT)
        _handled(boot.service, events)
        assert events.of("system_note") == [(DROPPED_ELSEWHERE_NOTE,)] * told
        assert not bridge.busy and events.of("presence")[-1] == ("idle", "")


@pytest.mark.parametrize("ends", ("a browser's turn", "a sub-agent's summary"))
def test_another_turns_end_ends_no_message_of_this_terminal(boot, ends):
    """Another turn of the chat ends while this terminal's message waits: the message stays
    counted and stoppable, and its own end ends it. MUTATION: end the oldest message on any
    end - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    turn = "turn-of-a-browser" if ends == "a browser's turn" else None
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "role": "assistant",
                       "content": "For somebody else", "turnId": turn})
    bridge.submit_turn("mine")
    boot.service.push({"type": "message_complete", "sessionId": CHAT,
                       "content": "For somebody else", "turnId": turn})
    _handled(boot.service, events)
    assert bridge.busy and events.of("presence")[-1] == ("thinking", "")
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "For you"})
    _handled(boot.service, events)
    assert not bridge.busy and events.of("presence")[-1] == ("idle", "")


def test_a_tool_only_correction_leaves_nothing_running(boot):
    """The answer ended, then the service corrects it by calling a tool: that second pass ends
    too, so the bar says "ready", esc sends nothing, and esc during the next reply stops it.
    MUTATION: keep the chat running past `turn_left_queue` and the empty end - red."""
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    turn = boot.service.take(CHAT)
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "On it."})
    for sub in ("start", "end"):
        boot.service.push({"type": "tool_update", "sessionId": CHAT, "subType": sub,
                           "name": "coding_agent", "toolId": "c1", "turnId": turn})
    _handled(boot.service, events)
    assert bridge.turn_running
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "",
                       "turnId": turn})
    boot.service.left(CHAT, turn)
    _handled(boot.service, events)
    assert not bridge.turn_running and events.of("presence")[-1] == ("idle", "")
    bridge.stop_turn(from_key=True)
    assert _stops(boot.service) == []
    bridge.submit_turn("go on")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Sure"})
    _handled(boot.service, events)
    bridge.stop_turn(from_key=True)
    assert len(_stops(boot.service)) == 1


def test_a_turn_that_left_without_an_end_is_closed(boot):
    """A turn that streamed leaves the queue with no `message_complete`: its bubble is closed
    and the message ends. A late frame of it does not start it again. MUTATION: ignore
    `turn_left_queue` with `dropped` false; count a late frame as a running turn - red."""
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    turn = boot.service.take(CHAT)
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello"})
    boot.service.left(CHAT, turn)
    _handled(boot.service, events)
    assert len(events.of("agent_message_done")) == 1 and events.of("turn_finished") == [(False,)]
    assert not bridge.busy and events.of("presence")[-1] == ("idle", "")
    boot.service.push({"type": "tool_update", "sessionId": CHAT, "subType": "end",
                       "name": "web_search", "toolId": "c9", "turnId": turn})
    _handled(boot.service, events)
    assert not bridge.turn_running


def test_an_idle_state_before_the_departure_leaves_no_open_bubble(boot):
    """A turn streams, its state says `idle`, and it leaves the queue without its
    `message_complete` (a terminal process that dies between the two): the bubble is closed
    all the same, so the next turn's text is shown. MUTATION: close only a turn seen
    running - red."""
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    turn = boot.service.take(CHAT)
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello"})
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "idle"})
    boot.service.left(CHAT, turn)
    boot.service.end(CHAT)
    _handled(boot.service, events)
    assert len(events.of("agent_message_done")) == 1 and not bridge.busy
    bridge.submit_turn("again")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Bye"})
    _handled(boot.service, events)
    assert events.of("agent_chunk") == [("Hello",), ("Bye",)]


@pytest.mark.parametrize("code", ("invalid_command", "failed"))
def test_a_message_the_service_could_not_take_ends(boot, code):
    """An error other than a refusal that answers a `chat`: that message never becomes a turn,
    so nothing else would end it. The one sent before it, which was answered, stays. MUTATION:
    end a message only on `access_denied` - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("taken")
    _handled(boot.service, events)
    boot.service.silent.add("chat")
    bridge.submit_turn("not taken")
    boot.service.push({"type": "error", "code": code, "message": "Not taken", "command": "chat"})
    _handled(boot.service, events)
    assert ("Not taken",) in events.of("system_note")
    assert list(bridge._unfinished[CHAT].values()) == boot.service.turns[CHAT]
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Done"})
    _handled(boot.service, events)
    assert not bridge.busy


def test_an_end_that_overtakes_the_answer_still_ends_its_message(boot):
    """The turn's end is handled before the answer that names the message. MUTATION: forget
    the ended turns - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("chat")
    bridge.submit_turn("one")
    bridge.submit_turn("two")
    one, two = [f["client_id"] for f in boot.service.sent if f["type"] == "chat"]
    boot.service.push({"type": "chat_queued", "sessionId": CHAT, "client_id": one,
                       "turnId": "t1"})
    boot.service.left(CHAT, "t2", dropped=True)
    boot.service.push({"type": "chat_queued", "sessionId": CHAT, "client_id": two,
                       "turnId": "t2"})
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Done",
                       "turnId": "t1"})
    _handled(boot.service, events)
    assert not bridge.busy and not bridge.turn_running


def test_a_chat_opened_again_forgets_what_ended_meanwhile(boot):
    """Two messages wait in A; B is opened, and a browser's Stop drops one of them, which only
    the connections showing A are told. Back in A, whose other message still waits, exactly
    that one is counted. MUTATION: ignore the transcript's turns when a chat is opened - red."""
    other = "web_chat-other-0002"
    boot.service.chats[other] = []
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("first")
    bridge.submit_turn("second")
    bridge.load_session(other)
    _handled(boot.service, events, other)
    first, second = boot.service.turns[CHAT]
    boot.service.turns[CHAT] = [second]
    bridge.load_session(CHAT)
    _handled(boot.service, events)
    assert bridge.busy and events.of("presence")[-1] == ("thinking", "")
    assert list(bridge._unfinished[CHAT].values()) == [second]
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Done"})
    _handled(boot.service, events)
    assert not bridge.busy


# ── a service from before `chat_queued` ─────────────────────────────────────────────

def test_a_service_that_answers_no_message(boot):
    """It sends neither `chat_queued` nor `turn_left_queue`: each turn's `message_complete` ends
    the oldest message, and a stop ends what it was pressed for. MUTATION: drop the
    fallback; let the acknowledgement leave an unanswered message counted - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_DROPPED_NOTE, STOPPED_NOTE
    boot.service.legacy = True
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for text in ("one", "two"):
        bridge.submit_turn(text)
    for left in (True, False):
        boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Done"})
        _handled(boot.service, events)
        assert bridge.busy is left
    assert events.of("presence")[-1] == ("idle", "")

    for text in ("three", "four"):
        bridge.submit_turn(text)
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Once"})
    _handled(boot.service, events)
    bridge.stop_turn()
    bridge.submit_turn("five")
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Once"})
    _handled(boot.service, events)
    assert events.of("system_note") == [(STOPPED_NOTE + STOPPED_DROPPED_NOTE,)]
    assert bridge.busy, "the stopped round's end ended a message sent after the stop"
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Done"})
    _handled(boot.service, events)
    assert not bridge.busy and not bridge.turn_running


def test_the_first_answer_counts_a_message_taken_for_ended_again(boot):
    """A browser's turn ends while the connection's first message is unanswered: the bridge
    cannot tell the service from one that never answers and takes the message for ended. The
    answer, right behind, counts it again. MUTATION: forget the messages taken for ended -
    red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("chat")
    bridge.submit_turn("hello")
    client = boot.service.sent[-1]["client_id"]
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": "Elsewhere",
                       "turnId": "turn-of-a-browser"})
    _handled(boot.service, events)
    assert not bridge.busy
    boot.service.push({"type": "chat_queued", "sessionId": CHAT, "client_id": client,
                       "turnId": "t1"})
    _handled(boot.service, events)
    assert bridge.busy and events.of("presence")[-1] == ("thinking", "")


# ── the acknowledgement ─────────────────────────────────────────────────────────────

def test_acknowledgement_is_not_the_end(boot):
    """A running turn and a queued one; round 1 shows "Hello", the stop is acknowledged, the
    round's last frame brings the stop notice and the turn ends. Busy ends with that end; the
    reply is shown once, in one bubble, ended once; "Stopped." with the
    dropped clause is said after the bubble closed, never inside the round. MUTATION: map
    `generation_stopped` back to the turn's end; reset the feed on the acknowledgement; say the
    note with the acknowledgement; ignore `dropped`; keep an answered message's request, which
    a later refusal would then be given to - red."""
    from vaf.cli.tui_app.service_bridge import STOPPED_DROPPED_NOTE, STOPPED_NOTE
    bridge, events = boot.run(CHAT)
    _running(boot, bridge, events)
    bridge.submit_turn("and then this")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": "Hello"})
    assert _until(lambda: events.of("agent_chunk"))
    bridge.stop_turn()
    _handled(boot.service, events)
    assert bridge.busy, "the running turn has not ended"
    assert [a for a in bridge._asks if a["kind"] == "chat"] == []
    assert events.of("presence")[-1] == ("stopping", "")
    assert events.of("system_note") == []
    assert events.of("turn_finished") == [] and events.of("agent_message_done") == []
    final = "Hello wor\n\n*[Generation stopped]*"
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "round": 1,
                       "role": "assistant", "content": final})
    boot.service.push({"type": "message_complete", "sessionId": CHAT, "content": final})
    _handled(boot.service, events)
    assert "".join(c[0] for c in events.of("agent_chunk")) == final
    assert len(events.of("agent_message_start")) == 1
    assert len(events.of("agent_message_done")) == 1
    assert events.of("turn_finished") == [(False,)]
    assert not bridge.busy and not bridge.turn_running
    assert events.of("system_note") == [(STOPPED_NOTE + STOPPED_DROPPED_NOTE,)]
    names = events.names()
    assert names.index("system_note") > names.index("turn_finished")
    assert events.of("presence")[-1] == ("idle", "")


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
    """Stop in A, open B, A's acknowledgement arrives: nothing is drawn. The word that A's
    message was dropped goes to the connections showing A, which this one no longer does: back
    in A, where nothing runs, it is not counted any more, nor is the stop (a turn seen running
    can be stopped again). MUTATION: handle it like the chat on screen; ignore `isActive` when
    a chat is opened - red."""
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
    boot.service.turns[CHAT] = []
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
        assert await _settle(pilot, lambda: _stops(service))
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


@pytest.mark.parametrize("said", [("Once upon a time, ", "the sea was "), ()],
                         ids=["mid-text", "before-any-text"])
def test_the_runners_own_frames_draw_one_stopped_bubble(attached_app, world, tq, web,
                                                        monkeypatch, said):
    """The frames of a stopped turn as the real runner and the real engine send them, recorded
    off a socket and replayed into the app: one bubble with the text and one notice, and
    nothing below it. Three bubbles before, the engine having narrated the stop into its own
    reply. MUTATION: narrate the stop in the engine's stream check, or after the stream - red."""
    from test_agent_events_web_sink import _Sock, _take
    from test_stopped_turn_is_stored import MARK, _press
    from test_stream_callback_errors import serve
    from vaf.cli.tui_app.widgets import AgentMessage, UserMessage
    from vaf.core import agent_events
    # The scripted turn is over within one window of the narration's throttle, which would
    # swallow the very lines this test is about; a person's reply takes longer.
    monkeypatch.setattr("vaf.harness.web_interface.LOG_PUSH_THROTTLE_SEC", 0.0)
    sock = web.socks["runner"] = _Sock()
    web.active_connections.append(sock)
    web.subscribe_to_session(sock, OWNER_SESSION)
    web.set_connection_user(sock, OWNER_SCOPE)
    monkeypatch.setattr("vaf.core.task_queue.declare_wake_runner", lambda *a, **k: None)
    agent = world.make()
    serve(agent, monkeypatch, "api", [[*said, _press, "never shown"]])
    _add(tq, "tell me about the sea")
    _run_loop(monkeypatch, agent, [], None, _Provider(), web=web, queue=tq)
    # The app's own process has no listener that would hear the replay again.
    frames = [json.loads(raw) for raw in _take(web)["runner"]]
    monkeypatch.setattr(agent_events, "_listeners", ())
    kinds = [f["type"] for f in frames]
    assert "message_complete" in kinds and "agent_message_update" in kinds, kinds
    assert not [f for f in frames if "[Error]" in json.dumps(f)]
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        await pilot.pause()
        app._send_user("tell me about the sea")
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 2)
        for frame in frames:
            if frame["type"] in ("history_update", "turn_left_queue"):
                continue
            frame.pop("turnId", None)
            service.push(dict(frame, **({"sessionId": CHAT} if "sessionId" in frame else {})))
        assert await _settle(pilot, lambda: not attached_app.bridge.busy)
        await pilot.pause(0.2)
        kids = list(app.transcript.children)
        turn = kids[[i for i, w in enumerate(kids) if isinstance(w, UserMessage)][-1] + 1:]
        bubbles = [i for i, w in enumerate(turn) if isinstance(w, AgentMessage)]
        assert len(bubbles) == 1, [type(w).__name__ for w in turn]
        assert turn[bubbles[0]:] == [turn[bubbles[0]]], [type(w).__name__ for w in turn]
        text = turn[bubbles[0]]._answer
        assert text.strip() == ("".join(said) + "\n\n" + MARK).strip()
    _run(app, drive)


def test_a_browsers_stop_on_screen(attached_app):
    """The waiting message a browser's Stop dropped, in the app: the top bar says "ready", the
    note stands once, and the next message is sent without the "queued" note. MUTATION: ignore
    `turn_left_queue` - red."""
    from vaf.cli.tui_app.service_bridge import DROPPED_ELSEWHERE_NOTE
    from vaf.cli.tui_app.widgets import TopBar
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service

    async def drive(pilot):
        await pilot.pause()
        top = app.query_one("#topbar", TopBar)
        app._send_user("hello")
        assert await _settle(pilot, lambda: "working" in top._shown_left)
        service.drop_waiting(CHAT)
        assert await _settle(pilot, lambda: "ready" in top._shown_left)
        said = [note for note in _notes(app) if DROPPED_ELSEWHERE_NOTE in note]
        assert len(said) == 1 and _notes(app) == said
        app._send_user("hello again")
        assert await _settle(pilot, lambda: service.sent_types().count("chat") == 2)
        await pilot.pause(0.1)
        assert _notes(app) == said
        assert _stops(service) == []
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


def test_the_model_chip_stays_while_the_row_holds_it(attached_app):
    """The chip gives way only when the row cannot hold it: with exactly as many cells as the
    bar's content has it stays, with one more it goes. MUTATION: take the bar's padding off
    the width a second time - red."""
    from vaf.cli.tui_app.widgets import TopBar
    app = attached_app.app

    async def drive(pilot):
        await pilot.pause()
        top = app.query_one("#topbar", TopBar)
        assert top.size.width == 30 - 2         # one cell of padding each side
        top.mic_on = False
        top.session_name = "sea"
        used = top._LEFT_FIXED + len("sea") + len("ready")
        top.model_chip = "m" * (top.size.width - used)
        assert top.model_chip in top._shown_right
        assert top._left.size.width + top._right.size.width <= top.size.width
        top.model_chip += "m"
        assert top._shown_right == ""
    _run(app, drive, size=(30, 24))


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
        await press(pilot, "escape")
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
    monkeypatch.setitem(vars(vaf), "stop_session", lambda *a, **k: calls.append(("vaf", a)))
    monkeypatch.setattr(revocation, "stop_session", lambda *a, **k: calls.append(("rev", a)))
    for name in ("request_stop", "stop_chat"):
        monkeypatch.setattr(TaskQueue, name, lambda self, *a: calls.append(("tq", a)))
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
        # Nothing of the chat ran: no flag is left for its next message.
        assert not TaskQueue().should_stop(sid)
    finally:
        bridge.shutdown()


# ── sequences: no stop goes out that nothing waits for ──────────────────────────────

class _Wire:
    """The service as this terminal meets it, on the real `TaskQueue`: frames wait on both
    ways until a step delivers them, two workers run the chats' turns with the runner's stop
    checks (before the turn, before each chunk) and the frames it ends a turn with
    (vaf/core/headless_runner.py), the drain's summary holds a chat's claim, and a stop is
    `TaskQueue.stop_chat`, which arms the flag only while the chat runs. A `chat` frame is
    answered with `chat_queued`; the queue's own `turn_left_queue` events become frames; a
    chat's frames reach this terminal only while it is subscribed to that chat, except
    `message_complete`, which reaches every connection of the account (web_interface.py), and
    the answers to its own frames, which go to its socket. A
    turn may run the correction pass after its answer (a tool, then an empty end), and may
    leave without `message_complete` (its worker asks for the next task)."""

    def __init__(self, queue, chats, rng):
        self.queue, self.chats, self.rng = queue, chats, rng
        self.up, self.down = deque(), deque()
        self.workers = {name: None for name in ("w1", "w2")}
        self.claims = set()
        self.stopped = []               # (chat, was a stop handled while that turn ran)
        self.asked = set()              # chats with a stop handled while a turn of it ran
        self.presses = []               # (frame, chat on screen, did anything of it go on)
        self.shown = lambda: ""
        self.subscribed = chats[0]
        self.mine = {}                  # turn id -> chat, this terminal's messages that wait
                                        # or run
        self.dropped = 0

    # the socket's surface
    def send(self, kind, **fields):
        frame = dict(fields, type=kind)
        if kind == "stop_generation":
            self.presses.append((frame, self.shown(), self.goes_on(frame.get("sessionId"))))
        self.up.append(frame)

    def close(self):
        pass

    def goes_on(self, sid):
        """Something of the chat is queued or runs, or a frame that says so (a message going
        up, a turn's frames coming down) is still on its way."""
        return (self.queue.is_busy_for_session(sid)
                or any(f["type"] == "chat" and f["sessionId"] == sid for f in self.up)
                or any(f["type"] not in ("history_update", "generation_stopped")
                       and f["sessionId"] == sid for f in self.down))

    def tell(self, kind, sid, **fields):
        if sid == self.subscribed or kind in ("message_complete", "chat_queued",
                                              "history_update", "generation_stopped"):
            self.down.append(dict(fields, type=kind, sessionId=sid))

    def hear(self, event):
        """The web interface's listener: the queue's word that a turn left it."""
        if event.type == "turn_left_queue" and event.session_id in self.chats:
            self.dropped += bool(event.data["dropped"])
            self.mine.pop(event.data["turnId"], None)
            self.tell("turn_left_queue", event.session_id, **event.data)

    # steps
    def handle(self):
        """The service handles the terminal's next frame."""
        if not self.up:
            return
        frame = self.up.popleft()
        if frame["type"] == "chat":
            sid = self.subscribed = frame["sessionId"]
            task = self.queue.add(sid, "a message")
            self.mine[task.turn_id] = sid
            self.tell("chat_queued", sid, turnId=task.turn_id,
                      client_id=frame.get("client_id", ""))
        elif frame["type"] == "load_session":
            sid = self.subscribed = frame["id"]
            waiting = [{"role": "user", "content": "a message", "turnId": t.turn_id}
                       for t in self.queue.pending_for_session(sid)]
            self.tell("history_update", sid, isActive=self.queue.is_busy_for_session(sid),
                      messages=[{"role": "user", "content": "hi"}, *waiting])
        elif frame["type"] == "stop_generation":
            self.stop(frame["sessionId"])
            self.tell("generation_stopped", frame["sessionId"], subagentsKept=False)

    def stop(self, sid):
        """A stop the service handles: the terminal's, or a browser's (which is not told to
        the terminal but by the queue's own events)."""
        _dropped, armed = self.queue.stop_chat(sid)
        if armed:
            self.asked.add(sid)

    def text(self):
        """What a model writes: now and then exactly what the runner writes on a stop."""
        return self.rng.choice(("Hello", "Hello there", *NOTICES,
                                *(f"The log says {n}" for n in NOTICES)))

    def work(self, name):
        """One step of a worker: take a task, check, write, end, leave the queue."""
        turn = self.workers[name]
        if turn is None:
            task = self.queue.get(timeout=0, worker_id=name)
            if task is not None:
                self.asked.discard(task.session_id)
                self.workers[name] = {"sid": task.session_id, "begun": False, "text": "",
                                      "ended": False, "id": task.turn_id, "correct": False}
            return
        sid = turn["sid"]
        if turn["correct"]:
            # The correction pass that only calls a tool: its card, then its own end.
            for sub in ("start", "end"):
                self.tell("tool_update", sid, subType=sub, name="coding_agent", toolId="c",
                          turnId=turn["id"])
            self.tell("message_complete", sid, content="", turnId=turn["id"])
            turn["correct"] = False
        elif turn["ended"]:
            self.queue.task_done(worker_id=name)
            self.workers[name] = None
            self.asked.discard(sid)
        elif self.queue.should_stop(sid):
            self.queue.clear_stop(sid)
            self.stopped.append((sid, sid in self.asked))
            text = f"{turn['text']}\n\n{NOTICES[0]}".strip() if turn["begun"] else NOTICES[1]
            self.end(turn, text)
        elif turn["begun"] and self.rng.random() < 0.05:
            # An exit without an end: the worker's next `get` releases the chat.
            self.workers[name] = None
        elif turn["begun"] and self.rng.random() < 0.4:
            self.end(turn, turn["text"])
            turn["correct"] = self.rng.random() < 0.2
        elif self.rng.random() < 0.3:
            turn["begun"] = True
            for sub in ("start", "end"):
                self.tell("tool_update", sid, subType=sub, name="web_search", toolId="t",
                          turnId=turn["id"])
        else:
            turn["begun"] = True
            turn["text"] = f"{turn['text']} {self.text()}".strip()
            self.tell("agent_message_update", sid, role="assistant", round=1,
                      content=turn["text"], turnId=turn["id"])

    def end(self, turn, text):
        self.tell("agent_message_update", turn["sid"], role="assistant", round=1, content=text,
                  turnId=turn["id"])
        self.tell("message_complete", turn["sid"], content=text, turnId=turn["id"])
        turn["ended"] = True
        self.mine.pop(turn["id"], None)

    def drain(self, sid):
        """The summary turn after a sub-agent: under the chat's claim, never queued, and no
        turn of the queue (its frames name none)."""
        if sid in self.claims:
            text = self.text()
            self.tell("agent_message_update", sid, role="assistant", content=text, turnId=None)
            self.tell("message_complete", sid, content=text, turnId=None)
            self.claims.discard(sid)
            self.queue.release_session_claim(sid)
        elif self.queue.try_claim_session(sid):
            self.claims.add(sid)

    def idle(self):
        return not (self.up or self.down or self.claims or any(self.workers.values())
                    or self.queue.is_busy() or any(self.queue.has_queued(s) for s in self.chats))


def _one_sequence(queue, rng, chats, steps=40):
    """Random steps of the person, a browser and the service; the broken rules, if any."""
    from attach_harness import Recorder
    from vaf.cli.tui_app.service_bridge import ServiceBridge
    from vaf.core import agent_events
    wire, events, broken = _Wire(queue, chats, rng), Recorder(), []
    bridge = ServiceBridge(wire, events)
    wire.shown = lambda: bridge._shown_id
    bridge.session = SimpleNamespace(id=chats[0], name="", messages=[])
    bridge._shown_id = chats[0]
    answered = []

    def deliver():
        if wire.down:
            frame = wire.down.popleft()
            if frame["type"] == "chat_queued":
                answered.append(frame["turnId"])
            bridge._on_frame(frame)

    acts = {
        # As the app sends it: not while a chat is still being opened.
        "message": lambda: bridge.send_refusal() or bridge.submit_turn("a message"),
        "key": lambda: bridge.stop_turn(from_key=True),
        "command": bridge.stop_turn,
        "browser": lambda: queue.add(rng.choice(chats), "from a browser"),
        "browser_stop": lambda: wire.stop(rng.choice(chats)),
        "open": lambda: bridge.load_session(rng.choice(chats)),
        "handle": wire.handle, "deliver": deliver,
        "work": lambda: wire.work(rng.choice(("w1", "w2"))),
        "drain": lambda: wire.drain(rng.choice(chats)),
    }
    weights = {"message": 3, "key": 3, "command": 2, "browser": 1, "browser_stop": 1, "open": 1,
               "drain": 1, "handle": 7, "deliver": 9, "work": 9}
    agent_events.add_event_listener(wire.hear)
    try:
        for _ in range(steps):
            acts[rng.choices(list(weights), list(weights.values()))[0]]()
            # From the connection's first `chat_queued` on (before it the bridge cannot tell a
            # service that never answers a message, module docstring of service_bridge.py).
            if answered and str(bridge.session.id) in wire.mine.values() and not bridge.busy:
                broken.append("a message of this terminal waits or runs, but is not counted")
                break
        # Everything on its way arrives and every turn ends.
        for _ in range(2000):
            if wire.idle():
                break
            for sid in list(wire.claims):
                wire.drain(sid)
            wire.handle()
            for name in wire.workers:
                wire.work(name)
            deliver()
        else:
            broken.append("the sequence did not come to rest")
    finally:
        agent_events.remove_event_listener(wire.hear)
    if bridge.busy or bridge.turn_running:
        broken.append(f"at rest, but counted as running (busy {bridge.busy})")
    if events.of("presence") and events.of("presence")[-1] != ("idle", ""):
        broken.append(f"at rest, but the bar says {events.of('presence')[-1]}")
    sent = len(wire.presses)
    bridge.stop_turn(from_key=True)
    if len(wire.presses) != sent:
        broken.append("a stop went out at rest")
    for frame, shown, goes_on in wire.presses:
        if frame != {"type": "stop_generation", "sessionId": shown}:
            broken.append(f"a stop named more than the chat on screen ({shown}): {frame}")
        elif not goes_on:
            broken.append(f"a stop went out while nothing of the chat went on: {frame}")
    if not all(asked for _sid, asked in wire.stopped):
        broken.append("a turn was stopped that no stop was pressed for")
    return broken, len(wire.presses), len(wire.stopped), wire.dropped


@pytest.mark.parametrize("seed", (6722, 99))
def test_every_stop_is_for_a_running_turn_of_the_chat_on_screen(seed, monkeypatch):
    """Random sequences of messages, stops, a browser's messages and stops, chat switches and
    the service's own steps, with every frame delayed at random. Every stop names only the chat
    on screen; none goes out while nothing of that chat is queued, runs or is still being
    told; no turn is stopped but by a stop handled while it ran; a message still queued or
    running is counted; and once everything ended nothing is counted as running, without an
    esc. STOP_PROBE_SEQUENCES=<n> for a longer run. MUTATION: count an end that carries a stop
    notice as no end; never take a turn's end off; send a stop whenever esc is pressed; send
    `scope: "all"`; ignore `turn_left_queue` - red."""
    from vaf.core.task_queue import TaskQueue
    monkeypatch.setattr(TaskQueue, "_instance", None)
    queue = TaskQueue()
    count = int(os.environ.get("STOP_PROBE_SEQUENCES", "300"))
    rng = random.Random(seed)
    presses = stopped = dropped = 0
    for n in range(count):
        broken, sent, ended, lost = _one_sequence(queue, rng, (f"chat-a-{n}", f"chat-b-{n}"))
        assert broken == [], f"seed {seed}, sequence {n}: {broken}"
        presses, stopped, dropped = presses + sent, stopped + ended, dropped + lost
    print(f"seed {seed}: {count} sequences, {presses} stops sent, {stopped} turns stopped, "
          f"{dropped} dropped")
    assert presses > count // 3 and stopped > count // 20 and dropped > count // 20, \
        "the sequences no longer stop or drop turns"
