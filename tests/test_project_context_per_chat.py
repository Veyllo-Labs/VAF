# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A chat's VAF.md comes from that chat's project folder, never from the server's directory.

The loader read `os.getcwd()`. In the terminal that is the person's own directory, which is
right. In the web server it is wherever `vaf start` ran: that folder's VAF.md went into every
chat of every person, a chat's own project never counted, the walk went up to the filesystem
root, and the section was then carried from turn to turn by whichever chat had built it.

Pinned here: the runner lane reads the folder the runner hands over for THIS chat and never
climbs above the person's own projects root; the terminal lane keeps its working directory;
the section is resolved again every turn, so the next chat does not inherit the last one's.

MUTATION: put back "preserve the PROJECT CONTEXT part of the old prompt" in chat_step and the
two-chats test goes red; drop `stop_at` in `_project_context_block` and the shared-root test
goes red; read `os.getcwd()` for the runner lane and the no-project test goes red.
"""
import json
import os
from pathlib import Path

import pytest

from vaf import ScriptedBackend, work_folder
from vaf.core import path_jail
from vaf.core.platform import Platform
from vaf.core.project_context import find_project_context_file, load_project_context


def test_the_walk_never_climbs_above_its_ceiling(tmp_path):
    (tmp_path / "VAF.md").write_text("above")
    inner = tmp_path / "home" / "proj"
    inner.mkdir(parents=True)
    assert find_project_context_file(inner) == tmp_path / "VAF.md"
    assert find_project_context_file(inner, stop_at=tmp_path / "home") is None
    (tmp_path / "home" / "VAF.md").write_text("mine")
    assert find_project_context_file(inner, stop_at=tmp_path / "home") == tmp_path / "home" / "VAF.md"
    assert find_project_context_file(tmp_path, stop_at=tmp_path / "home") is None, "outside it"


@pytest.fixture
def agent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "docs"))
    from vaf.core.agent import Agent
    a = Agent(register_signals=False, run_kind="chat",
              backend=ScriptedBackend(lambda request: "Fertig.", aside="Fertig."))
    a.init_chat()
    return a


def _project(root: Path, text: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "VAF.md").write_text(text, encoding="utf-8")
    return root


def test_the_runner_lane_reads_this_chats_project(agent, tmp_path):
    _project(tmp_path, "SERVER DIRECTORY")                     # where the server was started
    agent._current_chat_source = "web"
    agent._chat_project_dir = ""
    assert agent._project_context_block() == "", "no project, no VAF.md - not the server's"
    proj = _project(tmp_path / "docs" / "VAF_Projects" / "ab12cd34" / "chat1" / "site", "SITE RULES")
    agent._chat_project_dir = str(proj)
    block = agent._project_context_block()
    assert "SITE RULES" in block and "SERVER DIRECTORY" not in block


def test_the_runner_starts_as_a_runner_lane():
    """Its first prompt is built before any task sets a source: without this the server's own
    directory was read once, and a turn that does not rebuild the prompt kept it."""
    import inspect
    import vaf.core.headless_runner as hr
    src = inspect.getsource(hr)
    at = src.index('agent = (make_agent or Agent)(verbose=False, register_signals=False, run_kind="chat")')
    first = src[at:at + 600]
    assert first.index('agent._current_chat_source = "web"') < first.index("agent.init_chat()")


def test_the_runner_lane_stops_at_the_persons_own_root(agent, tmp_path):
    root = tmp_path / "docs" / "VAF_Projects"
    _project(root, "EVERYONE")                                  # the shared projects root
    proj = root / "ab12cd34" / "chat1"
    proj.mkdir(parents=True)
    agent._current_chat_source = "telegram"
    agent._chat_project_dir = str(proj)
    assert agent._project_context_block() == ""
    _project(root / "ab12cd34", "MY OWN")
    assert "MY OWN" in agent._project_context_block()


def test_the_file_must_be_one_the_turns_account_may_read(agent, tmp_path):
    """A turn can work in a folder below another account's root (a shared room's), and the
    search climbs from there. MUTATION: drop the `jail_allows` question in
    `_project_context_block` - red."""
    scope = "ab12cd34-0000-4000-8000-000000000001"
    root = tmp_path / "docs" / "VAF_Projects"
    theirs = _project(root / "0b1c2d3e", "ANOTHER ACCOUNT") / "rooms" / "shared"
    theirs.mkdir(parents=True)
    own = _project(root / "ab12cd34", "MY OWN") / "chat1"
    own.mkdir()
    agent._current_chat_source = "web"
    agent._current_user_scope_id, agent._current_user_role = scope, "user"
    agent._chat_project_dir = str(own)
    assert "MY OWN" in agent._project_context_block()
    agent._chat_project_dir = str(theirs)
    assert agent._project_context_block() == ""
    with work_folder(theirs):
        assert agent._project_context_block() == ""


def test_a_declared_folder_makes_the_runners_turn_a_terminals(agent, tmp_path):
    """MUTATION: read `_chat_project_dir` before the declared folder - red."""
    typed_in = _project(tmp_path / "repo", "REPO RULES")
    agent._current_chat_source = "web"
    agent._chat_project_dir = str(_project(tmp_path / "docs" / "VAF_Projects" / "x", "CHAT RULES"))
    with work_folder(typed_in):
        assert "REPO RULES" in agent._project_context_block()
    assert "CHAT RULES" in agent._project_context_block()


def test_the_terminal_lane_keeps_its_working_directory(agent, tmp_path):
    _project(tmp_path, "MY REPO")
    agent._current_chat_source = None
    assert "MY REPO" in agent._project_context_block()


def test_a_session_switch_forgets_the_last_chats_folder(agent, tmp_path, monkeypatch):
    # The switch also points the process-wide session context at the new chat; that is not
    # this test's subject and must not outlive it.
    import vaf.core.subagent_ipc as ipc
    monkeypatch.setattr(ipc, "set_current_session_id", lambda sid: None)
    agent._chat_project_dir = str(tmp_path)
    agent.current_session_id = "green123456"
    agent.load_session_context("red654321")
    assert agent._chat_project_dir == ""


def test_the_next_chat_does_not_inherit_the_last_ones(agent, tmp_path):
    base = tmp_path / "docs" / "VAF_Projects" / "ab12cd34"
    alpha = _project(base / "chat-a", "ALPHA RULES")
    bravo = _project(base / "chat-b", "BRAVO RULES")
    agent._current_chat_source = "web"
    agent._chat_project_dir = str(alpha)
    agent.chat_step(user_input="Hallo", stream_callback=lambda t: None)
    assert "ALPHA RULES" in agent.history[0]["content"]
    agent._chat_project_dir = str(bravo)
    agent.chat_step(user_input="Und jetzt?", stream_callback=lambda t: None)
    prompt = agent.history[0]["content"]
    assert "BRAVO RULES" in prompt and "ALPHA RULES" not in prompt
    last_round = [r for r in agent.api_backend.requests if r.streamed][-1]
    last_prompt = str((last_round.messages or [{}])[0].get("content") or "")
    assert json.dumps(last_prompt).count("PROJECT CONTEXT") == 1


@pytest.fixture
def folders(tmp_path):
    """(a project, a file that is not part of it); skips where links are not available."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "VAF.md").write_text("OUTSIDE")
    project = tmp_path / "work" / "project"
    project.mkdir(parents=True)
    try:
        os.symlink(outside, tmp_path / "probe", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    return project, outside


def _planted(project: Path, outside: Path, how: str) -> None:
    if how == "file":
        os.symlink(outside / "VAF.md", project / "VAF.md")
    elif how == "hidden file":
        (project / ".vaf").mkdir()
        os.symlink(outside / "VAF.md", project / ".vaf" / "VAF.md")
    else:
        os.symlink(outside, project / ".vaf", target_is_directory=outside.is_dir())


@pytest.mark.parametrize("how", ["file", "hidden file", "hidden folder"])
@pytest.mark.parametrize("ceiling", [False, True])
def test_a_link_out_of_the_folder_is_not_read(folders, how, ceiling):
    """The text of a VAF.md goes into the prompt, so it must be the folder's own, with a
    ceiling (a chat's project) and without one (a terminal). The search goes on as if there
    were no file. MUTATION: drop the parents check in `_own_file` - red."""
    project, outside = folders
    _planted(project, outside, how)
    stop_at = project.parent if ceiling else None
    assert find_project_context_file(project, stop_at=stop_at) is None
    assert load_project_context(project, stop_at=stop_at) is None
    (project.parent / "VAF.md").write_text("ABOVE")
    assert load_project_context(project, stop_at=stop_at).content == "ABOVE"


def test_a_link_inside_the_folder_is_read(folders):
    """`VAF.md` kept as a link to the project's own rules is an ordinary setup."""
    project, _outside = folders
    (project / "RULES.md").write_text("OWN RULES")
    os.symlink("RULES.md", project / "VAF.md")
    found = load_project_context(project)
    assert (found.path, found.content) == (project / "VAF.md", "OWN RULES")


def test_a_link_to_a_file_the_file_tools_refuse_is_not_read(folders):
    """MUTATION: drop the `is_safe_path` question in `_own_file` - red."""
    project, _outside = folders
    (project / ".env").write_text("KEY=1")
    os.symlink(".env", project / "VAF.md")
    assert load_project_context(project) is None


@pytest.mark.parametrize("name", ["VAF.md", ".vaf/VAF.md"])
@pytest.mark.parametrize("swapped", ["file", "folder"])
def test_a_link_swapped_in_after_the_check_is_not_read(folders, monkeypatch, name, swapped):
    """The file or its folder becomes a link between the check and the open. MUTATION: read
    the judged path with `open` - red; drop `expect_folder` - the folder rows are red."""
    project, outside = folders
    target = project / name
    target.parent.mkdir(exist_ok=True)
    target.write_text("MINE")
    real_open = path_jail.open_for_read

    def swap(path, **kw):
        if swapped == "file":
            target.unlink()
            os.symlink(outside / "VAF.md", target)
        else:
            target.parent.rename(project.parent / "moved")
            os.symlink(outside, target.parent, target_is_directory=True)
        return real_open(path, **kw)

    assert load_project_context(project).content == "MINE"
    monkeypatch.setattr(path_jail, "open_for_read", swap)
    assert load_project_context(project) is None


@pytest.fixture
def told(monkeypatch):
    """(the narration, the log lines) of a process that has said nothing yet."""
    from vaf.core import agent as engine
    said, logged = [], []
    monkeypatch.setattr(engine, "_skipped_vaf_md", set())
    monkeypatch.setattr(engine, "narrate", lambda source, text, level="info", **k: said.append(text))
    monkeypatch.setattr(engine, "append_domain_log", lambda domain, text: logged.append(text))
    return said, logged


@pytest.mark.parametrize("how", ["file", "hidden file", "hidden folder"])
def test_a_terminal_says_once_why_a_linked_file_is_not_read(agent, folders, monkeypatch, told, how):
    """The person sees why the project's rules vanished and what to do, once per process, and the
    model sees nothing of it. Where the link leads is named nowhere. MUTATION: drop
    `on_skipped` in `_project_context_block`, or the memory of what was said - red."""
    project, outside = folders
    _planted(project, outside, how)
    monkeypatch.chdir(project)
    agent._current_chat_source = None
    assert [agent._project_context_block() for _ in range(3)] == [""] * 3
    named = project / ("VAF.md" if how == "file" else ".vaf/VAF.md")
    said, logged = told
    assert said == [f"{named} was not read: it is a link that leads out of its folder. "
                    "Replace the link with a real VAF.md in this folder."]
    assert logged == [f"[VAF.md] {said[0]}"] and str(outside) not in said[0]


@pytest.mark.parametrize("how", ["file", "hidden file", "hidden folder"])
def test_a_terminal_says_nothing_of_a_link_to_nothing(agent, folders, monkeypatch, told, how):
    """There was nothing to read: a home folder whose `.vaf` lies on another disk would be told
    of in every folder below it. MUTATION: drop the `isfile` question - red."""
    project, outside = folders
    _planted(project, outside, how)
    (outside / "VAF.md").unlink()
    below = project / "sub"
    below.mkdir()
    monkeypatch.chdir(below)
    agent._current_chat_source = None
    assert agent._project_context_block() == "" and told == ([], [])


def test_a_protected_target_is_said_as_such(agent, folders, monkeypatch, told):
    project, _outside = folders
    (project / ".env").write_text("KEY=1")
    os.symlink(".env", project / "VAF.md")
    monkeypatch.chdir(project)
    agent._current_chat_source = None
    assert agent._project_context_block() == ""
    assert told[0] == [f"{project / 'VAF.md'} was not read: it is a link to a file that VAF keeps "
                       "out of the prompt, such as .env or a key file. Replace the link with a "
                       "real VAF.md in this folder."]


def test_a_chat_of_the_service_logs_it_only(agent, folders, tmp_path, told):
    """Nobody works in a chat's project folder by hand, and its reader can be somebody else. A
    turn that works in a terminal's folder says it, also after the log had it. MUTATION: narrate
    on every lane; remember the path alone - red."""
    project, outside = folders
    _planted(project, outside, "file")
    agent._current_chat_source = "web"
    agent._chat_project_dir = str(project)
    assert agent._project_context_block() == ""
    assert told[0] == [] and len(told[1]) == 1
    with work_folder(project):
        assert agent._project_context_block() == ""
    assert len(told[0]) == 1


def test_an_account_hears_only_of_folders_it_may_read(agent, folders, tmp_path, told):
    """The search climbs out of the account's own tree. A link up there is the owner's, and the
    account is told neither of it nor, about its own link, whether anything is at the other end.
    MUTATION: drop the `jail_allows` question; ask `isfile` on this lane too - red."""
    _project_folder, outside = folders
    scope = "ab12cd34-0000-4000-8000-000000000001"
    own = tmp_path / "docs" / "VAF_Projects" / "ab12cd34" / "site"
    own.mkdir(parents=True)
    os.symlink(outside, tmp_path / "docs" / ".vaf", target_is_directory=outside.is_dir())
    agent._current_chat_source = "web"
    agent._current_user_scope_id, agent._current_user_role = scope, "user"
    said, logged = told
    with work_folder(own):
        assert agent._project_context_block() == ""
        assert said == [] and len(logged) == 1, "a link above the account's tree"
        os.symlink(outside / "no such file", own / "VAF.md")
        assert agent._project_context_block() == ""
    assert len(said) == 1 and said[0].startswith(f"{own / 'VAF.md'} was not read")


@pytest.mark.parametrize("run", [{"_run_kind": "automation"}, {"_run_kind": "thinking"},
                                 {"_background_run": True}])
def test_a_run_nobody_watches_tells_nobody(agent, folders, monkeypatch, told, run):
    """An automation and a thinking run have no chat source, like a terminal, and work in the
    service's folder. MUTATION: drop the `runs_in_background` question - red."""
    project, outside = folders
    _planted(project, outside, "file")
    monkeypatch.chdir(project)
    agent._current_chat_source = None
    for name, value in run.items():
        setattr(agent, name, value)
    assert agent._project_context_block() == ""
    assert told[0] == [] and len(told[1]) == 1
