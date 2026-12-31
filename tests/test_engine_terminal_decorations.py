# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The engine paints nothing on a terminal: what it is doing is a narration line.

The engine used to decorate the terminal itself: Rich `console.status` spinners around the
router, the intent check, the workflow match, a tool call and the automation name; three
`UI.print` advice lines in `load_model`; and the whole `vaf automation` command group lived in
`vaf/core/automation.py`. A spinner draws only in a plain terminal (the server's and the
tray's stdout is piped, and the terminal app captures stdout), it once deadlocked under a
workflow's swapped stdout and hid the trust gate's prompt, and every one of them was an engine
import of `vaf.cli`. The narration line each spinner sat behind stays; a terminal shows it
through VAF's printer, a browser in its step list, an application through
`vaf.add_event_listener`.

Pinned here: the tool call is one dispatch for every tool, the narration lines keep their
source, text and style, `load_model` narrates its advice, the automation name is announced
as a step, and the automation CLI lives in `vaf/cli/cmd/automation.py`. The import counts are
the ratchet's (`tests/test_engine_upward_calls_ratchet.py`), the spinner ban is
`tests/test_live_display_ownership.py`, and the speech meter is
`tests/test_speech_capture_contract.py`.
"""
import ast
import re
from pathlib import Path

import pytest

import vaf
from vaf.core.platform import Platform
from vaf.core.tool_dispatch import ToolCallOutcome

ROOT = Path(__file__).resolve().parents[1]
AGENT_PY = ROOT / "vaf" / "core" / "agent.py"
SESSION = "green123456"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes())


def _method(tree: ast.Module, cls: str, name: str) -> ast.FunctionDef:
    klass = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    return next(n for n in klass.body
                if isinstance(n, ast.FunctionDef) and n.name == name)


def _calls_of(node, attr: str) -> list:
    return [n for n in ast.walk(node) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and n.func.attr == attr]


def _value(node):
    """A constant's value, else the expression's source text."""
    return node.value if isinstance(node, ast.Constant) else ast.unparse(node)


def _event_calls(node) -> list:
    """(source, message, style) of every `UI.event(...)` in `node`."""
    found = []
    for call in _calls_of(node, "event"):
        if not (isinstance(call.func.value, ast.Name) and call.func.value.id == "UI"):
            continue
        args = [_value(a) for a in call.args]
        style = next((_value(k.value) for k in call.keywords if k.arg == "style"), None)
        found.append((*args[:2], style))
    return found


# ── the tool call: one dispatch for every tool ─────────────────────────────────────

def test_the_tool_call_is_one_dispatch_without_a_wrapper():
    """Inside the tool call's `try` there is exactly one `_execute_tool_and_spawns` call and
    no `with` statement; the three-way branch (orchestrators, gated tools, a spinner for the
    rest) is gone, and with it the `should_gate_tool` check and the `UI_Class` alias.
    MUTATIONS: restore the three-way branch - red; call `_execute_tool_and_spawns` twice -
    red."""
    tree = _tree(AGENT_PY)
    chat_step = _method(tree, "Agent", "chat_step")
    dispatches = _calls_of(chat_step, "_execute_tool_and_spawns")
    assert len(dispatches) == 1, [c.lineno for c in dispatches]
    (call,) = dispatches
    tries = [n for n in ast.walk(chat_step) if isinstance(n, ast.Try)
             and any(c is call for b in n.body for c in ast.walk(b))]
    innermost = min(tries, key=lambda t: t.end_lineno - t.lineno)
    assert not any(isinstance(n, (ast.With, ast.AsyncWith))
                   for b in innermost.body for n in ast.walk(b)), "a wrapper around the call"
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {a.asname or a.name for n in ast.walk(tree)
              if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert "should_gate_tool" not in names
    assert "UI_Class" not in names
    # The coding agent's follow-up line is kept.
    assert any(src == "Agent Chat" for src, *_ in _event_calls(chat_step))


def test_the_spinners_narration_lines_stay():
    """Each spinner's text is still narrated, with its old source, text and style. MUTATION:
    drop the `Routing Tools...` line - red."""
    tree = _tree(AGENT_PY)
    route = _event_calls(_method(tree, "Agent", "_route_tools"))
    workflow = _event_calls(_method(tree, "Agent", "_try_workflow"))
    chat = _event_calls(_method(tree, "Agent", "chat_step"))
    assert ("Info", "Routing Tools...", "dim") in route
    assert ("Info", "msg_analyzing", "dim") in workflow
    assert ("Info", "Analyzing Intent...", "dim") in chat
    assert ("Tool", "f'{function_name}'", "highlight") in chat


class _Stand(vaf.BaseTool):
    """A stand-in under a tool's name; the dispatch is stubbed, so it never runs."""
    parameters = {"type": "object", "properties": {}}
    description = "stand-in"
    permission_level = "read"

    def run(self, **kwargs):
        raise AssertionError("the stubbed dispatch should have answered")


@pytest.fixture
def run_tool(monkeypatch, tmp_path):
    """`run_tool(name, arguments)`: one turn of the real Agent whose model
    (`vaf.ScriptedBackend`) calls that tool and then answers, with
    `_execute_tool_and_spawns` recording each call. Returns (the dispatches, the tool
    results in the history, the call's id). `load_model` refuses: the turn must never reach
    a local model."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    for var in ("VAF_IN_SUBAGENT_TERMINAL", "VAF_THINKING_MODE", "VAF_IN_AUTOMATION"):
        monkeypatch.delenv(var, raising=False)
    from vaf.core.agent import Agent

    def refuse(*a, **k):
        raise AssertionError("a test agent must never load a local model")

    monkeypatch.setattr(Agent, "load_model", refuse)

    def run(tool, arguments):
        model = vaf.ScriptedBackend([vaf.ScriptedBackend.tool_call(tool, arguments),
                                     "Fertig."])
        a = Agent(register_signals=False, run_kind="chat",
                  config_overrides={"inference_profile": "api"}, backend=model)
        monkeypatch.setattr(a, "_try_workflow", lambda *x, **k: None)
        monkeypatch.setattr(a, "_route_tools", lambda text: [tool])
        monkeypatch.setattr(a, "get_token_usage", lambda **k: (1000, 128000))
        monkeypatch.setattr(a, "analyze_intent", lambda *x, **k: 0.7)
        monkeypatch.setattr(a, "_detect_ungrounded_result_claim",
                            lambda text, res: (False, None))
        a.current_session_id = SESSION
        a._bind_session_persistence(SESSION)
        a.tools[tool] = type("Stand", (_Stand,), {"name": tool})()
        dispatched = []

        def dispatch(name, args, tool_call_id=None):
            dispatched.append((name, tool_call_id))
            return ToolCallOutcome(result=f"result of {name}", dispatched=True), frozenset()

        monkeypatch.setattr(a, "_execute_tool_and_spawns", dispatch)
        a.chat_step(user_input="Bitte erledige das", raw_user_input="Bitte erledige das",
                    stream_callback=lambda t: None)
        streamed = [r for r in model.requests if r.streamed]
        assert len(streamed) == 2, "the turn did not run the call and then answer"
        calls = [c for m in a.history if m.get("role") == "assistant"
                 for c in (m.get("tool_calls") or [])]
        results = [m for m in a.history if m.get("role") == "tool"]
        return dispatched, results, [c["id"] for c in calls]

    return run


@pytest.mark.parametrize("tool, arguments", [
    ("execute_workflow", {"workflow_id": "daily_report"}),    # an orchestrator
    ("move_file", {"source": "a.txt", "destination": "b.txt"}),  # a gated tool
    ("zz_plain_probe", {}),                                    # any other tool
])
def test_every_tool_goes_through_the_one_dispatch(run_tool, tool, arguments):
    """Orchestrator, gated or plain: one dispatch call each, with the call's id, and its
    result is the call's answer in the history."""
    dispatched, results, ids = run_tool(tool, arguments)
    assert len(ids) == 1, ids
    assert dispatched == [(tool, ids[0])]
    assert [m["tool_call_id"] for m in results] == ids
    assert f"result of {tool}" in results[0]["content"]


# ── load_model narrates its advice ─────────────────────────────────────────────────

ADVICE = (
    "VAF can automatically install CUDA-enabled llama-cpp-python.",
    "auto_install_gpu is off -- running on CPU. Run 'vaf install-gpu' for CUDA.",
    "Running on CPU. Manual install: vaf install-gpu",
)


def test_load_model_prints_nothing_and_warns_its_advice():
    """The three advice lines are narration warnings with the old words, and `load_model`
    prints nothing itself. MUTATION: put one `UI.print("[yellow]...")` back - red."""
    load_model = _method(_tree(AGENT_PY), "Agent", "load_model")
    assert _calls_of(load_model, "print") == []
    warned = [c.args[0].value for c in _calls_of(load_model, "warning")
              if c.args and isinstance(c.args[0], ast.Constant)]
    for text in ADVICE:
        assert text in warned, text


# ── the automation name is a step ──────────────────────────────────────────────────

@pytest.fixture
def name_tool(monkeypatch):
    from vaf.tools.automation import AutomationTool

    lines = []

    def listener(event):
        if event.type == "new_log":
            lines.append(event.data["entry"])

    vaf.add_event_listener(listener)
    yield AutomationTool.__new__(AutomationTool), lines
    vaf.remove_event_listener(listener)


def test_the_automation_name_is_announced_and_kept(name_tool, monkeypatch):
    """One `Analyzing automation name...` step (source `Info`, level `dim`), and the model's
    answer sanitized as before. MUTATION: drop the narration line - red."""
    tool, lines = name_tool
    monkeypatch.setattr(tool, "query_llm", lambda *a, **k: '"weather berlin"', raising=False)
    assert tool._generate_name_with_llm("Wetter fuer Berlin jeden Morgen", {}) == \
        "weather_berlin"
    named = [e for e in lines if e["message"] == "Analyzing automation name..."]
    assert len(named) == 1, lines
    assert named[0]["source"] == "Info" and named[0]["level"] == "dim"


def test_the_automation_name_falls_back_to_the_words(name_tool, monkeypatch):
    tool, _lines = name_tool

    def down(*a, **k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(tool, "query_llm", down, raising=False)
    assert tool._generate_name_with_llm("Daily weather report", {}) == "daily_weather_report"


# ── the automation CLI lives in the CLI ────────────────────────────────────────────

COMMANDS = ("list", "create", "run", "delete", "start", "enable", "disable", "reload", "trash", "restore")


def test_the_automation_cli_left_the_engine():
    """`vaf/core/automation.py` hosts no typer group and no CLI manager; the scheduler entry
    points stay. MUTATION: leave `automation_app` in the engine module - red."""
    import vaf.core.automation as engine
    from vaf.cli.cmd import automation as cli

    for name in ("automation_app", "get_manager", "_manager", "run_automation",
                 "list_automations"):
        assert not hasattr(engine, name), name
    imported = {a.name.split(".")[0] for n in ast.walk(_tree(ROOT / "vaf/core/automation.py"))
                if isinstance(n, ast.Import) for a in n.names}
    imported |= {(n.module or "").split(".")[0]
                 for n in ast.walk(_tree(ROOT / "vaf/core/automation.py"))
                 if isinstance(n, ast.ImportFrom)}
    assert "typer" not in imported
    assert callable(engine.ensure_scheduler_started)
    assert callable(engine.refresh_scheduler_from_disk)
    assert callable(cli.get_manager)
    names = {c.name or c.callback.__name__ for c in cli.automation_app.registered_commands}
    assert names == set(COMMANDS)


def test_vaf_automation_help_lists_every_command():
    """Read without colour codes: under GITHUB_ACTIONS typer colours the page although nothing
    here is a terminal. MUTATION: the page searched as it comes - red under
    scripts/hostile_env.py and on every runner."""
    from typer.testing import CliRunner

    from vaf.main import app

    result = CliRunner().invoke(app, ["automation", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    page = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    for command in COMMANDS:
        assert f" {command} " in page, (command, page)
