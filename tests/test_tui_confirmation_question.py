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
import threading
import time
from types import SimpleNamespace

import pytest
from textual import events

from attach_harness import arm, press
from test_tui_service_bridge import (  # noqa: F401
    CHAT, _notes, _run, _settle, attached_app, boot)
from vaf.cli.tui_app import screens
from vaf.cli.tui_app.screens import (
    GATE_PAUSE_S, GATE_TOO_SOON, ConfirmScreen, GateScreen, HelpScreen, SessionsPanel)

OTHER = "web_chat-other-0002"


@pytest.fixture
def asked(attached_app, boot):  # noqa: F811
    """The app on CHAT, with a second chat. `answers()`: what the service got, `shown()`: the
    question on the screen."""
    app, service = attached_app.app, attached_app.service
    service.chats[OTHER] = [{"role": "user", "content": "older"}]
    service.titles[OTHER] = "Trip plans"
    services = [service]                    # one per connection, the last one is open
    return SimpleNamespace(
        app=app, bridge=attached_app.bridge, service=service, services=services, boot=boot,
        answers=lambda: [(f["gate_id"], f["sessionId"], f["decision"]) for s in services
                         for f in s.sent if f["type"] == "gate_response"],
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
            'The question about host_bash waits in chat "Chat 0001", up to 5 minutes. Open that '
            "chat to answer it." in n for n in _notes(app)))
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
    """A person is typing when the question opens. The keys are dim and none counts until the
    window stood there for a moment without one; then it arms itself, and shows it: "too early" goes
    with the dim row. MUTATION: take the first key; leave "too early" there; do not start the pause again at a key; keep the row dim, or bright - red."""
    app, service = asked.app, asked.service

    async def drive(pilot):
        await pilot.pause()
        service.ask(CHAT, "rm -rf project")
        assert await _settle(pilot, lambda: asked.shown())
        gate = app.screen
        assert gate._keys.has_class("-waiting") and not gate._hint.display
        await pilot.press("y", "a", "t", "escape")
        assert app.screen is gate and asked.answers() == []
        assert gate._hint.display and GATE_TOO_SOON in str(gate._hint.render())
        assert await _settle(pilot, lambda: gate._armed_at is not None)     # by itself
        assert not gate._keys.has_class("-waiting") and not gate._hint.display
        # Typing goes on: a letter that means nothing here comes just before the "y".
        await pilot.press("x", "y")
        assert app.screen is gate and gate._keys.has_class("-waiting")
        assert await _settle(pilot, lambda: gate._armed_at is not None)
        await pilot.press("y")
        assert await _settle(pilot, lambda: asked.answers() == [("rm -rf project", CHAT,
                                                                 "allow_once")])
    _run(app, drive)


@pytest.mark.parametrize("typed", [True, False])
def test_a_busy_app_starts_the_pause_anew(asked, typed):
    """The app stands still right after the window opened, for longer than the pause: nobody has
    seen the question by then, so neither a key pressed meanwhile answers nor one right after.
    MUTATION: count a beat that comes late - red."""
    app = asked.app

    async def drive(pilot):
        await pilot.pause()
        asked.service.ask(CHAT, "rm -rf project")
        assert await _settle(pilot, lambda: asked.shown())
        gate = app.screen
        key = threading.Timer(0.6, lambda: typed and app.post_message(events.Key("a", "a")))
        key.start()
        time.sleep(2 * GATE_PAUSE_S)                # the event loop stands still
        key.join()
        gate._beat()
        assert gate._armed_at is None
        await pilot.press("y")
        assert app.screen is gate and asked.answers() == []
    _run(app, drive)


def test_a_gap_starts_the_pause_anew(asked):
    """And does not only skip a beat. MUTATION: count the gap and go on with the pause - red."""
    app = asked.app

    async def drive(pilot):
        await pilot.pause()
        asked.service.ask(CHAT, "rm -rf project")
        assert await _settle(pilot, lambda: asked.shown())
        gate = app.screen
        gate._since -= 60                           # the pause has long passed
        gate._beat_at -= 60
        gate._beat()                                # after a gap
        gate._beat()                                # and on time
        assert gate._armed_at is None
    _run(app, drive)


def test_an_older_count_does_not_go_on(asked):
    """Every key starts a count of its own; once the window is armed nothing moves that moment.
    MUTATION: leave the count before it running - red (the window arms again and again, and a key
    pressed in between is refused)."""
    app = asked.app

    async def drive(pilot):
        await pilot.pause()
        asked.service.ask(CHAT, "ls")
        assert await _settle(pilot, lambda: asked.shown())
        gate = app.screen
        await pilot.press("x", "x")
        assert await _settle(pilot, lambda: gate._armed_at is not None)
        armed = gate._armed_at
        assert not await _settle(pilot, lambda: gate._armed_at != armed, 0.5)
    _run(app, drive)


@pytest.mark.parametrize("above", ["the help", "another question"])
def test_a_key_for_the_window_above_is_not_this_ones(asked, above):
    """A key that means nothing counted here, another window opened above, "y" was pressed there,
    and that window is gone when the app looks up what the key does. MUTATION: keep the verdict on
    the earlier key - red."""
    app = asked.app

    async def drive(pilot):
        await pilot.pause()
        app.show_gate("host_bash", "r", "below", question=(CHAT, "below"))
        await arm(pilot)
        gate = app.screen
        await pilot.press("x")
        assert gate._counts
        if above == "the help":
            app.push_screen(HelpScreen())
        else:
            app.show_gate("host_bash", "r", "above", question=(CHAT, "above"))
        await pilot.pause()
        if above == "the help":
            app.pop_screen()
        else:
            app.gate_decided("cancel", "above")
        assert app.screen is gate
        await app._check_bindings("y")              # what the app does with the key by now
        assert app.screen is gate and asked.answers() == []
    _run(app, drive)


def test_a_key_is_judged_by_the_time_it_was_pressed(asked):
    """Handled after the window armed itself, pressed before. MUTATION: ask only whether the window
    is armed; read the time when the key is handled - red."""
    app = asked.app

    async def drive(pilot):
        await pilot.pause()
        asked.service.ask(CHAT, "rm -rf project")
        assert await _settle(pilot, lambda: asked.shown())
        await arm(pilot)
        gate, key = app.screen, events.Key("a", "a")
        assert abs(key.time - screens._event_clock()) < 60      # one clock, on every platform
        key.time = gate._armed_at - 0.001
        app.post_message(key)
        await pilot.pause()
        assert app.screen is gate and gate._hint.display and asked.answers() == []
    _run(app, drive)


def test_a_held_key_does_not_answer_the_next_question(asked):
    """"y" answers one question and is held; its first repeat comes 0.66 s later, when the turn's
    next question is there. MUTATION: a pause of half a second; keep the window armed that was
    below another one - red."""
    app, service = asked.app, asked.service

    async def drive(pilot):
        await pilot.pause()
        service.ask(CHAT, "below")
        assert await _settle(pilot, lambda: asked.shown() == "below")
        await arm(pilot)
        service.push(dict(service.asked[CHAT], gate_id="one", args_preview="one"))
        assert await _settle(pilot, lambda: asked.shown() == "one")
        await press(pilot, "y")
        assert await _settle(pilot, lambda: asked.shown() == "below")
        service.push(dict(service.asked[CHAT], gate_id="next", args_preview="next"))
        assert await _settle(pilot, lambda: asked.shown() == "next")
        end = time.monotonic() + 0.66
        assert not await _settle(pilot, lambda: asked.shown() != "next", end - time.monotonic())
        await pilot.press("y")
        assert asked.shown() == "next" and len(asked.answers()) == 1
    _run(app, drive)


def test_the_window_below_waits_again_when_it_is_on_top(asked):
    """MUTATION: keep it armed - red."""
    app = asked.app

    async def drive(pilot):
        await pilot.pause()
        asked.service.ask(CHAT, "below")
        assert await _settle(pilot, lambda: asked.shown() == "below")
        await arm(pilot)
        app.push_screen(HelpScreen())
        assert await _settle(pilot, lambda: isinstance(app.screen, HelpScreen))
        await pilot.press("escape", "y")
        assert asked.shown() == "below" and asked.answers() == []
    _run(app, drive)


@pytest.mark.parametrize("trouble", ["every beat is late", "the beats stop"])
def test_a_window_never_refuses_for_good(asked, monkeypatch, trouble):
    """On a machine that never keeps up, and when the timer is lost, a person still gets to answer.
    MUTATION: start the pause again at every late beat; start the beats only once - red."""
    app = asked.app
    if trouble == "every beat is late":
        monkeypatch.setattr(screens, "GATE_GAP_S", -1.0)

    async def drive(pilot):
        await pilot.pause()
        asked.service.ask(CHAT, "ls")
        assert await _settle(pilot, lambda: asked.shown())
        gate = app.screen
        if trouble == "the beats stop":
            # The window is on top before it has handled that it is there, which starts them.
            assert await _settle(pilot, lambda: gate._beats is not None)
            gate._beats.stop()
            await pilot.press("escape")
            assert app.screen is gate
        assert await _settle(pilot, lambda: gate._armed_at is not None)
        await pilot.press("escape")
        assert await _settle(pilot, lambda: asked.answers() == [("ls", CHAT, "cancel")])
    _run(app, drive)


def test_quitting_does_not_wait_for_the_window(asked):
    """MUTATION: swallow every key while the pause runs - red."""
    app = asked.app

    async def drive(pilot):
        await pilot.pause()
        asked.service.ask(CHAT, "ls")
        assert await _settle(pilot, lambda: asked.shown())
        await pilot.press("ctrl+q")
        assert app._exit and asked.answers() == []
    _run(app, drive)


# ── the yes/no question ─────────────────────────────────────────────────────────────

# When a held key repeats for the first time, and then: X11's and Windows' slower defaults.
_REPEATS = (0.66, 0.05, 0.05)


async def _held(pilot, key):
    """The key that was just pressed stays down."""
    for wait in _REPEATS:
        end = time.monotonic() + wait
        await _settle(pilot, lambda: time.monotonic() >= end, wait)
        await pilot.press(key)


@pytest.mark.parametrize("way", ["the prompt", "the palette"])
def test_the_enter_that_gave_the_command_does_not_confirm_it(asked, monkeypatch, way):
    """MEASURED BEFORE: a second Enter right behind the one of "clear" opened a new chat, and the
    question was never read. A held Enter sends one too. MUTATION: take the first key;
    a pause of half a second - red."""
    app, cleared = asked.app, []
    monkeypatch.setattr(asked.bridge, "clear_conversation", lambda: cleared.append(True))

    async def drive(pilot):
        await pilot.pause()
        if way == "the palette":
            app.action_palette()
            await pilot.pause()
        await pilot.press(*"clear", "enter")
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        question = app.screen
        await pilot.press("enter")
        await _held(pilot, "enter")
        assert app.screen is question and cleared == []
        assert question._hint.display and GATE_TOO_SOON in str(question._hint.render())
        await press(pilot, "enter")
        assert await _settle(pilot, lambda: cleared == [True])
        assert not isinstance(app.screen, ConfirmScreen)
    _run(app, drive)


def test_deleting_a_chat_waits_for_a_key_that_was_not_typed_ahead(asked, monkeypatch):
    """"d" and "y" in the sessions panel, typed as one word. MUTATION: take the first key - red."""
    app, deleted = asked.app, []
    monkeypatch.setattr(asked.bridge, "delete_session", deleted.append)

    async def drive(pilot):
        await pilot.pause()
        app.post_message(SessionsPanel.DeleteRequested(OTHER, "Trip plans"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("y", "enter")
        assert isinstance(app.screen, ConfirmScreen) and deleted == []
        await press(pilot, "y")
        assert await _settle(pilot, lambda: deleted == [OTHER])
    _run(app, drive)


def test_a_message_typed_ahead_answers_no_question_that_opens_by_itself(asked):
    """The question before a download comes from the bridge's thread, a moment after the pick: a
    person may be writing by then. The row with the keys is dim until one counts. MUTATION: take
    the first key; keep the row bright - red."""
    app, answers = asked.app, []

    async def drive(pilot):
        await pilot.pause()
        app.ask_yes("Download several GB?", lambda: answers.append("yes"))
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        question = app.screen
        assert question._keys.has_class("-waiting") and not question._hint.display
        await pilot.press("y", "e", "s", "n", "o", "enter", "escape")
        assert app.screen is question and answers == [] and question._hint.display
        assert await _settle(pilot, lambda: question._armed_at is not None)     # by itself
        assert not question._keys.has_class("-waiting") and not question._hint.display
        await pilot.press("y")
        assert await _settle(pilot, lambda: answers == ["yes"])
    _run(app, drive)


@pytest.mark.parametrize("key, answer", [("y", True), ("enter", True), ("n", False),
                                         ("escape", False)])
def test_a_yes_no_question_that_was_read_takes_its_keys(asked, key, answer):
    """MUTATION: swap two answers; let a key that was waited for close nothing - red."""
    app, answers = asked.app, []

    async def drive(pilot):
        await pilot.pause()
        app.push_screen(ConfirmScreen("Really?"), answers.append)
        assert await _settle(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        question = app.screen
        assert await _settle(pilot, lambda: question._armed_at is not None)
        await pilot.press(key)
        assert await _settle(pilot, lambda: answers == [answer])
        assert app.screen is not question
    _run(app, drive)


# ── a window that is closed twice ───────────────────────────────────────────────────

@pytest.mark.parametrize("order", ["next question", "alone", "below the help", "two at once"])
def test_a_window_closes_itself_and_nothing_else(asked, order):
    """Decided before the window has handled its own opening, or while what stood above it goes: it
    is closed once, the question after it stays, and the app goes on. MUTATION: `dismiss` without
    the look at who is on top - red (the next question is gone, or the app ends)."""
    app = asked.app

    def _ask(name):
        app.show_gate("host_bash", "r", name, question=(CHAT, name))

    async def drive(pilot):
        await pilot.pause()
        _ask("one")
        if order == "below the help":
            app.push_screen(HelpScreen())
            await pilot.pause()
            app.pop_screen()
        if order == "two at once":
            _ask("two")
            app.gate_decided("the connection ended")
        else:
            app.gate_decided("cancel", "one")
        if order == "next question":
            _ask("two")
        for _ in range(5):
            await pilot.pause()
        assert app._exception is None
        assert asked.shown() == ("two" if order == "next question" else None)
        assert len(app.screen_stack) == 1 + (order == "next question") and asked.answers() == []
    _run(app, drive)


@pytest.mark.parametrize("what", ["decided elsewhere", "its chat is left"])
def test_a_key_and_another_end_in_the_same_moment(asked, what):
    """The window is closed by the key, and its question is decided elsewhere, or its chat left,
    before the app hears of the key: the other one holds and nothing is sent. MUTATION: take the
    window off the list without looking - red (the app ends); send the answer all the same - red."""
    app = asked.app

    async def drive(pilot):
        await pilot.pause()
        app.show_gate("host_bash", "r", "ls", question=(CHAT, "one"))
        await pilot.pause()
        app.screen._close("always")
        if what == "decided elsewhere":
            app.gate_decided("cancel", "one")
        else:
            app._bridge.session = SimpleNamespace(id=OTHER, name="", messages=[])
            app._close_gates_of_other_chats()
        for _ in range(5):
            await pilot.pause()
        assert app._exception is None and asked.answers() == [] and app._gates == []
        assert not any("gate: always" in n for n in _notes(app))
    _run(app, drive)


# ── random orders ───────────────────────────────────────────────────────────────────

class _Orders:
    """A person, the service and a second surface, in any order, on the real app."""

    STEPS = ("ask", "ask", "pick", "pick", "serve", "serve", "serve", "key", "key", "decide",
             "help", "typing", "clash", "loss")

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
        await press(self.pilot, key)
        said, chat = self.world.answers()[len(before):], self.owner[read]
        # None only when the question was decided elsewhere, or its chat left, just before the key.
        went = (self.world.service.asked.get(chat, {}).get("gate_id") != read
                or self.world.bridge.session.id != chat)
        assert said == [(read, chat, decision)] or (went and not said), (read, said)

    async def clash(self):
        """A key and a decision from elsewhere before the app hears of the key."""
        gate, before = self.world.app.screen, len(self.world.answers())
        if isinstance(gate, GateScreen) and gate in self.world.app._gates:
            gate._close("always")
            self.world.app.gate_decided("cancel", gate.question[1])
            chat = gate.question[0]
            if self.world.service.asked.get(chat, {}).get("gate_id") == gate.question[1]:
                # The service says so too, after every copy of the question it has sent: one can
                # still be on its way here from a chat that was just opened again.
                self.world.service.decide(chat)
            await self.pilot.pause()
            assert len(self.world.answers()) == before, "answered though decided elsewhere"

    async def loss(self):
        """The connection ends and the same process answers: its open questions come again."""
        world, old = self.world, self.world.service
        while old.serve():                          # what it had read is handled
            pass
        world.service = world.boot.service = old.successor(running=True)
        world.services.append(world.service)
        old.close()
        assert await _settle(self.pilot, lambda: len(world.boot.tokens) == len(world.services)
                             and not world.bridge._closed)
        world.service.hold = True

    async def run(self, steps):
        for _ in range(steps):
            step = self.rnd.choice(self.STEPS)
            self.log.append(step)
            await getattr(self, step)()
            assert self.world.app._exception is None, "the app has ended"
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
    from vaf.core.instance import Instance
    world.boot.running = Instance(pid=0, mode="tray")       # the process the terminal began with
    world.service.hold = True
    for seed in seeds:
        orders = _Orders(seed, world, pilot)
        try:
            await orders.run(steps)
        except AssertionError as exc:
            raise AssertionError(f"seed {seed}: {exc}\n{orders.log}") from exc


def test_random_orders_answer_what_is_on_the_screen(asked):
    """Questions in two chats, switches between them, answers here and elsewhere, also at once,
    another window above, letters typed without looking, the connection that ends. Every answer names the question and the chat that were
    on the screen, and at the end the open question of the chat on screen is there, alone.
    MUTATION: keep the windows of the chat left; take the first key - red."""
    async def drive(pilot):
        await pilot.pause()
        await random_orders(asked, pilot, range(8))
    _run(asked.app, drive, limit=120)
