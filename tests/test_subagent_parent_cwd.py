# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Sub-agents work WHERE their caller works.

Terminal children never inherited the spawning agent's cwd on Linux
(gnome-terminal is a D-Bus client of a long-lived server: they start in
$HOME) or macOS (Apple event to the running Terminal.app) - so a coder
spawned from a project checkout never saw that project, failed the
project-root check and fell back to VAF_Projects. Seven spawn sites each
build their own extra_env; the cwd travels through ONE producer instead
(`open_new_terminal` stamps VAF_PARENT_CWD) and ONE consumer
(`Platform.adopt_parent_cwd()` in the sub-agent and workflow entries).

A folder declared for the turn (vaf/core/work_folder.py) crosses beside it as VAF_WORK_FOLDER:
the child works there, while its process runs in the caller's folder.
"""
import os
import subprocess as real_subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core.platform import Platform


# ── the producer ────────────────────────────────────────────────────────────────────

class _FakeProc:
    pid = 4242
    stdout = None

    def wait(self, timeout=None):
        return 0


def _spawn_captured(monkeypatch, extra_env):
    captured = {}

    def fake_popen(*args, **kwargs):
        captured["env"] = kwargs.get("env")
        return _FakeProc()

    monkeypatch.setattr(real_subprocess, "Popen", fake_popen)
    # The REAL spawn, which the suite otherwise stubs (conftest `_no_child_processes`):
    # this test is about what it hands the child, and Popen is faked right above.
    monkeypatch.setattr(Platform, "open_new_terminal", Platform._real_open_new_terminal)
    # Piped lane: env travels as a REAL env dict, so the stamp is observable
    # without opening a terminal window.
    Platform.open_new_terminal(["echo", "x"], extra_env=extra_env)
    return captured.get("env") or {}


def test_the_spawn_stamps_the_callers_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    env = _spawn_captured(monkeypatch, {"VAF_SPAWN_MODE": "piped"})
    assert env.get("VAF_PARENT_CWD") == str(tmp_path)


def test_an_explicit_caller_value_wins(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    env = _spawn_captured(monkeypatch, {"VAF_SPAWN_MODE": "piped",
                                        "VAF_PARENT_CWD": "/elsewhere"})
    assert env.get("VAF_PARENT_CWD") == "/elsewhere"


def test_a_declared_folder_crosses_beside_the_callers_cwd(monkeypatch, tmp_path):
    """MUTATION: put the declared folder into VAF_PARENT_CWD, leave VAF_WORK_FOLDER out, or set
    it only when a folder is declared (a stale value then reaches the child) - red."""
    import vaf
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(tmp_path)
    with vaf.work_folder(project):
        env = _spawn_captured(monkeypatch, {"VAF_SPAWN_MODE": "piped"})
        given = _spawn_captured(monkeypatch, {"VAF_SPAWN_MODE": "piped",
                                              "VAF_WORK_FOLDER": "/elsewhere"})
    assert (env["VAF_WORK_FOLDER"], env["VAF_PARENT_CWD"]) == (str(project), str(tmp_path))
    assert given["VAF_WORK_FOLDER"] == "/elsewhere"
    assert "VAF_WORK_FOLDER" not in os.environ
    monkeypatch.setenv("VAF_WORK_FOLDER", "/stale")
    assert _spawn_captured(monkeypatch, {"VAF_SPAWN_MODE": "piped"})["VAF_WORK_FOLDER"] == ""


@pytest.mark.parametrize("parent, caller, carried", [
    ("1", {}, True),
    ("1", {"VAF_NO_LOCAL_INFERENCE": "0"}, True),     # a caller's value cannot lift it
    ("", {}, False),
])
def test_a_terminal_window_child_keeps_refusing_local_inference(monkeypatch, tmp_path, parent,
                                                                caller, carried):
    """A terminal window's shell does not inherit the parent's environment (gnome-terminal
    is a D-Bus client, Terminal.app an Apple event), so a parent that refuses local inference
    by VAF_NO_LOCAL_INFERENCE opened a sub-agent that could start one. MUTATION: drop the
    forwarding in `open_new_terminal` - red."""
    launched = []

    def fake_popen(args, *a, **kw):
        launched.append(args)
        return _FakeProc()

    monkeypatch.setattr(real_subprocess, "Popen", fake_popen)
    monkeypatch.setattr(Platform, "open_new_terminal", Platform._real_open_new_terminal)
    monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: False))
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: False))
    monkeypatch.setattr(Platform, "has_command", staticmethod(lambda name: name == "xterm"))
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("VAF_NO_LOCAL_INFERENCE", parent)
    monkeypatch.chdir(tmp_path)
    assert Platform.open_new_terminal(["echo", "x"], extra_env={"VAF_SPAWN_MODE": "terminal",
                                                                **caller})
    command = launched[-1]                     # xterm -e env NAME=value ... echo x
    assert command[-2:] == ["echo", "x"]
    assert ("VAF_NO_LOCAL_INFERENCE=1" in command) is carried, command
    assert "VAF_NO_LOCAL_INFERENCE=0" not in command


# ── the consumer ────────────────────────────────────────────────────────────────────

def test_adopt_changes_into_the_parents_directory(monkeypatch, tmp_path):
    target = tmp_path / "project"
    target.mkdir()
    monkeypatch.chdir(tmp_path)              # teardown restores the real cwd
    monkeypatch.setenv("VAF_PARENT_CWD", str(target))
    assert Platform.adopt_parent_cwd() is True
    assert Path(os.getcwd()) == target


def test_a_missing_directory_is_a_quiet_no(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VAF_PARENT_CWD", str(tmp_path / "gone"))
    assert Platform.adopt_parent_cwd() is False
    assert Path(os.getcwd()) == tmp_path

    monkeypatch.delenv("VAF_PARENT_CWD")
    assert Platform.adopt_parent_cwd() is False
    assert Path(os.getcwd()) == tmp_path


# ── the entries actually consume it ─────────────────────────────────────────────────

def test_both_child_entries_adopt_the_cwd():
    """Wiring pin: the producer is worthless if no entry calls the consumer.
    Source-level on purpose - running the real entries spawns agents."""
    for rel in ("vaf/cli/cmd/subagent.py", "vaf/cli/cmd/workflow.py"):
        src = (Path(__file__).resolve().parents[1] / rel).read_text(encoding="utf-8")
        assert "adopt_parent_cwd()" in src, f"{rel} no longer adopts the caller's cwd"


# ── what it was all for: the coder sees the project ─────────────────────────────────

def test_the_coder_stays_in_a_project_cwd(monkeypatch, tmp_path):
    """With the cwd adopted, the existing project-root check finally fires for
    a spawned coder: a marker file plus a non-create task means "work HERE"."""
    from vaf.tools.coder import CodingAgentTool

    project = tmp_path / "myrepo"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='x'\n")
    monkeypatch.chdir(project)

    dummy = SimpleNamespace(
        _generate_project_directory=lambda task, **_: "GENERATED-NEW")
    base = CodingAgentTool._determine_base_dir(dummy, "fix the failing tests")
    assert base == str(project)

    base = CodingAgentTool._determine_base_dir(dummy, "create new project for a blog")
    assert base == "GENERATED-NEW", "create-intent must still get a fresh folder"


def test_a_child_of_a_turn_with_a_folder(monkeypatch, tmp_path):
    """The child's process runs in the caller's folder and the coder works in the turn's. Its
    working memory is the caller's: the chat's, and without a chat the one of the folder both
    processes run in. MUTATION: do not take the variable over in `adopt_parent_cwd`, or
    start the child in the turn's folder - red."""
    from vaf.core import work_folder
    from vaf.core.main_persistence import MainPersistenceManager
    from vaf.tools.coder import CodingAgentTool
    project, service = tmp_path / "project", tmp_path / "service"
    project.mkdir()
    service.mkdir()
    monkeypatch.chdir(service)
    chat, folder = (MainPersistenceManager(session_id="web_chat-1").context_dir,
                    MainPersistenceManager().context_dir)

    monkeypatch.chdir(tmp_path)                 # where a terminal window starts a child
    monkeypatch.setenv("VAF_PARENT_CWD", str(service))
    monkeypatch.setenv("VAF_WORK_FOLDER", str(project))
    monkeypatch.setattr(work_folder, "_inherited", "")
    assert Platform.adopt_parent_cwd() is True
    dummy = SimpleNamespace(_generate_project_directory=lambda task, **_: "GENERATED-NEW")
    assert CodingAgentTool._determine_base_dir(dummy, "fix the failing tests") == str(project)
    assert MainPersistenceManager(session_id="web_chat-1").context_dir == chat
    assert MainPersistenceManager().context_dir == folder


_ASK = ("import os, vaf; print(vaf.current_work_folder()); "
        "print(os.environ.get('VAF_WORK_FOLDER', 'not set'))")
_CHILD = """
import subprocess, sys
from vaf.core.platform import Platform
from vaf.core.processes import agent_env, run_foreground
from vaf.core.work_folder import current_work_folder
if sys.argv[1] == "child":
    Platform.adopt_parent_cwd()
print(current_work_folder())
print(run_foreground(sys.argv[2], timeout=60, env=agent_env()).stdout.strip())
"""


def test_the_variable_counts_for_the_child_it_was_meant_for_and_nobody_else(tmp_path):
    """Real processes. The sub-agent's own works in the turn's folder; a program that a command
    of it starts after a `cd`, and any VAF process that merely finds the variable in its
    environment (a shell somebody left behind), work in their own current folder. A name that
    ends in a blank is kept. MUTATION: read the variable in `declared_work_folder`; leave it in
    the environment in `adopt_inherited_work_folder`; strip the value - red."""
    named = "project" if os.name == "nt" else "project "
    folders = {name: tmp_path / name for name in (named, "other", "service")}
    for folder in folders.values():
        folder.mkdir()
    (tmp_path / "ask.py").write_text(_ASK, encoding="utf-8")
    cd = "cd /d" if os.name == "nt" else "cd"
    command = f'{cd} "{folders["other"]}" && "{sys.executable}" "{tmp_path / "ask.py"}"'
    env = {**os.environ, "VAF_WORK_FOLDER": str(folders[named]),
           "VAF_PARENT_CWD": str(folders["service"]),
           "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    seen = {}
    for kind in ("child", "bystander"):
        done = real_subprocess.run([sys.executable, "-c", _CHILD, kind, command], text=True,
                                   cwd=folders["service"], env=env, capture_output=True)
        assert done.returncode == 0, done.stderr
        seen[kind] = done.stdout.splitlines()
    other = os.path.realpath(folders["other"])
    assert seen["child"] == [str(folders[named]), other, "not set"]
    assert seen["bystander"][:2] == [os.path.realpath(folders["service"]), other]


# ── the verdict must not call an edit a failure ─────────────────────────────────────

def _git(args, cwd):
    import subprocess
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                          text=True, check=True)


def test_an_edit_only_run_is_an_outcome_not_a_failure(tmp_path):
    """The create-bookkeeping stays empty when a run only MODIFIES files; the
    live incident reported "FAILED / No files were created" over a committed,
    successful README edit. Git knows better and is asked."""
    from vaf.tools.coder import _rescue_edited_outcome

    repo = tmp_path / "r"
    repo.mkdir()
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.invalid"], repo)
    _git(["config", "user.name", "t"], repo)
    (repo / "README.md").write_text("# alt\n")
    _git(["add", "-A"], repo)
    _git(["commit", "-qm", "base"], repo)
    baseline = _git(["rev-parse", "HEAD"], repo).stdout.strip()

    (repo / "README.md").write_text("# alt\n\n## Installation\n")
    out = _rescue_edited_outcome([], str(repo), baseline)
    assert out == ["README.md"], out

    # A truly empty run stays an honest failure.
    _git(["checkout", "-q", "--", "README.md"], repo)
    assert _rescue_edited_outcome([], str(repo), baseline) == []

    # Non-empty bookkeeping passes through untouched (no needless git work).
    assert _rescue_edited_outcome(["a.py"], str(repo), baseline) == ["a.py"]


def test_the_verdict_consults_the_rescue():
    """Wiring pin inside the 6000-line run(): the helper is worthless if the
    verdict does not call it before the files_created split."""
    import inspect

    import vaf.tools.coder as c

    src = inspect.getsource(c.CodingAgentTool.run)
    assert "files_created = _rescue_edited_outcome(" in src
