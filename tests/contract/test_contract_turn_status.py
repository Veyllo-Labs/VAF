# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: `Agent.last_turn` / `CoreAgent.last_turn`, `vaf.TurnStatus`,
`vaf.stored_turn_copy`, `vaf.returned_turn_copy` and `vaf.model_text` (docs/EMBEDDING.md, "A complete example, with
error handling" and "What is and isn't stable").

`run()` returns a failed turn's text instead of raising, and a turn that answered before a
later round failed returns its answer while `on_token` also received the failure. These
are how an application that keeps its own transcript of the stream knows which of the two
happened, stores what the person saw, and keeps the failure out of what a model reads.
"""
import threading

import pytest

import vaf

_KEY_ERROR = "[API Error from openai: Error code: 401 - Incorrect API key provided: sk-****abcd]"
_ANSWER = "Your appointment is on Monday at 10."


# Companion tier: this stub reaches past the public surface - it duck-types the engine
# that vaf.framework builds, which is a harness technique for testing the facade offline,
# not part of the embedding contract itself. Its chat_step streams what the real engine
# streams for each outcome and leaves the reading the real engine leaves.
class _ScriptedCore:
    script = None

    def __init__(self, verbose=False, register_signals=True, config_overrides=None,
                 system_prompt=None):
        self.api_backend = object()
        self.llm = None
        self.use_server = False
        self.tools = {}
        self.config = dict(config_overrides or {})
        self.history = []
        self.last_turn = vaf.TurnStatus()

    def init_chat(self):
        pass

    def chat_step(self, prompt, stream_callback=None):
        chunks, returned, self.last_turn = type(self).script
        for chunk in chunks:
            stream_callback(chunk)
        return returned

    def _clean_reasoning(self, text):
        return text


def _run(monkeypatch, chunks, returned, status):
    import vaf.framework as fw  # harness seam: CoreAgent is patched at its import site

    _ScriptedCore.script = (chunks, returned, status)
    monkeypatch.setattr(fw, "CoreAgent", _ScriptedCore)
    agent = vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"})
    streamed = []
    answer = agent.run("When is my appointment?", on_token=streamed.append)
    return agent, answer, "".join(streamed)


def _readable(copy, metadata):
    return vaf.model_text({"role": "assistant", "content": copy, "metadata": metadata})


def test_the_status_is_a_frozen_value_and_coerces_what_it_is_given():
    status = vaf.TurnStatus()
    assert (status.failed, status.failure) == (False, "")
    assert vaf.TurnStatus(failed=1, failure=None) == vaf.TurnStatus(failed=True)
    with pytest.raises(AttributeError):
        status.failed = True  # noqa: B018


def test_the_rounds_are_frozen_values_outside_the_status_equality():
    """`last_turn.rounds`: one `vaf.TurnRound(round, tool_call_ids, answer)` per generation
    of the turn (docs/EMBEDDING.md, "Streaming"). Equality stays "how the turn ended"."""
    first = vaf.TurnRound(1, ["c1"], 0)
    assert (first.round, first.tool_call_ids, first.answer) == (1, ("c1",), False)
    with pytest.raises(AttributeError):
        first.answer = True  # noqa: B018
    status = vaf.TurnStatus(rounds=(first, vaf.TurnRound(2, (), True)))
    assert status == vaf.TurnStatus() and status.rounds[1].answer is True
    assert vaf.TurnStatus().rounds == ()


def test_last_turn_has_the_same_name_on_the_facade_and_the_engine():
    assert isinstance(vaf.Agent.last_turn, property)
    assert isinstance(vaf.CoreAgent.last_turn, property)


def test_before_the_first_run_nothing_failed_and_reading_it_builds_no_engine(monkeypatch):
    import vaf.framework as fw  # harness seam: CoreAgent is patched at its import site

    class _Bomb:
        def __init__(self, *a, **k):
            raise AssertionError("reading last_turn built the engine")

    monkeypatch.setattr(fw, "CoreAgent", _Bomb)
    assert vaf.Agent().last_turn == vaf.TurnStatus()


def test_a_clean_turn_is_stored_and_read_as_it_streamed(monkeypatch):
    agent, answer, streamed = _run(monkeypatch, [_ANSWER], _ANSWER, vaf.TurnStatus())
    assert agent.last_turn == vaf.TurnStatus()
    copy, metadata = vaf.stored_turn_copy(streamed, agent.last_turn)
    assert (copy, metadata) == (_ANSWER, None)
    assert _readable(copy, metadata) == _ANSWER == answer


def test_a_failed_turn_is_stored_as_seen_and_a_model_reads_none_of_it(monkeypatch):
    """MUTATION: have the facade's last_turn report nothing failed - red."""
    agent, answer, streamed = _run(monkeypatch, ["One moment. ", _KEY_ERROR],
                                   "One moment. " + _KEY_ERROR,
                                   vaf.TurnStatus(failed=True, failure=_KEY_ERROR))
    assert agent.last_turn.failed is True and vaf.is_error_reply(answer)
    copy, metadata = vaf.stored_turn_copy(streamed, agent.last_turn)
    assert "sk-****abcd" in copy                     # the transcript shows what was seen
    assert _readable(copy, metadata) is None


def test_a_stop_that_never_streamed_still_keeps_the_turn_out(monkeypatch):
    """A loop-protection stop is not streamed: `failure` stays empty, `failed` is set."""
    agent, _, streamed = _run(monkeypatch, ["Let me check."],
                              "[LOOP_PROTECTION] Hard stop.",
                              vaf.TurnStatus(failed=True))
    assert agent.last_turn == vaf.TurnStatus(failed=True)
    copy, metadata = vaf.stored_turn_copy(streamed, agent.last_turn)
    assert copy == "Let me check." and _readable(copy, metadata) is None


def test_a_turn_that_answered_before_a_round_failed_keeps_its_answer(monkeypatch):
    """`run()` returns the answer, the stream also carried the failure: the copy holds both,
    the way the person saw them, and a model reads the answer alone. MUTATION: drop the
    turn's failure from the stored copy's metadata - the key reaches the model, red."""
    agent, answer, streamed = _run(monkeypatch, [_ANSWER, "\n", _KEY_ERROR], _ANSWER,
                                   vaf.TurnStatus(failure=_KEY_ERROR))
    assert answer == _ANSWER
    assert agent.last_turn.failed is False and agent.last_turn.failure == _KEY_ERROR
    copy, metadata = vaf.stored_turn_copy(streamed, agent.last_turn)
    assert copy.startswith(_ANSWER) and copy.endswith(_KEY_ERROR)
    assert _readable(copy, metadata) == _ANSWER


def test_runs_return_value_never_holds_a_failure_that_followed_the_answer(monkeypatch):
    """When the engine returns a placeholder, `run()` falls back to the stream; a failure a
    later round streamed after the answer never comes back that way, so storing the return
    value needs only `last_turn.failed`. A stream that does not end with its failure is not
    used at all. MUTATION: drop the take-off in `Agent.run` - the key is in the return
    value, red. MUTATION: fall back to the raw stream when the take-off fails - red."""
    _, answer, streamed = _run(monkeypatch, [_ANSWER, "\n", _KEY_ERROR], "...",
                               vaf.TurnStatus(failure=_KEY_ERROR))
    assert answer == _ANSWER and _KEY_ERROR in streamed
    _, answer, _ = _run(monkeypatch, [_ANSWER, "\n", _KEY_ERROR, " (2)"], "...",
                        vaf.TurnStatus(failure=_KEY_ERROR))
    assert "sk-****abcd" not in answer


def test_your_own_cleanup_runs_on_the_answer_and_the_failure_apart(monkeypatch):
    """A cleanup that would join or cut across the boundary (here: collapse every run of
    blank lines) still leaves the failure as the copy's exact tail, so it comes off."""
    import re

    def collapse(text):
        return re.sub(r"\n{2,}", "\n", text).strip()

    agent, _, streamed = _run(monkeypatch, ["<think>x</think>" + _ANSWER, "\n\n\n", _KEY_ERROR],
                              _ANSWER, vaf.TurnStatus(failure=_KEY_ERROR))
    copy, metadata = vaf.stored_turn_copy(streamed, agent.last_turn, collapse)
    assert _readable(copy, metadata) == "<think>x</think>" + _ANSWER


def test_a_returned_answer_is_stored_without_its_control_head(monkeypatch):
    """A delegation comes back as `[ASYNC_ACK]...` and is never streamed: the copy of the
    return value reads as the person was shown it, a model reads it as an answer, and a
    marker quoted further in is text. MUTATION: drop the head step - red."""
    agent, answer, streamed = _run(monkeypatch, [], vaf.markers.ASYNC_ACK + "On it.",
                                   vaf.TurnStatus())
    assert streamed == "" and answer.startswith(vaf.markers.ASYNC_ACK)
    copy, metadata = vaf.returned_turn_copy(answer, agent.last_turn)
    assert (copy, metadata) == ("On it.", None)
    assert _readable(copy, metadata) == "On it."
    quoted = "Quote: " + vaf.markers.ASYNC_ACK + " means the task runs on."
    assert vaf.returned_turn_copy(quoted, vaf.TurnStatus()) == (quoted, None)
    assert vaf.returned_turn_copy(None, vaf.TurnStatus()) == ("", None)
    assert vaf.returned_turn_copy(" <b>x</b> ", vaf.TurnStatus(), str.strip) == ("<b>x</b>", None)


def test_a_system_log_only_return_is_stored_as_a_failed_turn(monkeypatch):
    """The notice after exhausted retries is status, not an answer: the copy keeps it
    without its head, so the record shows what happened, and no model reads it; a turn the
    engine reports failed is marked the same way. MUTATION: drop the
    `head == SYSTEM_LOG_ONLY` term - red."""
    notice = "API returned empty responses repeatedly. Please try again."
    agent, answer, _ = _run(monkeypatch, [], vaf.markers.SYSTEM_LOG_ONLY + notice,
                            vaf.TurnStatus())
    copy, metadata = vaf.returned_turn_copy(answer, agent.last_turn)
    assert copy == notice and _readable(copy, metadata) is None
    copy, metadata = vaf.returned_turn_copy("[LOOP_PROTECTION] Hard stop.",
                                            vaf.TurnStatus(failed=True))
    assert copy == "[LOOP_PROTECTION] Hard stop." and _readable(copy, metadata) is None


# ── a turn that was stopped ────────────────────────────────────────────────────

class _MyAppIsGone(Exception):
    pass


def _spoken(steps, on_token=None, chat=False):
    """One `run()` of a real agent on a scripted model: (the agent, its answer or None, the
    exception that came out or None)."""
    agent = vaf.Agent(backend=vaf.ScriptedBackend(steps))
    on_token = on_token(agent.new_session()) if chat else on_token
    try:
        return agent, agent.run("Tell me about the sea.", on_token=on_token), None
    except _MyAppIsGone as error:
        return agent, None, error


def test_stopped_is_a_field_of_the_status_like_the_others():
    assert vaf.TurnStatus().stopped is False
    assert vaf.TurnStatus(stopped=1).stopped is True
    assert vaf.TurnStatus(stopped=True) != vaf.TurnStatus()
    assert vaf.TurnStatus(False, "", ()) == vaf.TurnStatus()     # appended last


@pytest.mark.parametrize("reply", [
    _ANSWER, f"The line reads {vaf.markers.GENERATION_STOPPED}"])
def test_a_finished_answer_is_not_stopped(tmp_path, monkeypatch, reply):
    """Also not one that quotes the marker: the status is read, never the text. MUTATION: set
    `stopped` from the marker in the text - red."""
    monkeypatch.chdir(tmp_path)
    agent, answer, _ = _spoken([reply])
    assert answer == reply and agent.last_turn == vaf.TurnStatus()


def test_a_failed_turn_is_not_stopped(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agent, _, _ = _spoken([vaf.ScriptedBackend.failure("no credit")])
    assert agent.last_turn.failed is True and agent.last_turn.stopped is False


def test_stop_session_marks_the_turn_it_ended_and_only_that_one(tmp_path, monkeypatch):
    """MUTATION: do not reset `stopped` at the start of a turn - red."""
    monkeypatch.chdir(tmp_path)

    def presses(chat):
        return lambda text: vaf.stop_session(chat, include_subagents=False)
    # On a worker thread, as a UI runs it (see tests/contract/test_contract_revocation.py).
    seen = {}

    def worker():
        agent, answer, _ = _spoken(["The sea is wide and deep.", "Again."], presses, chat=True)
        seen.update(first=(answer, agent.last_turn.stopped, agent.last_turn.failed),
                    second=(agent.run("Once more"), agent.last_turn.stopped))
    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=60)
    assert seen == {"first": ("The", True, False), "second": ("Again.", False)}


def test_an_exception_out_of_on_token_ends_the_turn_and_comes_out_of_run(tmp_path, monkeypatch):
    """The callback is called no more, no tool runs after it, the same exception object comes
    out, and the agent answers the next question. MUTATION: swallow it - red."""
    monkeypatch.chdir(tmp_path)
    mine, chunks = _MyAppIsGone("closed"), []

    def on_token(text):
        chunks.append(text)
        raise mine
    step = vaf.ScriptedBackend.tool_call("write_file", {"path": "x.txt", "content": "x"},
                                         text="Writing the file now.")
    agent, answer, error = _spoken([step, "Never asked.", "Fine."], on_token)
    assert error is mine and answer is None
    assert chunks == ["Writing "]
    assert agent.last_turn.stopped is True and agent.last_turn.failed is False
    assert not (tmp_path / "x.txt").exists()
    assert len(agent.last_turn.rounds) == 1 and agent.last_turn.rounds[0].tool_call_ids == ()


def test_they_are_the_engine_objects_themselves():
    import vaf.core.session as session  # re-export source named in EMBEDDING.md

    assert vaf.TurnStatus is session.TurnStatus
    assert vaf.stored_turn_copy is session.stored_turn_copy
    assert vaf.returned_turn_copy is session.returned_turn_copy
    assert vaf.model_text is session.model_text


# ── a turn that a tool ended ───────────────────────────────────────────────────

class _AskColour(vaf.BaseTool):
    name = "zz_contract_ask_colour"
    description = "Ask which colour."
    permission_level = "read"
    ends_turn = True
    parameters = {"type": "object", "properties": {}}

    def run(self, **kwargs):
        return "Red or blue?"


def test_closed_by_tool_is_a_field_outside_the_status_equality():
    """MUTATION: let the field take part in equality - red."""
    assert vaf.TurnStatus().closed_by_tool is False
    assert vaf.TurnStatus(closed_by_tool=1).closed_by_tool is True
    assert vaf.TurnStatus(closed_by_tool=True) == vaf.TurnStatus()
    assert vaf.TurnStatus(False, "", (), False) == vaf.TurnStatus()     # appended last


def test_a_turn_says_that_a_tool_ended_it(tmp_path, monkeypatch):
    """A tool with `ends_turn` closes its own turn and no other. MUTATIONS: do not pass the
    field in `CoreAgent.last_turn`; do not reset it at the start of a turn - red."""
    monkeypatch.chdir(tmp_path)
    SB = vaf.ScriptedBackend
    agent = vaf.Agent(backend=SB([SB.tool_call(_AskColour.name, {}), _ANSWER,
                                  SB.failure("no credit")]))
    agent.add_tool(_AskColour())
    assert agent.run("Paint it.") == "Red or blue?"
    assert agent.last_turn.closed_by_tool is True and agent.last_turn == vaf.TurnStatus()
    assert agent.run("When is my appointment?") == _ANSWER
    assert agent.last_turn.closed_by_tool is False
    agent.run("And now?")
    assert agent.last_turn.failed is True and agent.last_turn.closed_by_tool is False


# ── a reply the agent took back ────────────────────────────────────────────────

# A model that puts its long reasoning into its reply once more has not answered.
_REASONING = ("The person asks for an appointment, so I should look at which day it is before "
              "I say anything about it at all. ") * 5
_ECHO = f"<think>{_REASONING}</think>{_REASONING}"


class _Transcript:
    def __init__(self):
        self.parts = []

    def __call__(self, text):
        self.parts.append(text)

    def clear(self, keep=""):
        self.parts[:] = [keep] if keep else []


def _took_back(steps, on_token):
    agent = vaf.Agent(backend=vaf.ScriptedBackend(steps))
    heard = []
    agent.add_event_listener(lambda e: heard.append(e.type))
    answer = agent.run("When is my appointment?", on_token=on_token)
    assert heard.count("clear_last_assistant") == 1, "the script's first reply was not taken back"
    return answer


def test_a_transcript_with_clear_holds_no_reply_that_was_taken_back(tmp_path, monkeypatch):
    """MUTATIONS: remove the `clear` of `Agent.run`'s stream callback, or do not call the
    application's - red. A plain function still gets every chunk."""
    monkeypatch.chdir(tmp_path)
    kept, plain = _Transcript(), []
    assert _took_back([_ECHO, _ANSWER], kept) == _ANSWER
    assert "".join(kept.parts).strip() == _ANSWER
    assert _took_back([_ECHO, _ANSWER], plain.append) == _ANSWER
    assert "".join(plain).startswith(_ECHO) and "".join(plain).rstrip().endswith(_ANSWER)


@pytest.mark.parametrize("on_token", [None, lambda text: None], ids=["none", "function"])
def test_run_never_returns_a_reply_that_was_taken_back(tmp_path, monkeypatch, on_token):
    """The last answer cleans to nothing, so `run()` falls back to the stream; the filler the
    agent took back is not in it. MUTATION: remove the `clear` of `Agent.run`'s stream
    callback - "OK" comes back, red."""
    monkeypatch.chdir(tmp_path)
    answer = _took_back(["OK", "<think>a</think>Hello there<think>b</think>"], on_token)
    assert "OK" not in answer
