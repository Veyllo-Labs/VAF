# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's terminal panels of the research agent and the librarian are listeners of the live views.

`vaf/cli/agent_panels.py` paints the research panel from `research_state` frames and `new_log`
lines, and the librarian's header from `librarian_state`; the two agents paint nothing and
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

import pytest

from vaf.core.terminal_text import TerminalConsole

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
