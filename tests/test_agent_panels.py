# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's terminal panels of the coder, the research agent and the librarian are listeners of
their events.

`vaf/cli/agent_panels.py` paints the coder's panel from `coder_output` events (or prints its
lines where no panel fits), the research panel from `research_state` frames and `new_log`
lines, and the librarian's header from `librarian_state`; the three agents paint nothing and
import nothing of `vaf.cli`. Each test names the mutation that turns it red. The render is
asserted as text on a console that keeps what it was given; the fuzz feeds the panel wire data
of every shape and checks its invariants.
"""
import ast
import io
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core.terminal_text import TerminalConsole, terminal_text

ROOT = Path(__file__).resolve().parents[1]

_SGR = re.compile("\x1b\\[[0-9;]*m")
_OSC8 = re.compile("\x1b\\]8;([^;\x1b]*);([^\x1b]*)\x1b\\\\")


def _console():
    return TerminalConsole(file=io.StringIO(), force_terminal=True, width=120,
                           color_system="truecolor", legacy_windows=False)


def _plain(console) -> str:
    return _SGR.sub("", _OSC8.sub("", console.file.getvalue()))


def _frame(stage="Searching web 2/3", loop=2, sections=None, topic="Topic"):
    if sections is None:
        sections = [
            {"title": "Alpha", "status": "done", "words": 300, "targetWords": 500},
            {"title": "Beta", "status": "writing", "words": 120, "targetWords": 500},
            {"title": "Gamma", "status": "planned", "words": 0, "targetWords": 500},
        ]
    return {"topic": topic, "stage": stage, "sections": sections, "sectionsHtml": [],
            "sources": [], "wordsTarget": 1500, "loop": loop}


def _scratch_env(tmp_path) -> dict:
    """The whole environment (Windows needs it), with a scratch home and no local model."""
    env = dict(os.environ)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_DATA_HOME=str(tmp_path / "data"),
               XDG_CONFIG_HOME=str(tmp_path / "config"), XDG_CACHE_HOME=str(tmp_path / "cache"),
               LOCALAPPDATA=str(tmp_path / "data"), APPDATA=str(tmp_path / "config"),
               VAF_NO_LOCAL_INFERENCE="1",
               PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(ROOT), env.get("PYTHONPATH", "")) if p)
    return env


# ── the agents import nothing of vaf.cli ──────────────────────────────────────────────────

@pytest.mark.parametrize("module", ["vaf.tools.librarian", "vaf.tools.research_agent"])
def test_the_agent_loads_no_cli_module(module, tmp_path):
    """A fresh interpreter importing the agent loads no `vaf.cli*` module. MUTATION: put
    `from vaf.cli.themes import ThemeManager` back into research_agent.py - red."""
    code = (f"import sys, {module}\n"
            "print(sorted(m for m in sys.modules if m == 'vaf.cli' or m.startswith('vaf.cli.')))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=_scratch_env(tmp_path), timeout=120, cwd=str(tmp_path))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "[]", out.stdout


# ── the research panel's render ───────────────────────────────────────────────────────────

def test_the_panel_shows_the_active_section_and_its_words():
    """MUTATION: pick the last section instead of the first active one - red."""
    from vaf.cli.agent_panels import ResearchPanel

    panel = ResearchPanel()
    panel.apply_state(_frame())
    console = _console()
    console.print(panel)
    plain = _plain(console)
    assert "Section 2/3: Beta" in plain
    assert "Loop: 2" in plain and "Searching web 2/3" in plain
    assert "Words: " in plain and "120 / min 500" in plain
    assert "Start: Topic" in plain


def test_the_panel_falls_back_to_the_last_finished_section():
    from vaf.cli.agent_panels import ResearchPanel

    panel = ResearchPanel()
    panel.apply_state(_frame(stage="Finalizing", sections=[
        {"title": "Alpha", "status": "done", "words": 520, "targetWords": 500},
        {"title": "Beta", "status": "error", "words": 0, "targetWords": 500},
        {"title": "Gamma", "status": "planned", "words": 0, "targetWords": 500},
    ]))
    assert panel.current_section() == (2, 3, "Beta", 0, 500)
    panel.apply_state(_frame(sections=[{"title": "A", "status": "planned"}]))
    assert panel.current_section() is None
    console = _console()
    console.print(panel)
    plain = _plain(console)
    assert "Section: -" in plain and "Words: (n/a)" in plain


def test_the_word_bar_is_green_at_the_target():
    """Yellow below the target, green at it; the "ok" band is gone."""
    from vaf.cli.agent_panels import ResearchPanel

    panel = ResearchPanel()
    panel.apply_state(_frame(sections=[{"title": "A", "status": "writing", "words": 500,
                                        "targetWords": 500}]))
    line = panel.render().renderables[3]
    assert line.plain.startswith("Words: " + "●" * 28)
    assert "ok" not in line.plain
    assert any(span.style == "green" for span in line.spans)
    panel.apply_state(_frame(sections=[{"title": "A", "status": "writing", "words": 499,
                                        "targetWords": 500}]))
    line = panel.render().renderables[3]
    assert any(span.style == "yellow" for span in line.spans)


def test_the_research_log_is_text():
    """Moved from tests/test_terminal_markup.py with the panel. MUTATION: `Panel(logs)` back
    without `Text` - red (`[i]` vanishes and the concealed text is hidden)."""
    from vaf.cli.agent_panels import ResearchPanel

    panel = ResearchPanel()
    panel.add_line({"message": "section arr[i] [conceal]h[/conceal]", "level": "info"})
    console = _console()
    console.print(panel)
    out = console.file.getvalue()
    assert "section arr[i] [conceal]h[/conceal]" in _plain(console), out
    assert "\x1b[8m" not in out and ";8m" not in out, "hidden text"
    panel.add_line({"message": "search failed [/x]"})
    console.print(panel)
    assert "search failed [/x]" in _plain(console)


def test_a_long_log_line_is_cut_like_the_printer_cuts():
    """MUTATION: drop the cut in `ResearchPanel.add_line` - red."""
    from vaf.cli.agent_panels import ResearchPanel
    from vaf.cli.tui import NARRATION_PRINT_CAP

    panel = ResearchPanel()
    panel.add_line({"message": "x" * 50_000, "timestamp": "2026-01-02T03:04:05"})
    (line,) = panel.log_lines()
    assert line.startswith("03:04:05 ")
    assert line.endswith(f"({50_000 - NARRATION_PRINT_CAP} more characters)")
    assert len(line) < NARRATION_PRINT_CAP + 60


def test_a_huge_count_is_capped():
    """A count past what a float or Python's int-to-text limit takes would raise on Rich's
    refresh thread. MUTATION: drop `COUNT_CAP` from `_count` - red."""
    from vaf.cli.agent_panels import COUNT_CAP, ResearchPanel

    panel = ResearchPanel()
    for words, target in ((10**400, 1), (10**5000, 10**5000), (5, 10**400)):
        panel.apply_state(_frame(sections=[{"title": "A", "status": "writing",
                                            "words": words, "targetWords": target}]))
        console = _console()
        console.print(panel)
        assert f"{COUNT_CAP}" in _plain(console)


def test_the_log_keeps_the_last_fourteen_lines():
    from vaf.cli.agent_panels import LOG_LINES, ResearchPanel

    panel = ResearchPanel()
    for i in range(30):
        panel.add_line({"message": f"line {i}\nsecond half"})
    lines = panel.log_lines()
    assert len(lines) == LOG_LINES == 14
    assert lines[-1].endswith("line 29 second half")


# ── the fuzz ──────────────────────────────────────────────────────────────────────────────

_STATUSES = ("planned", "searching", "writing", "done", "error")


def _rand_text(rng, top):
    alphabet = "ab [/]x\n\r\t\x1b\x00]8;;é€" + "[bold]"
    return "".join(rng.choices(alphabet, k=rng.randint(0, top)))


def _rand_number(rng):
    return rng.choice([lambda: rng.randint(-10, 10**9), lambda: rng.random() * 1e6,
                       lambda: str(rng.randint(0, 99)), lambda: None,
                       lambda: float("nan"), lambda: float("inf"),
                       lambda: rng.choice([10**400, 10**5000, -10**400])])()


def _rand_section(rng):
    kind = rng.random()
    if kind < 0.1:
        return rng.choice([None, "x", 7, ["a"]])
    status = rng.choice([rng.choice(_STATUSES), _rand_text(rng, 8), rng.choice([None, 3, []])])
    return {"title": rng.choice([_rand_text(rng, 40), None, 5]), "status": status,
            "words": _rand_number(rng), "targetWords": _rand_number(rng)}


def _rand_frame(rng):
    shape = rng.random()
    if shape < 0.7:
        sections = [_rand_section(rng) for _ in range(rng.randint(0, 300))]
    else:
        sections = rng.choice([{"a": 1}, "sections", None])
    text_or_not = (lambda top: rng.choice([_rand_text(rng, top), None, 12, ["s"]]))
    return {"topic": text_or_not(5000), "stage": text_or_not(5000), "sections": sections,
            "loop": rng.choice([rng.randint(0, 50), "3", None])}


def _fuzz(draws: int, seed: int = 632) -> int:
    """Draw frames and log entries; return the number of invariant breaks (asserting each)."""
    from rich.console import Console

    from vaf.cli.agent_panels import LOG_LINES, SECTIONS_READ, ResearchPanel
    from vaf.cli.tui import NARRATION_PRINT_CAP

    rng = random.Random(seed)
    sink = Console(file=io.StringIO(), width=100, force_terminal=True, color_system=None,
                   legacy_windows=False)
    panel = ResearchPanel()
    for _ in range(draws):
        frame = _rand_frame(rng)
        panel.apply_state(frame)
        message = rng.choice([_rand_text(rng, rng.choice([80, 60_000])), None, 42,
                              {"nested": 1}])
        panel.add_line({"message": message, "timestamp": rng.choice([None, 5, "2026-x",
                                                                     "2026-01-02T03:04:05"])})
        if rng.random() < 0.05:
            panel.add_line(rng.choice([None, "entry", 3]))
        raw = frame["sections"]
        n = sum(1 for e in raw[:SECTIONS_READ] if isinstance(e, dict)) if isinstance(raw, list) else 0
        current = panel.current_section()
        assert current is None or 1 <= current[0] <= current[1] == n, (current, n)
        lines = panel.log_lines()
        assert len(lines) <= LOG_LINES
        suffix = len(f" ({60_000} more characters)") + len("00:00:00 Start: ")
        assert all(len(line) <= NARRATION_PRINT_CAP + suffix for line in lines)
        sink.file = io.StringIO()
        sink.print(panel)
        if current is None:
            assert "Section: -" in sink.file.getvalue()
    return 0


def test_the_panel_survives_any_wire_data():
    """300 seeded draws (`random.Random(632)`); `VAF_FUZZ_DRAWS` raises the count outside the
    suite. Invariants: no exception, the section index within 1..n (n = the dict entries read,
    at most 200) or `Section: -`, at most 14 log lines each cut, and the render completes.
    MUTATION: drop the dict check on a section entry - red; drop the `[:SECTIONS_READ]` bound -
    red; drop `COUNT_CAP` from `_count` - red (a count of 10**400 overflows the word bar)."""
    assert _fuzz(int(os.environ.get("VAF_FUZZ_DRAWS", "300"))) == 0


# ── the listener ──────────────────────────────────────────────────────────────────────────

class _RecLive:
    def __init__(self, log, renderable):
        self.log, self.renderable = log, renderable

    def start(self):
        self.log.append("start")

    def stop(self):
        self.log.append("stop")


@pytest.fixture
def panels(monkeypatch):
    """The panels module with a terminal that is ours, a recording `UI.live` and only its own
    listener on the port."""
    from vaf.cli import agent_panels
    from vaf.cli.tui import UI
    from vaf.core import agent_events

    log, headers = [], []
    monkeypatch.setattr(agent_panels, "_open", None)
    monkeypatch.setattr(agent_panels, "_librarian_pending", False)
    monkeypatch.setattr(agent_panels, "terminal_is_ours", lambda **k: True)
    monkeypatch.setattr(UI, "live", staticmethod(lambda r=None, **k: _RecLive(log, r)))
    monkeypatch.setattr(agent_events, "_listeners", (agent_panels._on_event,))
    monkeypatch.setattr(UI.console, "print", lambda *a, **k: headers.append(a))
    monkeypatch.setattr(agent_panels, "log", log, raising=False)
    monkeypatch.setattr(agent_panels, "headers", headers, raising=False)
    return agent_panels


def _send(event_type, data):
    from vaf.core import agent_events
    agent_events.publish(None, event_type, data, session_id="s1")


def test_the_listener_opens_fills_and_closes_one_panel(panels):
    """MUTATION: ignore the final stage in `_on_event` - red (no stop)."""
    from vaf.core.narration import narrate

    _send("research_state", _frame(stage="Profiling topic"))
    _send("research_state", _frame())
    assert panels.log == ["start"] and panels.panel_open()
    panel = panels._open[0]
    narrate("Research", "LINE_PROBE one")
    narrate("Librarian", "LINE_PROBE two")
    # Every source's line, the librarian's included: the printer is silent meanwhile.
    assert [line.split(" ", 1)[1] for line in panel.log_lines()] == [
        "Start: Topic", "LINE_PROBE one", "LINE_PROBE two"]
    assert panel.current_section()[2] == "Beta"
    _send("research_state", _frame(stage="Completed"))
    assert panels.log == ["start", "stop"] and not panels.panel_open()
    assert panel._stage == "Completed"
    # A line after the end goes nowhere near a closed panel.
    narrate("Research", "LINE_PROBE after")
    assert all("after" not in line for line in panel.log_lines())


@pytest.mark.parametrize("stage", ["Completed", "Stopped"])
def test_a_final_frame_never_opens_a_panel(panels, stage):
    _send("research_state", _frame(stage=stage))
    assert panels.log == [] and not panels.panel_open()


def test_no_panel_when_the_terminal_is_not_ours(panels, monkeypatch):
    """MUTATION: drop the `terminal_is_ours()` check in `_on_event` - red."""
    monkeypatch.setattr(panels, "terminal_is_ours", lambda **k: False)
    _send("research_state", _frame())
    _send("librarian_state", {"stage": "scanning"})
    assert panels.log == [] and panels.headers == []


def test_the_librarian_header_prints_once_per_run(panels):
    """A librarian run publishes one `scanning` frame, at its start. A run that raised before
    its `done` frame must not hide the next run's header. MUTATION: hold a "shown" flag until
    `done` again - red (the second run prints nothing)."""
    _send("librarian_state", {"stage": "scanning"})
    assert len(panels.headers) == 1
    # This run raised: no done frame. The next run still gets its header.
    _send("librarian_state", {"stage": "scanning"})
    assert len(panels.headers) == 2
    _send("librarian_state", {"stage": "done"})
    assert len(panels.headers) == 2


def test_a_window_prints_the_librarian_header_once(panels):
    """The window prints the header at its start; its run's own `scanning` frame does not
    print it again, and a run after the window does. MUTATION: drop the pending flag that
    `librarian_window` sets - red (two headers in the window)."""
    with panels.librarian_window():
        assert len(panels.headers) == 1
        _send("librarian_state", {"stage": "scanning"})
        assert len(panels.headers) == 1
    _send("librarian_state", {"stage": "scanning"})
    assert len(panels.headers) == 2


def test_the_windows_open_and_close_their_panels(panels):
    with panels.research_window():
        assert panels.panel_open()
    assert panels.log == ["start", "stop"] and not panels.panel_open()
    with panels.librarian_window():
        _send("librarian_state", {"stage": "scanning"})
    assert len(panels.headers) == 1
    with pytest.raises(RuntimeError):
        with panels.research_window():
            raise RuntimeError("boom")
    assert not panels.panel_open()


def test_a_panel_that_cannot_start_costs_the_run_nothing(panels, monkeypatch):
    """MUTATION: drop the try around `open_research_panel()` in `research_window` - red."""
    from vaf.cli.tui import UI

    def broken(*a, **k):
        raise RuntimeError("Only one live display may be active at once")

    monkeypatch.setattr(UI, "live", staticmethod(broken))
    ran = []
    with panels.research_window():
        ran.append(True)
    assert ran == [True] and not panels.panel_open()


class _Clock:
    """The panels module's clock: `monotonic` is set by the test, the rest is the real one."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


def test_a_silent_frame_panel_ends_after_the_research_budget(panels, monkeypatch):
    """A panel opened by a frame whose final frame never comes must not keep the printer
    silent for the rest of the process; a frame or a line restarts the silence. MUTATIONS:
    drop the expiry in `panel_open` - red; drop the activity stamp in `apply_state` - red;
    drop it in `add_line` - red. A window's panel never expires: its window closes it."""
    from vaf.core.bounded_run import tool_budget_seconds
    from vaf.core.narration import narrate
    from vaf.tools.research_agent import ResearchAgentTool

    clock = _Clock()
    monkeypatch.setattr(panels, "time", clock)
    _send("research_state", _frame())
    stale_after = panels._open[2]
    assert stale_after == tool_budget_seconds(ResearchAgentTool.__new__(ResearchAgentTool), {})
    clock.now += stale_after - 1
    narrate("Research", "a line just in time")
    clock.now += stale_after - 1
    assert panels.panel_open(), "a line restarts the silence"
    _send("research_state", _frame(stage="Summarizing 2/3"))
    clock.now += stale_after - 1
    assert panels.panel_open(), "a frame restarts the silence"
    clock.now += 2
    assert not panels.panel_open() and panels.log == ["start", "stop"]

    with panels.research_window():
        clock.now += 10**9
        assert panels.panel_open()


def test_a_stale_check_closes_only_the_panel_it_found(panels):
    """Between finding panel A stale and closing it, another thread may close A and open B;
    the stale check must not close B. MUTATION: `close_panel` without the identity check -
    red."""
    _send("research_state", _frame())
    first = panels._open[0]
    second = panels.ResearchPanel()
    replaced = (second, _RecLive(panels.log, second), None)

    def stale_and_replaced():
        panels._open = replaced
        return 10**9

    first.idle_seconds = stale_and_replaced
    assert panels.panel_open()
    assert panels._open is replaced and panels.log == ["start"]


def test_the_listener_never_raises_on_odd_events(panels):
    from vaf.core import agent_events
    for data in ({"stage": ["x"]}, {"stage": None, "sections": "s"}, {}):
        _send("research_state", data)
    panels._on_event(agent_events.AgentEvent("new_log", None, None, None, None, None, None,
                                             None, False))
    panels._on_event(object())


# ── the terminal question ─────────────────────────────────────────────────────────────────

class _Tty:
    def __init__(self, answer):
        self.answer = answer

    def isatty(self):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


_TERM = type("Term", (), {"is_terminal": True, "is_jupyter": False})()


def test_the_terminal_is_not_ours_under_an_app(monkeypatch):
    """Under a full-screen app the tty and the console both say yes, and a panel there shreds
    the app's screen. MUTATION: drop the app-mode clause of `terminal_is_ours` - red."""
    from vaf.cli.agent_panels import terminal_is_ours
    from vaf.cli.tui import UI

    monkeypatch.delenv("VAF_NONINTERACTIVE", raising=False)
    monkeypatch.setattr(UI, "_app_mode", False)
    assert terminal_is_ours(console=_TERM, stdout=_Tty(True)) is True, "premise"
    monkeypatch.setattr(UI, "_app_mode", True)
    assert terminal_is_ours(console=_TERM, stdout=_Tty(True)) is False


@pytest.mark.parametrize("case", ["no tty", "isatty raises", "noninteractive",
                                  "console no terminal", "jupyter"])
def test_the_terminal_probes_still_say_no(monkeypatch, case):
    from vaf.cli.agent_panels import terminal_is_ours
    from vaf.cli.tui import UI

    monkeypatch.setattr(UI, "_app_mode", False)
    monkeypatch.delenv("VAF_NONINTERACTIVE", raising=False)
    console = type("Term", (), {"is_terminal": case != "console no terminal",
                                "is_jupyter": case == "jupyter"})()
    stdout = _Tty({"no tty": False, "isatty raises": ValueError("closed")}.get(case, True))
    if case == "noninteractive":
        monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    assert terminal_is_ours(console=console, stdout=stdout) is False


# ── the printer is silent while a panel draws ─────────────────────────────────────────────

def test_the_printer_is_silent_while_a_panel_draws(monkeypatch):
    """The panel shows the line in its log; the printer would print it a second time above.
    MUTATION: drop the `panel_open()` check in `vaf.cli.tui._terminal_free` - red."""
    from vaf.cli import agent_panels
    from vaf.cli.tui import UI, _print_narration
    from vaf.core import agent_events
    from vaf.core.narration import narrate

    for var in ("VAF_IN_WORKFLOW_TERMINAL", "VAF_IN_SUBAGENT_TERMINAL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(UI, "_app_mode", False)
    printed = _console()
    monkeypatch.setattr(UI, "console", printed)
    monkeypatch.setattr(agent_panels, "_open", None)
    monkeypatch.setattr(UI, "live", staticmethod(lambda r=None, **k: _RecLive([], r)))
    monkeypatch.setattr(agent_events, "_listeners", (_print_narration, agent_panels._on_event))

    narrate("Research", "BEFORE_PROBE")
    assert "BEFORE_PROBE" in printed.file.getvalue(), "premise: the printer prints"
    panel = agent_panels.open_research_panel()
    try:
        narrate("Research", "DURING_PROBE")
        assert "DURING_PROBE" not in printed.file.getvalue()
        assert any("DURING_PROBE" in line for line in panel.log_lines())
    finally:
        agent_panels.close_panel()
    narrate("Research", "AFTER_PROBE")
    assert "AFTER_PROBE" in printed.file.getvalue()


# ── the wiring ────────────────────────────────────────────────────────────────────────────

def test_the_main_entry_imports_the_panels():
    """MUTATION: drop `import vaf.cli.agent_panels` from `vaf.main.main()` - red."""
    tree = ast.parse((ROOT / "vaf" / "main.py").read_bytes())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    imported = {alias.name for n in ast.walk(main) if isinstance(n, ast.Import)
                for alias in n.names}
    assert "vaf.cli.agent_panels" in imported


def test_the_listener_is_registered_once_at_import(tmp_path):
    """MUTATION: drop the `add_event_listener(_on_event)` at the end of the module - red."""
    code = ("import importlib, vaf.cli.agent_panels as p\n"
            "importlib.import_module('vaf.cli.agent_panels')\n"
            "import vaf.cli.agent_panels\n"
            "from vaf.core import agent_events as e\n"
            "print(e._listeners.count(p._on_event))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=_scratch_env(tmp_path), timeout=120, cwd=str(tmp_path))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "1"


def _branch(func: ast.FunctionDef, agent_type: str) -> list:
    """The statements of `run_subagent`'s `elif agent_type == "<agent_type>":` branch."""
    for node in ast.walk(func):
        if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Name) and node.test.left.id == "agent_type"
                and any(isinstance(c, ast.Constant) and c.value == agent_type
                        for c in node.test.comparators)):
            return node.body
    raise AssertionError(f"no branch for {agent_type}")


@pytest.mark.parametrize("agent_type,window", [("research_agent", "research_window"),
                                               ("librarian_agent", "librarian_window")])
def test_the_subagent_window_wraps_the_run_in_its_panel(agent_type, window):
    """`vaf subagent run` opens the window's panel itself, so it shows from the start, chat or
    not. MUTATION: call `tool.run` outside the `with` - red."""
    tree = ast.parse((ROOT / "vaf" / "cli" / "cmd" / "subagent.py").read_bytes())
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "run_subagent")
    body = _branch(func, agent_type)

    def is_tool_run(node):
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "run" and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "tool")

    withs = [n for stmt in body for n in ast.walk(stmt) if isinstance(n, ast.With)
             and any(isinstance(item.context_expr, ast.Call)
                     and isinstance(item.context_expr.func, ast.Attribute)
                     and item.context_expr.func.attr == window for item in n.items)]
    assert withs, f"no `with agent_panels.{window}()` in the {agent_type} branch"
    inside = [n for w in withs for stmt in w.body for n in ast.walk(stmt) if is_tool_run(n)]
    everywhere = [n for stmt in body for n in ast.walk(stmt) if is_tool_run(n)]
    assert inside and len(inside) == len(everywhere)


# ── the coder's panel ─────────────────────────────────────────────────────────────────────

_RUN = "run00001"


def _coder(kind, **fields):
    return {"kind": kind, "runId": _RUN, **fields}


def _coder_panel_with_a_run():
    from vaf.cli.agent_panels import CoderPanel

    panel = CoderPanel(_RUN, "Build the [demo] site")
    for event in (
        _coder("loop", loop=3),
        _coder("action", action="Writing [files]"),
        _coder("file", name="[slug].tsx", status="creating", size=10),
        _coder("file", name="main.py", status="creating", size=0),
        _coder("file_status", name="main.py", status="done", size=1234),
        _coder("tasks", tasks=[{"title": "Plan it", "status": "completed"},
                               {"title": "Write it", "status": "running"},
                               {"title": "Test it", "status": "pending"}]),
        _coder("line", line="said one"),
        _coder("response"),
        _coder("line", line="said [two]"),
        _coder("partial", text="typing now"),
        _coder("preview", file="app/[id].tsx", language="code", firstLine=976,
               code="\n".join(f"code line {i}" for i in range(976, 1001))),
    ):
        panel.apply(event)
    return panel


def test_the_coder_panel_shows_its_run():
    """Every part of the panel, from events alone.
    MUTATION: number the preview from 1 - red. MUTATION: show `o` for a running row - red."""
    panel = _coder_panel_with_a_run()
    console = _console()
    console.print(panel)
    plain = _plain(console)
    assert "Collaboration Mode Active" in plain and "Coder" in plain
    assert "Task: Build the [demo] site" in plain
    assert "Loop: 3" in plain and "Writing [files]" in plain
    assert "1,234B" in plain and "done" in plain
    assert "Tasks: 1/3" in plain and "* Plan it" in plain and "o Test it" in plain
    assert "o Write it" not in plain and "* Write it" not in plain
    assert "Coding Agent" in plain and "said [two]" in plain and "typing now" in plain
    assert "[NOTE] Response at " in plain
    numbered = {int(m.group(1)): m.group(2) for m in
                re.finditer(r"^\W*(\d+) (code line \d+|\.\.\. \(\d+ lines above\))", plain,
                            re.MULTILINE)}
    assert numbered[976] == "code line 976" and numbered[1000] == "code line 1000"
    assert numbered[975] == "... (975 lines above)"


def test_the_coder_panel_shows_a_bracketed_file_name():
    """A Next.js route file. The preview title is parsed by `Text.from_markup`, outside the
    console. MUTATION: drop the escape in the title - red; the files table's name cell back
    to a markup string - red."""
    panel = _coder_panel_with_a_run()
    console = _console()
    console.print(panel)
    plain = _plain(console)
    assert "Editing: app/[id].tsx" in plain
    assert "[slug].tsx" in plain


def test_the_plan_waits_for_its_first_rows():
    from vaf.cli.agent_panels import CoderPanel

    panel = CoderPanel(_RUN, "t")
    console = _console()
    console.print(panel)
    plain = _plain(console)
    assert "Planning tasks..." in plain and "Waiting for files..." in plain
    assert "Ready" in plain and "[dim]" not in plain


def test_responses_in_a_row_leave_one_separator_and_no_stale_partial_line():
    """A separator nothing followed is replaced, not stacked; a partial line a dropped stream
    left behind is gone when the retry starts.
    MUTATION: always append the separator - red. MUTATION: drop the partial-line reset of a
    `response` - red."""
    from vaf.cli.agent_panels import CoderPanel

    panel = CoderPanel(_RUN, "t")
    panel.apply(_coder("line", line="before"))
    panel.apply(_coder("response"))
    panel.apply(_coder("partial", text="Be"))       # the stream drops here and is retried
    panel.apply(_coder("stream_end"))
    panel.apply(_coder("response"))
    notes = [line for line in panel.stream_buffer if line.startswith("[NOTE] Response at ")]
    assert len(notes) == 1 and panel.stream_buffer[-1] == notes[0], panel.stream_buffer
    assert panel.current_line_buffer == ""


def test_a_file_status_keeps_what_it_does_not_name():
    from vaf.cli.agent_panels import CoderPanel

    panel = CoderPanel(_RUN, "t")
    panel.apply(_coder("file", name="a.py", status="writing", size=0))
    panel.apply(_coder("file_status", name="a.py", status="done", size=10))
    panel.apply(_coder("file_status", name="a.py"))
    panel.apply(_coder("file_status", name="b.py", status="error"))
    assert panel.files == {"a.py": {"status": "done", "size": 10},
                           "b.py": {"status": "error", "size": 0}}


def _painting_console(monkeypatch):
    """`open_coder_panel`'s own console, on a buffer: a real Live paints into it."""
    from vaf.cli import agent_panels
    from vaf.cli.tui import UI

    console = TerminalConsole(file=io.StringIO(), force_terminal=True, width=120,
                              legacy_windows=False)
    monkeypatch.setattr(agent_panels, "TerminalConsole", lambda **k: console)
    monkeypatch.setattr(agent_panels, "_open", None)
    monkeypatch.setattr(UI, "_app_mode", False)
    return console


def test_rich_paints_the_coder_panel_without_being_asked(monkeypatch):
    """A line and an action that reach the panel after it opened are on the terminal through
    Rich's own refresh thread, with no other call. Read before the close, whose last refresh
    would paint them anyway.
    MUTATION: hand `UI.live` a rendered frame instead of the panel itself - red."""
    from timing import wait_until

    from vaf.cli import agent_panels

    console = _painting_console(monkeypatch)
    panel = agent_panels.open_coder_panel(_coder("start", task="t"))
    try:
        panel.apply(_coder("line", line="line-after-open"))
        panel.apply(_coder("action", action="Action-X"))
        painted = wait_until(lambda: "line-after-open" in console.file.getvalue()
                             and "Action-X" in console.file.getvalue(), timeout=5)
    finally:
        agent_panels.close_panel(panel)
    assert painted, console.file.getvalue()[-2000:]


def test_a_coder_frame_that_fails_to_render_does_not_stop_the_painting(monkeypatch):
    """Rich's refresh thread ends on an exception from the renderable, and the panel would
    stay frozen for the rest of the run; a failing frame is one line instead.
    MUTATION: return self.render() without the try in `CoderPanel.__rich__` - red."""
    from timing import wait_until

    from vaf.cli import agent_panels

    console = _painting_console(monkeypatch)
    real, failed = agent_panels.CoderPanel.render, []

    def flaky(self):
        if not failed:
            failed.append(1)
            raise ValueError("a bad record")
        return real(self)

    monkeypatch.setattr(agent_panels.CoderPanel, "render", flaky)
    assert "could not be drawn" in str(agent_panels.CoderPanel(_RUN).__rich__())
    failed.clear()
    panel = agent_panels.open_coder_panel(_coder("start", task="t"))
    try:
        assert wait_until(lambda: failed, timeout=5), "no frame was rendered"
        panel.apply(_coder("line", line="drawn-after-a-failed-frame"))
        drawn = wait_until(lambda: "drawn-after-a-failed-frame" in console.file.getvalue(),
                           timeout=5)
    finally:
        agent_panels.close_panel(panel)
    assert drawn


# ── the coder's lanes ─────────────────────────────────────────────────────────────────────

_OSC52 = "\x1b]52;c;ZXZpbA==\x07"


@pytest.fixture
def coder_lanes(monkeypatch):
    """The panels' listener alone on the port, a recording `UI.live`, the screen free, no lane
    marker set and a terminal that is ours until a test says otherwise."""
    from vaf.cli import agent_panels
    from vaf.cli.tui import UI
    from vaf.core import agent_events

    log = []
    for var in ("VAF_IN_WORKFLOW_TERMINAL", "VAF_SPAWN_MODE", "VAF_NONINTERACTIVE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(agent_panels, "_open", None)
    monkeypatch.setattr(UI, "_app_mode", False)
    monkeypatch.setattr(UI, "live", staticmethod(lambda r=None, **k: _RecLive(log, r)))
    monkeypatch.setattr(agent_events, "_listeners", (agent_panels._on_event,))
    ours = {"answer": True}
    monkeypatch.setattr(agent_panels, "terminal_is_ours", lambda **k: ours["answer"])
    return SimpleNamespace(panels=agent_panels, log=log, ours=ours)


def _publish_run(run_id=_RUN):
    from vaf.core import agent_events

    for data in ({"kind": "start", "task": "t"}, {"kind": "line", "line": f"said {_OSC52}x"},
                 {"kind": "action", "action": "a"},
                 {"kind": "file_status", "name": "f", "status": "done", "size": 1234},
                 {"kind": "file_status", "name": "g", "status": "writing"},
                 {"kind": "line", "line": "   "}, {"kind": "end"}):
        agent_events.publish_declared("coder_output", {"runId": run_id, **data})


@pytest.mark.parametrize("lane,printed", [
    ("app", ""),
    ("workflow", "[Coder] said x\n[Coder] Written: f (1,234 bytes)\n"),
    ("piped", "said x\nWritten: f (1,234 bytes)\n"),
    ("elsewhere", ""),
    ("noninteractive only", ""),
])
def test_each_lane_shows_the_coder_its_way(coder_lanes, monkeypatch, capsys, lane, printed):
    """Where no panel fits, the coder's lines and finished files are printed, without their
    escape sequences; where nobody looks, nothing is.
    MUTATION: key the piped lane on `VAF_NONINTERACTIVE` - red. MUTATION: drop the app-mode
    clause of `_on_coder_output` - red. MUTATION: print without `terminal_text` - red."""
    from vaf.cli.tui import UI

    if lane == "app":
        monkeypatch.setattr(UI, "_app_mode", True)
    elif lane == "workflow":
        monkeypatch.setenv("VAF_IN_WORKFLOW_TERMINAL", "1")
    elif lane == "piped":
        monkeypatch.setenv("VAF_SPAWN_MODE", "piped")
        monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    elif lane == "elsewhere":
        coder_lanes.ours["answer"] = False
    else:
        monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
        coder_lanes.ours["answer"] = False
    _publish_run()
    assert capsys.readouterr().out == printed
    assert coder_lanes.log == [] and coder_lanes.panels._open is None


def test_a_terminal_of_its_own_shows_one_panel_per_run(coder_lanes, capsys):
    """The run's start opens the panel, closing an open research panel; another run's events
    change nothing; the run's end closes it.
    MUTATION: drop the `runId` check - red."""
    from vaf.core import agent_events

    panels = coder_lanes.panels
    research = panels.open_research_panel()
    agent_events.publish_declared("coder_output", _coder("start", task="Build"))
    assert coder_lanes.log == ["start", "stop", "start"]
    panel = panels._open[0]
    assert isinstance(panel, panels.CoderPanel) and panel is not research
    assert panels.panel_open()
    agent_events.publish_declared("coder_output", _coder("line", line="mine"))
    agent_events.publish_declared("coder_output", {"kind": "line", "line": "theirs",
                                                   "runId": "other"})
    agent_events.publish_declared("coder_output", {"kind": "end", "runId": "other"})
    assert panel.stream_buffer == ["mine"] and panels._open[0] is panel
    # A research frame neither fills nor closes the coder's panel.
    agent_events.publish_declared("research_state", _frame(stage="Completed"))
    assert panels._open[0] is panel
    agent_events.publish_declared("coder_output", _coder("end"))
    assert coder_lanes.log[-1] == "stop" and panels._open is None
    assert capsys.readouterr().out == ""


def test_a_second_run_replaces_the_first_ones_panel(coder_lanes):
    from vaf.core import agent_events

    panels = coder_lanes.panels
    agent_events.publish_declared("coder_output", _coder("start", task="first"))
    first = panels._open[0]
    agent_events.publish_declared("coder_output", {"kind": "start", "task": "second",
                                                   "runId": "run00002"})
    second = panels._open[0]
    assert second is not first and second.run_id == "run00002"
    agent_events.publish_declared("coder_output", _coder("end"))       # the first one's end
    assert panels._open[0] is second
    assert coder_lanes.log == ["start", "stop", "start"]


def test_no_panel_when_the_terminal_is_not_ours_for_the_coder(coder_lanes):
    from vaf.core import agent_events

    coder_lanes.ours["answer"] = False
    agent_events.publish_declared("coder_output", _coder("start", task="t"))
    agent_events.publish_declared("coder_output", _coder("line", line="x"))
    assert coder_lanes.log == [] and coder_lanes.panels._open is None


def test_the_coder_listener_never_raises_on_odd_events(coder_lanes):
    from vaf.core import agent_events

    panels = coder_lanes.panels
    agent_events.publish_declared("coder_output", _coder("start", task=None))
    for data in ({}, {"kind": None}, {"kind": "file", "runId": _RUN, "name": ["x"]},
                 {"kind": "tasks", "runId": _RUN, "tasks": "rows"},
                 {"kind": "preview", "runId": _RUN, "code": 5, "firstLine": "x"}):
        agent_events.publish_declared("coder_output", data)
    panels._on_event(SimpleNamespace(type="coder_output", data=None))
    assert isinstance(panels._open[0], panels.CoderPanel)


# ── the coder's fuzz ──────────────────────────────────────────────────────────────────────

_CODER_KINDS = ("start", "line", "action", "loop", "task", "file", "file_status", "preview",
                "tasks", "response", "stream_end", "partial", "end")


def _rand_coder_text(rng):
    alphabet = ("ab [/]x\n\r\t\x1b\x00\x07\x9b\x9d]8;;é€" + "[bold]" + "```" + "def "
                + "\x1b]52;c;ZQ==\x07" + "\x1b[2J" + "\x1bP1$r\x1b\\" + "<think>")
    top = rng.choice([0, 1, 60, 4000, 60_000])
    # A text past the printer's cap in one draw of five, so the cut is met often.
    size = rng.randint(4001, top) if top == 60_000 else rng.randint(0, top)
    return "".join(rng.choices(alphabet, k=size))


def _rand_coder_value(rng):
    if rng.random() < 0.7:
        return _rand_coder_text(rng)
    return rng.choice([None, 12, ["s"], {"x": 1}])


def _rand_coder_number(rng):
    return rng.choice([lambda: rng.randint(-10, 10**12), lambda: rng.random() * 1e6,
                       lambda: str(rng.randint(0, 99)), lambda: None])()


def _rand_coder_event(rng):
    # Mostly a kind the panel knows, so each of its branches meets odd fields often.
    kind = (rng.choice(_CODER_KINDS) if rng.random() < 0.85
            else rng.choice([_rand_coder_text(rng)[:8], 7, None]))
    event = {"kind": kind, "runId": rng.choice([_RUN, "other", None])}
    for key in ("line", "text", "action", "task", "name", "file", "status", "language"):
        if rng.random() < 0.5:
            event[key] = _rand_coder_value(rng)
    for key in ("size", "loop", "firstLine"):
        if rng.random() < 0.5:
            event[key] = _rand_coder_number(rng)
    if rng.random() < 0.5:
        event["code"] = rng.choice(["".join(rng.choices("ab\n{}()", k=rng.randint(0, 20_000))),
                                    None, 3])
    if rng.random() < 0.5:
        shape = rng.random()
        if shape < 0.7:
            # A long title only now and then: 300 rows of 60,000 characters would make the
            # draw's own text the cost of the test.
            event["tasks"] = [{"title": (_rand_coder_value(rng) if rng.random() < 0.02
                                         else rng.choice([_rand_text(rng, 80), None, 7])),
                               "status": rng.choice(["completed", "running", "pending", None,
                                                     5])}
                              if rng.random() < 0.9 else rng.choice(["row", None])
                              # Past the 200 rows the panel keeps in one list of two.
                              for _ in range(rng.choice([rng.randint(0, 30),
                                                         rng.randint(230, 300)]))]
        else:
            event["tasks"] = rng.choice([{"a": 1}, "tasks", None])
    return event


def _coder_fuzz(draws: int, seed: int = 658) -> int:
    """Apply random events to one panel and render it; return 0 (each invariant asserted)."""
    from rich.console import Console

    from vaf.cli.agent_panels import CODER_CODE_CHARS, CODER_ROWS_KEPT, CoderPanel
    from vaf.cli.tui import NARRATION_PRINT_CAP

    rng = random.Random(seed)
    sink = Console(file=io.StringIO(), width=120, force_terminal=True, color_system=None,
                   legacy_windows=False)
    panel = CoderPanel(_RUN, "t", console=sink)
    suffix = len(f" ({60_000} more characters)")
    for _ in range(draws):
        panel.apply(_rand_coder_event(rng))
        if rng.random() < 0.02:
            panel.apply(rng.choice([None, "event", 3]))
        assert len(panel.stream_buffer) <= 2 * panel.STREAM_LINES
        assert all(len(line) <= NARRATION_PRINT_CAP + suffix for line in panel.stream_buffer)
        assert len(panel.current_line_buffer) <= NARRATION_PRINT_CAP + suffix
        assert len(panel.files) <= CODER_ROWS_KEPT and len(panel.tasks) <= CODER_ROWS_KEPT
        preview = panel.active_code_preview
        assert preview is None or preview["filename"].startswith("Generating") or (
            len(preview["content"]) <= CODER_CODE_CHARS)
        sink.file = io.StringIO()
        sink.print(panel)
        assert "could not be drawn" not in sink.file.getvalue()
    return 0


def test_the_coder_panel_survives_any_event():
    """300 seeded draws (`random.Random(658)`); `VAF_FUZZ_DRAWS` raises the count outside the
    suite. Invariants: no exception, the render completes (no fallback line), at most 20
    stream lines each cut, at most 200 files and plan rows, at most 6000 characters of a
    preview's code.
    MUTATION: drop the `[:CODER_ROWS_KEPT]` bound on the plan rows - red. MUTATION: drop the
    cut of a line (`_text` returns the value) - red."""
    assert _coder_fuzz(int(os.environ.get("VAF_FUZZ_DRAWS", "300"))) == 0


def _old_say(prefix: str, text) -> str:
    """The reference: what the coder's own `_say` printed for one line, with a prefix."""
    text = str(text).strip()
    if not text:
        return ""
    return f"{prefix}{terminal_text(text)}\n"


def _lane_fuzz(draws: int, seed: int = 658) -> int:
    """Print random lines through both print lanes; compare with the old `_say`."""
    import contextlib

    from vaf.cli import agent_panels

    rng = random.Random(seed)
    for _ in range(draws):
        text = _rand_coder_text(rng)
        for env, prefix in ((("VAF_IN_WORKFLOW_TERMINAL", "1"), "[Coder] "),
                            (("VAF_SPAWN_MODE", "piped"), "")):
            buffer = io.StringIO()
            old = os.environ.get(env[0])
            os.environ[env[0]] = env[1]
            try:
                with contextlib.redirect_stdout(buffer):
                    agent_panels._on_coder_output({"kind": "line", "line": text,
                                                   "runId": _RUN})
            finally:
                if old is None:
                    os.environ.pop(env[0], None)
                else:
                    os.environ[env[0]] = old
            out = buffer.getvalue()
            assert not any(c in out for c in ("\x1b", "\x07", "\x9b", "\x9d")), repr(out[:200])
            assert out == _old_say(prefix, text), (repr(out[:200]), repr(text[:200]))
    return 0


def test_the_print_lanes_print_what_the_coder_printed(monkeypatch):
    """300 seeded draws (`random.Random(658)`); `VAF_FUZZ_DRAWS` raises the count outside the
    suite. Oracle: no escape or bell character reaches the output, and each line is exactly
    what the coder's own `_say` printed (`terminal_text` of the stripped line, with the
    lane's prefix).
    MUTATION: print without `terminal_text` - red. MUTATION: drop the strip in `coder_line` -
    red."""
    from vaf.cli.tui import UI

    for var in ("VAF_IN_WORKFLOW_TERMINAL", "VAF_SPAWN_MODE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(UI, "_app_mode", False)
    assert _lane_fuzz(int(os.environ.get("VAF_FUZZ_DRAWS", "300"))) == 0


def test_a_runs_later_events_reach_its_panel_whatever_the_markers_say(coder_lanes, monkeypatch,
                                                                       capsys):
    """The lane is decided at the run's start. An in-process workflow step sets
    `VAF_IN_WORKFLOW_TERMINAL` process-wide while another run's panel draws: that run's lines
    and its end still go to its panel, so the panel closes.
    MUTATION: decide the lane per event again (the marker checks before the open-panel
    check) - red (the end is printed away, the panel stays open)."""
    from vaf.core import agent_events

    panels = coder_lanes.panels
    agent_events.publish_declared("coder_output", _coder("start", task="t"))
    panel = panels._open[0]
    monkeypatch.setenv("VAF_IN_WORKFLOW_TERMINAL", "1")
    agent_events.publish_declared("coder_output", _coder("line", line="still mine"))
    agent_events.publish_declared("coder_output", _coder("end"))
    assert panel.stream_buffer == ["still mine"]
    assert panels._open is None and coder_lanes.log == ["start", "stop"]
    assert capsys.readouterr().out == ""
    # Another run in that step prints its lines, as the workflow terminal wants.
    agent_events.publish_declared("coder_output", {"kind": "line", "line": "theirs",
                                                   "runId": "run00002"})
    assert capsys.readouterr().out == "[Coder] theirs\n"


def test_the_later_of_two_starts_keeps_the_panel(coder_lanes, monkeypatch):
    """Two runs start at once on two threads. The one that opens last is the one installed:
    an earlier start that was still opening never replaces it afterwards.
    MUTATION: open without `_coder_opening` - red (the first start, released last, wins)."""
    import threading

    from timing import wait_until

    from vaf.cli.tui import UI

    panels = coder_lanes.panels
    entered, release, log = threading.Event(), threading.Event(), []

    class _SlowFirstLive:
        def __init__(self, renderable):
            self.renderable = renderable

        def start(self):
            if self.renderable.run_id == "first":
                entered.set()
                release.wait(10)
            log.append(("start", self.renderable.run_id))

        def stop(self):
            log.append(("stop", self.renderable.run_id))

    monkeypatch.setattr(UI, "live", staticmethod(lambda r=None, **k: _SlowFirstLive(r)))
    first = threading.Thread(target=panels.open_coder_panel,
                             args=({"runId": "first", "task": "a"},))
    first.start()
    assert entered.wait(10)
    second = threading.Thread(target=panels.open_coder_panel,
                              args=({"runId": "second", "task": "b"},))
    second.start()
    # Without the lock the second start finishes here, while the first one still opens.
    wait_until(lambda: not second.is_alive(), timeout=0.5)
    release.set()
    first.join(10)
    second.join(10)
    assert panels._open[0].run_id == "second", log
    assert ("stop", "first") in log and ("stop", "second") not in log


def test_an_unchanged_preview_from_the_stream_expires(coder_lanes):
    """Code found in the stream (an open fence) is stamped when it is new, so a preview whose
    code no longer changes goes after its ten seconds and does not come back.
    MUTATION: stamp the found code on every frame again - red."""
    from vaf.cli.agent_panels import CoderPanel

    panel = CoderPanel(_RUN, "t")
    panel.apply(_coder("line", line="```python"))
    panel.apply(_coder("line", line="print('a fairly long line of code')"))
    console = _console()
    console.print(panel)
    assert "Generating..." in _plain(console)
    panel.active_code_preview["timestamp"] -= 11
    for _ in range(2):
        console = _console()
        console.print(panel)
        assert "Generating..." not in _plain(console)
    # New code shows again.
    panel.apply(_coder("line", line="print('the next line')"))
    console = _console()
    console.print(panel)
    assert "Generating..." in _plain(console)


def test_the_empty_stream_box_keeps_its_old_look():
    """`Ready` dim and the wait for the model yellow, as the old markup meant them.
    MUTATION: drop the placeholder style - red."""
    from vaf.cli.agent_panels import CoderPanel

    for live, word, color in ((False, "Ready", None),
                              (True, "Waiting for model response...", "yellow")):
        panel = CoderPanel(_RUN, "t")
        panel.stream_active = live        # a live stream with no line yet
        console = _console()
        segments = [s for s in console.render(panel) if s.text.strip() == word]
        assert segments, word
        style = segments[0].style
        if color is None:
            assert style.dim, style
        else:
            assert style.color is not None and style.color.name == color, style
