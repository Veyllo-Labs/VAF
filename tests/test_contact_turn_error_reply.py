# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A failed turn answers on the messenger it came from, and nobody reads the exception there.

The queue runner's outer handler used to send "Sorry, something went wrong: <str(e)>" back on
Telegram, Discord and WhatsApp for every task, a Front Office contact's included. The
exception text is internal (file paths, store and session ids) and nothing a person can act on
in a messenger. A contact's turn gets a fixed sentence from the vocabulary book, in the language
of their record; the account's own chat gets the line the web chat shows. A provider's failure
is no exception here: `chat_step` hands it back as text, which the own chat is still sent."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import headless_runner as hr
from vaf.core.session import TurnStatus

ROOT = Path(__file__).resolve().parents[1]

# What a real failure carries: a path, a store id, a provider answer. None of it may reach a contact.
_SECRET_BITS = ("/home/user/.vaf/users/alice/chats.db", "ab12cd34", "upstream 500")
_ERROR = RuntimeError(
    "database is locked: /home/user/.vaf/users/alice/chats.db (scope ab12cd34)\nupstream 500")

_CHANNEL_META = {
    "telegram": {"telegram_chat_id": "1001"},
    "discord": {"discord_channel_id": "2002"},
    "whatsapp": {"whatsapp_chat_jid": "4917000000000@s.whatsapp.net", "username": "alice",
                 "user_scope_id": "ab12cd34-0000-0000-0000-000000000000"},
}


@pytest.fixture
def sent(monkeypatch):
    """Every messenger send, stubbed: (channel, text)."""
    out = []
    import vaf.core.discord_reply as dr
    import vaf.core.telegram_reply as tr
    import vaf.core.whatsapp_reply as wr
    monkeypatch.setattr(tr, "send_telegram_reply", lambda chat_id, text, *a, **k: out.append(("telegram", text)))
    monkeypatch.setattr(dr, "send_discord_reply", lambda channel_id, text: out.append(("discord", text)))
    monkeypatch.setattr(wr, "send_whatsapp_reply",
                        lambda username, jid, text, *a, **k: out.append(("whatsapp", text)))
    return out


def _task(channel, *, from_contact):
    meta = dict(_CHANNEL_META[channel])
    if from_contact:
        meta["from_contact"] = True
    return SimpleNamespace(source=channel, metadata=meta, session_id="s1")


@pytest.mark.parametrize("channel", sorted(_CHANNEL_META))
def test_a_contact_gets_the_fixed_sentence_and_no_error_text(sent, channel):
    """MUTATION: drop the `from_contact` branch in `_turn_error_text` (every task gets the
    account's own line, which names VAF's log) - red."""
    hr._send_turn_error_reply(_task(channel, from_contact=True), contact=None)
    assert len(sent) == 1 and sent[0][0] == channel
    text = sent[0][1]
    assert text == "Sorry, I can't reply right now. Please try again a little later."
    assert "VAF" not in text


@pytest.mark.parametrize("from_contact", [False, True])
@pytest.mark.parametrize("channel", sorted(_CHANNEL_META))
def test_no_messenger_is_sent_the_exceptions_text(sent, channel, from_contact):
    """A turn whose chat did not load, the real exit with the real exception: the account's own
    chat reads the neutral line of the web chat, a contact their sentence, and no part of the
    error leaves. MUTATION: append `str(error)` to the reply - red."""
    task = _task(channel, from_contact=from_contact)
    hr.answer_failed_load(task, _ERROR)
    expected = hr._CONTACT_TURN_FAILED_EN if from_contact else hr._UNEXPECTED_ERROR_LINE
    assert sent == [(channel, expected)]
    for bit in _SECRET_BITS + ("database is locked", "something went wrong"):
        assert bit not in sent[0][1]


def test_the_sentence_follows_the_contacts_language():
    """The record's language decides; without one the sentence is English, not the owner's
    language. MUTATION: pass no language to `vocab.pick` and the German contact reads English."""
    meta = {"from_contact": True}
    de = hr._turn_error_text(meta, {"preferred_language": "de"})
    # The polite form: the reader may be a stranger. MUTATION: the du/infinitive wording - red.
    assert de == "Entschuldigung, ich kann gerade nicht antworten. Bitte versuchen Sie es später noch einmal."
    assert hr._turn_error_text(meta, {"preferred_language": "en-GB"}).startswith("Sorry, I can't")
    assert hr._turn_error_text(meta, {}).startswith("Sorry, I can't")
    assert hr._turn_error_text(meta, None).startswith("Sorry, I can't")


def test_every_ui_language_has_the_sentence():
    """A contact whose record names a UI language gets that language, never the English fallback."""
    import re

    from vaf.core import vocab
    codes = re.findall(r"code: '([a-z]+)'", (ROOT / "web" / "lib" / "languages.ts").read_text(encoding="utf-8"))
    assert codes, "web/lib/languages.ts changed shape; re-point this guard"
    have = set(vocab.available_languages("contact_turn_failed"))
    assert set(codes) <= have, sorted(set(codes) - have)


def test_the_runner_answers_a_failed_turn_through_the_one_helper():
    """The outer handler calls the helper with the contact pinned for THIS turn, and hands it
    no error to send. MUTATION: put the old inline
    `err_text = f"Sorry, something went wrong: {err_msg}"` block back in the handler - red."""
    src = (ROOT / "vaf" / "core" / "headless_runner.py").read_text(encoding="utf-8")
    assert "Sorry, something went wrong" not in src
    # Found by what it does, never by a log line, which moves: the one `except` handler of the
    # loop that answers the turn's failure itself.
    loop = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)
                and n.name == "run_headless_agent")

    def answers(node):
        return [c for c in ast.walk(node) if isinstance(c, ast.Call)
                and getattr(c.func, "id", None) == "_send_turn_error_reply"]
    handlers = [h for h in ast.walk(loop) if isinstance(h, ast.ExceptHandler) and answers(h)]
    assert len(handlers) == 1 and len(answers(handlers[0])) == 1
    assert ast.unparse(answers(handlers[0])[0]) == (
        "_send_turn_error_reply(task, contact=getattr(agent, '_front_office_contact', None))")
    handler = ast.get_source_segment(src, handlers[0])
    assert "_keep_turn_error(task.session_id, e)" in handler, "the error is kept nowhere"
    for send in ("send_telegram_reply(", "send_discord_reply(", "send_whatsapp_reply("):
        assert send not in handler, send


# ── a turn that hands its failure back as text ───────────────────────────────
#
# chat_step does not raise for a failing provider: it returns (and streams) "[Error] API
# backend failure: <e>", and the backend streams a provider's HTTP error as a content chunk,
# "[API Error from <provider>: <raw answer>]". The runner took either for an answer and sent
# it to the contact (measured with the contact simulator on WhatsApp and Telegram).

_PATH_ERROR = "database is locked: /home/user/.vaf/users/alice/chats.db"
_KEY_ERROR = ("[API Error from openai: Error code: 401 - Incorrect API key provided: "
              "sk-proj-****abcd]")


def _engine(monkeypatch, tmp_path, main_call):
    """The REAL chat_step, the provider faked: the router and side calls get a plain answer,
    the main call (the one carrying tools) runs `main_call`."""
    from vaf.core.agent import Agent
    from vaf.core.platform import Platform
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    a = Agent(register_signals=False, run_kind="chat",
              config_overrides={"provider": "deepseek", "api_key_deepseek": "sk-test"})
    a.current_session_id = "green123456"
    a._current_chat_source = "whatsapp"
    monkeypatch.setattr(a, "_try_workflow", lambda *args, **kw: None)

    def provider(messages=None, **kw):
        if not kw.get("tools"):
            yield "ok"
            return
        yield from main_call()
    a.api_backend.chat_completion = provider
    streamed = []
    returned = a.chat_step(user_input="Hallo", raw_user_input="Hallo", stream_callback=streamed.append)
    return "".join(streamed), returned


def test_the_engines_failure_texts_are_recognised(monkeypatch, tmp_path):
    """The predicate is pinned to what chat_step really produces, not to strings written here.
    MUTATION: drop `_ENGINE_ERROR in text` from `is_error_reply` - the raising provider is
    taken for an answer, red; drop `_ERROR_SENTINEL in text` - the streamed 401, red."""
    from vaf.core.completion import is_error_reply

    def raises():
        raise RuntimeError(_PATH_ERROR)
        yield  # a generator, like the real provider

    streamed, returned = _engine(monkeypatch, tmp_path, raises)
    assert _PATH_ERROR in streamed
    assert is_error_reply(streamed) and is_error_reply(returned)

    def sentinel():
        yield _KEY_ERROR

    streamed, _ = _engine(monkeypatch, tmp_path, sentinel)
    assert "sk-proj-****abcd" in streamed and is_error_reply(streamed)

    def answers():
        yield "Gern geschehen, bis morgen."

    streamed, _ = _engine(monkeypatch, tmp_path, answers)
    assert "Gern geschehen" in streamed and not is_error_reply(streamed)


@pytest.fixture
def delivered(monkeypatch, sent):
    """What the runner's delivery sends, the mail lane included: (channel, text)."""
    monkeypatch.setattr(hr, "_deliver_email_reply",
                        lambda task, meta, final_text: sent.append(("email", final_text)))
    return sent


_MAIL_META = {"email_account_id": "acc1", "email_message_pk": 7, "email_reply_mode": "send",
              "user_scope_id": "ab12cd34-0000-0000-0000-000000000000", "username": "alice"}

_FAILED_TURNS = (
    "[Error] API backend failure: " + _PATH_ERROR,
    # An earlier round streamed text, then the provider failed: the error follows it.
    "Einen Moment, ich schaue nach.\n" + _KEY_ERROR,
    # The runner's own text for a turn that produced nothing.
    "[Error] No response was produced. The server may have rejected the request (e.g. context "
    "too large). Try closing the Document Editor or starting a new chat.",
)


def _delivery_task(channel, *, from_contact):
    meta = dict(_MAIL_META) if channel == "email" else dict(_CHANNEL_META[channel])
    if from_contact:
        meta["from_contact"] = True
    return SimpleNamespace(source=channel, metadata=meta, session_id="s1")


@pytest.mark.parametrize("final_text", _FAILED_TURNS)
@pytest.mark.parametrize("channel", sorted(_CHANNEL_META) + ["email"])
def test_a_contact_is_never_sent_a_failed_turns_text(delivered, channel, final_text):
    """MUTATION: drop the `is_error_reply` branch in `_deliver_channel_reply` - every case
    sends the raw text (the mail lane queues it in send mode), red."""
    hr._deliver_channel_reply(_delivery_task(channel, from_contact=True), final_text,
                              contact={"preferred_language": "de"})
    if channel == "email":
        assert delivered == []           # nothing queued: the mail waits for the owner
        return
    assert delivered == [(channel, "Entschuldigung, ich kann gerade nicht antworten. "
                                   "Bitte versuchen Sie es später noch einmal.")]


def test_a_failed_turn_after_a_voice_note_is_not_read_out(delivered):
    """The bridge reads a reply aloud while a voice note is pending for that chat; the fixed
    sentence goes out as text. MUTATION: drop the pop in `_send_turn_error_reply` - red."""
    from vaf.core import channel_reply as cr
    key = "alice|" + _CHANNEL_META["whatsapp"]["whatsapp_chat_jid"]
    cr.expect_voice_reply("whatsapp", key, "de")
    try:
        hr._deliver_channel_reply(_delivery_task("whatsapp", from_contact=True), _FAILED_TURNS[1])
        assert ("whatsapp", key) not in cr._voice_reply_pending
    finally:
        cr.drop_voice_reply("whatsapp", key)


@pytest.mark.parametrize("channel", sorted(_CHANNEL_META) + ["email"])
def test_the_owner_and_a_real_answer_go_out_as_they_are(delivered, channel):
    """The owner's own chat reads a provider's failure in full, which is the turn's text and no
    exception; a contact's real answer is sent."""
    hr._deliver_channel_reply(_delivery_task(channel, from_contact=False), _FAILED_TURNS[0])
    hr._deliver_channel_reply(_delivery_task(channel, from_contact=True), "Bis morgen, Bob.")
    assert delivered == [(channel, _FAILED_TURNS[0]), (channel, "Bis morgen, Bob.")]


def test_the_runner_delivers_through_the_one_function():
    """The loop hands the turn to `_deliver_channel_reply` with the contact pinned for THIS
    turn, and carries no second copy of the delivery. MUTATION: put the old inline block
    back in the loop - red."""
    import inspect
    loop = inspect.getsource(hr.run_headless_agent)
    assert ('_deliver_channel_reply(\n                            task, final_text, '
            'session_mgr=session_mgr,\n                            '
            'contact=getattr(agent, "_front_office_contact", None),\n                            '
            'turn=_turn_status,') in loop
    assert "_deliver_email_reply(" not in loop


# ── a stopped turn, the engine's own mark, the reasoning, the voice note ──────────────────

_FIXED_DE = "Entschuldigung, ich kann gerade nicht antworten. Bitte versuchen Sie es später noch einmal."
_BUDGET_STOP = ("⚠️ [LOOP_PROTECTION] Daily API budget reached (~$4.12 of $5.00 estimated). "
                "Raise spend_budget_usd_per_day or wait for the next day.")


@pytest.mark.parametrize("channel", sorted(_CHANNEL_META) + ["email"])
def test_a_contact_is_never_sent_a_loop_protection_stop(delivered, channel):
    """The budget stop names the owner's spend and a config key. MUTATION: drop
    `LOOP_PROTECTION in visible` from `_deliver_channel_reply` - red (no flag passed here)."""
    hr._deliver_channel_reply(_delivery_task(channel, from_contact=True), _BUDGET_STOP,
                              contact={"preferred_language": "de"})
    assert delivered == ([] if channel == "email" else [(channel, _FIXED_DE)])


@pytest.mark.parametrize("channel", sorted(_CHANNEL_META) + ["email"])
def test_a_turn_the_engine_marked_failed_is_not_sent_to_a_contact(delivered, channel):
    """A stop after a tool round leaves the round's own words as the turn's text ("One
    moment, I'll check."), with no marker in it; the engine's flag says the turn failed.
    MUTATION: drop `turn.failed or` - red. The owner's chat still gets the text."""
    hr._deliver_channel_reply(_delivery_task(channel, from_contact=True),
                              "Einen Moment, ich schaue nach.", turn=TurnStatus(failed=True),
                              contact={"preferred_language": "de"})
    hr._deliver_channel_reply(_delivery_task(channel, from_contact=False),
                              "Einen Moment, ich schaue nach.", turn=TurnStatus(failed=True))
    expected = [] if channel == "email" else [(channel, _FIXED_DE)]
    assert delivered == expected + [(channel, "Einen Moment, ich schaue nach.")]


def test_reasoning_that_quotes_an_error_does_not_swallow_the_answer(delivered):
    """The reasoning streams with the turn (the backend wraps it in <think>) and never
    leaves; a model that thinks about an "[Error] ..." tool result and then answers is
    answered. MUTATION: judge `final_text` instead of `visible` - red."""
    text = ("<think>contact_history gave [Error] API backend failure: x, so I answer from "
            "the record.</think>\n\nIhr Termin ist am Montag um 10 Uhr.")
    hr._deliver_channel_reply(_delivery_task("whatsapp", from_contact=True), text)
    assert delivered == [("whatsapp", "Ihr Termin ist am Montag um 10 Uhr.")]


def test_a_failure_inside_unclosed_reasoning_is_still_caught(delivered):
    """The provider failed mid-reasoning: the "</think>" never came, and the sentinel
    follows the open block. The outbound text cuts both away, so the failure is judged on the
    text with only its closed blocks removed (`_reply_failure`), and the contact gets the
    sentence. MUTATION: drop `_reply_failure(final_text)` from the judgement - red (nothing
    is sent)."""
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=True),
                              "<think>Ich prüfe den Kalender " + _KEY_ERROR,
                              contact={"preferred_language": "de"})
    assert delivered == [("telegram", _FIXED_DE)]


def test_a_failure_inside_unclosed_reasoning_after_an_answer_is_caught(delivered):
    """Visible text first, then reasoning the model never closed, then the provider's failure:
    one text decides, visible or not, so the contact gets the sentence and not the half answer.
    MUTATION: judge `_reply_failure` only when nothing is visible - red."""
    hr._deliver_channel_reply(_delivery_task("whatsapp", from_contact=True),
                              "Teilantwort. <think>noch mehr " + _KEY_ERROR,
                              contact={"preferred_language": "de"})
    assert delivered == [("whatsapp", _FIXED_DE)]


@pytest.mark.parametrize("text", [
    "<think>contact_history gave [Error] API backend failure: x</think>",
    "<redacted_reasoning>contact_history gave [Error] API backend failure: x</redacted_reasoning>",
    '{"tool_calls": [{"name": "contact_history", "arguments": "[Error] API backend failure: x"}]}',
], ids=["closed-think", "closed-redacted", "tool-call-json"])
def test_reasoning_alone_that_quotes_an_error_sends_nothing(delivered, text):
    """A reply of closed reasoning only, or of leaked tool-call JSON only, quoting an
    "[Error] ..." tool result: nothing is visible and nothing failed, so nothing goes out, as
    for any reply that is reasoning only. MUTATIONS: judge the failure on `final_text`
    instead of the chain with its closed blocks removed - red on all three; skip
    `drop_redacted_blocks` in `_reply_failure` - red on closed-redacted."""
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=True), text,
                              contact={"preferred_language": "de"})
    assert delivered == []


@pytest.mark.parametrize("channel", ["telegram", "whatsapp", "discord"])
def test_the_owner_learns_of_a_failure_the_reasoning_cut_took(delivered, channel):
    """The owner's own chat: the provider failed after reasoning the model never closed. The
    cut removes the block and the failure; the owner is still sent the failure, without the
    reasoning. MUTATION: send `_prepare_channel_outbound` again in the owner lanes - red (the
    owner gets nothing)."""
    hr._deliver_channel_reply(_delivery_task(channel, from_contact=False),
                              "<think>Ich prüfe den Kalender " + _KEY_ERROR)
    assert delivered == [(channel, _KEY_ERROR.strip())]


def test_the_owner_gets_the_failure_without_the_reasoning_after_it(delivered):
    """Reasoning the model never closed quotes a failure and goes on past it: the owner gets
    the failure up to its own end, not the reasoning that follows. MUTATION: let
    `_failure_end` run to the end of the text - red (Bob's contract goes out)."""
    text = ("Here is the summary.\n<think>The tool said [Error] file not found: plan.txt\n"
            "so I should not mention that Bob's contract ends in May.")
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=False), text)
    assert delivered == [("telegram", "Here is the summary.\n\n[Error] file not found: plan.txt")]


def test_the_owner_gets_a_provider_failure_up_to_its_closing_bracket(delivered):
    """MUTATION: end the sentinel at its first `]` instead of the balanced one - red."""
    text = ("Answer. <think>so [API Error from x: {'error': [1, 2]}] and I should not say "
            "Bob's contract ends")
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=False), text)
    assert delivered == [("telegram", "Answer.\n\n[API Error from x: {'error': [1, 2]}]")]


@pytest.mark.parametrize("text, expected", [
    ("Answer\n<think>tool said [API Error from x: [code 5\nSECRET line two\nSECRET three",
     "Answer\n\n[API Error from x: [code 5"),
    ("Answer\n<think>tool said [Error] API backend failure: x <redacted_reasoning>plan\n"
     "more</redacted_reasoning> SECRET after",
     "Answer\n\n[Error] API backend failure: x"),
], ids=["nested-bracket-across-lines", "closed-block-joins-a-line"])
def test_a_found_failure_never_carries_a_later_line(delivered, text, expected):
    """No reasoning line after a quoted failure reaches the owner: the failure ends at its
    line, whatever its brackets, and a closed block removed from the judging copy is a line
    break there, so it never joins a later line onto the failure's. MUTATIONS: stop at a line
    break only one bracket deep - red on nested-bracket-across-lines; remove the closed blocks
    without a line break - red on closed-block-joins-a-line."""
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=False), text)
    assert delivered == [("telegram", expected)]


def test_the_engines_record_is_added_also_after_an_error_of_the_answer(delivered):
    """The visible answer carries an error of its own, and the turn failed with another one
    that an unclosed block hid: the owner gets both. MUTATION: return the visible text first
    whenever it holds an error - red (the recorded failure is lost)."""
    text = "Lookup: [Error] cached lookup failed\n<think>retrying " + _KEY_ERROR
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=False), text,
                              turn=TurnStatus(failed=True, failure=_KEY_ERROR))
    assert delivered == [("telegram", "Lookup: [Error] cached lookup failed\n\n" + _KEY_ERROR)]


def test_the_owner_gets_the_engines_record_of_the_failure(delivered):
    """The engine recorded the turn's failure: that exact text goes after the outbound text,
    whatever the reasoning around a quoted marker says. MUTATION: ignore `turn.failure` in
    `_channel_reply_text` - red (the quoted marker's line goes out instead)."""
    text = "<think>The tool said [Error] x, and Bob's contract ends in May " + _KEY_ERROR
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=False), text,
                              turn=TurnStatus(failed=True, failure=_KEY_ERROR))
    assert delivered == [("telegram", _KEY_ERROR)]


def test_the_veyllo_app_lane_gets_the_failure_the_cut_took(monkeypatch):
    """The Veyllo App's `done`, and the follow-up of a turn a Yes woke, carry the same text
    as the messenger lanes. MUTATION: send `_prepare_channel_outbound` on the app lane again
    - red on both (nothing but an empty text)."""
    from vaf.core.app_link import bridge as app_bridge
    from vaf.core.app_link import confirmations
    done, followups = [], []
    monkeypatch.setattr(app_bridge, "finish_reply", lambda meta, text: done.append(text))
    monkeypatch.setattr(confirmations, "open_followup",
                        lambda meta, text: followups.append(text))
    text = "<think>Ich prüfe den Kalender " + _KEY_ERROR
    task = SimpleNamespace(source="veyllo_app", metadata={"app_request_id": "r1"},
                           session_id="s1")
    hr._deliver_channel_reply(task, text)
    asked = SimpleNamespace(source="veyllo_app", session_id="s1",
                            metadata={"app_agent_ask": True, "app_confirm_id": "c1"})
    hr._deliver_channel_reply(asked, text)
    assert done == [_KEY_ERROR] and followups == [_KEY_ERROR]


@pytest.mark.parametrize("final_text", ["[Error] ", "Einen Moment.\n[Error] "])
def test_a_bare_status_is_a_failure_after_the_strip(delivered, final_text):
    """The engine's status with no detail loses its trailing blank in the outbound strip; the
    contact still gets the sentence, never the word "[Error]". MUTATION: drop the stripped
    shape from `is_error_reply` - red."""
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=True), final_text,
                              contact={"preferred_language": "de"})
    assert delivered == [("telegram", _FIXED_DE)]


def test_the_owner_gets_the_answer_and_the_failure_after_it(delivered):
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=False),
                              "Teilantwort. <think>noch mehr " + _KEY_ERROR)
    assert delivered == [("telegram", "Teilantwort.\n\n" + _KEY_ERROR.strip())]


@pytest.mark.parametrize("text, expected", [
    ("<think>Checking [Error] API backend failure: x", "[Error] API backend failure: x"),
    ("Answer. <think>more [API Error from openai: boom]", "[API Error from openai: boom]"),
    ("<think>plan</think>[Error] shown failure", "[Error] shown failure"),
    ("<THINK>quoting [Error] x</THINK>Answer.", ""),
    ("<redacted_reasoning>[Error] x</redacted_reasoning>Answer.", ""),
    ('Answer. {"tool_calls": [{"name": "x", "arguments": "[Error] y"}]}', ""),
    ("Plain answer.", ""),
], ids=["unclosed", "after-answer", "visible", "closed-think", "closed-redacted",
        "tool-call-json", "plain"])
def test_reply_failure_reads_outside_closed_reasoning(text, expected):
    """The shared judgement: the failure outside the closed reasoning, from its marker on."""
    assert hr._reply_failure(text) == expected


def test_the_drain_stores_a_marked_failure_and_falls_back_on_an_unmarked_one():
    """The sub-agent drain's summary turn with the same shape: a failure the engine marked is
    its stored copy's tail (cleaned apart from the reasoning), and an unmarked one leaves an
    empty copy, for which the drain sends its deterministic fallback, never nothing."""
    err = "[API Error from openai: boom]"
    copy, meta = hr._drain_turn_copy(["<think>plan ", err],
                                     turn=TurnStatus(failed=True, failure=err))
    assert copy == err and meta
    assert hr._drain_turn_copy(["<think>plan ", err], turn=TurnStatus())[0] == ""


def test_a_failed_turn_after_a_telegram_voice_note_is_not_read_out(delivered):
    """Telegram's sender reads a reply aloud while a voice note is pending for that chat,
    like WhatsApp's. MUTATION: drop the telegram branch of `_drop_pending_voice_reply` - red."""
    from vaf.core import channel_reply as cr
    key = _CHANNEL_META["telegram"]["telegram_chat_id"]
    cr.expect_voice_reply("telegram", key, "de")
    try:
        hr._deliver_channel_reply(_delivery_task("telegram", from_contact=True), _FAILED_TURNS[1])
        assert ("telegram", key) not in cr._voice_reply_pending
    finally:
        cr.drop_voice_reply("telegram", key)


def test_a_contact_gets_the_answer_a_later_failure_followed(delivered):
    """The turn answered, then a later round failed (`last_turn.failure`, the turn not
    failed): the contact gets the answer and never the failure. MUTATION: do not take
    `turn.failure` off the text - the sentinel is in it, so the contact gets the fixed
    sentence instead of the answer, red."""
    hr._deliver_channel_reply(_delivery_task("whatsapp", from_contact=True),
                              "Ihr Termin ist am Montag.\n\n" + _KEY_ERROR,
                              turn=TurnStatus(failure=_KEY_ERROR))
    assert delivered == [("whatsapp", "Ihr Termin ist am Montag.")]


def test_an_answer_that_explains_the_stop_marker_is_sent(delivered):
    """Only a text that IS a stop note is held back; an answer that mentions the marker
    further in is an answer. MUTATION: hold back any text containing the marker - red."""
    text = "Ein [LOOP_PROTECTION]-Hinweis heißt: die Runde wurde nach zu vielen Schritten beendet."
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=True), text)
    assert delivered == [("telegram", text)]


def test_a_failure_delivery_cannot_take_off_is_never_sent(delivered):
    """The failure is taken off as the outgoing text's tail, by the rule the stored copy
    follows (`session.take_off_turn_failure`). When the text does not end with it, it cannot
    be taken off. A provider failure left in the text would still be refused: `is_error_reply`
    looks for its marker anywhere in the text, not only at its start. A failure text without
    a marker would go out, so delivery fails closed on its own: the fixed sentence, never the
    text. MUTATION: send the text when the failure cannot be taken off - the marker-free
    failure reaches the contact, red."""
    from vaf.core.completion import is_error_reply
    left_in = "Ihr Termin ist am Montag.\n\n" + _KEY_ERROR + "\n\nNoch etwas."
    assert is_error_reply(left_in)            # the marker is found mid-text
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=True), left_in,
                              turn=TurnStatus(failure=_KEY_ERROR))
    hr._deliver_channel_reply(_delivery_task("whatsapp", from_contact=True),
                              "Ihr Termin ist am Montag.\n\ntimeout after 30s at /home/user",
                              turn=TurnStatus(failure="timeout after 30s at /home/user/x"))
    assert delivered == [("telegram", "Sorry, I can't reply right now. Please try again a little later."),
                         ("whatsapp", "Sorry, I can't reply right now. Please try again a little later.")]


def test_delivery_takes_the_failure_off_as_the_tail_only(delivered):
    """The recorded failure can end in whitespace the outgoing text no longer has (the
    tool-call JSON strip trims the text): the trimmed failure is still its tail, and the
    contact gets the answer. Only the tail is cut: a failure that the answer also holds
    cannot be told apart from it, so nothing of the turn goes out rather than a cut answer.
    MUTATION: look the failure up untrimmed - the trailing-newline case sends the fixed
    sentence instead of the answer, red. MUTATION: cut every occurrence - the answer goes out
    with a hole in it, red."""
    hr._deliver_channel_reply(_delivery_task("telegram", from_contact=True),
                              "Ihr Termin ist am Montag.\n\n" + _KEY_ERROR,
                              turn=TurnStatus(failure=_KEY_ERROR + "\n"))
    short = "timeout"
    hr._deliver_channel_reply(_delivery_task("whatsapp", from_contact=True),
                              "Der timeout ist behoben.\n\n" + short,
                              turn=TurnStatus(failure=short))
    assert delivered == [("telegram", "Ihr Termin ist am Montag."),
                         ("whatsapp", "Sorry, I can't reply right now. Please try again a little later.")]
