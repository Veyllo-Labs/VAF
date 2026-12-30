# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The attached terminal shows the chat the service sends it (vaf/cli/tui_app/service_bridge.py,
THE CHAT ON SCREEN): whatever the order of messages, chat switches, late answers and refusals,
the chat on screen, the chat this connection is subscribed to and the chat a message goes to are
one. `attach_harness.FakeService` holds the frames back here, so a test decides when the service
gets to one and when its answer is read; two tests ask the real server. Each test names the
mutation it catches.
"""
import random
import threading
import time
from types import SimpleNamespace

import pytest

from attach_harness import FakeService, Recorder
from test_tui_service_bridge import CHAT, _start, _until, boot, live_service  # noqa: F401

OTHER = "web_chat-other-0002"
THIRD = "web_chat-third-0003"
OLDER = [{"role": "user", "content": "older"}]


@pytest.fixture
def held(boot, monkeypatch):  # noqa: F811
    """A bridge on CHAT whose service handles a frame when the test says so, and whose waits for
    a switch run out when the test says so."""
    from vaf.cli.tui_app import service_bridge as sb
    timers = _Timers()
    monkeypatch.setattr(sb, "threading", timers.module)
    service = boot.service
    service.chats[OTHER], service.chats[THIRD] = list(OLDER), list(OLDER)
    bridge, events = boot.run(CHAT)
    service.hold = True

    def answer():
        """The service handles the next frame; the terminal reads everything it sent."""
        assert service.serve()
        _read(service, bridge)

    def sent(kind):
        return [f for f in service.sent if f["type"] == kind]
    del service.sent[:]
    yield SimpleNamespace(service=service, bridge=bridge, events=events, answer=answer,
                          sent=sent, expire=timers.run_out, sb=sb)


class _Timers:
    """`threading` for the bridge, with timers that run out only when `run_out` says so."""

    def __init__(self):
        self.open = []
        timers = self

        class Timer:
            def __init__(self, _seconds, fn, args=()):
                self.fn, self.args = fn, args

            def start(self):
                timers.open.append(self)

            def cancel(self):
                if self in timers.open:
                    timers.open.remove(self)
        self.module = SimpleNamespace(
            Timer=Timer, Lock=threading.Lock, RLock=threading.RLock, Event=threading.Event,
            Thread=threading.Thread)

    def run_out(self):
        waiting, self.open[:] = list(self.open), []
        for timer in waiting:
            timer.fn(*timer.args)


def _read(service, bridge):
    while True:
        try:
            frame = service.recv(0)
        except TimeoutError:
            return
        bridge._on_frame(frame)


def _on_one_chat(held, sid):
    assert (held.bridge._shown_id, held.bridge.session.id, held.service.subscribed) == (
        sid, sid, sid)


def _notes(held):
    return [n[0] for n in held.events.of("system_note")]


# ── a message overtakes a switch whose wait ran out ─────────────────────────────────

def test_a_late_chat_is_not_shown_once_a_message_was_sent(held):
    """A load's wait runs out, a message goes to the chat on screen, then the load's answer
    comes: the message took the service back, so the screen stays. MUTATION: do not mark the
    open requests in `submit_turn` - red."""
    held.bridge.load_session(OTHER)
    held.expire()
    assert held.bridge.submit_turn("to the chat on screen")
    held.answer()                                   # the load
    held.answer()                                   # the message
    _on_one_chat(held, CHAT)
    held.answer()                                   # the chat on screen, asked for once more
    _on_one_chat(held, CHAT)
    assert [f["id"] for f in held.sent("load_session")] == [OTHER, CHAT]
    assert not held.service.waiting and not held.bridge._switches
    assert not any("opened after all" in n for n in _notes(held))
    assert held.events.of("session_switched") == []
    assert held.bridge.busy


def test_a_late_new_chat_is_removed_once_a_message_was_sent(held):
    """The same with a new chat; the empty chat the service made is removed when the service
    finds it untouched, and nothing is said: the person was told it did not open. MUTATION:
    leave it in the list; remove it as a chat the person left (`_husks`) - red."""
    held.bridge.new_session()
    held.expire()
    assert held.bridge.submit_turn("to the chat on screen")
    said = _notes(held)
    held.answer()                                   # the new chat
    held.answer()                                   # the message
    made = held.service.new_id
    assert held.sent("delete_session") == [{"type": "delete_session", "id": made}]
    held.answer()                                   # its removal
    held.answer()                                   # the chat on screen, asked for once more
    assert made not in held.service.chats and not held.service.waiting
    _on_one_chat(held, CHAT)
    assert _notes(held) == said and not held.bridge._unopened


# ── a switch that opens nothing, after one whose answer was not shown ───────────────

def _end_loads_of(held, sid, how):
    """From now on every load of this chat is `refused`, answered as `failed`, or, by a service
    from before that answer, `unanswered`."""
    {"refused": held.service.denied, "failed": held.service.unloadable,
     "unanswered": held.service.unanswered}[how].add(sid)


@pytest.mark.parametrize("second", ["refused", "failed", "unanswered"])
def test_the_chat_on_screen_is_asked_for_again(held, second):
    """A load's wait runs out, another chat is picked, the first answer comes and is not shown,
    then the second one opens nothing: the service is left on the first. The terminal asks for
    the chat on screen, once and without a word. MUTATION: no `_keep_shown` after a refused
    load (refused, failed); none after a wait that ran out (unanswered) - red."""
    _end_loads_of(held, THIRD, second)
    held.bridge.load_session(OTHER)
    held.expire()
    held.bridge.load_session(THIRD)
    held.answer()                                   # the first load
    assert held.service.subscribed == OTHER and held.bridge.session.id == CHAT
    assert len(held.sent("load_session")) == 2      # the second one decides
    held.answer()                                   # the second load
    if second == "unanswered":
        held.expire()
    assert [f["id"] for f in held.sent("load_session")] == [OTHER, THIRD, CHAT]
    said = held.events.of("event_note")
    assert held.bridge.send_refusal() == ""         # a message may go out meanwhile
    held.answer()                                   # the chat on screen
    _on_one_chat(held, CHAT)
    assert not held.service.waiting and not held.bridge._switches
    assert held.events.of("event_note") == said
    assert held.events.of("session_switched") == [] == held.events.of("transcript_replay")


@pytest.mark.parametrize("outcome", ["refused", "failed", "unanswered"])
def test_asking_again_that_fails_says_nothing_and_is_not_repeated(held, outcome):
    """The chat on screen can no longer be loaded. MUTATION: keep the service's chat after the
    refusal; say a refusal or a wait that ran out; ask again when the wait ran out - red."""
    held.bridge.load_session(OTHER)
    held.expire()
    held.bridge.load_session(THIRD)
    held.service.denied.add(THIRD)
    held.answer()
    held.answer()
    _end_loads_of(held, CHAT, outcome)
    said = held.events.of("event_note")
    held.answer()                                   # the chat on screen: refused, or nothing
    held.expire()
    assert [f["id"] for f in held.sent("load_session")] == [OTHER, THIRD, CHAT]
    assert not held.service.waiting and not held.bridge._asks
    assert held.events.of("event_note") == said and _notes(held) == []
    # A repaint is no reason to ask again. MUTATION: leave `_away` set there - red.
    _repaint(held, CHAT)
    assert not held.service.waiting
    # A later message goes to the chat on screen and takes the service there.
    held.service.denied.discard(CHAT)
    assert held.bridge.submit_turn("still here")
    held.answer()
    _on_one_chat(held, CHAT)
    assert not held.service.waiting


@pytest.mark.parametrize("picked", ["load", "new"])
def test_the_chat_picked_last_is_shown_though_the_terminal_asked_again(held, picked):
    """Two switches outlast their waits; the first one's answer is not shown, and when the
    second wait runs out the terminal asks for the chat on screen. The second answer comes
    before that one's: the person picked nothing newer, so its chat opens, a new one is not
    removed, and the service is brought back to it. MUTATION: count the terminal's own request
    as a newer switch - red."""
    held.bridge.load_session(OTHER)
    held.expire()
    held.bridge.load_session(THIRD) if picked == "load" else held.bridge.new_session()
    wanted = THIRD if picked == "load" else held.service.new_id
    held.answer()                                   # the first one
    held.expire()                                   # the second wait: CHAT is asked for
    assert held.sent("load_session")[-1]["id"] == CHAT
    held.answer()                                   # the second one
    assert held.bridge._shown_id == wanted and _notes(held)[-1].endswith("opened after all")
    held.answer()                                   # CHAT
    held.answer()                                   # the chat now on screen
    _on_one_chat(held, wanted)
    assert held.sent("delete_session") == [] and not held.service.waiting
    assert not held.bridge._switches


def test_the_chat_on_screen_is_asked_for_once_at_a_time(held):
    """Two late answers that a message overtook: one request for the chat on screen. MUTATION:
    drop the check for an open one in `_keep_shown` - red."""
    held.bridge.load_session(OTHER)
    held.expire()
    held.bridge.load_session(THIRD)
    held.expire()
    assert held.bridge.submit_turn("to the chat on screen")
    held.answer()
    held.answer()
    assert [f["id"] for f in held.sent("load_session")] == [OTHER, THIRD, CHAT]
    held.answer()                                   # the message
    held.answer()                                   # CHAT
    _on_one_chat(held, CHAT)
    assert not held.service.waiting and not held.bridge._switches


def test_a_repaint_of_another_chat_brings_the_service_back(held):
    """A `history_update` that answers no switch, of a chat that is not on screen: the service
    says it sends that chat. MUTATION: look at the service's chat only for a matched answer -
    red."""
    held.service.subscribed = OTHER
    held.service.push(held.service.history(OTHER))
    _read(held.service, held.bridge)
    held.answer()
    _on_one_chat(held, CHAT)


def test_a_message_that_ended_meanwhile_ends_here_too(held):
    """While the service sent another chat, a stop elsewhere dropped this terminal's message,
    which only the chat's viewers are told. The answer for the chat on screen shows it.
    MUTATION: do not match that answer with the open messages - red."""
    assert held.bridge.submit_turn("waits")
    held.answer()
    held.service.denied.add(THIRD)
    held.bridge.load_session(OTHER)
    held.expire()
    held.bridge.load_session(THIRD)
    held.answer()                                   # the service sends OTHER now
    held.service.turns[CHAT].clear()                # dropped: told to CHAT's viewers alone
    assert held.bridge.busy
    held.answer()                                   # refused: CHAT is asked for again
    held.answer()
    _on_one_chat(held, CHAT)
    assert not held.bridge.busy
    assert held.events.of("presence")[-1] == ("idle", "")


def test_a_message_dropped_before_the_next_one_ends(held):
    """A message waits, a load's wait runs out and the next message overtakes it. The first one
    was dropped while the service sent the other chat: the chat on screen, asked for once more,
    shows that it ended, and the second one still runs. MUTATION: take the overtaken answer for
    a sign that the service is back, and ask nothing - red."""
    assert held.bridge.submit_turn("dropped")
    held.answer()
    held.bridge.load_session(OTHER)
    held.expire()
    assert held.bridge.submit_turn("runs")
    held.answer()                                   # the load
    held.service.turns[CHAT].clear()                # told to CHAT's viewers alone
    held.answer()                                   # the second message
    held.answer()                                   # the chat on screen
    assert list(held.bridge._unfinished[CHAT].values()) == held.service.turns[CHAT]
    _on_one_chat(held, CHAT)


def _repaint(held, sid):
    """What a forgotten credential sends the chat's viewers: the stored messages alone."""
    held.service.push({"type": "history_update", "sessionId": sid,
                       "isActive": bool(held.service.turns.get(sid)),
                       "messages": list(held.service.chats[sid])})
    _read(held.service, held.bridge)


def test_a_repaint_ends_no_message(held):
    """A repaint does not list the messages that wait. MUTATION: match it like a load's
    answer - red."""
    assert held.bridge.submit_turn("waits")
    held.answer()
    _repaint(held, CHAT)
    assert held.bridge.busy


def test_a_repaint_is_not_the_answer_to_an_open_request(held):
    """The service has queued a message (`chat_queued`) and repaints the chat before it gets to
    the terminal's own request for it: the message still waits, and the request still has its
    answer to come. MUTATION: give a repaint to the request of that chat - red."""
    held.bridge.load_session(OTHER)
    held.expire()
    assert held.bridge.submit_turn("waits")
    held.answer()                                   # OTHER: CHAT is asked for again
    held.answer()                                   # the message
    turns = list(held.service.turns[CHAT])
    _repaint(held, CHAT)
    assert held.bridge.busy and list(held.bridge._unfinished[CHAT].values()) == turns
    assert [r["wanted"] for r in held.bridge._switches] == [CHAT]
    held.answer()                                   # CHAT
    assert held.bridge.busy and not held.bridge._switches and not held.service.waiting


def test_the_answer_of_a_request_given_up_still_counts(held):
    """The chat on screen, asked for again, is answered after that wait ran out too. MUTATION:
    match only the answer of a request on the list - red."""
    assert held.bridge.submit_turn("dropped")
    held.answer()
    held.bridge.load_session(OTHER)
    held.expire()
    assert held.bridge.submit_turn("runs")
    held.answer()
    held.service.turns[CHAT].clear()
    held.answer()
    held.expire()                                   # the terminal's own request
    held.answer()
    assert list(held.bridge._unfinished[CHAT].values()) == held.service.turns[CHAT]
    assert not held.service.waiting


def test_a_repaint_does_not_hide_that_the_service_was_away(held):
    """The service was on another chat, a message took it back and the chat on screen is
    repainted while a switch is open: once that switch is refused, the chat is still asked for.
    MUTATION: take the repaint for the answer - red."""
    held.service.denied.add(THIRD)
    held.bridge.load_session(OTHER)
    held.expire()
    assert held.bridge.submit_turn("to the chat on screen")
    held.bridge.load_session(THIRD)
    held.answer()
    held.answer()
    _repaint(held, CHAT)
    held.answer()                                   # refused
    assert [f["id"] for f in held.sent("load_session")] == [OTHER, THIRD, CHAT]


def test_an_older_service_is_not_asked_over_and_over(held):
    """A service whose answers carry no `live` and that is slower than every wait: the chat on
    screen is asked for once. MUTATION: ask again after the wait ran out - red."""
    held.service.legacy = True
    held.bridge.load_session(OTHER)
    held.expire()
    assert held.bridge.submit_turn("to the chat on screen")
    for _ in range(4):
        held.expire()
        if held.service.waiting:
            held.answer()
    assert [f["id"] for f in held.sent("load_session")] == [OTHER, CHAT]
    _on_one_chat(held, CHAT)


# ── a message and a late answer at the same moment ──────────────────────────────────

def test_a_late_answer_while_the_message_goes_out(held):
    """The late answer is read by the reader thread after the message was accepted and before
    its frame goes out: the message goes to the chat on screen and that chat stays. MUTATION:
    mark the open requests after the send - red."""
    held.bridge.load_session(OTHER)
    held.expire()
    readers = []

    def _deliver(_text):
        reader = threading.Thread(target=held.answer, daemon=True)
        reader.start()
        reader.join(10)
        readers.append(reader)
    held.events.turn_started = _deliver
    assert held.bridge.submit_turn("to the chat on screen")
    assert [r.is_alive() for r in readers] == [False]
    assert [f["sessionId"] for f in held.sent("chat")] == [CHAT]
    held.answer()                                   # the message
    _on_one_chat(held, CHAT)
    assert held.events.of("session_switched") == []


def test_a_late_answer_before_the_message_is_accepted(held, monkeypatch):
    """The late answer is read while the message's files are: the other chat opens and the
    message is not sent. MUTATION: drop the check before the marking - red."""
    from vaf.core import at_files
    held.bridge.load_session(OTHER)
    held.expire()
    monkeypatch.setattr(at_files, "read_at_files",
                        lambda text, on_error=None: (held.answer(), {})[1])
    assert held.bridge.submit_turn("read @x") is False
    assert held.sent("chat") == [] and _notes(held)[-1] == held.sb.CHAT_CHANGED_NOTE
    _on_one_chat(held, OTHER)
    assert not held.bridge.busy


# ── a load answered nothing does not take a later load's answer ─────────────────────

@pytest.mark.parametrize("message", ["queued", "refused"])
def test_a_chat_opens_again_after_a_load_answered_nothing(held, message):
    """A load fails without an answer, a message follows, then the same chat is picked again:
    the service's word on the message shows that the first load got none, so the second one's
    answer opens the chat. MUTATION: keep the overtaken requests at `chat_queued` (queued); at
    a refused message (refused) - red."""
    held.service.unanswered.add(OTHER)
    held.bridge.load_session(OTHER)
    held.expire()
    if message == "refused":
        held.service.silent.add("chat")
    assert held.bridge.submit_turn("to the chat on screen")
    held.answer()
    held.answer()
    if message == "refused":
        held.service.push(held.service.denied_frame("chat"))
        _read(held.service, held.bridge)
    held.service.unanswered.discard(OTHER)
    held.bridge.load_session(OTHER)
    held.answer()
    _on_one_chat(held, OTHER)
    assert not held.bridge._switches


def test_a_refusal_ends_the_load_that_waits(held):
    """A chat's load is answered nothing, then the same chat is refused: the second load ends
    at once, so the person can go on. MUTATION: find the refused load by its chat alone - red."""
    held.service.unanswered.add(OTHER)
    held.bridge.load_session(OTHER)
    held.expire()
    held.answer()
    held.service.unanswered.clear()
    held.service.denied.add(OTHER)
    held.bridge.load_session(OTHER)
    held.answer()
    assert held.bridge.send_refusal() == ""


@pytest.mark.parametrize("how, said", [
    ("refused", 'cannot open chat "Plans": this account may not open it'),
    ("failed", 'cannot open chat "Plans": This chat\'s file is there, but VAF cannot read it. '
               "VAF's log usually names the reason"),
    ("gone", 'chat "Plans" does not exist any more')])
def test_a_load_that_cannot_be_done_ends_at_once(held, how, said):
    """Each answer ends the wait without the ten seconds, says why, and leaves the chat on
    screen. MEASURED BEFORE: `failed` showed the service's sentence alone and the terminal went
    on waiting. MUTATIONS: keep the request for anything but `access_denied`; name the chat by its
    id - red."""
    held.bridge._rows = [{"id": OTHER, "name": "Plans"}]
    if how == "gone":
        del held.service.chats[OTHER]
    else:
        _end_loads_of(held, OTHER, how)
    held.bridge.load_session(OTHER)
    held.answer()
    assert held.bridge.send_refusal() == "" and not held.bridge._switches
    assert not held.bridge._asks
    assert held.events.of("event_note") == [
        ("Session", f"{said}; the current chat stays", "error")]
    assert _notes(held) == []
    _on_one_chat(held, CHAT)
    held.bridge.load_session(THIRD)                 # and the next one opens
    held.answer()
    _on_one_chat(held, THIRD)


@pytest.mark.parametrize("how", ["refused", "failed"])
def test_a_late_refusal_does_not_take_the_load_that_waits(held, how):
    """A load is given up and refused after that, while the next one waits: the refusal cannot
    name its load and is said of the one that waits, whose chat still opens when its answer
    comes. MUTATION: take that load off the list - red."""
    _end_loads_of(held, THIRD, how)
    held.bridge.load_session(THIRD)
    held.expire()
    held.bridge.load_session(OTHER)
    held.answer()                                   # the refusal of THIRD
    assert held.bridge.send_refusal() == ""
    held.answer()                                   # OTHER
    _on_one_chat(held, OTHER)
    assert not held.bridge._switches


def test_a_chat_refused_once_opens_when_it_is_allowed(held):
    """The refusal ended that load: a later load of the same chat has its own answer. MUTATION:
    keep every refused load on the list - red."""
    held.service.denied.add(OTHER)
    held.bridge.load_session(OTHER)
    held.answer()
    held.service.denied.clear()
    held.bridge.load_session(OTHER)
    held.answer()
    _on_one_chat(held, OTHER)


def test_a_failed_request_for_a_chat_left_since_asks_for_the_one_shown(held):
    """The terminal asked for the chat on screen twice, then a new chat opened. The first of
    those requests got no answer, so the second one's answer counts as the first's, and the
    second one's wait runs out: the service is on the chat left, and the one on screen is asked
    for. MUTATION: forget there that the service is elsewhere - red."""
    for switch in (lambda: held.bridge.load_session(OTHER),
                   lambda: held.bridge.load_session(THIRD), held.bridge.new_session):
        switch()
        held.expire()
    held.answer()                                   # OTHER: CHAT is asked for
    held.expire()
    held.answer()                                   # THIRD: CHAT is asked for again
    held.answer()                                   # the new chat opens after all
    held.service.unanswered.add(CHAT)
    held.answer()                                   # the first request for CHAT
    held.service.unanswered.clear()
    held.answer()                                   # the second one
    assert held.service.subscribed == CHAT
    held.expire()
    held.answer()
    _on_one_chat(held, held.service.new_id)


def test_the_first_of_two_loads_of_one_chat_is_the_one_answered(held):
    """A load, a new chat and the load again, all slow: each answer finds its own request, so
    the unused new chat is removed. MUTATION: match the last load of a chat - red."""
    held.bridge.load_session(OTHER)
    held.expire()
    held.bridge.new_session()
    held.expire()
    held.bridge.load_session(OTHER)
    held.answer()
    held.answer()
    assert [f["id"] for f in held.sent("delete_session")] == [held.service.new_id]
    held.answer()
    _on_one_chat(held, OTHER)


# ── the real server ─────────────────────────────────────────────────────────────────

def _real_chats(*names):
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core.session import SessionManager
    store = SessionManager()
    made = []
    for name in names:
        chat = store.new(user_scope_id=str(get_local_admin_scope_id()), name=name)
        store.save(chat)
        made.append(chat.id)
    return made


def _answer_to(sock, accept, seconds=10.0):
    end = time.monotonic() + seconds
    seen = []
    while time.monotonic() < end:
        try:
            frame = sock.recv(timeout=max(0.05, end - time.monotonic()))
        except TimeoutError:
            break
        assert frame is not None, "the server closed the connection"
        seen.append(frame)
        if accept(frame):
            return frame, seen
    raise AssertionError([f.get("type") for f in seen])


def test_a_load_that_sends_no_history_does_not_move_the_connection(live_service, monkeypatch):  # noqa: F811
    """The real `/ws`: a load whose `history_update` cannot be built is answered `failed`, and
    the connection stays subscribed where it was; one that works moves it. MUTATION: subscribe
    before the frame is built - red."""
    from vaf.harness import web_server
    from vaf.harness.web_interface import get_web_interface
    from vaf.harness.ws_client import ServiceSocket
    base, token = live_service
    one, two = _real_chats("One", "Two")
    build = web_server._live_history_update

    def _broken(loaded, sid, **kwargs):
        if sid == two:
            raise ValueError("this chat cannot be shown")
        return build(loaded, sid, **kwargs)
    monkeypatch.setattr(web_server, "_live_history_update", _broken)
    manager = get_web_interface()
    sock = ServiceSocket.connect(token, base=base, open_timeout=10)
    try:
        def subscribed():
            return [manager.connection_sessions.get(c) for c in manager.active_connections]
        sock.send("load_session", id=one)       # the connect opened it already, passing over two
        _answer_to(sock, lambda f: f["type"] == "history_update" and f["sessionId"] == one
                   and not f.get("autoLoad"))
        assert subscribed() == [one]
        sock.send("load_session", id=two)
        sock.send("get_tools")                      # answered after the load was handled
        _frame, seen = _answer_to(sock, lambda f: f["type"] == "tools_list")
        assert not [f for f in seen if f["type"] == "history_update"]
        refused = [f for f in seen if f["type"] == "error"]
        assert [(f["code"], f["command"]) for f in refused] == [("failed", "load_session")]
        assert "cannot be shown" not in refused[0]["message"]
        assert subscribed() == [one]
        monkeypatch.setattr(web_server, "_live_history_update", build)
        sock.send("load_session", id=two)
        _answer_to(sock, lambda f: f["type"] == "history_update" and f["sessionId"] == two)
        assert subscribed() == [two]
    finally:
        sock.close()


def test_only_the_chat_opened_at_connect_says_auto_load(live_service):  # noqa: F811
    """The real `/ws`: with `new_session` as the first frame, the chat opened at connect still
    comes first, marked `autoLoad`; the new chat's answer is empty and carries no mark.
    MUTATION: drop the mark on the server; ignore it in the bridge - red."""
    from vaf.cli.tui_app.service_bridge import ServiceBridge
    from vaf.harness.ws_client import ServiceSocket
    base, token = live_service
    known = set(_real_chats("One"))
    sock = ServiceSocket.connect(token, base=base, open_timeout=10)
    frames = []
    read = sock.recv

    def _recv(timeout=None):
        frame = read(timeout)
        frames.append(frame)
        return frame
    sock.recv = _recv
    bridge = ServiceBridge(sock, Recorder())
    try:
        bridge.open_chat(None)
        first, second = [f for f in frames if f and f["type"] == "history_update"]
        assert first.get("autoLoad") is True and "autoLoad" not in second
        assert second["messages"] == [] and second["sessionId"] not in known | {first["sessionId"]}
        assert bridge.session.id == second["sessionId"]
    finally:
        bridge.shutdown()


# ── random orders ───────────────────────────────────────────────────────────────────

_EMPTY, _FOREIGN, _GONE = "web_chat-empty-0004", "web_chat-foreign-0005", "web_chat-gone-0006"
_DAMAGED = "web_chat-damaged-0007"


class _Play:
    """One random run: a person, the service, the wire and the waits, in any order, and the
    connection that ends in the middle. The real bridge is driven frame by frame on this
    thread."""

    def __init__(self, seed, sb, timers, failing, world):
        self.rnd = random.Random(seed)
        self.sb, self.world, self.pid, self.typed = sb, world, 1, 0
        self.sent = []                              # what the connections before were sent
        self.timers, self.failing = timers, failing
        self.service = FakeService(
            {CHAT: list(OLDER), OTHER: list(OLDER), THIRD: list(OLDER), _EMPTY: [],
             _FOREIGN: list(OLDER), _DAMAGED: list(OLDER)}, denied=(_FOREIGN,), store_files=False)
        if failing:                                 # a service that does not answer every load
            self.service.unanswered |= {_GONE, _DAMAGED}
        else:
            self.service.unloadable.add(_DAMAGED)
        self.events = Recorder()
        self.bridge = sb.ServiceBridge(self.service, self.events, token="tok",
                                       token_ends=time.time() + 3600, service=self._process())
        self.bridge.open_chat(self.rnd.choice([None, CHAT, _EMPTY]))
        _read(self.service, self.bridge)
        self.service.hold = True
        self.service.on_send = self._sent
        self.strayed = []                           # messages sent to a chat not on screen
        # The person's last switch while no message followed it, and what the service answered
        # it with; `hidden`: picks whose chat was not on screen once that answer was read.
        self.pick, self.answer, self.hidden = None, None, []
        self.failed = set()                         # chats a load of which got no answer
        self.untold = False                         # a drop this connection was not told of
        self.log = []

    def _sent(self, frame):
        if frame["type"] == "chat" and not (
                frame["sessionId"] == self.bridge._shown_id == self.bridge.session.id):
            self.strayed.append(frame["sessionId"])

    def message(self):
        self.typed += 1
        if self.bridge.send_refusal() == "" and self.bridge.submit_turn(f"message {self.typed}"):
            self.pick = None

    def _process(self):
        from vaf.core.instance import Instance
        return Instance(pid=self.pid, mode="tray")

    def hiccup(self):
        """The connection ends, the service goes on: what it had not read is gone."""
        self._lose(running=True)

    def restart(self):
        """The service ends with everything queued."""
        self._lose(running=False)

    def foreign(self):
        """A turn of a browser's in this chat ends, of which the terminal knows nothing: before the
        service's word on a message it can be taken for that one's end."""
        self.typed += 1
        self.service.push({"type": "message_complete", "sessionId": self.service.subscribed,
                           "content": "", "turnId": f"foreign-{self.typed}"})

    def _too_early(self, _frame):
        """While the chat is asked for on the new connection, nothing else goes out on it."""
        self.typed += 1
        before = len(self.world["service"].sent)
        assert not self.bridge.submit_turn(f"message {self.typed}")
        assert not self.bridge._send("get_sessions")
        assert len(self.world["service"].sent) == before

    def _lose(self, running):
        bridge, before, sid = self.bridge, self.service, self.bridge._shown_id
        text = {f["client_id"]: f["content"] for f in [*self.sent, *before.sent]
                if f["type"] == "chat"}
        waiting = [(s, text[c]) for s, turns in bridge._unfinished.items() for c in turns] + [
            (s, text[c]) for c, s in bridge._guessed.items()]
        open_here = [t for s, t in waiting if s == sid]
        elsewhere = {s: [t for other, t in waiting if other == s] for s, _t in waiting if s != sid}
        self.pid += not running
        after = before.successor(running=running)
        after.on_send = self._too_early
        self.world.update(service=after, process=self._process(),
                          dead=self.rnd.randrange(3))      # tries that find a closed connection
        said = len(self.events.of("system_note"))
        before.close()
        bridge._connection_ended()
        assert bridge._connect_again() and not self.world["dead"]
        self.sent += before.sent
        self.service, self.pick, self.answer = after, None, None
        after.hold, after.on_send = True, self._sent
        if after._inbox.queue and after._inbox.queue[0]["type"] == "live_replay":
            self.deliver()              # right behind the chat, and it decides what was lost
        # The oracle is the service's: a message waits there, is stored there, or is lost.
        now, notes = bridge._shown_id, [n for (n,) in self.events.of("system_note")[said:]]
        waits = [after.texts[t] for t in after.turns.get(now, [])]
        stored = [m["content"] for m in after.chats[now]]
        lost = [t for t in open_here if now != sid or t not in waits + stored]
        named = sum(1 if n == self.sb.CUT_OFF_NOTE else int(n.split("last ")[1].split()[0])
                    for n in notes if n.startswith("The connection ended before your"))
        assert named == len(lost), (named, lost)
        kept = [after.texts[t] for t in bridge._unfinished.get(now, {}).values()]
        assert kept == [t for t in open_here if t not in lost and t not in stored], kept
        for other, texts in elsewhere.items():
            label = self.sb._chat_label(next((r["name"] for r in bridge._rows
                                              if r["id"] == other), ""), other)
            gone = [t for t in texts if t not in [after.texts[i] for i in after.turns.get(other, [])]
                    and t not in [m["content"] for m in after.chats.get(other, [])]]
            told = any(label in n for n in notes if n.startswith("Your last message in"))
            assert told or not gone or (running and not told and self.untold), (other, gone)

    def load(self):
        self._picked(self.bridge.load_session, self.rnd.choice(
            [CHAT, OTHER, THIRD, _EMPTY, _FOREIGN, _GONE, _DAMAGED,
             *(row["id"] for row in self.bridge.list_sessions())]))

    def new(self):
        self._picked(self.bridge.new_session)

    def _picked(self, switch, *args):
        before = len(self.service.sent)
        switch(*args)
        if len(self.service.sent) > before:         # not refused: no other switch was open
            self.pick, self.answer = self.service.sent[-1], None

    def serve(self):
        waiting = self.service.waiting
        if self.failing and waiting and waiting[0]["type"] == "load_session":
            sid = waiting[0]["id"]
            if self.rnd.random() < 0.3:             # this one load fails without an answer
                self.failed.add(sid)
                waiting.pop(0)
                return True
        frame = waiting[0] if waiting else None
        push, told = self.service.push, []
        self.service.push = lambda f: (told.append(f), push(f))
        self.service.serve()
        del self.service.push
        if frame is not None and frame is self.pick:
            self.answer = next((f for f in told if f["type"] == "history_update"), None)
        return frame is not None

    def deliver(self):
        try:
            frame = self.service.recv(0)
        except TimeoutError:
            return False
        self.bridge._on_frame(frame)
        if frame["type"] == "session_list":
            self.deliver()      # what follows a list at once is read before a person picks from it
        if frame is self.answer and self.pick is not None:
            if self.bridge._shown_id != frame["sessionId"] and (
                    frame["sessionId"] not in self.failed):
                self.hidden.append(frame["sessionId"])
        return True

    def run_out(self):
        self.timers.run_out()

    def repaint(self):
        # A forgotten credential or a reply asked for again: both need stored messages.
        if self.service.chats.get(self.service.subscribed):
            sid = self.service.subscribed
            self.service.push({"type": "history_update", "sessionId": sid,
                               "isActive": bool(self.service.turns.get(sid)),
                               "messages": list(self.service.chats[sid])})

    def work(self, sid=None):
        """A worker ends the oldest turn of a chat; its end reaches every connection."""
        busy = [s for s, turns in self.service.turns.items() if turns]
        if sid or busy:
            sid = sid or self.rnd.choice(busy)
            self.service.chats.setdefault(sid, [])
            turn = self.service.store(sid)
            self.service.push({"type": "message_complete", "sessionId": sid, "content": "done",
                               "turnId": turn})

    def drop(self):
        """A stop elsewhere drops the waiting turns of a chat: only its viewers are told."""
        waiting = [s for s, turns in self.service.turns.items() if turns]
        if waiting:
            sid = self.rnd.choice(waiting)
            if sid == self.service.subscribed:
                self.service.drop_waiting(sid)
            else:
                self.service.turns[sid].clear()
                self.untold = True

    STEPS = ("message", "load", "load", "new", "serve", "serve", "serve", "deliver", "deliver",
             "deliver", "deliver", "run_out", "repaint", "work", "drop", "foreign", "hiccup",
             "restart")

    def step(self):
        name = self.rnd.choice(self.STEPS)
        self.log.append(name)
        getattr(self, name)()

    def settle(self):
        """Everything is handled and read; a wait still open then was answered nothing."""
        for _ in range(100):
            while self.service.waiting:
                self.serve()
            while self.deliver():
                pass
            if not self.service.waiting:
                if not self.timers.open:
                    break
                self.timers.run_out()
        assert not self.service.waiting and not self.timers.open, "it never settles"

    def check(self, steps):
        bridge, service = self.bridge, self.service
        assert not self.strayed, self.strayed
        self.settle()
        assert not self.hidden, f"answered and not shown: {self.hidden}"
        while any(service.turns.values()):
            self.work()
        self.settle()
        shown = bridge._shown_id
        assert shown == bridge.session.id and shown
        if shown not in self.failed:
            assert shown == service.subscribed, (shown, service.subscribed)
        assert not bridge.busy or (shown in self.failed and self.untold), bridge._unfinished
        # At most one request of the terminal's own per switch, never a storm.
        sent = [*self.sent, *service.sent]
        assert len(sent) <= 4 * steps, len(sent)
        texts = [f["content"] for f in sent if f["type"] == "chat"]
        assert len(texts) == len(set(texts)), "a message went out twice"
        assert bridge.submit_turn("one more")
        self.settle()
        assert not self.strayed and service.sent[-1]["sessionId"] == shown
        assert shown == bridge._shown_id == service.subscribed, "after one more message"


def _fuzz(seeds, failing, steps=25):
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.core import instance
    from vaf.harness.ws_client import ServiceSocket
    timers, world, patch = _Timers(), {"dead": 0}, pytest.MonkeyPatch()

    def _connect(cls, token, **_k):
        if world["dead"]:
            world["dead"] -= 1
            dead = world["service"].successor()
            dead.close()
            return dead
        return world["service"]
    patch.setattr(sb, "threading", timers.module)
    patch.setattr(sb, "RETRY_S", 0.0)
    patch.setattr(sb, "_has_file", lambda sid: sid in world["service"].chats)
    patch.setattr(instance, "find_service", lambda: world["process"])
    patch.setattr(instance, "wait_until_serving", lambda *a, **k: instance.SERVING)
    patch.setattr(ServiceSocket, "connect", classmethod(_connect))
    try:
        for seed in seeds:
            timers.open[:] = []
            play = _Play(seed, sb, timers, failing, world)
            try:
                for _ in range(steps):
                    play.step()
                play.check(steps)
            except AssertionError as exc:
                sent = [(f["type"], f.get("id") or f.get("sessionId"))
                        for f in [*play.sent, *play.service.sent]]
                raise AssertionError(
                    f"seed {seed}, failing={failing}: {exc}\n{play.log}\n{sent}") from exc
    finally:
        patch.undo()


@pytest.mark.parametrize("failing", [False, True], ids=["answered", "failed-loads"])
def test_random_orders_end_on_one_chat(failing):
    """Random orders of messages, loads of stored, empty, refused, damaged and missing chats, new
    chats, the service's work, stops from elsewhere, deliveries, waits that run out and repaints;
    with `failed-loads` the service is one that answers a load it cannot do with nothing. Every message goes to the chat on screen,
    the chat the person picked last is on it once its answer was read, unless a message followed
    the pick, and once everything is answered that chat is the one the service sends and nothing
    is busy.
    Exempt: a run in which a load of the chat that ends on screen failed, from the subscription
    until the next message, and from "busy" when a message was dropped while the service was
    elsewhere. MUTATION: do not mark the open requests in `submit_turn`; drop `_keep_shown`
    after a refusal, a wait that ran out or an answer not shown; count the terminal's own
    request as a newer switch - red."""
    _fuzz(range(1500), failing)
