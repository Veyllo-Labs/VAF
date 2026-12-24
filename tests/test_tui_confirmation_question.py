# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An answer typed in the terminal app belongs to the question on the screen
(`VafApp.show_gate`, `GateScreen.question`).

MEASURED BEFORE: a person picks chat B, a question of chat A opens before B's answer arrives, B
opens with a question of its own. The window still showed A's command, and "y" allowed B's, which
was never on the screen. The real app runs here, over `attach_harness.FakeService`, whose `ask`
and `decide` are the service's store of open questions; each test names the mutation it catches.
"""
import random
from types import SimpleNamespace

import pytest

from attach_harness import press
from test_tui_service_bridge import (  # noqa: F401
    CHAT, _notes, _run, _settle, attached_app, boot)
from vaf.cli.tui_app.screens import GATE_TOO_SOON, GateScreen, HelpScreen

OTHER = "web_chat-other-0002"


@pytest.fixture
def asked(attached_app):  # noqa: F811
    """The app on CHAT, with a second chat. `answers()`: what the service got, `shown()`: the
    question on the screen."""
    app, service = attached_app.app, attached_app.service
    service.chats[OTHER] = [{"role": "user", "content": "older"}]
    return SimpleNamespace(
        app=app, bridge=attached_app.bridge, service=service,
        answers=lambda: [(f["gate_id"], f["sessionId"], f["decision"]) for f in service.sent
                         if f["type"] == "gate_response"],
        shown=lambda: app.screen._preview if isinstance(app.screen, GateScreen) else None)


@pytest.mark.parametrize("key, decision", [("y", "allow_once"), ("t", "allow_chat"),
                                           ("a", "allow_always"), ("escape", "cancel")])
def test_the_answer_names_the_question_that_was_read(asked, key, decision):
    """The sequence of the module docstring: A's window closes with A, B's question is shown, and
    the key answers that one. MUTATION: keep the window of the chat left; swallow the second
    question; answer with the id the bridge saw last - red."""
    app, bridge, service = asked.app, asked.bridge, asked.service
    service.asked[OTHER] = {"type": "gate_required", "sessionId": OTHER, "gate_id": "rm -rf project",
                            "tool": "host_bash", "reason": "r", "args_preview": "rm -rf project"}

    async def drive(pilot):
        await pilot.pause()
        service.hold = True
        bridge.load_session(OTHER)
        service.ask(CHAT, "ls")
        assert await _settle(pilot, lambda: asked.shown() == "ls")
        service.serve()
        assert await _settle(pilot, lambda: asked.shown() == "rm -rf project")
        assert asked.answers() == [] and len(app._gates) == 1
        await press(pilot, key)
        assert await _settle(pilot, lambda: asked.answers())
        assert asked.answers() == [("rm -rf project", OTHER, decision)]
        assert not isinstance(app.screen, GateScreen)
    _run(app, drive)


def test_a_question_comes_back_with_its_chat(asked):
    """The chat is left with its question open: nothing is answered, a line says where it waits,
    and it stands there again when the chat is opened. MUTATION: answer "cancel" when the window
    is taken down; say nothing - red."""
    app, bridge, service = asked.app, asked.bridge, asked.service

    async def drive(pilot):
        await pilot.pause()
        service.ask(CHAT, "ls")
        assert await _settle(pilot, lambda: asked.shown() == "ls")
        bridge.load_session(OTHER)
        assert await _settle(pilot, lambda: asked.shown() is None)
        assert await _settle(pilot, lambda: any(
            "The question about host_bash waits in the chat you left" in n for n in _notes(app)))
        bridge.load_session(CHAT)
        assert await _settle(pilot, lambda: asked.shown() == "ls")
        assert asked.answers() == []
        await press(pilot, "y")
        assert await _settle(pilot, lambda: asked.answers() == [("ls", CHAT, "allow_once")])
    _run(app, drive)


def test_a_chat_opened_again_shows_its_question_once(asked):
    """MUTATION: open a second window for the same question - red (it would be asked again after
    the answer)."""
    app, bridge, service = asked.app, asked.bridge, asked.service

    async def drive(pilot):
        await pilot.pause()
        service.ask(CHAT, "ls")
        assert await _settle(pilot, lambda: asked.shown() == "ls")
        bridge.load_session(CHAT)
        assert await _settle(pilot, lambda: service.sent_types().count("load_session") == 2)
        await pilot.pause(0.2)
        assert len(app._gates) == 1
        await press(pilot, "y")
        assert await _settle(pilot, lambda: asked.shown() is None)
    _run(app, drive)


def test_two_questions_of_one_chat_are_both_asked(asked):
    """A second one stands above the first; each key answers the one that is shown. MUTATION:
    drop the second, or the first - red."""
    app, service = asked.app, asked.service

    async def drive(pilot):
        await pilot.pause()
        service.ask(CHAT, "one")
        assert await _settle(pilot, lambda: asked.shown() == "one")
        service.ask(CHAT, "two")
        assert await _settle(pilot, lambda: asked.shown() == "two")
        await press(pilot, "escape")
        assert await _settle(pilot, lambda: asked.shown() == "one")
        # The key that answered the first one, held a moment too long, does not answer this one.
        await pilot.press("y")
        assert asked.shown() == "one"
        await press(pilot, "y")
        assert await _settle(pilot, lambda: len(asked.answers()) == 2)
        assert asked.answers() == [("two", CHAT, "cancel"), ("one", CHAT, "allow_once")]
    _run(app, drive)


def test_a_decision_from_elsewhere_closes_its_own_window(asked):
    """Below another question and below the help: the window goes, no key of it is taken, and the
    other one stays. MUTATION: close every window, or the one on top; let the window below answer
    once the help is gone - red."""
    app, service = asked.app, asked.service

    async def drive(pilot):
        await pilot.pause()
        service.ask(CHAT, "one")
        assert await _settle(pilot, lambda: asked.shown() == "one")
        service.push(dict(service.asked[CHAT], gate_id="two", args_preview="two"))
        assert await _settle(pilot, lambda: asked.shown() == "two")
        service.decide(CHAT)                            # "one"
        assert await _settle(pilot, lambda: len(app._gates) == 1)
        assert asked.shown() == "two"
        app.push_screen(HelpScreen())
        assert await _settle(pilot, lambda: isinstance(app.screen, HelpScreen))
        app.gate_decided("cancel", "two")
        assert app._gates == [] and isinstance(app.screen, HelpScreen)
        await pilot.press("escape")
        assert await _settle(pilot, lambda: len(app.screen_stack) == 1)
        assert asked.answers() == []
    _run(app, drive)


def test_a_key_typed_ahead_answers_nothing(asked):
    """A person is typing "ya" when the question opens. No key counts until none was pressed for
    a moment; the window says so. MUTATION: take the first key; count the pause from the opening
    alone - red."""
    app, service = asked.app, asked.service

    async def drive(pilot):
        await pilot.pause()
        service.ask(CHAT, "rm -rf project")
        assert await _settle(pilot, lambda: asked.shown())
        gate = app.screen
        await pilot.press("y", "a", "escape")
        assert app.screen is gate and asked.answers() == []
        assert gate.query_one("#gate-too-soon").display
        assert GATE_TOO_SOON in str(gate.query_one("#gate-too-soon").render())
        # Still typing, long after the window opened: another letter comes just before the "y".
        gate._quiet_since -= 60
        await pilot.press("x", "y")
        assert app.screen is gate and asked.answers() == []
        await press(pilot, "y")
        assert await _settle(pilot, lambda: asked.answers() == [("rm -rf project", CHAT,
                                                                 "allow_once")])
    _run(app, drive)


def test_a_key_before_the_window_is_painted_answers_nothing(asked, monkeypatch):
    """MUTATION: count from the mount - red."""
    app = asked.app
    monkeypatch.setattr(GateScreen, "_painted", lambda self: None)

    async def drive(pilot):
        await pilot.pause()
        app.show_gate("host_bash", "r", "ls", question=(CHAT, "g"))
        await pilot.pause()
        app.screen.on_key(None)
        app.screen.action_answer("once")
        assert isinstance(app.screen, GateScreen) and asked.answers() == []
    _run(app, drive)


# ── random orders ───────────────────────────────────────────────────────────────────

class _Orders:
    """A person, the service and a second surface, in any order, on the real app."""

    STEPS = ("ask", "ask", "pick", "pick", "serve", "serve", "serve", "key", "key", "decide",
             "help", "typing")

    def __init__(self, seed, world, pilot):
        self.rnd, self.world, self.pilot = random.Random(seed), world, pilot
        self.log, self.made, self.owner = [], 0, {}

    async def ask(self):
        chat = self.rnd.choice([CHAT, OTHER])
        if chat not in self.world.service.asked:
            self.made += 1
            self.owner[f"command {self.made}"] = chat
            self.world.service.ask(chat, f"command {self.made}")

    async def pick(self):
        if not isinstance(self.world.app.screen, GateScreen):
            self.world.bridge.load_session(self.rnd.choice([CHAT, OTHER]))

    async def serve(self):
        self.world.service.serve()

    async def decide(self):
        if self.world.service.asked:
            self.world.service.decide(self.rnd.choice(list(self.world.service.asked)))

    async def help(self):
        app = self.world.app
        if isinstance(app.screen, HelpScreen):
            app.pop_screen()
        elif len(app.screen_stack) < 6:
            app.push_screen(HelpScreen())

    async def typing(self):
        """Keys of a message, without a look at the screen: they answer nothing."""
        gate, before = self.world.app.screen, len(self.world.answers())
        if isinstance(gate, GateScreen):
            await self.pilot.press("x", "y", "a")
            assert len(self.world.answers()) == before, "a typed letter answered"

    async def key(self):
        read, before = self.world.shown(), self.world.answers()
        if read is None:
            return
        key, decision = self.rnd.choice([("y", "allow_once"), ("a", "allow_always"),
                                         ("escape", "cancel")])
        gate = self.world.app.screen
        await press(self.pilot, key)
        said = self.world.answers()[len(before):]
        # None only when the decision from elsewhere was read just before the key.
        assert said == ([] if gate._over else [(read, self.owner[read], decision)]), (read, said)

    async def run(self, steps):
        for _ in range(steps):
            step = self.rnd.choice(self.STEPS)
            self.log.append(step)
            await getattr(self, step)()
            if self.rnd.random() < 0.7:
                await self.pilot.pause()
        app, bridge, service = self.world.app, self.world.bridge, self.world.service
        while service.serve():
            await self.pilot.pause()

        def _ends_right():
            if isinstance(app.screen, HelpScreen):
                app.pop_screen()
            wanted = service.asked.get(bridge._shown_id, {}).get("gate_id")
            # One that is over can still wait below the help for its turn to close.
            windows = [s for s in app.screen_stack if isinstance(s, GateScreen) and not s._over]
            return (service._inbox.empty() and self.world.shown() == wanted
                    and windows == app._gates and len(windows) == bool(wanted))
        assert await _settle(self.pilot, _ends_right), (
            bridge._shown_id, {c: q["gate_id"] for c, q in service.asked.items()},
            [(type(s).__name__, getattr(s, "question", ""), getattr(s, "_over", ""))
             for s in app.screen_stack])
        for chat in list(service.asked):        # nothing stays behind for the next order
            service.decide(chat)
        assert await _settle(self.pilot, lambda: not app._gates)
        while isinstance(app.screen, HelpScreen):
            app.pop_screen()
            await self.pilot.pause()


async def random_orders(world, pilot, seeds, steps=25):
    world.service.hold = True
    for seed in seeds:
        orders = _Orders(seed, world, pilot)
        try:
            await orders.run(steps)
        except AssertionError as exc:
            raise AssertionError(f"seed {seed}: {exc}\n{orders.log}") from exc


def test_random_orders_answer_what_is_on_the_screen(asked):
    """Questions in two chats, switches between them, answers here and elsewhere, another window
    above, letters typed without looking. Every answer names the question and the chat that were
    on the screen, and at the end the open question of the chat on screen is there, alone.
    MUTATION: keep the windows of the chat left; take the first key - red."""
    async def drive(pilot):
        await pilot.pause()
        await random_orders(asked, pilot, range(8))
    _run(asked.app, drive)
