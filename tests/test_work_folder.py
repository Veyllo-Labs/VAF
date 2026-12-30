# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A declared work folder answers every question about "here" as a process started there would.

VAF's service, and any application with more than one project, runs in a folder that belongs to
no turn. `vaf.core.work_folder` names the turn's own. The oracle of the table below is the
process itself: each reader is asked once with the process in the project, and once with the
process elsewhere and the project declared, and the two answers must be equal. The third call,
elsewhere with nothing declared, must differ, or the row would prove nothing.
"""
import ast
import contextvars
import json
import os
import random
import subprocess
import sys
import threading
from contextlib import nullcontext
from pathlib import Path

import pytest

import vaf
from vaf import ScriptedBackend
from vaf.core import work_folder as wf
from vaf.core.platform import Platform

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """(the project, the folder the process runs in): the second has none of the first's."""
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "docs"))
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    (project / "sub").mkdir(parents=True)
    elsewhere.mkdir()
    (project / "main.py").write_text("def here():\n    return 1\n", encoding="utf-8")
    (project / "notes.txt").write_text("the project's note", encoding="utf-8")
    (project / "sub" / "deep.txt").write_text("deep", encoding="utf-8")
    (project / "VAF.md").write_text("PROJECT RULES", encoding="utf-8")
    (project / "package.json").write_text("{}", encoding="utf-8")
    return project, elsewhere


@pytest.fixture
def agent(folders, monkeypatch):
    monkeypatch.chdir(folders[1])
    from vaf.core.agent import Agent
    a = Agent(register_signals=False, run_kind="chat",
              backend=ScriptedBackend(lambda request: "Done.", aside="Done."))
    a._current_chat_source = None
    a.init_chat()
    return a


# ── one row per reader ──────────────────────────────────────────────────────────────

def _tool(name, **args):
    def call(_agent):
        import vaf.tools.filesystem as fs
        return getattr(fs, name)().run(**args)
    return call


def _edit(_agent):
    from vaf.tools.filesystem import EditFileTool, ReadFileTool
    done = EditFileTool().run(path="notes.txt", edits=[{"search": "note", "replace": "text"}])
    back = ReadFileTool().run(path="notes.txt")
    EditFileTool().run(path="notes.txt", edits=[{"search": "text", "replace": "note"}])
    return done, back


def _move(_agent):
    from vaf.tools.filesystem import MoveFileTool
    return MoveFileTool().run(src="sub/deep.txt", dst="sub/b.txt"), \
        MoveFileTool().run(src="sub/b.txt", dst="sub/deep.txt")


def _attachment(_agent):
    from vaf.tools.filesystem import outgoing_allowed
    file, path, problem = outgoing_allowed("notes.txt")
    with file or nullcontext():
        return path, problem, bool(file)


def _notes_tool(_agent):
    from vaf.tools.filesystem import tool_work_folder
    return tool_work_folder({}), tool_work_folder({"base_dir": "sub"})


def _codesearch(_agent):
    from vaf.tools.codesearch import CodeSearchTool
    return CodeSearchTool().run(query="here", search_type="symbol", path="main.py")


def _linter(_agent):
    from vaf.tools.linter import LinterTool
    return LinterTool().run(path="notes.txt")


def _viewer(_agent):
    from vaf.tools.document_viewer import DocumentViewerTool, _path_from_string
    return _path_from_string("notes.txt"), DocumentViewerTool().run(path="missing.txt")


def _learn(_agent):
    from vaf.tools.learn_document import LearnDocumentTool
    return LearnDocumentTool().run(path="sub", _agent=object())


def _history(_agent):
    from vaf.tools.project_git import _resolve_project
    return _resolve_project("sub")


def _cloud(_agent):
    from vaf.tools.cloud_storage import _action_save
    done = _action_save("anna", "acct1", "dropbox", "notes.txt", None)
    return done.split(":")[0]


def _librarian(_agent):
    from vaf.tools.librarian import LibrarianTool
    return LibrarianTool()._extract_path("count the files here")


_PRINT_CWD = [sys.executable, "-c", "import os; print(os.getcwd())"]


def _command(_agent):
    from vaf.core.processes import agent_env, run_foreground
    return run_foreground(_PRINT_CWD, shell=False, timeout=30, env=agent_env()).stdout.strip()


def _background(_agent):
    from vaf.core import processes
    record = processes.start(subprocess.list2cmdline(_PRINT_CWD), session_id="web_chat-1")
    record.popen.wait(timeout=30)
    return Path(record.log_path).read_text(encoding="utf-8").strip()


def _coder(_agent):
    from types import SimpleNamespace
    from vaf.tools import coder
    tool = SimpleNamespace(_generate_project_directory=lambda task, **_: "NEW",
                           _get_session_project_path=lambda task, **_: "")
    tool._determine_base_dir = (
        lambda task, **kw: coder.CodingAgentTool._determine_base_dir(tool, task, **kw))
    choice = [coder._choose_base_dir(tool, "fix the test", given, scope=None, role=None,
                                     content_only=False).base_dir for given in ("", "sub")]
    return choice + [coder.CodingAgentTool._determine_base_dir(tool, "fix it", "sub")]


def _workspace_block(agent):
    from vaf.core.workspace import WorkspaceManager
    agent.workspace = WorkspaceManager()        # as an agent built in the process's folder
    prompt = agent.prompt_manager.build_prompt()
    return prompt[prompt.index("<workspace>"):prompt.index("</workspace>")]


def _vaf_md(agent):
    return agent._project_context_block()


ROWS = {
    "read_file": _tool("ReadFileTool", path="notes.txt"),
    "list_files": _tool("ListFilesTool", path="."),
    "folder_size": _tool("FolderSizeTool", path="sub"),
    "tree": _tool("TreeTool", path="."),
    "find_files": _tool("FinderTool", pattern="*.txt"),
    "edit_file": _edit, "move_file": _move, "an attachment": _attachment,
    "the git and notes tools": _notes_tool, "codesearch": _codesearch, "linter": _linter,
    "document_viewer": _viewer, "learn_document": _learn, "project_history": _history,
    "cloud_storage": _cloud, "librarian": _librarian, "a command": _command,
    "a background command": _background, "the coder": _coder,
    "<workspace>": _workspace_block, "VAF.md": _vaf_md,
}


@pytest.mark.parametrize("row", ROWS)
def test_each_reader_equals_a_process_started_there(folders, agent, monkeypatch, row):
    """MUTATION: give any one of the readers the process's folder again - its row is red."""
    project, elsewhere = folders
    monkeypatch.setattr("vaf.tools.cloud_storage._get_sync_dir",
                        lambda user, account: project.parent)
    ask = ROWS[row]
    outside = ask(agent)
    monkeypatch.chdir(project)
    there = ask(agent)
    monkeypatch.chdir(elsewhere)
    with vaf.work_folder(project):
        declared = ask(agent)
    assert declared == there
    assert outside != there, "this row does not depend on the folder"
    assert ask(agent) == outside, "nothing is left behind"


def test_without_one_the_process_folder_counts(folders, monkeypatch):
    """The same expression as before the folder could be declared, for every spelling."""
    monkeypatch.chdir(folders[0])
    assert (wf.declared_work_folder(), wf.current_work_folder()) == ("", os.getcwd())
    for path in ("a.txt", "sub/../a", "~/x", "~nobody-here/x", ".", "", str(folders[1] / "b")):
        assert wf.in_work_folder(path) == os.path.abspath(os.path.expanduser(path))


@pytest.mark.skipif(os.name == "nt", reason="Windows does not remove a folder in use")
def test_an_absolute_path_needs_no_current_folder(tmp_path, monkeypatch):
    """A start folder that was deleted costs relative paths only. MUTATION: join to
    `current_work_folder()` in `in_work_folder` - red."""
    from vaf.tools.filesystem import is_safe_path
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    assert is_safe_path(str(tmp_path / "a.txt")) == (True, str(tmp_path / "a.txt"))


# ── the gate ────────────────────────────────────────────────────────────────────────

class _Gated(vaf.BaseTool):
    name = "gated_probe"
    description = "probe"
    permission_level = "dangerous"
    parameters = {"type": "object", "properties": {}}

    def run(self, **kwargs):
        return "ran"


def test_always_trusts_the_turns_folder(folders, agent, monkeypatch):
    """"Always (tool + this folder)" trusts, and the question names, the folder the turn works
    in, from the agent and from a `ToolCaller` that was given none. MUTATION: `Path.cwd()` at
    either place - red."""
    from vaf.core import trust
    project, elsewhere = folders
    trusted, asked = [], []
    monkeypatch.setattr(trust, "mark_trusted_dir",
                        lambda folder, scope=None: trusted.append(str(folder)))
    monkeypatch.setattr(trust, "set_tool_policy", lambda *a: None)
    agent.tools["gated_probe"] = _Gated()
    agent._noninteractive = False
    monkeypatch.setattr(agent, "_plan_gate_decision", lambda *a, **k: None)
    agent.set_confirmation_responder(
        lambda tool, reason, event=None: asked.append(event["cwd"]) or "allow_always")
    caller = vaf.ToolCaller({"gated_probe": _Gated()}, interactive=True, poll=0.01,
                            decide=lambda tool, reason, event=None:
                            asked.append(event["cwd"]) or "allow_always")
    with vaf.work_folder(project):
        assert agent.execute_tool("gated_probe", {}) == "ran"
        assert caller.call("gated_probe", {}).result == "ran"
    assert asked == trusted == [str(project)] * 2


# ── the judged path is the path used ────────────────────────────────────────────────

def test_environment_copy_uses_the_judged_path(folders, monkeypatch):
    """A tool that asked the screen opens what the screen answered. Handed its own text it
    would copy or mount a same-named folder of the process's. MUTATION: pass the raw
    `host_path`, or the raw `project_path`, on - red."""
    from types import SimpleNamespace
    from vaf.tools import environments
    project, elsewhere = folders
    seen = []

    class Manager:
        def copy_in(self, scope, env_id, host_path, dest, *, walk):
            assert walk.root == host_path
            seen.append(host_path)
            return dest

        def copy_out(self, scope, env_id, path, host_dir):
            seen.append(host_dir)
            return []

        def create(self, scope, **kw):
            seen.append(kw["project_path"])
            return SimpleNamespace(id="env-1", kind="project", project_path=kw["project_path"],
                                   describe=lambda: "env-1")

    monkeypatch.setattr(environments, "_manager", Manager)
    monkeypatch.chdir(elsewhere)
    with vaf.work_folder(project):
        move = environments.SandboxTransferTool()
        move.run(action="copy_in", environment="env-1", host_path="sub")
        move.run(action="copy_out", environment="env-1", host_path="sub", path="x")
        environments.SandboxManageTool().run(action="create", kind="project", project_path="sub")
    assert seen == [str(project / "sub")] * 3


def test_a_rendered_page_is_the_judged_file(folders, monkeypatch):
    """MUTATION: hand the raw `target` to `render_page` - red."""
    from vaf.core import browser_render
    from vaf.tools import render_check
    project, elsewhere = folders
    seen = []
    monkeypatch.setattr(browser_render, "render_page",
                        lambda target, **kw: seen.append(target) or {"ok": False, "error": "x"})
    monkeypatch.chdir(elsewhere)
    with vaf.work_folder(project):
        render_check.RenderCheckTool().run(target="notes.txt")
    assert seen == [str(project / "notes.txt")]


@pytest.mark.parametrize("share", ["//host/share", "\\\\host\\share", " //host/share"])
def test_a_share_path_is_refused_before_it_is_joined(folders, share):
    """Joined to a folder on this system a Windows share reads as a name in it. MUTATION: drop
    the `is_remote_path` question in `in_work_folder` - red."""
    from vaf.core.workspace_guard import REMOTE_PROJECT_DIR
    from vaf.tools.filesystem import REMOTE_PATH_REFUSAL, is_safe_path, tool_work_folder
    with vaf.work_folder(folders[0]):
        assert is_safe_path(share, read_only=True) == (False, REMOTE_PATH_REFUSAL)
        assert REMOTE_PROJECT_DIR in tool_work_folder({"base_dir": share})[1]


# ── the declaration itself ──────────────────────────────────────────────────────────

def test_only_an_existing_absolute_folder_is_declared(folders, monkeypatch):
    """MUTATION: drop either half of the check in `work_folder` - red."""
    project, _elsewhere = folders
    monkeypatch.chdir(project)
    for wrong in ("sub", "", str(project / "missing"), str(project / "notes.txt")):
        with pytest.raises(ValueError):
            with vaf.work_folder(wrong):
                pass
    assert vaf.current_work_folder() == os.getcwd()


def test_the_folder_before_comes_back_also_after_an_error(folders):
    """MUTATION: drop the `finally` in `work_folder` - red."""
    project, elsewhere = folders
    with vaf.work_folder(project) as named:
        assert named == vaf.current_work_folder() == str(project)
        with pytest.raises(RuntimeError):
            with vaf.work_folder(elsewhere):
                assert vaf.current_work_folder() == str(elsewhere)
                raise RuntimeError("stop")
        assert vaf.current_work_folder() == str(project)
    assert wf.declared_work_folder() == ""


def test_two_turns_two_folders(folders):
    """Two turns at the same time, their tools on worker threads of `run_bounded`, each see
    their own folder and nobody else's. MUTATION: keep the folder in a module global - red."""
    from vaf.core.bounded_run import run_bounded
    meet, answers = threading.Barrier(2, timeout=30), {}

    def turn(folder):
        with vaf.work_folder(folder):
            meet.wait()

            def tool():
                meet.wait()
                return wf.in_work_folder("a.txt")
            answers[folder] = run_bounded(tool, timeout=30, label="probe")
            meet.wait()

    threads = [threading.Thread(target=turn, args=(folder,)) for folder in folders]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert answers == {folder: str(folder / "a.txt") for folder in folders}
    assert wf.declared_work_folder() == ""


def test_the_process_folder_is_changed_nowhere_new():
    """One process serves many turns, so a turn's folder is never the process's. The two
    places that change it do so for a process that is one run's alone, a sub-agent's and one
    at its start. The third is the test server's child, whose turns are over: it steps out of the
    folder it removes. MUTATION: call `os.chdir` in the runner - red."""
    allowed = {"vaf/core/platform.py", "vaf/core/python_start.py", "vaf/harness/ui_try.py"}
    found = set()
    for path in sorted((REPO / "vaf").rglob("*.py")):
        source = path.read_bytes()
        if b"chdir" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and "chdir" in ast.dump(node.func):
                found.add(path.relative_to(REPO).as_posix())
    assert found == allowed


def test_a_store_without_a_chat_stays_with_the_process(folders, monkeypatch):
    """An agent without a chat opens its working memory when it is built, before a turn's
    folder is known, and its tools open it again during the turn: a key that followed the
    folder would give one agent two memories. MUTATION: name the store by
    `current_work_folder()` - red."""
    from vaf.core.main_persistence import MainPersistenceManager
    monkeypatch.chdir(folders[1])
    built = MainPersistenceManager().context_dir
    with vaf.work_folder(folders[0]):
        assert MainPersistenceManager.for_current_context().context_dir == built


# ── on the facade ───────────────────────────────────────────────────────────────────

def test_an_embedded_agent_works_in_the_declared_folder(folders, monkeypatch):
    """`Agent.run` inside the `with`: the prompt has the project's VAF.md and its folder, and a
    relative path of a tool call finds the project's file."""
    project, elsewhere = folders
    monkeypatch.chdir(elsewhere)
    script = ScriptedBackend([
        ScriptedBackend.tool_call("read_file", {"path": "notes.txt"}), "Read it."])
    embedded = vaf.Agent(backend=script)
    with vaf.work_folder(project):
        assert embedded.run("what does the note say?") == "Read it."
    turn = [r for r in script.requests if r.streamed][-1].messages
    assert "PROJECT RULES" in turn[0]["content"] and f"cwd: {project}\n" in turn[0]["content"]
    assert "the project's note" in json.dumps(turn)


# ── fuzz ────────────────────────────────────────────────────────────────────────────

SEGMENTS = ("..", ".", "", "sub", "notes.txt", "link", "loop", "up", "~", "~/x", "Documents",
            "desktop", "Bilder", "C:", "C:\\x", "a\\b", "\\\\host\\share", "//host/share", ".env",
            ".ssh", ".vaf", "node_modules", "etc", "x\ny", "x\0y", "ä ö", "id_rsa", ".bashrc", "*")


def draw(rng) -> str:
    """One path: a few segments joined by one or more separators, sometimes rooted."""
    parts = [rng.choice(SEGMENTS) for _ in range(rng.randint(1, 5))]
    return rng.choice(("", "", "", "/", "~/", "./")) + rng.choice(("/", "/", "\\", "//")).join(parts)


def fuzz_paths(project, elsewhere, draws, seed) -> list:
    """The paths `is_safe_path` answers differently for a declared folder than for a process
    in it."""
    from vaf.tools.filesystem import is_safe_path
    rng, wrong, before = random.Random(seed), [], os.getcwd()
    try:
        for _ in range(draws):
            path, read = draw(rng), rng.random() < 0.5
            os.chdir(project)
            there = is_safe_path(path, read_only=read)
            os.chdir(elsewhere)
            with vaf.work_folder(project):
                declared = is_safe_path(path, read_only=read)
            if declared != there:
                wrong.append((path, read, there, declared))
    finally:
        os.chdir(before)
    return wrong


def plant_links(project, elsewhere) -> None:
    for name, target in (("link", elsewhere), ("loop", project / "loop"), ("up", project.parent)):
        try:
            os.symlink(target, project / name)
        except (OSError, NotImplementedError):
            pass                        # no links here: the names are then missing entries


def test_a_path_is_judged_as_in_a_process_started_there(folders):
    """MUTATION: join before the alias is read in `is_safe_path` - red."""
    plant_links(*folders)
    assert fuzz_paths(*folders, draws=1500, seed=788) == []


def test_a_path_with_a_null_byte_is_invalid(folders):
    """For a read and a write, with and without a declared folder, wherever the byte stands: a part
    that `..` takes back again counts as well. MUTATION: drop the question in `is_safe_path` -
    red."""
    from vaf.tools.filesystem import is_safe_path
    rng = random.Random(946)
    paths = ["x\0y", "/C:/~/x\0y", "a\0/../b", "\0"]
    paths += [path for path in (draw(rng) for _ in range(1000))
              if "\0" in path and not vaf.is_remote_path(path)]
    assert len(paths) > 50
    for declared in (None, folders[0]):
        with vaf.work_folder(declared) if declared else nullcontext():
            for path in paths:
                for read in (True, False):
                    assert is_safe_path(path, read_only=read) == (False, "Invalid path"), (path, read)


def test_a_path_reads_the_same_under_windows_rules(monkeypatch):
    """Where `./C:\\x` is `C:\\x`, with and without a declared folder; run on every system.
    MUTATION: join the path as it is written - red."""
    from test_program_lookup import PretendOs

    def read(path, cwd, declared=None):
        monkeypatch.setattr(wf, "os", PretendOs("nt", {}, cwd=cwd))
        wf.set_work_folder(declared)
        try:
            return wf.in_work_folder(path)
        finally:
            wf.set_work_folder(None)

    here, rng = "C:\\here\\project", random.Random(869)
    assert read("./C:\\x", "C:\\elsewhere", here) == "C:\\x"
    assert read("sub/../a.txt", "C:\\elsewhere", here) == here + "\\a.txt"
    paths = [draw(rng) for _ in range(4000)]
    assert [p for p in paths if read(p, here) != read(p, "C:\\elsewhere", here)] == []


def _resolve_like_python_3_12_on_windows(monkeypatch) -> list:
    """`Path.resolve` as a Windows Python without the fix of gh-102475 (3.12.10, the runner's)
    answers a path with a drive in a later part: `<here>\\a\\C:\\loop` comes back as `C:loop`, a
    name in the process's current folder of that drive, and `resolve` then looks at it: a loop
    of links there is a RuntimeError. Returns the paths it answered that way."""
    from vaf.core.path_jail import links_without_end
    real, answered = Path.resolve, []

    def resolve(self, strict=False):
        parts = self.parts
        drives = [i for i, part in enumerate(parts) if len(part) == 2 and part[1] == ":"]
        if not self.is_absolute() and str(self)[1:2] == ":":
            return real(Path(os.getcwd(), str(self)[2:]), strict)
        if not drives:
            return real(self, strict)
        rest = parts[drives[-1] + 1:]
        answered.append(str(self))
        if links_without_end(os.path.join(os.getcwd(), *rest)):
            raise RuntimeError("Symlink loop from " + repr(str(self)))
        return Path(parts[drives[-1]] + "/".join(rest))

    monkeypatch.setattr(Path, "resolve", resolve)
    return answered


def test_a_drive_in_a_later_part_is_judged_alike_from_every_folder(folders, monkeypatch):
    """The answer came from what lies in the process's current folder: "Invalid path" with a
    loop of links there, and links without an end from anywhere else, for a path without a
    link. MUTATION: drop the `isabs` question in `is_safe_path` - red."""
    from vaf.tools.filesystem import is_safe_path
    project, elsewhere = folders
    plant_links(project, elsewhere)
    answered = _resolve_like_python_3_12_on_windows(monkeypatch)
    for cwd in folders:
        monkeypatch.chdir(cwd)
        with vaf.work_folder(project):
            for path in ("~/notes.txt/x/C:/loop", "a/host/share/C:/loop", "a/C:/b", "a/C:"):
                assert is_safe_path(path, read_only=True) == (False, "Invalid path"), (cwd, path)
    del answered[:]
    assert fuzz_paths(project, elsewhere, draws=1500, seed=788) == []
    assert len(answered) > 20, "the fuzz drew no such path"


# ── the guard of the readers ────────────────────────────────────────────────────────

def test_a_copied_context_carries_the_folder(folders):
    with vaf.work_folder(folders[0]):
        context = contextvars.copy_context()
    assert context.run(vaf.current_work_folder) == str(folders[0])
