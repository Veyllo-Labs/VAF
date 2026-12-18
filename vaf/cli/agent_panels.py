# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's terminal panels of the research agent and the librarian, painted from their live views.

The two agents paint nothing themselves. They publish what a screen needs on the event port
(``vaf.core.agent_events``), and this module is a listener of it, registered once when it is
imported (``vaf.main.main()`` imports it at the one entry every lane passes, next to the
narration printer of ``vaf.cli.tui``). It reads the wire as it is, the frames VAF's web
interface sends to a chat's browsers:

* ``research_state`` (``topic``, ``stage``, ``sections`` of ``title``, ``status``, ``words``,
  ``targetWords``, and ``loop``) opens the research panel on its first non-final frame and
  closes it on the last one (stage ``Completed``, or ``Stopped`` for a run that ended early).
  The panel shows the header, the time of the last frame, the loop, the stage, the section
  being worked on with its word bar, and a log of the last 14 lines.
* ``new_log`` (``vaf.core.narration``) is a line of that log while the panel is open. The
  narration printer stays silent for that time (``vaf.cli.tui._terminal_free``), so a line is
  shown once.
* ``librarian_state`` with stage ``scanning``, which a librarian run publishes once at its
  start, prints the librarian's header; a window that printed it already does not print it
  twice. A run that raised before its ``done`` frame leaves nothing behind for the next one.

A panel opens only where the terminal is this process's own (``terminal_is_ours``): a tty,
not ``VAF_NONINTERACTIVE`` and not while a full-screen app owns the screen. So it shows in a
sub-agent window, a workflow terminal, the prompt lanes with spawning off and an
application's own terminal, and never in the server, the tray, a piped child or the terminal
app. ``vaf subagent run`` opens the panel of its window itself (``research_window``,
``librarian_window``), so the window shows it from the start.

Named boundaries, so nobody looks for them elsewhere:

* A run without a chat publishes no live view (``progress.StatePublisher`` refuses a view
  without an address), and the classic prompt lane binds none. Such a run shows its
  narration lines and no panel; a window it spawned shows the header and the log, without
  the section, the stage and the loop.
* One panel per process. Two research runs at once in one process share it, and the first
  one to finish closes it.
* Research runs nested inline (``repair_report`` with spawning off) leave one finished panel
  each on the terminal, which is what ``transient=False`` keeps.
* A panel opened by a frame closes on the run's final frame, which the run publishes on every
  way out. Should it never come, the panel ends once nothing reached it (no frame, no line)
  for longer than the research tool's own budget (``bounded_run.tool_budget_seconds``), so
  a lost frame cannot keep the narration printer silent for the rest of the process. A
  window's panel closes with its window.

The coder still paints its own panel (``vaf.tools.coder.CoderTUI``).
"""
import os
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from vaf import add_event_listener
from vaf.cli.tui import UI, _StaticHeader, narration_capped

LOG_LINES = 14
# The most section entries a frame is read for: the research agent plans 6 to 8, and the
# bound keeps the work per frame linear in something small.
SECTIONS_READ = 200
# The largest count shown. A bigger int from the wire would overflow the word bar's float
# division (10**400) or Python's int-to-text limit (10**5000) on Rich's refresh thread.
COUNT_CAP = 10**9
_BAR_WIDTH = 28
FINAL_STAGES = frozenset({"Completed", "Stopped"})
_ACTIVE = ("searching", "writing")
_ENDED = ("done", "error")


def terminal_is_ours(*, console=None, stdout=None) -> bool:
    """May a panel be drawn on this process's terminal now? Not with ``VAF_NONINTERACTIVE``
    (a piped child), not without a tty, not on a console that is no terminal or a Jupyter
    one, and not while a full-screen app owns the screen (``UI.app_mode_active``: the tty and
    the console both say yes under it, and a panel there shreds the app's display).
    ``console`` defaults to ``UI.console`` and ``stdout`` to ``sys.stdout``, both read at each
    call."""
    if os.environ.get("VAF_NONINTERACTIVE", "").strip().lower() in ("1", "true", "yes"):
        return False
    stdout = sys.stdout if stdout is None else stdout
    try:
        if not stdout.isatty():
            return False
    except Exception:
        return False
    console = UI.console if console is None else console
    return (bool(console.is_terminal) and not console.is_jupyter
            and not UI.app_mode_active())


def _count(value) -> int:
    """A count from the wire: an int from 0 to ``COUNT_CAP``, or 0 for anything that is not one."""
    try:
        return min(max(0, int(value)), COUNT_CAP)
    except Exception:
        return 0


def _line(value) -> str:
    """A string from the wire as one capped line; "" for anything that is not a string."""
    if not isinstance(value, str):
        return ""
    return narration_capped(" ".join(value.splitlines()))


def _clock(timestamp) -> str:
    """``HH:MM:SS`` of a narration entry's ISO timestamp, or of now."""
    if isinstance(timestamp, str) and len(timestamp) <= 64:
        try:
            return datetime.fromisoformat(timestamp).strftime("%H:%M:%S")
        except ValueError:
            pass
    return time.strftime("%H:%M:%S")


class ResearchPanel:
    """The research run's panel, built from ``research_state`` frames and ``new_log`` lines.
    Rich renders it through ``__rich__`` at every refresh of its ``Live``."""

    def __init__(self, *, seed_start: bool = True):
        self._lock = threading.RLock()
        self._header = _StaticHeader("Collaboration Mode Active", "Main Agt", "Researcher")
        self._opened = time.time()
        self.last_update = self._opened
        self._last_activity = time.monotonic()
        self._stage = ""
        self._loop = 0
        self._sections: list = []      # (title, status, words, targetWords)
        self._logs: list = []
        # A panel a frame opened missed the run's "Starting research" line, which the printer
        # showed before the panel was up; it writes its own. A window's panel was up first
        # and hears that line, so it writes none.
        self._seeded = not seed_start

    def apply_state(self, data) -> None:
        """Take one ``research_state`` frame. A malformed field reads as empty, never raises."""
        if not isinstance(data, dict):
            return
        sections = []
        raw = data.get("sections")
        if isinstance(raw, list):
            for entry in raw[:SECTIONS_READ]:
                if isinstance(entry, dict):
                    sections.append((_line(entry.get("title")), _line(entry.get("status")),
                                     _count(entry.get("words")),
                                     _count(entry.get("targetWords"))))
        topic = _line(data.get("topic"))
        with self._lock:
            self.last_update = time.time()
            self._last_activity = time.monotonic()
            self._stage = _line(data.get("stage"))
            self._loop = _count(data.get("loop"))
            self._sections = sections
            if topic and not self._seeded:
                # The run's first line, as the agent's own panel used to write it.
                self._seeded = True
                self._logs.insert(0, f"{time.strftime('%H:%M:%S', time.localtime(self._opened))}"
                                     f" {narration_capped('Start: ' + topic)}")
                del self._logs[:-LOG_LINES]

    def add_line(self, entry) -> None:
        """One ``new_log`` entry as a log line, ``HH:MM:SS message``, cut like the printer cuts."""
        if not isinstance(entry, dict):
            return
        message = entry.get("message")
        try:
            text = narration_capped(" ".join(("" if message is None else str(message)).splitlines()))
        except Exception:
            return
        line = f"{_clock(entry.get('timestamp'))} {text}"
        with self._lock:
            self._last_activity = time.monotonic()
            self._logs.append(line)
            del self._logs[:-LOG_LINES]

    def idle_seconds(self) -> float:
        """Seconds since the last frame or line reached the panel."""
        with self._lock:
            return time.monotonic() - self._last_activity

    def log_lines(self) -> list:
        with self._lock:
            return list(self._logs)

    def current_section(self):
        """``(i, n, title, words, target)`` of the section being worked on: the first one
        searching or writing, else the last one done or failed; None before any."""
        with self._lock:
            sections = self._sections
            pick = next((i for i, s in enumerate(sections) if s[1] in _ACTIVE), None)
            if pick is None:
                pick = next((i for i in range(len(sections) - 1, -1, -1)
                             if sections[i][1] in _ENDED), None)
            if pick is None:
                return None
            title, _status, words, target = sections[pick]
            return pick + 1, len(sections), title, words, target

    def render(self) -> Group:
        with self._lock:
            status = Text()
            status.append("Last Update: " + time.strftime("%H:%M:%S",
                                                          time.localtime(self.last_update)),
                          style="dim")
            status.append("  │  ", style="dim")
            status.append(f"Loop: {self._loop}", style="dim")
            status.append("  │  ", style="dim")
            status.append(self._stage or "Working...", style="white")

            current = self.current_section()
            section = Text()
            words, target = 0, 0
            if current is not None:
                index, total, title, words, target = current
                section.append(f"Section {index}/{total}: ", style="cyan")
                section.append(title or "-", style="white")
            else:
                section.append("Section: -", style="dim")

            word_line = Text()
            if target > 0:
                filled = int(min(1.0, words / target) * _BAR_WIDTH)
                word_line.append("Words: ", style="dim")
                word_line.append("●" * filled + "○" * (_BAR_WIDTH - filled),
                                 style="green" if words >= target else "yellow")
                word_line.append(f"  {words} / min {target}", style="dim")
            else:
                word_line.append("Words: (n/a)", style="dim")

            color, border = self._header.text_color, self._header.border_color
            # The lines carry section titles a model chose and search errors: text, never markup.
            log_panel = Panel(Text("\n".join(self._logs) if self._logs else "…"),
                              title=f"[bold {color}]Research Log[/bold {color}]",
                              border_style=border, padding=(0, 1))
            return Group(self._header, status, section, word_line, log_panel)

    def __rich__(self) -> Group:
        return self.render()


# The one open panel of this process, (panel, live, seconds of silence after which it ends or
# None), and whether a window printed the librarian header that its run's `scanning` frame
# would print again. Written under the lock; `panel_open` reads the reference without it.
_lock = threading.Lock()
_open = None
_librarian_pending = False


def _stale_after():
    """The research tool's own budget, which no run of it outlives; None (never) when it
    cannot be read."""
    try:
        from vaf.core.bounded_run import tool_budget_seconds
        from vaf.tools.research_agent import ResearchAgentTool
        # The budget is a class-level declaration; no tool needs to be built to read it.
        return tool_budget_seconds(ResearchAgentTool.__new__(ResearchAgentTool), {})
    except Exception:
        return None


def panel_open() -> bool:
    """Whether a research panel draws on this terminal now. A panel opened by a frame that
    heard nothing for longer than the research tool's budget is closed here (module
    docstring)."""
    current = _open
    if current is None:
        return False
    if current[2] is not None and current[0].idle_seconds() > current[2]:
        # Only the panel found stale: another thread may have replaced it meanwhile.
        close_panel(current[0])
        return _open is not None
    return True


def open_research_panel(data=None, *, by_frame: bool = False) -> ResearchPanel:
    """The open research panel, opened now with ``data`` as its first frame if none is.
    Rich's own refresh thread renders it, four times a second. ``by_frame``: a run's live view
    opened it, not a window, so no window will close it: it ends after the research tool's
    budget of silence, and it writes the run's start line itself."""
    global _open
    with _lock:
        if _open is None:
            panel = ResearchPanel(seed_start=by_frame)
            if data is not None:
                panel.apply_state(data)
            stale_after = _stale_after() if by_frame else None
            live = UI.live(panel, console=UI.console, refresh_per_second=4, transient=False)
            live.start()
            _open = (panel, live, stale_after)
        return _open[0]


def close_panel(panel=None) -> None:
    """Stop the open panel, leaving its last frame on the terminal. With ``panel``, only if
    that one is still the open one, decided under the lock."""
    global _open
    with _lock:
        current = _open
        if current is None or (panel is not None and current[0] is not panel):
            return
        _open = None
    if current is not None:
        try:
            current[1].stop()
        except Exception:
            pass


@contextmanager
def research_window():
    """A research run's own terminal window: the panel from the start when the terminal is
    ours, closed on the way out whatever happened. A panel that cannot start costs the run
    nothing: its steps then print as narration lines."""
    try:
        if terminal_is_ours():
            try:
                open_research_panel()
            except Exception:
                pass
        yield
    finally:
        close_panel()


def librarian_header() -> None:
    """Print the librarian's header."""
    try:
        UI.console.print(_StaticHeader("Collaboration Mode Active", "Main Agt", "Librarian"))
    except Exception:
        pass


@contextmanager
def librarian_window():
    """A librarian run's own terminal window: the header first when the terminal is ours, and
    not a second time for the run's own ``scanning`` frame."""
    global _librarian_pending
    try:
        if terminal_is_ours():
            librarian_header()
            with _lock:
                _librarian_pending = True
        yield
    finally:
        with _lock:
            _librarian_pending = False


def _on_event(event) -> None:
    """This module's listener of the event port (module docstring). Never raises."""
    global _librarian_pending
    try:
        kind = getattr(event, "type", None)
        data = getattr(event, "data", None)
        data = data if isinstance(data, dict) else {}
        if kind == "new_log":
            current = _open
            if current is not None and panel_open():
                current[0].add_line(data.get("entry"))
        elif kind == "research_state":
            stage = data.get("stage")
            final = isinstance(stage, str) and stage in FINAL_STAGES
            current = _open
            if current is None:
                if not final and terminal_is_ours():
                    open_research_panel(data, by_frame=True)
            else:
                current[0].apply_state(data)
                if final:
                    close_panel(current[0])
        elif kind == "librarian_state" and data.get("stage") == "scanning":
            with _lock:
                pending, _librarian_pending = _librarian_pending, False
            if not pending and terminal_is_ours():
                librarian_header()
    except Exception:
        pass


add_event_listener(_on_event)
