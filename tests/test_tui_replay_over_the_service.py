# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The attached terminal (vaf/cli/tui_app/service_bridge.py) shows every answer once, whatever part
of it comes with the chat, with its replay, live, or with a second connection.

The first tests hold one order of frames each. The last one takes its frames from VAF's own code: the
store, the queue, the live record and the server's `_open_chat_view` of tests/test_turn_shown_once.py
run a drawn program, a slow browser beside the terminal, and the terminal loses its connection at a
drawn frame. MEASURED BEFORE over 3,000 draws: 175 showed an answer twice, in the bubble of another
one, or not at all. `REPLAY_DRAWS=20000` in the environment runs more of them.
"""
import json
import os
import random
import time
from collections import Counter
from datetime import datetime

import pytest

import test_tui_reconnect
from attach_harness import FakeService
from test_tui_attached_display import _end, _read_all, _text, _waiting
from test_tui_reconnect import OTHER, _said, link  # noqa: F401
from test_tui_service_bridge import CHAT, _until, boot  # noqa: F401
from test_turn_shown_once import SID, Turn, Words, _Connection, make  # noqa: F401
from vaf.cli.tui_app import service_bridge as sb
from vaf.core.session import SessionManager

ONE, TWO = "answer one", "answer two"
NOTICE = "Sub-Agent completed - summary could not be generated (ValueError)."


def _own(text):
    """VAF's own words: no turn, no round."""
    return _text(text, None, turn=None)


def _stored(turn, text, asked="asked"):
    return [{"role": role, "content": said, "turnId": turn, "timestamp": "2026-12-01T10:00:00"}
            for role, said in (("user", asked), ("assistant", text)) if said]


def _runs(service, turns, events):
    """These turns run or wait in the chat, and this is its live record."""
    service.turns[CHAT], service.running[CHAT] = list(turns), turns[0]
    service.live[CHAT] = events


def _push(bridge, service, *frames):
    for frame in frames:
        service.push(frame)
    _read_all(bridge, service)


@pytest.mark.parametrize("first", ["in the transcript", "in the replay"])
@pytest.mark.parametrize("then", [None, "t-2", "own"])
def test_an_end_that_comes_late_leaves_what_runs(link, first, then):  # noqa: F811
    """The service sends an end to one connection after the other, and one that opens the chat
    meanwhile has the turn already and gets its end behind the next one's text. MUTATION: take the
    end for the one that runs; look at the drawn ends only; at the transcript only - red."""
    service, old = link.service, [_text(ONE, turn="t-1"), _end(ONE, turn="t-1")]
    if first == "in the transcript":
        service.chats[CHAT], old = _stored("t-1", ONE), []
    next_one = {None: [], "own": [_own(TWO[:6])], "t-2": [_text(TWO[:6], turn="t-2")]}[then]
    _runs(service, ["t-2"] if then == "t-2" else ["t-1"], old + next_one)
    if then == "own":           # the drain holds the chat, and no question of a person is open
        service.history = lambda sid: {"type": "history_update", "sessionId": sid, "isActive": True,
                                       "live": True, "messages": service.chats[CHAT]}
    bridge, events = link.opened()
    _push(bridge, service, _end(ONE, turn="t-1"))
    service.left(CHAT, "t-1")
    _read_all(bridge, service)
    assert bridge.turn_running == bool(then)
    if then:
        turn = None if then == "own" else then
        _push(bridge, service, _own(TWO) if then == "own" else _text(TWO, turn=then),
              _end(TWO, turn=turn))
    assert "".join(_said(events)) == ("" if first == "in the transcript" else ONE) + (
        TWO if then else "")
    assert len(events.of("agent_message_done")) == (first == "in the replay") + bool(then)
    assert not bridge.turn_running and not link.notes()


def test_words_no_chat_stores_are_drawn_once(link):  # noqa: F811
    """A summary that failed is told and never stored, and the record keeps it while the next
    message runs. MUTATION: do not remember its end; leave its text in and only its end out; let the
    chat count as running for it - red."""
    said = [_own(NOTICE), _end(NOTICE, turn=None)]
    bridge, events = link.opened()
    _push(bridge, link.service, *said, _text(TWO[:6], turn="t-2"))
    _runs(link.service, ["t-2"], [*said, _text(TWO[:6], turn="t-2")])
    after = link.lose(running=True)
    assert link.again()
    _push(bridge, after, _text(TWO, turn="t-2"), _end(TWO, turn="t-2"))
    assert "".join(_said(events)) == NOTICE + TWO
    assert len(events.of("agent_message_done")) == 2 and not bridge.turn_running
    # The same once more with nothing behind it.
    _runs(after, ["t-3"], said)
    after.history = lambda sid: {"type": "history_update", "sessionId": sid, "isActive": True,
                                 "live": True, "messages": []}
    last = link.lose(running=True, history=after.history, live={CHAT: said})
    assert _until(lambda: len(link.tokens) > 2 and not bridge._closed)
    _read_all(bridge, last)
    assert "".join(_said(events)) == NOTICE + TWO and not bridge.turn_running


def test_an_end_without_a_text_hides_no_words(link):  # noqa: F811
    """MUTATION: take two ends without a text for the same words - red."""
    bridge, events = link.opened()
    _push(bridge, link.service, _own(ONE), _end("", turn=None))
    _runs(link.service, ["t-3"], [_own(TWO), _end("", turn=None)])
    after = link.lose(running=True)
    assert link.again()
    _read_all(bridge, after)
    assert _said(events) == [ONE, TWO]


def test_a_turn_closed_without_its_end_is_not_drawn_again(link):  # noqa: F811
    """The next turn's text closed it, and another replay has both. MUTATION: do not remember a turn
    that was closed so - red."""
    both = [_text(ONE, turn="t-1"), _text(TWO[:6], turn="t-2")]
    _runs(link.service, ["t-2"], both)
    bridge, events = link.opened()
    _read_all(bridge, link.service)
    after = link.lose(running=True)
    assert link.again()
    _push(bridge, after, _text(TWO, turn="t-2"), _end(TWO, turn="t-2"))
    assert "".join(_said(events)) == ONE + TWO and not link.notes()
    assert len(events.of("agent_message_done")) == 2


def test_a_drop_in_another_chat_keeps_what_waits_here(link):  # noqa: F811
    """The person left the chat, whose stopped message is told only now. MUTATION: forget the
    waiting messages of the chat on screen with it - red: their drop is not said."""
    service = link.service
    service.chats[OTHER] = []
    bridge, events = link.opened(OTHER)
    bridge.submit_turn("mine")
    assert _until(lambda: service.turns.get(OTHER))
    mine = service.turns[OTHER][0]
    _waiting(service)
    bridge.load_session(CHAT)
    _read_all(bridge, service)
    assert bridge._asked_later == {"t-2", "t-3"}
    events.calls.clear()
    service.left(OTHER, mine, dropped=True)
    service.drop_waiting(CHAT)
    _push(bridge, service, _end("One", turn="t-1"))
    assert link.notes() == [sb.DROPPED_ELSEWHERE_NOTE]


@pytest.mark.parametrize("while_away", ["the waiting question", "own words", "own words, whole",
                                        "later words"])
def test_what_the_chat_got_while_away_is_shown(link, while_away):  # noqa: F811
    """MEASURED BEFORE: the answer to a question that waited was not shown, and what followed VAF's
    own words went on in their bubble. MUTATION: look only at the turn seen running; at the words
    only by their time; only by their text - red."""
    service, words = link.service, {"role": "assistant", "content": "summary of the helper"}
    service.chats[CHAT] = []
    _runs(service, ["t-1", "t-2"], [_text(ONE, turn="t-1")] if while_away.startswith("the")
          else [_own({"own words": "summ", "later words": "never stored"}.get(
              while_away, words["content"]))])
    bridge, events = link.opened()
    _read_all(bridge, service)
    if while_away.startswith("the"):
        _push(bridge, service, _end(ONE, turn="t-1"))
        service.left(CHAT, "t-1")
        _read_all(bridge, service)
        service.chats[CHAT] = _stored("t-1", ONE) + _stored("t-2", TWO)
        _runs(service, ["t-3"], [])
        service.turns[CHAT] = []
    else:
        service.chats[CHAT] = [dict(words, timestamp="2099-01-01T10:00:00" if while_away == "later words"
                                     else "2026-12-01T10:00:00")]
        _runs(service, ["t-1", "t-2"], [])
    after = link.lose(running=True)
    assert link.again()
    _read_all(bridge, after)
    if while_away.startswith("the"):
        assert drawn(events) == Counter([ONE, TWO]) and not bridge.turn_running
        return
    _push(bridge, after, _text(ONE, turn="t-1"), _end(ONE, turn="t-1"))
    assert drawn(events) == Counter([words["content"], ONE])
    assert all(note == sb.ASKED_LATER_NOTE for note in link.notes())


def test_a_reply_that_left_while_the_chat_was_sent_is_whole(link):  # noqa: F811
    """Its question is in the history, nothing runs any more, and the replay has the rest. MEASURED
    BEFORE: called cut off, and drawn twice. MUTATION: ask the stored answers only - red."""
    _runs(link.service, ["t-1"], [_text(ONE[:6], turn="t-1")])
    bridge, events = link.opened()
    _read_all(bridge, link.service)
    history = dict(link.service.history(CHAT), isActive=False, live=False)
    after = link.lose(running=True, history=lambda sid: history,
                      live={CHAT: [_text(ONE, turn="t-1"), _end(ONE, turn="t-1")]})
    assert link.again()
    after.left(CHAT, "t-1")
    _read_all(bridge, after)
    assert drawn(events)[ONE] == 1 and not link.notes() and not bridge.turn_running


@pytest.mark.parametrize("same", [True, False])
@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("then", ["nothing", "the next answer"])
def test_a_reply_the_chat_does_not_keep_stays_on_the_screen(link, same, own, then):  # noqa: F811
    """Its question is stored without an answer, and the replay has nothing of it. What was shown stays,
    with a note, and what the chat got since stands below. MUTATION: draw the chat anew; leave the
    reply running - red."""
    service, waits = link.service, then != "nothing"
    service.chats[CHAT] = []
    if own:
        bridge, events = link.opened()
        assert bridge.submit_turn("asked")
        assert _until(lambda: None not in bridge._unfinished[CHAT].values())
        turn = service.turns[CHAT][0]
        if waits:
            assert bridge.submit_turn("asked too")
            assert _until(lambda: len(service.turns[CHAT]) == 2
                          and None not in bridge._unfinished[CHAT].values())
        following = service.turns[CHAT][-1]
        service.push(_text(ONE[:6], turn=turn))
    else:
        turn, following = "t-1", "t-2"
        _runs(service, ["t-1", "t-2"] if waits else ["t-1"], [_text(ONE[:6], turn="t-1")])
        bridge, events = link.opened()
    _read_all(bridge, service)
    service.chats[CHAT] = _stored(turn, "") + (_stored(following, TWO, "asked too") if waits else [])
    after = link.lose(running=same, turns={}, live={})
    assert link.again()
    _read_all(bridge, after)
    assert drawn(events) == Counter([ONE[:6]] + [TWO] * waits)
    assert [n for n in link.notes() if n != sb.ASKED_LATER_NOTE] == [sb.REPLY_CUT_OFF_NOTE]
    assert not bridge.busy and events.of("presence")[-1] == ("idle", "")


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("comes", [True, False])
def test_the_replay_decides_what_becomes_of_a_reply(link, own, comes):  # noqa: F811
    """The chat has neither its question nor an answer, and it left while the chat was sent: the
    replay has the rest, or nothing. MUTATION: call it cut off before the replay - red."""
    service = link.service
    service.chats[CHAT] = []
    if own:
        bridge, events = link.opened()
        assert bridge.submit_turn("asked")
        assert _until(lambda: None not in bridge._unfinished[CHAT].values())
        turn = service.turns[CHAT][0]
        service.push(_text(ONE[:6], turn=turn))
    else:
        turn = "t-1"
        _runs(service, [turn], [_text(ONE[:6], turn=turn)])
        bridge, events = link.opened()
    _read_all(bridge, service)
    after = link.lose(running=True, turns={}, live={
        CHAT: [_text(ONE, turn=turn), _end("", turn=turn)] if comes else []})
    assert link.again()
    _read_all(bridge, after)
    assert drawn(events) == Counter([ONE if comes else ONE[:6]]) and not bridge.busy
    assert link.notes() == ([] if comes else [sb.CUT_OFF_NOTE if own else sb.REPLY_CUT_OFF_NOTE])


def test_words_cut_off_hide_no_answer_behind_them(link):  # noqa: F811
    """A question waits behind VAF's own words, so it counts as what runs when they are cut off. Its
    answer comes with the replay. MUTATION: close the bubble under any turn - red."""
    link.service.chats[CHAT] = _stored("t-1", "")
    _runs(link.service, ["t-1"], [])
    bridge, events = link.opened()
    _push(bridge, link.service, _own(NOTICE))
    link.service.chats[CHAT] = []
    after = link.lose(running=True, turns={}, live={CHAT: [_text(TWO, turn="t-1")]})
    assert link.again()
    _read_all(bridge, after)
    assert _said(events) == [NOTICE, TWO] and link.notes() == [sb.REPLY_CUT_OFF_NOTE]


def test_an_answer_on_the_screen_does_not_draw_the_chat_anew(link):  # noqa: F811
    """Its question was open when the chat was opened, and it ended live. MUTATION: take every
    question for one that still waits - red."""
    _runs(link.service, ["t-1"], [_text(ONE[:6], turn="t-1")])
    bridge, events = link.opened()
    _push(bridge, link.service, _end(ONE, turn="t-1"))
    before = len(events.of("transcript_replay"))
    link.service.chats[CHAT] = _stored("t-1", ONE)
    after = link.lose(running=True, turns={}, live={})
    assert link.again()
    _read_all(bridge, after)
    assert len(events.of("transcript_replay")) == before and "".join(_said(events)) == ONE


# ── the frames of VAF's own service ─────────────────────────────────────────────────

class Notice(Words):
    """VAF's own words that no chat stores (`drain_failure_notice`)."""
    closing = 1

    def steps(self, world):
        steps = list(super().steps(world))
        return steps[:-2] + steps[-1:]


class Vanished(Turn):
    """A turn that leaves the queue without an end and is not stored."""
    def steps(self, world):
        steps = list(super().steps(world))
        def last():
            if not self.split:
                self._said(world, self.tools + 1, self.answer)
        return steps[:-4] + [(True, last)] + steps[-2:]


class Timed(_Connection):
    def __init__(self, world, stalls=None):
        super().__init__(world, stalls)
        self.times = []

    async def send_text(self, text):
        self.times.append(self.world.time)
        await super().send_text(text)


def _frames(connection):
    return json.loads(json.dumps(connection.frames).replace(SID, CHAT))


def _gone(world, connection):
    manager = world.server.manager
    manager._opening.pop(connection, None)
    manager.connection_sessions.pop(connection, None)
    if connection in manager.active_connections:
        manager.active_connections.remove(connection)


def _at(frames):
    return next(n for n, f in enumerate(frames) if f["type"] == "history_update")


def _split(frames):
    at = _at(frames)
    replay = frames[at + 1]
    assert replay["type"] == "live_replay"
    return frames[at], replay["events"], frames[at + 2:]


def drawn(events):
    """The agent's texts on the screen: the newest transcript, and every bubble below it."""
    texts, bubble = Counter(), ""
    for call in events.calls:
        if call[0] == "transcript_replay":
            if call[2]:
                texts.clear()
                bubble = ""
            texts.update(e[1] for e in call[1] if e[0] == "assistant")
        elif call[0] == "agent_chunk":
            bubble += call[1]
        elif call[0] == "agent_message_done":
            texts.update([bubble] if bubble else [])
            bubble = ""
    return texts + Counter([bubble] if bubble else [])


def play(link, world, first, lost_at, heard, second):  # noqa: F811
    history, events, rest = _split(first)
    link.service.chats[CHAT] = []
    link.service.history = lambda sid: history
    link.service.live[CHAT] = events
    bridge, seen = link.bridge, link.events = link.run(CHAT)
    bridge.request_transcript_replay()
    for frame in rest[:lost_at]:
        link.service.push(frame)
    _read_all(bridge, link.service)
    if second:
        bridge._heard = heard
        history2, events2, rest2 = _split(second)
        after = link.lose(running=True, history=lambda sid: history2, live={CHAT: events2})
        assert link.again()
        for frame in rest2:
            after.push(frame)
        _read_all(bridge, after)
    return bridge, seen


def draw(rng, make, link):  # noqa: F811
    """One program and one or two connections of the terminal; what it showed wrong, or nothing."""
    program = []
    for name in "abc"[:rng.choice((1, 2, 2, 3, 3))]:
        kind = rng.random()
        if kind < 0.2:
            program.append(Notice(name, split=rng.random() < 0.3))
        elif kind < 0.3:
            program.append(Vanished(name, split=rng.random() < 0.5))
        elif kind < 0.45:
            program.append(Words(name, split=rng.random() < 0.3))
        else:
            program.append(Turn(name, rounds=rng.random() < 0.7, split=rng.random() < 0.4,
                                quick=rng.random() < 0.2))
    world = make(program)
    world.time = time.time() - 10 * len(world.todo) - 100
    chat = SessionManager.load(world.store, SID)
    for message in chat.messages:
        message.timestamp = "2026-01-01T10:00:00"
    SessionManager.save(world.store, chat)
    if rng.random() < 0.7:
        world.open(stalls={rng.randint(3, 9): rng.randint(1, 12) for _ in range(2)})

    def run(steps):
        for _ in range(steps):
            world.step(True)
            world.deliver()

    def plan():
        return {rng.randint(0, 14): rng.randint(1, 5) for _ in range(rng.randint(0, 3))}
    run(rng.randint(0, len(world.todo)))
    one = world.open(plan(), connection=Timed(world))
    second, lost_at, heard = None, None, None
    if rng.random() < 0.6:
        run(rng.randint(0, len(world.todo)))
        first = _frames(one)
        behind = _at(first) + 2             # the first live frame, behind the history and its replay
        lost_at = rng.randint(0, len(first) - behind)
        heard = one.times[behind + lost_at - 1]
        _gone(world, one)
        run(rng.randint(0, 3))
        two = world.open(plan())
        world.finish()
        second = _frames(two)
    else:
        world.finish()
        first = _frames(one)
    bridge, seen = play(link, world, first, lost_at, heard, second)
    got = drawn(seen)
    bad = []
    stamps = {m.content: datetime.fromisoformat(m.timestamp).timestamp()
              for m in SessionManager.load(world.store, SID).messages}
    lost = split = False
    # What the terminal was sent and nothing has taken off the screen since.
    last = second or first
    came = [(f.get("turnId"), f.get("content")) for f in _split(last)[1] + _split(last)[2]]
    if second and not any(fresh for _entries, fresh in seen.of("transcript_replay")):
        came += [(f.get("turnId"), f.get("content"))
                 for f in _split(first)[1] + _split(first)[2][:lost_at]]
    for job in program:
        n = got[job.answer]
        if (getattr(job, "id", None), job.answer) in came and not any(job.answer in t for t in got):
            bad.append(f"{job.answer}: came and is not shown")
        # Never stored: gone with the connection. Named boundaries of the terminal: words stored
        # before the last frame it got, words behind a turn that vanished, and words that ended
        # between the second history and its replay, which show twice.
        lost = lost or isinstance(job, Vanished)
        may_lack = isinstance(job, (Notice, Vanished)) or (isinstance(job, Words) and (
            lost or bool(second) and stamps[job.answer] <= heard + 1))
        between = bool(second) and isinstance(job, Words) and not _split(second)[0]["isActive"] and (
            job.answer in [e.get("content") for e in _split(second)[1]])
        split = split or between
        if n != 1 and not (n == 0 and may_lack) and not (n == 2 and between):
            bad.append(f"{job.answer}: {n}")
    notes = [n for (n,) in seen.of("system_note") if "Waiting" not in n]
    parts = [t for t in got if any(j.answer != t and j.answer.startswith(t) for j in program)]
    if parts and not notes:
        bad.append(f"{parts} without a note")
    if notes and not split and not any(isinstance(j, (Notice, Vanished)) for j in program):
        bad.append(f"notes {notes}")
    if bridge.turn_running or bridge._feed.any_bubble:
        bad.append("still running")
    return bad, first, lost_at, second


SEED, DRAWS = 5131415, 300


def test_drawn_programs_over_the_service(make, boot):  # noqa: F811
    """A failure names its draw. MUTATION: any of the above - red."""
    rng, bad = random.Random(SEED), []
    opened = test_tui_reconnect.link.__pytest_wrapped__.obj if hasattr(
        test_tui_reconnect.link, "__pytest_wrapped__") else test_tui_reconnect.link.__wrapped__
    for number in range(int(os.environ.get("REPLAY_DRAWS", DRAWS))):
        boot.service = FakeService({CHAT: []})
        boot.tokens.clear()
        terminal = opened(boot)
        try:
            found, *drawn_as = draw(rng, make, terminal)
        finally:
            terminal.bridge.shutdown()
        if found:
            bad.append((number, found, drawn_as))
    assert not bad, f"{len(bad)} wrong, such as {bad[0]}"
