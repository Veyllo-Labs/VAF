# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""All overlays of the terminal app. Every one is keyboard-complete: arrows walk,
enter/space activates, esc goes back - the mouse is a second way in, never the
only one.

The settings screen is the `vaf settings` main menu (cli/cmd/settings.py) as a
stacked arrow menu. Boolean rows write their real config keys immediately - the
same single `Config.set` the inquirer menu performs. The provider and API model
open the model overlay, which applies them to the RUNNING agent and asks for an
API key when one is missing. The context limit and the numeric choices take a
free value through NumberScreen, the microphone submenu enumerates real devices
(once per entry, behind an fd-2 guard), and About renders the shared facts.
The engine and the local model go to the bridge, which asks the running service
for them when attached; their submenus load off the UI thread. A row that has no
way here yet (the model download) says `vaf settings` instead of pretending.
"""
import logging
import os
import re
import sys
import time
from contextlib import contextmanager

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, ScreenResultType
from textual.widgets import Input, ListItem, ListView, Static

from vaf import terminal_text
from vaf.cli.themes import THEMES
from vaf.core.local_engine import LABELS as ENGINE_LABELS
from vaf.core.tool_dispatch import clip_middle
from vaf.cli.tui_app.theme_bridge import THEME_ORDER, persist_theme
from vaf.cli.tui_app.widgets import _escape as _esc


def first_selectable(rows) -> int:
    """The index of the first row a person can act on: notes and separators are text, and a
    list that opens on one does nothing on Enter."""
    return next((i for i, row in enumerate(rows) if row[0] not in ("note", "sep")), 0)


def fit_line(text, limit: int) -> str:
    """``text`` on one line of at most ``limit`` characters, ending in an ellipsis when cut."""
    text = str(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


# When a key answers a question (`QuestionScreen`), in seconds: after a pause without one, longer
# than a held key takes to repeat. Beats count the pause. After a gap this long between two of them
# the app was busy and the window may not have been on the screen, so the pause starts anew; that
# many times at most, or a slow machine would refuse every key for good.
GATE_PAUSE_S, GATE_BEAT_S, GATE_GAP_S, GATE_GAPS = 1.0, 0.1, 0.25, 10
GATE_TOO_SOON = "Too early. Read the question; a key counts as soon as the row above is bright."
# The clock of an event's `time` (textual/_time.py).
_event_clock = time.perf_counter if sys.platform == "win32" else time.monotonic


class QuestionScreen(ModalScreen[ScreenResultType]):
    """A question whose answer does something: only a key of somebody who can have read it counts.

    A person who is typing a message when the window opens has not read it, and neither has one
    whose Enter gave the command or made the pick that opened it: that key can be pressed twice, or
    held. So the window arms itself (`_arm`) once it stood there for GATE_PAUSE_S without a key
    while the app kept up; until then the row with the keys is dim. A key counts only when it was
    pressed after that, by its own time, since one pressed while the app was busy is handled later.
    Every key starts the pause again.

    One pause for every question, also one a person has just asked for: by default a held key
    repeats for the first time after up to 0.66 s, so half a second would take the Enter that
    opened the window.

    A subclass yields `_keys` (the row with the keys) and `_hint`, and answers with `_answer`.
    """

    DEFAULT_CSS = """
    QuestionScreen .-waiting { text-opacity: 40%; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._over = False
        self._armed_at = None           # since when a key counts, None while none does
        self._counts = False            # whether the key being handled does
        self._since = self._beat_at = _event_clock()
        self._beats, self._gaps = None, 0
        # Held here: a beat can still come while the window is being taken apart.
        self._keys = Static(classes="modal-keys -waiting")
        self._hint = Static(f"[$warning]{GATE_TOO_SOON}[/]")
        self._hint.display = False

    def _close(self, word) -> None:
        """The one way out. `dismiss` pops the window on top, whichever that is, so it is asked for
        this one only: closed already, or below another one, there is nothing to do (yet)."""
        self._over = True
        if self.app.screen is self:
            self.dismiss(word)

    def on_screen_resume(self) -> None:
        # Opened, or what stood above it is gone. It can be closed again by now.
        if self._over:
            self._close(None)
            return
        self._gaps = 0
        self._pause()

    def on_screen_suspend(self) -> None:
        # A key's action is looked up on the window that is on top by then, which can be this one
        # again: the verdict on an earlier key is not that key's.
        self._counts = False

    def _pause(self) -> None:
        """No key counts from here on, until the pause has passed."""
        self._armed_at = None
        self._since = self._beat_at = _event_clock()
        if self._beats is not None:
            self._beats.stop()
        self._beats = self.set_interval(GATE_BEAT_S, self._beat)
        self._keys.add_class("-waiting")

    def _beat(self) -> None:
        now = _event_clock()
        gap, self._beat_at = now - self._beat_at, now
        if gap > GATE_GAP_S and self._gaps < GATE_GAPS:
            self._gaps += 1
            self._since = now
        elif now - self._since >= GATE_PAUSE_S:
            self._arm()

    def _arm(self) -> None:
        self._beats.stop()
        self._armed_at = _event_clock()
        self._keys.remove_class("-waiting")
        self._hint.display = False      # it is not too early any more

    def on_key(self, event) -> None:
        # Before the key's action: the bindings are asked once the key has bubbled up.
        self._counts = self._armed_at is not None and event.time > self._armed_at
        if not self._over:
            self._pause()

    def _answer(self, result) -> None:
        """What a key of the window does: the answer, or why it is none yet."""
        if self._over:
            return
        if self._counts:
            self._close(result)
        else:
            self._hint.display = True


class GateScreen(QuestionScreen[str]):
    """The confirmation gate as a modal - warning-colored, keyboard-first.

    Dismisses with "once" / "chat" / "always" / "cancel"; the bridge maps those
    onto the engine's allow_once/allow_chat/allow_always/cancel contract and
    answers the waiting question through vaf.answer_confirmation, with the
    id of the question this screen shows.

    "always" is labelled for what it does: it allows the tool for this user
    everywhere AND trusts the current folder for every gated tool, not only
    this tool in this folder - or only the tool, when the gate says the tool's
    effect is not in a folder (`always_trusts_folder`). `folder` is that folder, shown above
    the keys: attached to the service it is not always the one this terminal was started in.
    A question that ignores
    standing answers (`offer_standing` false) offers "once" and "cancel" only,
    and the keys for the other two do nothing there.

    `question`, the chat and the id of the question shown, stays with the window: an answer
    names those and nothing the bridge learned since. Only a key pressed here answers, once it
    counts (`QuestionScreen`). A window
    taken down (`take_down`) answers nothing: the question was decided elsewhere, or its chat
    left the screen.
    """

    BINDINGS = [
        Binding("y", "answer('once')", "allow once"),
        Binding("t", "answer('chat')", "this chat"),
        Binding("a", "answer('always')", "always"),
        Binding("escape", "answer('cancel')", "cancel"),
    ]

    def __init__(self, tool: str, reason: str, preview: str = "", notes: str = "", *,
                 offer_standing: bool = True, trusts_folder: bool = True,
                 folder: str = "", question: tuple = ("", "")) -> None:
        super().__init__()
        self.question = question
        self._tool = tool
        self._reason = reason
        self._preview = preview
        self._notes = notes
        self._offer_standing = offer_standing
        self._trusts_folder = trusts_folder
        self._folder = folder

    def compose(self) -> ComposeResult:
        with Vertical(id="gate-box", classes="modal-box"):
            yield Static("[bold $warning]⚠ confirmation required[/]", classes="modal-title")
            yield Static(
                f"[$text]The tool [bold]{_esc(self._tool)}[/bold] wants to run.[/]\n"
                f"[$vaf-muted]{_esc(self._reason)}[/]", classes="modal-body")
            if self._preview:
                yield Static(f"[$text]{_esc(self._preview)}[/]", classes="modal-body")
            if self._notes:
                yield Static(f"[$vaf-muted]({_esc(self._notes)})[/]", classes="modal-body")
            if self._folder and self._offer_standing and self._trusts_folder:
                # Start and end of a very long path: the keys below stay on the screen.
                shown = clip_middle(" ".join(terminal_text(self._folder).split()), 240,
                                    marker=" ... ")
                yield Static(f"[$vaf-muted]this folder:[/] [$text]{_esc(shown)}[/]",
                             classes="modal-body")
            keys = "[$text][bold]y[/bold][/] [$vaf-muted]allow once[/]   "
            if self._offer_standing:
                always = "always (tool + this folder)" if self._trusts_folder else "always (tool)"
                keys += ("[$text][bold]t[/bold][/] [$vaf-muted]for this chat[/]   "
                         f"[$text][bold]a[/bold][/] [$vaf-muted]{always}[/]   ")
            keys += "[$text][bold]esc[/bold][/] [$vaf-muted]cancel[/]"
            self._keys.update(keys)
            yield self._keys
            yield self._hint

    @property
    def tool(self) -> str:
        return self._tool

    def take_down(self) -> None:
        """Close without an answer: now, or once nothing stands above this window."""
        self._close(None)

    def action_answer(self, result: str) -> None:
        if self._offer_standing or result not in ("chat", "always"):
            self._answer(result)    # else not offered here: the key does nothing


class VoiceScreen(ModalScreen[str]):
    """The classic listen_overlay, app-mode - fed by REAL capture state.

    The meter renders what the microphone hears: `set_state` receives the
    (phase, energy, threshold) ticks the framework's capture callback emits,
    so the bar is the actual RMS level on the same logarithmic scale the
    painted classic meter used - not an animation pretending to listen.
    Escape cancels the CAPTURE (cooperative, via the app), not just the view:
    an overlay that closed while the microphone kept recording would send a
    message nobody saw being taken.
    """

    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(id="voice-box", classes="modal-box"):
            yield Static("[bold $vaf-muted]● Calibrating …[/]", id="voice-title",
                         classes="modal-title")
            yield Static("", id="voice-bars")
            yield Static("[$vaf-muted]Speak now … (Silence to finish)[/]", id="voice-hint",
                         classes="modal-body")
            yield Static("[$text-disabled]esc[/] [$vaf-muted]cancel[/]", classes="modal-keys")

    def set_state(self, phase: str, energy: float = 0.0, threshold: float = 0.0) -> None:
        import math
        titles = {
            "calibrating": "[bold $vaf-muted]● Calibrating …[/]",
            "recording": "[bold $error]● Recording[/]",
            "speaking": "[bold $error]● SPEAKING[/]",
            "processing": "[bold $vaf-muted]… Processing[/]",
            "timeout": "[$warning]✗ No speech detected[/]",
        }
        try:
            self.query_one("#voice-title", Static).update(
                titles.get(phase, titles["recording"]))
            bar_len = min(int(math.log(float(energy) + 1) * 2), 24)
            colour = "$error" if phase == "speaking" else "$vaf-muted"
            self.query_one("#voice-bars", Static).update(
                f"[{colour}]{'█' * bar_len}[/][$vaf-border]{'░' * (24 - bar_len)}[/]")
        except Exception:
            pass                        # a late tick after dismiss is noise

    def show_heard(self, text: str) -> None:
        self.query_one("#voice-title", Static).update("[bold $success]✓ Heard[/]")
        self.query_one("#voice-hint", Static).update(f'[$text]"{_esc(text)}"[/]')

    def action_cancel(self) -> None:
        self.dismiss("")


class ConfirmScreen(QuestionScreen[bool]):
    """A yes/no question that does not block.

    The classic lane asked with `input()`, which owns the terminal - unusable
    here. Same shape as GateScreen: push it with a callback, answer with a key, once the
    question can have been read (`QuestionScreen`). "no" waits too: one typed ahead would take
    a question away that nobody has seen. `enter_yes` False: Enter answers no, for a question whose
    yes takes something from other people.
    """

    BINDINGS = [
        Binding("y", "answer(True)", "yes"),
        Binding("enter", "answer_enter", "yes", show=False),
        Binding("n", "answer(False)", "no"),
        Binding("escape", "answer(False)", "cancel"),
    ]

    def __init__(self, question: str, *, enter_yes: bool = True) -> None:
        super().__init__()
        self._question = question
        self._enter_yes = enter_yes

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box", classes="modal-box"):
            yield Static("[bold $warning]Confirm[/]", classes="modal-title")
            yield Static(f"[$text]{_esc(self._question)}[/]", classes="modal-body")
            self._keys.update(
                "[$text][bold]y[/bold][/] [$vaf-muted]yes[/]   "
                "[$text][bold]n[/bold] / " + ("" if self._enter_yes else "[bold]enter[/bold] / ")
                + "[bold]esc[/bold][/] [$vaf-muted]no[/]")
            yield self._keys
            yield self._hint

    def action_answer(self, yes: bool) -> None:
        self._answer(bool(yes))

    def action_answer_enter(self) -> None:
        self._answer(self._enter_yes)


ENGINE_UNREADABLE = "could not read the local engine's state; try again"
MODELS_UNREADABLE = "could not read the local models; try again"
NOTHING_SWITCHED = "Nothing was switched."
FOR_EVERYONE = "Applies to everyone who uses this VAF."


def _why_unread(error, unreadable: str) -> str:
    """The sentence for a query of the bridge that failed: the service's own reason, else
    `unreadable`, and the detail in the log."""
    from vaf.cli.tui_app.service_bridge import AttachedUnavailable
    if isinstance(error, AttachedUnavailable):
        return str(error)
    logging.getLogger(__name__).warning("%s", unreadable, exc_info=error)
    return unreadable


def ask_yes(app, question: str, on_yes, no_note: str = NOTHING_SWITCHED, *,
            enter_yes: bool = True, wanted=lambda: True) -> None:
    """Ask before a switch goes on. A "no" says `no_note` as a toast. While another such window is
    open this one waits for its end: two would stand on top of each other. `wanted` is asked
    before the question shows, which may have waited."""
    if not wanted():
        return
    if any(isinstance(screen, ConfirmScreen) for screen in getattr(app, "screen_stack", ())):
        app.set_timer(0.2, lambda: ask_yes(app, question, on_yes, no_note, enter_yes=enter_yes,
                                           wanted=wanted))
        return

    def _answered(yes) -> None:
        if yes:
            on_yes()
        else:
            app.notify(no_note, timeout=4.0)
    app.push_screen(ConfirmScreen(question, enter_yes=enter_yes), _answered)


def new_pick(app):
    """A new pick of the provider, the engine or a local model. Returns whether it is still the
    newest: the local engine's state is read off the UI thread, and an answer for a pick the
    person has replaced meanwhile must do nothing."""
    pick = app.newest_pick = object()
    return lambda: app.newest_pick is pick


def _with_state(app, newest, query, then) -> None:
    """Ask `query` about the local engine off the UI thread, then `then(answer)` while `newest`."""
    def _read(answer, error) -> None:
        if not newest():
            return
        if error is None:
            try:
                then(answer)
                return
            except Exception as exc:    # a state without its parts must not end the app
                error = exc
        app.notify(_why_unread(error, ENGINE_UNREADABLE), severity="warning", timeout=5.0)
    app.notify("reading the local engine's state ...", timeout=2.5)
    app.off_thread(query, _read)


def _cut_off_text(state: dict) -> str:
    """What a switch now does to the replies the service counts, or "". Only a number is known of
    them, null when the service could not count; one of an older version has no such field and is
    switched without a question."""
    running = state.get("running_replies", 0)
    if running is None:
        return ("VAF could not tell whether replies are being written with the local model. "
                "Any that are may be cut off.")
    if type(running) is not int or running < 1:
        return ""
    return (f"{running} replies are being written with the local model. They may be cut off."
            if running > 1 else
            "1 reply is being written with the local model. It may be cut off.")


def _switch_refused(app) -> bool:
    """Whether the bridge would refuse a switch of the local engine or model now, said as a toast:
    Settings covers the chat, and a toast that promises progress would be false."""
    bridge = app._bridge
    if getattr(bridge, "attached", False):
        why, seconds = bridge.command_refusal("model", toast=True), 5.0
    else:
        why = "not while a turn is running" if getattr(bridge, "busy", False) else ""
        seconds = 2.5
    if why:
        app.notify(why, severity="warning", timeout=seconds)
    return bool(why)


def _switch_toast(app, what: str) -> None:
    """The switch was handed over. Attached, the service may still refuse it."""
    if getattr(app._bridge, "attached", False):
        what = "asking the VAF service"
    app.notify(f"{what} - see the chat for progress", timeout=2.5)


def _setup_question(state: dict, model) -> str:
    """What a switch to vLLM with `model` (None: the stored one) has to fetch first, or ""."""
    vllm = state.get("vllm") or {}
    repo = model if model and model != "auto" else (
        vllm.get("auto_model") if model == "auto" else vllm.get("model"))
    gb = {c["repo"]: c["weights_gb"] for c in vllm.get("curated") or []}.get(repo)
    size = f" ({gb:.2f} GB)" if gb else ""
    if vllm.get("needs_install"):
        old = vllm.get("installed_version")
        # An environment of an earlier VAF that cannot start is replaced: say so.
        replaces = (f"vLLM {old} was set up by an earlier VAF and cannot start; it is "
                    "replaced. ") if old else ""
        return (f"{replaces}Install vLLM {vllm.get('pin')}: at least "
                f"{float(vllm.get('download_gb_at_least') or 0):.1f} GB to download, "
                f"more on disk, plus {repo}{size}?")
    if vllm.get("model_downloaded") is False:
        return _download_text(repo, gb)
    return ""


def _download_text(repo, gb) -> str:
    return f"{repo} ({f'{gb:.2f} GB' if gb else 'several GB'}) is not on this machine yet."


def switch_engine(app, engine: str, model=None, gpu_share=None, *, make_local: bool = False,
                  state=None, after=None, newest=None) -> None:
    """Hand an engine switch to the bridge's lane, after one question when vLLM or its model has
    to be downloaded, or replies would be cut off.

    The one copy of this flow: the Engine submenu, its vLLM model and GPU memory rows and
    the model picker's local rows all come here. ``state`` is ``local_engine.state()`` as the
    caller loaded it, for the question; another model's download state is read here, and attached
    to the service everything is, because replies start and end. ``newest`` comes with a state the
    caller read for this very pick. ``gpu_share`` is vLLM's GPU memory share (0 = automatic, None
    keeps it); ``make_local`` also moves an API provider's chat to this machine once the switch is
    done; ``after`` runs once the switch is handed over (the settings screen goes back to its main
    menu)."""
    if newest is None:
        if _switch_refused(app):
            return
        newest = new_pick(app)
        vllm = (state.get("vllm") or {}) if isinstance(state, dict) else {}
        if (getattr(app._bridge, "attached", False) or not vllm
                or model is not None and model != vllm.get("preview")
                and not vllm.get("needs_install")):
            read = app._bridge.engine_state
            _with_state(app, newest, read if model is None else lambda: read(model),
                        lambda answer: switch_engine(app, engine, model, gpu_share,
                                                     make_local=make_local, state=answer,
                                                     after=after, newest=newest))
            return
    install = engine == "vllm" and bool(state["vllm"].get("needs_install"))

    def _go() -> None:
        if not newest() or _switch_refused(app):
            return
        app._bridge.apply_engine(engine, model=model, install=install,
                                 gpu_share=gpu_share, make_local=make_local)
        _switch_toast(app, "switching the local engine")
        if after is not None:
            after()

    setup = _setup_question(state, model) if engine == "vllm" else ""
    if setup and make_local:
        from vaf.core.config import Config
        if str(Config.get("provider", "local") or "local").strip().lower() != "local":
            setup += " The main chat then runs on this machine."
    cut_off = _cut_off_text(state)
    if setup or cut_off:
        fetch = "" if install or not setup else (
            "It is downloaded first." if cut_off else "Download it and switch?")
        end = "Switch anyway?" if cut_off else ""
        question = " ".join(part for part in (setup, fetch, cut_off, end) if part)
        ask_yes(app, question, _go, enter_yes=not cut_off, wanted=newest)
    else:
        _go()


def choose_local_model(app, filename: str, *, after=None) -> None:
    """Run the local model on another GGUF file. Attached to the service, replies that the change
    would cut off are asked about first; with an API provider it cuts off none."""
    from vaf.core.config import Config
    if _switch_refused(app):
        return
    newest = new_pick(app)

    def _go() -> None:
        if not newest() or _switch_refused(app):
            return
        app._bridge.apply_local_model(filename)
        _switch_toast(app, f"switching to {filename}")
        if after is not None:
            after()

    def _asked(state: dict) -> None:
        cut_off = _cut_off_text(state)
        if cut_off:
            ask_yes(app, f"{cut_off} Switch anyway?", _go, enter_yes=False, wanted=newest)
        else:
            _go()
    if (getattr(app._bridge, "attached", False)
            and str(Config.get("provider", "local") or "local") == "local"):
        _with_state(app, newest, app._bridge.engine_state, _asked)
    else:
        _go()


def choose_local_engine(app, engine: str, *, from_settings: bool = False, state=None,
                        after=None, newest=None) -> None:
    """Run the main chat on this machine's ``engine``: the picker's ``local`` rows and the
    Engine submenu's engine rows.

    - a running turn: refused, nothing else;
    - an API provider and ``engine`` is already the engine: only the provider moves, also
      attached to the service, where the bridge says what follows (it may ask first);
    - another engine: the engine switch (with its one question), then the provider;
      refused first under the ``api`` profile and for a vLLM this machine cannot run;
    - provider ``local`` and the same engine: from the picker the provider switch, which
      loads the model when nothing serves; from the Engine submenu the switch itself, the
      re-pick that clears a remembered start failure.

    ``newest`` comes with a ``state`` that was read for this pick.
    """
    from vaf.core import local_engine
    from vaf.core.config import Config

    bridge = app._bridge
    current = local_engine.VLLM if local_engine.is_vllm() else local_engine.LLAMA
    provider = str(Config.get("provider", "local") or "local").strip().lower()
    name = local_engine.label(engine)

    def _provider_only(asked: bool = False) -> None:
        attached = getattr(bridge, "attached", False)
        if not attached and getattr(bridge, "busy", False):
            app.notify("not while a turn is running", severity="warning", timeout=2.5)
            return
        if not attached and engine == local_engine.VLLM and not asked:
            # Attached, the bridge asks this itself.
            from vaf.core.backend import missing_local_model
            sizes = dict(local_engine.CURATED_MODELS)
            latest = new_pick(app)
            _with_state(app, latest, missing_local_model, lambda repo: ask_yes(
                app, _download_text(repo, sizes.get(repo)) + " Download it and switch?",
                lambda: _provider_only(True), wanted=latest) if repo else _provider_only(True))
            return
        bridge.apply_provider_change("local")
        if after is not None or not attached:
            # Attached, the bridge says everything in the chat, which only Settings covers.
            app.notify(f"local · {name} - see the chat for progress", timeout=2.5)
        if after is not None:
            after()

    if engine == current and (provider != "local" or not from_settings):
        new_pick(app)
        _provider_only()
        return
    if engine == current:
        switch_engine(app, engine, state=state, after=after)
        return
    if _switch_refused(app):
        return
    if newest is None and (getattr(bridge, "attached", False) or not isinstance(state, dict)):
        newest = new_pick(app)
        _with_state(app, newest, bridge.engine_state, lambda answer: choose_local_engine(
            app, engine, from_settings=from_settings, state=answer, after=after, newest=newest))
        return
    if state.get("profile") == "api":
        from vaf.core import inference_profile
        app.notify(inference_profile.refusal("a local engine"), severity="warning",
                   timeout=4.0)
        return
    support = state.get("support") or {}
    if engine == local_engine.VLLM and support.get("level") != "supported":
        app.notify(str(support.get("reason") or "vLLM does not run on this machine"),
                   severity="warning", timeout=4.0)
        return
    switch_engine(app, engine, state=state, make_local=True, after=after, newest=newest)


class ToolsScreen(ModalScreen[None]):
    """Every loaded tool with its description and audience.

    An overlay rather than a transcript dump: 25+ rows is a reference list, not
    a conversation event. The hidden/coder policy comes from the shared
    catalog, never a second copy.
    """

    BINDINGS = [Binding("escape", "close_tools", "close")]

    def __init__(self, rows) -> None:
        super().__init__()
        self._rows = list(rows)

    def compose(self) -> ComposeResult:
        with Vertical(id="tools-box", classes="modal-box"):
            yield Static(f"[bold $text]Tools[/] [$vaf-muted]({len(self._rows)})[/]",
                         classes="modal-title")
            yield ListView(id="tools-list")
            yield Static("[$text-disabled]esc closes[/]", classes="modal-keys")

    def on_mount(self) -> None:
        lv = self.query_one("#tools-list", ListView)
        if not self._rows:
            lv.append(ListItem(Static("[$text-disabled]no tools loaded[/]")))
        # One heading per bundle. The box is 30 rows tall and has no search, so
        # without headings the reader has to know the alphabet to find the four
        # Telegram tools among a hundred and twenty.
        from vaf.cli.tool_catalog import group_tools
        from vaf.core.tool_contract import category_label
        current = None
        for row in self._rows:
            category = getattr(row, "category", "general")
            if category != current:
                current = category
                lv.append(ListItem(Static(
                    f"[bold $text]{_esc(category_label(category))}[/]")))
            audience = (f"  [$vaf-muted]{_esc(row.audience)}[/]"
                        if row.audience else "")
            lv.append(ListItem(Static(
                f"  [$text]{_esc(row.name):<24}[/] "
                f"[$vaf-muted]{_esc(row.description)}[/]{audience}")))
        lv.focus()

    def action_close_tools(self) -> None:
        self.dismiss(None)


class ContextNote(Static):
    """The classic `/context` panel, inline in the transcript.

    Built from the dict `agent.get_context_status()` returns, or from what the running
    service sent of the same figures. A figure the dict does not have is left out: a service
    started before it sent them all. The count of archive files is not shown: they are every
    chat's.
    """

    _COUNTS = (("messages", "messages"), ("files touched", "files_touched"),
               ("errors", "errors"))

    def __init__(self, status: dict) -> None:
        pct = float(status.get("usage_percent") or 0.0) * 100
        tokens = int(status.get("tokens") or 0)
        total = int(status.get("max_tokens") or 0)
        lines = [
            f"[$vaf-muted]context[/]  [bold $text]{tokens:,}/{total:,}[/] "
            f"[$vaf-muted]tokens ({pct:.0f}%)[/]",
            "   ".join(f"[$vaf-muted]{name}[/] {int(status[key] or 0)}"
                       for name, key in self._COUNTS if key in status),
        ]
        goal = status.get("intent_goal")
        if goal:
            lines.append(f"[$vaf-muted]goal[/] [$text]{_esc(goal)}[/]")
        super().__init__("\n".join(lines))
        self.add_class("context-note")


# The settings the agents of the VAF service keep a copy of. A terminal attached to it has the
# service write them, so they apply at once; every other row the service reads at each use.
SERVICE_HELD_KEYS = ("persist_server", "n_ctx", "speech_language")


class SettingsScreen(ModalScreen[None]):
    """The `vaf settings` main menu as ONE arrow-driven stacked menu."""

    BINDINGS = [
        Binding("escape", "go_back", "back/close"),
        Binding("space", "activate_row", "toggle", show=False),
    ]

    # Boolean rows that are safe to flip live: one Config.set, no agent rebuild -
    # exactly what the inquirer menu does for them (cli/cmd/settings.py main_menu).
    TOGGLES = {
        "web_ui_enabled": ("Web UI Dashboard", "restart VAF to apply"),
        "ux_auto_open_links": ("Auto-Open Links", ""),
        "ux_auto_open_outputs": ("Auto-Open Outputs", ""),
        "sub_agents_in_separate_terminals": ("Separate Terminals", ""),
        "subagent_timeout_enabled": ("Sub-Agent Timeout", ""),
        "speech_tts_enabled": ("Speech Output (TTS)", ""),
        "speech_stt_enabled": ("Speech-to-Text (STT)", ""),
        "ux_voice_review": ("Voice: review before send",
                            "off = transcript sends immediately"),
        "persist_server": ("Server Persistence", ""),
        "auto_start_local_server": ("Auto-Start Local Server", ""),
    }

    TITLES = {"main": "Settings", "voice": "Settings › Voice", "engine": "Settings › Engine",
              "gpu_share": "Settings › Engine › GPU memory",
              "local_model": "Settings › Active Model",
              "theme": "Settings › Theme", "stt_lang": "Settings › Input Language",
              "subagent_provider": "Settings › Sub-Agent Provider",
              "mic": "Settings › Microphone"}

    # Rows that write ONE config key and are read live at their consumption
    # site: no backend call, no agent rebuild. They were "use vaf settings"
    # rows purely because the flows had not been ported, not because they
    # needed anything the app cannot do.
    #   key -> (label, [(display, value), ...])
    CHOICES = {
        "speech_tts_engine": ("TTS Engine", [
            ("Piper (local)", "piper"),
            ("System (macOS only)", "system"),
            ("Docker (HTTP)", "docker"),
        ]),
        # `speech_language` is not in DEFAULTS; the runtime falls back to
        # "en-US" (vaf/core/speech.py), so the row shows that when unset
        # rather than inventing a value or displaying None.
        "speech_language": ("Input Language", [
            ("English (US)", "en-US"), ("German (DE)", "de-DE"),
            ("Turkish (TR)", "tr-TR"), ("French (FR)", "fr-FR"),
            ("Spanish (ES)", "es-ES"), ("Chinese (CN)", "zh-CN"),
            ("Russian (RU)", "ru-RU"), ("Italian (IT)", "it-IT"),
        ]),
        "subagent_timeout_minutes": ("Timeout duration", [
            ("30 minutes", 30), ("60 minutes", 60), ("120 minutes", 120),
            ("240 minutes", 240), ("no limit", 0),
        ]),
        "ux_auto_open_max_tabs": ("Max auto-opened tabs", [
            ("1", 1), ("4", 4), ("8", 8), ("12", 12), ("20", 20),
        ]),
        # n_ctx is a llama-server LAUNCH argument and a build-time snapshot at
        # its dominant consumers - the write lands, the note below says when.
        "n_ctx": ("Context Limit", [
            ("32768 (minimum / balanced)", 32768),
            ("65536 (large)", 65536),
            ("131072 (max)", 131072),
        ]),
    }

    # Choice keys that also take a free value; (minimum, maximum, hint) with
    # None for an unbounded side. The submenu grows a "Custom..." row.
    NUMBERS = {
        "n_ctx": (32768, None, "tokens"),
        "subagent_timeout_minutes": (0, 480, "minutes, 0 turns the timeout off"),
        "ux_auto_open_max_tabs": (1, 20, "tabs"),
    }

    # Appended to the write notify when the value does NOT reach the running
    # process - honesty about WHEN a stored choice applies.
    PICK_NOTES = {"n_ctx": "applies at the next start"}

    @classmethod
    def saved_toast(cls, key, value, note: str = "") -> str:
        """What the toast says once a value is stored, under the row's own name."""
        shown = ("on" if value else "off") if key in cls.TOGGLES else value
        return f"{cls.row_name(key)}: {shown}" + (f" ({note})" if note else "")

    @classmethod
    def row_name(cls, key) -> str:
        return (cls.TOGGLES.get(key) or cls.CHOICES[key])[0]

    def __init__(self) -> None:
        super().__init__()
        self._stack = ["main"]
        self._rows: list = []
        self._row_statics: list = []
        # Microphone submenu cache: None = not loaded, list = devices,
        # str = the honest reason there are none. Filled ONCE on entering the
        # submenu; _menu_rows must never enumerate itself (see _load_mics).
        self._mic_devices = None
        # Automations submenu cache, same contract: loaded on entry (disk
        # reads), invalidated on back and after every toggle.
        self._automations = None
        # The engine and vLLM model submenus' state (local_engine.state: nvidia-smi, the
        # Hugging Face cache, the server's /health) and the GGUF files, asked for on entry, off
        # the UI thread: a str until the answer is there (`_load`), then the dict or the list.
        self._engine_state = None
        self._local_models = None
        # The query each of the two waits for. An answer nobody waits for any more is dropped: the
        # submenu was left, as it is on every way out of Settings.
        self._waits: dict = {}

    # menu definitions ---------------------------------------------------------------
    def _cfg(self, key, default=None):
        from vaf.core.config import Config
        return Config.get(key, default)

    # Keys the runtime reads as `primary or legacy` - the row must ask the same
    # question the runtime does, or it can show "off" while the feature is on.
    _LEGACY_ALIASES = {"speech_stt_enabled": "stt_enabled"}

    # Keys the running agent holds as a snapshot rather than reading live: a
    # Config.set alone would not reach the object that acts on them.
    _AGENT_SNAPSHOT_KEYS = ("persist_server",)

    def _toggle_state(self, key) -> bool:
        if bool(self._cfg(key, False)):
            return True
        legacy = self._LEGACY_ALIASES.get(key)
        return bool(self._cfg(legacy, False)) if legacy else False

    def _sync_live_agent(self, key, value) -> None:
        if key not in self._AGENT_SNAPSHOT_KEYS:
            return
        try:
            self.app._bridge.agent.config[key] = value
        except Exception:
            pass

    def _service_writes(self, key, value) -> bool:
        """Attached, a key the service's agents hold as a copy is the service's to write
        (SERVICE_HELD_KEYS); the row and the toast follow its answer (`VafApp.setting_saved`)."""
        if key not in SERVICE_HELD_KEYS or not getattr(self.app._bridge, "attached", False):
            return False
        self.app._bridge.save_service_setting(key, value)
        return True

    def _menu_rows(self, menu: str) -> list:
        if menu == "main":
            provider = str(self._cfg("provider", "local"))
            api_model = str(self._cfg(f"api_model_{provider}", "not set"))
            shown = provider.upper()
            if provider == "local":
                from vaf.core import local_engine
                shown += " · " + local_engine.label()
            rows = [
                ("provider", None,
                 f"AI Provider: [$text]{_esc(shown)}[/]"),
            ]
            if provider != "local":
                rows.append(("api_model", provider,
                             f"API Model: [$text]{_esc(api_model)}[/]"))
            from vaf.core import local_engine
            vllm = local_engine.is_vllm()
            rows += [
                ("sep", None, ""),
                ("choice", "n_ctx", ""),
                ("submenu", "engine", f"Engine: {local_engine.label()}"),
                ("submenu", "local_model", "Select Active Model"),
            ]
            if not vllm:
                # A GGUF search and download is llama.cpp's; vLLM's model is a repo id.
                rows.append(("later", "search_models", "Search & Download New Models"))
            rows += [
                ("toggle", "auto_start_local_server", ""),
                ("sep", None, ""),
                ("toggle", "web_ui_enabled", ""),
                ("submenu", "theme", "Theme"),
                ("toggle", "ux_auto_open_links", ""),
                ("toggle", "ux_auto_open_outputs", ""),
                ("toggle", "sub_agents_in_separate_terminals", ""),
                ("toggle", "subagent_timeout_enabled", ""),
                ("choice", "subagent_timeout_minutes", ""),
                ("choice", "ux_auto_open_max_tabs", ""),
                ("submenu", "subagent_provider", "Sub-Agent Provider"),
                ("submenu", "voice", "TTS / STT Settings"),
                ("submenu", "automations", "Automations"),
                ("sep", None, ""),
                ("tools", None, "Show All Tools"),
                ("toggle", "persist_server", ""),
                ("about", None, "About VAF"),
                ("back", None, "Exit Settings"),
            ]
            return rows
        if menu == "voice":
            return [
                ("toggle", "speech_tts_enabled", ""),
                ("choice", "speech_tts_engine", ""),
                ("toggle", "speech_stt_enabled", ""),
                ("toggle", "ux_voice_review", ""),
                ("submenu", "mic", "Select Microphone"),
                ("submenu", "stt_lang", "Select Input Language"),
                ("back", None, "Back"),
            ]
        if menu.startswith("choice:"):
            return self._choice_rows(menu.split(":", 1)[1])
        if menu == "engine":
            return self._from_state(self._engine_rows)
        if menu == "gpu_share":
            return self._from_state(self._gpu_share_rows)
        if menu == "local_model" and self._engine_is_vllm():
            return self._from_state(self._vllm_model_rows)
        if menu == "local_model":
            files, current_name = self._local_models, self._active_gguf()
            if isinstance(files, str):
                return [("note", None, files), ("back", None, "Back")]
            if not files:
                return [("note", None, "no models in the models/ directory"),
                        ("back", None, "Back")]
            rows = []
            for f in files:
                active = f == current_name or (current_name and current_name in f)
                marker = "▍" if active else " "
                rows.append(("local_model", f,
                             f"[$primary]{marker}[/][$text]{_esc(f)}[/]"))
            return self._for_everyone(rows + [("back", None, "Back")])
        if menu == "automations":
            state = self._automations
            rows = []
            if isinstance(state, str):
                rows.append(("note", None, state))
            elif not state:
                rows.append(("note", None,
                             "no automations yet - ask the agent, or: vaf automation create"))
            else:
                for tid, name, enabled, schedule, nxt in state:
                    mark = "[$primary]●[/]" if enabled else "[dim]○[/]"
                    rows.append(("automation", tid,
                                 f"{mark} [$text]{_esc(name)}[/] "
                                 f"[dim]{_esc(schedule)} · next {_esc(nxt)}[/dim]"))
            rows.append(("automation_folder", None, "Open Automations Folder"))
            return rows + [("back", None, "Back")]
        if menu == "mic":
            current = self._cfg("speech_mic_index", None)
            state = self._mic_devices
            rows = []
            if isinstance(state, str):
                rows.append(("note", None, state))
            elif not state:
                rows.append(("note", None, "no microphones detected"))
            else:
                for idx, text in state:
                    marker = "▍" if current == idx else " "
                    rows.append(("mic", idx,
                                 f"[$primary]{marker}[/][$text]{_esc(text)}[/]"))
            return rows + [("back", None, "Back")]
        if menu == "stt_lang":
            return self._choice_rows("speech_language")
        if menu == "subagent_provider":
            return self._subagent_provider_rows()
        if menu == "theme":
            from vaf.cli.themes import ThemeManager
            rows = []
            for i, key in enumerate(THEME_ORDER):
                c = THEMES[key]
                marker = "▍" if key == ThemeManager.current() else " "
                rows.append(("theme", i,
                             f"[$primary]{marker}[/][$text]{key:<12}[/] "
                             f"[{c['primary']}]●[/][{c['secondary']}]●[/][{c['accent']}]●[/]"))
            return rows + [("back", None, "Back")]
        return [("back", None, "Back")]

    # What the runtime uses when a key was never written. Only for keys that
    # are absent from Config.DEFAULTS but have a hardcoded fallback in the
    # consuming module - showing None there would be a lie.
    _RUNTIME_FALLBACKS = {"speech_language": "en-US"}

    def _choice_rows(self, key: str) -> list:
        label, options = self.CHOICES[key]
        current = self._cfg(key, self._RUNTIME_FALLBACKS.get(key))
        # The timeout's "no limit" is not a minutes value, it is the ENABLED
        # key switched off (see _write_choice) - so the marker follows the
        # switch, not the stored minutes, or it would name a limit that is
        # not in force.
        timeout_off = (key == "subagent_timeout_minutes"
                       and not self._toggle_state("subagent_timeout_enabled"))
        rows = []
        for display, value in options:
            if key == "subagent_timeout_minutes":
                marked = ((value == 0 and timeout_off)
                          or (value != 0 and not timeout_off and value == current))
            else:
                marked = value == current
            rows.append(("pick", (key, value),
                         f"[$primary]{'▍' if marked else ' '}[/]"
                         f"[$text]{_esc(display)}[/]"))
        if key in self.NUMBERS:
            rows.append(("number", key, "Custom..."))
        return rows + [("back", None, "Back")]

    # The web cards' English lines (en.json localEngine llamaFor + llamaLine, vllmFor +
    # vllmLine; tests/test_tui_local_engine.py keeps them equal).
    ENGINE_LINES = {
        "llama": (ENGINE_LABELS["llama"],
                  "For everyday tasks on personal PCs, laptops and edge devices. "
                  "Runs GGUF models on almost any GPU or on the CPU alone, takes "
                  "only the memory it needs and starts in seconds"),
        "vllm": (ENGINE_LABELS["vllm"],
                 "For servers and high-end PCs that answer many requests at once. Runs "
                 "Hugging Face models on a supported NVIDIA or AMD GPU, reserves its "
                 "share of GPU memory up front and starts in one to two minutes"),
    }

    def _engine_is_vllm(self) -> bool:
        state = getattr(self, "_engine_state", None)
        if isinstance(state, dict):
            return state.get("engine") == "vllm"
        from vaf.core import local_engine
        return local_engine.is_vllm()

    def _active_gguf(self) -> str:
        """The file name of the `model` setting, which may hold a bare name, a `repo/file.gguf`
        ref, a path of either system or a name without the extension."""
        name = str(self._cfg("model", "") or "").replace("\\", "/").split("/")[-1]
        return name if not name or name.endswith(".gguf") else name + ".gguf"

    def _load_engine_state(self) -> None:
        self._load("_engine_state", "loading the local engine's state ...",
                   self.app._bridge.engine_state, ENGINE_UNREADABLE)

    def _load_local_models(self) -> None:
        self._load("_local_models", "loading the local models ...",
                   self.app._bridge.list_local_models, MODELS_UNREADABLE)

    def _load(self, name: str, loading: str, query, unreadable: str) -> None:
        """Ask the bridge off the UI thread. The attribute `name` holds `loading` until the
        answer, or why there is none, is there; an open submenu then shows it."""
        asked = self._waits[name] = object()
        setattr(self, name, loading)

        def _read(answer, error) -> None:
            if self._waits.get(name) is not asked:
                return
            del self._waits[name]
            setattr(self, name, answer if error is None else _why_unread(error, unreadable))
            if self._stack[-1] in ("engine", "local_model"):
                self._rebuild()
        self.app.off_thread(query, _read)

    def _forget_loaded(self) -> None:
        """The next entry of a submenu asks again; an answer still on its way is dropped."""
        self._waits.clear()
        self._engine_state = self._local_models = None

    def _for_everyone(self, rows: list) -> list:
        """Attached, a row above the picks says that they are not this terminal's own setting."""
        if getattr(self.app._bridge, "attached", False) and any(
                row[0] in ("engine_pick", "gpu_share", "vllm_model", "local_model")
                for row in rows):
            return [("note", None, FOR_EVERYONE), *rows]
        return rows

    def _from_state(self, build) -> list:
        """The rows `build` makes of the engine's state. Attached, that state is another
        program's, perhaps of another version: one that is damaged is said and never ends the
        app."""
        try:
            return self._for_everyone(build())
        except Exception as exc:
            return [("note", None, _why_unread(exc, ENGINE_UNREADABLE)), ("back", None, "Back")]

    def _engine_line(self, engine: str, active: bool, *, serving: bool = True) -> str:
        """The engine's name (with "in use" on the active one, "selected" while the main chat
        runs on an API provider and nothing uses it) and its description below it, wrapped
        with a hanging indent, so a wrapped line never starts under the marker."""
        import textwrap
        name, line = self.ENGINE_LINES[engine]
        marker = "▍" if active else " "
        in_use = ("" if not active else "  [$success]in use[/]" if serving
                  else "  [$vaf-muted]selected[/]")
        wrapped = textwrap.fill(line, width=50, initial_indent="   ", subsequent_indent="   ")
        return (f"[$primary]{marker}[/][$text]{name}[/]{in_use}\n"
                f"[$vaf-muted]{_esc(wrapped)}[/]")

    def _engine_rows(self) -> list:
        """The two engines with their lines, the active one marked, and this machine's
        verdict. vLLM is a note (not selectable) where it cannot run, with the reason; under
        the api profile neither engine runs, and both are notes with the profile's
        sentence."""
        state = self._engine_state
        if not isinstance(state, dict):
            return [("note", None, str(state or "engine state unavailable")),
                    ("back", None, "Back")]
        engine = state.get("engine")
        support = state.get("support") or {}
        if state.get("profile") == "api":
            from vaf.core import inference_profile
            return [("note", None, "  ".join(self.ENGINE_LINES["llama"])),
                    ("note", None, "  ".join(self.ENGINE_LINES["vllm"])),
                    ("note", None, inference_profile.refusal("a local engine")),
                    ("back", None, "Back")]
        rows = []
        provider = str(self._cfg("provider", "local") or "local")
        if provider != "local":
            from vaf.core.provider_registry import provider_label
            rows.append(("note", None, f"The main chat runs on {provider_label(provider)}. "
                                       "Picking an engine moves it to this machine."))
        serving = provider == "local"
        rows.append(("engine_pick", "llama",
                     self._engine_line("llama", engine == "llama", serving=serving)))
        if support.get("level") == "supported":
            rows.append(("engine_pick", "vllm",
                         self._engine_line("vllm", engine == "vllm", serving=serving)))
            rows.append(("note", None, str(support.get("reason") or "")))
            memory = (state.get("vllm") or {}).get("memory")
            if engine == "vllm" and isinstance(memory, dict) and memory.get("total_mb"):
                # vLLM's share of the GPU; llama.cpp reserves none (it takes what it needs).
                configured = float(memory.get("configured") or 0)
                shown = f"{round(configured * 100)}%" if configured else "Automatic"
                rows.append(("submenu", "gpu_share", f"GPU memory: {shown}"))
        else:
            import textwrap
            word = "not yet" if support.get("level") == "later" else "not available"
            body = "\n".join(textwrap.fill(text, width=50, initial_indent="   ",
                                            subsequent_indent="   ")
                             for text in (self.ENGINE_LINES["vllm"][1],
                                          str(support.get("reason") or "")) if text)
            # Laid out like the selectable rows: the name, then the indented lines below it.
            rows.append(("note", None, f" {ENGINE_LABELS['vllm']}  {word}\n{body}"))
        return rows + [("sep", None, ""), ("back", None, "Back")]

    # The shares the GPU memory list offers, besides Automatic and a stored value off the grid.
    GPU_SHARE_GRID = tuple(p / 100 for p in range(30, 96, 5))

    def _gpu_share_rows(self) -> list:
        """vLLM's GPU memory share: Automatic, 30% to 95% in steps of 5 and a stored value off
        that grid, each with its size and whether the model fits there (``memory.steps`` of
        ``local_engine.state``, the one fit implementation). A pick is a switch."""
        state = self._engine_state
        memory = ((state.get("vllm") or {}).get("memory") if isinstance(state, dict) else None)
        if not isinstance(memory, dict) or not memory.get("total_mb"):
            return [("note", None, "GPU memory unavailable"), ("back", None, "Back")]
        total = memory["total_mb"]
        configured = round(float(memory.get("configured") or 0), 2)
        steps = {round(s["share"], 2): s for s in memory.get("steps") or []}

        from vaf.cli.cmd.engine import gb_of_mib

        def gb(mib) -> str:
            return f"{gb_of_mib(mib)} GB"

        def row(value: float, text: str) -> tuple:
            marker = "▍" if abs(value - configured) < 1e-9 else " "
            return ("gpu_share", value, f"[$primary]{marker}[/][$text]{_esc(text)}[/]")

        auto = memory.get("auto_share")
        reserve = memory.get("reserve_mb") or 0
        auto_text = ("Automatic (measured at the next start)" if auto is None
                     else f"Automatic ({round(auto * 100)}% now, "
                          f"{gb(int(auto * total))} of {gb(total)})")
        if reserve:
            auto_text += f", {gb(reserve)} of the card kept outside it for the screen"
        rows = [("note", None, "vLLM restarts to apply it (one to two minutes)."),
                row(0.0, auto_text)]
        values = list(self.GPU_SHARE_GRID)
        if configured and all(abs(configured - v) > 1e-9 for v in values):
            values = sorted(values + [configured])
        for value in values:
            step = steps.get(round(value, 2))
            fits = ("" if step is None else
                    f"  fits, context {step['max_model_len']}" if step["ok"] else "  too small")
            rows.append(row(value, f"{round(value * 100)}%  {gb(int(value * total))}{fits}"))
        return rows + [("back", None, "Back")]

    def _vllm_model_rows(self) -> list:
        """The vLLM model: Automatic (the GPU's default), the curated repos with their
        weights, a stored repo of its own, and a free entry. No GGUF: llama.cpp's files mean
        nothing to vLLM."""
        state = self._engine_state
        if not isinstance(state, dict):
            return [("note", None, str(state or "engine state unavailable")),
                    ("back", None, "Back")]
        vllm = state.get("vllm") or {}
        setting = str(vllm.get("model_setting") or "auto")
        curated = {c["repo"]: c["weights_gb"] for c in vllm.get("curated") or []}
        auto_model = str(vllm.get("auto_model") or "")
        auto_gb = curated.get(auto_model)
        auto_text = f"Automatic for this GPU: {auto_model}" + (f" ({auto_gb:.2f} GB)" if auto_gb else "")

        def row(value: str, text: str) -> tuple:
            marker = "▍" if (setting.lower() == value.lower()) else " "
            return ("vllm_model", value, f"[$primary]{marker}[/][$text]{_esc(text)}[/]")
        rows = [row("auto", auto_text)]
        for repo, gb in curated.items():
            rows.append(row(repo, f"{repo} ({gb:.2f} GB)"))
        if setting.lower() != "auto" and setting not in curated:
            rows.append(row(setting, setting))
        # The leading space lines it up with the rows above, which carry their marker column.
        rows.append(("vllm_model_other", None, " Other Hugging Face model\u2026"))
        return rows + [("back", None, "Back")]

    def _after_engine_switch(self) -> None:
        """Back to the main menu once a switch is handed to the lane; its label follows. Settings
        may be closed by then, or show another menu: the state takes a moment."""
        if not self.is_attached:
            return
        if self._stack[-1] in ("engine", "gpu_share", "local_model"):
            self._forget_loaded()
            self._stack = ["main"]
            self._rebuild()
        else:
            self._refresh_labels()
        self.app.post_message(SettingsChanged())

    def _after_model_pick(self) -> None:
        """The list stays open; its marker follows once the file is stored."""
        if not self.is_attached:
            return
        self._refresh_labels()
        self.app.post_message(SettingsChanged())

    def _switch_engine(self, engine: str, model=None, gpu_share=None) -> None:
        """The vLLM model and GPU memory picks: the engine stays where the chat is."""
        switch_engine(self.app, engine, model=model, gpu_share=gpu_share,
                      state=self._engine_state, after=self._after_engine_switch)

    def _subagent_provider_rows(self) -> list:
        """The sub-agent provider menu, marked by what sub-agents ACTUALLY run on.

        The marker follows `subagent_provider_override()`, not the stored name.
        Those two disagree whenever the gate key is off, and this row used to
        read the name: it marked a provider no sub-agent was running on, on a
        screen whose only job is to say which one is in force.

        Its own row kind, not the generic `pick`: the choice is a PAIR of config
        keys and writing the name alone is inert (see `set_subagent_provider`).
        A generic writer here is exactly how that happened.
        """
        from vaf.core.config import Config, subagent_provider_override
        current = subagent_provider_override() or "inherit"
        rows = [("subagent_provider", "inherit",
                 f"[$primary]{'▍' if current == 'inherit' else ' '}[/]"
                 f"[$text]Inherit from main agent[/]"),
                ("sep", None, "")]
        for name in ["local"] + sorted(getattr(Config, "PROVIDER_MODELS", {}) or {}):
            marker = "▍" if name == current else " "
            rows.append(("subagent_provider", name,
                         f"[$primary]{marker}[/][$text]{_esc(name)}[/]"))
        return rows + [("back", None, "Back")]

    # rendering ----------------------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Vertical(id="settings-box", classes="modal-box"):
            yield Static("", id="settings-title", classes="modal-title")
            yield ListView(id="settings-list")
            yield Static("[$text-disabled]↑↓ select · enter/space toggles · esc back[/]",
                         classes="modal-keys")

    def on_mount(self) -> None:
        self._rebuild()

    def _row_markup(self, kind: str, arg, label: str) -> str:
        if kind == "sep":
            return "[$vaf-border]─────────────────[/]"
        if kind == "toggle":
            name, note = self.TOGGLES[arg]
            on_now = self._toggle_state(arg)
            state = "[$success]on[/]" if on_now else "[$text-disabled]off[/]"
            hint = f"  [$text-disabled]({note})[/]" if note else ""
            return f"[$vaf-muted]{name:<24}[/] {state}{hint}"
        if kind == "submenu":
            return f"[$vaf-muted]{label}[/]  [$text-disabled]›[/]"
        if kind == "back":
            return f"[$text-disabled]‹ {label}[/]"
        if kind == "later":
            return f"[$vaf-muted]{label}[/]  [$text-disabled](vaf settings)[/]"
        if kind == "note":
            return f"[$text-disabled]{_esc(label)}[/]"
        if kind == "choice":
            name, options = self.CHOICES[arg]
            current = self._cfg(arg, self._RUNTIME_FALLBACKS.get(arg))
            shown = next((d for d, v in options if v == current), str(current))
            if (arg == "subagent_timeout_minutes"
                    and not self._toggle_state("subagent_timeout_enabled")):
                # The stored minutes are dormant while the switch is off -
                # showing them would name a limit that is not in force.
                shown = "no limit"
            return f"[$vaf-muted]{name:<24}[/] [$text]{_esc(shown)}[/]"
        if kind in ("provider", "api_model"):
            return f"[$vaf-muted]{label}[/]  [$text-disabled]›[/]"
        return f"[$text]{label}[/]"

    def _rebuild(self) -> None:
        menu = self._stack[-1]
        self._rows = self._menu_rows(menu)
        title = self.TITLES.get(menu)
        if title is None and menu.startswith("choice:"):
            title = f"Settings › {self.CHOICES[menu.split(':', 1)[1]][0]}"
        self.query_one("#settings-title", Static).update(
            f"[bold $text]{title or 'Settings'}[/]")
        lv = self.query_one("#settings-list", ListView)
        lv.clear()
        self._row_statics = []
        for kind, arg, label in self._rows:
            static = Static(self._row_markup(kind, arg, label))
            self._row_statics.append(static)
            lv.append(ListItem(static))
        lv.focus()
        lv.index = first_selectable(self._rows)

    def _refresh_labels(self) -> None:
        rows = self._menu_rows(self._stack[-1])
        if len(rows) != len(self._row_statics):
            # The menu changed shape under the open list (an engine switch finished and the
            # GGUF search row came or went): relabelling in place would shift every row after
            # it, and a pick would run the action of the row below the highlighted one.
            self._rebuild()
            return
        self._rows = rows
        for static, (kind, arg, label) in zip(self._row_statics, self._rows):
            static.update(self._row_markup(kind, arg, label))

    # activation ---------------------------------------------------------------------
    def _activate(self, idx: int) -> None:
        if not (0 <= idx < len(self._rows)):
            return
        kind, arg, label = self._rows[idx]
        if kind == "sep":
            return
        if kind == "back":
            self.action_go_back()
            return
        if kind == "toggle":
            from vaf.core.config import Config
            new_val = not self._toggle_state(arg)
            if self._service_writes(arg, new_val):
                return
            Config.set(arg, new_val)
            self._sync_live_agent(arg, new_val)
            self.app.notify(self.saved_toast(arg, new_val), timeout=1.5)
            self._refresh_labels()
            self.app.post_message(SettingsChanged())
            return
        if kind == "submenu":
            if arg == "mic":
                self._load_mics()
            elif arg == "automations":
                self._load_automations()
            elif arg == "engine":
                self._load_engine_state()
            elif arg == "local_model":
                from vaf.core import local_engine
                if local_engine.is_vllm():
                    self._load_engine_state()
                else:
                    self._load_local_models()
            self._stack.append(arg)
            self._rebuild()
            return
        if kind == "tools":
            # On TOP of this modal, like About - the settings stack survives.
            self.app.action_tools()
            return
        if kind == "automation":
            # The classic menu's primary action: one activation flips enabled.
            try:
                from vaf.core.automation import AutomationManager
                mgr = AutomationManager()
                task = mgr.get(arg)
                if task is None:
                    self.app.notify("automation not found - list refreshed",
                                    severity="warning", timeout=2.5)
                else:
                    mgr.update(task.id, enabled=not task.enabled)
                    self.app.notify(
                        f"{task.name}: {'disabled' if task.enabled else 'enabled'}",
                        timeout=1.5)
            except Exception as exc:
                self.app.notify(f"automation toggle failed: {exc}",
                                severity="warning", timeout=3.0)
                return
            self._load_automations()
            self._rebuild()
            return
        if kind == "automation_folder":
            try:
                from vaf.core.automation import AutomationManager
                from vaf.core.platform import Platform
                folder = str(AutomationManager().storage_dir)
                # Its opener is silenced: a chatty one must not write into the alternate screen.
                if not Platform.open_path(folder):
                    raise OSError("no file manager found")
                self.app.notify(f"opened: {folder}", timeout=2.0)
            except Exception as exc:
                self.app.notify(f"could not open the folder: {exc}",
                                severity="warning", timeout=3.0)
            return
        if kind == "theme":
            key = THEME_ORDER[arg]
            persist_theme(key)
            # The app's key, not only Textual's: get_css_variables() resolves the
            # vaf-* variables from it, and the `t` cycle counts from it.
            self.app._theme_key = key
            self.app.theme = f"vaf-{key}"
            self.app.notify(f"theme: {key}", timeout=1.5)
            self._refresh_labels()
            return
        if kind == "choice":
            self._stack.append(f"choice:{arg}")
            self._rebuild()
            return
        if kind == "pick":
            self._write_choice(*arg)
            return
        if kind == "number":
            minimum, maximum, hint = self.NUMBERS[arg]
            current = self._cfg(arg, self._RUNTIME_FALLBACKS.get(arg))
            name = self.CHOICES[arg][0]

            def _entered(value) -> None:
                if value is None:          # cancelled: change nothing at all
                    return
                self._write_choice(arg, value)

            # Pushed ON TOP of this modal, so the settings stack survives the entry.
            self.app.push_screen(
                NumberScreen(name, current, minimum=minimum, maximum=maximum,
                             hint=hint), _entered)
            return
        if kind == "engine_pick":
            choose_local_engine(self.app, str(arg), from_settings=True,
                                state=self._engine_state, after=self._after_engine_switch)
            return
        if kind == "vllm_model":
            self._switch_engine("vllm", model=str(arg))
            return
        if kind == "gpu_share":
            self._switch_engine("vllm", gpu_share=float(arg))
            return
        if kind == "vllm_model_other":
            def _typed(value) -> None:
                if not value:
                    return
                from vaf.core import local_engine
                if not local_engine.valid_repo_id(value):
                    self.app.notify(f"{value} is no Hugging Face repo id (owner/name)",
                                    severity="warning", timeout=3.0)
                    return
                self._switch_engine("vllm", model=value)
            self.app.push_screen(RenameScreen(title="Hugging Face model",
                                              placeholder="owner/name"), _typed)
            return
        if kind == "local_model":
            # The swap itself runs on the bridge's lane (the new weights have
            # to load, which blocks for a while) - the row only hands the file
            # over and points at the transcript, where the progress notes land.
            choose_local_model(self.app, str(arg), after=self._after_model_pick)
            return
        if kind == "mic":
            try:
                from vaf.core.speech import get_speech_manager
                with self._quiet_fd2():
                    # Persists speech_mic_index AND re-inits the live mic.
                    get_speech_manager().set_microphone(int(arg))
            except Exception as exc:
                self.app.notify(f"microphone change failed: {exc}",
                                severity="warning", timeout=3.0)
                return
            self.app.notify(f"microphone: {arg}", timeout=1.5)
            self._refresh_labels()
            self.app.post_message(SettingsChanged())
            return
        if kind == "subagent_provider":
            from vaf.core.api_keys import ApiKeyUnavailable
            from vaf.core.config import Config, set_subagent_provider
            try:
                keyless = arg not in ("inherit", "local") and not Config.get_api_key(arg)
            except ApiKeyUnavailable as exc:
                self.app.notify(str(exc), severity="warning", timeout=8.0)
                return
            if keyless:
                # What `vaf settings` does: refuse rather than store a provider
                # nothing can reach. Every sub-agent would spawn onto a backend
                # that cannot build, one process away from any error message.
                self.app.notify(f"no API key for {arg} - set one first",
                                severity="warning", timeout=3.0)
                return
            set_subagent_provider(arg)
            self.app.notify(f"sub-agents: {arg}", timeout=1.5)
            self._stack.pop()
            self._rebuild()
            self.app.post_message(SettingsChanged())
            return
        if kind == "about":
            self.app.push_screen(AboutScreen())
            return
        if kind in ("provider", "api_model"):
            # Scheduled on the app, never pushed from here: Textual binds a pushed
            # screen's result callback to the pump that is active at the push, and this
            # screen is being dismissed, so the pick would be delivered to a closed
            # pump and dropped without a word.
            self.dismiss(None)
            self.app.call_later(self.app.action_model, kind == "api_model")
            return
        if kind == "later":
            self.app.notify("This flow needs a full restart - use `vaf settings` "
                            "in a normal terminal.", timeout=2.5)

    @on(ListView.Selected, "#settings-list")
    def _selected(self, event: ListView.Selected) -> None:
        self._activate(event.list_view.index or 0)

    def action_activate_row(self) -> None:
        lv = self.query_one("#settings-list", ListView)
        self._activate(lv.index or 0)

    def action_go_back(self) -> None:
        if len(self._stack) > 1:
            left = self._stack.pop()
            if left == "mic":
                self._mic_devices = None      # re-enumerate on next entry
            elif left == "automations":
                self._automations = None      # re-read on next entry
            elif left in ("engine", "local_model"):
                self._forget_loaded()
            self._rebuild()
        else:
            self.dismiss(None)

    # one chosen value for one choice key ---------------------------------------------
    def _write_choice(self, key, value) -> None:
        """Write, sync, say, return - shared by the preset rows and the Custom
        number field so the two paths cannot drift.

        `subagent_timeout_minutes` is special and DANGEROUS to write literally:
        the cleanup pass computes `cutoff = now - minutes*60`, so an ENABLED
        timeout of zero minutes times out every running sub-agent on its next
        sweep (vaf/core/subagent_ipc.py). The classic menu therefore never
        stored 0 - it switched `subagent_timeout_enabled` off and left the
        minutes alone, and a real number switches it back on. Same here; the
        preset "no limit" row used to store the 0 and carried exactly that
        defect.
        """
        from vaf.core.config import Config
        if key == "subagent_timeout_minutes":
            if int(value or 0) <= 0:
                Config.set("subagent_timeout_enabled", False)
                self.app.notify("sub-agent timeout: off", timeout=1.5)
            else:
                minutes = max(1, min(int(value), 480))
                Config.set(key, minutes)
                Config.set("subagent_timeout_enabled", True)
                self.app.notify(f"sub-agent timeout: {minutes} minutes",
                                timeout=1.5)
        elif not self._service_writes(key, value):
            Config.set(key, value)
            self._sync_live_agent(key, value)
            note = self.PICK_NOTES.get(key, "")
            self.app.notify(self.saved_toast(key, value, note), timeout=2.5 if note else 1.5)
        self._stack.pop()
        self._rebuild()
        self.app.post_message(SettingsChanged())

    # microphone helpers --------------------------------------------------------------
    def _load_mics(self) -> None:
        """Enumerate input devices ONCE per submenu entry.

        The rows must render from `self._mic_devices`: `_rebuild` and
        `_refresh_labels` re-ask `_menu_rows` on every pick and stack move,
        and each enumeration constructs a PyAudio instance - a real
        audio-stack touch (and an fd-2 writer, see `_quiet_fd2`).

        The index is PARSED from the "i: name" prefix rather than taken from
        the position: the PyAudio path pre-formats and FILTERS the list, so
        the position lies about the device index. The fallback path
        (sr.Microphone names) has no prefix, and there position IS the index.
        """
        try:
            from vaf.core.speech import get_speech_manager
            with self._quiet_fd2():
                names = get_speech_manager().list_microphones() or []
        except Exception as exc:
            self._mic_devices = f"microphones unavailable: {exc}"
            return
        devices = []
        for pos, raw in enumerate(names):
            text = str(raw)
            m = re.match(r"^(\d+):\s*", text)
            devices.append((int(m.group(1)) if m else pos, text))
        self._mic_devices = devices

    def _load_automations(self) -> None:
        """Read the automations ONCE per submenu entry (disk), same contract
        as `_load_mics`: the rows render only from `self._automations`. The
        tuple carries exactly what the classic table showed - name, enabled,
        `frequency @ time`, next run trimmed to the minute."""
        try:
            from vaf.core.automation import AutomationManager
            mgr = AutomationManager()
            self._automations = [
                (t.id, t.name, bool(t.enabled),
                 f"{t.frequency} @ {t.time}",
                 (t.next_run or "-")[:16])
                for t in mgr.list()
            ]
        except Exception as exc:
            self._automations = f"automations unavailable: {exc}"

    @contextmanager
    def _quiet_fd2(self):
        """C-level stderr to devnull for the duration.

        ALSA writes its configuration warnings from C, past every
        Python-level redirect, and under the alternate screen they shred the
        display (the app's boot order exists for the same reason). Fail-open:
        no fd games when dup fails.
        """
        try:
            saved = os.dup(2)
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, 2)
        except Exception:
            yield
            return
        try:
            yield
        finally:
            try:
                os.dup2(saved, 2)
                os.close(saved)
                os.close(devnull)
            except Exception:
                pass


class SettingsChanged(events.Message):
    """Posted after a settings toggle so the app can refresh dependent chrome."""


class ApiKeyScreen(ModalScreen[str]):
    """Enter or replace one provider's API key, without it ever being seen.

    Dismisses with the typed key, with "" for "keep whatever is stored", or with
    None when cancelled - three answers, because "empty" and "cancelled" mean
    opposite things to the caller and one of them must not switch the provider.

    The value NEVER leaves this screen except through that dismiss. No notify,
    no event note, no transcript line: the classic lane deliberately reported
    only a character count, and an overlay that echoed the key into the
    transcript would write it into the session file as well.
    """

    BINDINGS = [
        Binding("escape", "cancel", "cancel"),
    ]

    # The classic lane's floor. Every provider key in the catalog is far longer
    # than this; the point is to catch a stray paste, not to validate a format
    # that differs per provider and changes without notice.
    MIN_LEN = 10

    def __init__(self, provider: str, current: str = "") -> None:
        super().__init__()
        self._provider = str(provider or "")
        self._current = str(current or "")

    def compose(self) -> ComposeResult:
        from vaf.core.config import Config

        with Vertical(id="apikey-box", classes="modal-box"):
            yield Static(f"[bold $text]API key · {_esc(self._provider)}[/]",
                         classes="modal-title")
            if self._current:
                masked = Config.mask_api_key(self._current)
                yield Static(f"[$vaf-muted]stored:[/] [$text]{_esc(masked)}[/]",
                             classes="modal-body")
                hint = "enter a new key, or leave empty to keep the stored one"
            else:
                yield Static("[$vaf-muted]no key stored for this provider[/]",
                             classes="modal-body")
                hint = "the provider cannot be used until one is set"
            yield Input(password=True, id="apikey-input",
                        placeholder="paste the key, then press enter")
            yield Static(f"[$text-disabled]{hint} · esc cancels[/]",
                         id="apikey-hint", classes="modal-keys")

    def on_mount(self) -> None:
        self.query_one("#apikey-input", Input).focus()

    @on(Input.Submitted, "#apikey-input")
    def _submitted(self, event: Input.Submitted) -> None:
        value = str(event.value or "").strip()
        if not value:
            # Empty is an answer, not a mistake: keep what is stored. The caller
            # decides whether that is enough to switch.
            self.dismiss("")
            return
        if len(value) < self.MIN_LEN:
            self.query_one("#apikey-hint", Static).update(
                f"[$error]that is only {len(value)} characters - "
                f"check the paste[/]")
            return
        self.dismiss(value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class RenameScreen(ModalScreen["str | None"]):
    """One text field: a session's new name.

    Dismisses with the cleaned name, or None for cancel - and empty input IS
    cancel, because a session with an empty name would fall back to its id on
    every surface, which is a worse rename than none.
    """

    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, current: str = "", title: str = "Rename session",
                 placeholder: str = "session name") -> None:
        super().__init__()
        self._current = str(current or "")
        # One text field for more than a session name (the vLLM model's repo id): the
        # defaults are the rename's own words.
        self._title = str(title)
        self._placeholder = str(placeholder)

    def compose(self) -> ComposeResult:
        with Vertical(id="rename-box", classes="modal-box"):
            yield Static(f"[bold $text]{_esc(self._title)}[/]", classes="modal-title")
            yield Input(value=self._current, placeholder=self._placeholder,
                        id="rename-input")
            yield Static("[$text-disabled]enter saves · esc cancels[/]",
                         classes="modal-keys")

    def on_mount(self) -> None:
        self.query_one("#rename-input", Input).focus()

    @on(Input.Submitted, "#rename-input")
    def _submitted(self, event: Input.Submitted) -> None:
        value = " ".join(str(event.value or "").split())
        self.dismiss(value or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class NumberScreen(ModalScreen["int | None"]):
    """Type one bounded number, or leave without changing anything.

    Dismisses with an int - never a str, because the settings rows compare the
    stored value against option values with `==`, and a str would silently
    unmark every row while looking stored. Escape and an empty submit both
    dismiss None ("change nothing"); unlike the key field there is no third
    meaning to carry. Out-of-range input updates the hint in place and keeps
    the screen open: a mistyped number must be rejected where it was typed,
    not stored and then surprise somewhere far away.
    """

    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, title: str, current, minimum: "int | None" = None,
                 maximum: "int | None" = None, hint: str = "") -> None:
        super().__init__()
        self._title = str(title)
        self._current = current
        self._min = minimum
        self._max = maximum
        self._hint = str(hint or "")

    def _bounds_text(self) -> str:
        if self._min is not None and self._max is not None:
            return f"{self._min}..{self._max}"
        if self._min is not None:
            return f">= {self._min}"
        if self._max is not None:
            return f"<= {self._max}"
        return ""

    def compose(self) -> ComposeResult:
        with Vertical(id="number-box", classes="modal-box"):
            yield Static(f"[bold $text]{_esc(self._title)}[/]",
                         classes="modal-title")
            yield Static(f"[$vaf-muted]current:[/] [$text]{_esc(self._current)}[/]",
                         classes="modal-body")
            yield Input(id="number-input",
                        placeholder=self._bounds_text() or "number")
            parts = " · ".join(p for p in (self._hint, self._bounds_text()) if p)
            yield Static(f"[$text-disabled]{_esc(parts)} · esc cancels[/]",
                         id="number-hint", classes="modal-keys")

    def on_mount(self) -> None:
        self.query_one("#number-input", Input).focus()

    @on(Input.Submitted, "#number-input")
    def _submitted(self, event: Input.Submitted) -> None:
        raw = str(event.value or "").strip()
        if not raw:
            self.dismiss(None)
            return
        try:
            value = int(raw)
        except ValueError:
            self.query_one("#number-hint", Static).update(
                f"[$error]{_esc(raw)} is not a whole number[/]")
            return
        if ((self._min is not None and value < self._min)
                or (self._max is not None and value > self._max)):
            self.query_one("#number-hint", Static).update(
                f"[$error]out of range ({self._bounds_text()})[/]")
            return
        self.dismiss(value)

    def action_cancel(self) -> None:
        self.dismiss(None)


# The picker's value column: the box is 64 columns (58 inside its border and padding), the
# marker and label take 20, a scrollbar up to 2; a longer value would wrap under the label.
VALUE_CHARS = 36

# Under the `api` profile, in place of the two local rows. Not `inference_profile.refusal`:
# that sentence points at Settings, and this list IS where the provider is chosen.
PICKER_PROFILE_LINE = ('This installation runs without local models (profile "api"). Pick an '
                       "API provider below; for a local model, run: vaf profile local")


class ModelScreen(ModalScreen[tuple]):
    """Pick where the main chat runs: this machine's engine (llama.cpp or vLLM), an API
    provider, or a model of the current API provider.

    Dismisses with `(provider, model, want_key, engine)`, `engine` set on the two local
    rows only; the app hands an API pick to the bridge, which applies it to the RUNNING
    agent through the engine's own reload, and a local pick to `choose_local_engine`,
    which switches the engine first when it is another one. `want_key` is how a user
    REPLACES a key that is stored but wrong or expired - without it the only route to a
    key is picking a provider that has none, which a user with a bad key can never
    reach.

    Opening it probes nothing: the vLLM verdict (nvidia-smi and friends) is read when
    vLLM is picked, not to draw the list. Under the `api` profile the local rows are one
    line with the profile's sentence, not selectable.
    """

    BINDINGS = [
        Binding("escape", "close_model", "close"),
        Binding("k", "set_key", "set this provider's API key", show=False),
    ]

    def __init__(self, focus_model: bool = False) -> None:
        super().__init__()
        self._rows: list = []
        # Opened from the Settings "API Model" row: the cursor starts on the model in use,
        # which is what that row is about.
        self._focus_model = focus_model

    def compose(self) -> ComposeResult:
        with Vertical(id="model-box", classes="modal-box"):
            yield Static("[bold $text]Provider · Engine · Model[/]", classes="modal-title")
            if getattr(getattr(self.app, "_bridge", None), "attached", False):
                yield Static(f"[$text-disabled]{FOR_EVERYONE}[/]", classes="modal-keys")
            yield ListView(id="model-list")
            yield Static("[$text-disabled]enter selects · k sets a provider's key · "
                         "esc closes[/]", classes="modal-keys")

    def _add(self, lv, row: tuple, markup: str) -> None:
        self._rows.append(row)
        lv.append(ListItem(Static(markup)))

    def on_mount(self) -> None:
        from vaf.core import inference_profile, local_engine
        from vaf.core.config import Config

        lv = self.query_one("#model-list", ListView)
        current = str(Config.get("provider", "local"))
        catalog = getattr(Config, "PROVIDER_MODELS", {}) or {}
        active_index = -1

        if inference_profile.local_inference_allowed():
            engine = local_engine.VLLM if local_engine.is_vllm() else local_engine.LLAMA
            shown = {
                local_engine.LLAMA: str(Config.get("model", "") or "not set"),
                local_engine.VLLM: str(Config.get("vllm_model", "") or "automatic"),
            }
            for name in (local_engine.LLAMA, local_engine.VLLM):
                active = current == "local" and name == engine
                if active:
                    active_index = len(self._rows)
                marker = "▍" if active else " "
                label = f"local · {local_engine.label(name)}"
                self._add(lv, ("local", name),
                          f"[$primary]{marker}[/][$vaf-muted]{label:<18}[/] "
                          f"[$text]{_esc(fit_line(shown[name], VALUE_CHARS))}[/]")
        else:
            self._add(lv, ("note", None), f"[$text-disabled]{_esc(PICKER_PROFILE_LINE)}[/]")
        self._add(lv, ("sep", None), "[$vaf-border]─────────────────[/]")

        for provider in sorted(catalog):
            configured = str(Config.get(f"api_model_{provider}", "") or "")
            entry = catalog.get(provider) or {}
            fallback = entry.get("default", "") if isinstance(entry, dict) else ""
            shown_model = configured or fallback
            marker = "▍" if provider == current else " "
            if provider == current:
                active_index = len(self._rows)
            self._add(lv, ("provider", provider),
                      f"[$primary]{marker}[/][$vaf-muted]{_esc(provider):<18}[/] "
                      f"[$text]{_esc(fit_line(shown_model, VALUE_CHARS))}[/]")

        if current != "local":
            models = self._models_for(current)
            if models:
                self._add(lv, ("sep", None), "[$vaf-border]─────────────────[/]")
                configured = str(Config.get(f"api_model_{current}", "") or "")
                for model in models:
                    marker = "▍" if model == configured else " "
                    if self._focus_model and (model == configured or (
                            not configured and model == models[0])):
                        active_index = len(self._rows)
                    self._add(lv, ("model", model),
                              f"[$primary]{marker}[/][$vaf-muted]{_esc(current)}:[/] "
                              f"[$text]{_esc(fit_line(model, VALUE_CHARS))}[/]")

        if active_index < 0:
            active_index = first_selectable(self._rows)
        lv.index = active_index
        lv.focus()

    @staticmethod
    def _models_for(provider: str) -> list:
        """The catalog's models for one provider, in the shape it really has:
        a `default` plus a `fallback` list (verified against Config, not
        assumed). Deduplicated, default first."""
        from vaf.core.config import Config
        entry = (getattr(Config, "PROVIDER_MODELS", {}) or {}).get(provider)
        if isinstance(entry, (list, tuple)):
            names = [str(m) for m in entry]
        elif isinstance(entry, dict):
            names = ([str(entry["default"])] if entry.get("default") else [])
            names += [str(m) for m in (entry.get("fallback") or [])]
        else:
            return []
        seen, out = set(), []
        for name in names:
            if name and name not in seen:
                seen.add(name)
                out.append(name)
        return out

    @on(ListView.Selected, "#model-list")
    def _picked(self, event: ListView.Selected) -> None:
        idx = event.list_view.index or 0
        if not (0 <= idx < len(self._rows)):
            return
        kind, value = self._rows[idx]
        if kind in ("sep", "note"):
            return
        if kind == "local":
            self.dismiss(("local", "", False, value))
        elif kind == "provider":
            self.dismiss((value, "", False, None))
        else:
            from vaf.core.config import Config
            self.dismiss((str(Config.get("provider", "local")), value, False, None))

    def action_set_key(self) -> None:
        """`k` on a provider row: go and set that provider's key.

        Only on an API provider row, never on a local engine row - it has nothing
        to key, and offering the field there would suggest otherwise.
        """
        lv = self.query_one("#model-list", ListView)
        idx = lv.index or 0
        if not (0 <= idx < len(self._rows)):
            return
        kind, value = self._rows[idx]
        if kind != "provider":
            return
        self.dismiss((value, "", True, None))

    def action_close_model(self) -> None:
        self.dismiss(None)


class HistoryScreen(ModalScreen[None]):
    """The turns of the live session."""

    BINDINGS = [Binding("escape", "close_history", "close")]

    def __init__(self, entries) -> None:
        super().__init__()
        self._entries = entries

    def compose(self) -> ComposeResult:
        with Vertical(id="history-box", classes="modal-box"):
            yield Static("[bold $text]History[/]", classes="modal-title")
            yield ListView(id="history-list")
            yield Static("[$text-disabled]esc closes[/]", classes="modal-keys")

    def on_mount(self) -> None:
        lv = self.query_one("#history-list", ListView)
        if not self._entries:
            lv.append(ListItem(Static("[$text-disabled]no messages yet[/]")))
        for when, text in self._entries[-12:]:
            short = text if len(text) < 70 else text[:70] + " …"
            lv.append(ListItem(Static(
                f"[$text-disabled]{_esc(when)}[/] [$text]{_esc(short)}[/]")))
        lv.focus()

    def action_close_history(self) -> None:
        self.dismiss(None)


class HelpScreen(ModalScreen[None]):
    """Every key and command in one place."""

    BINDINGS = [Binding("escape", "close_help", "close")]

    # Below 60 columns the description column beside the 27-cell key column
    # drops under 25 cells: long descriptions turn into strips of three or four
    # lines, and below 48 columns words split. Textual sets the class on mount
    # and on every resize; under `-stacked` the CSS stacks each command row,
    # under `-narrow` the Keys rows too (see the help rules in VafApp.CSS).
    # Named boundary: at 24 rows `esc closes` stays on screen down to 22
    # columns. At 20 and narrower the stacked Keys section alone is taller than
    # the screen, which then scrolls the box; capping the box height would only
    # clip the line inside the box.
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (40, "-stacked"), (60, "-columns")]

    # Keys are the app's own; the command half is DERIVED, so the help can
    # never list a word the dispatcher does not have (or omit one it does).
    KEY_ROWS = [
        ("enter / ctrl+j", "send / newline"),
        ("ctrl+p", "command palette"),
        ("ctrl+s", "sessions panel"),
        ("ctrl+q", "quit"),
        ("@file", "inline a file into the message"),
        ("vaf run --classic", "the classic terminal lane"),
    ]

    @staticmethod
    def command_rows():
        from vaf.cli.commands import COMMANDS
        rows = []
        for cmd in COMMANDS:
            keys = cmd.label
            if cmd.aliases:
                keys += "  (" + ", ".join(cmd.aliases) + ")"
            rows.append((keys, cmd.help))
        return rows

    @staticmethod
    def _two_col(key: str, desc: str) -> ComposeResult:
        """Two widgets, not one padded string.

        A single Static wraps at the box edge and continues at column ZERO, so
        a long description reappeared underneath the key column and read like
        another command. Giving the description its own column makes the wrap
        land under itself. Below 60 columns the same two widgets stack for the
        commands (for the Keys rows only below 40), the description indented
        under its key, because a narrower description column wraps long
        descriptions into thin strips and, narrower still, splits words.
        """
        with Horizontal(classes="help-row"):
            yield Static(f"[$text]{key}[/]", classes="help-key")
            yield Static(f"[$vaf-muted]{desc}[/]", classes="help-desc")

    def compose(self) -> ComposeResult:
        with Vertical(id="help-box", classes="modal-box"):
            yield Static("[bold $text]Keys[/]", classes="modal-title")
            for key, desc in self.KEY_ROWS:
                yield from self._two_col(key, desc)
            yield Static("[bold $text]Commands[/]", classes="modal-title-mid")
            with VerticalScroll(id="help-commands"):
                for key, desc in self.command_rows():
                    yield from self._two_col(key, desc)
            yield Static("[$text-disabled]esc closes[/]", classes="modal-keys")

    def action_close_help(self) -> None:
        self.dismiss(None)


class AboutScreen(ModalScreen[None]):
    """Version, copyright, licence, links - the `vaf about` panel as an overlay.

    Every word comes from `info.about_facts()`; this screen only styles them.
    Three renderers used to carry their own copy of the legal lines and two
    had drifted - the facts live once now.
    """

    BINDINGS = [Binding("escape", "close_about", "close")]

    def compose(self) -> ComposeResult:
        # Lazy on purpose: info.py imports typer and the GPU detection, which
        # have no business on this module's import graph.
        from vaf.cli.cmd.info import about_facts
        facts = about_facts()

        with Vertical(id="about-box", classes="modal-box"):
            yield Static(f"[bold $text]{_esc(facts['name'])}[/]",
                         classes="modal-title")
            yield Static(
                f"[$vaf-muted]Version[/] [$text]{_esc(facts['version'])}[/]\n"
                f"[$vaf-muted]Copyright[/] [$text]{_esc(facts['copyright'])}[/]\n"
                f"[$vaf-muted]Credits[/] [$text]{_esc(facts['credits'])}[/]",
                classes="modal-body")
            yield Static(
                "\n".join(f"[$text]{_esc(line)}[/]" for line in facts["license"]),
                classes="modal-body")
            yield Static(
                "\n".join(f"[$vaf-muted]{_esc(label)}[/] [$text]{_esc(url)}[/]"
                          for label, url in facts["links"]),
                classes="modal-body")
            yield Static("[$text-disabled]esc closes[/]", classes="modal-keys")

    def action_close_about(self) -> None:
        self.dismiss(None)


class PaletteScreen(ModalScreen[str]):
    BINDINGS = [Binding("escape", "dismiss_palette", "close")]

    @staticmethod
    def entries():
        """Derived from the registry - a palette entry that does not route is
        exactly the drift this round removed."""
        from vaf.cli.commands import COMMANDS
        return [(f"/{c.word}", c.help + (f"  ({', '.join(c.aliases)})"
                                         if c.aliases else ""))
                for c in COMMANDS if c.palette]

    def compose(self) -> ComposeResult:
        with Vertical(id="palette-box"):
            yield Input(placeholder="Type a command …", id="palette-input")
            yield ListView(id="palette-list")

    def on_mount(self) -> None:
        self._visible = []
        self._fill("")
        self.query_one("#palette-input", Input).focus()

    def _fill(self, needle: str) -> None:
        lv = self.query_one("#palette-list", ListView)
        lv.clear()
        self._visible = [c for c in self.entries() if needle.lower() in c[0]]
        for cmd, desc in self._visible:
            lv.append(ListItem(Static(f"[bold $text]{cmd}[/]  [$vaf-muted]{desc}[/]")))

    @on(Input.Changed, "#palette-input")
    def _changed(self, event: Input.Changed) -> None:
        self._fill(event.value)

    @on(Input.Submitted, "#palette-input")
    def _submitted(self, event: Input.Submitted) -> None:
        if self._visible:
            self.dismiss(self._visible[0][0])

    @on(ListView.Selected)
    def _selected(self, event: ListView.Selected) -> None:
        idx = event.list_view.index or 0
        if self._visible:
            self.dismiss(self._visible[idx][0])

    def action_dismiss_palette(self) -> None:
        self.dismiss("")


# The group-chat mark. Two blocks rather than an emoji: the panel is 32 columns wide
# and a terminal that renders an emoji double-width would push the unread count off the
# edge on exactly the rooms that have one.
_ROOM_MARK = "▚"
# The Veyllo App room's mark: a telephone as a text symbol (U+260F), one column wide in every
# terminal font that has it, not an emoji.
_APP_ROOM_MARK = "☏"


class SessionsPanel(Vertical):
    """Left dock: the session list, walkable and selectable.

    A ListView rather than stacked Statics, because the panel has to be
    keyboard-complete: arrows walk it, enter loads. It posts `Selected` and
    lets the app do the loading - the panel knows nothing about the agent.
    """

    BINDINGS = [
        Binding("escape", "leave_panel", "back", show=False),
        Binding("n", "new_session", "new", show=False),
        Binding("r", "rename_session", "rename", show=False),
        Binding("d", "delete_session", "delete", show=False),
    ]

    class Selected(events.Message):
        def __init__(self, session_id: str, name: str) -> None:
            super().__init__()
            self.session_id = session_id
            self.name = name

    class RoomSelected(events.Message):
        """A room was picked. Deliberately NOT Selected: that one means "load this
        session", and the app must not be able to confuse the two."""

        def __init__(self, room_id: str) -> None:
            super().__init__()
            self.room_id = room_id

    class AppRoomSelected(events.Message):
        """The Veyllo App room was picked. Not Selected either: its row names no session,
        and the room is shown, never loaded."""

    class NewRequested(events.Message):
        pass

    class RenameRequested(events.Message):
        def __init__(self, session_id: str, name: str) -> None:
            super().__init__()
            self.session_id = session_id
            self.name = name

    class DeleteRequested(events.Message):
        def __init__(self, session_id: str, name: str) -> None:
            super().__init__()
            self.session_id = session_id
            self.name = name

    def compose(self) -> ComposeResult:
        yield Static("[bold $text]sessions[/]", classes="panel-title")
        yield ListView(id="session-list")
        yield Static("[$text-disabled]enter loads · n new · r rename · "
                     "d delete · esc back[/]", classes="modal-keys")

    def on_mount(self) -> None:
        self._entries: list = []

    def refresh_sessions(self, sessions, active_id: str = "") -> None:
        if not self.is_attached:
            return                      # not on the screen yet: nothing to fill
        self._entries = [e for e in (sessions or [])][:20]
        try:
            lv = self.query_one("#session-list", ListView)
        except Exception:
            return
        lv.clear()
        if not self._entries:
            lv.append(ListItem(Static("[$text-disabled]no sessions[/]")))
            return
        active_index = 0
        for i, entry in enumerate(self._entries):
            sid = str(entry.get("id", ""))
            name = str(entry.get("name") or sid[:12])
            count = entry.get("message_count")
            summary = str(entry.get("summary") or "").strip()
            marker = "[$primary]▍[/]" if sid == active_id else " "
            if sid == active_id:
                active_index = i
            # The ID is the one field a user genuinely NEEDS from this list -
            # `vaf run --session <id>` takes nothing else - and it was shown
            # only for unnamed sessions (as their stand-in name). Width budget
            # is 26 columns (panel 32 minus paddings and the indent), so the
            # meta line carries id and count, and the third line the summary
            # when there is one, else the date.
            if entry.get("kind") == "app_room":
                # The Veyllo App room, pinned first: the person, the agent in the Veyllo
                # App and this agent. Shown read-only; writing from a terminal is
                # `vaf devices say`.
                unread = int(entry.get("unread") or 0)
                state = entry.get("app_room") or {}
                head = f"{marker}[$secondary]{_APP_ROOM_MARK}[/] [$text]{_esc(name)}[/]"
                if unread:
                    head += f" [$warning]{unread}[/]"
                meta = "connected" if state.get("connected") else "not connected"
                last = (entry.get("last") or {}).get("text") or ""
                tail = fit_line(last, 25)
                lv.append(ListItem(Static(
                    f"{head}\n"
                    f"  [$text-disabled]{_esc(meta)}[/]\n"
                    f"  [$text-disabled]{_esc(tail)}[/]")))
                continue
            if entry.get("kind") == "room":
                # A room, not a conversation. The list carries both because a person
                # thinks of them as one place to look; the row says which is which so
                # nobody expects a room to behave like a chat they can rename.
                unread = int(entry.get("unread") or 0)
                head = f"{marker}[$secondary]{_ROOM_MARK}[/] [$text]{_esc(name)}[/]"
                if unread:
                    head += f" [$warning]{unread}[/]"
                meta = f"{entry.get('members', 0)} agents · {entry.get('room_kind', '')}"
                tail = str(entry.get("room_id") or "")[:24]
                if entry.get("closed"):
                    tail += " · closed"
                if entry.get("invited"):
                    # The door, not the room: this account was invited and has not
                    # answered. The row says who asked; the answer is a command,
                    # because this panel replays rooms and does not act in them.
                    head += " [$warning]invitation[/]"
                    meta = f"from {entry.get('invited_by') or 'a member'} · {meta}"
                    tail = f"vaf a2a accept {str(entry.get('room_id') or '')[:20]}"
                lv.append(ListItem(Static(
                    f"{head}\n"
                    f"  [$text-disabled]{_esc(meta)}[/]\n"
                    f"  [$text-disabled]{_esc(tail)}[/]")))
                continue
            meta = sid[:12] + (f" · {count} msg" if count else "")
            tail = fit_line(summary, 25)
            if not tail:
                tail = str(entry.get("updated_at") or "")[:16]
            lv.append(ListItem(Static(
                f"{marker}[$text]{_esc(name)}[/]\n"
                f"  [$text-disabled]{_esc(meta)}[/]\n"
                f"  [$text-disabled]{_esc(tail)}[/]")))
        lv.index = active_index

    def focus_list(self) -> None:
        try:
            self.query_one("#session-list", ListView).focus()
        except Exception:
            pass

    @on(ListView.Selected, "#session-list")
    def _picked(self, event: ListView.Selected) -> None:
        idx = event.list_view.index or 0
        if 0 <= idx < len(self._entries):
            entry = self._entries[idx]
            if entry.get("kind") == "app_room":
                self.post_message(self.AppRoomSelected())
                return
            if entry.get("kind") == "room":
                # Never a Selected: that message means "load this session", and a room
                # is not one. Loading it as a session would open something whose save
                # rewrites a whole message list - the lost update the room store exists
                # to avoid, reached through a keypress.
                self.post_message(self.RoomSelected(str(entry.get("room_id") or "")))
                return
            self.post_message(self.Selected(str(entry.get("id", "")),
                                            str(entry.get("name") or "")))

    def _highlighted(self):
        """The entry under the cursor, or None - r/d act on THIS row."""
        try:
            idx = self.query_one("#session-list", ListView).index or 0
        except Exception:
            return None
        if 0 <= idx < len(self._entries):
            return self._entries[idx]
        return None

    def action_new_session(self) -> None:
        self.post_message(self.NewRequested())

    def action_rename_session(self) -> None:
        entry = self._highlighted()
        if entry is not None and entry.get("kind") != "app_room":
            self.post_message(self.RenameRequested(
                str(entry.get("id", "")), str(entry.get("name") or "")))

    def action_delete_session(self) -> None:
        entry = self._highlighted()
        if entry is not None and entry.get("kind") != "app_room":
            self.post_message(self.DeleteRequested(
                str(entry.get("id", "")), str(entry.get("name") or "")))

    def action_leave_panel(self) -> None:
        self.remove_class("visible")
        try:
            self.screen.query_one("#promptbox").focus()
        except Exception:
            pass
