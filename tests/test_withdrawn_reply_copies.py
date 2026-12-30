# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A reply the agent took back leaves every copy that is kept, and no screen.

The empty-response retry takes back a reply without an answer in it (`clear_last_assistant`,
and the stream callback's `clear`). MEASURED BEFORE THE FIX, with the real engine and a
scripted model whose first round echoed its own reasoning: the facade's `on_token` object
with a `clear` heard nothing, `run()` could return the withdrawn text when the final answer
cleaned to nothing, and a terminal chat stored 939 characters instead of the 18 of the
answer, sent them to the browser again and read them back after a reload.

The public half (a real turn through `vaf.Agent`) is in
tests/contract/test_contract_turn_status.py; the automation's in
tests/test_automation_run_outcome.py.

MUTATIONS, each turns the named tests red:
- remove the terminal's listener -> test_a_terminal_chat_keeps_only_the_answer;
- do not reset `web_copy` -> test_a_withdrawn_reply_leaves_nothing_for_the_browser;
- give the terminal's callback a `clear` instead
  -> test_what_was_written_before_a_tool_call_stays_in_a_terminal_chat;
- keep the listener after the turn, or remove it only after a turn that did not raise
  -> test_the_terminal_leaves_no_listener_behind;
- drop `keep` from the facade's own copy, or call the host's `clear` before it is restarted
  -> test_the_return_value_starts_again_from_the_kept_answers;
- hand `keep` to no host, or call a `clear` of another meaning
  -> test_only_a_clear_that_takes_keep_is_called;
- let the check of the host's `clear` raise
  -> test_only_a_clear_that_takes_keep_is_called[property-raises, lookup-raises, unreadable];
- reuse the engine's `_clear_takes_keep` for the facade
  -> test_only_a_clear_that_takes_keep_is_called[an-option-of-its-own].
"""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import vaf
import vaf.core.agent as agent_mod
from fake_clock import only_on_thread
from test_tui_agent_bridge import quiet_run_module  # noqa: F401 - a fixture
from vaf.core import agent_events

REASONING = ("The person asks about the sea, so I should think about how wide it is and what "
             "they may want to hear about it before I say anything at all. ") * 4
ECHO = f"<think>{REASONING}</think>{REASONING}"
ANSWER = "The sea is wide."
KEPT = "The first answer."


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    # The retry's wait, on this test's thread only.
    monkeypatch.setattr(agent_mod.time, "sleep", only_on_thread(lambda s: None))


# ── the terminal's chat ────────────────────────────────────────────────────────

class _Look(vaf.BaseTool):
    name = "zz_look_at_the_sea"
    description = "Look at the sea."
    permission_level = "read"
    parameters = {"type": "object", "properties": {}}

    def run(self, **kwargs):
        return "wide"


def _terminal_turn(steps):
    """One turn of `_process_agent_message` with the real engine: the stored message, every
    event in order, what was printed, and the agent."""
    import vaf.cli.cmd.run as run_mod
    agent = agent_mod.Agent(register_signals=False, backend=vaf.ScriptedBackend(steps, aside="ok"))
    agent.tools[_Look.name] = _Look()
    heard, printed, stored = [], [], []
    agent.add_event_listener(heard.append)
    tui = SimpleNamespace(
        console=SimpleNamespace(print=lambda *a, **k: printed.append(a[0] if a else "")),
        spinner=lambda *a, **k: nullcontext(), newline=lambda: None,
        error=lambda message: pytest.fail(message), primary="cyan")
    session = SimpleNamespace(id="green123456", metadata={},
                              add_message=lambda role, text, **k: stored.append(text))
    run_mod._process_agent_message(agent, "Tell me about the sea.", tui, session)
    [message] = stored
    return SimpleNamespace(stored=message, heard=heard, printed="".join(printed), agent=agent,
                           listener=heard.append)


def test_a_terminal_chat_keeps_only_the_answer(workdir, quiet_run_module):  # noqa: F811
    turn = _terminal_turn([ECHO, ANSWER])
    types = [e.type for e in turn.heard]
    # The fixture is a withdrawn reply and not a short one that counts as an answer.
    assert len(REASONING) > agent_mod._REASONING_ECHO_MIN and types.count("clear_last_assistant") == 1
    assert turn.stored.strip() == ANSWER
    [complete] = [e.data["content"] for e in turn.heard if e.type == "message_complete"]
    assert complete.strip() == ANSWER
    after = [e.data["content"] for e in turn.heard[types.index("clear_last_assistant"):]
             if e.type == "agent_message_update"]
    assert after and all(ANSWER.startswith(text.strip()) for text in after), after
    # What the person read stays where they read it.
    assert turn.printed.count(REASONING.strip()) == 2 and turn.printed.rstrip().endswith(ANSWER)


def test_what_was_written_before_a_tool_call_stays_in_a_terminal_chat(workdir, quiet_run_module):  # noqa: F811
    """Also when the round after the tool is the one that is taken back."""
    look = vaf.ScriptedBackend.tool_call(_Look.name, {}, text="I will look.")
    turn = _terminal_turn([look, ANSWER])
    assert turn.stored.startswith("I will look.") and turn.stored.rstrip().endswith(ANSWER)
    turn = _terminal_turn([look, ECHO, ANSWER])
    assert "clear_last_assistant" in [e.type for e in turn.heard]
    assert turn.stored.startswith("I will look.") and turn.stored.rstrip().endswith(ANSWER)
    assert REASONING.strip() not in turn.stored


def test_the_terminal_leaves_no_listener_behind(workdir, quiet_run_module):  # noqa: F811
    turn = _terminal_turn([ANSWER])
    assert turn.agent._event_listeners == (turn.listener,)

    during, engines, errors = [], [], []

    def raises(engine, stream):
        engines.append(engine)
        during.append(len(engine._event_listeners))
        raise RuntimeError("provider exploded")
    assert _scripted_terminal(raises, error=errors.append) == []
    assert errors == ["Agent error: provider exploded"]
    assert during == [1] and engines[0]._event_listeners == ()


def _scripted_terminal(chat_step, error=pytest.fail):
    """`_process_agent_message` over a stand-in engine: what the chat stored."""
    import vaf.cli.cmd.run as run_mod

    class _Engine:
        last_turn = vaf.TurnStatus()

        def chat_step(self, user_input, stream_callback=None, **kwargs):
            return chat_step(self, stream_callback)

        def get_token_usage(self):
            return 10, 100

    stored = []
    tui = SimpleNamespace(console=SimpleNamespace(print=lambda *a, **k: None),
                          spinner=lambda *a, **k: nullcontext(), newline=lambda: None,
                          error=error, primary="cyan")
    session = SimpleNamespace(id="green123456", metadata={},
                              add_message=lambda role, text, **k: stored.append(text))
    run_mod._process_agent_message(_Engine(), "hi", tui, session)
    return stored


def test_a_withdrawal_of_no_known_round_takes_nothing(quiet_run_module):  # noqa: F811
    """The masking may withhold an event's round, and a round this turn never started has no
    place in the copy: both leave it as it is."""
    def turn(engine, stream):
        stream(ANSWER)
        agent_events.publish(engine, "clear_last_assistant", {"round": None})
        agent_events.publish(engine, "clear_last_assistant", {"round": 7})
        return ANSWER
    assert _scripted_terminal(turn) == [ANSWER]


@pytest.mark.parametrize("retry", ["", ANSWER])
def test_a_withdrawn_reply_leaves_nothing_for_the_browser(monkeypatch, quiet_run_module, retry):  # noqa: F811
    """The end of a reply may still be held back (it may begin a credential) when the reply is
    taken back: that rest is never shown, and the next text is judged from its own start."""
    from vaf.core import forget_secrets
    floors, shown = [], []

    def settled_length(text, session_id, floor, agent=None):
        floors.append(floor)
        return max(floor, len(text) - 3)
    monkeypatch.setattr(forget_secrets, "settled_length", settled_length)
    monkeypatch.setattr(agent_events, "_listeners", (
        lambda e: e.type == "agent_message_update" and shown.append(e.data["content"]),))

    def turn(engine, stream):
        agent_events.emit(engine, {"type": "round_start", "round": 1})
        stream("Taken back.")
        agent_events.publish(engine, "clear_last_assistant", {"round": 1})
        del shown[:]
        agent_events.emit(engine, {"type": "round_start", "round": 2})
        if retry:
            stream(retry)
        return retry or "..."
    assert _scripted_terminal(turn) == [retry]
    assert floors == [0, 0][:1 + bool(retry)]
    assert shown == ([retry[:-3], retry] if retry else [])


# ── the facade's `on_token` ────────────────────────────────────────────────────

class _Core:
    """Streams a kept answer and text before a tool call, clears the way the engine does
    before the next round, and ends on the placeholder, so `run()` falls back to its copy."""
    after = " More."

    current_session_id = None
    last_turn = vaf.TurnStatus()

    def chat_step(self, prompt, stream_callback=None):
        stream_callback(KEPT)
        stream_callback("I will check.")
        agent_mod._clear_stream_buffer(stream_callback, [KEPT])
        stream_callback(self.after)
        return "..."

    def _clean_reasoning(self, text):
        return text


def _core_run(monkeypatch, on_token):
    core = _Core()
    monkeypatch.setattr(vaf.Agent, "core", property(lambda self: core))
    return vaf.Agent().run("hi", on_token=on_token)


class _Heard:
    def __init__(self):
        self.chunks, self.cleared = [], []

    def __call__(self, text):
        self.chunks.append(text)


class _Transcript(_Heard):
    def clear(self, keep=""):
        self.cleared.append(keep)
        self.chunks[:] = [keep] if keep else []


class _KeepByNameOnly(_Heard):
    def clear(self, *, keep):
        self.cleared.append(keep)


class _Raises(_Transcript):
    def clear(self, keep=""):
        self.cleared.append(keep)
        raise RuntimeError("the widget is gone")


class _NoArgument(_Heard):
    def clear(self):
        self.cleared.append(None)


class _OptionOfItsOwn(_Heard):
    def clear(self, all=False):
        self.cleared.append(all)


class _AnotherPlace(_Heard):
    def clear(self, start, end=None):
        self.cleared.append(start)


class _Anything(_Heard):
    def clear(self, *args, **kwargs):
        self.cleared.append((args, kwargs))


class _NotCallable(_Heard):
    clear = True


class _PropertyRaises(_Heard):
    @property
    def clear(self):
        raise RuntimeError("no window yet")


class _LookupRaises(_Heard):
    def __getattr__(self, name):
        raise KeyError(name)


class _Unreadable(_Heard):
    class _Clear:
        __signature__ = property(lambda self: 1 // 0)

        def __call__(self, keep=""):
            raise AssertionError("called")
    clear = _Clear()


RETURNED = f"{KEPT}\n\n More."


@pytest.mark.parametrize("host", [_Transcript, _KeepByNameOnly, _Raises, _NoArgument, None])
def test_the_return_value_starts_again_from_the_kept_answers(monkeypatch, host):
    """Whatever the application passes, and also when its own `clear` raises."""
    assert _core_run(monkeypatch, host() if host else None) == RETURNED


@pytest.mark.parametrize("host, called", [
    (_Transcript, True), (_KeepByNameOnly, True), (_Raises, True),
    (_NoArgument, False), (_OptionOfItsOwn, False), (_AnotherPlace, False),
    (_Anything, False), (_NotCallable, False), (_PropertyRaises, False),
    (_LookupRaises, False), (_Unreadable, False),
], ids=["keep", "keep-by-name", "raises", "no-argument", "an-option-of-its-own",
        "another-place", "anything", "not-callable", "property-raises", "lookup-raises",
        "unreadable"])
def test_only_a_clear_that_takes_keep_is_called(monkeypatch, host, called):
    """An object whose `clear` means something else hears what it always heard: the same
    chunks as a plain function, and no call."""
    plain = []
    _core_run(monkeypatch, plain.append)
    assert plain == [KEPT, "I will check.", _Core.after]
    on_token = host()
    _core_run(monkeypatch, on_token)
    assert on_token.cleared == ([f"{KEPT}\n\n"] if called else [])
    if host is _Transcript:
        assert on_token.chunks == [f"{KEPT}\n\n", _Core.after]
    else:
        assert on_token.chunks == plain
