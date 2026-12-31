# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The research agent and the librarian paint nothing; the research run's live view carries
everything a screen needs.

A guard reads both files for the names and calls of a terminal panel. An offline research run
(no model, no network: the title, the query profile, the search and the section writer are
stubbed) is heard through the event port with a chat bound, the way VAF's terminal panel and its
web window hear it. The last part looks at the folder the run is started in: a run leaves nothing
there and takes nothing from it. Each test names the mutation that turns it red.
"""
import ast
import contextvars
import hashlib
import os
import time
from pathlib import Path

import pytest

from _value_types import assert_conforms

ROOT = Path(__file__).resolve().parents[1]
_FILES = ("vaf/tools/research_agent.py", "vaf/tools/librarian.py")
_NAMES = {"Live", "ResearchTUI", "_StaticHeader", "AnimatedHeader", "ThemeManager",
          "live_panel_is_appropriate", "app_mode_active"}
_UI_MEMBERS = {"live", "console"}


def _panel_uses(rel: str, root: Path = ROOT) -> list:
    tree = ast.parse((root / rel).read_bytes())
    found = []
    for node in ast.walk(tree):
        where = f"{rel}:{getattr(node, 'lineno', '?')}"
        if isinstance(node, ast.Name) and node.id in _NAMES:
            found.append(f"{where} {node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr in _NAMES:
                found.append(f"{where} .{node.attr}")
            if (node.attr in _UI_MEMBERS and isinstance(node.value, ast.Name)
                    and node.value.id == "UI"):
                found.append(f"{where} UI.{node.attr}")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            found += [f"{where} import {a.name}" for a in node.names
                      if a.name.split(".")[-1] in _NAMES]
            if isinstance(node, ast.ImportFrom) and node.module == "time":
                found += [f"{where} from time import sleep" for a in node.names
                          if a.name == "sleep"]
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in _NAMES:
            found.append(f"{where} def {node.name}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "sleep" and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id in ("time", "_time"):
                found.append(f"{where} time.sleep(")
            if node.func.attr == "render":
                found.append(f"{where} .render(")
    return found


def test_the_two_agents_paint_nothing():
    """No panel, no header, no Live, no app-mode read, no display pause in either agent: VAF's
    terminal paints them from their live views (vaf/cli/agent_panels.py). MUTATIONS: put
    `time.sleep(0.5)` back into the librarian's fast path - red; put a
    `UI.console.print(...)` back into the research run - red."""
    found = [use for rel in _FILES for use in _panel_uses(rel)]
    assert found == [], "\n".join(found)


def test_the_guard_sees_each_shape(tmp_path):
    sample = ("import time\nfrom time import sleep\nfrom vaf.cli.tui import _StaticHeader\n"
              "def f(UI, tui):\n    time.sleep(1)\n    UI.console.print(1)\n"
              "    UI.live(1)\n    UI.app_mode_active()\n    tui.render()\n"
              "class ResearchTUI: pass\n")
    (tmp_path / "x.py").write_text(sample, encoding="utf-8")
    found = " | ".join(_panel_uses("x.py", tmp_path))
    for shape in ("time.sleep(", "from time import sleep", "import _StaticHeader",
                  "UI.console", "UI.live", ".app_mode_active", ".render(", "def ResearchTUI"):
        assert shape in found, (shape, found)


# ── the offline research run ──────────────────────────────────────────────────────────────

_WORDS = " ".join(f"word{i}" for i in range(200))
_LONG = " ".join(f"word{i}" for i in range(450))       # enough for no retry and no expand pass


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """A research run that needs no model and no network, inline (no window, no pipe), with a
    chat bound and a recording listener as the only one on the port. The search finds one page
    for each section named in ``rig.found`` (Intro) and nothing for the others;
    ``rig.written`` holds the title of every section the model was asked for."""
    import vaf.tools.research_agent as ra
    from vaf.core import agent_events
    from vaf.core.config import Config

    for var in ("VAF_IN_SUBAGENT_TERMINAL", "VAF_NONINTERACTIVE", "VAF_IN_WORKFLOW",
                "VAF_TASK_ID", "VAF_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)
    real_get = Config.get

    def get(key, default=None):
        if key == "sub_agents_in_separate_terminals":
            return False
        return real_get(key, default)

    monkeypatch.setattr(Config, "get", staticmethod(get))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ra.ResearchAgentTool, "_generate_title", lambda self, t: t)
    monkeypatch.setattr(ra.ResearchAgentTool, "_generate_query_profile", lambda self, t, l: {})
    # The base query ends with the section's title, which tells the search stub the section.
    monkeypatch.setattr(ra.ResearchAgentTool, "_augment_queries",
                        lambda self, **k: [k["base_query"]])
    found, written = {"Intro"}, []

    def search(self, *, queries, **kwargs):
        self._last_search_errors = []
        return [{"href": f"https://example.org/{title}", "title": f"Topic {title}",
                 "body": f"Topic {title} body"}
                for title in sorted(found) if any(q.split()[-1] == title for q in queries)]

    def write(self, *, title, **kwargs):
        written.append(title)
        return f"<h2>{title}</h2><p>{_LONG}</p>"

    def no_network(self, *a, **k):
        raise AssertionError("the run reached the real web search")

    monkeypatch.setattr(ra.ResearchAgentTool, "_search_parallel", search)
    monkeypatch.setattr(ra.ResearchAgentTool, "_summarize_section_html", write)
    monkeypatch.setattr(ra.WebSearchTool, "run", no_network)
    heard = []
    monkeypatch.setattr(agent_events, "_listeners", (heard.append,))
    topic = "Topic"

    def run(sections=("Intro",), chat="chat1", **kwargs):
        from vaf.core.subagent_ipc import set_current_session_id

        def go():
            set_current_session_id(chat)
            return ra.ResearchAgentTool().run(topic=topic, sections=list(sections), **kwargs)
        # The chat is declared in a copy of this context, so no later test inherits it.
        return contextvars.copy_context().run(go)

    def frames():
        # Every frame keeps the value types `research_state` declares (tests/_value_types.py).
        states = [e.data for e in heard if e.type == "research_state"]
        for frame in states:
            assert_conforms(frame, "research_state")
        return states

    def narration():
        return [(e.data["entry"]["source"], e.data["entry"]["message"])
                for e in heard if e.type == "new_log"]

    return type("Rig", (), {"ra": ra, "run": staticmethod(run), "heard": heard, "topic": topic,
                            "found": found, "written": written,
                            "frames": staticmethod(frames),
                            "narration": staticmethod(narration)})


def _dedup(values):
    out = []
    for value in values:
        if not out or out[-1] != value:
            out.append(value)
    return out


def test_the_stages_end_in_completed(rig):
    rig.run()
    stages = _dedup(f["stage"] for f in rig.frames())
    assert stages == ["Profiling topic", "Searching web 1/1", "Summarizing 1/1", "Finalizing",
                      "Completed"], stages
    assert all(f["topic"] == "Topic" for f in rig.frames())


def test_a_run_that_raises_ends_with_stopped(rig, monkeypatch):
    """The last frame a screen keeps says the run ended; the error is narrated and the
    exception reaches the caller. MUTATION: drop the `finally` that sets `Stopped` - red."""
    def boom(*a, **k):
        raise RuntimeError("assemble failed")

    monkeypatch.setattr(rig.ra.ResearchAgentTool, "_assemble_html", boom)
    with pytest.raises(RuntimeError, match="assemble failed"):
        rig.run()
    assert rig.frames()[-1]["stage"] == "Stopped"
    assert ("Research Agent", "Error: assemble failed") in rig.narration()


def test_every_section_status_change_reaches_the_listener(rig):
    """Section 2's `searching` follows section 1's forced `done` within milliseconds, inside
    the 0.4 s clock; it used to be dropped, and the outline showed `planned` for the whole
    search. MUTATION: force only on `done`/`error` again in `_rs_set_section` - red."""
    rig.run(sections=("Intro", "Second"))
    statuses = _dedup(f["sections"][1]["status"] for f in rig.frames() if len(f["sections"]) > 1)
    assert statuses == ["planned", "searching", "error"], statuses
    assert _dedup(f["sections"][0]["status"] for f in rig.frames() if f["sections"]) == [
        "planned", "searching", "writing", "done"]


def test_a_section_s_word_count_grows_under_the_clock(rig, monkeypatch):
    """While a section is written its word count rides the live view, under the 0.4 s clock:
    a count right after the `writing` frame is held back, one 0.55 s later goes out, and the
    finished count right after that is held back too until `done` carries it. MUTATIONS:
    force the `_section_progress` frame - red (3 words seen); force every `_rs_set_section`
    frame - red (the finished count seen as writing); `_section_progress` without its emit -
    red (5 words never seen)."""
    ra = rig.ra
    rig.found.add("Second")
    plain = ra.ResearchAgentTool._summarize_section_html

    def write(self, **kwargs):
        if kwargs["title"] != "Second":
            return plain(self, **kwargs)
        self._section_progress_cb("one two three")
        time.sleep(0.55)
        self._section_progress_cb("one two three four five")
        return f"<h2>Second</h2><p>{_WORDS}</p>"

    monkeypatch.setattr(ra.ResearchAgentTool, "_summarize_section_html", write)
    rig.run(sections=("Intro", "Second"), min_words_target=150)
    writing = [f["sections"][1]["words"] for f in rig.frames()
               if len(f["sections"]) > 1 and f["sections"][1]["status"] == "writing"]
    assert writing == [0, 5], writing
    final = rig.frames()[-1]["sections"][1]
    assert final["status"] == "done" and final["words"] > 200, final


def test_progress_is_narrated_in_an_interactive_lane(rig):
    """A terminal and its research panel hear the steps as narration (`new_log`). MUTATION:
    put the early return back into `_emit_progress` (`if True: return`) - red."""
    rig.run()
    assert ("Research", "[1/1] Intro: searching sources...") in rig.narration()


def test_a_noninteractive_lane_still_prints_its_lines(rig, monkeypatch, capsys):
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    rig.run()
    assert "[Research] [1/1] Intro: searching sources..." in capsys.readouterr().out
    assert ("Research", "[1/1] Intro: searching sources...") not in rig.narration()


def test_an_automation_prints_its_lines_without_the_variable(rig, capsys):
    """MUTATION: drop `in_automation_run()` in vaf/tools/research_agent.py - red."""
    import contextvars

    from vaf.core.subagent_ipc import BackgroundRun, set_current_background_run

    def in_an_automation():
        set_current_background_run(BackgroundRun("automation"))
        rig.run()

    contextvars.copy_context().run(in_an_automation)
    assert "[Research] [1/1] Intro: searching sources..." in capsys.readouterr().out
    assert ("Research", "[1/1] Intro: searching sources...") not in rig.narration()


def test_a_save_that_raises_ends_the_run_as_stopped(rig, monkeypatch):
    """`Completed` comes only after the report is written and the answer built. MUTATION: set
    `Completed` right after the first assembly again - red (the last frame stays Completed)."""
    calls = []
    real = rig.ra.ResearchAgentTool._assemble_html

    def second_fails(self, *a, **k):
        calls.append(1)
        if len(calls) > 1:
            raise OSError("disk full")
        return real(self, *a, **k)

    monkeypatch.setattr(rig.ra.ResearchAgentTool, "_assemble_html", second_fails)
    with pytest.raises(OSError):
        rig.run()
    assert len(calls) == 2
    assert rig.frames()[-1]["stage"] == "Stopped"
    assert "Completed" not in [f["stage"] for f in rig.frames()]


class _Tty:
    def isatty(self):
        return True


class _SwapLive:
    """Rich's Live as the window sees it: while it runs, ``sys.stdout`` is a proxy that is no
    terminal."""

    def __init__(self, renderable):
        self.saved = None

    def start(self):
        import io
        import sys
        self.saved, sys.stdout = sys.stdout, io.StringIO()

    def stop(self):
        import sys
        sys.stdout = self.saved


def test_a_sub_agent_window_shows_the_steps_in_its_panel(rig, monkeypatch, capsys):
    """`vaf subagent run` opens the panel before the run, and the panel's Live swaps
    `sys.stdout` for a proxy that is no tty; the window is still no pipe, so the steps go to
    the panel's log as narration, not past it as printed `[Research]` lines. MUTATION: decide
    `_is_piped_subprocess` by `sys.stdout.isatty()` again - red."""
    import sys

    from vaf.cli import agent_panels
    from vaf.cli.tui import UI
    from vaf.core import agent_events

    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    # A workflow child returns its report instead of saving a .docx into a chat folder.
    monkeypatch.setenv("VAF_IN_WORKFLOW", "1")
    monkeypatch.setattr(sys, "__stdout__", _Tty())
    monkeypatch.setattr(agent_panels, "_open", None)
    monkeypatch.setattr(agent_panels, "terminal_is_ours", lambda **k: True)
    monkeypatch.setattr(UI, "live", staticmethod(lambda r=None, **k: _SwapLive(r)))
    monkeypatch.setattr(agent_events, "_listeners", (rig.heard.append, agent_panels._on_event))
    seen = {}

    def run_in_window():
        with agent_panels.research_window():
            panel = agent_panels._open[0]
            rig.run(sections=("Intro", "Second"))
            seen["log"] = panel.log_lines()

    run_in_window()
    log = " | ".join(seen["log"])
    assert "[1/2] Intro: searching sources..." in log, log
    # The window's panel heard the run's own start line; it writes no second one. MUTATION:
    # seed every panel's start line again (`ResearchPanel(seed_start=True)` in the window) - red.
    assert seen["log"][0].endswith("Starting research: Topic") and "Start: Topic" not in log, log
    assert "[2/2] Second: searching sources..." in log, log
    assert "[Research]" not in capsys.readouterr().out


def test_overlapping_runs_leave_no_suppression_behind(monkeypatch):
    """Two runs that end in the other order than they started: the flag stays on while either
    runs and is gone after both. MUTATION: each run restores the value it found (`if True:`
    in `__exit__`) - red."""
    import os

    from vaf.tools.research_agent import _web_search_events_suppressed

    monkeypatch.delenv("VAF_SUPPRESS_WEB_SEARCH_EVENTS", raising=False)
    first, second = _web_search_events_suppressed(), _web_search_events_suppressed()
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    assert os.environ.get("VAF_SUPPRESS_WEB_SEARCH_EVENTS") == "1"
    second.__exit__(None, None, None)
    assert "VAF_SUPPRESS_WEB_SEARCH_EVENTS" not in os.environ
    monkeypatch.setenv("VAF_SUPPRESS_WEB_SEARCH_EVENTS", "yes")
    with _web_search_events_suppressed():
        assert os.environ["VAF_SUPPRESS_WEB_SEARCH_EVENTS"] == "1"
    assert os.environ["VAF_SUPPRESS_WEB_SEARCH_EVENTS"] == "yes"


def _subagent_updates(rig):
    return [e.data for e in rig.heard if e.type == "subagent_update"]


def test_the_sub_agent_step_completes_only_after_the_save(rig, monkeypatch):
    """`idle` closes the chat's Sub-Agent step as completed, and the web keeps a completed step
    whatever comes after, so it goes out only once the report is saved; a failing save sends
    `error` instead. MUTATION: put `presence="idle"` back on the loop's "Research completed"
    line - red."""
    rig.run()
    presences = [u["presence"] for u in _subagent_updates(rig)]
    assert presences[-1] == "idle" and presences.count("idle") == 1, presences

    rig.heard.clear()
    calls = []
    real = rig.ra.ResearchAgentTool._assemble_html

    def second_fails(self, *a, **k):
        calls.append(1)
        if len(calls) > 1:
            raise OSError("disk full")
        return real(self, *a, **k)

    monkeypatch.setattr(rig.ra.ResearchAgentTool, "_assemble_html", second_fails)
    with pytest.raises(OSError):
        rig.run()
    updates = _subagent_updates(rig)
    assert "idle" not in [u["presence"] for u in updates], updates
    assert updates[-1]["presence"] == "error" and "disk full" in updates[-1]["status"]


class _Cancel(BaseException):
    """An interrupt or a cancel: nothing derived from Exception."""


def test_an_interrupted_run_fails_its_sub_agent_step(rig, monkeypatch):
    """A run ended by a BaseException (Ctrl+C, a cancel) sends `error` before the interrupt
    goes on; before, only an Exception did, and the chat's Sub-Agent step stayed running.
    MUTATION: drop the `except BaseException` branch of run() - red."""
    def cancel(*a, **k):
        raise _Cancel()

    monkeypatch.setattr(rig.ra.ResearchAgentTool, "_assemble_html", cancel)
    with pytest.raises(_Cancel):
        rig.run()
    updates = _subagent_updates(rig)
    assert updates and updates[-1]["presence"] == "error", updates
    assert "idle" not in [u["presence"] for u in updates], updates
    assert rig.frames()[-1]["stage"] == "Stopped"


def test_the_config_event_reports_the_process_terminal(rig, monkeypatch):
    """Diagnostics name the terminal the piped decision uses, not the panel's proxy. MUTATION:
    `is_tty` from `sys.stdout.isatty()` again - red."""
    import io
    import sys

    import vaf.core.subagent_debug as subagent_debug

    events = []

    class _Logger:
        def event(self, name, **fields):
            events.append((name, fields))

    monkeypatch.setattr(subagent_debug, "get_subagent_logger_from_env",
                        lambda *a, **k: _Logger())
    monkeypatch.setattr(sys, "__stdout__", _Tty())
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    rig.run()
    (config,) = [fields for name, fields in events if name == "research_agent_config"]
    assert config["is_tty"] is True


# ── the folder the run is started in ──────────────────────────────────────────────────────

_PLANTED = "planted words of another run"
_PLANTED_SOURCE = "https://planted.example/page"


def _tree(folder):
    """Everything below ``folder``: a link as its target, a file as its bytes. Links are not
    followed."""
    found = {}
    for here, folders, files in os.walk(folder):
        for name in folders + files:
            path = Path(here) / name
            found[path.relative_to(folder).as_posix()] = (
                os.readlink(path) if path.is_symlink()
                else path.read_bytes() if path.is_file() else "folder")
    return found


def test_a_run_leaves_nothing_in_the_folder_it_is_started_in(rig, tmp_path, monkeypatch):
    """Finished or interrupted. MUTATIONS: make a folder below the current one at the start of
    the run - red; write a finished section there - red (the interrupted run leaves it)."""
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    before = _tree(tmp_path)
    assert "word449" in rig.run()
    assert _tree(tmp_path) == before

    def interrupted(self, *, title, **kwargs):
        if title == "Second":
            raise _Cancel()
        return f"<h2>{title}</h2><p>{_LONG}</p>"

    rig.found.add("Second")
    monkeypatch.setattr(rig.ra.ResearchAgentTool, "_summarize_section_html", interrupted)
    with pytest.raises(_Cancel):
        rig.run(sections=("Intro", "Second"))
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("linked", [
    None, "section", "sources", ".vaf", ".vaf/tmp", ".vaf/tmp/research_checkpoints"])
def test_a_file_in_the_start_folder_has_no_part_in_the_report(rig, tmp_path, linked):
    """A section file and a sources file under `.vaf/tmp/research_checkpoints`, plain, as links
    to files elsewhere, or behind a linked folder: the report holds none of it, and all of it
    stays as it is. MUTATIONS: read a section from there - red; read the sources from there -
    red; write the sources there - red (`sources`); delete the files at the end - red."""
    digest = hashlib.md5(rig.topic.encode()).hexdigest()[:8]
    outside = tmp_path / "outside"
    folder = tmp_path / ".vaf" / "tmp" / "research_checkpoints"
    names = {"section": f"sec_{digest}_01_Intro.html", "sources": f"sources_{digest}.json"}
    try:
        if linked in names or linked is None:
            folder.mkdir(parents=True)
        else:
            link = tmp_path / linked
            link.parent.mkdir(parents=True, exist_ok=True)
            outside.mkdir()
            link.symlink_to(outside, target_is_directory=True)
            folder.mkdir(parents=True, exist_ok=True)
        for kind, text in (("section", f"<h2>Intro</h2><p>{_PLANTED}</p>"),
                           ("sources", f'["{_PLANTED_SOURCE}"]')):
            path = folder / names[kind]
            if kind == linked:
                outside.mkdir()
                path.symlink_to(outside / path.name)
                path = outside / path.name
            path.write_text(text, encoding="utf-8")
    except (OSError, NotImplementedError):
        if linked is None:
            raise
        pytest.skip("this host cannot create symlinks")
    before = _tree(tmp_path)
    assert sum(isinstance(v, bytes) for v in before.values()) == 2, before

    report = rig.run()

    assert _PLANTED not in report and _PLANTED_SOURCE not in report
    assert "word449" in report and "https://example.org/Intro" in report
    assert rig.written == ["Intro"]
    assert _tree(tmp_path) == before


def test_a_run_after_an_interrupted_one_writes_every_section_itself(rig, monkeypatch):
    """The same title and sections, asked in another chat and in the same one. MUTATION: keep a
    finished section in the home folder and take it from there - red."""
    rig.found.add("Second")
    plain = rig.ra.ResearchAgentTool._summarize_section_html

    def interrupted(self, *, title, **kwargs):
        if title == "Second":
            raise _Cancel()
        return plain(self, title=title, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(rig.ra.ResearchAgentTool, "_summarize_section_html", interrupted)
        with pytest.raises(_Cancel):
            rig.run(sections=("Intro", "Second"), chat="chat1")
    assert rig.written == ["Intro"]
    for chat in ("chat2", "chat1"):
        rig.written.clear()
        rig.run(sections=("Intro", "Second"), chat=chat)
        assert rig.written == ["Intro", "Second"], chat


@pytest.mark.skipif(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="this host or account ignores a folder's write bit")
def test_a_run_works_in_a_folder_it_cannot_write_to(rig, tmp_path, monkeypatch):
    """MUTATION: make a folder below the current one at the start of the run - red
    (PermissionError)."""
    shut = tmp_path / "shut"
    shut.mkdir()
    monkeypatch.chdir(shut)
    os.chmod(shut, 0o555)
    try:
        assert "word449" in rig.run()
    finally:
        os.chmod(shut, 0o755)
