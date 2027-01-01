# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A workflow's project folder is always this run's own, whoever names it.

The folder is bash's workspace in a workflow and the place the temporary-file cleanup walks.
`execute()` used to take a `workflow_project_path` from its variables as it was, and the
variables of a model-built workflow are written by the model, so a plan could point bash and
the cleanup at any folder of the host. A value handed in is now accepted only below the run's
own Documents/VAF_Projects[/<uid8>] folder (the resume lane hands back the folder of the run it
continues), and the cleanup refuses any folder outside Documents/VAF_Projects.

A step could also NAME `workflow_project_path` as its output and overwrite the checked value
after the check, and the cleanup read the folder from those outputs (live finding: another
account's app.py, build.sh and index.js deleted by a non-admin's temporary workflow). Three
layers close that, each pinned on its own: the engine keeps the folder it decided outside the
outputs (`WorkflowResult.project_path`) and both cleanup callers read that; an engine-owned
output name is refused before anything runs (the builder's preflight and `execute()` itself);
and the cleanup checks against the caller's own `VAF_Projects/<uid8>`.

MUTATIONS, each turns the named tests red:
- `execute()` takes the supplied value unchecked again -> the foreign-folder tests (engine
  and run_temp);
- `remove_temp_intermediates` without its containment check -> the cleanup test;
- a cleanup caller back on `outputs["workflow_project_path"]` -> test_the_cleanup_uses_the_
  folder_the_engine_decided (the CLI caller: tests/test_workflow_background.py);
- `execute()` without the engine-owned output check -> test_the_engine_refuses_its_own_output_name;
- the preflight without it -> test_run_temp_refuses_the_engine_output_name;
- the cleanup without the caller's uid8 -> test_the_cleanup_stays_in_the_callers_folder;
- the refused-folder note dropped -> test_the_model_is_told_where_the_files_are;
- the cleanup without the pre-existing snapshot -> test_the_cleanup_keeps_pre_existing_files;
- resume dropping project_path or the snapshot on its early return -> test_resume_carries_the_folder;
- the cleanup unlinking an entry's resolved path, or walking into a linked folder ->
  test_the_cleanup_never_follows_a_link;
- the re-check before each unlink dropped (still not a link; resolved folder inside the
  project) -> test_the_cleanup_rechecks_each_entry;
- an incomplete snapshot treated as complete -> test_an_incomplete_snapshot_skips_the_cleanup;
- execute() without its own snapshot -> test_the_engine_takes_the_snapshot.
"""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core.platform import Platform
from vaf.workflows.engine import WorkflowEngine, WorkflowStep, remove_temp_intermediates

OWN_SCOPE = "ab12cd34-0000-4000-8000-000000000001"
OTHER_UID8 = "ff00ee11"


class _Shell:
    """Stands in for bash: records the workspace each call was given."""
    parameters = {"type": "object", "properties": {"command": {"type": "string"}},
                  "required": ["command"]}

    def __init__(self):
        self.workspaces = []

    def run(self, **kwargs):
        self.workspaces.append(kwargs.get("base_dir"))
        return "ok"


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "Documents"))
    settings = tmp_path / ".vaf"
    settings.mkdir()
    (settings / "keep_me.py").write_text("x")
    return tmp_path


def _run(variables, *, scope=OWN_SCOPE, role=None):
    shell = _Shell()
    engine = WorkflowEngine(tools={"bash": shell}, callback=lambda *a, **k: None,
                            user_scope_id=scope, username="alice", user_role=role)
    engine._workflow_name = "Probe"
    steps = [WorkflowStep(tool="bash", input_template="", args_template={"command": "ls"},
                          output_name="a"),
             WorkflowStep(tool="bash", input_template="", args_template={"command": "pwd"},
                          output_name="b")]
    result = engine.execute(steps, variables=dict(variables))
    return shell, result


def _own_root(home):
    return (home / "Documents" / "VAF_Projects" / OWN_SCOPE[:8]).resolve()


@pytest.mark.parametrize("foreign", [".vaf", f"Documents/VAF_Projects/{OTHER_UID8}/Probe",
                                     "Documents/VAF_Projects"])
def test_a_foreign_folder_is_not_the_bash_workspace(home, foreign):
    target = home / foreign
    target.mkdir(parents=True, exist_ok=True)
    shell, result = _run({"workflow_project_path": str(target)})
    assert result.success, result.error
    assert shell.workspaces and all(w for w in shell.workspaces)
    for workspace in shell.workspaces:
        assert _own_root(home) in Path(workspace).resolve().parents, workspace
    assert result.outputs["workflow_project_path"] == shell.workspaces[0]
    assert (home / ".vaf" / "keep_me.py").exists()


def test_a_resumed_runs_own_folder_is_kept(home):
    own = _own_root(home) / "green123456" / "Probe"
    own.mkdir(parents=True)
    shell, result = _run({"workflow_project_path": str(own)})
    assert shell.workspaces == [str(own), str(own)]


def test_a_resumed_run_keeps_its_folder_below_a_linked_projects_folder(home):
    """MUTATION: judge VAF_Projects itself in `folder_where_it_lies` - red."""
    disk = home / "disk"
    disk.mkdir()
    (home / "Documents").mkdir()
    try:
        (home / "Documents" / "VAF_Projects").symlink_to(disk, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    _shell, first = _run({})
    assert os.path.realpath(disk / OWN_SCOPE[:8] / "Probe") == first.project_path
    kept = os.path.join(first.project_path, "Kept")
    for named in (kept, home / "Documents" / "VAF_Projects" / OWN_SCOPE[:8] / "Probe" / "Kept"):
        _shell, again = _run({"workflow_project_path": str(named)})
        assert again.project_path == kept and not again.supplied_path_refused


ROLES = pytest.mark.parametrize("role", ["user", "admin"])


@ROLES
def test_a_run_has_no_folder_where_the_accounts_folder_leads_elsewhere(home, role):
    """MUTATION, one each - red for an administrator: hand `chat_folder_for_write` the real path
    in `execute`; hold a supplied path against the account's folder as it resolves."""
    elsewhere = home / "elsewhere"
    (elsewhere / "Probe").mkdir(parents=True)
    own = home / "Documents" / "VAF_Projects" / OWN_SCOPE[:8]
    own.parent.mkdir(parents=True)
    try:
        own.symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    for supplied in (None, elsewhere / "Probe", own / "Probe", own / "x" / "y"):
        shell, result = _run({"workflow_project_path": str(supplied)} if supplied else {},
                             role=role)
        assert result.project_path is None
        assert not any(shell.workspaces)
    assert [p.name for p in elsewhere.iterdir()] == ["Probe"]


@ROLES
def test_a_run_makes_no_folder_behind_a_linked_chat_folder(home, monkeypatch, role):
    """MUTATION: hand `chat_folder_for_write` the real path in `execute` - red for an
    administrator; a user's run is refused by the account's question as well."""
    foreign = home / "Documents" / "VAF_Projects" / OTHER_UID8 / "chat"
    foreign.mkdir(parents=True)
    own = _own_root(home)
    own.mkdir()
    try:
        (own / "green123456").symlink_to(foreign, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: "green123456")
    for supplied in (None, own / "green123456" / "x" / "y"):
        shell, result = _run({"workflow_project_path": str(supplied)} if supplied else {},
                             role=role)
        assert result.project_path is None and not any(shell.workspaces)
    assert list(foreign.iterdir()) == []


def test_a_run_in_a_chat_of_another_account_gets_no_folder(home, monkeypatch):
    """The folder is named after the chat's owner, and the run's account may not write there.
    MUTATION: no question about the account in `execute` - red."""
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: "green123456")
    monkeypatch.setattr("vaf.core.session.SessionManager.load", lambda *_a, **_k: SimpleNamespace(
        metadata={"user_scope_id": OTHER_UID8 + OWN_SCOPE[8:]}))
    shell, result = _run({}, role="user")
    assert result.project_path is None and not any(shell.workspaces)
    assert not (home / "Documents" / "VAF_Projects" / OTHER_UID8).exists()


@ROLES
def test_a_supplied_folder_behind_a_link_is_replaced_by_a_fresh_one(home, role):
    """The link stays inside the account's own folder. MUTATION: take the supplied path as it
    resolves, without `folder_where_it_lies` - red."""
    own = _own_root(home)
    other = own / "other"
    other.mkdir(parents=True)
    try:
        (own / "green123456").symlink_to(other, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    _shell, result = _run({"workflow_project_path": str(own / "green123456" / "x" / "y")},
                          role=role)
    assert result.supplied_path_refused and result.project_path == str(own / "Probe")
    assert list(other.iterdir()) == []


def test_the_folder_made_is_the_one_the_account_was_asked_about(home, monkeypatch):
    """A link while the account is asked, an ordinary folder again when the folder is made.
    MUTATION: drop the comparison with the judged path in `execute` - red."""
    import vaf.tools.filesystem as fs
    elsewhere = home / "elsewhere"
    elsewhere.mkdir()
    chat = _own_root(home) / "green123456"
    chat.parent.mkdir(parents=True)
    try:
        chat.symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")
    asked = fs.account_reaches

    def then_restored(path, **kwargs):
        answer = asked(path, **kwargs)
        if chat.is_symlink():
            assert answer
            chat.unlink()
            chat.mkdir()
        return answer
    monkeypatch.setattr(fs, "account_reaches", then_restored)
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: "green123456")
    shell, result = _run({}, role="admin")
    assert not chat.is_symlink()
    assert result.project_path is None and not any(shell.workspaces)
    assert list(elsewhere.iterdir()) == []


def test_a_chat_folder_replaced_after_the_question_gets_no_folder(home, monkeypatch):
    """MUTATION: `os.makedirs` by path in `execute` - red."""
    import vaf.tools.filesystem as fs
    foreign = home / "Documents" / "VAF_Projects" / OTHER_UID8 / "chat"
    foreign.mkdir(parents=True)
    own = _own_root(home) / "green123456"
    own.mkdir(parents=True)
    asked = fs.account_reaches

    def then_replaced(path, **kwargs):
        answer = asked(path, **kwargs)
        if own.is_dir() and not own.is_symlink():
            own.rmdir()
            try:
                own.symlink_to(foreign, target_is_directory=True)
            except (OSError, NotImplementedError):
                pytest.skip("no links on this host")
        return answer
    monkeypatch.setattr(fs, "account_reaches", then_replaced)
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: "green123456")
    _shell, result = _run({})
    assert own.is_symlink() and result.project_path is None
    assert list(foreign.iterdir()) == []


def test_run_temp_cannot_choose_the_folder(home):
    from vaf.tools.agent_workflow_builder import AgentWorkflowBuilderTool
    shell = _Shell()
    agent = SimpleNamespace(tools={"bash": shell}, visible_tools=lambda: {}, current_session_id=None,
                            _current_user_role="admin", _current_user_scope_id=OWN_SCOPE,
                            _current_username="alice")
    out = AgentWorkflowBuilderTool().run(
        action="run_temp", name="Probe", _agent=agent, skip_validation=True,
        variables={"workflow_project_path": str(home / ".vaf")},
        steps=[{"tool": "bash", "args": {"command": "ls"}},
               {"tool": "bash", "args": {"command": "pwd"}}])
    assert "completed" in out, out
    assert shell.workspaces and all(_own_root(home) in Path(w).resolve().parents
                                    for w in shell.workspaces), shell.workspaces
    assert (home / ".vaf" / "keep_me.py").exists(), "the cleanup walked the named folder"


def test_the_cleanup_walks_only_project_folders(home):
    assert remove_temp_intermediates(str(home / ".vaf")) == 0
    assert (home / ".vaf" / "keep_me.py").exists()
    outside_link = home / "Documents" / "VAF_Projects" / "linked"
    outside_link.parent.mkdir(parents=True)
    try:
        outside_link.symlink_to(home / ".vaf", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks on this file system")
    assert remove_temp_intermediates(str(outside_link)) == 0
    assert (home / ".vaf" / "keep_me.py").exists()
    own = home / "Documents" / "VAF_Projects" / "Probe"
    own.mkdir()
    (own / "scratch.py").write_text("x")
    assert remove_temp_intermediates(str(own)) == 1


def _probe_steps(output_name):
    return [WorkflowStep(tool="bash", input_template="", args_template={"command": "ls"},
                         output_name=output_name),
            WorkflowStep(tool="bash", input_template="", args_template={"command": "pwd"},
                         output_name="b")]


def test_the_engine_refuses_its_own_output_name(home):
    shell = _Shell()
    engine = WorkflowEngine(tools={"bash": shell}, callback=lambda *a, **k: None,
                            user_scope_id=OWN_SCOPE, username="alice")
    result = engine.execute(_probe_steps("workflow_project_path"), variables={})
    assert not result.success and "nothing ran" in result.error
    assert "step 1 (bash)" in result.error and "workflow_project_path" in result.error
    assert shell.workspaces == [], "a step ran"


def _agent(shell, scope=OWN_SCOPE):
    return SimpleNamespace(tools={"bash": shell}, visible_tools=lambda: {}, current_session_id=None,
                           _current_user_role="user", _current_user_scope_id=scope,
                           _current_username="alice")


def test_run_temp_refuses_the_engine_output_name(home, monkeypatch):
    import vaf.workflows.engine as engine_module
    from vaf.tools.agent_workflow_builder import AgentWorkflowBuilderTool

    class _Never:
        def __init__(self, *a, **k):
            raise AssertionError("the engine was built for a refused plan")
    monkeypatch.setattr(engine_module, "WorkflowEngine", _Never)
    out = AgentWorkflowBuilderTool().run(
        action="run_temp", name="Probe", _agent=_agent(_Shell()),
        steps=[{"tool": "write_file", "args": {"path": "p.txt", "content": "x"}},
               {"tool": "read_file", "args": {"path": "p.txt"}, "output": "workflow_project_path"}])
    assert out.startswith("Error: nothing ran") and "step 2 (read_file)" in out, out
    assert "belongs to the workflow engine" in out


def _seed(folder):
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("app.py", "build.sh", "index.js", "notes.md"):
        (folder / name).write_text("x")


def test_the_cleanup_uses_the_folder_the_engine_decided(home, monkeypatch):
    """The outputs entry names another folder of the SAME account, which the uid8 check alone
    would let through: only reading the engine's own decision keeps it."""
    import vaf.workflows.engine as engine_module
    from vaf.tools.agent_workflow_builder import AgentWorkflowBuilderTool
    own_run = _own_root(home) / "green123456" / "Probe"
    decoy = _own_root(home) / "green123456" / "Another project"
    _seed(own_run)
    _seed(decoy)

    class _Engine:
        def __init__(self, *a, **k):
            pass

        def execute(self, steps, **kw):
            return SimpleNamespace(success=True, paused=False, error="", final_output="done",
                                   steps=steps, outputs={"workflow_project_path": str(decoy)},
                                   project_path=str(own_run), supplied_path_refused=False)
    monkeypatch.setattr(engine_module, "WorkflowEngine", _Engine)
    out = AgentWorkflowBuilderTool().run(
        action="run_temp", name="Probe", _agent=_agent(_Shell()), skip_validation=True,
        steps=[{"tool": "bash", "args": {"command": "ls"}},
               {"tool": "bash", "args": {"command": "pwd"}}])
    assert "completed" in out, out
    assert sorted(p.name for p in decoy.iterdir()) == ["app.py", "build.sh", "index.js", "notes.md"]
    assert sorted(p.name for p in own_run.iterdir()) == ["notes.md"]


def test_the_cleanup_stays_in_the_callers_folder(home):
    foreign = home / "Documents" / "VAF_Projects" / OTHER_UID8 / "Site"
    _seed(foreign)
    assert remove_temp_intermediates(str(foreign), user_scope_id=OWN_SCOPE) == 0
    assert len(list(foreign.iterdir())) == 4
    own = _own_root(home) / "Probe"
    _seed(own)
    assert remove_temp_intermediates(str(own), user_scope_id=OWN_SCOPE) == 3


def test_the_cleanup_reaches_the_owners_former_folder(home, monkeypatch):
    """The owner's chats from an earlier scope keep their folder, and a run in one of them cleans
    up. Only for the owner. MUTATIONS: the current scope's folder only; every caller's;
    name all of them before the first is asked - red each."""
    from vaf.core import config
    former = "ffeeddcc-0000-4000-8000-000000000002"
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: OWN_SCOPE)
    monkeypatch.setattr(config, "former_owner_scopes", lambda: (former,))
    run = home / "Documents" / "VAF_Projects" / former[:8] / "green123456" / "Probe"
    _seed(run)
    from vaf.core import account_names
    own = _own_root(home) / "Probe"
    _seed(own)
    real = account_names.account_key
    with monkeypatch.context() as m:            # the earlier one cannot be named now
        m.setattr(account_names, "account_key", lambda scope, **k: real(scope, **k) if scope != former
                  else (_ for _ in ()).throw(account_names.AccountFolderUndecided("x")))
        assert remove_temp_intermediates(str(own), user_scope_id=OWN_SCOPE) == 3
    other = "ab12cd35-0000-4000-8000-000000000003"
    assert remove_temp_intermediates(str(run), user_scope_id=other, user_role="admin") == 0
    assert remove_temp_intermediates(str(run), user_scope_id=OWN_SCOPE) == 3


def test_the_reported_attack_leaves_the_other_account_alone(home):
    """The finding as it was reproduced: a non-admin plan that reads another account's folder
    name into the engine's output key. Every layer is in place here."""
    from vaf.tools.agent_workflow_builder import AgentWorkflowBuilderTool
    foreign = home / "Documents" / "VAF_Projects" / OTHER_UID8 / "Site"
    _seed(foreign)
    agent = SimpleNamespace(tools={}, visible_tools=lambda: {}, current_session_id=None,
                            _current_user_role="user", _current_user_scope_id=OWN_SCOPE,
                            _current_username="alice")
    out = AgentWorkflowBuilderTool().run(
        action="run_temp", name="Probe", _agent=agent, skip_validation=True,
        steps=[{"tool": "write_file", "args": {"path": "p.txt", "content": str(foreign)}},
               {"tool": "read_file", "args": {"path": "{workflow_project_path}/p.txt"},
                "output": "workflow_project_path"}])
    assert out.startswith("Error:"), out
    assert len(list(foreign.iterdir())) == 4


def test_the_model_is_told_where_the_files_are(home):
    from vaf.workflows.engine import project_folder_note
    shell, result = _run({"workflow_project_path": str(home / ".vaf")})
    assert result.supplied_path_refused and result.project_path == shell.workspaces[0]
    note = project_folder_note(result)
    assert result.project_path in note and "was not used" in note
    _, kept = _run({"workflow_project_path": str(_own_root(home) / "green123456" / "Probe")})
    assert project_folder_note(kept) == ""


def test_the_cleanup_keeps_pre_existing_files(home):
    from vaf.tools.agent_workflow_builder import AgentWorkflowBuilderTool
    from vaf.workflows.engine import snapshot_intermediates
    project = _own_root(home) / "green123456" / "Site"
    project.mkdir(parents=True)
    (project / "app.py").write_text("print('mine')")  # the user's own code
    before = snapshot_intermediates(str(project))
    shell = _Shell()
    agent = SimpleNamespace(tools={"bash": shell}, visible_tools=lambda: {}, current_session_id=None,
                            _current_user_role="user", _current_user_scope_id=OWN_SCOPE,
                            _current_username="alice")

    class _Engine:
        def __init__(self, *a, **k):
            pass

        def execute(self, steps, **kw):
            (project / "scratch.py").write_text("tmp")  # a script the run creates
            return SimpleNamespace(success=True, paused=False, error="", final_output="done",
                                   steps=steps, outputs={}, project_path=str(project),
                                   supplied_path_refused=False, preexisting_files=before)
    import vaf.workflows.engine as engine_module
    import unittest.mock as _m
    with _m.patch.object(engine_module, "WorkflowEngine", _Engine):
        out = AgentWorkflowBuilderTool().run(
            action="run_temp", name="Site", _agent=agent, skip_validation=True,
            steps=[{"tool": "bash", "args": {"command": "ls"}},
                   {"tool": "bash", "args": {"command": "pwd"}}])
    assert "completed" in out, out
    assert (project / "app.py").exists(), "the run deleted the user's own code"
    assert not (project / "scratch.py").exists(), "the run's own scratch was kept"


def test_resume_carries_the_folder(home):
    """resume_workflow's no-remaining-steps return carries the run's folder and the pre-run
    snapshot, so the cleanup after a resumed run still skips the user's pre-existing files."""
    from vaf.core.subagent_ipc import PausedWorkflow
    import vaf.workflows.engine as engine_module
    own = _own_root(home) / "green123456" / "Resumed"
    own.mkdir(parents=True)
    pre = (str((own / "mine.py").resolve()),)
    paused = PausedWorkflow(
        workflow_id="wf-1", waiting_for_task_id="t1", current_step_index=0,
        outputs={"workflow_project_path": str(own), "a": "done"}, variables={},
        steps_data=[{"tool": "web_search", "input_template": "x", "output_name": "a",
                     "status": "running"}],
        workflow_name="Resumed", created_at="2026-01-01T00:00:00",
        user_scope_id=OWN_SCOPE, preexisting_files=list(pre))
    engine = engine_module.WorkflowEngine(tools={}, callback=lambda *a, **k: None,
                                          user_scope_id=OWN_SCOPE)
    import unittest.mock as _m
    with _m.patch("vaf.core.subagent_ipc.get_ipc", return_value=_m.MagicMock()):
        result = engine.resume_workflow(paused, "the sub-agent result")
    assert result.success and not result.paused
    assert result.project_path == str(own)
    assert result.preexisting_files == pre


def _can_link(tmp_path):
    probe = tmp_path / "link-probe"
    try:
        probe.symlink_to(tmp_path)
    except (OSError, NotImplementedError):
        return False
    probe.unlink()
    return True


def test_the_cleanup_never_follows_a_link(home, tmp_path):
    """A run's shell can make links in its folder. The cleanup removes entries, never what a
    link points at, and does not walk into a linked folder."""
    if not _can_link(tmp_path):
        pytest.skip("no symlinks on this file system")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    (outside / "keep.json").write_text("x")
    (outside / "nested.py").write_text("x")
    project = _own_root(home) / "Linked"
    project.mkdir(parents=True)
    (project / "scratch.py").write_text("x")
    (project / "a.tmp").symlink_to(outside / "keep.txt")
    (project / "b.lock").symlink_to(outside / "keep.json")
    (project / "sub").symlink_to(outside, target_is_directory=True)

    deleted = remove_temp_intermediates(str(project), user_scope_id=OWN_SCOPE, preexisting=())

    assert deleted == 1 and not (project / "scratch.py").exists()
    for target in ("keep.txt", "keep.json", "nested.py"):
        assert (outside / target).exists(), f"the cleanup deleted {target} through a link"


def test_an_incomplete_snapshot_skips_the_cleanup(home, monkeypatch):
    import vaf.core.path_jail as path_jail
    from vaf.workflows.engine import snapshot_intermediates
    project = _own_root(home) / "Unreadable"
    project.mkdir(parents=True)
    (project / "scratch.py").write_text("x")
    real_walk = path_jail.os.walk

    def _walk(top, *args, onerror=None, **kw):
        if onerror:
            onerror(OSError("a folder could not be listed"))
        yield from real_walk(top, *args, **kw)
    monkeypatch.setattr(path_jail.os, "walk", _walk)
    assert snapshot_intermediates(str(project)) is None
    monkeypatch.setattr(path_jail.os, "walk", real_walk)
    assert remove_temp_intermediates(str(project), user_scope_id=OWN_SCOPE, preexisting=None) == 0
    assert (project / "scratch.py").exists()


def test_the_engine_takes_the_snapshot(home):
    """The real execute(): a file already in the folder is in the result's snapshot, and the
    cleanup with that snapshot keeps it."""
    own = _own_root(home) / "green123456" / "Probe"
    own.mkdir(parents=True)
    (own / "app.py").write_text("print('mine')")
    shell, result = _run({"workflow_project_path": str(own)})
    assert result.success and "app.py" in (result.preexisting_files or ())
    (own / "scratch.py").write_text("x")
    remove_temp_intermediates(result.project_path, user_scope_id=OWN_SCOPE,
                              preexisting=result.preexisting_files)
    assert (own / "app.py").exists() and not (own / "scratch.py").exists()


def test_the_cleanup_rechecks_each_entry(home, tmp_path, monkeypatch):
    """The walk can be stale by the time an entry is removed (a folder swapped for a link
    meanwhile). Simulated by a walk that lists a link and a file below a linked folder: the
    cleanup checks each entry again and removes neither, nor anything they point at."""
    import vaf.workflows.engine as engine_module
    if not _can_link(tmp_path):
        pytest.skip("no symlinks on this file system")
    outside = tmp_path / "outside2"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    (outside / "x.py").write_text("x")
    project = _own_root(home) / "Raced"
    project.mkdir(parents=True)
    (project / "a.tmp").symlink_to(outside / "keep.txt")
    (project / "sub").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(engine_module, "_scratch_entries",
                        lambda base: [("a.tmp", False), ("sub/x.py", False)])

    assert remove_temp_intermediates(str(project), user_scope_id=OWN_SCOPE, preexisting=()) == 0
    assert (project / "a.tmp").is_symlink(), "a link entry was removed"
    assert (outside / "keep.txt").exists() and (outside / "x.py").exists()


@ROLES
@pytest.mark.parametrize("tool,args", [
    ("write_file", {"path": "note.txt", "content": "x"}),
    ("move_file", {"src": "a.txt", "dst": "b/c.txt"}),
    ("send_to_user", {"file_path": "note.txt"}),
])
def test_a_relative_file_needs_the_runs_folder(home, monkeypatch, role, tool, args):
    """Without a project folder a relative path would lead to the process's own folder. An
    absolute path, a folder the tool knows by name and an existing file go on. MUTATION: drop the
    refusal from `_inject_workflow_paths` - red."""
    elsewhere, cwd = home / "elsewhere", home / "cwd"
    elsewhere.mkdir()
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    own = home / "Documents" / "VAF_Projects" / OWN_SCOPE[:8]
    own.parent.mkdir(parents=True)
    try:
        own.symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")

    class Recorder:
        parameters = {"type": "object", "properties": {k: {"type": "string"} for k in args}}
        failure_openers = ("Write Error:",)      # the engine's own refusal still counts
        calls = []

        def run(self, **kwargs):
            self.calls.append({k: kwargs.get(k) for k in args})
            return "ok"

    def run(given):
        Recorder.calls = []
        engine = WorkflowEngine(tools={tool: Recorder()}, callback=lambda *a, **k: None,
                                user_scope_id=OWN_SCOPE, username="alice", user_role=role)
        engine._workflow_name = "Probe"
        return engine.execute([WorkflowStep(tool=tool, input_template="", args_template=given,
                                            output_name="a")], variables={})
    result = run(args)
    assert Recorder.calls == [] and not result.success
    assert "This chat has no folder to save into" in str(result.error)
    (cwd / "here.txt").write_text("x")
    keys = [k for k in args if k != "content"]
    for path in (str(home / "abs.txt"), "Desktop/x.txt", "here.txt"):
        given = {**args, **{k: path for k in keys}}
        run(given)
        assert Recorder.calls == [given], path
    assert list(elsewhere.iterdir()) == []


def test_a_run_whose_folder_could_not_be_made_says_so(home, monkeypatch):
    """No link in the way: the answer names no link. MUTATION: one sentence for both - red."""
    from vaf.core import session as session_mod

    def refused(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(session_mod, "chat_folder_for_write", refused)
    engine = WorkflowEngine(tools={"write_file": _Shell()}, callback=lambda *a, **k: None,
                            user_scope_id=OWN_SCOPE, username="alice")
    result = engine.execute([WorkflowStep(tool="write_file", input_template="", output_name="a",
                                          args_template={"path": "n.txt", "content": "x"})],
                            variables={})
    assert "has no project folder" in str(result.error) and "link" not in str(result.error)
