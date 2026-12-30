# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Wherever a Stop lands, the chat keeps the person's question and the text they saw.

MEASURED BEFORE THE FIX, with the real runner loop, the real `chat_step` and a scripted model:
the engine asked for the stop on every chunk and then the runner's stream callback asked again
and raised. A stop between the two was taken for a provider failure ("[Error] API backend
failure: Stop requested by user") and left the turn on the one path that stores nothing: 61 of
120 stops at random times lost the question and the answer. So did a stop taken off the queue
before the turn started, one after the last chunk, and one after the answer was complete.

Now the engine's own check is the only one, and every turn takes the one save path. The status
says that it was stopped (`last_turn.stopped`), never the text, which may quote a notice.

MUTATIONS, each turns the named tests red:
- raise a stop from the runner's stream callback again
  -> test_a_stop_anywhere_keeps_the_turn[between-check-and-callback], [second-stop], the fuzz;
- drop the check before the workflow step (or put the runner's skip back)
  -> test_a_stop_before_the_turn_asks_nothing;
- drop the check after it, or keep what the router chose
  -> test_what_the_router_chose_dies_with_its_stopped_message;
- raise a stop after `chat_step` returned
  -> test_a_stop_anywhere_keeps_the_turn[after-the-answer];
- run `emit_stopped` for every stopped turn -> all cases whose stream carries the notice;
- key the stop branch on the text again -> test_a_reply_that_quotes_the_notice_is_an_answer;
- drop `not _turn_status.stopped` from the correction's or the editor's condition
  -> test_nothing_runs_or_opens_after_a_stop;
- raise from the correction's stream -> test_a_stop_in_the_correction_shows_no_error;
- let the chunk display raise -> test_a_chunk_that_cannot_be_shown_is_kept;
- drop the contact branch of `_deliver_channel_reply`, or apply it to the owner
  -> test_what_a_stopped_turn_sends;
- drop `last_turn.stopped` in `deliver_stray_room_answer`
  -> test_a_stopped_room_turn_posts_nothing.
"""
import ast
import queue as queue_mod
import random
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf
from test_empty_retry_history import TASK, _Install, assert_adjacent
from test_runner_turn_binding import (  # noqa: F401 - world is a fixture
    OWNER_SESSION, _heard, _Provider, _run_loop, _Web, world)
from test_stop_flag_lifetime import _add, tq  # noqa: F401 - a fixture
from test_stream_callback_errors import LANES, call, serve
from vaf.core.session import TurnStatus

ROOT = Path(__file__).resolve().parents[1]
QUESTION = "Erzaehl mir vom Meer"
MARK = "[Generation stopped by user]"          # the engine's, at the end of a stream
NOTICE = "*[Generation stopped]*"              # the runner's, where the stream has none


def _press():
    vaf.stop_session(OWNER_SESSION)


def _messages():
    from vaf.core.session import SessionManager
    return SessionManager().load(OWNER_SESSION, restore_state=False, repoint=False).messages


class _Run:
    """One turn of the owner's chat through the real runner loop: what was heard live, what
    is stored, what was asked."""

    def __init__(self, world, monkeypatch, tq, lane, rounds, question=QUESTION, web=None):
        self.armed_at_end = []       # was the chat's stop flag still up when the end was said?
        self.heard = _heard(monkeypatch, lambda e: e.type == "message_complete"
                            and self.armed_at_end.append(tq.should_stop(OWNER_SESSION)))
        self.agent = world.make()
        self.agent.tools[TASK] = _Install()
        monkeypatch.setattr(self.agent, "_route_tools", lambda text: [TASK])
        self.before = len(_messages())
        self.log = serve(self.agent, monkeypatch, lane, rounds)
        self.question, self.monkeypatch, self.tq = question, monkeypatch, tq
        self.web = web or _Web()

    def go(self):
        task = _add(self.tq, self.question)
        _run_loop(self.monkeypatch, self.agent, [], None, _Provider(), web=self.web,
                  queue=self.tq)
        mine = [e for e in self.heard if e.turn_id == task.turn_id]
        self.updates = [e.data for e in mine if e.type == "agent_message_update"]
        self.completes = [e.data["content"] for e in mine if e.type == "message_complete"]
        self.notes = [str(e.data) for e in self.heard if e.type == "new_log"]
        self.stored = _messages()[self.before:]
        self.asked = [m for m in self.stored if m.role == "user"]
        self.answers = [m for m in self.stored if m.role == "assistant" and not m.tool_calls]
        return self

    def check(self):
        """What every stopped turn owes the person."""
        from vaf.core.headless_runner import _clean_for_session
        assert [m.content for m in self.asked] == [self.question], "the question, exactly once"
        assert len(self.completes) == 1 and len(self.answers) == 1, (self.completes, self.answers)
        answer = self.answers[0].content
        # A reload shows what the live chat showed last, cleaned as every stored answer is.
        assert answer == _clean_for_session(self.completes[0])
        shown = {}
        for u in self.updates:
            shown[u["round"]] = u["content"]
        # The newest round the person saw stands at the end of the stored answer (blanks at a
        # line's end aside, which nobody sees).
        assert _lines(answer).endswith(_lines(shown[max(shown)])), (answer, shown)
        assert not [n for n in self.notes if "[Error]" in n or "backend failure" in n], self.notes
        assert_adjacent([{"role": m.role, "tool_calls": m.tool_calls,
                          "tool_call_id": m.tool_call_id} for m in self.stored])
        return answer


def _lines(text):
    return re.sub(r"[ \t]+\n", "\n", text).strip()


def _notices(text):
    return text.count(MARK) + text.count(NOTICE)


# ── AC 1 to 3: wherever the stop lands ──────────────────────────────────────────────────────

def _arm_at_log(monkeypatch, needle, times=1):
    """Press Stop from one of the engine's own backend-log lines: "[CONTENT]" is written
    between a chunk's stop check and the callback that gets the chunk, "turn_stopped" right
    after a stop was consumed."""
    import vaf.core.agent as agent_mod
    real, left = agent_mod.append_domain_log, [times]

    def log(domain, message, *a, **k):
        if needle in str(message) and left[0]:
            left[0] -= 1
            _press()
        return real(domain, message, *a, **k)
    monkeypatch.setattr(agent_mod, "append_domain_log", log)


CASES = {
    "check-after-text": ([["Das Meer ", _press, "ist weit."]], f"Das Meer \n\n{MARK}", 1),
    "check-before-text": ([[_press, "Das Meer ist weit."]], MARK, 1),
    "between-check-and-callback": ([["Das Meer ", "ist weit."]], f"Das Meer \n\n{MARK}", 1),
    "after-the-last-chunk": ([["Das Meer ", "ist weit.", _press]], "Das Meer ist weit.", 0),
    "second-stop": ([["Das Meer ", _press, "ist weit."]], f"Das Meer \n\n{MARK}", 1),
    "after-the-answer": ([["Das Meer ", "ist weit."]], "Das Meer ist weit.", 0),
    "before-a-tool": ([["Ich schaue. ", call("c1"), _press]], f"Ich schaue. \n\n{NOTICE}", 1),
    "in-a-tool": ([["Ich schaue. ", call("c1")]], f"Ich schaue. \n\n{NOTICE}", 1),
}


@pytest.mark.parametrize("case", list(CASES))
def test_a_stop_anywhere_keeps_the_turn(world, monkeypatch, tq, case):
    rounds, want, notices = CASES[case]
    run = _Run(world, monkeypatch, tq, "api", [list(r) for r in rounds])
    if case == "between-check-and-callback":
        _arm_at_log(monkeypatch, "[CONTENT]")
    elif case == "second-stop":
        _arm_at_log(monkeypatch, "turn_stopped")
    elif case == "in-a-tool":
        run.agent.tools[TASK].on_run = _press
    elif case == "after-the-answer":
        real = run.agent.chat_step

        def chat_step(*args, **kwargs):
            answer = real(*args, **kwargs)
            _press()
            return answer
        monkeypatch.setattr(run.agent, "chat_step", chat_step)
    answer = run.go().check()
    assert re.sub(r"\n{3,}", "\n\n", run.completes[0]).strip() == want
    assert _notices(answer) == notices == sum(_notices(u["content"]) for u in run.updates[-1:])
    assert len(run.log.requests) == 1
    assert run.agent.last_turn.stopped is bool(notices)
    if notices and case != "second-stop":
        # The engine TOOK the stop: the flag is down before the turn's end is announced, and
        # not only once the queue finds the chat idle.
        assert run.armed_at_end == [False]
    assert not tq.should_stop(OWNER_SESSION)


def test_a_stop_at_the_top_of_a_round_keeps_its_rounds(world, monkeypatch, tq):
    """Pressed after a tool round's last check: the next round is not asked, and the notice
    joins the round that was on screen."""
    run = _Run(world, monkeypatch, tq, "api", [["Ich schaue. ", call("c1")], ["Nie."]])
    _arm_at_log(monkeypatch, "Summarizing intel")
    from vaf.core import narration
    real = narration.Narration.event

    def event(category, message, *a, **k):
        if "Summarizing intel" in str(message):
            _press()
        return real(category, message, *a, **k)
    monkeypatch.setattr(narration.Narration, "event", staticmethod(event))
    answer = run.go().check()
    assert len(run.log.requests) == 1
    assert answer.startswith("Ich schaue.") and answer.endswith(NOTICE)
    assert [m.role for m in run.stored] == ["user", "assistant", "tool", "assistant"]
    assert run.updates[-1]["round"] == 1


@pytest.mark.parametrize("lane", LANES)
def test_every_lane_keeps_a_stopped_turn(world, monkeypatch, tq, lane):
    run = _Run(world, monkeypatch, tq, lane, [["Das Meer ", _press, "ist weit."]])
    assert run.go().check() == f"Das Meer \n\n{MARK}"
    assert len(run.log.requests) == 1


def test_a_stop_while_it_thinks_shows_the_notice(world, monkeypatch, tq):
    """The reasoning is closed first, so the notice is not taken for more of it."""
    run = _Run(world, monkeypatch, tq, "api", [["<think>Das Meer ", _press, "ist"]])
    answer = run.go().check()
    assert vaf.strip_think_blocks(answer) == MARK


# ── AC 4: before the turn asked anything ────────────────────────────────────────────────────

def test_a_stop_before_the_turn_asks_nothing(world, monkeypatch, tq):
    """The worker has the task, the turn has not started: no router, no intent and no main
    request, the question is stored with one notice, and the next message runs."""
    import vaf.core.headless_runner as hr
    run = _Run(world, monkeypatch, tq, "api", [])
    routed = []
    monkeypatch.setattr(run.agent, "_try_workflow", lambda *a, **k: routed.append(a))
    real, pressed = hr._task_turn_binding, []

    def binding(task, session_mgr):
        if not pressed:
            pressed.append(1)
            _press()
        return real(task, session_mgr)
    monkeypatch.setattr(hr, "_task_turn_binding", binding)
    assert run.go().check() == MARK
    assert run.log.requests == [] and run.log.asides == [] and routed == []
    assert run.agent.last_turn == TurnStatus(stopped=True)
    assert [u["content"] for u in run.updates] == [MARK]


def test_what_the_router_chose_dies_with_its_stopped_message(world, monkeypatch, tq):
    """A Stop while the router is asked: nothing further is chosen or asked for this message,
    and the suggestion belongs to it alone. The agent serves every chat, so a kept one would
    reach the next message of any of them."""
    run = _Run(world, monkeypatch, tq, "api", [])
    chosen = []
    monkeypatch.setattr(run.agent, "_select_turn_tools", lambda *a, **k: chosen.append(a))
    monkeypatch.setattr(run.agent, "analyze_intent", lambda *a, **k: chosen.append(a) or 0.7)

    def router(*a, **k):
        run.agent._pending_workflow_hint = {"workflow_id": "x", "name": "x", "variables": {}}
        run.agent._note_tools_this_turn.add("memory_tidy")
        _press()
    monkeypatch.setattr(run.agent, "_try_workflow", router)
    assert run.go().check() == MARK
    assert run.log.requests == [] and chosen == []
    assert run.agent._pending_workflow_hint is None
    assert run.agent._note_tools_this_turn == set()


# ── AC 8: the text decides nothing ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("reply", [
    f"VAF schreibt dann {MARK} unter die Antwort.", f"Die Zeile lautet {MARK}",
    f"So sieht es aus: {NOTICE}"])
def test_a_reply_that_quotes_the_notice_is_an_answer(world, monkeypatch, tq, reply):
    from vaf.core import headless_runner as hr
    sent = []
    monkeypatch.setattr(hr, "_deliver_channel_reply",
                        lambda task, text, **k: sent.append((text.strip(), k["turn"].stopped)))
    run = _Run(world, monkeypatch, tq, "api", [[reply]], question="Was passiert bei Stop?")
    assert run.go().check() == reply
    assert run.agent.last_turn == TurnStatus() and sent == [(reply, False)]


# ── what follows a turn ─────────────────────────────────────────────────────────────────────

def test_nothing_runs_or_opens_after_a_stop(world, monkeypatch, tq):
    """A stopped text that claims a helper runs is not corrected in a second pass, and a
    stopped draft opens no editor."""
    from vaf.core import headless_runner as hr
    opened = []
    monkeypatch.setattr(hr, "_maybe_open_draft_in_editor", lambda *a, **k: opened.append(a))
    run = _Run(world, monkeypatch, tq, "api",
               [["The coding agent is running now. ", _press, "It"]])
    run.go().check()
    assert len(run.log.requests) == 1, "the correction pass ran after the Stop"
    assert opened == []


@pytest.mark.parametrize("closes", [True, False])
def test_nothing_runs_or_opens_after_a_turn_a_tool_ended(world, monkeypatch, tq, closes):
    """The text is what the tool said: no text to edit and no claim of the model's to correct.
    The same words of the model's own are both (the control). MUTATION: `_turn_closed = False`
    in the runner - red."""
    from vaf.core import headless_runner as hr
    opened = []
    monkeypatch.setattr(hr, "_maybe_open_draft_in_editor", lambda *a, **k: opened.append(a))
    claim = "The coding agent is running now."
    run = _Run(world, monkeypatch, tq, "api", [[call("c1")]] if closes else [[claim], ["Ok, gut."]])
    tool = run.agent.tools[TASK]
    tool.ends_turn = closes
    tool.run = lambda **kwargs: claim
    run.go()
    assert run.agent.last_turn.closed_by_tool is closes
    assert run.answers[-1].content == claim
    assert (len(run.log.requests), len(opened)) == ((1, 0) if closes else (2, 1))


def test_a_stop_in_the_correction_shows_no_error(world, monkeypatch, tq):
    """The second pass is stopped between the engine's check and its stream: it ends once,
    with the notice after its text, and the answer before it is stored and delivered once."""
    from vaf.core import headless_runner as hr
    claim = "The coding agent is running now."
    replies = []
    monkeypatch.setattr(hr, "_deliver_channel_reply", lambda task, text, **k: replies.append(text))
    run = _Run(world, monkeypatch, tq, "api",
               [[claim], [lambda: _arm_at_log(monkeypatch, "[CONTENT]"), "Ich ", "starte"]])
    run.go()
    assert run.completes == [run.completes[0], f"Ich \n\n{MARK}\n\n"]
    assert run.completes[0].strip() == claim
    assert [m.content for m in run.asked] == [QUESTION]
    assert [m.content for m in run.answers] == [claim] and len(replies) == 1
    assert not [n for n in run.notes if "[Error]" in n], run.notes


def test_a_chunk_that_cannot_be_shown_is_kept(world, monkeypatch, tq):
    """Showing a chunk may fail (here: reading what to hold back); the answer does not."""
    from vaf.core import forget_secrets

    def broken(*a, **k):
        raise RuntimeError("no store")
    monkeypatch.setattr(forget_secrets, "settled_length", broken)
    run = _Run(world, monkeypatch, tq, "api", [["Das Meer ", "ist weit."]])
    assert run.go().check() == "Das Meer ist weit."


# ── AC 11: what goes out ────────────────────────────────────────────────────────────────────

_META = {"telegram": {"telegram_chat_id": "42"}, "discord": {"discord_channel_id": "43"},
         "whatsapp": {"whatsapp_chat_jid": "4915100000001@s.whatsapp.net", "username": "ownerq7"},
         "email": {"email_from": "anna@example.org"},
         "veyllo_app": {"app_reply_id": "r1"}}


@pytest.fixture
def sent(monkeypatch):
    out = []
    from vaf.core import (discord_reply, headless_runner as hr, telegram_reply, whatsapp_reply)
    from vaf.core.app_link import bridge
    monkeypatch.setattr(telegram_reply, "send_telegram_reply",
                        lambda chat, text, *a, **k: out.append(("telegram", text)))
    monkeypatch.setattr(discord_reply, "send_discord_reply",
                        lambda chat, text, *a, **k: out.append(("discord", text)))
    monkeypatch.setattr(whatsapp_reply, "send_whatsapp_reply",
                        lambda user, jid, text, *a, **k: out.append(("whatsapp", text)))
    monkeypatch.setattr(hr, "_deliver_email_reply",
                        lambda task, meta, text: out.append(("email", text)))
    monkeypatch.setattr(bridge, "finish_reply",
                        lambda meta, text, *a, **k: out.append(("veyllo_app", text)))
    return out


@pytest.mark.parametrize("text, shown", [
    (f"Ja, morgen um\n\n{MARK}\n\n", f"Ja, morgen um\n\n{MARK}"),
    (NOTICE, NOTICE), (f"<think>hm</think>\n\n{MARK}", MARK)])
@pytest.mark.parametrize("channel", list(_META))
def test_what_a_stopped_turn_sends(sent, channel, text, shown):
    """A contact gets nothing from a stopped turn, on every channel: not half a sentence and
    not the notice. The owner's own chat, and the Veyllo App, get the text with it."""
    from vaf.core import headless_runner as hr

    def task(**extra):
        return SimpleNamespace(source=channel, session_id="s", input_text="x",
                               metadata={**_META[channel], **extra})
    stopped = TurnStatus(stopped=True)
    hr._deliver_channel_reply(task(from_contact=True), text, turn=stopped,
                              contact={"display_name": "Anna"})
    assert sent == []
    hr._deliver_channel_reply(task(), text, turn=stopped)
    assert sent == [(channel, text if channel == "email" else shown)]
    # The control: the same words of a turn nobody stopped still reach the contact.
    del sent[:]
    hr._deliver_channel_reply(task(from_contact=True), "Ja, morgen um zehn.", turn=TurnStatus())
    assert sent == [(channel, "Ja, morgen um zehn.")]


def test_a_stopped_room_turn_posts_nothing(monkeypatch):
    """A room's other members read what is posted: no sentence cut in half."""
    from vaf.core import headless_runner as hr
    from vaf.core.a2a import room as room_mod
    said = []
    fake = SimpleNamespace(identity_for=lambda key: "me", say=lambda who, text: said.append(text))
    monkeypatch.setattr(room_mod.Room, "open", lambda *a, **k: fake)
    for stopped in (True, False):
        agent = SimpleNamespace(last_turn=TurnStatus(stopped=stopped), history=[])
        assert hr.deliver_stray_room_answer(agent, {"room_id": "r"}, "Ich denke, wir", 0) is not stopped
    assert said == ["Ich denke, wir"]


# ── AC 12: one check, one place ─────────────────────────────────────────────────────────────

def test_the_stop_is_taken_in_one_place():
    """The engine consumes a stop in `_take_stop` alone, and the runner raises none."""
    engine = (ROOT / "vaf" / "core" / "agent.py").read_text(encoding="utf-8")
    calls = [n for n in ast.walk(ast.parse(engine))
             if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "clear_stop"]
    assert len(calls) == 1
    for path in (ROOT / "vaf").rglob("*.py"):
        assert "_StopGenerationRequested" not in path.read_text(encoding="utf-8"), path


# ── when the stop lands, fuzzed ─────────────────────────────────────────────────────────────

_TEXT = "Das Meer ist weit und tief und salzig und voller Leben und ganz schoen kalt. ".split(" ")


def random_stops(world, monkeypatch, tq, lane, seed, draws, gap=0.0):
    """`draws` turns of one agent, each with a Stop from a second thread, triggered at a drawn
    chunk of the reply (`gap` seconds between its chunks). Every other reply waits at that chunk
    until the Stop is in; the rest stream on, so the Stop lands wherever the two threads
    happen to be: between a check and its chunk, after the last one, after the answer. Returns
    (what was lost or wrong, how many replies ended stopped, how many waited for their Stop).
    The larger count runs outside the suite."""
    from vaf.core.headless_runner import _clean_for_session
    rng = random.Random(seed)
    presses, done = queue_mod.Queue(), threading.Event()
    rounds, questions = [], []

    def trigger(waits):
        def act():
            pressed = threading.Event()
            presses.put(pressed)
            if waits:
                assert pressed.wait(10), "nobody pressed"
        return act
    for n in range(draws):
        items = [f"{w} " for w in _TEXT * rng.randint(1, 6)]
        if gap:
            items = [x for w in items for x in (w, lambda: time.sleep(gap))]
        waits = n % 2 == 0
        # A waiting reply has at least one more chunk after its Stop, so a check follows.
        items.insert(rng.randint(0, len(items) - (2 if gap else 1) if waits else len(items)),
                     trigger(waits))
        rounds.append(items)
        questions.append(f"Frage {n}")
    heard = _heard(monkeypatch)
    agent = world.make()
    monkeypatch.setattr(agent, "_route_tools", lambda text: [TASK])
    # The same kind of question over and over reads as a stuck model, whose re-run would take
    # the next turn's round.
    monkeypatch.setattr(agent, "_model_health_begin", lambda *a, **k: None)
    serve(agent, monkeypatch, lane, rounds)
    monkeypatch.setattr("test_stream_callback_errors.MAX_REQUESTS", draws + 8)

    def presser():
        while not done.is_set():
            try:
                pressed = presses.get(timeout=0.05)
            except queue_mod.Empty:
                continue
            # The flag alone: a whole Stop would also drop the turns queued behind this one.
            if tq._running_locked(OWNER_SESSION):
                tq.request_stop(OWNER_SESSION)
            pressed.set()
    before = len(_messages())
    tasks = [_add(tq, q) for q in questions]
    thread = threading.Thread(target=presser, daemon=True)
    thread.start()
    try:
        _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    finally:
        done.set()
        thread.join(5)
    stored = _messages()[before:]
    bad, stopped = [], 0
    for q, task in zip(questions, tasks):
        at = [i for i, m in enumerate(stored) if m.role == "user" and m.content == q]
        last = [e.data["content"] for e in heard
                if e.turn_id == task.turn_id and e.type == "message_complete"]
        stopped += bool(last and _notices(last[-1]))
        if len(at) != 1:
            bad.append((q, f"stored {len(at)} times"))
            continue
        follow = stored[at[0] + 1:at[0] + 2]
        if not (follow and follow[0].role == "assistant" and last
                and follow[0].content == _clean_for_session(last[-1])
                and _notices(follow[0].content) <= 1):
            bad.append((q, [m.content for m in follow], last))
    return bad, stopped, (draws + 1) // 2


def test_a_stop_at_any_moment_loses_nothing(world, monkeypatch, tq):
    bad, stopped, waited = random_stops(world, monkeypatch, tq, "api", 777, 40)
    assert not bad, f"{len(bad)} of 40, first: {bad[:3]}"
    # Not a matter of speed: a reply that waited for its Stop always ends with the notice.
    assert stopped >= waited
