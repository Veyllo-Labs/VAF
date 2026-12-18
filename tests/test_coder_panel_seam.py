# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The coder's run talks to its terminal panel through one narrow seam.

The run used to paint the panel by hand: 61 `live.update(tui.render())` calls, an
animation thread, a flag the thread polled, 15 sleeps that waited for a paint, and 15
blocks that took the panel's lock to edit its buffer directly. `Live.update(x)` replaces
the renderable with `x`, so each call froze a snapshot that only the thread kept moving,
while Rich's own refresh thread can render the panel itself (`__rich__`) and needs none of
it. The direct edits showed every reply two or three times and the model's reasoning with
it, and a run that raised never closed its panel, which kept VAF's narration silent for the
rest of the process.

Now `CoderTUI.open()` hands the panel itself to `UI.live`, the run uses only the seam
methods pinned below, and the run's wrapper `_ends_with_the_run` closes the panel on every
exit. The offline rig drives the real run() through two streamed responses with no model,
no server and no display.
"""
import ast
import inspect
import json
import textwrap
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.cli.tui as tui_mod
import vaf.tools.coder as coder
from vaf.core.terminal_text import TerminalConsole
from vaf.tools.coder import CoderTUI, CodingAgentTool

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


# ── 1. The seam ───────────────────────────────────────────────────────────────────────────

def test_the_run_uses_only_the_panel_seam():
    """Every attribute the run reads on `tui` is a seam method, and the name is otherwise
    used only to build the panel, hand it to the wrapper, read the current action for the
    web state and pass it to the document phase.
    MUTATION: put back one `live.update(tui.render())` - red. MUTATION: put back one
    `with tui._lock:` block - red. MUTATION: put back `tui._needs_update = True` - red."""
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
        "tui = CoderTUI",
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


# ── 2-4. open() and close() ───────────────────────────────────────────────────────────────

class _RecordingLive:
    def __init__(self, renderable, log, **kwargs):
        self.renderable, self.kwargs, self.started, self.stops = renderable, kwargs, 0, 0
        log.append(self)

    def start(self, *a, **k):
        self.started += 1

    def stop(self, *a, **k):
        self.stops += 1


@pytest.fixture
def lives(monkeypatch):
    log = []
    monkeypatch.setattr(tui_mod.UI, "live",
                        staticmethod(lambda r=None, **kw: _RecordingLive(r, log, **kw)))
    monkeypatch.setattr(CodingAgentTool, "_active_instance", None)
    return log


def _panel(simple=False):
    console = TerminalConsole(force_terminal=True, file=StringIO(), width=100)
    return CoderTUI(console, "probe", None, animate=False, simple_mode=simple)


def test_rich_paints_the_panel_without_being_asked(monkeypatch):
    """A line appended and an action set after open() reach the terminal through Rich's own
    refresh thread, with no other call. Read before close(), whose last refresh would paint
    them anyway (measured here: well under 0.5 s at 12 frames a second; the bound is wider
    for a loaded runner).
    MUTATION: open() passes self.render() instead of self - red (the frozen snapshot never
    shows them)."""
    import time
    monkeypatch.setattr(tui_mod.UI, "_app_mode", False)
    monkeypatch.setattr(CodingAgentTool, "_active_instance", None)
    panel = _panel()
    panel.open()
    try:
        panel.append_stream("line-after-open")
        panel.set_action("Action-X")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            out = panel.console.file.getvalue()
            if "line-after-open" in out and "Action-X" in out:
                break
            time.sleep(0.05)
    finally:
        panel.close()
    assert "line-after-open" in out and "Action-X" in out


def test_the_live_is_handed_the_panel_itself(lives):
    """MUTATION: open() passes self.render() - red."""
    panel = _panel()
    panel.open()
    assert len(lives) == 1 and lives[0].renderable is panel and lives[0].started == 1
    assert lives[0].kwargs.get("refresh_per_second") == 12
    panel.close()


def test_simple_mode_starts_no_live(lives):
    """Simple mode narrates plain lines; a panel would land in a workflow terminal's output.
    MUTATION: drop the simple_mode check in open() - red."""
    panel = _panel(simple=True)
    panel.open()
    assert lives == []
    assert CodingAgentTool._active_instance is panel
    panel.close()
    assert CodingAgentTool._active_instance is None


def test_one_panel_per_process_without_waiting(lives, monkeypatch):
    """A second panel closes the first at once; close() is idempotent and leaves another
    panel's claim alone.
    MUTATION: put back `time.sleep(0.5)` before the previous panel is replaced - red.
    MUTATION: clear _active_instance in close() without the identity check - red."""
    def _no_wait(*_a, **_k):
        raise AssertionError("time.sleep while switching panels")

    monkeypatch.setattr(coder.time, "sleep", _no_wait)
    first, second = _panel(), _panel()
    first.open()
    second.open()
    assert lives[0].stops == 1 and lives[1].stops == 0
    assert CodingAgentTool._active_instance is second
    first.close()                       # a foreign close: the first is no longer active
    assert CodingAgentTool._active_instance is second and lives[1].stops == 0
    second.close()
    second.close()
    assert CodingAgentTool._active_instance is None
    assert lives[0].stops == 1 and lives[1].stops == 1


# ── 5. The wrapper closes the panel ───────────────────────────────────────────────────────

def test_the_wrapper_closes_the_panel_on_every_exit(lives):
    """A run that opened a panel and raised, or returned early, leaves it closed and the
    process's narration free; a run that opened none closes nothing (an earlier run's panel
    on the same instance included).
    MUTATION: drop the panel half of _ends_with_the_run - red."""
    class _Run:
        def __init__(self, how):
            self.how = how

        @coder._ends_with_the_run
        def run(self, **kwargs):
            if self.how == "none":
                return "nothing opened"
            self._panel = _panel()
            self._panel.open()
            if self.how == "raise":
                raise RuntimeError("the provider kept failing")
            return "early"

    with pytest.raises(RuntimeError):
        _Run("raise").run(task="x")
    assert lives[-1].stops == 1 and CodingAgentTool._active_instance is None

    assert _Run("early").run(task="x") == "early"
    assert lives[-1].stops == 1 and CodingAgentTool._active_instance is None

    holder = _Run("none")
    leftover = _panel()
    leftover.open()
    holder._panel = leftover
    assert holder.run(task="x") == "nothing opened"
    assert lives[-1].stops == 0 and CodingAgentTool._active_instance is leftover
    leftover.close()


def test_the_coders_run_is_wrapped():
    """MUTATION: drop the decorator from CodingAgentTool.run - red."""
    wrapper_code = coder._ends_with_the_run(lambda self, **kw: None).__code__
    assert CodingAgentTool.run.__code__ is wrapper_code


# ── 6. The offline rig ────────────────────────────────────────────────────────────────────

class _Stop(BaseException):
    """The rig's end: raised by the third request, through every `except Exception`."""


class _RecordingLines(list):
    """The panel's line buffer, recording every line that enters it, however it enters."""

    def __init__(self, items, log):
        super().__init__(items)
        self._log = log

    def append(self, item):
        self._log.append(item)
        super().append(item)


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


@pytest.fixture
def rig(monkeypatch, tmp_path, lives):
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

    rec = SimpleNamespace(lines=[], requests=[], panels=[], lives=lives)

    class _Panel(CoderTUI):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            rec.panels.append(self)

        @property
        def stream_buffer(self):
            return self.__dict__["_lines"]

        @stream_buffer.setter
        def stream_buffer(self, value):
            self.__dict__["_lines"] = _RecordingLines(value, rec.lines)

    monkeypatch.setattr(coder, "CoderTUI", _Panel)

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
        if len(rec.requests) <= len(_STREAMS):
            lines = _STREAMS[len(rec.requests) - 1]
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
    rec.project = project

    def run(**kwargs):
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
    drop `current_line = ""` at [DONE] - red (the last line twice)."""
    with pytest.raises(_Stop):
        rig.run(task="Add a greeting to main.py", project_path=str(rig.project))
    assert len(rig.requests) == 3, "the rig did not reach the third request"
    for word in ("Alpha", "Beta", "Gamma", "Delta"):
        assert sum(str(line).count(word) for line in rig.lines) == 1, (word, rig.lines)
    assert not any("secret-thought" in str(line) or "hidden-plan" in str(line)
                   or "<think>" in str(line) for line in rig.lines), rig.lines
    # The streamed calls were announced while streaming, once each.
    assert sum("[TOOL] Calling read_file" in str(line) for line in rig.lines) == 1
    # The run raised, and its panel is closed all the same.
    assert len(rig.panels) == 1 and rig.lives and rig.lives[0].stops == 1
    assert CodingAgentTool._active_instance is None
    sent = [m for m in rig.requests[2]["messages"] if m.get("role") == "assistant"]
    assert sent == _ANSWER_BEFORE_THE_SEAM


# ── 7. No display sleeps ─────────────────────────────────────────────────────────────────

def test_the_run_waits_only_for_the_provider():
    """The waits left are the pause before retrying after a context compression, the
    rate-limit wait and the pause before reconnecting a lost stream.
    MUTATION: put back `time.sleep(0.1)` after "Sending LLM request" - red."""
    calls = sorted((n for n in ast.walk(_run_node())
                    if isinstance(n, ast.Call) and ast.unparse(n.func) == "time.sleep"),
                   key=lambda n: n.lineno)
    assert [ast.unparse(n.args[0]) for n in calls] == ["1", "_wait", "5"]


def test_the_wrapper_keeps_the_source_readers_working():
    """inspect.getsource of the wrapped run is the run's own source, which the source and
    syntax-tree readers of run() in the suite rely on."""
    src = textwrap.dedent(inspect.getsource(CodingAgentTool.run))
    assert src.lstrip().startswith("@_ends_with_the_run")
    assert "tui.begin_response()" in src
