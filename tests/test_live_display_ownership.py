# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Who may paint on the terminal, and who has to ask first.

A long-running tool that animates its own panel takes the whole screen. That
was harmless while the only front end was a scrolling prompt; with a
full-screen app owning the terminal it shreds the display. Every tool decided
this for itself and each got it wrong differently: the coder read an env var
that ALSO silenced the app's narration channel, the librarian never asked, and
the researcher tested `isatty()` - which is True under a full-screen app, so
its guard passed and the screen was overwritten anyway.

`UI.live()` is the one answer, and this file keeps it the only one. The grep
guard is deliberate (Rule 2 prefers an executable guard over a prose rule):
`research_agent` imported `Live` function-locally, so an import-based check
would not have caught it. The research agent and the librarian paint nothing
any more: VAF's terminal draws their panel and header as a listener of their
live views (`vaf/cli/agent_panels.py`), and asks `terminal_is_ours()` before
it does (tests/test_agent_panels.py; tests/test_research_live_view.py keeps
both agents free of panel code).

A Rich `console.status(...)` spinner is a `Live` too, and it painted past
`UI.live()`'s answer because the first guard looks for `Live(` only. The
engine paints no spinner: what it is doing is a narration line, and a
terminal shows that line through VAF's printer. The second guard keeps it so.
Named boundary: it matches a status called on a name `console` (`console.`,
`UI.console.`, `self.console.`), the only shape the engine ever used; a console
held under another name (`term.status(`) is not seen, as the `Live(` guard does
not see `Live` imported under another name.
"""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCANNED = ("vaf/tools", "vaf/core", "vaf/workflows", "vaf/harness")

# `vaf/cli/tui.py` is the factory's own home - it is the one place allowed to
# build a real Live. Everything else asks it.
ALLOWED = {"vaf/cli/tui.py"}

_DIRECT_LIVE = re.compile(r"(?<![\w.])Live\s*\(")

# Named boundary: `vaf/core/snapshot.py` hosts the `vaf snapshot` typer group, whose
# commands draw their own status on their own console. It is CLI code in the engine,
# counted by the typer baseline of tests/test_engine_upward_calls_ratchet.py.
STATUS_ALLOWED = ALLOWED | {"vaf/core/snapshot.py"}

_CONSOLE_STATUS = re.compile(r"\bconsole\s*\.\s*status\s*\(")


def _sources(allowed=ALLOWED):
    for area in SCANNED:
        for path in sorted((REPO / area).rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if rel in allowed:
                continue
            yield rel, path.read_text(encoding="utf-8", errors="replace")


def test_no_tool_constructs_a_rich_live_directly():
    """A tool that builds its own Live has decided, on its own, that the screen
    is free. It is not free while a full-screen app is up."""
    offenders = []
    for rel, text in _sources():
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if _DIRECT_LIVE.search(line) and "UI.live(" not in line:
                offenders.append(f"{rel}:{lineno}: {stripped[:90]}")
    assert not offenders, (
        "these build a Rich Live directly instead of asking UI.live():\n  "
        + "\n  ".join(offenders))


def test_the_engine_paints_no_status_spinner():
    """A `console.status(...)` spinner is a Rich Live that no `UI.live()` was asked for:
    it drew over the confirmation prompt, deadlocked under a workflow's swapped stdout, and
    draws nothing on the server's and the tray's piped stdout. The engine says what it is
    doing as a narration line instead. MUTATION: put the tool spinner back around
    `_execute_tool_and_spawns` in `Agent.chat_step` - red."""
    offenders = []
    for rel, text in _sources(STATUS_ALLOWED):
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if _CONSOLE_STATUS.search(line):
                offenders.append(f"{rel}:{lineno}: {stripped[:90]}")
    assert not offenders, (
        "these paint a Rich status spinner; publish a narration line instead "
        "(vaf.core.narration):\n  " + "\n  ".join(offenders))


def test_the_status_pattern_sees_each_spinner_shape():
    """The guard's pattern, on the shapes the engine used and on its clean neighbours."""
    hits = ['with UI.console.status("[bold cyan] Routing Tools...", spinner="dots"):',
            "with UI_Class.console.status(",
            'with console.status("Restoring..."):',
            "with self.console . status (msg):"]
    clean = ["res.status(404)", "console.status_line = 1", "mgr.status()",
             "my_console.status(x)"]
    for line in hits:
        assert _CONSOLE_STATUS.search(line), line
    for line in clean:
        assert not _CONSOLE_STATUS.search(line), line


def test_the_factory_hands_back_a_silent_stand_in_while_an_app_owns_the_screen():
    from vaf.cli.tui import UI, _NoopLive

    before = UI._app_mode
    try:
        UI.set_app_mode(True)
        live = UI.live("anything", refresh_per_second=12)
        assert isinstance(live, _NoopLive)
        # Unguarded call sites must keep working against it.
        live.start()
        live.update("x")
        live.refresh()
        live.stop()
        with live:
            pass
    finally:
        UI._app_mode = before


def test_the_factory_hands_back_a_real_live_when_the_screen_is_free():
    from rich.live import Live

    from vaf.cli.tui import UI

    before = UI._app_mode
    try:
        UI.set_app_mode(False)
        live = UI.live("anything", refresh_per_second=12)
        assert isinstance(live, Live)
    finally:
        UI._app_mode = before


def test_app_mode_reader_matches_the_writer():
    from vaf.cli.tui import UI

    before = UI._app_mode
    try:
        UI.set_app_mode(True)
        assert UI.app_mode_active() is True
        UI.set_app_mode(False)
        assert UI.app_mode_active() is False
    finally:
        UI._app_mode = before


def test_the_workflow_env_var_is_not_reused_as_the_app_switch():
    """VAF_IN_WORKFLOW_TERMINAL carries four unrelated meanings - among them an
    EARLY, sink-free return in UI.event that would cut the app's own narration.
    Using it as the screen-ownership switch would silence the very channel the
    app listens on."""
    import inspect

    from vaf.cli import tui as tui_mod

    source = inspect.getsource(tui_mod.UI.live)
    assert "VAF_IN_WORKFLOW_TERMINAL" not in source
    source = inspect.getsource(tui_mod.UI.app_mode_active)
    assert "environ" not in source


@pytest.mark.parametrize("mode", [True, False])
def test_coder_narration_goes_to_the_transcript_in_app_mode(mode, capsys, monkeypatch):
    """In app mode the coder's simple-mode lines must reach the app's listener of the event
    port (narration, `new_log`), not stdout under the alternate screen."""
    from vaf.cli.tui import UI, _print_narration
    from vaf.core import agent_events
    from vaf.tools.coder import CoderTUI

    seen = []
    monkeypatch.setattr(agent_events, "_listeners", (
        _print_narration,
        lambda e: seen.append((e.data["entry"]["source"], e.data["entry"]["message"]))))
    monkeypatch.setattr(UI, "_app_mode", mode)
    monkeypatch.delenv("VAF_IN_WORKFLOW_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    tui = CoderTUI.__new__(CoderTUI)
    tui._say("wrote three files")
    printed = capsys.readouterr().out
    if mode:
        assert seen == [("Coder", "wrote three files")]
        assert "wrote three files" not in printed
    else:
        assert "[Coder] wrote three files" in printed


# ── the decision that produces TOTAL SILENCE when it gets it wrong ──────────────────

@pytest.mark.parametrize("app_mode,in_workflow,expected", [
    (False, False, False),   # a normal terminal: full panel
    (False, True,  True),    # workflow terminal: lines, so the workflow keeps its output
    (True,  False, True),    # a full-screen app owns the screen: lines, into the transcript
    (True,  True,  True),
])
def test_coder_goes_quiet_whenever_the_screen_is_not_its_own(monkeypatch, app_mode,
                                                             in_workflow, expected):
    """Without this, `simple_mode` stays False under a full-screen app: the
    narration is buffered into a panel that renders into a no-op Live, so the
    user sees NO sign the coder is working."""
    from vaf.cli.tui import UI
    from vaf.tools.coder import CodingAgentTool

    monkeypatch.setenv("VAF_IN_WORKFLOW_TERMINAL", "1" if in_workflow else "")
    before = UI._app_mode
    try:
        UI.set_app_mode(app_mode)
        assert CodingAgentTool.quiet_output_mode() is expected
    finally:
        UI._app_mode = before


def _code_lines(func):
    """Source of a function with comment-only lines removed.

    Scanning source is a last resort - it is used here because both decisions
    sit inside very large `run()` methods that cannot be invoked in a test.
    Comments are stripped deliberately: an earlier guard in this repo matched
    its own explanatory comment and passed while the code was wrong.
    """
    import inspect
    return "\n".join(line for line in inspect.getsource(func).splitlines()
                     if not line.strip().startswith("#"))


def test_the_coder_run_actually_asks_for_quiet_mode():
    """The helper being right is worth nothing if `run()` hardcodes the flag -
    this is the wiring half, and it is the half that broke before."""
    from vaf.tools.coder import CodingAgentTool

    body = _code_lines(CodingAgentTool.run)
    assert "quiet_output_mode()" in body, (
        "run() no longer consults the quiet-mode decision")
    assert "simple_mode=False" not in body.replace(" ", "")
