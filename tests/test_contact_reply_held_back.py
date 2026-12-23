# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A reply that was held back never leaves, and is never taken for one that did.

A turn goes on after its last chunk: a classifier reads the finished answer (a model request of
up to 30 s), the correction pass may run. The answer is on the owner's screen by then and not
sent yet, which is when a Stop is pressed. MEASURED BEFORE THE FIX, through the real runner
with a scripted model: a Stop or a revocation inside that request, and the contact got the
whole answer. And a stopped answer, which is not sent, was stored like a sent one: the message
index listed it as outgoing, the contact's next turn gave it to the model as something it had
written, and the memory of the contact's chat learned from it.

The rule (`_reply_held_back`): to a contact nothing goes out once the turn was stopped, however
late; an account without access answers nobody; in the account's own chats a Stop that finds
the answer finished changes nothing.

MUTATIONS, each turns the named tests red:
- drop the stop flag from `_reply_held_back`, or the account question
  -> test_a_late_end_holds_the_contacts_answer_back, the fuzz;
- ask it for the owner's chats too -> test_the_accounts_own_chats_keep_a_finished_answer;
- clear the flag when the correction is skipped, or do not stop the delivery with the
  correction -> test_a_stop_around_the_correction_holds_the_claim_back;
- drop the question from `_send_turn_error_reply` -> test_an_error_is_held_back_the_same_way;
- drop `_drop_pending_voice_reply` -> test_a_late_end_holds_the_contacts_answer_back;
- store the answer without `NOT_SENT_KEY`, or ignore it in `model_text`
  -> test_nobody_reads_a_held_answer_as_sent;
- compare with a held copy when the same answer is stored again
  -> test_the_same_answer_sent_after_a_held_one_is_an_answer;
- keep the context state of a held turn, or put it back after the save
  -> test_a_compression_inside_a_held_turn_keeps_nothing_of_it;
- do not read the chat back -> test_nobody_reads_a_held_answer_as_sent[same-agent];
- keep the text in front of a held turn's call -> test_nobody_reads_a_held_answer_as_sent[at-a-tool-*];
- keep the rows of tool-call messages -> test_text_in_front_of_a_tool_is_no_outgoing_row;
- drop the account question from the room post -> test_a_revoked_account_posts_nothing;
- skip the fallback for a stopped summary, or the account question of the drain
  -> test_a_stopped_summary_still_delivers_the_result.
"""
import json
import random
import threading
import time
from types import SimpleNamespace

import pytest

import vaf
from test_empty_retry_history import TASK, _Install
from test_runner_turn_binding import (  # noqa: F401 - world is a fixture
    BOB_SCOPE, OWNER, OWNER_SCOPE, TELEGRAM_SESSION, _finished, _heard, _Provider, _run_loop,
    _seed, _telegram_chat, world)
from test_stop_flag_lifetime import tq  # noqa: F401 - a fixture
from test_stream_callback_errors import call, serve
from vaf.core import channel_reply, headless_runner as hr, revocation
from vaf.core.session import NOT_SENT_KEY, SessionManager, TurnStatus, model_text

CHAT_ID = "4242"
ANSWER = "Der Termin ist am Freitag um zehn."
CLAIM = "The coding agent is running now."
MARK = "[Generation stopped by user]"
CLASSIFIER = "You decide ONE thing about an assistant's reply"


def _stop():
    vaf.stop_session(TELEGRAM_SESSION)


def _revoke():
    revocation.revoke_account(OWNER_SCOPE)


ENDS = {"stop": _stop, "revoke": _revoke}


@pytest.fixture(autouse=True)
def _access_restored():
    yield
    revocation.restore_account(OWNER_SCOPE)
    revocation.restore_account(BOB_SCOPE)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr("vaf.core.telegram_reply.send_telegram_reply",
                        lambda chat, text, *a, **k: out.append(text))
    return out


def _ask(queue, text, *, contact=True, source="telegram", session_id=TELEGRAM_SESSION, **meta):
    return queue.add(session_id, text, source=source, metadata={
        "user_scope_id": OWNER.scope, "username": OWNER.username, "role": OWNER.role,
        "enqueue_session_id": session_id, "task_class": "interactive",
        "telegram_chat_id": CHAT_ID, "telegram_user_id": CHAT_ID,
        **({"from_contact": True} if contact else {}), **meta})


def _agent(world, monkeypatch):
    agent = world.make()
    agent.tools[TASK] = _Install()
    monkeypatch.setattr(agent, "_route_tools", lambda text: [TASK])
    return agent


def _in_classifier(act):
    """`act` once, while the finished answer is being classified."""
    left = [act]

    def aside(messages):
        if left and CLASSIFIER in json.dumps(messages, ensure_ascii=False):
            left.pop()()
    return aside


def _stored():
    return SessionManager().load(TELEGRAM_SESSION, restore_state=False, repoint=False).messages


def _answers():
    return [m for m in _stored() if m.role == "assistant" and not m.tool_calls]


# ── what leaves ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("end", list(ENDS))
def test_a_late_end_holds_the_contacts_answer_back(world, monkeypatch, tq, sent, end):
    """The end lands inside the classifier: nothing is sent, the chat keeps the whole answer
    without a notice, and a voice note's pending spoken reply goes with it, so the next answer
    is not read aloud to a person who typed."""
    agent = _agent(world, monkeypatch)
    log = serve(agent, monkeypatch, "api", [[ANSWER]], aside=_in_classifier(ENDS[end]))
    dropped = []
    monkeypatch.setattr(channel_reply, "drop_voice_reply", lambda c, key: dropped.append((c, key)))
    _ask(tq, "Wann ist der Termin?")
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert any(CLASSIFIER in json.dumps(m) for m in log.asides), "the classifier was not asked"
    assert sent == []
    assert dropped == [("telegram", CHAT_ID)]
    assert [m.content for m in _answers()] == [ANSWER]
    assert _answers()[0].metadata[NOT_SENT_KEY] is True
    assert not tq.should_stop(TELEGRAM_SESSION)


def test_the_contacts_answer_goes_out_without_an_end(world, monkeypatch, tq, sent):
    """The control: the same turn, nobody pressed anything."""
    agent = _agent(world, monkeypatch)
    serve(agent, monkeypatch, "api", [[ANSWER]])
    _ask(tq, "Wann ist der Termin?")
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert sent == [ANSWER]
    assert NOT_SENT_KEY not in _answers()[0].metadata


@pytest.mark.parametrize("end, out", [("stop", [ANSWER]), ("revoke", [])])
@pytest.mark.parametrize("source", ["telegram", "veyllo_app"])
def test_the_accounts_own_chats_keep_a_finished_answer(world, monkeypatch, tq, sent, source,
                                                       end, out):
    """The person who presses Stop reads this chat: an answer that was finished is theirs, on
    their messenger and in the Veyllo App alike. A revoked account gets nothing on either, and
    the app's reply still ends. The stored copy is an ordinary answer: its reader saw it."""
    from vaf.core.app_link import bridge
    ended = []

    def finish(meta, text):
        ended.append(text)
        meta.pop("app_reply_id", None)
    monkeypatch.setattr(bridge, "turn_started",
                        lambda meta, **k: meta.setdefault("app_reply_id", "r1"))
    monkeypatch.setattr(bridge, "finish_reply", finish)
    agent = _agent(world, monkeypatch)
    serve(agent, monkeypatch, "api", [[ANSWER]], aside=_in_classifier(ENDS[end]))
    _ask(tq, "Wann ist der Termin?", contact=False, source=source)
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    if source == "telegram":
        assert sent == out
    else:
        assert ended == (out or [""]), "the app's reply must end exactly once"
    assert [m.content for m in _answers()] == [ANSWER]
    assert NOT_SENT_KEY not in _answers()[0].metadata


@pytest.mark.parametrize("where", ["before", "inside"])
@pytest.mark.parametrize("contact", [True, False])
def test_a_stop_around_the_correction_holds_the_claim_back(world, monkeypatch, tq, sent, where,
                                                           contact):
    """The answer claims a helper runs although none does, and VAF asks again. A Stop just
    before that second pass (which is then skipped) or inside it: the contact does not get the
    claim nobody corrected; the owner's own chat gets the answer it had finished."""
    agent = _agent(world, monkeypatch)
    log = serve(agent, monkeypatch, "api", [[CLAIM], ["Ich ", _stop, "starte ihn."]],
                aside=_in_classifier(_stop) if where == "before" else None)
    _ask(tq, "Baust du die Seite?", contact=contact)
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert len(log.requests) == (1 if where == "before" else 2)
    assert sent == ([] if contact else [CLAIM])
    assert _answers()[-1].content == CLAIM
    assert bool(_answers()[-1].metadata.get(NOT_SENT_KEY)) is contact


@pytest.mark.parametrize("end", list(ENDS))
def test_an_error_is_held_back_the_same_way(world, monkeypatch, tq, sent, end):
    """The turn raises after the end: the contact is not sent the fixed sentence either, and
    the error is kept in the crash log all the same."""
    agent = _agent(world, monkeypatch)
    kept = []
    monkeypatch.setattr(hr, "_keep_turn_error", lambda sid, error: kept.append((sid, str(error))))

    def chat_step(*a, **k):
        ENDS[end]()
        raise RuntimeError("the model went away")
    monkeypatch.setattr(agent, "chat_step", chat_step)
    _ask(tq, "Wann ist der Termin?")
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert sent == []
    assert kept == [(TELEGRAM_SESSION, "the model went away")]


def test_a_revoked_account_posts_nothing(monkeypatch):
    """A room turn has no chat a Stop could name; its account can still lose its access."""
    from vaf.core.a2a import room as room_mod
    said = []
    fake = SimpleNamespace(identity_for=lambda key: "me", say=lambda who, text: said.append(text))
    monkeypatch.setattr(room_mod.Room, "open", lambda *a, **k: fake)
    agent = SimpleNamespace(last_turn=TurnStatus(), history=[])
    wake = {"room_id": "r", "scope": BOB_SCOPE}
    assert hr.deliver_stray_room_answer(agent, wake, "Ich stimme zu.", 0) is True
    revocation.revoke_account(BOB_SCOPE)
    assert hr.deliver_stray_room_answer(agent, wake, "Und noch etwas.", 0) is False
    assert said == ["Ich stimme zu."]


# ── what is taken for said ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("next_turn", ["same-agent", "another-worker"])
@pytest.mark.parametrize("case", ["mid-text", "late", "at-a-tool"])
def test_nobody_reads_a_held_answer_as_sent(world, monkeypatch, tq, sent, case, next_turn):
    """The owner sees the held answer in the chat; the index, the memory's excerpt and the
    contact's next turn do not have it, on the agent that wrote it and on one that reads the
    chat from the store."""
    from vaf.core.channel_history import read_channel_session
    from vaf.harness.web_server import _history_projection
    from vaf.memory.rag import session_dialogue_excerpt
    agent = _agent(world, monkeypatch)
    secret = "Krankenhaus"
    text = f"Der Termin im {secret} ist am Freitag."

    def stop():         # the flag alone: a whole Stop would drop the contact's next message
        tq.request_stop(TELEGRAM_SESSION)
    first = {"mid-text": [text, stop, " Mehr."], "late": [text],
             "at-a-tool": [text, call("c1"), stop]}[case]
    aside = _in_classifier(stop) if case == "late" else None
    log = serve(agent, monkeypatch, "api", [first, ["Gern."]], aside=aside)
    _ask(tq, "Wann ist der Termin?")
    if next_turn == "same-agent":
        _ask(tq, "Was wolltest du mir gerade schreiben?")
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    if next_turn == "another-worker":
        assert sent == []
        rows = read_channel_session("telegram", CHAT_ID)
        assert [(r["direction"], r["body"]) for r in rows] == [("in", "Wann ist der Termin?")]
        agent = _agent(world, monkeypatch)
        again = serve(agent, monkeypatch, "api", [["Gern."]])
        _ask(tq, "Was wolltest du mir gerade schreiben?")
        _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
        log.requests += again.requests
    assert sent == ["Gern."] and len(log.requests) == 2
    session = SessionManager().load(TELEGRAM_SESSION, restore_state=False, repoint=False)
    assert any(secret in str(e.get("content")) for e in _history_projection(session, session.id)), (
        "the owner no longer sees what was written")
    assert [r["body"] for r in read_channel_session("telegram", CHAT_ID)
            if r["direction"] == "out"] == ["Gern."]
    assert secret not in session_dialogue_excerpt(TELEGRAM_SESSION)
    assert secret not in json.dumps(log.requests[1], ensure_ascii=False)
    said = [m for m in log.requests[1] if m["role"] == "assistant" and not m.get("tool_calls")]
    assert said == [], said
    assert "Wann ist der Termin?" in json.dumps(log.requests[1], ensure_ascii=False)


def test_the_same_answer_sent_after_a_held_one_is_an_answer(world, monkeypatch, tq, sent):
    """The contact asks the same question again, which is likely when nothing came, and the
    model gives the same words. This time they go out: the index has one outgoing row and the
    model knows it replied. The store skips an answer equal to the last one, and the last one
    was the held copy."""
    from vaf.core.channel_history import read_channel_session
    agent = _agent(world, monkeypatch)
    log = serve(agent, monkeypatch, "api", [[ANSWER], [ANSWER], ["Gern."]],
                aside=_in_classifier(lambda: tq.request_stop(TELEGRAM_SESSION)))
    for text in ("Wann ist der Termin?", "Wann ist der Termin?", "Danke dir."):
        _ask(tq, text)
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert sent == [ANSWER, "Gern."]
    assert [(m.content, bool((m.metadata or {}).get(NOT_SENT_KEY))) for m in _answers()] == [
        (ANSWER, True), (ANSWER, False), ("Gern.", False)]
    assert sorted(r["body"] for r in read_channel_session("telegram", CHAT_ID)
                  if r["direction"] == "out") == sorted([ANSWER, "Gern."])
    assert [m["content"] for m in log.requests[2] if m["role"] == "assistant"] == [ANSWER]
    # And read from the store by another worker.
    agent = _agent(world, monkeypatch)
    again = serve(agent, monkeypatch, "api", [["Bis dann."]])
    _ask(tq, "Bis Freitag.")
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert [m["content"] for m in again.requests[0] if m["role"] == "assistant"] == [ANSWER, "Gern."]


def test_a_compression_inside_a_held_turn_keeps_nothing_of_it(world, monkeypatch, tq, sent):
    """A compression copies sentences of the turn into the chat's context state, which goes
    into later prompts and into the chat's file. Held, the state is the one from before the
    turn, with what it knew then. The chat's FIRST turn, because a later one reads the state
    its file already holds when it is saved, and hides the case."""
    agent = _agent(world, monkeypatch)
    secret = "Krankenhaus"
    known = "Unsere Praxis hat am Montag von acht bis zwoelf geoeffnet"
    noted = []

    def compress_and_stop():
        agent._compress_history_if_needed(force=True)
        noted.extend(agent.context_manager.state.key_decisions)
        tq.request_stop(TELEGRAM_SESSION)
    real_listen = agent.add_event_listener

    def listen(listener):           # the runner's last step before the engine is entered
        if not noted and known not in agent.context_manager.state.key_decisions:
            agent.context_manager.state.key_decisions.append(known)
        return real_listen(listener)
    monkeypatch.setattr(agent, "add_event_listener", listen)
    log = serve(agent, monkeypatch, "api", [
        [f"Der Termin im {secret} ist am Freitag um zehn. ", call("c1")],
        ["Also ", compress_and_stop, "am Freitag."],
        [lambda: agent._compress_history_if_needed(force=True), "Bitte."], ["Bis dann."]])
    for text in ("Wann ist der Termin?", "Und?", "Danke dir."):
        _ask(tq, text)
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert any(secret in line for line in noted) and known in noted, (
        f"the compression noted nothing of the turn, so this proves nothing: {noted}")
    assert sent == ["Bitte.", "Bis dann."] and len(log.requests) == 4
    for request in log.requests[2:]:
        assert secret not in json.dumps(request, ensure_ascii=False)
    state = agent.context_manager.state
    assert secret not in json.dumps([state.key_decisions, state.narrative_summary])
    assert known in state.key_decisions, "what the chat knew before the turn is gone"
    session = SessionManager().load(TELEGRAM_SESSION, restore_state=False, repoint=False)
    stored_state = json.dumps(session.runtime_state, ensure_ascii=False)
    assert secret not in stored_state and known in stored_state
    assert any(secret in str(m.content) or secret in json.dumps(m.metadata, ensure_ascii=False)
               for m in session.messages), "the owner lost the text"


def test_a_held_message_reads_as_nothing_and_only_an_answer_can_be_one():
    held = {"role": "assistant", "content": ANSWER, "metadata": {NOT_SENT_KEY: True}}
    assert model_text(held) is None and vaf.model_text(held) is None
    assert model_text({**held, "metadata": {}}) == ANSWER
    assert model_text({**held, "role": "user"}) == ANSWER


def test_text_in_front_of_a_tool_is_no_outgoing_row(world, monkeypatch, tq, sent):
    """What the model writes before a call is not sent (the reply is what follows its tools), so
    the index does not list it; a stopped turn whose only text that was stays unanswered."""
    from vaf.core.channel_history import read_channel_session
    agent = _agent(world, monkeypatch)
    serve(agent, monkeypatch, "api", [["Ich schaue nach. ", call("c1")], [ANSWER]])
    _ask(tq, "Wann ist der Termin?")
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert sent == [ANSWER]
    assert [r["body"] for r in read_channel_session("telegram", CHAT_ID)
            if r["direction"] == "out"] == [ANSWER]


# ── the sub-agent's result ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("rounds, said", [
    ([["<think>Das Ergebnis ", _stop, "ist"]], ""),
    ([[_stop, "Die Vorhersage"]], ""),
    ([["Die Vorhersage ", _stop, "ist da."]], f"Die Vorhersage \n\n{MARK}\n\n"),
], ids=["thinking", "before-text", "after-text"])
def test_a_stopped_summary_still_delivers_the_result(world, monkeypatch, tq, rounds, said):
    """Rule 4.3: a Stop ends the summary, not the result. What the person read of it stays, and
    the result follows without the model, in the chat and on the messenger, once."""
    sent = _telegram_chat(monkeypatch)
    agent = _agent(world, monkeypatch)
    log = serve(agent, monkeypatch, "api",
                [[(lambda: tq.request_stop(TELEGRAM_SESSION)) if item is _stop else item
                  for item in items] for items in rounds])
    _run_loop(monkeypatch, agent, [],
              lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"), _Provider())
    assert len(log.requests) == 1
    want = f"{said}The sub-agent finished. Result:\n\n"
    stored = [m.content for m in _answers()]
    assert len(stored) == 1 and stored[0].startswith(want) and "TG7QRESULT" in stored[0], stored
    assert len(sent) == 1 and "TG7QRESULT" in sent[0][1]
    assert sent[0][1].count(MARK) == (1 if said else 0)


def test_a_revoked_account_is_sent_no_result(world, monkeypatch, tq):
    sent = _telegram_chat(monkeypatch)
    agent = _agent(world, monkeypatch)
    serve(agent, monkeypatch, "api", [["Die Vorhersage ist da."]],
          aside=lambda messages: revocation.revoke_account(BOB_SCOPE))
    _run_loop(monkeypatch, agent, [],
              lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"), _Provider())
    assert sent == []
    assert "Die Vorhersage ist da." in [m.content for m in _answers()]


# ── when the end lands, fuzzed ──────────────────────────────────────────────────────────────

_WORDS = "Der Termin ist am Freitag um zehn Uhr im zweiten Stock".split(" ")
_POINTS = ["before", "chunk", "classifier", "returned", "none"]


def random_ends(world, monkeypatch, tq, lane, seed, draws, sent):
    """`draws` turns of one contact, each with a Stop or a revocation at a drawn point: before
    the engine is entered, at a chunk, inside the classifier that reads the finished answer, or
    after the engine returned; half of them from a second thread the turn does not wait for.
    Returns (violations, {what happened: count}). `sent` collects what reached the contact.

    The oracle: nothing goes out that an end came before (its last call returned before the
    delivery was entered); and what was not sent is nowhere taken for said, not in the
    message index, the memory's excerpt or the live conversation, while the owner still has
    every answer."""
    from vaf.core.channel_history import _session_rows
    from vaf.memory.rag import session_dialogue_excerpt
    rng = random.Random(seed)
    turns = []
    for n in range(draws):
        words = [f"ANT{n}Q "] + [f"{w} " for w in rng.sample(_WORDS, rng.randint(2, 9))]
        point = rng.choice(_POINTS)
        turns.append(SimpleNamespace(
            n=n, words=words, point=point, at=rng.randint(0, len(words)), ended=None,
            entered=None, act=rng.choice(list(ENDS.values())), waits=rng.random() < 0.5,
            done=threading.Event(), sent=[]))
    now = SimpleNamespace(turn=None)
    left = iter(turns)

    def end(turn):
        def run():
            try:
                turn.act()
                turn.ended = time.monotonic()
            finally:
                turn.done.set()
        if turn.waits:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def at(point):
        turn = now.turn
        if turn is not None and turn.point == point and not turn.done.is_set():
            end(turn)

    def next_turn():
        now.turn = next(left, None)
        if now.turn is not None:
            now.turn.id = _ask(tq, f"Frage {now.turn.n}?").turn_id
    bad, seen = [], {}
    agent = _agent(world, monkeypatch)

    def judge(turn):
        """Read as the turn leaves: a chat's compaction trims its older turns later."""
        def note(what):
            bad.append((turn.n, turn.point, what))
        mark = f"ANT{turn.n}Q"
        session = SessionManager().load(TELEGRAM_SESSION, restore_state=False, repoint=False)
        said = {
            "index": [r["body"] for r in _session_rows(session, "telegram")
                      if r["direction"] == "out"],
            "excerpt": session_dialogue_excerpt(TELEGRAM_SESSION, max_chars=10 ** 7),
            "live": [m for m in agent.history if m.get("role") == "assistant"]}
        said = {name: mark in json.dumps(where) for name, where in said.items()}
        kept = mark in json.dumps([m.content for m in session.messages if m.role == "assistant"])
        kind = f"{turn.point}-{'sent' if turn.sent else 'held'}"
        seen[kind] = seen.get(kind, 0) + 1
        if turn.sent and turn.ended and turn.ended < turn.entered:
            note("sent after the end")
        if turn.point == "none" and not turn.sent:
            note("an ordinary answer was not sent")
        if any(said.values()) if not turn.sent else not all(said.values()):
            note(f"sent={bool(turn.sent)}, taken for said: {said}")
        if turn.point in ("classifier", "returned", "none") and not kept:
            note("the owner lost the answer")

    def turn_over(event):
        turn = now.turn
        if event.type != "turn_left_queue" or turn is None or event.turn_id != turn.id:
            return
        # A thread that is still on its way ends before the next turn begins.
        if turn.point != "none":
            assert turn.done.wait(10)
        judge(turn)
        revocation.restore_account(OWNER_SCOPE)
        tq.clear_stop(TELEGRAM_SESSION)
        next_turn()
    heard = _heard(monkeypatch, turn_over)
    monkeypatch.setattr(agent, "_model_health_begin", lambda *a, **k: None)
    monkeypatch.setattr(agent, "_detect_ungrounded_result_claim", lambda text, res: (False, None))

    class Reply:
        """The running turn's reply, made when it is asked for: a turn that ended before it
        asked takes none."""

        def __iter__(self):
            words, k = now.turn.words, now.turn.at
            return iter([*words[:k], lambda: at("chunk"), *words[k:]])
    serve(agent, monkeypatch, lane, [Reply() for _ in range(draws + 4)],
          aside=lambda messages: CLASSIFIER in json.dumps(messages) and at("classifier"))
    monkeypatch.setattr("test_stream_callback_errors.MAX_REQUESTS", draws + 8)
    chat_step, deliver = agent.chat_step, hr._deliver_channel_reply

    def stepped(*args, **kwargs):
        at("before")
        answer = chat_step(*args, **kwargs)
        at("returned")
        return answer

    def delivered(*args, **kwargs):
        now.turn.entered = time.monotonic()
        before = len(sent)
        try:
            return deliver(*args, **kwargs)
        finally:
            now.turn.sent = sent[before:]
    monkeypatch.setattr(agent, "chat_step", stepped)
    monkeypatch.setattr(hr, "_deliver_channel_reply", delivered)
    next_turn()
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert heard and sum(seen.values()) == draws, "a turn was not judged"
    return bad, seen


@pytest.mark.parametrize("seed", [11, 777])
def test_an_end_at_any_moment_holds_the_answer_back(world, monkeypatch, tq, sent, seed):
    bad, seen = random_ends(world, monkeypatch, tq, "api", seed, 40, sent)
    assert not bad, f"{len(bad)}, first: {bad[:4]} of {seen}"
    assert "none-sent" in seen and "classifier-held" in seen, seen
