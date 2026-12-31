# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""When the terminal with an agent of its own refuses a switch of the provider, the model or the
engine, and when the switch only comes a moment later. Also when a message or a command is said to
wait for a turn, and when `/clear` speaks of a discarded reply.

The lane of the agent is busy for four reasons, which `AgentBridge._busy` does not tell apart: the
start, a poll, another command or switch, and a reply. The app is real and so is its bridge; the
agent and what a switch does are stand-ins, so no model, server or key is touched. A test holds the
lane at a named point with an event, never for a time, and reads what the screen shows.

MUTATIONS, each turns the named test red:
- let `busy` read `_busy` again -> test_a_switch_during_a_poll_comes_after_it and both
  test_without_a_reply_... tests, in the start and in a poll;
- leave `_starting` out of it -> test_while_the_terminal_starts_a_switch_says_so;
- gate `refresh_context` on `_busy` again -> the same test (no figures, no end of the start);
- leave `_current` out of it -> test_during_a_reply_a_switch_is_refused_in_the_attached_words;
- leave `_waiting` out of it -> test_a_message_that_waits_counts_as_a_reply;
- run the switch on a thread of its own -> test_a_switch_never_lands_in_a_summary;
- do not set, or never clear, `_switching` -> test_a_second_switch_is_refused_while_one_runs;
- leave `_current` or `_waiting` out of `busy` -> test_behind_a_reply_or_a_message_it_is_said;
- leave the switch out of `queued_line` -> test_behind_a_switch_it_is_said;
- clear `_switching` without `finally` -> test_a_switch_that_breaks_frees_the_next_one;
- never hide a reply after `clear` -> test_clear_discards_what_was_asked_before;
- show replies again at the end of the next one -> the same test with two messages, and
  test_a_stop_after_clear_does_not_hide_the_next_reply;
- emit `conversation_cleared` without `finally` -> test_a_reset_that_fails_hides_nothing;
- a flag in place of the count of clears -> test_a_second_clear_discards_the_message_between;
- keep the old check in `choose_local_engine` -> test_the_toast_over_settings_has_no_esc_hint.
"""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from test_tui_app_smoke import _lane_done, _settle, smoke_app  # noqa: F401
from test_tui_model_picker import KEY, _patch_config
from vaf.cli.commands import parse
from vaf.cli.tui_app import screens
from vaf.cli.tui_app.agent_bridge import STARTING_NOTE, AgentBridge
from vaf.cli.tui_app.screens import ModelScreen
from vaf.cli.tui_app.service_bridge import (LOCAL_SWITCH_NOTE, REPLY_NOTE, REPLY_PLAIN_NOTE,
                                            SWITCH_RUNNING_NOTE)
from vaf.core import local_engine, provider_switch
from vaf.core.backend import ServerManager
from vaf.core.config import Config

WAIT_S = 60
REPLY = REPLY_NOTE.format(what="switch")
REPLY_TOAST = REPLY_PLAIN_NOTE.format(what="switch")
SWITCHES = {
    "provider": lambda bridge: bridge.apply_provider_change("anthropic", "m"),
    "model": lambda bridge: bridge.apply_local_model("q.gguf"),
    "engine": lambda bridge: bridge.apply_engine("llama"),
}


class Hold:
    """A point where the lane stands still until the test lets it go on."""

    def __init__(self):
        self.reached, self.go = threading.Event(), threading.Event()

    def __call__(self):
        self.reached.set()
        assert self.go.wait(WAIT_S), "nobody let the lane go on"


@pytest.fixture
def term(smoke_app, monkeypatch):  # noqa: F811
    """The app, and `order`: what the lane did, in order, each with the thread it ran on."""
    app, bridge, agent = smoke_app.app, smoke_app.bridge, smoke_app.bridge.agent
    order, holds, toasts = [], [], []

    def did(what, answer=None):
        order.append((what, threading.current_thread()))
        return answer

    def no_server(self, *a, **k):
        raise AssertionError("a test started a model server")
    monkeypatch.setattr(ServerManager, "start_server", no_server)
    _patch_config(monkeypatch, {"provider": "anthropic"})
    monkeypatch.setattr(Config, "set", classmethod(lambda cls, k, v: None))
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, p: KEY))
    monkeypatch.setattr(local_engine, "is_vllm", lambda config=None: False)
    monkeypatch.setattr(provider_switch, "switch_provider", lambda *a, **k: did(
        "provider", provider_switch.ProviderSwitch("done", "switched", "ok", "anthropic", "", 1)))
    monkeypatch.setattr(local_engine, "apply", lambda *a, **k: did(
        "engine", local_engine.EngineSwitch("done", "switched_llama", "ok", "llama")))
    agent.init_chat = lambda: None
    agent.provider, agent.models_dir = "local", ""
    agent.reload_local_model = lambda: did("model", True)
    monkeypatch.setattr(app, "notify", lambda message, **k: toasts.append(message))

    def hold():
        holds.append(Hold())
        return holds[-1]

    def run(drive):
        async def _drive():
            async with app.run_test(size=(110, 40)) as pilot:
                try:
                    await drive(pilot)
                finally:
                    for held in holds:
                        held.go.set()
        asyncio.run(_drive())
        bridge.shutdown()
    return SimpleNamespace(app=app, bridge=bridge, agent=agent, toasts=toasts, hold=hold, run=run,
                           did=did, done=lambda: [what for what, _ in order], order=order)


def _painted(app) -> str:
    """The words on the screen, line breaks gone: a note is there once it is drawn."""
    return " ".join("\n".join(strip.text for strip in
                              app.screen._compositor.render_strips()).split())


async def _shows(pilot, text, times=1):
    return await _settle(pilot, lambda: _painted(pilot.app).count(text) == times)


async def _held(pilot, hold):
    assert await _settle(pilot, hold.reached.is_set), "the lane never came to the held point"


def test_while_the_terminal_starts_a_switch_says_so(term, monkeypatch):
    """The start's first work on the lane is held. The picker does not open, nothing is switched
    and the terminal says it is starting. Then the start's figures come and a switch works."""
    start = term.hold()
    monkeypatch.setattr(AgentBridge, "list_sessions", lambda self: start() or [])

    async def drive(pilot):
        await _held(pilot, start)
        for n, switch in enumerate(SWITCHES.values(), start=1):
            switch(term.bridge)
            assert await _shows(pilot, STARTING_NOTE, n)
        term.app.action_model()
        assert await _shows(pilot, STARTING_NOTE, 4)
        assert not isinstance(term.app.screen, ModelScreen)
        assert screens._switch_refused(term.app) and term.toasts == [STARTING_NOTE]
        start.go.set()
        assert await _lane_done(pilot, term.bridge)
        assert term.done() == []
        assert await _shows(pilot, "3%")            # 1200 of 32768, read by the start
        SWITCHES["provider"](term.bridge)
        assert await _shows(pilot, "switched to m")
    term.run(drive)
    assert term.done() == ["provider"]


@pytest.mark.parametrize("poll", ["drain_tick", "queue_tick"])
@pytest.mark.parametrize("kind", list(SWITCHES))
def test_a_switch_during_a_poll_comes_after_it(term, monkeypatch, kind, poll):
    """A poll refuses nothing, not even the picker, and the switch runs on the lane behind it."""
    held = term.hold()
    body = "_drain_and_summarize" if poll == "drain_tick" else "_drain_queue_once"

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        monkeypatch.setattr(term.bridge, body, lambda: (held(), term.did("poll")))
        getattr(term.bridge, poll)()
        await _held(pilot, held)
        assert term.bridge._busy
        assert not screens._switch_refused(term.app) and term.toasts == []
        term.app.action_model()
        assert await _settle(pilot, lambda: isinstance(term.app.screen, ModelScreen))
        await pilot.press("escape")
        assert await _settle(pilot, lambda: not isinstance(term.app.screen, ModelScreen))
        SWITCHES[kind](term.bridge)
        assert term.done() == []
        held.go.set()
        assert await _settle(pilot, lambda: kind in term.done())
        assert await _lane_done(pilot, term.bridge)
        assert "A reply is being written" not in _painted(term.app)
    term.run(drive)
    assert term.done()[:2] == ["poll", kind]
    assert {thread for _, thread in term.order} == {term.bridge._worker}


@pytest.mark.parametrize("kind", list(SWITCHES))
def test_during_a_reply_a_switch_is_refused_in_the_attached_words(term, kind):
    """The agent stands inside its reply: the pick, the picker and Settings are refused, with what
    to do. After the reply the same switch works."""
    reply = term.hold()

    def script(stream):
        stream("The sea is ")
        reply()
        stream("calm.")
        return "The sea is calm."
    term.agent.script = script

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        term.app._send_user("tell me about the sea")
        await _held(pilot, reply)
        SWITCHES[kind](term.bridge)
        assert await _shows(pilot, REPLY)
        term.app.action_model()
        assert await _shows(pilot, REPLY, 2)
        assert not isinstance(term.app.screen, ModelScreen)
        assert screens._switch_refused(term.app) and term.toasts == [REPLY_TOAST]
        reply.go.set()
        assert await _lane_done(pilot, term.bridge)
        assert term.done() == [], "a refused switch ran after all"
        SWITCHES[kind](term.bridge)
        assert await _settle(pilot, lambda: term.done()[:1] == [kind])
        assert await _lane_done(pilot, term.bridge)
    term.run(drive)


def test_a_message_that_waits_counts_as_a_reply(term, monkeypatch):
    """The message is sent, a poll still holds the lane: the reply is what comes next."""
    held = term.hold()

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        monkeypatch.setattr(term.bridge, "_drain_queue_once", held)
        term.bridge.queue_tick()
        await _held(pilot, held)
        term.app._send_user("tell me about the sea")
        SWITCHES["provider"](term.bridge)
        assert await _shows(pilot, REPLY)
        held.go.set()
        assert await _shows(pilot, "Streamed reply.")
        assert await _lane_done(pilot, term.bridge)
    term.run(drive)
    assert term.done() == []


def test_a_switch_never_lands_in_a_summary(term, monkeypatch):
    """A poll that finds a sub-agent's result goes on to write a summary. A switch given while the
    poll was still looking comes after that reply, not into it."""
    import vaf.cli.cmd.run as run_mod
    look, summary = term.hold(), term.hold()

    def script(stream):
        term.did("summary begins")
        stream("Summary.")
        summary()
        term.did("summary ends")
        return "Summary."

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        term.agent.script = script
        found = ["result"]
        monkeypatch.setattr(run_mod, "_check_subagent_results", lambda tui, agent: (
            look(), [found.pop()] if found else [])[1])
        term.bridge.drain_tick()
        await _held(pilot, look)
        SWITCHES["provider"](term.bridge)
        look.go.set()
        await _held(pilot, summary)
        assert await _shows(pilot, "Summary.")
        assert term.done() == ["summary begins"]
        summary.go.set()
        assert await _shows(pilot, "switched to m")
    term.run(drive)
    assert term.done() == ["summary begins", "summary ends", "provider"]


@pytest.mark.parametrize("first, note", [("provider", SWITCH_RUNNING_NOTE),
                                         ("engine", LOCAL_SWITCH_NOTE),
                                         ("model", LOCAL_SWITCH_NOTE)])
def test_a_second_switch_is_refused_while_one_runs(term, monkeypatch, first, note):
    """An installation takes minutes: a second pick must not wait behind it unseen. The first one
    fails here, which frees the next one too."""
    running = term.hold()

    def broken(*a, **k):
        running()
        raise RuntimeError("no luck")

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        with monkeypatch.context() as patched:
            patched.setattr(provider_switch, "switch_provider", broken)
            patched.setattr(local_engine, "apply", broken)
            patched.setattr(term.agent, "reload_local_model", broken)
            SWITCHES[first](term.bridge)
            await _held(pilot, running)
            for n, switch in enumerate(SWITCHES.values(), start=1):
                switch(term.bridge)
                assert await _shows(pilot, note, n)
            running.go.set()
            assert await _lane_done(pilot, term.bridge)
        assert term.done() == []
        SWITCHES["provider"](term.bridge)
        assert await _shows(pilot, "switched to m")
    term.run(drive)
    assert term.done() == ["provider"]


def test_a_switch_that_breaks_frees_the_next_one(term, monkeypatch):
    """The configuration cannot be written: that error leaves the switch itself."""
    def broken(cls, key, value):
        raise OSError("the disk is full")

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        with monkeypatch.context() as patched:
            patched.setattr(Config, "set", classmethod(broken))
            SWITCHES["model"](term.bridge)
            assert await _shows(pilot, "the disk is full")
        SWITCHES["provider"](term.bridge)
        assert await _shows(pilot, "switched to m")
    term.run(drive)


def test_the_toast_over_settings_has_no_esc_hint(term):
    """The engine rows ask the same bridge, also where only the provider would move, and say it
    without "esc stops it": esc leaves the menu there."""
    reply = term.hold()
    term.agent.script = lambda stream: reply() or "calm"

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        term.app._send_user("tell me about the sea")
        await _held(pilot, reply)
        screens.choose_local_engine(term.app, "llama")          # the engine in use
        screens.choose_local_engine(term.app, "vllm", state={})
        screens.choose_local_model(term.app, "q.gguf")
        assert term.toasts == [REPLY_TOAST] * 3 and "esc" not in REPLY_TOAST
        reply.go.set()
        assert await _lane_done(pilot, term.bridge)
    term.run(drive)
    assert term.done() == []


# ── what is said to wait, and what `/clear` discards ─────────────────────────────────

QUEUED = "queued, runs after the current turn"


async def _lane_held(term, monkeypatch, pilot, where, held):
    """The lane stands still in the start or in a poll. For the start, `held` is in place already."""
    if where == "poll":
        assert await _lane_done(pilot, term.bridge)
        monkeypatch.setattr(term.bridge, "_drain_queue_once", held)
        term.bridge.queue_tick()
    await _held(pilot, held)
    assert term.bridge._busy


def _hold_start(term, monkeypatch, where):
    held = term.hold()
    if where == "start":
        monkeypatch.setattr(AgentBridge, "list_sessions", lambda self: held() or [])
    return held


@pytest.mark.parametrize("where", ["start", "poll"])
def test_without_a_reply_nothing_is_said_to_wait(term, monkeypatch, where):
    """The lane is held, but by no turn: a command and the first message wait for none. The second
    message waits for the first."""
    held = _hold_start(term, monkeypatch, where)

    async def drive(pilot):
        await _lane_held(term, monkeypatch, pilot, where, held)
        term.app.run_command(parse("/session current"))
        term.app._send_user("the first question")
        assert await _shows(pilot, "the first question")
        assert QUEUED not in _painted(term.app)
        term.app._send_user("the second question")
        assert await _shows(pilot, QUEUED)
        held.go.set()
        assert await _shows(pilot, "Streamed reply.", 2)
    term.run(drive)


@pytest.mark.parametrize("where", ["start", "poll"])
def test_without_a_reply_clear_discards_none(term, monkeypatch, where):
    """`clear` says nothing of a reply, and the next message's reply is shown: hiding it is lifted
    by the end of a reply only, so it would have hidden that one."""
    held = _hold_start(term, monkeypatch, where)

    async def drive(pilot):
        await _lane_held(term, monkeypatch, pilot, where, held)
        term.app._cmd_clear(())
        term.app._send_user("the next question")
        assert await _shows(pilot, "the next question")
        assert "cleared -" not in _painted(term.app)
        held.go.set()
        assert await _shows(pilot, "conversation cleared")
        assert await _shows(pilot, "Streamed reply.")
    term.run(drive)


@pytest.mark.parametrize("before", ["reply", "waiting message"])
def test_behind_a_reply_or_a_message_it_is_said(term, monkeypatch, before):
    """A message and a command behind a reply, or behind a message a poll still holds up."""
    held = term.hold()

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        if before == "reply":
            term.agent.script = lambda stream: held() or "calm"
            term.app._send_user("the first question")
            await _held(pilot, held)
        else:
            await _lane_held(term, monkeypatch, pilot, "poll", held)
            term.app._send_user("the first question")
        term.app._send_user("the second question")
        assert await _shows(pilot, QUEUED)
        term.app.run_command(parse("/session current"))
        assert await _shows(pilot, "/session: " + QUEUED)
        assert _painted(term.app).count(QUEUED) == 2
        held.go.set()
        assert await _lane_done(pilot, term.bridge)
    term.run(drive)


def test_behind_a_switch_it_is_said(term, monkeypatch):
    """An installation takes minutes; what is given meanwhile waits for it and says so, the second
    message too. MUTATION: ask for a waiting message before the switch - red."""
    running = term.hold()

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        monkeypatch.setattr(local_engine, "apply", lambda *a, **k: running() or (
            local_engine.EngineSwitch("done", "unchanged_llama", "ok", "llama")))
        SWITCHES["engine"](term.bridge)
        await _held(pilot, running)
        term.app.run_command(parse("/session current"))
        assert await _shows(pilot, "/session: queued, runs after the switch")
        term.app._send_user("the first question")
        assert await _shows(pilot, "queued, runs after the switch", 2)
        term.app._send_user("the second question")
        assert await _shows(pilot, "queued, runs after the switch", 3)
        assert QUEUED not in _painted(term.app)
        running.go.set()
        assert await _shows(pilot, "Streamed reply.", 2)
    term.run(drive)


async def _next_reply_is_shown(term, pilot):
    """Once it is drawn, a reply of before that was not hidden is drawn too."""
    term.agent.script = lambda stream: stream("The next answer.") or "The next answer."
    term.app._send_user("the next question")
    assert await _shows(pilot, "The next answer.")


@pytest.mark.parametrize("running, waiting, note", [
    (True, 0, "cleared - the reply still running was discarded"),
    (True, 1, "cleared - the reply still running was discarded, and replies to waiting messages "
              "will be too"),
    (False, 1, "cleared - the reply to your waiting message will be discarded"),
    (False, 2, "cleared - the replies to your waiting messages will be discarded"),
])
def test_clear_discards_what_was_asked_before(term, monkeypatch, running, waiting, note):
    """The rest of a streaming reply and every reply to a message that waited stay hidden, and the
    note names them. The reply to a message sent after `clear` is shown."""
    held, answered = term.hold(), []

    def script(stream):
        stream("Some words. ")
        if running and not answered:
            held()
        answered.append(True)
        stream("Orphaned words.")
        return "Some words. Orphaned words."
    term.agent.script = script

    async def drive(pilot):
        if running:
            assert await _lane_done(pilot, term.bridge)
            term.app._send_user("the running question")
            await _held(pilot, held)
            assert await _shows(pilot, "Some words.")
        else:
            await _lane_held(term, monkeypatch, pilot, "poll", held)
        for n in range(waiting):
            term.app._send_user(f"waiting question {n}")
        term.app._cmd_clear(())
        assert await _shows(pilot, note + " ")
        held.go.set()
        assert await _shows(pilot, "conversation cleared")
        assert len(answered) == running + waiting
        await _next_reply_is_shown(term, pilot)
        assert "words." not in _painted(term.app)
    term.run(drive)


def test_a_stop_after_clear_does_not_hide_the_next_reply(term, monkeypatch):
    """esc drops the waiting message, so no reply ends before the reset."""
    held = term.hold()

    async def drive(pilot):
        await _lane_held(term, monkeypatch, pilot, "poll", held)
        term.app._send_user("the first question")
        term.app._cmd_clear(())
        assert await _shows(pilot, "cleared - the reply to your waiting message")
        await pilot.press("escape")
        assert await _shows(pilot, "Your waiting message was dropped")
        held.go.set()
        assert await _shows(pilot, "conversation cleared")
        await _next_reply_is_shown(term, pilot)
        assert "Streamed reply." not in _painted(term.app)
    term.run(drive)


def test_a_reset_that_fails_hides_nothing(term):
    """The agent's reset raises: the error is said, and the next reply is shown."""
    def broken():
        raise RuntimeError("no reset today")
    term.agent.init_chat = broken

    async def drive(pilot):
        assert await _lane_done(pilot, term.bridge)
        term.app._cmd_clear(())
        assert await _shows(pilot, "no reset today")
        await _next_reply_is_shown(term, pilot)
    term.run(drive)


def test_a_second_clear_discards_the_message_between(term, monkeypatch):
    """The first reset runs before that message is answered, and must not show its reply."""
    held = term.hold()

    async def drive(pilot):
        await _lane_held(term, monkeypatch, pilot, "poll", held)
        term.app._cmd_clear(())
        term.app._send_user("the question between")
        term.app._cmd_clear(())
        held.go.set()
        assert await _shows(pilot, "conversation cleared", 2)
        await _next_reply_is_shown(term, pilot)
        assert "Streamed reply." not in _painted(term.app)
    term.run(drive)
