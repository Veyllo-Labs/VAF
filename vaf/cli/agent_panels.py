# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's terminal panels of the coder, the research agent and the librarian, painted from their
events.

The three agents paint nothing themselves. They publish what a screen needs on the event port
(``vaf.core.agent_events``), and this module is a listener of it, registered once when it is
imported (``vaf.main.main()`` imports it at the one entry every lane passes, next to the
narration printer of ``vaf.cli.tui``). It reads the events as they are; the research agent's
and the librarian's are the frames VAF's web interface sends to a chat's browsers:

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
not ``VAF_NONINTERACTIVE``, not in an automation and not while a full-screen app owns the
screen. So it shows in a sub-agent window, a workflow terminal, the prompt lanes with spawning
off and an application's own terminal, and never in the server, the tray, a piped child or the
terminal app. ``vaf subagent run`` opens the panel of its window itself (``research_window``,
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

The coder publishes ``coder_output`` (``vaf.tools.coder.CoderOutput``: ``runId`` and ``kind``,
one event per step of its run, with or without a chat), and this module shows it in one of
these lanes. The events of the run whose panel is open go to that panel; every other event's
lane is decided in this order:

* while a full-screen app owns the screen: nothing (the app's bridge shows the lines,
  ``vaf/cli/tui_app/agent_bridge.py``);
* in a workflow terminal (``VAF_IN_WORKFLOW_TERMINAL``): the coder's lines printed as
  ``[Coder] <line>`` and ``[Coder] Written: <file> (<size> bytes)``, so the workflow keeps its
  own output;
* in a piped child (``VAF_SPAWN_MODE=piped``, set only in that child's environment): the same
  lines without the prefix, which the parent sends to the web UI's Sub-Agent output;
* on a terminal of its own (``terminal_is_ours``): the run's ``start`` opens the coder's panel,
  closing any panel still open, its later events fill it and its ``end`` closes it;
* anywhere else (the server, the tray, ``vaf prompt``, redirected output): nothing.

Every printed line goes out without its escape sequences (``terminal_text``): it is model
text, and a page or a mail the model read can steer it. A panel takes only the events of the
run that opened it (``runId``): a second run's ``start`` replaces it, and the first one's
events are then ignored.
"""
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from rich.console import Group
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from vaf import add_event_listener, terminal_text
from vaf.cli.tui import UI, _StaticHeader, narration_capped
from vaf.core.terminal_text import TerminalConsole, escape_markup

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
    (a piped child), not for an automation's work (``in_automation_run``: the events reach the
    listener in the run's own context), not without a tty, not on a console that is no terminal
    or a Jupyter one, and not while a full-screen app owns the screen (``UI.app_mode_active``: the tty and
    the console both say yes under it, and a panel there shreds the app's display).
    ``console`` defaults to ``UI.console`` and ``stdout`` to ``sys.stdout``, both read at each
    call."""
    if os.environ.get("VAF_NONINTERACTIVE", "").strip().lower() in ("1", "true", "yes"):
        return False
    from vaf.core.subagent_ipc import in_automation_run
    if in_automation_run():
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


# What a coder panel keeps of its events: the most files and plan rows, and the characters of
# a preview's code (the coder sends at most that many). The bounds keep a frame's work linear
# in something small, whatever reaches the listener.
CODER_ROWS_KEPT = 200
CODER_CODE_CHARS = 6000
# The code preview's language when the coder says only "code", by the file's extension.
_PREVIEW_LANGUAGES = {".py": "python", ".js": "javascript", ".ts": "javascript",
                      ".html": "html", ".css": "css", ".json": "json", ".md": "markdown",
                      ".sh": "bash", ".bash": "bash"}


def _text(value) -> str:
    """A string from an event, newlines kept, cut like the printer cuts; "" for anything that
    is not a string."""
    if not isinstance(value, str):
        return ""
    return narration_capped(value)


class CoderPanel:
    """The coder's panel, built from the ``coder_output`` events of one run (``run_id``).
    Rich renders it through ``__rich__`` at every refresh of its ``Live``."""

    # Number of lines to show in the live stream (scrolling view)
    STREAM_LINES = 10

    def __init__(self, run_id, task="", *, console=None):
        self.run_id = run_id
        self.console = console
        self._lock = threading.RLock()
        self._header = _StaticHeader("Collaboration Mode Active", "Main Agt", "Coder")
        self.task = _text(task)
        self.files: dict = {}           # name -> {"status", "size"}, oldest first
        self.tasks: list = []           # (title, status)
        self.current_action = "Initializing..."
        self.loop_count = 0
        self.last_status_update_time = time.time()
        self.stream_buffer: list = []
        self.stream_active = False
        self.current_line_buffer = ""
        # The code being written: {filename, content, language, first_line, timestamp}
        self.active_code_preview = None
        # The code last found in the stream: a preview is stamped when it shows new code, so an
        # unchanged one expires and is not found again on the next frame.
        self._detected = None

    def _touch(self):
        self.last_status_update_time = time.time()

    def _keep_rows(self, rows: dict) -> None:
        while len(rows) > CODER_ROWS_KEPT:
            del rows[next(iter(rows))]

    def apply(self, data) -> None:
        """Take one ``coder_output`` event. A malformed field reads as empty, never raises."""
        if not isinstance(data, dict):
            return
        kind = data.get("kind")
        try:
            with self._lock:
                if kind == "line":
                    self._append_line(_text(data.get("line")))
                elif kind == "action":
                    self._touch()
                    self.current_action = _line(data.get("action"))
                elif kind == "loop":
                    self._touch()
                    self.loop_count = _count(data.get("loop"))
                elif kind == "file":
                    name = _line(data.get("name"))
                    if name:
                        self._touch()
                        self.files.pop(name, None)
                        self.files[name] = {"status": _line(data.get("status")) or "creating",
                                            "size": _count(data.get("size"))}
                        self._keep_rows(self.files)
                elif kind == "file_status":
                    name = _line(data.get("name"))
                    if name:
                        self._touch()
                        if name not in self.files:
                            self.files[name] = {"status": "unknown", "size": 0}
                            self._keep_rows(self.files)
                        status = _line(data.get("status"))
                        if status:
                            self.files[name]["status"] = status
                        if data.get("size") is not None:
                            self.files[name]["size"] = _count(data.get("size"))
                elif kind == "preview":
                    self._set_preview(data)
                elif kind == "stream_end":
                    self._touch()
                    self.stream_active = False
                elif kind == "response":
                    self._begin_response()
                elif kind == "partial":
                    self.current_line_buffer = _text(data.get("text"))
                elif kind == "task":
                    self.task = _text(data.get("task"))
                elif kind == "tasks":
                    raw = data.get("tasks")
                    rows = []
                    if isinstance(raw, list):
                        for entry in raw[:CODER_ROWS_KEPT]:
                            if isinstance(entry, dict):
                                rows.append((_line(entry.get("title")),
                                             _line(entry.get("status"))))
                    self.tasks = rows
        except Exception:
            pass

    def _append_line(self, chunk: str) -> None:
        """Each line is a new entry; the newest 20 are kept, without trailing empty ones."""
        self.stream_buffer.append(chunk)
        if len(self.stream_buffer) > self.STREAM_LINES * 2:
            self.stream_buffer = self.stream_buffer[-self.STREAM_LINES * 2:]
        while len(self.stream_buffer) > 1 and not self.stream_buffer[-1].strip():
            self.stream_buffer.pop()

    def _begin_response(self) -> None:
        """A model response starts: the stream is live, and a timestamp line separates it from
        the previous one. A separator that nothing followed is replaced rather than stacked."""
        self._touch()
        self.stream_active = True
        # A partial line a dropped stream left behind would show until the retry's
        # first visible text, which a reasoning model can take long to send.
        self.current_line_buffer = ""
        self.active_code_preview = None
        separator = f"[NOTE] Response at {time.strftime('%H:%M:%S')}"
        if self.stream_buffer and str(self.stream_buffer[-1]).startswith("[NOTE] Response at "):
            self.stream_buffer[-1] = separator
        else:
            self.stream_buffer.append(separator)
            if len(self.stream_buffer) > self.STREAM_LINES * 2:
                self.stream_buffer = self.stream_buffer[-self.STREAM_LINES * 2:]

    def _set_preview(self, data) -> None:
        self._touch()
        filename = _line(data.get("file"))
        code = data.get("code")
        code = code[-CODER_CODE_CHARS:] if isinstance(code, str) else ""
        language = _line(data.get("language"))[:40] or "text"
        if language == "code":
            language = _PREVIEW_LANGUAGES.get(os.path.splitext(filename)[1].lower(), language)
        self.active_code_preview = {
            "filename": filename,
            "content": code,
            "language": language,
            "first_line": max(1, _count(data.get("firstLine"))),
            "timestamp": time.time(),
        }

    def __rich__(self):
        """What Rich's refresh thread paints each frame. A frame that fails to render is
        replaced by one line: an exception here would end the refresh thread, and the
        panel would stay frozen for the rest of the run."""
        try:
            return self.render()
        except Exception as exc:
            return Text(f"Coder panel could not be drawn ({type(exc).__name__})", style="dim")

    def render(self) -> Group:
        """Render the panel as one group: the code preview, the header, the task and its
        status line, the files, the plan and the coder's last lines."""
        with self._lock:
            update_time_str = time.strftime("%H:%M:%S",
                                            time.localtime(self.last_status_update_time))
            time_str = f"Last Update: {update_time_str}"

            # Get terminal width - platform-independent
            try:
                TERM_WIDTH = self.console.width if self.console is not None else 120
                # Use full width minus small margins for borders
                WIDTH = TERM_WIDTH - 2  # Minimal margin for borders
                if WIDTH < 60:
                    WIDTH = 60
                # Max width for readability (platform-independent)
                if WIDTH > 120:
                    WIDTH = 120
            except (AttributeError, OSError):
                # Fallback for all platforms if console.width fails
                TERM_WIDTH = 120
                WIDTH = 118

            # ═══════════════════════════════════════════════════════════════
            # AUTO-DETECT CODE IN STREAM (Robust)
            # ═══════════════════════════════════════════════════════════════

            # Reconstruct full stream text from buffer to check for code blocks
            full_text = "\n".join(self.stream_buffer)

            # Find the last unclosed code block
            # We look for the last ``` that doesn't have a closing ``` after it
            matches = list(re.finditer(r'```(\w*)', full_text))

            if matches and len(matches) % 2 == 1:
                # We are inside a code block!
                last_match = matches[-1]
                start_idx = last_match.end()
                language = last_match.group(1) or "text"

                code_content = full_text[start_idx:].strip()

                # Only show if substantial content, and new
                if len(code_content) > 20 and code_content != self._detected:
                    self._detected = code_content
                    self.active_code_preview = {
                        "filename": "Generating...",
                        "content": code_content,  # Will auto-scroll if > 25 lines
                        "language": language,
                        "first_line": 1,
                        "timestamp": time.time()
                    }
            elif self.stream_active and len(full_text) > 50:
                # Heuristic fallback: Check for code patterns without markdown
                lines = full_text.split('\n')
                # Look at last few lines
                recent_lines = lines[-10:]
                code_score = 0
                detected_lang = "text"

                for line in recent_lines:
                    l = line.strip()
                    if l.startswith(("import ", "def ", "class ", "from ", "return ", "print(", "async ")):
                        code_score += 1
                        detected_lang = "python"
                    elif l.startswith(("<html", "<!DOCTYPE", "<body", "<div", "<script", "<head", "<style")):
                        code_score += 1
                        detected_lang = "html"
                    elif "function" in l or "const " in l or "let " in l or "var " in l or "=>" in l:
                        code_score += 1
                        detected_lang = "javascript"

                # Show recent part (auto-scroll to end)
                recent_text = full_text[-2000:]  # Capture more context for scrolling
                if code_score >= 2 and recent_text != self._detected:
                    # Heuristic match! Show as code preview
                    self._detected = recent_text
                    self.active_code_preview = {
                        "filename": "Generating (detected)...",
                        "content": recent_text,
                        "language": detected_lang,
                        "first_line": 1,
                        "timestamp": time.time()
                    }

            # ═══════════════════════════════════════════════════════════════
            # CODE PREVIEW - Show what's being written/read (Topmost)
            # ═══════════════════════════════════════════════════════════════

            preview_panel = None
            if self.active_code_preview:
                # Expire preview after 10 seconds to keep UI clean
                if time.time() - self.active_code_preview["timestamp"] > 10:
                    self.active_code_preview = None
                else:
                    content = self.active_code_preview["content"]
                    lines = content.split('\n')

                    # AUTO-SCROLL: Show last 25 lines for live generation view
                    # This keeps the view focused on what's currently being generated
                    MAX_VISIBLE_LINES = 25

                    # The number of the first line shown: the coder sends the last lines of
                    # the code with the number of the first of them.
                    first = self.active_code_preview["first_line"]
                    if len(lines) > MAX_VISIBLE_LINES:
                        first += len(lines) - MAX_VISIBLE_LINES
                        lines = lines[-MAX_VISIBLE_LINES:]
                    if first > 1:
                        # The scroll line takes the number before the first line shown, so
                        # every code line keeps its own.
                        start_line = first - 1
                        display_content = f"... ({first - 1} lines above)\n" + '\n'.join(lines)
                    else:
                        start_line = 1
                        display_content = '\n'.join(lines)

                    syntax = Syntax(
                        display_content,
                        self.active_code_preview["language"],
                        theme="monokai",
                        line_numbers=True,
                        start_line=start_line,
                        word_wrap=True
                    )

                    # Show auto-scroll indicator in title if content is scrolled
                    # A Panel title is parsed by Text.from_markup, outside the console, so a
                    # file name such as "[id].tsx" is escaped here or loses its brackets.
                    title_text = f"📝 Editing: {escape_markup(self.active_code_preview['filename'])}"
                    if first > 1:
                        # Add scroll indicator to show we're auto-scrolling
                        title_text += f" [dim](showing last {MAX_VISIBLE_LINES} lines)[/dim]"

                    preview_panel = Panel(
                        syntax,
                        title=f"[bold yellow]{title_text}[/bold yellow]",
                        border_style="yellow",
                        padding=(1, 2),
                        width=WIDTH
                    )

            # ═══════════════════════════════════════════════════════════════
            # HEADER
            # ═══════════════════════════════════════════════════════════════

            header = self._header.__rich__()

            # ═══════════════════════════════════════════════════════════════
            # STATUS LINE (fixed - no markup in strings)
            # ═══════════════════════════════════════════════════════════════

            indicator = "*" if self.stream_active else "o"
            indicator_style = "green" if self.stream_active else "yellow"

            # Clean current_action from any markup
            clean_action = self.current_action.replace("[yellow]", "").replace("[/yellow]", "")
            clean_action = clean_action.replace("[green]", "").replace("[/green]", "")
            clean_action = clean_action.replace("[white]", "").replace("[/white]", "")
            clean_action = clean_action.replace("[dim]", "").replace("[/dim]", "")

            status = Text()
            status.append(time_str, style="dim")
            status.append("  │  ", style="dim")
            status.append(f"Loop: {self.loop_count}", style="dim")
            status.append("  │  ", style="dim")
            status.append(indicator, style=indicator_style)
            status.append(f" {clean_action}", style="white")

            # ═══════════════════════════════════════════════════════════════
            # FILES TABLE
            # ═══════════════════════════════════════════════════════════════

            files_table = Table(show_header=False, box=None, padding=(0, 1), width=WIDTH-2)
            files_table.add_column("", width=2, no_wrap=True)  # Icon column - Emoji + space
            files_table.add_column("File", style="cyan", width=25, no_wrap=True)
            files_table.add_column("Size", justify="right", style="dim", width=12, no_wrap=True)
            files_table.add_column("Status", width=10, no_wrap=True)

            icons = {"creating": "[", "writing": "|", "done": "]", "error": "X"}

            for fname, info in self.files.items():
                icon = icons.get(info["status"], "•")
                size_str = f"{info['size']:,}B" if info["size"] else "-"
                # Add space after icon for compact spacing
                files_table.add_row(f"{icon} ", Text(fname[:24]), size_str, Text(info["status"]))

            if not self.files:
                files_table.add_row("", "[dim]Waiting for files...[/dim]", "", "")

            # ═══════════════════════════════════════════════════════════════
            # TODO LIST - Show progress above output
            # ═══════════════════════════════════════════════════════════════

            if self.tasks:
                # Create TODO display with spinner for current task
                todo_lines = []
                completed_count = len([t for t in self.tasks if t[1] == "completed"])
                total_count = len(self.tasks)

                # Spinner animation (rotating characters)
                spinner_chars = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
                spinner_idx = int(time.time() * 12) % len(spinner_chars)
                spinner = spinner_chars[spinner_idx]

                for title, row_status in self.tasks:
                    if row_status == "completed":
                        icon = "*"
                        style = "green"
                    elif row_status == "running":
                        icon = spinner  # Animated spinner for current task
                        style = "yellow"
                    else:
                        icon = "o"
                        style = "dim"

                    # Truncate long task names
                    task_text = title
                    if len(task_text) > 50:
                        task_text = task_text[:47] + "..."

                    todo_lines.append((icon, task_text, style))

                # Create TODO text
                todo_text = Text()
                todo_text.append(f"Tasks: {completed_count}/{total_count} ", style="cyan")
                if todo_lines:
                    todo_text.append("\n")
                for i, (icon, task_text, style) in enumerate(todo_lines):
                    todo_text.append(f"{icon} {task_text}", style=style)
                    if i < len(todo_lines) - 1:
                        todo_text.append("\n")

                todo_section = Panel(
                    todo_text,
                    title="[bold cyan]TODO Progress[/bold cyan]",
                    border_style="cyan",
                    padding=(0, 1),
                    width=WIDTH
                )
            else:
                # Show planning status if no TODOs set yet
                planning_text = Text()
                planning_text.append("Planning tasks...", style="dim yellow")
                todo_section = Panel(
                    planning_text,
                    title="[bold cyan]TODO Progress[/bold cyan]",
                    border_style="cyan",
                    padding=(0, 1),
                    width=WIDTH
                )

            # ═══════════════════════════════════════════════════════════════
            # OUTPUT STREAM - Scrolling view (newest at bottom)
            # ═══════════════════════════════════════════════════════════════

            # Use full width for output (minus padding for borders)
            max_line_len = WIDTH - 6  # Account for panel borders and padding

            # Join all buffer content and wrap into display lines
            all_text = ""
            for line in self.stream_buffer:
                # Clean markup
                clean = line.replace("[white]", "").replace("[/white]", "")
                clean = clean.replace("[dim]", "").replace("[/dim]", "")
                clean = clean.replace("[yellow]", "").replace("[/yellow]", "")
                clean = clean.replace("[green]", "").replace("[/green]", "")
                all_text += clean + "\n"

            # Add current incomplete line if stream is active (for live typing effect)
            # This shows text as it's being typed, even before a newline
            if self.stream_active:
                if self.current_line_buffer:
                    # Clean markup from incomplete line
                    clean_incomplete = self.current_line_buffer.replace("[white]", "").replace("[/white]", "")
                    clean_incomplete = clean_incomplete.replace("[dim]", "").replace("[/dim]", "")
                    clean_incomplete = clean_incomplete.replace("[yellow]", "").replace("[/yellow]", "")
                    clean_incomplete = clean_incomplete.replace("[green]", "").replace("[/green]", "")
                    # Add incomplete line (even if it's just whitespace, to show typing)
                    all_text += clean_incomplete + "\n"

            # CRITICAL: Show separator or stream status even if buffer seems empty
            # This ensures user sees that something is happening. Plain words with a style
            # of their own: the lines below are text, never markup.
            placeholder_style = None
            if not all_text.strip():
                if self.stream_active:
                    all_text, placeholder_style = "Waiting for model response...\n", "yellow"
                else:
                    all_text, placeholder_style = "Ready\n", "dim"

            # Wrap into fixed-width lines (like terminal)
            wrapped_lines = []
            for line in all_text.split("\n"):
                if not line:
                    wrapped_lines.append("")
                elif len(line) <= max_line_len:
                    wrapped_lines.append(line)
                else:
                    # Wrap long line into multiple lines
                    for i in range(0, len(line), max_line_len):
                        wrapped_lines.append(line[i:i+max_line_len])

            # Take LAST lines (scroll view - newest at bottom)
            display_lines = wrapped_lines[-self.STREAM_LINES:]

            # Build output text with colors
            output_text = Text()
            # Filter out empty lines at the end
            filtered_lines = []
            for line in display_lines:
                # Skip empty lines at the end
                if not line.strip() and not filtered_lines:
                    continue
                filtered_lines.append(line)

            # Remove trailing empty lines
            while filtered_lines and not filtered_lines[-1].strip():
                filtered_lines.pop()

            for i, line in enumerate(filtered_lines):
                # Determine style
                if "<think>" in line or "</think>" in line:
                    style = "dim"
                elif "[OK]" in line or "done" in line.lower() or "✅" in line:
                    style = "green"
                elif "[ERROR]" in line or "[X]" in line or "error" in line.lower() or "❌" in line:
                    style = "red"
                elif "[TOOL]" in line or "Calling" in line or "🔧" in line:
                    style = "yellow"
                elif line.strip().startswith("<") or line.strip().startswith("{"):
                    style = "dim cyan"
                else:
                    style = "white"
                if placeholder_style:
                    style = placeholder_style

                output_text.append(line, style=style)
                if i < len(filtered_lines) - 1:
                    output_text.append("\n")

            # ═══════════════════════════════════════════════════════════════
            # COMPOSE PANEL
            # ═══════════════════════════════════════════════════════════════

            main_content_items = [
                Text(""),  # Spacer after header
                # Show full task without truncation - wrap if needed
                Text(f"Task: {self.task}", style="bold"),
                status,
                Text("─" * (WIDTH-2), style="dim cyan"),  # Full width separator
                files_table,
                Text("─" * (WIDTH-2), style="dim cyan"),  # Separator
                todo_section,
                Text("─" * (WIDTH-2), style="dim cyan"),  # Full width separator
                Panel(output_text, title="[bold cyan]Coding Agent[/bold cyan]",
                      border_style="dim cyan", width=WIDTH, padding=(0, 1)),  # Full width
            ]

            group_items = []
            if preview_panel:
                group_items.append(preview_panel)
            group_items.append(header)
            group_items.append(Group(*main_content_items))
            return Group(*group_items)


# The one open panel of this process, (panel, live, seconds of silence after which it ends or
# None), and whether a window printed the librarian header that its run's `scanning` frame
# would print again. Written under the lock; `panel_open` reads the reference without it.
_lock = threading.Lock()
_open = None
# Held for the whole of opening a coder panel (``open_coder_panel``).
_coder_opening = threading.Lock()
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
    """Whether a panel of this module (the coder's or the research agent's) draws on this
    terminal now. A research panel opened by a frame that heard nothing for longer than the
    research tool's budget is closed here (module docstring)."""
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


def open_coder_panel(data) -> CoderPanel:
    """Open the coder's panel for the run whose ``start`` event ``data`` is, closing any panel
    still open (an earlier run's, or a research panel). It draws on a console of its own: a
    second ``Live`` on ``UI.console`` would raise Rich's ``LiveError`` while another one runs
    there. Rich's own refresh thread renders it, twelve times a second; the run's ``end``
    closes it. Two starts at once open one after the other (``_coder_opening``), so the one
    that opened last is the one installed, never an earlier one finishing after it."""
    global _open
    with _coder_opening:
        close_panel()
        console = TerminalConsole(force_terminal=True)
        panel = CoderPanel(data.get("runId"), data.get("task"), console=console)
        live = UI.live(panel, console=console, refresh_per_second=12, transient=False)
        live.start()
        with _lock:
            previous, _open = _open, (panel, live, None)
    if previous is not None:
        # A research panel opened by another thread meanwhile: this start replaces it.
        try:
            previous[1].stop()
        except Exception:
            pass
    return panel


def coder_line(data) -> str:
    """The line a ``coder_output`` event says where no panel shows it: a ``line``'s text, and
    ``Written: <name> (<size> bytes)`` for a file the coder finished; "" for every other
    event."""
    if not isinstance(data, dict):
        return ""
    kind = data.get("kind")
    if kind == "line":
        text = data.get("line")
        return text.strip() if isinstance(text, str) else ""
    if kind == "file_status" and data.get("status") == "done":
        size = data.get("size")
        size_str = (f" ({size:,} bytes)"
                    if isinstance(size, int) and not isinstance(size, bool) and size else "")
        return f"Written: {data.get('name')}{size_str}".strip()
    return ""


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _on_coder_output(data) -> None:
    """One ``coder_output`` event in its lane (module docstring). Never raises.

    The lane is decided by the run's ``start``: the later events of the run whose panel is
    open go to that panel whatever the markers say then. ``VAF_IN_WORKFLOW_TERMINAL`` is set
    process-wide for an in-process workflow step, and a run whose end went to the print lane
    instead would leave its panel open, and the narration silent, for the rest of the
    process."""
    kind = data.get("kind")
    current = _open
    if (kind != "start" and current is not None and isinstance(current[0], CoderPanel)
            and current[0].run_id == data.get("runId")):
        if kind == "end":
            close_panel(current[0])
        else:
            current[0].apply(data)
        return
    if UI.app_mode_active():
        return
    if _flag("VAF_IN_WORKFLOW_TERMINAL"):
        prefix = "[Coder] "
    elif os.environ.get("VAF_SPAWN_MODE", "").strip().lower() == "piped":
        prefix = ""
    else:
        prefix = None
    if prefix is not None:
        text = coder_line(data)
        if text:
            print(prefix + terminal_text(text), flush=True)
        return
    if kind == "start" and terminal_is_ours():
        open_coder_panel(data)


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
        if kind == "coder_output":
            _on_coder_output(data)
        elif kind == "new_log":
            current = _open
            if (current is not None and isinstance(current[0], ResearchPanel)
                    and panel_open()):
                current[0].add_line(data.get("entry"))
        elif kind == "research_state":
            stage = data.get("stage")
            final = isinstance(stage, str) and stage in FINAL_STAGES
            current = _open
            if current is None:
                if not final and terminal_is_ours():
                    open_research_panel(data, by_frame=True)
            elif isinstance(current[0], ResearchPanel):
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
