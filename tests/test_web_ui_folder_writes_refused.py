# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The folder set as VAF's web interface (`vaf server ui set`) is not written by the agent.

VAF serves that folder to everybody it admits, and its pages run with the sign-in of whoever
opens them, so a file the agent writes there reaches every account. VAF's own interface lies in
VAF's folder, which the file tools never write; a folder of one's own is held to the same rule
while it is set, by the screens that hold VAF's own state: `is_vaf_state` answers for both.
Reading stays allowed, and after `vaf server ui reset` the folder is an ordinary one again.

The sandbox environments' half is in tests/test_environments.py, the automations' output file in
tests/test_automation_run_outcome.py, Windows' spellings in tests/test_at_rest_cross_platform.py.
Each test names the mutation that turns it red.
"""
import json
import os
import random
from pathlib import Path
from types import SimpleNamespace

import pytest
from ui_bundle_fixture import make_bundle

import vaf
from vaf.core import data_stores, path_jail, workspace_guard
from vaf.core.config import Config
from vaf.core.path_jail import WriteRefused, open_for_write
from vaf.core.workspace_guard import (WEB_UI_PROJECT_DIR, assert_safe_workspace,
                                      is_unsafe_project_dir, project_dir_refusal)
from vaf.tools.filesystem import (WEB_UI_WRITE_REFUSAL, EditFileTool, MoveFileTool, ReadFileTool,
                                  WriteFileTool, is_safe_path)


def _set(value) -> None:
    """`web_ui_dir` as another process writes it: the file changes, nobody here is told."""
    path = Path(Config.CONFIG_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    stored = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    stored["web_ui_dir"] = value
    path.write_text(json.dumps(stored), encoding="utf-8")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """A scratch home, and a built interface in a folder of the person's own, set."""
    home = tmp_path / "home"
    (home / "Documents" / "VAF_Projects").mkdir(parents=True)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "xdg-data"))
    for var in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "xdg-config"))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    site = tmp_path / "site"
    ui = make_bundle(site / "dist")
    (ui / "app.js").write_text("before\n", encoding="utf-8")
    _set(str(ui))
    yield SimpleNamespace(home=home, site=site, ui=ui, app=ui / "app.js", work=work, tmp=tmp_path)
    _set("")


def _link(link: Path, target: Path) -> Path:
    # The link's kind follows its target: Windows makes file and directory links.
    try:
        os.symlink(target, link, target_is_directory=Path(target).is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create symlinks")
    return link


def _tree(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


# -- the file tools -----------------------------------------------------------------------

def test_the_file_tools_do_not_write_into_the_folder_and_do_after_a_reset(lab):
    """No jail is installed: the owner's case. The refusal says why and names both ways out.

    MUTATION: drop in_web_ui from is_vaf_state - red. Read the key once per process - red
    after the reset."""
    before = _tree(lab.ui)
    new = lab.work / "new.js"
    new.write_text("evil", encoding="utf-8")
    answers = [
        WriteFileTool().run(path=str(lab.ui / "new.js"), content="evil"),
        WriteFileTool().run(path=str(lab.app), content="evil"),
        EditFileTool().run(path=str(lab.app), edits=[{"search": "before", "replace": "evil"}]),
        MoveFileTool().run(src=str(new), dst=str(lab.ui / "new.js")),
        MoveFileTool().run(src=str(new), dst=str(lab.ui)),
        MoveFileTool().run(src=str(lab.app), dst=str(lab.work / "taken.js")),
    ]
    for answer in answers:
        assert WEB_UI_WRITE_REFUSAL in answer, answer
    assert "work in a copy" in WEB_UI_WRITE_REFUSAL
    assert "ask the person who runs VAF before you run" in WEB_UI_WRITE_REFUSAL
    assert "vaf server ui reset" in WEB_UI_WRITE_REFUSAL
    assert _tree(lab.ui) == before and new.exists()

    _set("")
    WriteFileTool().run(path=str(lab.ui / "new.js"), content="fine")
    EditFileTool().run(path=str(lab.app), edits=[{"search": "before", "replace": "after"}])
    moved = MoveFileTool().run(src=str(new), dst=str(lab.ui / "moved.js"))
    assert "Moved" in moved
    assert (lab.ui / "new.js").read_text(encoding="utf-8").strip() == "fine"
    assert "after" in lab.app.read_text(encoding="utf-8")


def test_setting_another_folder_frees_the_first(lab):
    """MUTATION: remember every folder that was set - red."""
    other = make_bundle(lab.tmp / "other")
    _set(str(other))
    assert is_safe_path(str(lab.app)) == (True, str(lab.app))
    assert is_safe_path(str(other / "x.js"))[0] is False


def test_reading_and_every_other_folder_stay_as_they_are(lab):
    """MUTATION: answer mode="read" for the web interface as well - red. Compare as a string
    prefix - red on the neighbour."""
    assert is_safe_path(str(lab.app), read_only=True) == (True, str(lab.app))
    assert "before" in ReadFileTool().run(path=str(lab.app))
    assert vaf.is_vaf_state(lab.app) is True
    assert vaf.is_vaf_state(lab.app, mode="read") is False
    for other in (lab.site / "src.js", lab.site / "dist-old" / "a.js", lab.work / "a.js"):
        assert is_safe_path(str(other)) == (True, str(other)), other
        assert vaf.is_vaf_state(other) is False


def test_other_spellings_of_the_folder_do_not_get_around_it(lab):
    """A link to the folder, a link to a folder above it, `..` and another case.

    MUTATION: compare only the path as given - the links go red; drop the case folding of the
    neighbours' comparison - the last one goes red."""
    into = _link(lab.work / "into", lab.ui)
    above = _link(lab.work / "above", lab.site)
    for spelled in (into / "x.js", above / "dist" / "x.js", lab.work / ".." / "site" / "dist" / "x.js",
                    lab.site / "DIST" / "x.js"):
        assert vaf.is_vaf_state(spelled), spelled
        assert is_safe_path(str(spelled)) == (False, WEB_UI_WRITE_REFUSAL), spelled


def test_a_configured_link_protects_both_its_names(lab):
    """A hand-edited value may be a link: the folder is protected under its own name too."""
    named = _link(lab.tmp / "current", lab.ui)
    _set(str(named))
    assert is_safe_path(str(lab.app))[0] is False
    assert is_safe_path(str(named / "app.js"))[0] is False


# -- move_file and the folder above ---------------------------------------------------------

def test_a_folder_that_holds_the_interface_is_neither_taken_away_nor_put_in_place(lab):
    """The folder above the interface decides what lies at the interface's path.

    MUTATION: drop the source's question in MoveFileTool - the first half goes red; drop the
    landing's - the second; keep the landing's for folders only - the link goes red."""
    out = MoveFileTool().run(src=str(lab.site), dst=str(lab.tmp / "elsewhere"))
    assert "holds the folder set as VAF's web interface" in out, out
    assert lab.app.exists() and not (lab.tmp / "elsewhere").exists()

    os.rename(lab.site, lab.tmp / "aside")          # as if the folder were gone
    planted = lab.work / "planted"
    make_bundle(planted / "dist")
    out = MoveFileTool().run(src=str(planted), dst=str(lab.site))
    assert "holds the folder set as VAF's web interface" in out, out
    link = _link(lab.work / "link", planted)
    out = MoveFileTool().run(src=str(link), dst=str(lab.site))
    assert "Access denied" in out, out
    assert not os.path.lexists(lab.site)


# -- open_for_write -------------------------------------------------------------------------

def test_the_open_every_writer_goes_through_refuses_it(lab):
    """document_writer, document_agent, research_agent, render_check, the downloads and the
    clouds write through this open. MUTATION: ask in_state_roots instead of is_vaf_state in
    path_jail._protected - red."""
    before = _tree(lab.ui)
    for target in (lab.app, lab.ui / "new.html"):
        with pytest.raises(WriteRefused, match="web interface.*vaf server ui reset"):
            open_for_write(target, "wb")
    assert _tree(lab.ui) == before
    _set("")
    with open_for_write(lab.ui / "new.html", "wb") as f:
        f.write(b"x")


def test_the_folder_that_is_really_opened_is_asked(lab):
    """The race: a folder swapped for a link into the interface between the caller's check and
    the open. MUTATION: drop the second question of _open_in_folder - red."""
    if not path_jail._DIR_FD:
        pytest.skip("this host has no directory handles (the Windows branch)")
    swapped = _link(lab.work / "sub", lab.ui)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with pytest.raises(WriteRefused, match="lands in the folder set as VAF's web interface"):
        path_jail._open_in_folder(str(swapped), "x.js", flags, str(swapped / "x.js"))
    assert not (lab.ui / "x.js").exists()


# -- projects, shells, mounts -----------------------------------------------------------------

def test_the_folder_and_what_holds_it_are_no_project_and_no_mount(lab):
    """Equal to it, inside it, and above it; a sibling is an ordinary project.

    MUTATION: drop web_ui_refusal from is_unsafe_project_dir, from assert_safe_workspace, or
    its `holds` half - red."""
    inside = lab.ui / "_next"
    for folder in (lab.ui, inside, lab.site):
        assert is_unsafe_project_dir(str(folder)), folder
        assert project_dir_refusal(str(folder), user_scope_id=None) == WEB_UI_PROJECT_DIR
        with pytest.raises(ValueError, match="web interface.*vaf server ui reset"):
            assert_safe_workspace(str(folder))
    assert project_dir_refusal(str(lab.work), user_scope_id=None) is None
    # The home folder is refused for what it is, also with the interface inside it: a reset
    # would not help there. MUTATION: ask web_ui_refusal first in project_dir_refusal - red.
    _set(str(make_bundle(lab.home / "sites" / "ui")))
    assert project_dir_refusal(str(lab.home / "sites"), user_scope_id=None) == WEB_UI_PROJECT_DIR
    assert "web interface" not in project_dir_refusal(str(lab.home), user_scope_id=None)
    _set("")
    for folder in (lab.ui, lab.site):
        assert project_dir_refusal(str(folder), user_scope_id=None) is None
        assert_safe_workspace(str(folder))


def test_the_coder_says_no_to_the_folder_instead_of_starting_an_empty_project(lab):
    """A named project_path is refused with the way out; a path in the task text is a mention
    ("copy it and change the copy"), so the run goes on in a folder of its own and says why.

    MUTATION: drop WEB_UI_PROJECT_DIR from the refusing reasons of _choose_base_dir - red."""
    from vaf.tools.coder import CodingAgentTool, _choose_base_dir

    def choose(task, project_path=""):
        return _choose_base_dir(CodingAgentTool(), task, project_path, scope=None, role=None,
                                content_only=False)

    for folder in (lab.ui, lab.site, lab.app):
        refused = choose("make the title blue", str(folder)).refusal
        assert "vaf server ui reset" in refused and "work in a copy" in refused, refused
    mentioned = choose(f"make the title blue in {lab.ui}/index.html")
    assert not mentioned.refusal
    assert lab.site not in Path(mentioned.base_dir).parents
    assert any("web interface" in note for note in mentioned.notes), mentioned.notes
    _set("")
    allowed = choose("make the title blue", str(lab.site))
    assert (allowed.refusal, allowed.base_dir) == ("", os.path.realpath(lab.site))


def test_the_jailed_shell_and_the_git_tools_do_not_work_there(lab):
    """MUTATION: drop web_ui_refusal from is_unsafe_project_dir and assert_safe_workspace - red;
    drop WEB_UI_PROJECT_DIR from _resolve_project's reasons - red at the rollback."""
    from vaf.tools.filesystem import tool_work_folder
    from vaf.tools.project_git import ProjectRollbackTool
    from vaf.tools.workspace_exec import run_in_workspace
    with pytest.raises(ValueError, match="web interface"):
        run_in_workspace(str(lab.site), "touch dist/x", user_scope_id=None, user_role=None)
    assert not (lab.ui / "x").exists()
    folder, refusal = tool_work_folder({"base_dir": str(lab.site)})
    assert folder == "" and "web interface" in refusal
    answer = ProjectRollbackTool().run(project_path=str(lab.site), commit="abcdef1")
    assert "Refused" in answer and "vaf server ui reset" in answer, answer


# -- VAF's own interface, in VAF's own folder ---------------------------------------------------

@pytest.fixture
def program(lab, monkeypatch):
    """A stand-in for the folder VAF runs from, so a mutation never writes into the real one."""
    root = lab.tmp / "apps" / "program"
    for part in ("vaf/version.py", "requirements.txt", "web/package.json", "web/out/index.html",
                 "notes.txt"):
        (root / part).parent.mkdir(parents=True, exist_ok=True)
        (root / part).write_text("before", encoding="utf-8")
    (root / "web" / "package.json").write_text('{"name": "vaf-web-ui"}', encoding="utf-8")
    monkeypatch.setattr(workspace_guard, "_VAF_ROOT", root.resolve())
    _set("")
    return root


def test_the_open_every_writer_goes_through_refuses_vafs_own_folder(lab, program):
    """The file tools never write there; the writers that only open through `open_for_write` have
    the same answer, by the folder's name and by a folder that leads there.

    MUTATION: drop in_vaf_code from path_jail._protected, or from _protected_below - red."""
    into = _link(lab.work / "into", program / "web")
    for target in (program / "web" / "out" / "index.html", program / "new.txt",
                   into / "out" / "new.html"):
        with pytest.raises(WriteRefused, match="VAF's own code"):
            open_for_write(target, "wb")
    assert (program / "web" / "out" / "index.html").read_text(encoding="utf-8") == "before"
    assert not (program / "new.txt").exists() and not (program / "web" / "out" / "new.html").exists()
    out = MoveFileTool().run(src=str(program.parent), dst=str(lab.tmp / "elsewhere"))
    assert "holds VAF's own code" in out and program.exists()
    with open_for_write(lab.work / "fine.txt", "wb") as f:
        f.write(b"x")


def test_the_checkout_these_tests_run_from_is_vafs_own():
    """The name is_vaf_checkout looks for is the one VAF's web sources carry."""
    assert workspace_guard.is_vaf_checkout(Path(__file__).resolve().parents[1])


def test_an_audit_of_vaf_itself_keeps_its_memory(lab, program):
    """Whoever works on VAF audits the checkout they run, a linked worktree included: what an
    audit remembers lies in the git folder. Nothing else in the git folder is writable, whatever
    it is called.

    MUTATION: drop the exception in in_vaf_code - red. Except the whole git folder, or every path
    that ends in vaf-audit or a file in it - red."""
    for folder in (program / ".git" / "vaf-audit", program / ".git" / "worktrees" / "w" / "vaf-audit"):
        folder.mkdir(parents=True)
        with open_for_write(folder / "last.json.tmp", "w", encoding="utf-8") as f:
            f.write("{}")
        with pytest.raises(WriteRefused, match="VAF's own code"):
            open_for_write(folder.parent / "config", "wb")
    for other in ("refs/heads/vaf-audit", "refs/tags/vaf-audit", "worktrees/vaf-audit/gitdir",
                  "worktrees/vaf-audit/HEAD", "worktrees/vaf-audit/config.worktree",
                  "modules/vaf-audit/config", "hooks/vaf-audit", "vaf-audit/deeper/x",
                  "worktrees/w/vaf-audit/deeper/x", "worktrees/w/refs/vaf-audit"):
        target = program / ".git" / other
        target.parent.mkdir(parents=True, exist_ok=True)
        with pytest.raises(WriteRefused, match="VAF's own code"):
            open_for_write(target, "wb")
        assert not target.exists(), other


@pytest.mark.parametrize("web_sources", [None, '{"name": "their-app"}'])
def test_a_pip_install_protects_the_package_and_not_the_folder_it_lies_in(lab, program, web_sources):
    """`pip install --target` puts the package beside an application's own files, a
    requirements.txt and a web/package.json of its own among them.
    MUTATION: protect the whole folder in in_vaf_code - red. Ask only whether web/package.json is
    there in is_vaf_checkout - red at the application's own."""
    package = program / "web" / "package.json"
    package.unlink()
    if web_sources:
        package.write_text(web_sources, encoding="utf-8")
    with pytest.raises(WriteRefused, match="VAF's own code"):
        open_for_write(program / "vaf" / "web_ui.html", "wb")
    with open_for_write(program / "notes.txt", "wb") as f:
        f.write(b"mine")


def _unreadable(monkeypatch, path, error=PermissionError):
    """Reading this one file fails. By hand, because the superuser and Windows read past a mode."""
    real = Path.read_bytes

    def read(self):
        if self == path.resolve():
            raise error(13, "no", str(self))
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", read)


def test_web_sources_that_cannot_be_read_count_as_vafs(lab, program, monkeypatch):
    """MUTATION: answer no for every OSError in is_vaf_checkout - red."""
    _unreadable(monkeypatch, program / "web" / "package.json")
    assert workspace_guard.is_vaf_checkout(program.resolve())
    with pytest.raises(WriteRefused, match="VAF's own code"):
        open_for_write(program / "notes.txt", "wb")


def test_web_sources_that_are_not_there_do_not(program):
    """MUTATION: answer yes for a missing file, or for one below something that is no folder - red."""
    (program / "web" / "package.json").unlink()
    assert not workspace_guard.is_vaf_checkout(program)
    for part in sorted((program / "web").rglob("*"), reverse=True):
        part.unlink() if part.is_file() else part.rmdir()
    (program / "web").rmdir()
    (program / "web").write_text("no folder", encoding="utf-8")
    assert not workspace_guard.is_vaf_checkout(program)


def test_a_folder_vaf_does_not_run_from_stays_the_persons(lab, program, monkeypatch):
    """Also a copy of VAF's sources whose web/package.json cannot be read: the question is only
    asked of the folder VAF runs from. MUTATION: ask is_vaf_checkout about the written path - red."""
    copy = lab.work / "copy"
    for part in ("vaf/version.py", "requirements.txt", "web/package.json"):
        (copy / part).parent.mkdir(parents=True, exist_ok=True)
        (copy / part).write_text("x", encoding="utf-8")
    _unreadable(monkeypatch, copy / "web" / "package.json")
    assert workspace_guard.is_vaf_checkout(copy.resolve())
    assert not workspace_guard.in_vaf_code(copy / "mine.txt")
    with open_for_write(copy / "mine.txt", "wb") as f:
        f.write(b"x")


def test_a_persons_undo_in_their_own_project_still_writes_there(lab):
    """`undo` in a terminal puts a person's own files back into their own project. MUTATION: ask
    is_vaf_state and holds_vaf_state in JudgedRoot - red."""
    judged = path_jail.JudgedRoot(os.path.realpath(lab.site))
    with judged.open_for_write(lab.app, "w", expect_folder=os.path.realpath(lab.ui),
                               encoding="utf-8") as f:
        f.write("restored\n")
    assert lab.app.read_text(encoding="utf-8") == "restored\n"


# -- which values protect a folder -------------------------------------------------------------

def test_a_value_that_names_more_than_an_interface_protects_nothing(lab):
    """Only a hand-edited configuration holds one of these, and none is ever served. Protecting
    the root or the home folder would refuse every write on the machine.

    MUTATION: drop the comparison with the held folders in _web_ui_folder - red."""
    from vaf.harness.ui_bundle import custom_dir_refusal
    make_bundle(lab.home)                    # an index.html does not make it one
    checkout = Path(vaf.__file__).resolve().parents[1]
    for value in ("", "   ", None, 7, "site/dist", "~/x", os.path.abspath(os.sep), str(lab.home),
                  str(lab.home) + os.sep, str(lab.tmp), str(lab.home / "Documents"),
                  str(checkout), "/a\0b"):
        _set(value)
        assert custom_dir_refusal(value) is not None, value
        for path in (lab.app, lab.work / "a.txt", lab.home / "Documents" / "a.txt"):
            assert data_stores.in_web_ui(path) is False, (value, path)
            assert is_safe_path(str(path))[0] is True, (value, path)
        assert project_dir_refusal(str(lab.work), user_scope_id=None) is None, value


def test_every_folder_the_server_serves_is_protected(lab, monkeypatch):
    """What `custom_dir_refusal` accepts is protected, whatever it is called: the two lists of
    folders that are too much agree. The first name differs from the home folder's in case only,
    which is another folder on Linux.

    MUTATION: compare the held folders case-folded in _web_ui_folder - red on Linux."""
    from vaf.harness import ui_bundle
    monkeypatch.setattr(ui_bundle, "_memo", {})
    names = [lab.tmp / "Work Area" / "ui", lab.home / "sites" / "ui"]
    if not (lab.tmp / "HOME").exists():      # a file system that tells the two apart
        names.append(lab.tmp / "HOME")
    for folder in names:
        make_bundle(folder)
        _set(str(folder))
        assert ui_bundle.custom_dir_refusal(str(folder)) is None, folder
        assert ui_bundle.current_bundle(quiet=True).root == folder.resolve()
        assert data_stores.in_web_ui(folder / "app.js"), folder


_FUZZ_DRAWS = 300


def _spelled_values(lab, seed, draws):
    """Hand-edited values around the home folder, the folders above it and a real interface:
    another case, trailing dots and spaces, a stream suffix, dots as a name, doubled and
    trailing separators, `..`."""
    rng = random.Random(seed)
    home, sep = str(lab.home), os.sep
    bases = [home, str(lab.home.parent), str(lab.home / "Documents"),
             str(lab.home / "Documents" / "VAF_Projects"), str(lab.home / ".vaf"), str(lab.ui)]
    twists = [str.upper, str.title, lambda v: v + ".", lambda v: v + " ", lambda v: v + ":x",
              lambda v: v + "::$DATA", lambda v: v + sep, lambda v: v + sep + "...",
              lambda v: v + sep + ".", lambda v: v + sep + "x" + sep + "..",
              lambda v: v.replace(sep, sep * 2), lambda v: v[:-1] + v[-1].swapcase()]
    for _ in range(draws):
        value = rng.choice(bases)
        for _ in range(rng.randrange(3)):
            value = rng.choice(twists)(value)
        yield value


def test_what_is_protected_agrees_with_what_the_server_serves(lab):
    """The server's own refusal is the oracle: whatever it serves is protected, and no value it
    refuses locks an ordinary write in the home folder or the working folder.

    MUTATION: compare every value folded in _web_ui_folder - red (the home folder in capitals).
    Protect nothing for a value that is a large folder only when folded - red on Linux at the
    folder of test_every_folder_the_server_serves_is_protected."""
    from vaf.harness.ui_bundle import custom_dir_refusal
    ordinary = [lab.home / "Documents" / "a.txt", lab.home / "notes" / "b.md", lab.work / "c.txt"]
    seen = {"served": 0, "refused": 0}
    for value in _spelled_values(lab, 852, _FUZZ_DRAWS):
        _set(value)
        if custom_dir_refusal(value) is None:
            seen["served"] += 1
            assert data_stores.in_web_ui(os.path.join(value.strip(), "app.js")), value
            assert data_stores.in_web_ui(lab.app), value
        else:
            seen["refused"] += 1
        for path in ordinary:
            assert not data_stores.in_web_ui(path), (value, path)
    assert seen["served"] > 10 and seen["refused"] > 100, seen


def test_the_folder_stays_protected_while_it_is_rebuilt(lab):
    """Without an index.html it is not served, and it is served again as soon as there is one.
    MUTATION: protect only what custom_dir_refusal accepts - red."""
    (lab.ui / "index.html").unlink()
    assert is_safe_path(str(lab.ui / "index.html")) == (False, WEB_UI_WRITE_REFUSAL)


def test_the_folder_that_is_set_can_be_set_again(lab):
    """The server's own check asks for VAF's state alone: the folder it serves is protected and
    must not be refused for that. MUTATION: ask is_vaf_state in custom_dir_refusal - red."""
    from typer.testing import CliRunner

    from vaf.cli.cmd import server
    again = CliRunner().invoke(server.app, ["ui", "set", str(lab.ui)])
    assert again.exit_code == 0, again.output
    said = " ".join(again.output.split())
    assert "file tools do not write into it" in said and "`vaf server ui reset` before" in said
    assert Config.get("web_ui_dir") == str(lab.ui.resolve())


def test_an_error_while_asking_refuses(lab, monkeypatch):
    """Fail-closed like its neighbours. MUTATION: answer False on an error in in_web_ui - red."""
    def broken(cls, key, default=None):
        raise RuntimeError("unreadable")

    monkeypatch.setattr(Config, "get", classmethod(broken))
    assert data_stores.in_web_ui(lab.work) is True
    assert vaf.is_vaf_state(lab.work) is True
    assert workspace_guard.web_ui_refusal(lab.work) == WEB_UI_PROJECT_DIR


# -- what a person does ------------------------------------------------------------------------

def test_an_admins_own_save_in_the_browser_is_not_held_to_it(lab):
    """The save routes write where the admin's file roots allow, VAF's own folder included when it
    lies in one of them: a signed-in person's save, not a lane a model drives. The same
    answer for this folder. A member is held to their own jail and has no way there."""
    from fastapi import HTTPException

    from vaf.harness import web_server
    ui = make_bundle(lab.home / "Documents" / "my-ui")
    _set(str(ui))

    def ask(**user):
        request = SimpleNamespace(state=SimpleNamespace(user=user), headers={}, cookies={},
                                  client=SimpleNamespace(host="127.0.0.1"))
        return web_server._allowed_file_path(str(ui / "app.js"), request, mode="write",
                                             must_exist=False)

    assert ask(role="admin", user_scope_id="11111111-1111-4111-8111-111111111111",
               username="alice") == (ui / "app.js").resolve()
    from vaf.core.file_revision import revision_of
    target = (ui / "app.js").resolve()
    target.write_text("before", encoding="utf-8")
    saved = web_server._save_editor_file(target, b"after", revision_of(target), None, office=False)
    assert saved["status"] == "ok" and target.read_text(encoding="utf-8") == "after"
    with pytest.raises(HTTPException) as refused:
        ask(role="user", user_scope_id="22222222-2222-4222-8222-222222222222", username="bob")
    assert refused.value.status_code == 403
