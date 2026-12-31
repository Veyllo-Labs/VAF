# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An idle terminal app repaints only the cells that change.

MEASURED before the fix: `Static.update` defaults to `layout=True`, and a layout
refresh makes the screen reflow EVERY mounted widget (Compositor.reflow walks the
whole tree and builds a new map). The top bar redrew both of its cells every
0.18 s and the agent's dot every 0.1 s, also when the frame was identical, so an
idle app with 50 exchanges (about 1,000 widgets) used half a core and one with
200 exchanges saturated it, with dozens of garbage collections a second.

Three properties are pinned here, each by counting instead of timing:
  - a frame that equals the one on screen is not drawn again;
  - a cell of fixed size repaints with `layout=False`, so the transcript is not
    arranged again;
  - the top bar's pulse runs only while the agent works, and the chrome values
    (session, model, mic) reach the screen through their own watchers.

The clock is a tick count, never wall time (see tests/test_tui_avatar_timer.py
for why): every measurement runs until a timer has delivered a set number of
ticks, and the deadline only reports a stalled loop.

Reflows are counted on `Transcript.arrange`: every full reflow arranges each
container once, and an idle app does no scroll-only reflow.
"""
import asyncio
import inspect
from types import SimpleNamespace

import pytest
from textual.app import App, ComposeResult
from textual.containers import Horizontal
from textual.widget import Widget
from textual.widgets import Static

from test_tui_avatar_timer import DEADLINE, _Census, _run_until
from timing import async_wait_until, pilot_wait_until
from vaf.cli.tui_app import widgets as W
from vaf.cli.tui_app.app import VafApp
from vaf.cli.tui_app.screens import ConfirmScreen
from vaf.cli.tui_app.theme_bridge import css_variables_for

REPLIES = 40
AVATAR_TICKS = 30
SPINNER_TICKS = 30
PULSE_TICKS = 5
QUIET_TICKS = 15
SETTLE_ROUNDS = 5
ANSWER = "A short answer with a list:\n\n- one\n- two\n\nand a `code` span."


class _Probe(App):
    """The app's own CSS and chrome around a transcript: the sizes that make
    `layout=False` correct are the real ones, not a copy that could drift."""

    CSS = VafApp.CSS

    def get_css_variables(self):
        base = super().get_css_variables()
        base.update(css_variables_for("vaf"))
        return base

    def compose(self) -> ComposeResult:
        yield W.TopBar(id="topbar")
        with Horizontal(id="main"):
            yield W.Transcript(id="transcript")
        yield W.TasksLine(id="tasksline")


def _fill(app: App, replies: int) -> list:
    """Mount `replies` exchanges; only the newest reply shows its dot, as the
    app does after a turn."""
    t = app.query_one("#transcript", W.Transcript)
    msgs = []
    for i in range(replies):
        t.mount(W.UserMessage(f"question {i}", when="12:00"))
        m = W.AgentMessage(when="12:00", static_text=ANSWER)
        t.mount(m)
        m.set_avatar_visible(False)
        msgs.append(m)
    msgs[-1].set_avatar_visible(True)
    return msgs


@pytest.fixture()
def arranges(monkeypatch):
    """How often the screen arranged the transcript, i.e. ran a full reflow."""
    counter = {"n": 0}
    orig = Widget.arrange

    def counting(self, *args, **kwargs):
        counter["n"] += 1
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(W.Transcript, "arrange", counting)
    return counter


@pytest.fixture()
def updates(monkeypatch):
    """Every Static.update: (widget, layout flag, content)."""
    calls = []
    orig = Static.update

    def recording(self, content="", *, layout=True):
        calls.append((self, layout, content))
        return orig(self, content, layout=layout)

    monkeypatch.setattr(Static, "update", recording)
    return calls


def _of(calls, widget) -> list:
    return [(layout, content) for w, layout, content in calls if w is widget]


async def _settled(arranges, turn) -> None:
    """Until one ``turn`` (a coroutine function) passes without a reflow: a slow runner is still
    laying out the replies, which is no animation's doing. What reflows with every turn never
    settles, and the count that follows says so."""
    for _ in range(SETTLE_ROUNDS):
        arranges["n"] = 0
        await turn()
        if not arranges["n"]:
            break
    arranges["n"] = 0


def test_a_layout_that_is_still_going_on_is_not_counted(arranges) -> None:
    """Two reflows of a slow runner, then rest; and one with every turn, which stays counted.
    MUTATION: count from the first turn in `_settled` - red; a test that reads `arranges` without
    settling first - red, naming it."""
    late = iter([1, 1])

    async def turn():
        arranges["n"] += next(late, 0)
    asyncio.run(_settled(arranges, turn))
    assert arranges["n"] == 0 and next(late, None) is None

    async def always():
        arranges["n"] += 1
        turns.append(1)
    turns = []
    asyncio.run(_settled(arranges, always))
    assert len(turns) == SETTLE_ROUNDS
    unsettled = [name for name, test in globals().items() if name.startswith("test_")
                 and "arranges" in inspect.signature(test).parameters
                 and "_settled(" not in inspect.getsource(test)]
    assert unsettled == []


def test_idle_app_does_not_reflow_the_transcript(arranges) -> None:
    """The headline. As shipped the transcript was arranged about once per
    avatar tick (10 a second) plus once per top-bar pulse."""
    with _Census() as census:
        async def _drive():
            app = _Probe()
            async with app.run_test(size=(140, 45)) as pilot:
                msgs = _fill(app, REPLIES)
                await pilot.pause()

                async def turn():
                    census.reset()
                    await _run_until(census, msgs[-1], QUIET_TICKS)
                await _settled(arranges, turn)
                census.reset()
                reached = await _run_until(census, msgs[-1], AVATAR_TICKS)
                assert reached, (
                    f"the visible avatar delivered only {census.ticks(msgs[-1])} "
                    f"of {AVATAR_TICKS} ticks in {DEADLINE}s - the event loop "
                    f"stalled, so this run measured nothing")
                assert arranges["n"] <= 1, (
                    f"the transcript was arranged {arranges['n']} times while the "
                    f"idle dot ticked {census.ticks(msgs[-1])} times - an idle "
                    f"animation is reflowing the whole screen again")

        asyncio.run(_drive())


def test_avatar_updates_only_changed_frames_without_layout(monkeypatch, updates) -> None:
    """200 idle ticks: one update per change of the drawn body, each without
    layout. The test counts the changes itself from the bodies `_advance`
    rendered."""
    bodies = []
    orig_body = W.AgentAvatar._render_body

    def recording_body(self):
        body = orig_body(self)
        bodies.append(body)
        return body

    async def _drive():
        app = _Probe()
        async with app.run_test(size=(140, 45)) as pilot:
            msgs = _fill(app, 2)
            await pilot.pause()
            av = msgs[-1].avatar
            av._timer.pause()          # only the direct calls below draw
            await pilot.pause()
            monkeypatch.setattr(W.AgentAvatar, "_render_body", recording_body)
            on_screen = av._shown
            updates.clear()
            for _ in range(200):
                av._advance()
            changes = 0
            for body in bodies:
                if body != on_screen:
                    changes += 1
                    on_screen = body
            drawn = _of(updates, av)
            assert len(bodies) == 200, "the body must be rendered once per tick"
            assert changes >= 3, (
                f"200 idle ticks changed the frame only {changes} times - the "
                f"test no longer exercises a drift or a blink")
            assert len(drawn) == changes, (
                f"{len(drawn)} avatar updates for {changes} frame changes in 200 "
                f"ticks - identical frames are being drawn again")
            assert all(layout is False for layout, _ in drawn), (
                "the avatar cell has a fixed size; its update must not lay out "
                "the screen")

            # Shown again after a state change while hidden: drawn at once,
            # exactly once, and a second activation with nothing new draws nothing.
            msgs[-1].set_avatar_visible(False)
            av.set_state("thinking")
            updates.clear()
            msgs[-1].set_avatar_visible(True)
            av._timer.pause()
            drawn = _of(updates, av)
            assert len(drawn) == 1 and drawn[0][0] is False, (
                f"reshowing the avatar after a state change drew {drawn}")
            av.set_active(True)
            av._timer.pause()
            assert len(_of(updates, av)) == 1, (
                "an activation with an unchanged frame drew it again")

    asyncio.run(_drive())


def test_topbar_idle_paused_and_working_pulses(monkeypatch, updates) -> None:
    """Idle: no pulse and nothing drawn, measured against the avatar's clock.
    Working: every pulse repaints the left cell alone, without layout.
    Back to idle: "ready" once, then quiet again."""
    pulses = {"n": 0}
    orig_line = W.TopBar.refresh_line

    def counting_line(self):
        pulses["n"] += 1
        return orig_line(self)

    monkeypatch.setattr(W.TopBar, "refresh_line", counting_line)

    with _Census() as census:
        async def _drive():
            app = _Probe()
            async with app.run_test(size=(140, 45)) as pilot:
                msgs = _fill(app, 2)
                top = app.query_one("#topbar", W.TopBar)
                left = app.query_one("#topbar-left", Static)
                right = app.query_one("#topbar-right", Static)
                await pilot.pause()

                census.reset()
                pulses["n"] = 0
                updates.clear()
                reached = await _run_until(census, msgs[-1], QUIET_TICKS)
                assert reached, "the avatar clock stalled; nothing was measured"
                assert pulses["n"] == 0, (
                    f"the idle top bar pulsed {pulses['n']} times while the dot "
                    f"ticked {census.ticks(msgs[-1])} times - its timer runs idle")
                for _ in range(5):
                    top.refresh_line()
                assert _of(updates, left) == [] and _of(updates, right) == [], (
                    "an idle refresh with nothing changed drew the top bar again")

                top.working = True
                pulses["n"] = 0
                updates.clear()
                pulsed = await async_wait_until(
                    lambda: pulses["n"] >= PULSE_TICKS, timeout=DEADLINE)
                assert pulsed, (
                    f"the working top bar pulsed only {pulses['n']} times in "
                    f"{DEADLINE}s - its timer was not resumed")
                drawn_left = _of(updates, left)
                assert len(drawn_left) == pulses["n"], (
                    f"{len(drawn_left)} left-cell updates for {pulses['n']} pulses")
                assert all(layout is False for layout, _ in drawn_left), (
                    "the left top-bar cell is 1fr wide; a pulse must not lay out "
                    "the screen")
                assert _of(updates, right) == [], (
                    "the right top-bar cell was redrawn by a pulse that does not "
                    "change it")

                top.working = False
                await pilot.pause()
                drawn_left = _of(updates, left)
                assert "ready" in str(drawn_left[-1][1]), (
                    f"the line after work ends is {drawn_left[-1][1]!r}")
                census.reset()
                pulses["n"] = 0
                updates.clear()
                reached = await _run_until(census, msgs[-1], QUIET_TICKS)
                assert reached, "the avatar clock stalled; nothing was measured"
                assert pulses["n"] == 0 and _of(updates, left) == [], (
                    f"the top bar kept pulsing ({pulses['n']}) after work ended")

        asyncio.run(_drive())


def test_topbar_chrome_reactives_repaint_without_timer() -> None:
    """With the pulse paused, session, model and mic still reach the screen at
    once: each has its own watcher."""
    async def _drive():
        app = _Probe()
        async with app.run_test(size=(140, 45)) as pilot:
            top = app.query_one("#topbar", W.TopBar)
            left = app.query_one("#topbar-left", Static)
            right = app.query_one("#topbar-right", Static)
            await pilot.pause()
            assert not top.working
            top._pulse_timer.pause()           # and certainly no pulse here

            top.session_name = "renamed-session"
            await pilot.pause()
            assert "renamed-session" in str(left.content)
            top.model_chip = "other-model"
            await pilot.pause()
            assert "other-model" in str(right.content)
            top.mic_on = True
            await pilot.pause()
            assert "mic" in str(right.content)
            assert "other-model" in app.export_screenshot()

    asyncio.run(_drive())


class _WorkingProbe(_Probe):
    """The agent is already working when the top bar is built."""

    def compose(self) -> ComposeResult:
        top = W.TopBar(id="topbar")
        top.working = True
        yield top
        with Horizontal(id="main"):
            yield W.Transcript(id="transcript")
        yield W.TasksLine(id="tasksline")


def test_topbar_working_before_mount_pulses(monkeypatch) -> None:
    """`working` set before mount: the watcher cannot reach a timer that does
    not exist yet, so the timer must start running, not paused."""
    pulses = {"n": 0}
    orig_line = W.TopBar.refresh_line

    def counting_line(self):
        pulses["n"] += 1
        return orig_line(self)

    monkeypatch.setattr(W.TopBar, "refresh_line", counting_line)

    async def _drive():
        app = _WorkingProbe()
        async with app.run_test(size=(140, 45)) as pilot:
            await pilot.pause()
            assert app.query_one("#topbar", W.TopBar).working
            pulses["n"] = 0
            pulsed = await async_wait_until(
                lambda: pulses["n"] >= PULSE_TICKS, timeout=DEADLINE)
            assert pulsed, (
                f"a top bar mounted while the agent works pulsed only "
                f"{pulses['n']} times in {DEADLINE}s - its timer started paused")

    asyncio.run(_drive())


def test_running_tool_card_spinner_does_not_reflow(monkeypatch, arranges) -> None:
    """A spinning tool card under a long transcript turns its glyph without
    arranging the transcript (as shipped: once per frame, 11 a second)."""
    spins = {"n": 0}
    orig_spin = W.ToolCard._spin

    def counting_spin(self):
        spins["n"] += 1
        return orig_spin(self)

    monkeypatch.setattr(W.ToolCard, "_spin", counting_spin)

    async def _drive():
        app = _Probe()
        async with app.run_test(size=(140, 45)) as pilot:
            _fill(app, REPLIES)
            card = W.ToolCard("web_search", "query=x")
            app.query_one("#transcript", W.Transcript).mount(card)
            await pilot.pause()

            async def turn():
                spins["n"] = 0
                await async_wait_until(lambda: spins["n"] >= QUIET_TICKS, timeout=DEADLINE)
            await _settled(arranges, turn)
            spins["n"] = 0
            reached = await async_wait_until(
                lambda: spins["n"] >= SPINNER_TICKS, timeout=DEADLINE)
            assert reached, (
                f"the spinner delivered only {spins['n']} of {SPINNER_TICKS} "
                f"frames in {DEADLINE}s - the event loop stalled")
            assert arranges["n"] <= 1, (
                f"the transcript was arranged {arranges['n']} times while the "
                f"spinner turned {spins['n']} times")

    asyncio.run(_drive())


def test_tool_card_final_header_unchanged(updates) -> None:
    """Every change of the header's shape (status, duration, fold marker)
    still renders in full and lays out, as before."""
    async def _drive():
        app = _Probe()
        async with app.run_test(size=(140, 45)) as pilot:
            t = app.query_one("#transcript", W.Transcript)
            ok, bad = W.ToolCard("read_file", "a.txt"), W.ToolCard("bash", "ls")
            t.mount(ok)
            t.mount(bad)
            await pilot.pause()

            updates.clear()
            # Both finish before the first await: a running card's spinner
            # frames are the one header update that skips layout.
            ok.finish(ok=True, duration="1.2s")
            bad.finish(ok=False)
            left, right = str(ok._head_left.content), str(ok._head_right.content)
            assert "$success" in left and "read_file" in left and "▸" not in left
            assert "1.2s" in right
            ok.set_output("file text")
            assert "▸" in str(ok._head_left.content), "the fold marker is missing"
            await pilot.click(ok)
            await pilot.pause()
            assert "▾" in str(ok._head_left.content) and ok._body.display
            assert "error" in str(bad._head_right.content)
            assert "$error" in str(bad._head_left.content)
            header = [layout for w, layout, _ in updates
                      if w in (ok._head_left, ok._head_right,
                               bad._head_left, bad._head_right)]
            assert header and all(layout is True for layout in header), (
                "a header whose status, duration or fold marker changed must "
                "lay out like any content change")

    asyncio.run(_drive())


def test_tasks_line_skips_identical_and_draws_without_layout(updates) -> None:
    """The tasks poll repeats the same board every 1.5 s: drawn once, in the
    line's own cells; a changed elapsed time is drawn; an empty board hides it."""
    async def _drive():
        app = _Probe()
        async with app.run_test(size=(140, 45)) as pilot:
            line = app.query_one("#tasksline", W.TasksLine)
            await pilot.pause()
            row = ("[>]", "coder", "ab12cd34", "0:12", "1/3")
            updates.clear()
            line.set_tasks([row])
            line.set_tasks([row])
            drawn = _of(updates, line)
            assert len(drawn) == 1, f"the same board was drawn {len(drawn)} times"
            assert drawn[0][0] is False and line.display
            line.set_tasks([row[:3] + ("0:13",) + row[4:]])
            drawn = _of(updates, line)
            assert len(drawn) == 2 and drawn[1][0] is False
            assert "0:13" in str(drawn[1][1])
            line.set_tasks([])
            assert not line.display and len(_of(updates, line)) == 2

    asyncio.run(_drive())


def test_tasks_line_set_before_mount(updates) -> None:
    """The board may arrive before the line is mounted: it must not raise, it
    must still be shown once mounted, without a second `set_tasks`, and the
    same board is then not drawn again. A new line with no board stays hidden."""
    async def _drive():
        app = _Probe()
        async with app.run_test(size=(140, 45)) as pilot:
            assert not app.query_one("#tasksline", W.TasksLine).display
            row = ("[>]", "coder", "ab12cd34", "0:12", "1/3")
            line = W.TasksLine()
            line.set_tasks([row])
            assert line.display
            await app.query_one("#main").mount(line)
            await pilot.pause()
            assert line.display, "mounting hid a board set before mount"
            assert line._entries == [row], "mounting dropped the board"
            assert "ab12cd34" in str(line.content)
            updates.clear()
            line.set_tasks([row])
            assert _of(updates, line) == [], "the same board was drawn again"

    asyncio.run(_drive())


def test_the_wait_for_a_window_ends_when_it_is_built() -> None:
    """`push_screen` puts the window on the stack before it is composed; a runner slower than
    the pilot's pause shows a test that moment. Here the pause does not wait at all, so every
    machine meets it. MUTATION: ask the predicate alone in `pilot_wait_until` - red."""
    async def no_wait():
        pass

    async def _drive():
        app = _Probe()
        async with app.run_test(size=(140, 45)):
            slow = SimpleNamespace(app=app, pause=no_wait)
            window = ConfirmScreen("Switch anyway?", enter_yes=False)
            app.push_screen(window)
            assert app.screen is window and not str(window._keys.render())
            assert await pilot_wait_until(slow, lambda: app.screen is window)
            assert "n / enter / esc no" in str(window._keys.render())
            assert not await pilot_wait_until(slow, lambda: False, timeout=0.1)

    asyncio.run(_drive())
