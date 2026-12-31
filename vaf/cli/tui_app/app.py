# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The full-screen terminal app behind `vaf run`, and its entry point.

Assembly only: widgets render, screens overlay, the bridge owns the agent lane.
This module wires the three together - the events adapter marshals bridge
callbacks onto the UI thread, the prompt routes the old run-loop words and
slash commands, and `run_tui` runs the classic boot BEFORE the app takes the
screen (model loading writes C-level stderr that would corrupt app mode).

Interaction contract: every overlay is keyboard-complete (arrows walk, enter or
space activates, esc goes back), the status strip shows the old letter hints,
and the letters typed alone into the prompt still route the way the classic
loop's words did.
"""
import threading
import time

from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.filter import LineFilter

from vaf.cli.commands import parse, suggest
from vaf.cli.history import append_history, load_history
from vaf.cli.themes import ThemeManager
from vaf.cli.tui_app.local_commands import REPLAY_CAP
from vaf.cli.tui_app.screens import (
    ApiKeyScreen,
    ConfirmScreen,
    ContextNote,
    GateScreen,
    HelpScreen,
    HistoryScreen,
    ModelScreen,
    NOTHING_SWITCHED,
    PaletteScreen,
    RenameScreen,
    SessionsPanel,
    SettingsChanged,
    SettingsScreen,
    ToolsScreen,
    VoiceScreen,
    ask_yes,
    choose_local_engine,
    fit_line,
    new_pick,
    switch_engine,
)
from vaf.cli.tui_app.theme_bridge import (
    THEME_ORDER,
    css_variables_for,
    initial_theme_key,
    make_textual_theme,
    textual_theme_name,
)
from vaf.cli.tui_app.widgets import (
    AgentMessage,
    CompletionPopup,
    ContextBar,
    EventNote,
    KeyHints,
    PromptBox,
    RenderableNote,
    StartBanner,
    StatusStrip,
    SystemNote,
    TasksLine,
    ToolCard,
    TopBar,
    Transcript,
    UserMessage,
    WakeMessage,
)
from vaf.core.terminal_text import terminal_segments


class TerminalTextFilter(LineFilter):
    """Removes escape sequences and control characters from every rendered line of the app.

    Room peers, the Veyllo App, contacts, sub-agents and the model all reach the transcript
    and the overlays, and Textual removes only BEL, BS, VT, FF and CR from what it shows: an
    ESC or a C1 byte in a peer's line went to the terminal and set its title or cleared the
    screen, and a link target in a style went out raw inside Textual's own OSC 8. Textual
    applies an app's line filters to every strip of every widget, toast and overlay, so this
    one filter covers the more than 110 places that put text on screen, including the next
    one. A whole sequence that took printable characters with it (a tool's colour codes) is
    padded back with spaces, so a line keeps the width Textual laid it out with. One
    definition with the Rich consoles: `vaf.core.terminal_text`.
    """

    def apply(self, segments, background):
        return list(terminal_segments(segments))


# One instance: Textual caches each filtered strip per filter object.
_TERMINAL_TEXT_FILTER = TerminalTextFilter()


def _vaf_version() -> str:
    try:
        from vaf import __version__
        return str(__version__)
    except Exception:
        return ""


def _agent_name() -> str:
    """The Soul's name, which is what the agent actually calls itself.

    Deliberately NOT hardcoded to "VAF": identity.json is where a user names
    their agent, and the system prompt builds the persona from the same place.

    The workspace is the machine owner's, looked up by the configured username
    rather than the literal "admin" - the two are only the same on installs
    whose account happens to be called admin, and everywhere else this read the
    wrong (usually empty) workspace.
    """
    try:
        from vaf.auth.user_workspace import agent_display_name
        from vaf.core.config import get_local_admin_username
        name = agent_display_name(get_local_admin_username())
        if name:
            return name
    except Exception:
        pass
    return "unnamed (set one in Settings)"


# The longest model chip in the top bar: past it the bar pushed the session name and its
# state out at 80 columns.
MODEL_CHIP_CHARS = 40
# The start banner's value column at 80 columns: 44 beside the mark, less the 10-column
# label, as wide as its widest fixed row (the version). Its rows do not shrink, so a longer
# value was cut at the edge without a mark.
BANNER_VALUE_CHARS = 34


def model_chip(limit: int = MODEL_CHIP_CHARS) -> str:
    """What the main chat runs on, for the top bar and the start banner: the API provider
    and its model, or ``local`` with the engine's model. Under vLLM that is the vLLM model
    (``vllm_model``, empty for the automatic choice), never the GGUF, which only
    llama.cpp runs. At most ``limit`` characters, ending in an ellipsis when cut."""
    return fit_line(_model_chip(), limit)


def _model_chip() -> str:
    from vaf.core import local_engine
    from vaf.core.config import Config
    provider = str(Config.get("provider", "local"))
    if provider != "local":
        model = str(Config.get(f"api_model_{provider}", "") or "")
        return f"{provider} · {model}" if model else provider
    if local_engine.is_vllm():
        model = str(Config.get("vllm_model", "") or "") or "automatic"
        return f"local · {local_engine.label()} · {model}"
    # The local model lives under `model`; there is no `model_name` key.
    model = str(Config.get("model", "") or "")
    return f"local · {model}" if model else "local"


def _local_datetime() -> str:
    """The user's configured timezone and date format, never the raw server
    clock - `vaf/core/user_time.py` is the single source for user-facing time."""
    try:
        from vaf.core.user_time import format_user_datetime
        return format_user_datetime()
    except Exception:
        import time as _time
        return _time.strftime("%Y-%m-%d %H:%M")


class TuiEvents:
    """The bridge's events contract, marshalled onto the UI thread.

    Bridge callbacks arrive on the agent lane (or a gate thread); Textual only
    mutates widgets on its own thread. `call_from_thread` raises when invoked
    FROM the app thread (turn_started fires synchronously in submit_turn), so
    same-thread calls fall through to a direct invocation.
    """

    def __init__(self) -> None:
        self._app = None

    def bind(self, app: "VafApp") -> None:
        self._app = app

    def _ui(self, fn, *args) -> None:
        app = self._app
        if app is None:
            return
        # Decide by state rather than by exception: call_from_thread builds its
        # coroutine BEFORE it can fail, so catching the failure leaves an
        # un-awaited coroutine behind. Two states matter.
        try:
            loop = app._loop
            on_app_thread = app._thread_id == threading.get_ident()
        except Exception:
            loop, on_app_thread = None, True

        if loop is None or loop.is_closed():
            # The app is gone (or going): a late event from the lane, the tasks
            # poll or the gate thread has nowhere to render. Drop it - touching
            # widgets from here would be worse than losing the line.
            return
        try:
            fn(*args) if on_app_thread else app.call_from_thread(fn, *args)
        except Exception:
            pass

    def turn_started(self, text):           pass  # the app mounted the user message itself
    def agent_message_start(self):          self._ui(self._app_call, "begin_agent_message")
    def agent_chunk(self, text):            self._ui(self._app_call, "feed_agent", text)
    def agent_think(self, text):            self._ui(self._app_call, "feed_think", text)
    def agent_message_done(self):           self._ui(self._app_call, "end_agent_message")
    def agent_round(self, number):          self._ui(self._app_call, "next_round")
    def turn_finished(self, tools_ran):     self._ui(self._app_call, "turn_finished", tools_ran)
    def event_note(self, t, m, s):          self._ui(self._app_call, "add_event_note", t, m, s)
    def system_note(self, text):            self._ui(self._app_call, "add_system_note", text)
    def renderable(self, obj):              self._ui(self._app_call, "add_renderable", obj)
    def tool_start(self, tool, preview):    self._ui(self._app_call, "tool_started", tool, preview)
    def tool_end(self, tool, ok, duration, output=""): self._ui(self._app_call, "tool_ended", tool, ok, duration, output)
    def gate_required(self, tool, reason, preview="", notes="", offer_standing=True, trusts_folder=True, folder="", question=("", "")):
        self._ui(self._app_call, "show_gate", tool, reason, preview, notes, offer_standing, trusts_folder, folder, question)
    def gate_decision(self, decision, gate_id=""): self._ui(self._app_call, "gate_decided", decision, gate_id)
    def presence(self, state, detail=""):   self._ui(self._app_call, "set_presence", state, detail)
    def context(self, used, total):         self._ui(self._app_call, "set_context", used, total)
    def context_status(self, status):       self._ui(self._app_call, "add_context_note", status)
    def session_switched(self, sid, count): self._ui(self._app_call, "session_switched", sid, count)
    def session_list(self, sessions):       self._ui(self._app_call, "show_session_list", sessions)
    def chrome_changed(self):               self._ui(self._app_call, "chrome_changed")
    def wake_message(self, text, kind):      self._ui(self._app_call, "add_wake_message", text, kind)
    def transcript_replay(self, entries, fresh): self._ui(self._app_call, "replay_transcript", entries, fresh)
    def voice_level(self, phase, energy, threshold): self._ui(self._app_call, "voice_level", phase, energy, threshold)
    def voice_done(self, text, note):        self._ui(self._app_call, "voice_done", text, note)
    def tool_rows(self, rows):               self._ui(self._app_call, "show_tools", rows)
    def ask_yes(self, *question):            self._ui(self._app_call, "ask_yes", *question)
    def maintenance(self, snap, started):    self._ui(self._app_call, "maintenance_changed", snap, started)
    def setting_saved(self, key, value, problem=""): self._ui(self._app_call, "setting_saved", key, value, problem)

    def _app_call(self, name, *args) -> None:
        getattr(self._app, name)(*args)


def _avatar_state(presence: str) -> str:
    """The avatar's animation for a presence state, for every avatar that paints one (the
    live bubble's and a bubble mounted later). It draws none for `stopping`, which breathes as
    `waiting`, nor for `connecting`, which rests."""
    return {"stopping": "waiting", "connecting": "idle"}.get(presence, presence)


def _room_clock(ts) -> str:
    """A frame's wall clock as HH:MM for the head row.

    The rule it follows - an unusable `ts` renders as empty, never as a wrong time -
    belongs to the protocol, so it lives with the frames. Kept as a name here because
    the call site reads better with it and the tests point at it.
    """
    from vaf.core.a2a.room import frame_clock
    return frame_clock(ts)


#: The Veyllo App room's sentences, exactly as the web UI's English catalogue words them
#: (web/messages/en.json, the keys named here; a test keeps the two equal), so the terminal and
#: the page never say one state two ways. English like every other terminal string.
_APP_ROOM_TEXT = {
    "appRoomEmpty": "This is your Veyllo App room: you, the agent in your Veyllo App and {name}, "
                    "your VAF agent. What you write here goes to the agent in your Veyllo App. "
                    "To ask {name} instead, start the line with @{handle} and a space.",
    "appRoomEmptyAgentOnly": "This is your Veyllo App room: you, the agent in your Veyllo App and "
                             "{name}, your VAF agent. Writing to the agent in your Veyllo App is "
                             "not possible yet. You can ask {name} now: start the line with "
                             "@{handle} and a space.",
    "appRoomDelivered": "delivered",
    "appRoomWaiting": "waiting for the Veyllo App",
    "appRoomNotDelivered": "not delivered: the Veyllo App did not take it",
    "appRoomNotDeliveredRemoved": "not delivered: the device was removed",
    "appRoomNotDeliveredOff": "not delivered: the Veyllo App is switched off for your account",
    "appRoomNotDeliveredExpired": "not delivered: the Veyllo App was away for more than seven "
                                  "days",
    "appRoomSentAgain": "sent again below",
    "appRoomAwaitingAnswer": "waiting for the answer",
    "appRoomTurnFailed": "{name} could not answer this message.",
}


def _app_room_delivery(line: dict) -> str:
    """How a line to the app's agent stands, in the page's words (appRoom.ts `deliveryOf`): a
    line the person sent again reads that, quietly; otherwise delivered, waiting, or not
    delivered with its reason. "" for a line without a delivery state."""
    state = str(line.get("state") or "")
    if not state:
        return ""
    if line.get("resent"):
        return _APP_ROOM_TEXT["appRoomSentAgain"]
    if state == "delivered":
        return _APP_ROOM_TEXT["appRoomDelivered"]
    if state == "waiting":
        return _APP_ROOM_TEXT["appRoomWaiting"]
    key = {"removed": "appRoomNotDeliveredRemoved", "lane_off": "appRoomNotDeliveredOff",
           "expired": "appRoomNotDeliveredExpired"}.get(str(line.get("reason") or ""),
                                                        "appRoomNotDelivered")
    return _APP_ROOM_TEXT[key]


def _app_room_badge(line: dict) -> str:
    """The head row's badge of one room line: who it is for, how it stands, and whether its
    answer is still awaited."""
    parts = [f"to {line['toLabel']}"] if line.get("toLabel") else []
    delivery = _app_room_delivery(line)
    if delivery:
        parts.append(delivery)
    if line.get("pending"):
        parts.append(_APP_ROOM_TEXT["appRoomAwaitingAnswer"])
    return " · ".join(parts)


def _app_room_header(name: str, handle: str, can_write: bool) -> str:
    """The note above the replay: who is in the room, where a line goes and how to ask VAF's
    agent instead (the page's empty-room sentence), and how to write from the terminal."""
    key = "appRoomEmpty" if can_write else "appRoomEmptyAgentOnly"
    return (_APP_ROOM_TEXT[key].format(name=name, handle=handle)
            + " Write with `vaf devices say \"...\"`.")


def maintenance_notice(snap: dict, *, started: bool) -> str:
    """The notification for the start or the end of a machine-level job (MAINTENANCE), by its
    kind: the engine switch to vLLM (``local_engine.MAINTENANCE_KIND``) or the memory
    re-embed, the database migration."""
    from vaf.core.local_engine import MAINTENANCE_KIND
    counts = f"({snap.get('done', 0)}/{snap.get('total', 0)})"
    if snap.get("unseen"):
        # It ended while this terminal was not connected to the service that ran it.
        return ("vLLM setup is no longer running - see Settings > AI & Model or `vaf engine`"
                if snap.get("kind") == MAINTENANCE_KIND
                else "database migration is no longer running - see logs/memory.log")
    if snap.get("kind") == MAINTENANCE_KIND:
        if started:
            return f"vLLM setup running in the background {counts}"
        if snap.get("error"):
            return (f"vLLM setup stopped: {snap['error']} - see Settings > AI & Model or "
                    "`vaf engine`")
        return "vLLM setup finished"
    if started:
        return f"database migration running in the background {counts}"
    return ("database migration incomplete - see logs/memory.log" if snap.get("error")
            else "database migration complete")


class VafApp(App):
    """Assembly only: widgets render, screens overlay, the injected bridge owns
    every behavior. The chrome order (top bar / transcript / tasks line /
    prompt / status strip) is normal document flow, NOT
    same-edge docks - Textual places every `dock: bottom` widget at the same
    edge (they overlap, painted over each other), while flow children of the
    vertical screen stack in yield order."""

    TITLE = "VAF"

    # The builtin palette would win the ctrl+p binding (it is registered with
    # priority); this app has its own palette overlay on that key.
    ENABLE_COMMAND_PALETTE = False

    BINDINGS = [
        # priority: quit must work while a modal (gate, settings) is up -
        # modal screens truncate the non-priority binding chain.
        Binding("ctrl+q", "quit", "quit", priority=True),
        Binding("ctrl+p", "palette", "commands"),
        Binding("ctrl+s", "toggle_sessions", "sessions"),
        Binding("f1", "help", "help"),
        # Not priority: a modal screen, the open completion popup and the focused sessions
        # panel keep their own esc, since Textual asks the focused widget's chain first.
        Binding("escape", "interrupt_turn", show=False),
    ]

    CSS = """
    Screen { background: $background; color: $foreground; }
    #topbar { dock: top; height: 1; padding: 0 1; background: $surface; }
    #topbar-left { width: 1fr; }
    #topbar-right { width: auto; }
    #main { height: 1fr; }
    #sessions {
        dock: left; width: 32; background: $surface;
        border-right: solid $vaf-border; padding: 1 1; display: none;
    }
    #sessions.visible { display: block; }
    .panel-title { margin-bottom: 1; }
    .session-row { margin-bottom: 1; }
    /* While the start block is alone, the transcript centres it vertically -
       an empty session should look like a beginning, not like one line of
       output stuck to the ceiling. The class comes off the moment real
       content mounts, so the transcript scrolls normally from then on. */
    #transcript.only-banner { align: center middle; }
    #transcript {
        padding: 1 2 0 2;
        scrollbar-color: $vaf-border;
        scrollbar-background: $background;
        scrollbar-size-vertical: 1;
    }
    .msg-head { margin: 1 0 0 0; }
    .user-msg-wrap { height: auto; }
    .agent-msg-wrap { height: auto; }
    .wake-msg-wrap { height: auto; }
    .peer-msg-wrap { height: auto; }
    .user-msg {
        padding: 0 1; border-left: thick $accent; background: $surface;
    }
    /* $warning, not $accent: the bar colour IS the answer to "who said this".
       Nobody typed it - something woke the agent. */
    .wake-msg {
        padding: 0 1; border-left: thick $warning; background: $surface;
    }
    /* The Markdown body ships its own padding; strip it so the answer lines
       up with the head row, then style the blocks it mounts. */
    .agent-msg { margin-left: 1; padding: 0; height: auto; }
    .agent-msg MarkdownFence {
        margin: 1 0; padding: 0 1;
        background: $surface; border-left: thick $vaf-border;
    }
    .agent-msg MarkdownH1, .agent-msg MarkdownH2, .agent-msg MarkdownH3 {
        color: $primary; margin: 1 0 0 0;
    }
    .agent-think {
        margin: 0 0 1 1; padding: 0 1; height: auto;
        border-left: thick $vaf-border; background: $surface;
    }
    .start-banner { height: auto; width: 1fr; margin: 0 0 2 0; }
    .banner-center { height: auto; }
    .banner-row-wrap { width: auto; max-width: 100%; height: auto; }
    .banner-art { width: auto; padding: 0 4 0 0; }
    .banner-facts { width: auto; max-width: 100%; height: auto; padding: 1 0 0 0; }
    .banner-row { height: 1; width: auto; }
    /* `width: auto` is what makes Center able to centre it: a Static defaults
       to filling its parent, and centring a full-width box moves nothing. */
    .banner-hint { margin-top: 2; width: auto; max-width: 100%; }
    .system-note { margin: 1 0 0 1; }
    .context-note { margin: 1 0 0 1; }
    .event-note { margin: 0 0 0 1; }
    .renderable-note { margin: 1 0 0 1; }
    .tool-card {
        margin: 1 0 0 1; padding: 0 1; height: auto;
        border: round $vaf-border; background: $surface;
    }
    .tool-header { height: 1; }
    .tool-head-left { width: 1fr; }
    .tool-head-right { width: auto; }
    .tool-body { padding: 0 1; background: $background; }
    #tasksline { height: 1; margin: 0 2; background: $background; }
    #completion {
        height: auto; max-height: 8; margin: 0 1;
        background: $surface; border: round $vaf-border;
        display: none;
    }
    .agent-avatar {
        width: 5; height: 1;
        margin: 1 1 0 0;
        content-align: center middle;
    }
    .agent-head-row { height: auto; }
    .msg-head { width: auto; }
    #promptbox {
        height: auto; max-height: 8; min-height: 3;
        margin: 0 1 1 1; border: round $vaf-border;
        border-title-color: $primary; background: $surface; padding: 0 1;
    }
    #promptbox:focus { border: round $vaf-border-active; }
    #statusstrip { height: 1; padding: 0 1; background: $background; }
    GateScreen, VoiceScreen, SettingsScreen, ModelScreen, HistoryScreen, HelpScreen,
    NumberScreen, AboutScreen, ApiKeyScreen, ConfirmScreen, ToolsScreen, RenameScreen {
        align: center middle;
        background: rgba(0, 0, 0, 0.6);
    }
    .modal-box {
        width: 64; max-width: 100%; height: auto; max-height: 30;
        padding: 1 2; background: $surface; border: round $vaf-border;
    }
    #gate-box { border: round $warning; }
    #voice-box { border: round $error; width: 46; }
    .modal-title { margin-bottom: 1; }
    .modal-title-mid { margin-top: 1; margin-bottom: 1; }
    #help-box { width: 76; max-width: 100%; }
    .modal-body { margin-bottom: 1; }
    .settings-row { margin-bottom: 0; padding: 0 0; }
    .help-row { height: auto; }
    .help-key { width: 27; }
    .help-desc { width: 1fr; }
    /* Below 60 columns (-stacked, and -narrow under 40) the help spends its
       rows on the command list: a 24-row terminal otherwise left it 2 lines.
       Commands stack, the description indented under its key. The six Keys
       rows stay beside a 19-cell key column (keys are at most 17 cells)
       down to 40 columns and stack only below, where that column would
       split words. */
    HelpScreen.-narrow #help-box, HelpScreen.-stacked #help-box { padding: 0 1; }
    HelpScreen.-narrow .modal-title, HelpScreen.-stacked .modal-title,
    HelpScreen.-narrow .modal-title-mid, HelpScreen.-stacked .modal-title-mid {
        margin: 0;
    }
    HelpScreen.-narrow .help-row,
    HelpScreen.-stacked #help-commands .help-row { layout: vertical; }
    HelpScreen.-narrow .help-key,
    HelpScreen.-stacked #help-commands .help-key { width: 1fr; }
    HelpScreen.-narrow .help-desc,
    HelpScreen.-stacked #help-commands .help-desc { width: 1fr; padding-left: 2; }
    HelpScreen.-stacked #help-box > .help-row > .help-key { width: 19; }
    #voice-bars { margin-bottom: 1; }
    #settings-list {
        background: $surface; height: auto; max-height: 22; margin-bottom: 1;
    }
    #model-list, #history-list {
        background: $surface; height: auto; max-height: 16; margin-bottom: 1;
    }
    PaletteScreen { align: center top; background: rgba(0, 0, 0, 0.5); }
    #palette-box {
        width: 60; max-width: 100%; height: auto; max-height: 20; margin-top: 3;
        background: $surface; border: round $vaf-border; padding: 1 1;
    }
    #palette-input { background: $background; border: none; margin-bottom: 1; }
    #palette-list { background: $surface; height: auto; max-height: 14; }
    ListItem { background: $surface; padding: 0 1; }
    ListItem.-highlight { background: $background; }
    """

    def __init__(self, bridge, theme_key: str = "vaf",
                 initial_message: str = None) -> None:
        # Set BEFORE super().__init__(): get_css_variables runs during App
        # setup, and the vaf-* variables must exist from the first CSS parse.
        self._theme_key = theme_key if theme_key in THEME_ORDER else "vaf"
        super().__init__()
        self._bridge = bridge
        self._initial_message = initial_message
        self._live_msg = None
        self._restart_requested = False
        # Set by a signal that arrived before the loop ran (`service_bridge.exit_on_signals`):
        # the mount ends the app at once.
        self.exit_requested = False
        self._avatar_host = None          # the newest AgentMessage; carries the dot
        # Set by `clear` while a turn is still streaming: its remaining chunks
        # belong to a discarded conversation and must not paint (see _cmd_clear).
        self._muted_turn = False
        self._presence_state = "idle"
        self._open_cards: dict = {}
        # Whether this wait for a connection has said that a message came back (`_unsent`).
        self._bounced = False
        # The open confirmation windows, oldest first (`show_gate`).
        self._gates: list = []
        self._tasks_stop = threading.Event()
        from vaf.cli.autosuggest import create_autosuggest
        self._suggester = create_autosuggest()

    def get_line_filters(self):
        return [*super().get_line_filters(), _TERMINAL_TEXT_FILTER]

    def notify(self, message, **kwargs):
        """A toast always shows its message as text. The messages quote exceptions and typed
        values, Textual parses markup by default (`a [/] b` raised MarkupError), and a
        widget's `notify` passes `markup=True` explicitly, so the flag is ignored rather
        than defaulted. Every other keyword (title, severity, timeout, and any Textual adds
        later) is passed on unchanged."""
        kwargs["markup"] = False
        super().notify(message, **kwargs)

    # theme plumbing -----------------------------------------------------------------
    def get_css_variables(self):
        base = super().get_css_variables()
        base.update(css_variables_for(getattr(self, "_theme_key", "vaf")))
        return base

    # layout -------------------------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield TopBar(id="topbar")
        with Horizontal(id="main"):
            yield SessionsPanel(id="sessions")
            yield Transcript(id="transcript")
        yield TasksLine(id="tasksline")
        yield CompletionPopup(id="completion")
        yield PromptBox(id="promptbox")
        with StatusStrip(id="statusstrip"):
            yield KeyHints(id="keyhints")
            yield ContextBar(id="contextbar")

    def on_mount(self) -> None:
        # Themes are registered and selected HERE, not in the constructor.
        # Setting `App.theme` fires `_watch_theme`, which schedules its CSS
        # refresh with `call_next` - on an app that is not running yet those
        # callbacks are lost, and the palette never lands. Tried and reverted.
        for key in THEME_ORDER:
            self.register_theme(make_textual_theme(key))
        self.theme = textual_theme_name(self._theme_key)

        box = self.query_one("#promptbox", PromptBox)
        box.border_subtitle = "enter send · ctrl+j newline · tab complete · up history"
        box.popup = self.query_one("#completion", CompletionPopup)
        box.load_history(load_history())
        box.focus()
        self.query_one("#contextbar", ContextBar).styles.width = "auto"
        self.query_one("#keyhints").styles.width = "1fr"

        self.transcript.add_class("only-banner")
        self._mount_scrolled(StartBanner(*self._banner_facts()))
        self._refresh_chrome()
        self._bridge.request_session_list()

        # Attached to the service, the service drains the sub-agent results, consumes the task
        # queue and runs the wake turns: none of the three starts here, or this
        # process would claim work that is the service's to deliver.
        if not getattr(self._bridge, "attached", False):
            # The classic result-notifier thread, as timers: the drain runs on the
            # bridge lane, the tasks poll on its own daemon (file IO off the UI thread).
            self.set_interval(2.5, self._bridge.drain_tick)
            # A SECOND, independent interval - deliberately not folded into the one
            # above. That one polls a shared file for finished children; this one pops
            # an in-memory heap for "something woke me". A 60-second timer must not
            # inherit the file poll's cadence, and a slow drain must not delay a wake.
            self.set_interval(1.0, self._bridge.queue_tick)
            # That lane runs this process's wake turns for its session: a background job
            # started here may promise its report (processes.background_refusal).
            from vaf.core.task_queue import declare_wake_runner
            declare_wake_runner("tui")
        threading.Thread(target=self._tasks_loop, daemon=True,
                         name="vaf-tui-tasks").start()
        self._bridge.refresh_context()
        # A resumed session's conversation belongs on screen, under the
        # banner - not behind an empty transcript that pretends a fresh start.
        self._bridge.request_transcript_replay()

        if self.exit_requested:
            self.exit()
            return
        if self._initial_message:
            self._send_user(self._initial_message)

    def on_unmount(self) -> None:
        self._tasks_stop.set()
        # While this thread is alive and the loop is still open. bridge.shutdown()
        # runs only after app.run() returned, which is too late to stop a drain
        # closure already sitting in the lane's queue.
        self._bridge.begin_stopping()
        if not getattr(self._bridge, "attached", False):
            from vaf.core.task_queue import withdraw_wake_runner
            withdraw_wake_runner("tui")

    def _tasks_loop(self) -> None:
        maint_was_active = False
        while not self._tasks_stop.wait(1.5):
            entries = self._bridge.tasks_snapshot()
            try:
                self.call_from_thread(
                    self.query_one("#tasksline", TasksLine).set_tasks, entries)
            except Exception:
                return                        # the app is gone; so is the poll
            # Machine-level maintenance (memory re-embed): announce start and
            # finish as notifications, counts only. Deliberately NOT a percent
            # bar (see the deletion note in widgets.py) - though unlike a
            # sub-agent run this job HAS an honest total, the counts style
            # keeps the TUI's one progress language.
            try:
                from vaf.core.maintenance_state import MAINTENANCE
                snap = MAINTENANCE.snapshot()
                if snap["active"] and not maint_was_active:
                    self.call_from_thread(self.maintenance_changed, snap, True)
                elif maint_was_active and not snap["active"]:
                    self.call_from_thread(self.maintenance_changed, snap, False)
                maint_was_active = snap["active"]
            except Exception:
                pass

    def maintenance_changed(self, snap: dict, started: bool) -> None:
        """A machine-level job started or ended, of this process or of the service."""
        self.notify(maintenance_notice(snap, started=started), timeout=6.0)

    # helpers ------------------------------------------------------------------------
    @property
    def transcript(self) -> Transcript:
        return self.query_one("#transcript", Transcript)

    def _mount_scrolled(self, widget) -> None:
        # Chronology rule: anything mounted below the live agent bubble SEALS
        # it - the next stream chunk opens a NEW bubble at the bottom. Without
        # this, a turn's later chunks (e.g. the answer after a tool call) would
        # teleport into a bubble mounted before the tool card, and the
        # transcript would read out of order.
        if not isinstance(widget, AgentMessage) and self._live_msg is not None:
            self._live_msg.done()
            self._live_msg = None
        if not isinstance(widget, StartBanner):
            self.transcript.remove_class("only-banner")
        self.transcript.mount(widget)
        if isinstance(widget, AgentMessage):
            # The living dot sits beside the NEWEST reply only (web-UI rule):
            # activate it here, drop it from the previous host.
            if self._avatar_host is not None:
                self._avatar_host.set_avatar_visible(False)
            widget.set_avatar_visible(True)
            widget.avatar.set_state(_avatar_state(self._presence_state))
            self._avatar_host = widget

    def _banner_facts(self):
        """The rows of the start banner, and the one line that tells a user how
        to get back into an older conversation - the panel alone never said."""
        from vaf.core.config import Config

        session = self._bridge.session
        messages = len(getattr(session, "messages", []) or [])
        name = str(getattr(session, "name", "") or "") or str(session.id)[:12]
        state = "resumed" if messages else "new"

        rows = [
            ("VAF", f"Veyllo Agentic Framework {_vaf_version()}"),
            (None, None),
            ("agent", _agent_name()),
            ("session", f"{name}  ({state}"
                        + (f", {messages} messages)" if messages else ")")),
            ("id", str(session.id)),
            ("model", model_chip(BANNER_VALUE_CHARS)),
            ("time", _local_datetime()),
        ]
        if getattr(self._bridge, "attached", False):
            # The terminal runs no agent: the agent, and the model it uses, are the running
            # service's, and the model row is what the shared configuration names.
            rows.insert(2, ("mode", "attached to the VAF service"))
        hint = ("ctrl+s lists your sessions - arrows to walk, enter to load. "
                "F1 shows every key and command.")
        return rows, hint

    def _refresh_chrome(self) -> None:
        from vaf.core.config import Config
        top = self.query_one("#topbar", TopBar)
        session = self._bridge.session
        top.session_name = (getattr(session, "name", "") or str(session.id)[:12])
        top.model_chip = model_chip()
        # The same OR the runtime asks (vaf/core/speech.py is_stt_enabled).
        top.mic_on = bool(Config.get("speech_stt_enabled", False)
                          or Config.get("stt_enabled", False))

    def set_presence(self, state: str, detail: str = "") -> None:
        top = self.query_one("#topbar", TopBar)
        # Attached and the service's connection ended: `connecting` while the terminal connects
        # again, `disconnected` for good.
        top.connecting, top.disconnected = state == "connecting", state == "disconnected"
        self._bounced = self._bounced and top.connecting
        if state == "disconnected":
            state = "error"
        self._presence_state = state
        top.working = state in ("thinking", "working", "talking", "stopping")
        # A stop that is not over yet (`stop_turn` of both bridges): the bar
        # says so instead of a transcript note, which would seal the live reply's bubble.
        top.stopping = state == "stopping"
        if self._avatar_host is not None:
            self._avatar_host.avatar.set_state(_avatar_state(state))

    def set_context(self, used: int, total: int) -> None:
        """The gauge; without a `total` the figures of the chat on screen are not known."""
        self.query_one("#contextbar", ContextBar).set_usage(used, total)
        self.query_one("#statusstrip", StatusStrip).refit()

    # transcript mutations (called by TuiEvents, always on the UI thread) ------------
    def begin_agent_message(self) -> None:
        # Lazy on purpose: the bubble mounts with the FIRST chunk, not at turn
        # start - router/context narration fires before streaming, and an
        # eagerly mounted bubble would sit above it (or stay behind as an empty
        # header when the turn streams nothing).
        self._live_msg = None

    def _ensure_live_msg(self) -> AgentMessage:
        if self._live_msg is None:
            self._live_msg = AgentMessage()
            # A turn discarded by `clear` keeps its bubble UNMOUNTED: the
            # streaming path stays untouched (feed() buffers, _flush() is a
            # no-op while unmounted, no interval is ever armed), and nothing
            # paints into the transcript the user just emptied.
            if not self._muted_turn:
                self._mount_scrolled(self._live_msg)
        return self._live_msg

    def feed_agent(self, text: str) -> None:
        # No scroll here, and none anywhere else in this module: the transcript
        # anchors itself to its own bottom (see Transcript in widgets.py).
        self._ensure_live_msg().feed(text)

    def feed_think(self, text: str) -> None:
        self._ensure_live_msg().feed_think(text)

    def end_agent_message(self) -> None:
        if self._live_msg is not None:
            self._live_msg.done()
        self._live_msg = None
        # The discarded turn is over; the next one paints normally again.
        self._muted_turn = False

    def next_round(self) -> None:
        """A new generation of the same turn (`round_start`): seal the live bubble so the
        next chunk mounts a new one at the bottom. The turn is not over, so a turn the user
        discarded with `clear` stays muted."""
        if self._live_msg is not None:
            self._live_msg.done()
        self._live_msg = None

    def turn_finished(self, tools_ran: bool) -> None:
        self.end_agent_message()

    def add_event_note(self, type_name: str, message: str, style: str) -> None:
        self._mount_scrolled(EventNote(type_name, message, style))

    def add_system_note(self, text: str) -> None:
        self._mount_scrolled(SystemNote(text))

    def add_wake_message(self, text: str, kind: str = "timer") -> None:
        """What woke the agent, on its own card, before the turn it caused."""
        self._mount_scrolled(WakeMessage(text, kind))

    def add_renderable(self, obj) -> None:
        self._mount_scrolled(RenderableNote(obj))

    def add_context_note(self, status: dict) -> None:
        self._mount_scrolled(ContextNote(status))

    def session_switched(self, session_id: str, message_count: int) -> None:
        self._refresh_chrome()
        self.add_system_note(
            f"switched to session {session_id[:12]} · {message_count} messages")
        if self.query_one("#sessions", SessionsPanel).has_class("visible"):
            self._bridge.request_session_list()

    # `/export` carries the full record.
    REPLAY_CAP = REPLAY_CAP

    def replay_transcript(self, entries, fresh: bool) -> None:
        """Paint a session's conversation. `fresh` clears first (a session
        SWITCH must not leave the old conversation above the new one); the
        boot replay keeps the start banner and mounts beneath it."""
        if fresh:
            self.transcript.clear()
            self._live_msg = None
            self._avatar_host = None
            self._open_cards.clear()
        entries = list(entries or [])
        shown = entries[-self.REPLAY_CAP:]
        if len(entries) > len(shown):
            self.add_system_note(
                f"{len(entries) - len(shown)} older messages not shown - "
                f"/export <file> writes the full conversation")
        for role, text, when in shown:
            if role == "user":
                self._mount_scrolled(UserMessage(text, when=when))
            else:
                # static_text: complete content, no flush ticker - feed/done
                # against a just-scheduled mount races on_mount.
                self._mount_scrolled(AgentMessage(when=when, static_text=text))
        if fresh:
            self._close_gates_of_other_chats()

    def tool_started(self, tool: str, preview: str) -> None:
        card = ToolCard(tool, preview)
        self._open_cards.setdefault(tool, []).append(card)
        self._mount_scrolled(card)

    def tool_ended(self, tool: str, ok: bool, duration: str, output: str = "") -> None:
        cards = self._open_cards.get(tool) or []
        if cards:
            card = cards.pop(0)
            if output:
                card.set_output(output)
            card.finish(ok=ok, duration=duration)

    def show_gate(self, tool: str, reason: str, preview: str = "", notes: str = "",
                  offer_standing: bool = True, trusts_folder: bool = True,
                  folder: str = "", question: tuple = ("", "")) -> None:
        """Ask the person: one window per question (`GateScreen.question`), a newer one above an
        older one, so none is swallowed and an answer names the question that was read."""
        if any(gate.question == question for gate in self._gates):
            return                      # its chat was opened again, and it is on the screen
        screen = GateScreen(tool, reason, preview, notes, offer_standing=offer_standing,
                            trusts_folder=trusts_folder, folder=folder, question=question)
        self._gates.append(screen)

        def _answered(word) -> None:
            # Not listed any more: taken down. That can also happen between the person's key and
            # this call; the other decision holds then, and is the one the note names.
            if screen not in self._gates:
                return
            self._gates.remove(screen)
            self._bridge.answer_gate(word, question)
            self.add_system_note(f"gate: {word}")

        self.push_screen(screen, _answered)

    def _take_gates_down(self, gone) -> list:
        """Close the windows `gone(gate)` names, without an answer; returns them."""
        closed = [gate for gate in reversed(self._gates) if gone(gate)]      # the top one first
        for gate in closed:
            self._gates.remove(gate)
            gate.take_down()
        return closed

    def gate_decided(self, decision: str, gate_id: str = "") -> None:
        """A question was decided elsewhere (the web UI, the end of its wait): its window closes,
        and no other one's. Without `gate_id`: every window (the connection ended)."""
        if self._take_gates_down(lambda gate: gate_id in ("", gate.question[1])):
            self.add_system_note(f"gate: {decision}")

    def _close_gates_of_other_chats(self) -> None:
        """Another chat is on the screen: a question of the one left is not answered from here.
        Its turn goes on waiting, and the service asks again when that chat is opened."""
        shown = str(self._bridge.session.id)
        for gate in self._take_gates_down(lambda gate: gate.question[0] != shown):
            title = next((str(row.get("name") or "") for row in self._bridge.list_sessions()
                          if str(row.get("id")) == gate.question[0]), "")
            where = f'chat "{fit_line(title, 40)}"' if title else "the chat you left"
            self.add_system_note(f"The question about {gate.tool} waits in {where}, up to 5 "
                                 "minutes. Open that chat to answer it.")

    # actions ------------------------------------------------------------------------
    def action_palette(self) -> None:
        self.push_screen(PaletteScreen(), self._run_palette_choice)

    def action_settings(self) -> None:
        self.push_screen(SettingsScreen())

    def action_model(self, focus_model: bool = False) -> None:
        if self._refused("model"):
            # No switch can follow the pick now, so the picker does not ask for one (nor for an
            # API key).
            return
        self.push_screen(ModelScreen(focus_model), self._model_chosen)

    def _model_chosen(self, choice) -> None:
        """The picker's answer. Asks for the key when asked (`k`) or missing: the
        bridge refuses a keyless switch, and asking is the help."""
        if not choice:
            return
        new_pick(self)                      # an earlier one that still waits does nothing now
        from vaf.core.api_keys import ApiKeyUnavailable
        from vaf.core.config import Config
        provider, model, want_key, engine = (tuple(choice) + (None,))[:4]
        if provider == "local":
            self.choose_local_engine(engine or "llama")
            return
        try:
            stored = Config.get_api_key(provider) if provider else ""
        except ApiKeyUnavailable as exc:
            # A key store that cannot be read: raised here, on the UI thread, it ends the app.
            self.add_event_note("Provider", str(exc), "warning")
            return
        if provider and (want_key or not stored):
            def _keyed(key) -> None:
                if key is None:          # cancelled: change nothing at all
                    return
                self._bridge.apply_provider_change(provider, model, new_key=key)

            self.push_screen(ApiKeyScreen(provider, stored), _keyed)
            return
        self._bridge.apply_provider_change(provider, model)

    def ask_yes(self, question: str, on_yes, no_note: str = NOTHING_SWITCHED) -> None:
        """A question of the bridge's lane, asked before it goes on; `no_note` is what a "no"
        leaves (`screens.ask_yes`)."""
        ask_yes(self, question, on_yes, no_note)

    def setting_saved(self, key: str, value, problem: str = "") -> None:
        """What became of a setting the VAF service writes, as a toast: Settings covers the
        transcript. An open Settings shows what is stored now."""
        if problem:
            self.notify(f"{SettingsScreen.row_name(key)}: {problem}", severity="warning",
                        timeout=6.0)
        else:
            note = ""
            if key == "n_ctx":
                from vaf.core.config import Config
                note = ("the VAF service restarts the local engine with it"
                        if Config.get("provider", "local") == "local" else "for the local engine")
            self.notify(SettingsScreen.saved_toast(key, value, note),
                        timeout=4.0 if note else 1.5)
        self._relabel_settings()

    def _relabel_settings(self) -> None:
        for screen in self.screen_stack:
            if isinstance(screen, SettingsScreen):
                screen._refresh_labels()

    def off_thread(self, work, done) -> None:
        """Run `work()` on a thread of its own, then `done(answer, error)` on the app's: `error`
        is the exception it raised, None without one. An app that has ended gets no answer."""
        def _run() -> None:
            answer = error = None
            try:
                answer = work()
            except Exception as exc:
                error = exc
            back = TuiEvents()
            back.bind(self)
            back._ui(done, answer, error)
        try:
            threading.Thread(target=_run, daemon=True, name="vaf-tui-query").start()
        except Exception as exc:            # no thread left: raised here it ends the app
            done(None, exc)

    def switch_engine(self, engine: str, model=None, gpu_share=None, *,
                      make_local: bool = False, state=None, after=None) -> None:
        """The engine switch with its question (`screens.switch_engine`)."""
        switch_engine(self, engine, model=model, gpu_share=gpu_share,
                      make_local=make_local, state=state, after=after)

    def choose_local_engine(self, engine: str, *, from_settings: bool = False,
                            state=None, after=None) -> None:
        """Run the main chat on this machine's `engine` (`screens.choose_local_engine`)."""
        choose_local_engine(self, engine, from_settings=from_settings, state=state,
                            after=after)

    def action_history(self) -> None:
        self.push_screen(HistoryScreen(self._bridge.history))

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    async def on_event(self, event) -> None:
        # Read before the key goes on: the screen's own esc clears a mouse selection
        # (`Screen._key_escape`) and lets the key reach the app's binding, so by the time
        # `action_interrupt_turn` runs the selection is gone. That press was the selection's.
        # Read on the key's way in only: it comes back here forwarded, selection cleared.
        if (isinstance(event, events.Key) and event.key == "escape"
                and not event.is_forwarded):
            try:
                screen = self.screen
            except Exception:                     # no screen at all (teardown)
                screen = None
            self._esc_had_selection = bool(getattr(screen, "selections", None))
        await super().on_event(event)

    def action_interrupt_turn(self) -> None:
        """esc on the main screen: stop the reply being written, silently when none is. A
        press that cleared a text selection only cleared it."""
        if getattr(self, "_esc_had_selection", False):
            self._esc_had_selection = False
            return
        self._bridge.stop_turn(from_key=True)

    def action_voice(self) -> None:
        """`l`: the classic listen flow - overlay up, capture on the bridge's
        listen thread, the transcript sent as a turn. Escape cancels the
        CAPTURE through the bridge, not only the view."""
        if isinstance(self.screen, VoiceScreen):
            return                      # one capture at a time; esc cancels

        def _closed(_result) -> None:
            self._bridge.cancel_listen()

        self.push_screen(VoiceScreen(), _closed)
        self._bridge.listen_voice()

    def voice_level(self, phase: str, energy: float, threshold: float) -> None:
        if isinstance(self.screen, VoiceScreen):
            self.screen.set_state(phase, energy, threshold)

    def voice_done(self, text, note: str) -> None:
        """Close the overlay and route the transcript.

        Through `_send_user` - the SAME path a typed message takes - so the
        turn gets its "You" bubble and its history entry; the bridge
        deliberately does not submit (a lane-side submit streamed an answer
        into a transcript with no visible question). With `ux_voice_review`
        on, the transcript lands in the input box instead: read, fix what the
        transcription misheard, enter sends - escape or editing it away costs
        nothing, which is the whole point of reviewing.
        """
        if isinstance(self.screen, VoiceScreen):
            self.screen.dismiss("")
        if text:
            from vaf.core.config import Config
            if Config.get("ux_voice_review", False):
                box = self.query_one("#promptbox", PromptBox)
                box.text = text
                box.focus()
                self.add_system_note("heard - edit if needed, enter sends")
            else:
                self._send_user(text)
            return
        if note and note != "cancelled":
            self.add_event_note("Voice", note, "warning")

    def action_toggle_sessions(self) -> None:
        panel = self.query_one("#sessions", SessionsPanel)
        panel.toggle_class("visible")
        if panel.has_class("visible"):
            # Listing globs and json-loads up to 20 session files; that belongs
            # on the lane, not on the thread that has to stay responsive.
            self._bridge.request_session_list()
            panel.focus_list()
        else:
            self.query_one("#promptbox", PromptBox).focus()

    def show_session_list(self, sessions) -> None:
        panel = self.query_one("#sessions", SessionsPanel)
        panel.refresh_sessions(sessions, str(self._bridge.session.id))
        if panel.has_class("visible"):
            panel.focus_list()

    def action_next_theme(self) -> None:
        """Cycle themes for THIS SESSION - browsing is not choosing.

        This used to persist on every press, and it burned the same person
        twice: looking through the list rewrites the startup default with each
        step, and whoever walks it once ends on the LAST entry - matrix, which
        reads as a plain green terminal, so the next `vaf run` looked like the
        VAF theme was gone entirely. The classic lane never persisted here
        (`theme <name>` in run.py sets only the process cache; the config was
        written by `vaf settings` alone) - this restores that contract.
        Saving a theme is the Settings > Theme row, a deliberate selection.
        """
        idx = (THEME_ORDER.index(self._theme_key) + 1) % len(THEME_ORDER)
        self._apply_session_theme(THEME_ORDER[idx])

    @on(PromptBox.Changed)
    def _prompt_changed(self, event) -> None:
        """One place recomputes both affordances: the inline ghost suggestion
        and the completion menu. Cheap enough to run per keystroke - the
        suggester is an in-memory lookup and `complete()` only touches the
        filesystem for an `@` token."""
        box = event.text_area       # the input box: the app has no other text area
        before = box._text_before_cursor()
        try:
            box.suggestion = self._suggester.suggest(before) or ""
        except Exception:
            box.suggestion = ""
        popup = next(iter(self.query("#completion")), None)
        if popup is None:
            return      # the app is ending: the last change can arrive after its widgets went
        if before.startswith("/") or "@" in before:
            from vaf.cli.completion import complete
            popup.open_with(complete(before))
        elif popup.is_open:
            popup.close()

    @on(SessionsPanel.RoomSelected)
    def _room_picked(self, event: SessionsPanel.RoomSelected) -> None:
        """A room was picked in the panel: show it, do not load it.

        Routed through the same handler `/room <id>` uses, so there is one way to
        render a room and not two that drift. The live conversation stays where it
        was - a room is a read-only view, not a place the prompt box writes into.

        Deliberate boundary: this is a one-shot replay with no refresh loop, so the
        typing signal the web derives (Room.activity + the runner's turn marker)
        has nothing to ride on here. Building a poll for ONE indicator would be the
        tail wagging the view; the day this panel goes live-updating, the signal is
        one call away.
        """
        self.query_one("#sessions", SessionsPanel).remove_class("visible")
        self.query_one("#promptbox", PromptBox).focus()
        if event.room_id:
            self._cmd_room([event.room_id])

    @on(SessionsPanel.AppRoomSelected)
    def _app_room_picked(self, _event) -> None:
        """The Veyllo App room was picked: a one-shot replay of its lines, with the speaker of
        each, like an agent room. Nothing is loaded; the live conversation stays."""
        self.query_one("#sessions", SessionsPanel).remove_class("visible")
        self.query_one("#promptbox", PromptBox).focus()
        self._show_app_room()

    def _show_app_room(self) -> None:
        from vaf.cli.tui_app.widgets import PeerMessage
        try:
            from vaf.core.app_link import room
            from vaf.core.config import get_local_admin_scope_id, get_local_admin_username
            scope = str(get_local_admin_scope_id() or "")
            username = str(get_local_admin_username() or "")
            # The account's name, so VAF's agent shows under its persona name as in the web UI.
            lines = room.transcript(scope, username)
            header = _app_room_header(room.agent_label(username), room.handle(username),
                                      bool(room.state(scope).get("can_write")))
        except Exception:
            self.add_event_note("Veyllo App", "the room cannot be read right now; try again "
                                "in a moment, or open it in the web UI", "warning")
            return
        if not lines:
            self.add_system_note(f"Veyllo App: nothing written yet. {header}")
            return
        self.add_system_note(f"Veyllo App - {len(lines)} lines. {header}")
        for line in lines[-self.REPLAY_CAP:]:
            if line.get("kind") == "note":
                # A timer, a background command, a sent draft, a confirmation: nobody's words,
                # so a system note and never a line under a speaker.
                self.add_system_note(f"Veyllo App: {line['text']} ({_room_clock(line.get('ts'))})")
                continue
            text = line["text"]
            if line.get("code") == "turn_failed":
                text = _APP_ROOM_TEXT["appRoomTurnFailed"].format(name=line["label"])
            self._mount_scrolled(PeerMessage(
                line["label"] or "VAF", text, badge=_app_room_badge(line),
                kind=line.get("kind") or "say", when=_room_clock(line.get("ts"))))

    @on(SessionsPanel.Selected)
    def _session_picked(self, event: SessionsPanel.Selected) -> None:
        panel = self.query_one("#sessions", SessionsPanel)
        panel.remove_class("visible")
        self.query_one("#promptbox", PromptBox).focus()
        if event.session_id and event.session_id != str(self._bridge.session.id):
            self._bridge.load_session(event.session_id)

    @on(SessionsPanel.NewRequested)
    def _session_new_requested(self, _event) -> None:
        self.query_one("#sessions", SessionsPanel).remove_class("visible")
        self.query_one("#promptbox", PromptBox).focus()
        self._bridge.new_session()

    @on(SessionsPanel.RenameRequested)
    def _session_rename_requested(self, event) -> None:
        sid, name = event.session_id, event.name

        def _entered(value) -> None:
            if value:
                self._bridge.rename_session(sid, value)

        # On TOP of the open panel - the list stays where the user was.
        self.push_screen(RenameScreen(name), _entered)

    @on(SessionsPanel.DeleteRequested)
    def _session_delete_requested(self, event) -> None:
        sid = event.session_id
        label = event.name or sid[:12]

        def _answered(yes) -> None:
            if yes:
                self._bridge.delete_session(sid)

        self.push_screen(
            ConfirmScreen(f"Delete session {label}? The file is removed."),
            _answered)

    def chrome_changed(self) -> None:
        """What the main chat runs on may have changed: the top bar, and an open Settings."""
        self._refresh_chrome()
        self._relabel_settings()

    @on(SettingsChanged)
    def _settings_changed(self, _msg: SettingsChanged) -> None:
        self._refresh_chrome()

    # commands -----------------------------------------------------------------------
    def _handlers(self) -> dict:
        """word -> callable(args). The registry decides WHICH words exist and
        where they run; this maps them to what the app actually does."""
        return {
            "help": lambda a: self.action_help(),
            "settings": lambda a: self.action_settings(),
            "model": lambda a: self.action_model(),
            "theme": self._cmd_theme,
            "history": lambda a: self.action_history(),
            "sessions": lambda a: self.action_toggle_sessions(),
            "session": self._cmd_session,
            "tools": lambda a: self.action_tools(),
            "context": lambda a: self._bridge.show_context(),
            "clear": self._cmd_clear,
            "undo": lambda a: self._bridge.undo_last_change(),
            "restore": lambda a: self._bridge.restore_context(),
            "export": self._cmd_export,
            "room": self._cmd_room,
            "listen": lambda a: self.action_voice(),
            "halt": lambda a: self._bridge.stop_speech(),
            "interrupt": lambda a: self._bridge.stop_turn(),
            "restart": lambda a: self._request_restart(),
            "repair": lambda a: self._bridge.repair_stack(),
            "exit": lambda a: self.exit(),
        }

    def _run_palette_choice(self, choice) -> None:
        """The palette hands back a `/word`; route it the same way a typed one
        goes, so there is no second dispatch path to keep in step."""
        if not choice:
            return
        parsed = parse(str(choice))
        if parsed.command is not None:
            self.run_command(parsed)

    def _refused(self, word: str) -> bool:
        """Whether the bridge cannot do this command now; its reason is said. The
        in-process bridge refuses `model` only."""
        reason = self._bridge.command_refusal(word)
        if reason:
            self.add_system_note(reason)
        return bool(reason)

    def run_command(self, parsed) -> None:
        """Execute one parsed command, asking first when it says to."""
        cmd = parsed.command
        handler = self._handlers().get(cmd.word)
        if handler is None:                       # registry grew a word we forgot
            self.add_event_note("Command", f"/{cmd.word} is not wired here", "warning")
            return
        if self._refused(cmd.word):
            # The reason comes before a "queued" line or a confirmation question that would
            # promise something that does not happen.
            return
        if (cmd.lane == "agent" and self._bridge.busy
                and not getattr(self._bridge, "attached", False)):
            # Attached, no command waits for a turn: the service runs the agent.
            self.add_system_note(f"/{cmd.word}: queued, runs after the current turn")
        if cmd.confirm:
            self.push_screen(ConfirmScreen(self._bridge.command_question(cmd.word)
                                           or cmd.confirm),
                             lambda yes: handler(parsed.args) if yes else None)
        else:
            handler(parsed.args)

    def _cmd_room(self, args) -> None:
        """Paint an agent room as a group chat, or list the rooms with no argument.

        A room is NOT a session: it has many writers and no single history to load, so
        it is painted into the transcript as a read-only view rather than switched to.
        The live conversation stays where it was.
        """
        from vaf.cli.tui_app.widgets import PeerMessage
        try:
            from vaf.core.config import get_local_admin_scope_id
            from vaf import Room, describe_room_entry as describe, joined_rooms, unread_counts
            from vaf import StoreError, UnsafeName
        except Exception as exc:                      # pragma: no cover - import guard
            self.add_event_note("Rooms", f"not available: {exc}", "warning")
            return

        key = str(get_local_admin_scope_id() or "local")
        if not args:
            rooms = joined_rooms(key)
            if not rooms:
                self.add_system_note("No agent rooms yet - `vaf a2a create` opens one")
                return
            pending = unread_counts(key)
            lines = [f"{room.room_id} ({room.kind}) as {identity.role}"
                     f"{f' - {pending[room.room_id]} unread' if pending.get(room.room_id) else ''}"
                     for room, identity in rooms]
            self.add_system_note("Rooms: " + " | ".join(lines))
            return

        room_id = str(args[0])
        try:
            room = Room.open(room_id)
        except (StoreError, UnsafeName):
            self.add_event_note("Rooms", f"no room {room_id!r} on this machine", "warning")
            return

        # Invited but not in: the door is shown, the transcript is not. This console
        # is the machine owner's and could read the store, which is exactly why the
        # rule is stated here rather than relied on: an invitation answered by
        # reading is not an invitation.
        try:
            from vaf import participant_key
            waiting = room.invitation_for(key)
            if waiting and room.identity_for(participant_key("cli", key)) is None:
                self.add_system_note(
                    f"{waiting.get('minted_by_label') or 'A member'} invited you into "
                    f"{room_id} ({room.kind}). Accept with `vaf a2a accept {room_id}` "
                    f"or decline with `vaf a2a decline {room_id}`.")
                return
        except Exception:
            pass
        rows = room.transcript()
        if not rows:
            self.add_system_note(f"{room_id} is empty")
            return
        self.add_system_note(
            f"{room_id} ({room.kind}{', closed' if room.closed else ''}) - "
            f"{len(rows)} messages")
        # The task board, derived like everything else about a room (Room.tasks):
        # a directive, or anything a report chain answers. Shown as notes above the
        # replay so "what is in flight here" is readable without scrolling the talk.
        try:
            board = room.tasks()
        except Exception:
            board = []
        for task in board:
            arrow = f" -> {task['assignee_label']}" if task["assignee_label"] else ""
            self.add_system_note(
                f"[{task['status']}] {task['title']} "
                f"({task['requester_label']}{arrow})")
        # The workers running locally, from the same IPC list the chat's tasks line
        # reads. Unfiltered on purpose and safe HERE: this terminal is the machine
        # owner's console (whoever runs it runs `vaf`), unlike the web payload,
        # which filters the same list per viewer. Types and states only, no task
        # text - the cheap way to keep that sentence true forever.
        try:
            from vaf.core.subagent_ipc import get_ipc
            running = get_ipc().get_active_tasks(None)
            if running:
                self.add_system_note(
                    "Your agent's workers: " + ", ".join(
                        f"{getattr(t, 'agent_type', 'worker')} [{getattr(t, 'status', '?')}]"
                        for t in running[:6]))
        except Exception:
            pass
        for entry in rows[-self.REPLAY_CAP:]:
            text = describe(entry)
            self._mount_scrolled(PeerMessage(
                entry["label"], text, badge=entry["role"], kind=entry["kind"],
                when=_room_clock(entry["ts"]),
            ))

    def _cmd_theme(self, args) -> None:
        if not args:
            self.action_next_theme()
            return
        name = args[0].lower()
        if name not in THEME_ORDER:
            self.add_event_note(
                "Theme", f"unknown theme {name!r} - have: "
                         + ", ".join(THEME_ORDER), "warning")
            return
        self._apply_session_theme(name)

    def _apply_session_theme(self, key: str) -> None:
        """One theme for this session, on all three surfaces that must agree:
        the app key (get_css_variables + the `t` cycle count), Textual's
        stylesheet, and the per-process ThemeManager cache (which the settings
        marker and every classic renderer read). NO config write - see
        action_next_theme for why browsing must not choose."""
        from vaf.cli.themes import ThemeManager
        self._theme_key = key
        ThemeManager.set_theme(key)
        self.theme = textual_theme_name(key)
        self.notify(f"theme: {key} - this session; Settings › Theme saves it",
                    timeout=2.5)

    def _cmd_session(self, args) -> None:
        if not args:
            self.action_toggle_sessions()
            return
        word = str(args[0]).lower()
        # The classic lane had `session list` and `session current`; treating
        # them as IDs sent both into a red "cannot load" note.
        if word == "list":
            panel = self.query_one("#sessions", SessionsPanel)
            if not panel.has_class("visible"):
                self.action_toggle_sessions()      # open, never close
            else:
                self._bridge.request_session_list()
                panel.focus_list()
            return
        if word == "current":
            self._bridge.describe_session()
            return
        if word == "new":
            self._bridge.new_session()
            return
        if word == "rename":
            rest = " ".join(str(a) for a in args[1:]).strip()
            if not rest:
                self.add_event_note("Command",
                                    "usage: /session rename <new name>",
                                    "warning")
                return
            self._bridge.rename_session(str(self._bridge.session.id), rest)
            return
        self._bridge.load_session(args[0])

    def _cmd_export(self, args) -> None:
        if not args:
            # The classic contract: no default filename, an honest usage line.
            self.add_event_note("Export", "usage: /export <file>", "warning")
            return
        self._bridge.export_session(args[0])

    def _cmd_clear(self, args) -> None:
        if getattr(self._bridge, "attached", False):
            # A new chat, painted when the service has opened it. Nothing is emptied here: a
            # switch that is refused would leave an empty screen over an unchanged chat.
            self._bridge.clear_conversation()
            return
        # The transcript goes NOW (the user asked for it); the agent-side reset
        # is queued on the lane and confirms itself when it lands.
        self.transcript.clear()
        self._live_msg = None
        self._avatar_host = None
        # A turn that is STILL STREAMING belongs to the conversation the user
        # just discarded: without this its remaining chunks mount a fresh reply
        # into the empty transcript, with no visible question above it and a
        # history that `clear_conversation` deletes moments later. Same shape as
        # the voice round's missing "You" bubble - an answer nobody can see the
        # question for. Chunks are dropped until the next turn starts.
        # Only when one comes: the end of a reply lifts this, so with none the next message's
        # reply would stay hidden. A message that waits is still answered, before the reset.
        running = self._bridge.turn_running
        self._muted_turn = running or self._bridge.busy
        if running:
            self.add_system_note("cleared - the reply still running was discarded")
        elif self._muted_turn:
            self.add_system_note("cleared - the reply to your waiting message will be discarded")
        self._bridge.clear_conversation()

    def action_tools(self) -> None:
        self._bridge.show_tools()

    def show_tools(self, rows) -> None:
        self.push_screen(ToolsScreen(rows))

    def _request_restart(self) -> None:
        """Exec only AFTER the screen is released - see run_tui's finally."""
        self._restart_requested = True
        self.exit()

    # input --------------------------------------------------------------------------
    @on(PromptBox.Submitted)
    def _submitted(self, event: PromptBox.Submitted) -> None:
        # The classic loop's unconditional barge-in, BEFORE any parsing: TTS is
        # asynchronous and routinely outlives the turn that produced it, so any
        # submitted input - a message, /help, even a typo - silences running
        # speech. Quiet on purpose; only the explicit `halt` narrates.
        self._bridge.stop_speech(announce=False)
        parsed = parse(event.text)
        if parsed.command is not None:
            self.run_command(parsed)
            return
        if parsed.unknown_word:
            # A /slash form NEVER reaches the model. Inline rather than a toast:
            # a command that did not run belongs in the conversation record.
            hint = suggest(parsed.unknown_word)
            extra = f" - did you mean /{hint[0]}?" if hint else ""
            self.add_event_note(
                "Command", f"unknown: /{parsed.unknown_word}{extra} "
                           f"(F1 lists everything)", "warning")
            return
        self._send_user(event.text)

    def _send_user(self, text: str) -> None:
        refusal = getattr(self._bridge, "send_refusal", None)
        reason = refusal() if callable(refusal) else ""
        if reason:
            # Attached and the message cannot go out (the connection ended, a chat is still
            # opening): it is not shown as sent.
            self._unsent(text, reason)
            return
        # The same two stores the classic prompt writes: the shared history file
        # and the learned corpus (whose save is debounced, so this is free). Attached,
        # the service learns the line it is sent.
        try:
            append_history(text)
            self._suggester.add_to_history(
                text, learn=not getattr(self._bridge, "attached", False))
        except Exception:
            pass
        box = self.query_one("#promptbox", PromptBox)
        if text not in box._history[:1]:
            box.remember(text)          # not typed there: the message of the start, or spoken
        bubble = UserMessage(text)
        self._mount_scrolled(bubble)
        # A turn nobody started can be running (a fired timer). Without this the
        # message gets a sealed bubble, a reply that is not its own, and no
        # explanation. Same sentence the slash-command path already prints, said once the
        # message is on its way (a message that did not go out is queued nowhere).
        queued = self._bridge.busy
        if self._bridge.submit_turn(text) is False:
            # The frame did not go out (the connection ended between the check above and
            # the send, another chat opened meanwhile; the bridge said which): the bubble
            # goes, the text comes back. Nothing of the bridge's lane can run in between, the
            # UI thread is this one.
            bubble.remove()
            self._unsent(text, "")
            return
        if queued:
            self.add_system_note("queued, runs after the current turn")

    def _unsent(self, text: str, reason: str) -> None:
        """A message that was not sent: back into the input box when the box is empty, and
        said either way. A box the person typed into again keeps what they typed. While the
        terminal connects again, that a message is back is said once: the next enter only brings
        the text back."""
        from vaf.cli.tui_app.service_bridge import BACK_IN_BOX, NOT_SENT
        box = self.query_one("#promptbox", PromptBox)
        restored = not box.text.strip()
        if restored:
            box.text = text
        connecting = self.query_one("#topbar", TopBar).connecting
        if restored and connecting and self._bounced:
            return
        self._bounced = connecting
        self.add_system_note(" ".join(part for part in (
            reason, BACK_IN_BOX if restored else NOT_SENT) if part))


def _exec_restart(chat: str = "") -> None:
    """Replace this process with a fresh `vaf run`, which opens `chat` again when one is given.

    The re-exec is the classic lane's, `vaf.cli.reexec.reexec`, which starts
    again what was started (`python -m vaf.main`, the console script, a
    wrapper package's `python -m`). There is no frontend process to stop:
    the backend serves the web interface itself.
    """
    from vaf.cli.ui import UI as _UI
    try:
        from vaf.cli.reexec import reexec
        reexec(chat)
    except Exception as exc:
        _UI.error(f"Restart failed: {exc}")


def run_tui(message: str = None, theme: str = None, session_id: str = None,
            verbose: bool = False, attach: bool = False, *, service=None,
            new_if_missing: bool = False, start_notes=()) -> None:
    """Boot the agent classically (plain terminal), then hand the screen to the
    app; tear the listeners down in the reverse order on the way out. The app hears VAF's
    narration as a listener of the event port (`new_log`), and app mode keeps the terminal
    printer off the screen it owns.

    `start_notes`: sentences for the transcript, below the opened conversation.

    `attach` (`vaf run` while the service runs): no agent in this process. The bridge is a client
    of the service's `/ws` (`service_bridge.boot_service_bridge`), and the signals that end a
    terminal end the app through its teardown (`service_bridge.exit_on_signals`). The service's
    narration arrives as `new_log` frames of its own process; the listener of this process's
    event port hears what the terminal does itself (a microphone that does not open), so no
    line appears twice. `service` and `new_if_missing` are the boot's; it raises
    `AttachRefused` when it cannot attach, before the app takes the screen."""
    if attach:
        from vaf.cli.tui_app.service_bridge import exit_on_signals
        with exit_on_signals() as guard:
            _run_tui(message, theme, session_id, verbose, start_notes, guard,
                     service=service, new_if_missing=new_if_missing)
    else:
        _run_tui(message, theme, session_id, verbose, start_notes, None)


def _run_tui(message, theme, session_id, verbose, start_notes, guard, **boot) -> None:
    from vaf import add_event_listener, remove_event_listener
    from vaf.cli.tui import UI

    theme_key = initial_theme_key(theme)
    # Seed the per-process theme cache the same way the modern lane does
    # (`_run_modern` in run.py). Without it a `--theme` flag reaches the app
    # but not the readers of ThemeManager.current(): the settings overlay would
    # mark a different row than the colors on screen.
    ThemeManager.set_theme(theme_key)
    events = TuiEvents()
    bridge = app = None
    listening = False
    # One try for everything after the boot: an attached bridge's token ends on every way
    # out, a signal (`exit_on_signals`) or a failure in the app's build included.
    try:
        if guard is not None:
            from vaf.cli.tui_app.service_bridge import boot_service_bridge
            bridge = boot_service_bridge(events, theme_key, session_id, guard=guard, **boot)
        else:
            from vaf.cli.tui_app.agent_bridge import boot_bridge
            bridge = boot_bridge(events, theme_key, session_id, verbose)
        if start_notes:
            bridge.start_notes = [*start_notes, *bridge.start_notes]
        try:
            app = VafApp(bridge, theme_key=theme_key, initial_message=message)
        except BaseException:
            if guard is None:
                bridge = None           # in process: no teardown for an app never built
            raise
        if guard is not None:
            guard.app = app
        events.bind(app)
        add_event_listener(bridge.on_console_event)
        listening = True
        UI.set_app_mode(True)
        if guard is None or not guard.signalled:
            app.run()
    finally:
        if guard is not None:
            # From here a signal is only recorded, and the token's end and the wait for the
            # store's work after it share one `EXIT_WAIT_S`.
            guard.stopping = True
            if guard.stopping_at is None:
                guard.stopping_at = time.monotonic()
            bridge = bridge or guard.bridge
        UI.set_app_mode(False)
        if listening:
            remove_event_listener(bridge.on_console_event)
        if app is not None:
            try:
                app._suggester.flush()      # the debounced save must not be lost
            except Exception:
                pass
        if bridge is not None:
            bridge.shutdown()
            # Now that the alternate screen is gone, the plain terminal can carry
            # the session id and the way back - the classic lane printed the same
            # thing, just with a blocking question in front of it.
            if getattr(bridge, "farewell", ""):
                print(bridge.farewell)

    # ONLY here, with the alternate screen released and the tty restored:
    # exec'ing from inside the app would hand the new process a raw terminal.
    if getattr(app, "_restart_requested", False):
        _exec_restart(getattr(bridge, "restart_chat", ""))
