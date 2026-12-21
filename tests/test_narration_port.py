# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's narration on the event port (vaf/core/narration.py): one `new_log` event per line,
stamped from the producer or from what the thread declared, masked like every event, and
printed by the terminal's listener (`vaf.cli.tui._print_narration`) byte for byte as the old
`UI.event` printed it, with two changes: the source column is 14 characters wide (it was 7),
so the messages of every speaker VAF names start in one column, and a line is never broken
at the console width (the terminal wraps it; a log or a captured output keeps it whole).

The printer is checked against the OLD console branch itself, copied here with only that
width changed as the reference (`_old_ui_event`), over seeded random draws:
`VAF_FUZZ_DRAWS` raises the count outside the suite.
"""
import ast
import io
import os
import random
import re
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import agent_events
from vaf.core import forget_secrets as fs
from vaf.core import subagent_ipc as ipc
from vaf.core import log_helper
from vaf.core.log_helper import set_log_scope
from vaf.core.narration import LEVELS, Narration, narrate, narrate_failed_turn
from vaf.core.terminal_text import TerminalConsole, escape_markup

ROOT = Path(__file__).resolve().parents[1]
CHAT_A = "web-chat-a"
CHAT_B = "web-chat-b"
ALICE = "ab12cd34-0000-4000-8000-00000000000a"


@pytest.fixture
def heard(monkeypatch):
    """A recording process listener as the only one; a clean thread declaration."""
    seen = []
    monkeypatch.setattr(agent_events, "_listeners", (seen.append,))
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.delenv("VAF_BACKGROUND_RUN", raising=False)
    tokens = [(var, var.set(ipc._UNSET)) for var in
              (ipc._session_ctx, ipc._turn_ctx, ipc._room_ctx, ipc._background_run_ctx)]
    tokens.append((log_helper._log_scope_ctx, log_helper._log_scope_ctx.set("")))
    yield seen
    for var, token in reversed(tokens):
        var.reset(token)


def _lines(seen):
    return [e for e in seen if e.type == "new_log"]


# ── the module ─────────────────────────────────────────────────────────────────────

def test_importing_narration_loads_no_terminal_and_no_web_stack():
    """MUTATION: add `import rich` to vaf/core/narration.py - red."""
    code = ("import sys, vaf.core.narration\n"
            "bad = [m for m in sys.modules if m == 'rich' or m.startswith('rich.')\n"
            "       or m == 'fastapi' or m.startswith('vaf.cli')]\n"
            "print(','.join(sorted(bad)))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=60, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", f"narration loaded: {out.stdout.strip()}"


def test_one_line_is_one_new_log_event_in_the_wire_vocabulary(heard):
    """MUTATION: drop the level normalization - red; drop the strip of the source - red."""
    narrate(" Router| ", "3 tools selected", "bold red")
    narrate("Context", "summarized", "dim")
    narrate("System", None)
    first, second, third = _lines(heard)
    assert len(heard) == 3
    assert list(first.data) == ["entry"]
    assert list(first.data["entry"]) == ["timestamp", "message", "level", "source"]
    assert first.data["entry"]["source"] == "Router"
    assert first.data["entry"]["level"] == "normal"
    assert first.data["entry"]["message"] == "3 tools selected"
    assert second.data["entry"]["level"] == "dim"
    assert third.data["entry"]["message"] == "" and third.data["entry"]["level"] == "info"
    assert LEVELS == {"info", "warning", "error", "success", "highlight", "dim", "normal"}


def test_the_narration_class_is_the_call_shape(heard):
    Narration.event("Router", "a", style="warning")
    Narration.error("b")
    Narration.success("c")
    Narration.warning("d")
    Narration.info("e")
    got = [(e.data["entry"]["source"], e.data["entry"]["message"], e.data["entry"]["level"])
           for e in _lines(heard)]
    assert got == [("Router", "a", "warning"), ("Error", "b", "error"),
                   ("Success", "c", "success"), ("Warning", "d", "warning"),
                   ("Info", "e", "info")]


def test_a_failed_turn_is_one_system_line_then_its_end(heard):
    """A chat turn that did not run: one error line by a step-list speaker for the chat, then
    the turn's empty end for the chat, in that order and nothing else.
    MUTATION: speaker "Error" - red; drop the `message_complete` - red; swap the two - red."""
    narrate_failed_turn(CHAT_A, "The chat cannot be opened (x).")
    assert [e.type for e in heard] == ["new_log", "message_complete"]
    line, end = heard
    assert line.session_id == CHAT_A and end.session_id == CHAT_A
    entry = line.data["entry"]
    assert (entry["source"], entry["level"], entry["message"]) == (
        "System", "error", "The chat cannot be opened (x).")
    assert end.data == {"content": ""}


def test_a_failed_turn_ends_also_when_its_line_cannot_be_published(heard, monkeypatch):
    """The line and the end are published on their own: a line that raises still closes the
    turn. MUTATION: both publishes in one `try` - red."""
    import vaf.core.narration as narration_mod

    def _raises(*a, **k):
        raise RuntimeError("line failed")
    monkeypatch.setattr(narration_mod, "narrate", _raises)
    narrate_failed_turn(CHAT_A, "why")
    assert [(e.type, e.session_id, e.data) for e in heard] == [
        ("message_complete", CHAT_A, {"content": ""})]


def test_a_failed_turn_raises_nothing_when_a_listener_raises(heard, monkeypatch):
    """A listener that raises reaches no caller, and the turn's end still reaches the next
    listener."""
    def _listener_raises(event):
        raise RuntimeError("listener failed")
    monkeypatch.setattr(agent_events, "_listeners", (_listener_raises, heard.append))
    narrate_failed_turn(CHAT_A, "why")
    assert [e.type for e in heard] == ["new_log", "message_complete"]


def test_the_runner_closes_a_failed_load_with_the_same_helper():
    """One implementation of a turn that did not run: the runner's failed load calls it and
    publishes nothing of its own. MUTATION: inline the two publishes back - red."""
    import inspect

    from vaf.core.headless_runner import answer_failed_load
    source = inspect.getsource(answer_failed_load)
    assert "narrate_failed_turn(" in source
    assert "agent_events.publish" not in source and "narrate(" not in source


# ── the stamp ──────────────────────────────────────────────────────────────────────

def test_outside_a_tool_call_the_thread_declarations_stamp_it(heard):
    """MUTATION: read the room as None in `_declared_fields` - red; publish with
    `publish(None, ...)` alone outside a producer - red (an unstamped event)."""
    agent_heard = []
    agent = SimpleNamespace(current_session_id="agent-chat", _current_user_scope_id="other")
    agent_events.add_agent_listener(agent, agent_heard.append)
    ipc.set_current_session_id(CHAT_A)
    ipc.set_current_turn_id("turn-1")
    ipc.set_current_room_id("room-1")
    ipc.set_current_background_run(ipc.BackgroundRun(kind="thinking"))
    set_log_scope(ALICE)
    narrate("Router", "x")
    (event,) = _lines(heard)
    assert (event.session_id, event.user_scope_id, event.turn_id, event.room_id,
            event.run_kind, event.background) == (CHAT_A, ALICE, "turn-1", "room-1",
                                                   "thinking", True)
    assert agent_heard == [], "an agent's own listener heard an agentless line"


def test_inside_a_tool_call_the_producer_stamps_it_frozen(heard):
    """The producer's fields are the ones it had when the call started, and its listeners
    hear the line too."""
    agent_heard = []
    agent = SimpleNamespace(current_session_id=CHAT_A, _current_user_scope_id=ALICE,
                            _room_turn={"room_id": "room-9"}, _run_kind="chat")
    agent_events.add_agent_listener(agent, agent_heard.append)
    ipc.set_current_session_id("declared-elsewhere")
    with agent_events.producing(agent):
        agent.current_session_id = "moved-on"
        agent._current_user_scope_id = "someone-else"
        narrate("Tool", "step")
    (event,) = _lines(heard)
    assert (event.session_id, event.user_scope_id, event.room_id, event.run_kind,
            event.background) == (CHAT_A, ALICE, "room-9", "chat", False)
    assert [e.type for e in agent_heard] == ["new_log"]


def test_an_explicit_session_wins_in_both_cases(heard):
    ipc.set_current_session_id(CHAT_A)
    narrate("System", "outside", session_id=CHAT_B)
    agent = SimpleNamespace(current_session_id=CHAT_A, _current_user_scope_id=ALICE)
    with agent_events.producing(agent):
        narrate("System", "inside", session_id=CHAT_B)
    assert [e.session_id for e in _lines(heard)] == [CHAT_B, CHAT_B]


def test_nobody_listening_costs_no_stamp(monkeypatch):
    monkeypatch.setattr(agent_events, "_listeners", ())
    monkeypatch.setattr(agent_events, "_declared_fields",
                        lambda: pytest.fail("stamped for nobody"))
    narrate("Router", "x")


# ── masking ────────────────────────────────────────────────────────────────────────

def test_a_held_value_is_redacted_for_every_listener_the_printer_included(monkeypatch):
    """MUTATION: skip `_hidden` in `publish_declared` - red."""
    from vaf.cli import tui as tui_mod
    monkeypatch.setattr(fs, "_held_by_session", {})
    secret = "Qx7#tiger-Long99"
    assert fs.hold_typed(CHAT_A, f"Mein Passwort ist {secret}")
    console = _console()
    seen = []
    monkeypatch.setattr(tui_mod.UI, "console", console)
    monkeypatch.setattr(tui_mod.UI, "_app_mode", False)
    monkeypatch.delenv("VAF_IN_WORKFLOW_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.setattr(agent_events, "_listeners", (seen.append, tui_mod._print_narration))
    narrate("Web Search", f"query: {secret} please", session_id=CHAT_A)
    (event,) = seen
    assert secret not in event.data["entry"]["message"]
    assert "[redacted]" in event.data["entry"]["message"]
    printed = re.sub(r"\x1b\[[0-9;]*m", "", console.file.getvalue())
    assert secret not in printed and "[redacted]" in printed


# ── the printer ────────────────────────────────────────────────────────────────────

def _console(buf=None):
    from vaf.cli.tui import UI
    return TerminalConsole(file=buf or io.StringIO(), width=200, color_system="truecolor",
                           force_terminal=True, legacy_windows=False, theme=UI.theme)


def _old_ui_event(console, type_name, title, style="info", end="\n"):
    """The console branch of the old `UI.event`, verbatim but for the source column's width
    (7 then, 14 now) and the soft wrap (the line is never broken by Rich): the reference."""
    color_map = {
        "info": "cyan",
        "warning": "yellow",
        "error": "red",
        "success": "green",
        "highlight": "magenta",
        "dim": "dim"
    }
    color = color_map.get(style, "white")
    bar = f"[{color}]|[/{color}]"
    type_str = f"[dim] {type_name:<14}[/dim]"
    title_str = f"[{color}]{escape_markup(title)}[/{color}]"
    console.print(f"{bar}{type_str} {title_str}", end=end, soft_wrap=True)


@pytest.fixture
def printer(monkeypatch):
    """The printer as the only listener, on a buffer console, with the screen free."""
    from vaf.cli import tui as tui_mod
    console = _console()
    monkeypatch.setattr(tui_mod.UI, "console", console)
    monkeypatch.setattr(tui_mod.UI, "_app_mode", False)
    monkeypatch.delenv("VAF_IN_WORKFLOW_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.setattr(agent_events, "_listeners", (tui_mod._print_narration,))
    return console


_PIECES = ("[", "]", "[/]", "[bold]", "[/bold]", "[link=file:///tmp/p]", "[/link]",
           "[link=https://example.org]x[/link]", "\\", "\\[", ":smile:", ":CD:", "\x1b[31m",
           "\x00", "\x07", "\x7f", "\x9b", "\u202e", "\u200b", "\n", "\r", "\t", "  ",
           "Gr\u00fc\u00dfe", "\u6f22\u5b57", "\U0001F600", "a_b", "C:/p", "42.5s", "|")
_STYLES = tuple(sorted(LEVELS)) + ("bold red", "cyan", "green", "yellow", "", "bold green",
                                   "red", "white", "magenta", "not a style")
_NAMES = ("Router", "Context", "System", "Debug", "Whare Wananga", "\u2713 Success", "Tool",
          "Router Debug", "Agent", "Error", "x", "")


def _draw(rng):
    def text(n):
        return "".join(rng.choice(_PIECES) if rng.random() < 0.4
                       else chr(rng.choice((rng.randint(32, 126), rng.randint(160, 0x2FFF))))
                       for _ in range(n))
    name = rng.choice(_NAMES) if rng.random() < 0.6 else text(rng.randint(0, 6))
    name = name.replace("|", "").strip()
    title = text(rng.randint(0, 40))
    style = rng.choice(_STYLES) if rng.random() < 0.8 else text(rng.randint(0, 5))
    return name, title, style


def test_the_printer_prints_byte_for_byte_what_ui_event_printed(printer):
    """Differential fuzz against the old console branch, 300 seeded draws (seed 565);
    `VAF_FUZZ_DRAWS` raises the count. MUTATION: print the source escaped, or map "normal"
    to another colour - red."""
    rng = random.Random(565)
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
    reference = _console()
    mismatches = []
    for i in range(draws):
        name, title, style = _draw(rng)
        printer.file.seek(0)
        printer.file.truncate()
        reference.file.seek(0)
        reference.file.truncate()
        try:
            _old_ui_event(reference, name, title, style)
        except Exception:
            reference.file.seek(0)
            reference.file.truncate()
        narrate(name, title, style)
        if printer.file.getvalue() != reference.file.getvalue():
            mismatches.append((i, name, title, style))
    assert mismatches == [], mismatches[:5]


@pytest.mark.parametrize("var", ["VAF_IN_WORKFLOW_TERMINAL", "VAF_IN_SUBAGENT_TERMINAL"])
def test_a_workflow_or_subagent_terminal_prints_nothing(printer, monkeypatch, var):
    """MUTATION: drop the environment check in `_print_narration` - red."""
    monkeypatch.setenv(var, "1")
    narrate("Router", "ENV_PROBE")
    assert printer.file.getvalue() == ""


def test_app_mode_prints_nothing(printer, monkeypatch):
    """MUTATION: drop the app-mode check in `_print_narration` - red."""
    from vaf.cli import tui as tui_mod
    monkeypatch.setattr(tui_mod.UI, "_app_mode", True)
    narrate("Router", "APP_PROBE")
    assert printer.file.getvalue() == ""


class _QuietLive:
    def start(self):
        pass

    def stop(self):
        pass


def test_an_active_coder_panel_silences_the_printer(printer, monkeypatch):
    """A line printed above the coder's live panel breaks its frame. MUTATION: drop the
    `panel_open()` check in `vaf.cli.tui._terminal_free` - red."""
    from vaf.cli import agent_panels
    from vaf.cli import tui as tui_mod

    monkeypatch.setattr(agent_panels, "_open", None)
    monkeypatch.setattr(tui_mod.UI, "live", staticmethod(lambda r=None, **k: _QuietLive()))
    panel = agent_panels.open_coder_panel({"kind": "start", "runId": "r1", "task": "t"})
    try:
        narrate("Router", "CODER_PROBE")
        assert printer.file.getvalue() == ""
    finally:
        agent_panels.close_panel(panel)
    narrate("Router", "CODER_DONE_PROBE")
    assert "CODER_DONE_PROBE" in printer.file.getvalue()


def test_the_terminal_lanes_do_not_reach_into_the_coder():
    """The printer and the terminal's reply stream ask `vaf.cli.agent_panels` whether a panel
    draws, never the coder. MUTATION: put the `CodingAgentTool._active_instance` check back
    into tui.py - red."""
    for rel in ("vaf/cli/tui.py", "vaf/cli/cmd/run.py"):
        assert "CodingAgentTool" not in (ROOT / rel).read_text(encoding="utf-8"), rel


def test_the_reply_stream_stays_off_a_drawing_panel(monkeypatch):
    """The terminal's reply stream prints nothing while a panel of `vaf.cli.agent_panels`
    draws, and prints the reply once none does; the browser's copy goes out either way.
    MUTATION: drop the `panel_open()` check in `_process_agent_message`'s callback - red."""
    from test_tui_agent_bridge import FakeAgent

    import vaf.cli.cmd.run as run_mod
    import vaf.core.session as session_mod
    import vaf.core.speech as speech_mod
    from vaf.cli import agent_panels

    monkeypatch.setattr(speech_mod, "get_speech_manager",
                        lambda: SimpleNamespace(stop=lambda: None))
    monkeypatch.setattr(run_mod, "_check_subagent_results", lambda tui, agent: [])
    monkeypatch.setattr(run_mod, "get_web_interface", lambda: SimpleNamespace(
        push_update_to_user=lambda *a, **k: None))
    monkeypatch.setattr(session_mod, "SessionManager", lambda *a, **k: SimpleNamespace(
        save=lambda *a, **k: None, list=lambda *a, **k: [], list_ui=lambda **k: []))
    mirrored = []
    monkeypatch.setattr(agent_events, "_listeners", (
        lambda e: mirrored.append(e.data) if e.type == "agent_message_update" else None,))
    for drawing in (True, False):
        monkeypatch.setattr(agent_panels, "panel_open", lambda: drawing)
        printed = []
        tui = SimpleNamespace(console=SimpleNamespace(print=lambda *a, **k: printed.append(a)),
                              spinner=lambda *a, **k: nullcontext(), newline=lambda: None,
                              error=lambda m: None, primary="cyan")
        session = SimpleNamespace(id=CHAT_A, metadata={}, messages=[],
                                  add_message=lambda *a, **k: None)
        mirrored.clear()
        run_mod._process_agent_message(FakeAgent("PANEL_REPLY_PROBE"), "hi", tui, session)
        shown = "".join(str(a[0]) for a in printed if a)
        assert ("PANEL_REPLY_PROBE" in shown) is (not drawing), (drawing, printed)
        assert mirrored and mirrored[-1]["content"] == "PANEL_REPLY_PROBE"


def test_reasoning_that_ended_while_a_panel_drew_does_not_dim_the_answer(monkeypatch):
    """`<think>` before a panel opens, `</think>` while it draws, the answer after it closed:
    the reply stream still reads the chunk it does not print, so the answer prints as the
    answer, not as dim reasoning.
    MUTATION: return before the parser while a panel draws again - red."""
    from test_tui_agent_bridge import FakeAgent

    import vaf.cli.cmd.run as run_mod
    import vaf.core.session as session_mod
    import vaf.core.speech as speech_mod
    from vaf.cli import agent_panels

    monkeypatch.setattr(speech_mod, "get_speech_manager",
                        lambda: SimpleNamespace(stop=lambda: None))
    monkeypatch.setattr(run_mod, "_check_subagent_results", lambda tui, agent: [])
    monkeypatch.setattr(run_mod, "get_web_interface", lambda: SimpleNamespace(
        push_update_to_user=lambda *a, **k: None))
    monkeypatch.setattr(session_mod, "SessionManager", lambda *a, **k: SimpleNamespace(
        save=lambda *a, **k: None, list=lambda *a, **k: [], list_ui=lambda **k: []))
    monkeypatch.setattr(agent_events, "_listeners", ())
    drawing = iter([False, True, False])
    monkeypatch.setattr(agent_panels, "panel_open", lambda: next(drawing, False))
    printed = []
    tui = SimpleNamespace(
        console=SimpleNamespace(print=lambda *a, **k: printed.append((a, k.get("style")))),
        spinner=lambda *a, **k: nullcontext(), newline=lambda: None, error=lambda m: None,
        primary="cyan")
    session = SimpleNamespace(id=CHAT_A, metadata={}, messages=[],
                              add_message=lambda *a, **k: None)
    run_mod._process_agent_message(FakeAgent(["<think>planning", "</think>", "The answer"]),
                                   "hi", tui, session)
    shown = [(a[0], style) for a, style in printed if a]
    assert ("planning", "dim") in shown
    assert ("The answer", "bold cyan") in shown, shown


def test_other_event_types_print_nothing(printer):
    """MUTATION: drop the type check in `_print_narration` - red."""
    from vaf.cli.tui import _print_narration
    for event_type in ("tool_update", "status_update", "file_created"):
        _print_narration(agent_events.AgentEvent(
            event_type, {"entry": {"source": "X", "message": "TYPE_PROBE", "level": "info"}},
            None, None, None, None, None, None, False))
    _print_narration(agent_events.AgentEvent("new_log", {"entry": "broken"}, None, None,
                                             None, None, None, None, False))
    assert printer.file.getvalue() == ""


def test_the_printer_is_registered_once_at_import():
    """In a fresh interpreter, importing `vaf.cli.tui` (and the alias module) adds the printer
    exactly once. MUTATION: remove the registration at the end of vaf/cli/tui.py - red."""
    code = ("import vaf.cli.tui as t, vaf.cli.ui, importlib\n"
            "from vaf.core import agent_events as e\n"
            "print(e._listeners.count(t._print_narration))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=60, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "1"


def test_the_main_entry_imports_the_printer():
    """`vaf.main.main()` imports the printer before it dispatches: every lane passes it.
    MUTATION: drop the import - red."""
    tree = ast.parse((ROOT / "vaf" / "main.py").read_bytes())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    imported = {alias.name for n in ast.walk(main) if isinstance(n, ast.Import)
                for alias in n.names}
    assert "vaf.cli.tui" in imported


# ── the UI classes ─────────────────────────────────────────────────────────────────

def test_the_terminal_ui_is_a_narration_with_no_printer_of_its_own():
    """MUTATION: give `vaf.cli.tui.UI` its own `event` again - red."""
    from vaf.cli.tui import UI
    assert issubclass(UI, Narration)
    for name in ("event", "error", "warning", "success", "info"):
        assert name not in UI.__dict__, name
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for word in ("_console_sinks", "add_console_sink", "remove_console_sink"):
            assert word not in text, f"{path.relative_to(ROOT).as_posix()} names {word}"


def test_tui_event_delegates_to_the_one_funnel(monkeypatch):
    from vaf.cli.tui import TUI, UI
    seen = []
    monkeypatch.setattr(UI, "event", staticmethod(lambda *a: seen.append(a)))
    tui = TUI.__new__(TUI)
    tui.event("Router", "x", "warning")
    tui.success("ok")
    assert seen == [("Router", "x", "warning"), ("Success", "ok", "success")]


@pytest.fixture
def web_status(monkeypatch):
    """A fresh web interface manager as THE manager; its process-wide status."""
    import vaf.harness.web_interface as web_interface
    m = object.__new__(web_interface.WebInterfaceManager)
    m.initialized = False
    m.__init__()
    calls = []
    monkeypatch.setattr(m, "_push_session_update", lambda sid, data: calls.append(data))
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: m)
    m.calls = calls
    return m


def test_the_spinner_narrates_once_and_leaves_the_status_alone(web_status, monkeypatch,
                                                                heard):
    """A turn set to "thinking" is still "thinking" after a spinner block: the spinner
    publishes one `new_log` line and calls nothing on the web interface. MUTATION: re-add
    `update_status("idle")` on the spinner's exit - red."""
    from vaf.cli.themes import ThemeManager
    from vaf.cli.tui import TUI
    tui = TUI.__new__(TUI)
    tui.theme_name = "vaf"
    tui.theme = ThemeManager.get_theme("vaf")
    tui.console = _console()
    web_status.update_status("thinking", session_id=CHAT_A)
    web_status.calls.clear()
    with tui.spinner("[bold]Loading model...[/bold]"):
        pass
    assert web_status.latest_state["status"] == "thinking"
    assert web_status.calls == []
    assert [(e.type, e.data["entry"]["source"], e.data["entry"]["message"])
            for e in heard] == [("new_log", "Agent", "Loading model...")]


# ── the web log is gone ────────────────────────────────────────────────────────────

def test_a_new_connection_gets_no_log_lines(web_status, monkeypatch):
    """`state_full` carries no `logs`, and no narration line reaches a socket that just
    connected. MUTATION: put the `logs` list back into `latest_state` and append to it in
    the web listener - red."""
    import asyncio
    import json

    import vaf.harness.web_interface as web_interface
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    narrate("user", "my password is hunter2...", session_id=CHAT_A)

    class _Sock:
        def __init__(self):
            self.raw = []

        async def accept(self):
            pass

        async def send_text(self, text):
            self.raw.append(text)

    sock = _Sock()
    asyncio.run(web_status.connect(sock))
    frames = [json.loads(t) for t in sock.raw]
    (full,) = [f for f in frames if f["type"] == "state_full"]
    assert "logs" not in full["data"]
    assert "hunter2" not in "".join(sock.raw)
    assert not hasattr(web_interface.WebInterfaceManager, "log")


def _web_log_calls(tree):
    """`.log(...)` on a `get_web_interface()` result or on a name assigned from one."""
    getters = {"get_web_interface", "_gwi"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "web_interface" in node.module:
            getters |= {a.asname or a.name for a in node.names if a.name == "get_web_interface"}

    def is_getter(call):
        return isinstance(call, ast.Call) and (
            (isinstance(call.func, ast.Name) and call.func.id in getters)
            or (isinstance(call.func, ast.Attribute) and call.func.attr == "get_web_interface"))

    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and is_getter(node.value):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    found = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "log"
                and (is_getter(node.func.value)
                     or (isinstance(node.func.value, ast.Name) and node.func.value.id in names))):
            found.append(node.lineno)
    return found


def test_nothing_in_vaf_logs_through_the_web_interface():
    """MUTATION: add `get_web_interface().log("x")` to any file under vaf/ - red."""
    offenders = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        for line in _web_log_calls(ast.parse(path.read_bytes())):
            offenders.append(f"{path.relative_to(ROOT).as_posix()}:{line}")
    assert offenders == []
    probe = ast.parse("from vaf.harness.web_interface import get_web_interface as g\n"
                      "g().log('x')\nw = g()\nw.log('y')\n")
    assert _web_log_calls(probe) == [2, 4]


# ── the call sites ─────────────────────────────────────────────────────────────────

def test_no_narration_in_the_agent_is_addressed_by_its_tracking_id():
    """`_session_id` is the agent's tracking id, never a chat's. MUTATION: pass
    `session_id=getattr(self, "_session_id", None)` at the Whare Wananga line again - red."""
    tree = ast.parse((ROOT / "vaf" / "core" / "agent.py").read_bytes())
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg != "session_id":
                continue
            for sub in ast.walk(kw.value):
                if ((isinstance(sub, ast.Attribute) and sub.attr == "_session_id")
                        or (isinstance(sub, ast.Constant) and sub.value == "_session_id")):
                    offenders.append(node.lineno)
    assert offenders == []


def test_the_router_line_follows_the_web_gate(heard, monkeypatch):
    """The turn's final tool set is one Router line, and none in a background run.
    MUTATION: remove the `_emit_to_web_ui()` gate in `_publish_turn_tools` - red."""
    import vaf.core.agent as agent_mod
    agent = SimpleNamespace(_active_tools=["read_file", "web_search"], tools={})
    monkeypatch.setattr(agent_mod, "_emit_to_web_ui", lambda: True)
    agent_mod.Agent._publish_turn_tools(agent, core_subset=False)
    monkeypatch.setattr(agent_mod, "_emit_to_web_ui", lambda: False)
    agent_mod.Agent._publish_turn_tools(agent, core_subset=False)
    assert [(e.data["entry"]["source"], e.data["entry"]["message"]) for e in _lines(heard)] == [
        ("Router", "Final tools: read_file, web_search")]


def test_the_busy_label_reads_the_registered_agents_chat(monkeypatch):
    """MUTATION: compare `_session_id` again in `_session_status_label` - red."""
    import vaf.harness.web_server as web_server
    agent = SimpleNamespace(current_session_id="c1", _session_id="uuid-tracking")
    monkeypatch.setattr(web_server.manager, "agent_instance", agent)
    monkeypatch.setitem(web_server.manager.latest_state, "status", "thinking")
    assert web_server._session_status_label("c1") == "thinking"
    assert web_server._session_status_label("c2") == "working"
    assert web_server._session_status_label("uuid-tracking") == "working"


def test_no_stream_debug_file_is_written_anywhere():
    """MUTATION: put the stream_debug block back into `_process_agent_message` - red."""
    offenders = [p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "vaf").rglob("*.py"))
                 if "stream_debug" in p.read_text(encoding="utf-8")]
    assert offenders == []


class _TurnAgent:
    current_session_id = CHAT_A
    history = []

    def __init__(self, fail=False):
        self.fail = fail

    def chat_step(self, user_input, stream_callback=None, **kwargs):
        if self.fail:
            raise RuntimeError("provider down")
        if stream_callback:
            stream_callback("Gern geschehen.")
        return "Gern geschehen."

    def get_token_usage(self):
        return 10, 100


@pytest.mark.parametrize("fail", [False, True])
def test_a_terminal_turn_narrates_nothing_of_the_input(heard, monkeypatch, fail):
    """The person's input is never a narration line: at that point of the turn no credential
    in it is held for masking yet. MUTATION: re-add `narrate("user", f"User: {user_input[:50]}
    ...")` at the start of `_process_agent_message` - red."""
    import vaf.cli.cmd.run as run_mod
    import vaf.core.speech as speech_mod
    monkeypatch.setattr(speech_mod, "get_speech_manager",
                        lambda: SimpleNamespace(stop=lambda: None))
    monkeypatch.setattr(run_mod, "_check_subagent_results", lambda tui, agent: [])
    monkeypatch.setattr(run_mod, "get_web_interface", lambda: SimpleNamespace(
        push_update_to_user=lambda *a, **k: None))
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda *a, **k: SimpleNamespace(
        save=lambda *a, **k: None, list_ui=lambda **k: []))
    tui = SimpleNamespace(console=SimpleNamespace(print=lambda *a, **k: None),
                          spinner=lambda *a, **k: nullcontext(), newline=lambda: None,
                          error=lambda m: narrate("Error", m, "error"), primary="cyan")
    session = SimpleNamespace(id=CHAT_A, metadata={}, messages=[],
                              add_message=lambda *a, **k: None)
    text = "Mein Passwort ist Qx7#tiger-Long99, bitte merken"
    run_mod._process_agent_message(_TurnAgent(fail=fail), text, tui, session)
    narrated = [e.data["entry"]["message"] for e in _lines(heard)]
    assert not [m for m in narrated if "Qx7#tiger" in m or "Mein Passwort" in m], narrated
    assert [e.type for e in heard if e.type == "status_update"], "the turn was not driven"


def _lesson_store(monkeypatch, runtime):
    saved = []
    rec = {"status": "confirmed", "tuatea": {"pitfalls": []}}
    monkeypatch.setattr(runtime, "store", SimpleNamespace(
        load=lambda tool: rec, save=saved.append,
        is_duplicate_pitfall=lambda new, existing: False))
    tool = SimpleNamespace(query_llm=lambda *a, **k: '{"pitfalls": ["Quote the path."]}')
    return saved, SimpleNamespace(tools={"read_file": tool})


_LESSON = "Learned from a runtime error: read_file gained 1 new pitfall(s)."


def test_a_runtime_lesson_without_a_chat_keeps_the_threads_stamp(heard, monkeypatch):
    """Whare Wananga's runtime re-learn publishes its line as narration: source, level and
    text as the web log line had them. Started with no chat, it names none, and the line
    carries what its thread declared (here nothing). MUTATION: delete the `narrate` call in
    `_relearn` - red."""
    import vaf.whare_wananga.runtime as runtime
    saved, agent = _lesson_store(monkeypatch, runtime)
    runtime._relearn(agent, "read_file", {"p": 1}, "No such file")
    assert saved, "the lesson was not stored"
    assert [(e.session_id, e.data["entry"]["source"], e.data["entry"]["level"],
             e.data["entry"]["message"]) for e in _lines(heard)] == [
        (None, "Whare Wananga", "info", _LESSON)]


def test_a_runtime_lesson_goes_to_the_chat_whose_failure_taught_it(heard, monkeypatch):
    """The re-learn runs on a thread of its own, which starts with an empty context: the chat
    is read where the failure happened, on the calling thread, and the line names it. The
    lesson store stays global. MUTATION: drop the capture in `maybe_relearn` - red (the
    line carries no chat)."""
    import threading
    import vaf.whare_wananga.runtime as runtime
    saved, agent = _lesson_store(monkeypatch, runtime)
    started = []

    class _Recorded(threading.Thread):
        def start(self):
            started.append(self)
            super().start()

    monkeypatch.setattr(runtime, "threading", SimpleNamespace(Thread=_Recorded))
    token = ipc._session_ctx.set(CHAT_A)
    try:
        runtime.maybe_relearn(agent, "read_file", {"p": 1}, "No such file")
    finally:
        ipc._session_ctx.reset(token)
    assert len(started) == 1, "no re-learn was started"
    started[0].join(10)
    assert not started[0].is_alive()
    assert saved, "the lesson was not stored"
    assert [(e.session_id, e.data["entry"]["source"], e.data["entry"]["message"])
            for e in _lines(heard)] == [(CHAT_A, "Whare Wananga", _LESSON)]


_NARRATION_ATTRS = frozenset({"event", "error", "warning", "success", "info"})


def _is_narration(node):
    """A call that narrates: `narrate(...)`, or `X.event/error/warning/success/info(...)` on
    a name (`UI`, `_UI`, `tui`, ...)."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "narrate"
    return (isinstance(func, ast.Attribute) and func.attr in _NARRATION_ATTRS
            and isinstance(func.value, ast.Name))


def _message_head(call):
    """The literal start of a narration's message (its text argument)."""
    text = call.args[1] if len(call.args) > 1 else (call.args[0] if call.args else None)
    if isinstance(text, ast.JoinedStr):
        text = next((v for v in text.values if isinstance(v, ast.Constant)), None)
    return text.value if isinstance(text, ast.Constant) else None


# Neighbours that are two events, by the start of the first call's message: the empty-answer
# temperature line, then (only after four delayed retries) the final notice; and the start of
# a compression, then how many messages its summary takes.
_TWO_EVENTS = frozenset({("vaf/core/agent.py", "Tuning creativity: "),
                         ("vaf/core/agent.py", "Context usage at ")})


def _event_then_narrate(tree, rel=""):
    """Lines where a statement that narrates (`narrate`, or `UI.event` and its four wrappers)
    is followed, within the next three statements of the same block, by another narration of
    the other kind (a `narrate` after a `UI` call, or a `UI` call after a `narrate`): one
    event said twice, in one wording or in two, which the terminal printer shows twice."""
    found = []
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            for i, stmt in enumerate(block):
                call = stmt.value if isinstance(stmt, ast.Expr) else None
                if not _is_narration(call):
                    continue
                if (rel, _message_head(call)) in _TWO_EVENTS:
                    continue
                direct = isinstance(call.func, ast.Name)
                for later in block[i + 1:i + 4]:
                    if any(_is_narration(n) and isinstance(n.func, ast.Name) != direct
                           for n in ast.walk(later)):
                        found.append(stmt.lineno)
                        break
    return found


def test_no_event_is_narrated_twice():
    """A line goes out once: the terminal printer hears every `new_log`, so a `UI.event` (or
    one of its wrappers) next to a `narrate` of the same event prints it twice. MUTATION: put
    `UI.event("Context", ...)` back before the emergency purge's `narrate("System", ...)`, or
    a gated `narrate` after the model-health `UI.event` - red."""
    offenders = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for line in _event_then_narrate(ast.parse(path.read_bytes()), rel):
            offenders.append(f"{rel}:{line}")
    assert offenders == []
    probe = ast.parse("UI.event('Context', x)\nappend_domain_log('b', x)\n"
                      "if gate():\n    narrate('System', y)\n"
                      "narrate('System', z)\nUI.warning(z)\n"
                      "UI.event('A', x)\nUI.event('B', y)\n")
    assert _event_then_narrate(probe) == [1, 5]


def test_the_speech_worker_narrates_for_the_callers_chat(heard, monkeypatch):
    """`speak` plays on a thread of its own; its warning that no TTS is available is narration
    for the chat the caller declared. MUTATION: start the worker as a bare thread again
    (`threading.Thread(target=_speak_worker)`) - red (the line names no chat)."""
    import contextvars

    import vaf.core.speech as speech

    class _BareThread:
        """Runs the target at once, in an empty context, as a new thread starts."""

        def __init__(self, target=None, args=(), daemon=None):
            self.target, self.args = target, args

        def start(self):
            contextvars.Context().run(self.target, *self.args)

    import threading
    # The module's own name for threading, so no other thread of the process is affected.
    monkeypatch.setattr(speech, "threading", SimpleNamespace(Thread=_BareThread,
                                                             Lock=threading.Lock))
    settings = {"speech_tts_enabled": True, "speech_tts_engine": "none"}
    monkeypatch.setattr(speech.Config, "get", staticmethod(
        lambda key, default=None: settings.get(key, default)))
    monkeypatch.setattr(speech.platform, "system", lambda: "Linux")
    monkeypatch.setattr("vaf.core.speech_api.select_tts_backend", lambda *a, **k: (None,))
    manager = object.__new__(speech.SpeechManager)
    manager._speech_generation = 0
    manager._tts_lock = threading.Lock()
    manager.on_speech_loading = None
    ipc.set_current_session_id(CHAT_A)
    manager.speak("Hallo")
    lines = [(e.session_id, e.data["entry"]["source"]) for e in _lines(heard)]
    assert (CHAT_A, "Warning") in lines, lines


def test_every_source_vaf_names_fits_the_column():
    """The messages start in one column: every literal speaker of a narration call in `vaf/`
    fits `NARRATION_SOURCE_WIDTH`, the TUI wrappers included. MUTATION: narrow the column to
    10, or give `TUI.success` a source longer than 14 characters - red."""
    from vaf.cli.tui import NARRATION_SOURCE_WIDTH
    long = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_bytes())):
            if not (isinstance(node, ast.Call) and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                continue
            func = node.func
            narrates = (isinstance(func, ast.Name) and func.id == "narrate") or (
                isinstance(func, ast.Attribute) and func.attr in ("event", "echo")
                and ast.unparse(func.value) in ("UI", "_UI", "UI_Class", "Narration", "tui",
                                                "self", "_ui()", "self.tui"))
            if not narrates:
                continue
            source = node.args[0].value.replace("|", "").strip()
            if len(source) > NARRATION_SOURCE_WIDTH:
                long.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno} {source}")
    assert long == []


def test_a_long_message_is_printed_capped_and_fast(printer):
    """Rich lays out one long word in quadratic time on the publishing thread: the printer
    prints the first `NARRATION_PRINT_CAP` characters and counts the rest. Pinned by growth
    (`command_cost.best_cpu_time`): a word of 20,000 characters may cost at most 8 times one
    of 5,000, between the linear 4 and the quadratic 16. With the cap both print 4,000
    characters (measured: about equal); without it the long one costs about 16 times the
    short. MUTATION: drop the cap - red."""
    from command_cost import best_cpu_time, cpu_clock_step

    from vaf.cli.tui import NARRATION_PRINT_CAP

    def run(size):
        printer.file.seek(0)
        printer.file.truncate()
        narrate("System", "a" * size)

    short = max(best_cpu_time(lambda: run(5000)), 4 * cpu_clock_step())
    long = best_cpu_time(lambda: run(20000), bound=8 * short)
    assert long <= 8 * short, (short, long)
    out = re.sub(r"\x1b\[[0-9;]*m", "", printer.file.getvalue()).replace("\n", "")
    assert f"({20000 - NARRATION_PRINT_CAP} more characters)" in out
    assert out.count("a") < NARRATION_PRINT_CAP + 20


def test_the_input_of_a_person_is_never_narrated():
    """A spoken or typed message is not a narration line (its credentials are not held yet
    when the terminal shows it): no narration call in `vaf/` names a `User` speaker, and the
    terminal's own echo publishes nothing. MUTATION: echo the spoken input with
    `tui.event("User (Voice)", ...)` again - red."""
    offenders = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_bytes())):
            if (isinstance(node, ast.Call) and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and str(node.args[0].value).lower().startswith("user")
                    and ((isinstance(node.func, ast.Name) and node.func.id == "narrate")
                         or (isinstance(node.func, ast.Attribute)
                             and node.func.attr == "event"))):
                offenders.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    assert offenders == []


def test_the_terminal_echo_prints_and_publishes_nothing(printer, monkeypatch):
    from vaf.cli.tui import UI
    seen = []
    monkeypatch.setattr(agent_events, "_listeners", (seen.append,))
    UI.echo("User (Voice)", "Mein Passwort ist Qx7#tiger-Long99")
    assert seen == []
    assert "Qx7#tiger-Long99" in printer.file.getvalue()


def test_the_spinner_line_is_not_printed_twice(printer, monkeypatch):
    """The spinner shows its own text; the printer leaves that line out, and every other
    listener still gets it. MUTATION: drop the `_SHOWN_ON_TERMINAL` check in
    `_print_narration` - red."""
    from vaf.cli.themes import ThemeManager
    from vaf.cli.tui import TUI, _print_narration
    seen = []
    monkeypatch.setattr(agent_events, "_listeners", (_print_narration, seen.append))
    tui = TUI.__new__(TUI)
    tui.theme_name = "vaf"
    tui.theme = ThemeManager.get_theme("vaf")
    tui.console = _console()
    with tui.spinner("Thinking..."):
        pass
    narrate("Router", "AFTER_SPINNER")
    assert "Thinking" not in printer.file.getvalue()
    assert "AFTER_SPINNER" in printer.file.getvalue()
    assert [e.data["entry"]["message"] for e in seen] == ["Thinking...", "AFTER_SPINNER"]


def test_every_narration_call_fits_the_narration_signatures():
    """The engine calls `Narration` as the terminal's `UI` was called: `event(source, text,
    style=...)` and `error/warning/success/info(text)`, nothing else (an `end=` or a second
    argument would raise where a provider retry or an automation's report runs). MUTATION:
    add `UI.error("x", end="")` to vaf/tools/document_agent.py - red."""
    bad = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_bytes())):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("UI", "_UI", "UI_Class", "Narration")):
                continue
            attr, kws = node.func.attr, {k.arg for k in node.keywords}
            if attr in ("error", "warning", "success", "info"):
                ok = len(node.args) == 1 and not kws
            elif attr == "event":
                ok = 2 <= len(node.args) + len(kws & {"title"}) <= 3 and kws <= {"style",
                                                                                  "title"}
            else:
                continue
            if not ok:
                bad.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    assert bad == []


def test_a_line_is_never_broken_at_the_console_width(printer):
    """A captured output, a pipe and the service log keep a narration line whole, so a phrase
    of it can be found: Rich does not wrap it, the terminal does. MUTATION: drop
    `soft_wrap=True` in `_print_line` - red."""
    message = "word " * 80 + "2 Veyllo App devices pin this authority and will have to pair again"
    narrate("Warning", message, "warning")
    out = re.sub(r"\x1b\[[0-9;]*m", "", printer.file.getvalue())
    assert out.count("\n") == 1, out
    assert "2 Veyllo App devices pin this authority and will have to pair again" in out


def test_every_direct_narration_reaches_the_step_list():
    """The lines VAF narrates directly (`narrate(...)`: the runner's steps, the context and
    router lines, Whare Wananga's learning) keep a speaker the chat's step list shows, by the
    registered words (vaf/harness/ws_protocol.py). MUTATION: give the emergency purge line the
    source "Context" - red; drop "Whare Wananga" from the registry - red, naming its three
    lines."""
    from vaf.harness.ws_protocol import STEP_LIST_SOURCE_WORDS
    assert set(STEP_LIST_SOURCE_WORDS) == {"Agent", "Info", "Router", "Step", "System",
                                           "Whare Wananga"}
    hidden, seen = [], set()
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_bytes())):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "narrate" and node.args
                    and isinstance(node.args[0], ast.Constant)):
                source = node.args[0].value
                seen.add(source)
                if not any(w in source for w in STEP_LIST_SOURCE_WORDS):
                    hidden.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno} {source}")
    assert hidden == []
    assert "Whare Wananga" in seen, "the walk found no Whare Wananga line any more"


def _page_function(page, name):
    """The source of one top-level component of page.tsx, from its `const` to the next one."""
    start = page.index(f"const {name} = (")
    end = page.find("\nconst ", start + 1)
    return page[start:] if end == -1 else page[start:end]


def test_the_page_reads_the_step_speakers_from_the_registry():
    """page.tsx types no speaker list of its own: the step check of the `new_log` handler and
    the label of `SystemStep` and `SetupLine` come from web/lib/stepLine.ts, which reads the
    generated registry. MUTATION: put the five `src.includes(...)` back into the handler - red;
    put the `(Router|Step` pattern back into `SetupLine` - red."""
    page = (ROOT / "web" / "app" / "page.tsx").read_bytes().decode("utf-8")
    lines = page.splitlines()
    line = next((ln for ln in lines if "isStepListSource(src)" in ln), None)
    assert line is not None, "the step filter in page.tsx moved"
    assert line.strip().startswith("if (isStepListSource(src))"), line
    assert "src.includes('" not in page
    assert "(Router|Step" not in page
    assert "from '@/lib/stepLine'" in page
    for name in ("SystemStep", "SetupLine"):
        assert "stepLineParts(message)" in _page_function(page, name), name
    helper = (ROOT / "web" / "lib" / "stepLine.ts").read_bytes().decode("utf-8")
    assert "import { STEP_LIST_SOURCE_WORDS } from './wsProtocol';" in helper


@pytest.mark.parametrize("gate", ["app", "VAF_IN_WORKFLOW_TERMINAL", "VAF_IN_SUBAGENT_TERMINAL"])
def test_the_terminal_echo_obeys_the_printers_gates(printer, monkeypatch, gate):
    """`UI.echo` prints where the narration printer prints and nowhere else. MUTATION: drop
    the `_terminal_free()` check in `UI.echo` - red."""
    from vaf.cli import tui as tui_mod
    if gate == "app":
        monkeypatch.setattr(tui_mod.UI, "_app_mode", True)
    else:
        monkeypatch.setenv(gate, "1")
    tui_mod.UI.echo("User (Voice)", "ECHO_PROBE")
    assert printer.file.getvalue() == ""
