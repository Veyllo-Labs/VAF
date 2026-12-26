# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The coder's run talks to what it shows through one narrow seam, and the seam only publishes.

The run used to paint its panel by hand: 61 `live.update(tui.render())` calls, an animation
thread, a flag the thread polled, 15 sleeps that waited for a paint, and 15 blocks that took
the panel's lock to edit its buffer directly. The direct edits showed every reply two or
three times and the model's reasoning with it, and a run that raised never closed its panel,
which kept VAF's narration silent for the rest of the process. The panel then painted itself
from Rich's refresh thread, but it still lived in the engine: five imports of `vaf.cli`, a
console of its own and a frame painted into a piped child's stdout and the service log.

Now the run uses only the seam methods pinned below, on `CoderOutput`, which paints nothing
and publishes one `coder_output` event per call. VAF's CLI paints the panel from those events
(`vaf/cli/agent_panels.py`, tests/test_agent_panels.py), and the run's wrapper
`_ends_with_the_run` publishes the run's end on every exit. The offline rig drives the real
run() through two streamed responses with no model, no server and no display.
"""
import ast
import inspect
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.cli.tui as tui_mod
import vaf.tools.coder as coder
from vaf.core import agent_events
from vaf.tools.coder import CoderOutput, CodingAgentTool

REPO = Path(__file__).resolve().parent.parent

SEAM = {
    "append_stream", "set_action", "increment_loop", "add_file", "update_file",
    "set_code_preview", "end_stream", "begin_response", "set_partial_line", "note_writing",
    "set_task", "open",
}


def _run_node():
    tree = ast.parse((REPO / "vaf" / "tools" / "coder.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CodingAgentTool")
    return next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "run")


def _parents(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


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
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(REPO), env.get("PYTHONPATH", "")) if p)
    return env


@pytest.fixture
def heard(monkeypatch):
    """Every `coder_output` event's data, in order, heard as the only listener of the port."""
    events = []

    def listener(event):
        if event.type == "coder_output":
            events.append(event.data)

    monkeypatch.setattr(agent_events, "_listeners", (listener,))
    return events


# ── 1. The seam ───────────────────────────────────────────────────────────────────────────

def test_the_run_uses_only_the_panel_seam():
    """Every attribute the run reads on `tui` is a seam method, and the name is otherwise
    used only to build the publisher, hand it to the wrapper, read the current action for the
    web state and pass it to the document phase.
    MUTATION: put back one `live.update(tui.render())` - red. MUTATION: put back one
    `with tui._lock:` block - red. MUTATION: read `tui.stream_buffer` in run - red."""
    run = _run_node()
    parents = _parents(run)
    attrs, bare = set(), []
    for node in ast.walk(run):
        if not (isinstance(node, ast.Name) and node.id == "tui"):
            continue
        parent = parents[node]
        if isinstance(parent, ast.Attribute) and parent.value is node:
            attrs.add(parent.attr)
        else:
            bare.append(ast.unparse(parent))
    assert attrs <= SEAM, sorted(attrs - SEAM)
    assert sorted(b.split("(")[0] for b in bare) == sorted([
        "getattr", "self._panel = tui", "self._run_document_phase",
        "tui = CoderOutput",
    ]), bare
    assert any(b.startswith("getattr(tui, 'current_action', '')") for b in bare), bare
    names = {n.id for n in ast.walk(run) if isinstance(n, ast.Name)}
    assert not names & {"live", "stop_live", "animation_running"}, names & {
        "live", "stop_live", "animation_running"}
    src = ast.unparse(run)
    assert ".render(" not in src and "_needs_update" not in src


def test_the_answer_is_built_without_the_panel():
    """No statement that builds `collected_content`, the model's answer, reads the panel.
    MUTATION: put back `collected_content += tui.current_line_buffer` - red."""
    builders = []
    for node in ast.walk(_run_node()):
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign))
                   else [])
        if any(isinstance(t, ast.Name) and t.id == "collected_content" for t in targets):
            builders.append(node)
    assert builders
    for node in builders:
        assert "tui" not in {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}, (
            node.lineno, ast.unparse(node))


# ── 2. The engine paints nothing ──────────────────────────────────────────────────────────

_PAINTER_NAMES = ("CoderTUI", "UI.live", "app_mode_active", "quiet_output_mode",
                  "_active_instance", "_instance_lock", "AnimatedHeader", "_StaticHeader",
                  "simple_mode", "_say")


def test_the_coder_holds_no_painter():
    """coder.py names none of the old panel's parts, imports nothing of rich, and
    `CoderOutput` prints nothing and builds no renderable.
    MUTATION: add `def _say(self, text): print(text)` back to `CoderOutput` - red.
    MUTATION: put `from rich.text import Text` back at coder.py's top - red."""
    source = (REPO / "vaf" / "tools" / "coder.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    code = ast.unparse(tree)      # without comments, so a sentence about the past is allowed
    assert [name for name in _PAINTER_NAMES if name in code] == []
    rich = [ast.unparse(n) for n in ast.walk(tree)
            if isinstance(n, (ast.Import, ast.ImportFrom))
            and any(part == "rich" for part in ((n.module or "") if isinstance(n, ast.ImportFrom)
                                                else n.names[0].name).split(".")[:1])]
    assert rich == []
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CoderOutput")
    called = {ast.unparse(n.func) for n in ast.walk(cls) if isinstance(n, ast.Call)}
    assert not called & {"print", "Panel", "Table", "Text", "Group", "Syntax", "Live",
                         "sys.stdout.write"}, called


def test_building_an_agent_loads_no_cli_module(tmp_path):
    """A fresh interpreter importing every `vaf.tools` module and `vaf.core.agent` loads no
    `vaf.cli*` module: the coder carried VAF's narration printer into an application's
    process before.
    MUTATION: put `from vaf.cli.tui import AnimatedHeader` back at coder.py's top - red."""
    code = textwrap.dedent("""
        import importlib, pkgutil, sys
        import vaf.tools
        for info in pkgutil.iter_modules(vaf.tools.__path__):
            try:
                importlib.import_module("vaf.tools." + info.name)
            except Exception as exc:
                print("skipped", info.name, type(exc).__name__, file=sys.stderr)
        import vaf.core.agent
        assert "vaf.tools.coder" in sys.modules
        print(sorted(m for m in sys.modules if m == "vaf.cli" or m.startswith("vaf.cli.")))
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=_scratch_env(tmp_path), timeout=240, cwd=str(tmp_path))
    assert out.returncode == 0, out.stderr[-4000:]
    assert out.stdout.strip().splitlines()[-1] == "[]", out.stdout[-2000:]


# ── 3. The publisher ──────────────────────────────────────────────────────────────────────

class _Plan:
    """A task manager with a plan the test edits."""

    def __init__(self):
        self.todos, self.current_task_idx = [], 0


def test_each_seam_call_publishes_its_event(heard):
    """One event per call, the table of `CoderOutput`, all with the run's one `runId`.
    MUTATION: publish `tasks` on every call - red. MUTATION: drop the `_opened` check in
    close() - red (two `end`). MUTATION: drop the once-per-name check of note_writing - red."""
    plan = _Plan()
    out = CoderOutput("Build it", plan)
    out.open()
    out.append_stream("<think>x</think> said")
    out.set_action("Reading")
    out.increment_loop()
    out.add_file("a.py", 3)
    out.update_file("a.py", status="done", size=12)
    out.update_file("b.py")
    out.note_writing("c.py")
    out.note_writing("c.py")
    out.note_writing("a.py")
    plan.todos = [{"task": "One", "status": "completed"}, {"task": "Two", "status": "pending"},
                  {"task": "Three", "status": "pending"}]
    plan.current_task_idx = 1
    out.set_code_preview("m.py", "x = 1", "python")
    out.end_stream()
    out.begin_response()
    out.set_partial_line("typ")
    out.set_task("Build it better")
    out.close()
    out.close()
    run_ids = {e["runId"] for e in heard}
    assert len(run_ids) == 1 and len(next(iter(run_ids))) == 8
    stripped = [{k: v for k, v in e.items() if k != "runId"} for e in heard]
    assert stripped == [
        {"kind": "start", "task": "Build it"},
        {"kind": "line", "line": "x said"},
        {"kind": "action", "action": "Reading"},
        {"kind": "loop", "loop": 1},
        {"kind": "file", "name": "a.py", "status": "creating", "size": 3},
        {"kind": "file_status", "name": "a.py", "status": "done", "size": 12},
        {"kind": "file_status", "name": "b.py"},
        {"kind": "file", "name": "c.py", "status": "writing", "size": 0},
        {"kind": "tasks", "tasks": [{"title": "One", "status": "completed"},
                                    {"title": "Two", "status": "running"},
                                    {"title": "Three", "status": "pending"}]},
        {"kind": "preview", "file": "m.py", "language": "python", "code": "x = 1",
         "firstLine": 1},
        {"kind": "stream_end"},
        {"kind": "response"},
        {"kind": "partial", "text": "typ"},
        {"kind": "task", "task": "Build it better"},
        {"kind": "end"},
    ]
    assert out.current_action == "Reading" and out.loop_count == 1


def test_a_plan_known_at_the_start_follows_the_start(heard):
    """A run that resumes a stored plan has rows before it opens: the start comes first, so a
    listener has its panel before the rows arrive.
    MUTATION: send the rows before the start in open() - red."""
    plan = _Plan()
    plan.todos = [{"task": "One", "status": "pending"}]
    CoderOutput("t", plan).open()
    assert [e["kind"] for e in heard] == ["start", "tasks"]


def test_a_file_known_from_an_update_is_not_reset_to_writing(heard):
    """A file the run updated (an edit of a file it did not create) is known: noting it as
    written afterwards publishes no `file` event that would reset it to writing.
    MUTATION: drop the name from `update_file` - red."""
    out = CoderOutput("t")
    out.update_file("main.py", status="done", size=12)
    out.note_writing("main.py")
    assert [e["kind"] for e in heard] == ["file_status"]


def test_two_publishers_have_two_run_ids(heard):
    CoderOutput("a").open()
    CoderOutput("b").open()
    assert len({e["runId"] for e in heard}) == 2


def test_a_preview_carries_the_last_lines_and_their_number(heard):
    """A 1,000-line file: the last 25 lines and the number of the first of them; a long line
    keeps the event within 6000 characters and moves the number with the cut.
    MUTATION: send the whole content - red."""
    out = CoderOutput("t")
    out.set_code_preview("big.py", "\n".join(f"line {i}" for i in range(1, 1001)))
    (event,) = heard
    assert event["firstLine"] == 976
    assert event["code"].split("\n") == [f"line {i}" for i in range(976, 1001)]
    heard.clear()
    long = "\n".join(["short"] * 20 + ["x" * 7000] + ["end"])
    out.set_code_preview("long.py", long)
    (event,) = heard
    assert len(event["code"]) == 6000 and event["code"].endswith("x\nend")
    assert event["firstLine"] == 21                 # the cut line is the first one shown
    assert coder._preview_tail("") == (1, "")


def test_the_plan_rows_go_out_once_per_change(heard):
    """MUTATION: publish `tasks` on every call - red."""
    plan = _Plan()
    out = CoderOutput("t", plan)
    out.set_action("a")
    plan.todos = [{"task": "One", "status": "pending"}]
    out.set_action("b")
    out.set_action("c")
    out.set_partial_line("p")
    plan.todos = [{"task": "One", "status": "completed"}]
    out.set_partial_line("q")                # the partial line never carries the plan
    out.set_action("d")
    kinds = [e["kind"] for e in heard]
    assert kinds == ["action", "tasks", "action", "action", "partial", "partial", "tasks",
                     "action"], kinds
    assert coder._task_rows(None) == []


def test_a_listener_that_raises_costs_the_run_nothing(monkeypatch):
    def broken(_event):
        raise RuntimeError("a listener broke")

    monkeypatch.setattr(agent_events, "_listeners", (broken,))
    out = CoderOutput("t", _Plan())
    out.open()
    out.append_stream("x")
    out.close()


# ── 4. The wrapper ends the run ───────────────────────────────────────────────────────────

def test_the_wrapper_ends_the_run_on_every_exit(heard):
    """A run that opened its output and raised, or returned early, publishes its end; a run
    that opened none ends nothing (an earlier run's output on the same instance included).
    MUTATION: drop the panel half of _ends_with_the_run - red."""
    class _Run:
        def __init__(self, how):
            self.how = how

        @coder._ends_with_the_run
        def run(self, **kwargs):
            if self.how == "none":
                return "nothing opened"
            self._panel = CoderOutput("x")
            self._panel.open()
            if self.how == "raise":
                raise RuntimeError("the provider kept failing")
            return "early"

    with pytest.raises(RuntimeError):
        _Run("raise").run(task="x")
    assert [e["kind"] for e in heard] == ["start", "end"]

    heard.clear()
    assert _Run("early").run(task="x") == "early"
    assert [e["kind"] for e in heard] == ["start", "end"]

    heard.clear()
    holder = _Run("none")
    leftover = CoderOutput("left")
    leftover.open()
    holder._panel = leftover
    assert holder.run(task="x") == "nothing opened"
    assert [e["kind"] for e in heard] == ["start"]


def test_the_coders_run_is_wrapped():
    """MUTATION: drop the decorator from CodingAgentTool.run - red."""
    wrapper_code = coder._ends_with_the_run(lambda self, **kw: None).__code__
    assert CodingAgentTool.run.__code__ is wrapper_code


# ── 5. The offline rig ────────────────────────────────────────────────────────────────────

class _Stop(BaseException):
    """The rig's end: raised by the third request, through every `except Exception`."""


def _sse(*chunks):
    return [("data: " + json.dumps(c)).encode() for c in chunks] + [b"data: [DONE]"]


def _delta(**delta):
    return {"choices": [{"delta": delta}]}


def _call(index, call_id=None, name=None, arguments=None):
    fn = {}
    if name is not None:
        fn["name"] = name
    if arguments is not None:
        fn["arguments"] = arguments
    tc = {"index": index, "function": fn}
    if call_id:
        tc["id"] = call_id
    return _delta(tool_calls=[tc])


# Response 1 plans (main context), response 2 works in the task's context, whose history
# request 3 sends back: its assistant message is the answer this pins.
_STREAMS = (
    _sse(_delta(reasoning_content="secret-thought"),
         _delta(content="Alpha\nBe"), _delta(content="ta"),
         _call(0, "call_1", "set_todos", ""),
         _call(0, arguments=json.dumps({"tasks": ["Write main.py with a greeting"]}))),
    _sse(_delta(reasoning_content="hidden-plan"),
         _delta(content="Gamma\nDel"), _delta(content="ta"),
         _call(0, "call_2", "read_file", json.dumps({"path": "main.py"}))),
)

# Recorded with this rig on the code before the seam: the answer is unchanged by it.
_ANSWER_BEFORE_THE_SEAM = [{
    "role": "assistant",
    "content": "Gamma\nDelta",
    "tool_calls": [{"id": "call_2", "type": "function",
                    "function": {"name": "read_file", "arguments": "{\"path\": \"main.py\"}"}}],
}]


class _LineView:
    """The `line` events of a run's events, read when iterated."""

    def __init__(self, events):
        self._events = events

    def __iter__(self):
        return iter([e["line"] for e in self._events if e.get("kind") == "line"])

    def __repr__(self):
        return repr(list(self))


@pytest.fixture
def rig(monkeypatch, tmp_path):
    """A child-mode run() on the local provider with every request stubbed: the health and
    model answers, two scripted streams, and a third request that records what it would send
    and stops the run. Any other URL, and a model server start, fail the test."""
    for var in ("VAF_USER_SCOPE_ID", "VAF_USER_ROLE", "VAF_SESSION_ID", "VAF_PARENT_CWD",
                "VAF_IN_WORKFLOW_TERMINAL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    monkeypatch.setenv("VAF_PROVIDER", "local")
    monkeypatch.setenv("VAF_NO_LOCAL_INFERENCE", "1")
    monkeypatch.setattr(tui_mod.UI, "_app_mode", False)

    rec = SimpleNamespace(events=[], requests=[], streams=_STREAMS)
    # The run's debug log goes to the test's folder, not the checkout's logs/debug.
    import vaf.core.subagent_debug as subagent_debug
    monkeypatch.setattr(subagent_debug, "get_debug_root_dir", lambda: tmp_path / "debug")

    # What the run shows, heard as VAF's CLI hears it: a recorder and the panels' listener,
    # which prints the lines of a workflow terminal and opens no panel on a terminal that is
    # not its own (a test's).
    from vaf.cli import agent_panels

    def _record(event):
        if event.type == "coder_output":
            rec.events.append(event.data)

    monkeypatch.setattr(agent_events, "_listeners", (_record, agent_panels._on_event))
    monkeypatch.setattr(agent_panels, "_open", None)
    rec.lines = _LineView(rec.events)

    def _get(url, *a, **k):
        if url == "http://127.0.0.1:8080/health":
            return SimpleNamespace(status_code=200)
        if url == "http://127.0.0.1:8080/v1/models":
            return SimpleNamespace(status_code=200, json=lambda: {"data": [{"id": "rig-model"}]})
        raise AssertionError(f"unexpected request to {url}")

    def _post(url, *a, **k):
        if url != "http://127.0.0.1:8080/v1/chat/completions":
            raise AssertionError(f"unexpected request to {url}")
        rec.requests.append(json.loads(json.dumps(k.get("json"))))
        if len(rec.requests) <= len(rec.streams):
            lines = rec.streams[len(rec.requests) - 1]
            return SimpleNamespace(status_code=200, text="", headers={},
                                   iter_lines=lambda: iter(lines))
        raise _Stop()

    def _no_server(*_a, **_k):
        raise AssertionError("a model server start was attempted")

    monkeypatch.setattr(coder.requests, "get", _get)
    monkeypatch.setattr(coder.requests, "post", _post)
    import vaf.core.backend as backend
    monkeypatch.setattr(backend.ServerManager, "start_server", _no_server)
    monkeypatch.setattr(backend.ServerManager, "ensure_server_exists", _no_server)

    project = tmp_path / "proj"
    project.mkdir()
    (project / "main.py").write_text("print('hi')\n", encoding="utf-8")  # edit mode: no template
    rec.task = dict(task="Add a greeting to main.py", project_path=str(project))
    rec.project = project

    def run(streams=_STREAMS, **kwargs):
        rec.streams = streams
        # No chat, told in a copy of this context. Not by patching the session getter: the
        # run loads every tool module, and one that binds the name while it is patched keeps
        # the patch for the rest of the session.
        import contextvars
        from vaf.core.subagent_ipc import set_current_session_id

        def go():
            set_current_session_id(None)
            return CodingAgentTool().run(**kwargs)
        return contextvars.copy_context().run(go)

    rec.run = run
    return rec


def test_each_reply_is_shown_once_without_reasoning_and_the_answer_is_unchanged(rig):
    """MUTATION: restore the block that re-added all of collected_content after the stream -
    red (each line twice, and the reasoning). MUTATION: restore the flush of the panel's
    partial line into the answer, with the partial line left set - red (the answer). MUTATION:
    drop `current_line = ""` at [DONE] - red (the last line twice). MUTATION: drop the panel
    half of `_ends_with_the_run` - red (no `end`)."""
    with pytest.raises(_Stop):
        rig.run(task="Add a greeting to main.py", project_path=str(rig.project))
    assert len(rig.requests) == 3, "the rig did not reach the third request"
    for word in ("Alpha", "Beta", "Gamma", "Delta"):
        assert sum(str(line).count(word) for line in rig.lines) == 1, (word, rig.lines)
    # No event carries the reasoning, the partial lines and the previews included.
    every = json.dumps(rig.events)
    assert "secret-thought" not in every and "hidden-plan" not in every
    assert not any("<think>" in str(line) for line in rig.lines), rig.lines
    # The streamed calls were announced while streaming, once each, and get no second line
    # at the stream's end.
    assert sum("[TOOL] Calling read_file" in str(line) for line in rig.lines) == 1
    assert sum("[TOOL] Calling set_todos" in str(line) for line in rig.lines) == 1
    assert not any("[TOOL] read_file(" in str(line) or "[TOOL] set_todos(" in str(line)
                   for line in rig.lines), rig.lines
    # One run: it started first, and it ended last although it raised.
    assert rig.events[0]["kind"] == "start" and rig.events[-1]["kind"] == "end"
    assert [e["kind"] for e in rig.events].count("start") == 1
    assert len({e["runId"] for e in rig.events}) == 1
    assert {"line", "action", "loop", "response", "partial", "tasks"} <= {
        e["kind"] for e in rig.events}
    sent = [m for m in rig.requests[2]["messages"] if m.get("role") == "assistant"]
    assert sent == _ANSWER_BEFORE_THE_SEAM


def test_a_call_extracted_from_the_text_is_shown_once(rig):
    """A call that came as text, not as a stream delta, was never announced while streaming:
    it gets its one `[TOOL] name(args)` line at the stream's end.
    MUTATION: skip every call at the stream's end - red. MUTATION: drop the skip of streamed
    calls - red (the test above)."""
    stream = _sse(_delta(content='Plan:\n<tool_call>set_todos(tasks=["Write main.py with a '
                                 'greeting"])</tool_call>'))
    with pytest.raises(_Stop):
        rig.run(streams=(stream,), **rig.task)
    shown = [str(line) for line in rig.lines if "[TOOL] set_todos(" in str(line)]
    assert len(shown) == 1 and "Write main.py with a greeting" in shown[0], rig.lines
    assert not any("[TOOL] Calling set_todos" in str(line) for line in rig.lines)


# Recorded with this rig on the code before the seam: there the reply came back as
# "GammaGamma", because the [DONE] remainder ("Gamma", typed around the reasoning) was not
# a substring of the answer and was added to it a second time.
_INTERLEAVED_ANSWER = [{
    "role": "assistant",
    "content": "Gamma",
    "tool_calls": [{"id": "call_2", "type": "function",
                    "function": {"name": "read_file", "arguments": "{\"path\": \"main.py\"}"}}],
}]


@pytest.mark.parametrize("status, body", [
    (401, "Incorrect API key provided: {key}"),
    (401, "x" * 190 + "{key}"),                         # across the cut of the panel's line
    (401, "x" * 590 + "{key}"),                         # and of the event log's body
    (429, "Rate limit reached for {key}"),
    (429, "x" * 290 + "{key}"),
    (400, "This model's maximum context length is exceeded, {key}")])
def test_a_refusal_shows_logs_and_returns_no_key(rig, monkeypatch, tmp_path, status, body):
    """A provider, or a proxy before it, may repeat the key it was sent. MUTATIONS: use the raw
    body for the panel, the event log or the result; cut it before the key is hidden - red."""
    from vaf.core.config import Config
    key = "sk-synthetic-coder-0001"
    real = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: 0 if k == "api_rate_limit_wait_max" else real(cls, k, d)))
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, p: key))
    monkeypatch.setenv("VAF_PROVIDER", "openai")
    # The run waits a second between two compressions; nothing here depends on it.
    monkeypatch.setattr(coder, "time", SimpleNamespace(
        **{**{n: getattr(coder.time, n) for n in dir(coder.time) if not n.startswith("_")},
           "sleep": lambda _s: None}))
    text = body.format(key=key)
    sent = []

    def _post(url, *a, **k):
        sent.append(k["headers"]["Authorization"])
        return SimpleNamespace(status_code=status, text=text, headers={},
                               json=lambda: {"error": {"message": text}})
    monkeypatch.setattr(coder.requests, "post", _post)
    result = rig.run(**rig.task)
    assert sent and set(sent) == {f"Bearer {key}"}
    logs = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "debug").rglob("*")
                   if p.is_file())
    assert "llm_request_failed" in logs and "Error" in result
    # Without the values, so a failure of this test prints no key.
    assert [name for name, shown in (("panel", json.dumps(rig.events)), ("result", result),
                                     ("logs", logs)) if key[:9] in shown] == []


def test_a_line_broken_by_reasoning_is_answered_once(rig):
    """Content, reasoning, content inside one unfinished line. The answer has the line once;
    the code before the seam sent it back twice.
    MUTATION: drop `current_line = ""` at [DONE] - red (the answer is "GammaGamma")."""
    interleaved = _sse(_delta(content="Ga"), _delta(reasoning_content="x"),
                       _delta(content="mma"),
                       _call(0, "call_2", "read_file", json.dumps({"path": "main.py"})))
    with pytest.raises(_Stop):
        rig.run(streams=(_STREAMS[0], interleaved), **rig.task)
    sent = [m for m in rig.requests[2]["messages"] if m.get("role") == "assistant"]
    assert sent == _INTERLEAVED_ANSWER
    assert sum(str(line).count("Gamma") for line in rig.lines) == 1, rig.lines


_EVIL = "\x1b]52;c;ZXZpbA==\x07 \x1b]0;pwned-title\x07 \x1b[2J"


def _raw_escapes(text: str) -> list:
    return [s for s in ("\x1b]52", "\x1b]0;", "\x07", "\x1b[2J") if s in text]


@pytest.mark.parametrize("case", [
    "reply",
    pytest.param("folder", marks=pytest.mark.skipif(
        os.name == "nt", reason="Windows allows no control character in a file name")),
])
def test_a_workflow_terminal_run_prints_no_escape_sequence(rig, monkeypatch, tmp_path, capfd,
                                                           case):
    """Every line a workflow terminal gets from a whole run leaves without escape sequences:
    there is no panel, whose console would clean them, only printed lines (VAF's CLI prints
    the coder's, `vaf.cli.agent_panels`). Read at the file descriptors, so a print of any
    module in this process counts.
    `reply`: reply lines and a file's content in a tool result.
    `folder`: a project folder whose name carries a title sequence and whose `.vaf` is a link
    (a cloned repository can carry one): the plan store refuses to write through it, and its
    error lines and the coder's in-memory warning name the folder.
    MUTATION: print the line without terminal_text in `agent_panels._on_coder_output` - red
    (reply). MUTATION: print the path raw in PersistenceManager.save_state - red (folder). MUTATION: print base_dir raw in
    the TaskManager warning - red (folder)."""
    monkeypatch.setenv("VAF_IN_WORKFLOW_TERMINAL", "1")
    task = dict(rig.task)
    if case == "folder":
        project = tmp_path / "proj\x1b]0;folder-title\x07x"
        project.mkdir()
        (project / "main.py").write_text("print('hi')\n", encoding="utf-8")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, project / ".vaf")
        task["project_path"] = str(project)
    else:
        (rig.project / "main.py").write_text(f"print('hi')  # {_EVIL}\n", encoding="utf-8")
    evil = (_sse(_delta(content=f"Alpha {_EVIL}\nBeta"),
                 _call(0, "call_1", "set_todos",
                       json.dumps({"tasks": ["Write main.py with a greeting"]}))),
            _sse(_call(0, "call_2", "read_file", json.dumps({"path": "main.py"}))))
    with pytest.raises(_Stop):
        rig.run(streams=evil, **task)
    captured = capfd.readouterr()
    assert "[Coder] Alpha" in captured.out and "print('hi')" in captured.out, captured.out
    if case == "folder":
        # The plan store's refusal and the coder's warning were printed, cleaned.
        assert "[PersistenceManager] ERROR saving state to " in captured.out, captured.out
        assert "[TaskManager] WARNING: PersistenceManager.save_state() failed for " in (
            captured.out), captured.out
        assert "projx" in captured.out and "folder-title" not in captured.out
    from vaf.cli import agent_panels
    assert agent_panels._open is None                          # no panel in a workflow
    assert _raw_escapes(captured.out) == [] and _raw_escapes(captured.err) == [], (
        _raw_escapes(captured.out), _raw_escapes(captured.err))


def test_the_plan_store_prints_its_errors_without_escape_sequences(tmp_path, monkeypatch,
                                                                  capsys):
    """The plan store's two error lines name the project's file and the error, and both can
    carry outside text (a folder name, a parser's message); in a workflow terminal there is
    no panel's console to clean them.
    MUTATION: print the error raw in load_state - red. MUTATION: print the path raw in
    save_state - red."""
    from vaf.core.persistence import PersistenceManager, ProjectState
    pm = PersistenceManager(str(tmp_path), expect_folder=str(tmp_path))
    (tmp_path / ".vaf" / "tasks.json").write_text("{}", encoding="utf-8")

    def bad_parse(_text):
        raise ValueError(f"bad record {_EVIL}")

    def refused(path, mode):
        raise OSError(f"refused {_EVIL}")

    monkeypatch.setattr(PersistenceManager, "_parse", staticmethod(bad_parse))
    assert pm.load_state() is None
    monkeypatch.setattr(pm, "_open_write", refused)
    monkeypatch.setattr(pm, "tasks_path", str(tmp_path / f"x{_EVIL}" / "tasks.json"))
    pm.save_state(ProjectState(project_name="p"))
    out = capsys.readouterr().out
    assert "Error loading state: bad record" in out and "ERROR saving state to " in out, out
    assert _raw_escapes(out) == [], repr(out)


# ── 6. No display sleeps ─────────────────────────────────────────────────────────────────

def test_the_run_waits_only_for_the_provider():
    """The waits left are the pause before retrying after a context compression and the
    rate-limit wait; the wait before reconnecting asks for a stop meanwhile
    (`_wait_unless_stopped`, tests/test_coder_connection_loss.py).
    MUTATION: put back `time.sleep(0.1)` after "Sending LLM request" - red."""
    calls = sorted((n for n in ast.walk(_run_node())
                    if isinstance(n, ast.Call) and ast.unparse(n.func) == "time.sleep"),
                   key=lambda n: n.lineno)
    assert [ast.unparse(n.args[0]) for n in calls] == ["1", "_wait"]


def test_the_wrapper_keeps_the_source_readers_working():
    """inspect.getsource of the wrapped run is the run's own source, which the source and
    syntax-tree readers of run() in the suite rely on."""
    src = textwrap.dedent(inspect.getsource(CodingAgentTool.run))
    assert src.lstrip().startswith("@_ends_with_the_run")
    assert "tui.begin_response()" in src
