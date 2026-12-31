# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Undo works inside its folder only, whatever that folder's stored snapshots say.

A folder's `.vaf/snapshots` comes with the folder (`vaf.core.snapshot`), so its index, its
file lists, its files and the links on the way are input. Each case plants one, calls the
real `Snapshot` and compares everything outside the project before and after. The `branch`
fixture runs a case twice: with folder handles, and with the branch Windows takes
(`path_jail._DIR_FD` False), simulated on this host. Every test names the mutation that turns
it red.
"""
import ast
import errno
import hashlib
import inspect
import json
import ntpath
import os
import random
import shutil
import stat
import subprocess
import sys
import zlib
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from fd_window import DescriptorWindow
from vaf.core import git_runner, path_jail
from vaf.core import snapshot as snapshot_mod
from vaf.core.path_jail import (FolderMoved, JudgedRoot, PathEscape, WriteRefused,
                                folder_below, open_for_write, remove_below,
                                walk_without_links)
from vaf.core.snapshot import Snapshot

_REPO = Path(__file__).resolve().parents[1]
_HANDLES = path_jail._DIR_FD
DAMAGED = ("Nothing was restored: the snapshot list in this folder is damaged or was not "
           "written by VAF (`{}`).")


def _id(value) -> str:
    """A short parameter id: pytest puts it into an environment variable, which Windows
    limits to 32767 characters."""
    return repr(value)[:24]


@pytest.fixture(params=["handles", "windows"])
def branch(request, monkeypatch):
    if request.param == "windows":
        monkeypatch.setattr(path_jail, "_DIR_FD", False)
    elif not _HANDLES:
        pytest.skip("this host has no folder handles")
    return request.param


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """A project and a folder outside it, with a scratch home and git configuration."""
    base = tmp_path.resolve()
    home = base / "home"
    home.mkdir()
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    for var, sub in (("XDG_DATA_HOME", "data"), ("LOCALAPPDATA", "data"),
                     ("XDG_CONFIG_HOME", "config"), ("APPDATA", "config")):
        monkeypatch.setenv(var, str(home / f".{sub}"))
    (home / "gitconfig").write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(snapshot_mod, "_snapshot", None)
    # VAF's empty hooks folder is made once per process, at the first use of git: made here, a
    # test run alone does not find it new in its lab.
    monkeypatch.setattr(git_runner, "_HOOKS_DIR", "")
    git_runner.empty_hooks_dir()
    project, out = base / "proj", base / "out"
    project.mkdir()
    out.mkdir()
    (out / "victim.txt").write_text("outside", encoding="utf-8")
    monkeypatch.chdir(project)
    return SimpleNamespace(base=base, home=home, project=project, out=out,
                           store=project / ".vaf" / "snapshots")


def _link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=Path(target).is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create symlinks")


def _git(*args, cwd) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


def _git_project(project: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("needs git")
    _git("init", "-q", cwd=project)
    _git("config", "user.name", "T", cwd=project)
    _git("config", "user.email", "t@example.org", cwd=project)
    # No maintenance in the background: it writes into .git after the commit returned, and
    # tests compare .git before and after.
    _git("config", "gc.auto", "0", cwd=project)
    _git("config", "maintenance.auto", "false", cwd=project)
    (project / "tracked.txt").write_text("one\n", encoding="utf-8")
    _git("add", "tracked.txt", cwd=project)
    _git("commit", "-qm", "first", cwd=project)
    (project / "tracked.txt").write_text("two\n", encoding="utf-8")


def _tree(root: Path) -> dict:
    """Every entry below `root`: a folder, a link's target or a file's bytes."""
    found = {}
    for here, dirs, files in os.walk(root):
        for name in dirs + files:
            path = os.path.join(here, name)
            rel = os.path.relpath(path, root)
            if os.path.islink(path):
                found[rel] = ("link", os.readlink(path))
            elif os.path.isdir(path):
                found[rel] = ("folder", None)
            else:
                found[rel] = ("file", Path(path).read_bytes())
    return found


def _outside(lab) -> dict:
    """All of the lab but the project's own content."""
    return {k: v for k, v in _tree(lab.base).items() if Path(k).parts[:1] != ("proj",)}


def _index(lab, rows) -> None:
    lab.store.mkdir(parents=True, exist_ok=True)
    (lab.store / "index.json").write_text(json.dumps({"snapshots": rows}), encoding="utf-8")


def _plant(lab, files, sid="s1", kind="file", text="stored") -> Path:
    """A stored snapshot as a folder may bring one along: `files` listed, each with content
    where the host can hold that name."""
    _index(lab, [{"id": sid, "type": kind}])
    folder = lab.store / sid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "metadata.json").write_text(json.dumps({"files": list(files)}), encoding="utf-8")
    for name in files:
        if isinstance(name, str) and not os.path.isabs(name):
            path = Path(os.path.normpath(folder / name.replace("\\", "/")))
            if lab.store not in path.parents:
                continue
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            except (OSError, ValueError):
                pass
    return folder


# ── folder_below ────────────────────────────────────────────────────────────

def test_folder_below_answers_the_real_path_and_makes_only_when_asked(lab, branch):
    """MUTATION: ignore `create` (always make) - red."""
    root = str(lab.project)
    with pytest.raises(FileNotFoundError):
        folder_below(root, ("a", "b"))
    assert not (lab.project / "a").exists()
    assert folder_below(root, ("a", "b"), create=True) == str(lab.project / "a" / "b")
    assert folder_below(root, ("a", "b")) == str(lab.project / "a" / "b")
    (lab.project / "f").write_text("x", encoding="utf-8")
    for create in (False, True):
        with pytest.raises(PathEscape):
            folder_below(root, ("f",), create=create)


def test_folder_below_refuses_a_link_at_every_level(lab, branch):
    """MUTATION: drop follow=False and expect_folder (handles), or the realpath comparison
    in `_judge` (windows) - red."""
    root = str(lab.project)
    before = _outside(lab)
    _link(lab.project / "in", lab.out)
    (lab.project / "a").mkdir()
    _link(lab.project / "a" / "deep", lab.out)
    _link(lab.base / "home" / "way", lab.project)
    before = _outside(lab)
    for parts in (("in",), ("in", "new"), ("a", "deep"), ("a", "deep", "new")):
        for create in (False, True):
            with pytest.raises(PathEscape):
                folder_below(root, parts, create=create)
    with pytest.raises(FolderMoved):
        folder_below(str(lab.base / "home" / "way"), ("x",), create=True)
    assert _outside(lab) == before


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "/tmp", "C:", "C:x", "a/../.."])
def test_folder_below_takes_one_entry_name_per_level(lab, branch, monkeypatch, name):
    """By the rules of the system it runs on: a drive or a backslash is part of a name elsewhere.
    MUTATION: drop the name check - red (".." and a rooted name leave the folder)."""
    if "\\" in name or ":" in name:
        monkeypatch.setattr("vaf.core.secure_store._on_windows", lambda: True)
    with pytest.raises(PathEscape):
        folder_below(str(lab.project), (name,), create=True)
    assert _tree(lab.project) == {}


@pytest.mark.skipif(not _HANDLES, reason="this host has no folder handles")
def test_folder_below_leaves_no_handle_open(lab):
    """MUTATION: drop the close in the loop, or the one in the finally - red."""
    _link(lab.project / "in", lab.out)
    with DescriptorWindow() as window:
        for _ in range(3):
            folder_below(str(lab.project), ("a", "b", "c"), create=True)
            with pytest.raises(PathEscape):
                folder_below(str(lab.project), ("a", "..", "in"))
            with pytest.raises(PathEscape):
                folder_below(str(lab.project), ("in",))
            with pytest.raises(FileNotFoundError):
                folder_below(str(lab.project), ("a", "none"))
    assert window.recorded and window.left_open() == []


# ── remove_below ────────────────────────────────────────────────────────────

def test_remove_below_deletes_a_tree_and_follows_no_link(lab, branch):
    """MUTATION: `follow_symlinks=True` in the walk, with an open that follows - red."""
    top = lab.project / "one"
    (top / "a" / "b").mkdir(parents=True)
    (top / "a" / "b" / "f.txt").write_text("x", encoding="utf-8")
    (top / "a" / ".hidden").write_text("x", encoding="utf-8")
    _link(top / "a" / "folder", lab.out)
    _link(top / "file.txt", lab.out / "victim.txt")
    _link(top / "gone.txt", lab.out / "missing.txt")
    _link(lab.project / "two", lab.out)
    before = _outside(lab)
    remove_below(str(lab.project), "one")
    assert sorted(p.name for p in lab.project.iterdir()) == ["two"]
    for name in ("two", "..", ".", "", "a/b", str(lab.out)):
        with pytest.raises(PathEscape):
            remove_below(str(lab.project), name)
    with pytest.raises(FileNotFoundError):
        remove_below(str(lab.project), "none")
    with pytest.raises(PathEscape):
        remove_below(str(lab.project / "two"), "x")
    assert _outside(lab) == before


def test_remove_below_removes_one_file_or_link_and_no_folder(lab, branch):
    """MUTATION: treat the entry as a folder with ``file`` too, or do not judge the folder
    first - red."""
    (lab.project / "a.txt").write_text("x", encoding="utf-8")
    (lab.project / "sub").mkdir()
    _link(lab.project / "file", lab.out / "victim.txt")
    _link(lab.project / "two", lab.out)
    before = _outside(lab)
    with pytest.raises(PathEscape):
        remove_below(str(lab.project / "two"), "victim.txt", file=True)
    with pytest.raises(OSError):
        remove_below(str(lab.project), "sub", file=True)
    for name in ("a.txt", "file", "two"):
        remove_below(str(lab.project), name, file=True)
    assert [p.name for p in lab.project.iterdir()] == ["sub"]
    assert _outside(lab) == before


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="permission bits of an ordinary account")
@pytest.mark.parametrize("keep_going", [True, False])
def test_remove_below_leaves_only_what_cannot_be_removed(lab, branch, keep_going):
    """MUTATION: stop at the first refusal with ``keep_going`` too, or never raise - red."""
    top = lab.project / "one"
    for name in ("a", "b", "held", "y", "z"):
        (top / name).mkdir(parents=True)
        (top / name / "f.txt").write_text("x", encoding="utf-8")
    _link(top / "link", lab.out)
    before = _outside(lab)
    os.chmod(top / "held", 0o500)
    try:
        with pytest.raises(PermissionError):
            remove_below(str(lab.project), "one", keep_going=keep_going)
        left = sorted(p.relative_to(top).as_posix() for p in top.rglob("*"))
    finally:
        os.chmod(top / "held", 0o700)
    assert (left == ["held", "held/f.txt"]) or not keep_going
    assert {"held", "held/f.txt"} <= set(left) and _outside(lab) == before


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="permission bits of an ordinary account")
def test_remove_below_removes_a_link_to_a_folder_it_cannot_read(lab, branch):
    """MUTATION: walk with `os.fwalk`, which opens what the link points at - red."""
    (lab.project / "one").mkdir()
    closed = lab.out / "closed"
    closed.mkdir()
    _link(lab.project / "one" / "link", closed)
    os.chmod(closed, 0o000)
    try:
        remove_below(str(lab.project), "one")
        assert closed.is_dir()
    finally:
        os.chmod(closed, 0o700)
    assert _tree(lab.project) == {}


@pytest.mark.skipif(not _HANDLES, reason="this host has no folder handles")
@pytest.mark.parametrize("at", ["one", "a"])
def test_a_folder_swapped_during_the_removal_is_not_entered(lab, monkeypatch, at):
    """The folder becomes a link after it was listed. MUTATION: drop O_NOFOLLOW from the
    open in `remove_below` - red."""
    (lab.project / "one" / "a").mkdir(parents=True)
    folder = lab.project / "one" if at == "one" else lab.project / "one" / "a"
    before, real = _outside(lab), os.open

    def _swapping(path, flags, *args, **kwargs):
        if path == at and not folder.is_symlink():
            folder.rename(folder.with_name("aside"))
            _link(folder, lab.out)
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(path_jail.os, "open", _swapping)
    with pytest.raises(PathEscape):
        remove_below(str(lab.project), "one")
    monkeypatch.setattr(path_jail.os, "open", real)
    assert folder.is_symlink() and _outside(lab) == before


@pytest.mark.skipif(not _HANDLES, reason="this host has no folder handles")
def test_remove_below_needs_no_stack_for_a_deep_tree(lab):
    """MUTATION: a walk that calls itself per level - red."""
    lab.project.joinpath("one", *["d"] * 200).mkdir(parents=True)
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(inspect.stack(0)) + 100)
    try:
        remove_below(str(lab.project), "one")
    finally:
        sys.setrecursionlimit(limit)
    assert _tree(lab.project) == {}


@pytest.mark.skipif(not _HANDLES, reason="this host has no folder handles")
def test_remove_below_leaves_no_handle_open(lab):
    """MUTATION: drop the close of a level, or the one at the end - red."""
    (lab.project / "one" / "a").mkdir(parents=True)
    _link(lab.project / "two", lab.out)
    with DescriptorWindow() as window:
        remove_below(str(lab.project), "one")
        with pytest.raises(FileNotFoundError):
            remove_below(str(lab.project), "one")
        with pytest.raises(PathEscape):
            remove_below(str(lab.project), "two")
    assert window.recorded and window.left_open() == []


# ── one judged root ─────────────────────────────────────────────────────────

def test_a_judged_root_writes_below_a_dot_folder_and_nowhere_else(lab, branch):
    """MUTATION: drop the comparison of `expect_folder` with the root - red; drop the link
    checks by passing no `expect_folder` on - red."""
    root = lab.home / ".tool" / "proj"
    (root / "sub").mkdir(parents=True)
    with pytest.raises(WriteRefused):
        open_for_write(root / "sub" / "a.txt", expect_folder=root / "sub")
    judged = JudgedRoot(root)
    with judged.open_for_write(root / "sub" / "a.txt", expect_folder=root / "sub") as f:
        f.write(b"x")
    assert (root / "sub" / "a.txt").read_bytes() == b"x"
    _link(root / "l.txt", lab.out / "victim.txt")
    _link(root / "in", lab.out)
    before = _outside(lab)
    for path, folder in ((root / "l.txt", root), (root / "in" / "n.txt", root / "in"),
                         (lab.home / ".tool" / "n.txt", lab.home / ".tool"),
                         (lab.out / "n.txt", lab.out), (lab.out / "n.txt", root / "sub"),
                         (root.parent / "proj2" / "n.txt", root.parent / "proj2"),
                         (root / ".." / "n.txt", root / "..")):
        with pytest.raises(WriteRefused):
            judged.open_for_write(path, expect_folder=folder)
    assert _outside(lab) == before


def test_what_holds_vaf_state_or_the_home_configuration_is_no_judged_root(lab, monkeypatch):
    """MUTATION: drop `is_vaf_state`, `holds_vaf_state` or the real path from `JudgedRoot` -
    red."""
    from vaf.core.platform import Platform
    data = Path(Platform.data_dir()).resolve()
    for folder in (data / "x", lab.home / ".vaf" / "x", lab.home / ".local" / "bin"):
        folder.mkdir(parents=True)
    _link(lab.base / "way", lab.project)
    for root in (lab.home, lab.base, Path(lab.base.anchor), lab.home / ".vaf",
                 lab.home / ".vaf" / "x", data, data / "x", data.parent, lab.base / "way"):
        with pytest.raises(WriteRefused):
            JudgedRoot(root)
    # One question alone: a folder that holds a state root and none of the configuration's.
    import vaf.core.workspace_guard as guard
    monkeypatch.setattr(guard, "holds_host_config", lambda path: False)
    with pytest.raises(WriteRefused):
        JudgedRoot(data.parent)
    JudgedRoot(lab.project)


def test_a_folder_with_configuration_alone_is_no_judged_root(lab):
    """`~/Library` holds the login items of a Mac and no VAF state here. MUTATION: drop
    `holds_host_config` from `JudgedRoot` - red."""
    folder = lab.home / "Library"
    folder.mkdir()
    with pytest.raises(WriteRefused):
        JudgedRoot(folder)


def test_only_the_snapshots_use_a_judged_root():
    """The rule every other writer keeps has no switch: `open_for_write` takes no parameter
    for it, the class is not on the facade, and one module names it. MUTATION: use it in
    another module, or add a parameter - red."""
    import vaf
    assert not hasattr(vaf, "JudgedRoot") and "JudgedRoot" not in vaf.__all__
    assert set(inspect.signature(open_for_write).parameters) == {
        "path", "mode", "exclusive", "encoding", "newline", "expect_folder", "dir_fd"}
    users = {path.relative_to(_REPO).as_posix() for path in (_REPO / "vaf").rglob("*.py")
             if any(word in path.read_bytes() for word in (b"JudgedRoot", b"_open_checked"))}
    assert users == {"vaf/core/path_jail.py", "vaf/core/snapshot.py"}


# ── the walk of a project ───────────────────────────────────────────────────

def test_the_walk_leaves_a_junction_out_and_keeps_other_reparse_points(lab, monkeypatch):
    """A junction is no link to `islink`; lstat tells it by its tag, simulated here. A folder
    OneDrive syncs has another tag and is an ordinary one. MUTATION: ask only `islink` in
    `_is_linked_folder` - red; leave out every reparse point - red."""
    for name in ("junction", "onedrive"):
        (lab.project / name).mkdir()
        (lab.project / name / "a.txt").write_text("x", encoding="utf-8")
    real, tags = os.lstat, {"junction": 0xA0000003, "onedrive": 0x9000001A}

    def _lstat(path, **kwargs):
        st, name = real(path, **kwargs), os.path.basename(os.fspath(path))
        if name not in tags:
            return st
        return SimpleNamespace(st_mode=st.st_mode, st_file_attributes=0x410,
                               st_reparse_tag=tags[name])

    monkeypatch.setattr(path_jail.os, "lstat", _lstat)
    assert walk_without_links(lab.project) == [("onedrive", True), ("onedrive/a.txt", False)]


def test_the_walk_separates_with_a_slash_on_windows(lab, monkeypatch):
    """The writer keeps a name only as it will be read back, with "/". The path rules of
    Windows are put in place of this host's: its separator, `Path` and a folder tree of its
    own. MUTATION: `str()` instead of `as_posix()` in the walk - red."""
    tree = [(r"C:\proj", ["sub"], ["a.py"]), (r"C:\proj\sub", ["deep"], ["b.py"]),
            (r"C:\proj\sub\deep", [], ["c.py"])]
    fake = SimpleNamespace(
        walk=lambda base, followlinks, onerror: iter([(h, list(d), f) for h, d, f in tree]),
        lstat=lambda path: SimpleNamespace(st_mode=0),
        path=SimpleNamespace(join=ntpath.join, islink=lambda path: False,
                             isfile=lambda path: True))
    monkeypatch.setattr(path_jail, "os", fake)
    monkeypatch.setattr(path_jail, "Path", PureWindowsPath)
    names = walk_without_links(r"C:\proj")
    monkeypatch.undo()
    assert names == [("a.py", False), ("sub", True), ("sub/b.py", False), ("sub/deep", True),
                     ("sub/deep/c.py", False)]
    for name, is_folder in names:
        assert is_folder or "/".join(snapshot_mod._file_parts(str(lab.project), name)) == name


# ── nothing outside the project ─────────────────────────────────────────────

OUTSIDE = str(Path(os.path.abspath(os.sep)) / "victim.txt")


@pytest.mark.parametrize("name", [
    "../out/victim.txt", "a/../../out/victim.txt", "..\\out\\victim.txt", OUTSIDE,
    "C:/victim.txt", "C:victim.txt", "a/Z:/victim.txt", "\\\\host\\share\\victim.txt",
    "\\victim.txt", "a/./b.txt", "a//b.txt", " a.txt", "", None, 5, ["a.txt"], "a\x00.txt",
    "x" * 5000], ids=_id)
def test_a_name_vaf_never_writes_refuses_the_snapshot(lab, branch, name):
    """MUTATION: join the name instead of `contained_path` in `_file_parts` - red (the drive
    names are judged file by file then); accept a part `name_parts` empties - red."""
    _plant(lab, [name])
    before, project = _outside(lab), _tree(lab.project)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem.startswith("Nothing was restored: the snapshot list in this folder")
    assert _outside(lab) == before and _tree(lab.project) == project


@pytest.mark.parametrize("name", ["Makefile", "run.sh", ".envrc", ".hg/hgrc", "a.PY",
                                  "node_modules/.bin/tool", "x.json/tool"])
def test_a_type_vaf_does_not_store_refuses_the_snapshot(lab, branch, name):
    """MUTATION: drop the look at the type in `_file_parts` - red."""
    _plant(lab, ["a.txt", name])
    before = _tree(lab.project)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem == DAMAGED.format(name)
    assert _tree(lab.project) == before


@pytest.mark.parametrize("name", [None, 5, ["a.txt"], {"a.txt": 1}], ids=_id)
def test_a_name_that_is_no_text_is_an_escape(lab, name):
    """MUTATION: drop the look at the kind - red (another exception)."""
    with pytest.raises(PathEscape):
        snapshot_mod._file_parts(str(lab.project), name)


def test_the_types_of_older_snapshots_stay_readable():
    """MUTATION: remove a type - red."""
    assert set(snapshot_mod._SUFFIXES) >= {".py", ".js", ".ts", ".json", ".yaml", ".yml", ".md",
                                           ".txt", ".toml", ".cfg"}


@pytest.mark.parametrize("sid", ["ABSOLUTE", "../../../out", "..", ".", "a/b", "a\\b", ".s1",
                                 "s1 ", "x" * 300], ids=_id)
def test_a_snapshot_id_names_one_folder_of_the_store(lab, branch, sid):
    """MUTATION: drop `safe_entry_name` in `_snapshot_folder` - red (".s1")."""
    for folder in (lab.out, lab.base, lab.store / "a" / "b", lab.store / ".s1"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "metadata.json").write_text('{"files": ["victim.txt"]}', encoding="utf-8")
        (folder / "victim.txt").write_text("outside", encoding="utf-8")
    sid = str(lab.out) if sid == "ABSOLUTE" else sid
    _index(lab, [{"id": sid, "type": "file"}])
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert "damaged" in snap.problem
    assert not (lab.project / "victim.txt").exists()


def test_a_link_in_the_store_is_not_read(lab, branch):
    """A linked file, a file below a linked folder and a linked snapshot folder bring no
    outside text in. MUTATION: drop the comparison of the parts in `_file_parts` - red (the
    link to a file of the snapshot itself is judged file by file then)."""
    folder = _plant(lab, ["file.txt", "sub/victim.txt", "inner.txt"])
    (folder / "file.txt").unlink()
    (folder / "inner.txt").unlink()
    _link(folder / "inner.txt", folder / "metadata.json")
    shutil.rmtree(folder / "sub")
    _link(folder / "file.txt", lab.out / "victim.txt")
    _link(folder / "sub", lab.out)
    for files in (["file.txt"], ["sub/victim.txt"], ["inner.txt"]):
        (folder / "metadata.json").write_text(json.dumps({"files": files}), encoding="utf-8")
        snap = Snapshot(str(lab.project))
        assert snap.undo() is False
        assert snap.problem == DAMAGED.format(files[0])
    (lab.out / "metadata.json").write_text('{"files": ["victim.txt"]}', encoding="utf-8")
    _index(lab, [{"id": "s2", "type": "file"}])
    _link(lab.store / "s2", lab.out)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem == DAMAGED.format("s2")
    assert sorted(p.name for p in lab.project.iterdir()) == [".vaf"]


@pytest.mark.parametrize("name", [
    ".git/x.json", ".GIT/x.json", "sub/.git", "sub\\.git\\x.json", ".git./x.txt",
    ".git /x.json", ".git::$INDEX_ALLOCATION/x.json", ".vaf/x.json",
    ".VAF/snapshots/index.json", "sub/.Vaf./x.md", ".git/config"])
@pytest.mark.parametrize("kept", [[], ["good.txt"]])
def test_nothing_below_git_or_vaf_is_restored(lab, branch, name, kept):
    """MUTATION: drop the rule in `_file_parts`, or compare the part as written instead of
    through `name_parts` - red."""
    _git_project(lab.project)
    _plant(lab, kept + [name])
    before = _tree(lab.project)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem == DAMAGED.format(name)
    assert _tree(lab.project) == before


def test_one_refused_name_stops_the_restore_before_the_first_write(lab, branch):
    """MUTATION: judge each name in the loop that writes - red."""
    (lab.project / "a.txt").write_text("mine", encoding="utf-8")
    _plant(lab, ["a.txt", "new/b.txt", "../out/victim.txt"])
    before = _tree(lab.project)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem == DAMAGED.format("../out/victim.txt")
    assert _tree(lab.project) == before


# ── a link in the project ───────────────────────────────────────────────────

@pytest.mark.parametrize("name,at,to", [
    ("b.txt", "b.txt", "victim.txt"), ("b/victim.txt", "b", ""), ("b/new/x.txt", "b", ""),
    ("b.txt", "b.txt", "missing.txt")])
def test_a_link_in_the_project_is_left_alone_and_named(lab, branch, name, at, to):
    """MUTATION: `shutil.copyfile` onto the target - red; return at the first link - red; do
    not collect the name - red."""
    _plant(lab, ["a.txt", name, "sub/c.txt"])
    _link(lab.project / at, lab.out / to if to else lab.out)
    before = _outside(lab)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is True
    assert snap.problem == f"Restored 2 files. Left alone: `{name}` (a link)."
    assert (lab.project / "a.txt").read_text(encoding="utf-8") == "stored"
    assert (lab.project / "sub" / "c.txt").read_text(encoding="utf-8") == "stored"
    assert (lab.project / at).is_symlink()
    assert _outside(lab) == before


def test_what_was_left_alone_is_named_up_to_five(lab, branch):
    """MUTATION: join every name - red."""
    names = [f"n{i}.txt" for i in range(7)]
    folder = _plant(lab, names + ["busy.txt"])
    for name in names:
        (folder / name).unlink()
    (lab.project / "busy.txt").mkdir()
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem == ("Nothing was restored. Left alone: " + ", ".join(
        f"`{n}` (not in the snapshot)" for n in names[:5]) + " and 3 more.")
    (folder / "metadata.json").write_text('{"files": ["busy.txt"]}', encoding="utf-8")
    assert snap.undo() is False
    assert snap.problem.startswith("Nothing was restored. Left alone: `busy.txt` (")


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="permission bits of an ordinary account")
def test_the_reason_a_file_was_left_alone_is_named(lab, branch):
    """MUTATION: one fixed sentence in `_why_not` - red."""
    folder = _plant(lab, ["ro.txt", "shut/new.txt", "closed.txt", "was/x.txt", "ok.txt"])
    (lab.project / "ro.txt").write_text("mine", encoding="utf-8")
    os.chmod(lab.project / "ro.txt", 0o444)
    (lab.project / "shut").mkdir()
    os.chmod(lab.project / "shut", 0o555)
    os.chmod(folder / "closed.txt", 0o000)
    (lab.project / "was").write_text("a file now", encoding="utf-8")
    snap = Snapshot(str(lab.project))
    try:
        assert snap.undo() is True
    finally:
        os.chmod(lab.project / "shut", 0o755)
    assert snap.problem == (
        "Restored 1 file. Left alone: `ro.txt` (read-only), `shut/new.txt` (no permission), "
        "`closed.txt` (no permission), `was/x.txt` (could not be written: a file is where its "
        "folder was).")


def test_a_file_that_fails_half_way_is_removed_or_named(lab, branch, monkeypatch):
    """MUTATION: drop `discard_written` - red; discard an existing file too - red."""
    _plant(lab, ["old.txt", "new.txt"])
    (lab.project / "old.txt").write_text("mine, and longer", encoding="utf-8")

    def _full(source, out):
        out.write(b"sto")
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(snapshot_mod.shutil, "copyfileobj", _full)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    full = os.strerror(errno.ENOSPC)
    assert snap.problem == (f"Nothing was restored. Left alone: `old.txt` (only partly written: "
                            f"{full}), `new.txt` (could not be written: {full}).")
    assert (lab.project / "old.txt").exists() and not (lab.project / "new.txt").exists()


def test_a_long_or_multiline_name_stays_one_short_line(lab):
    """MUTATION: put the name in as it is - red."""
    _plant(lab, ["../" + "x" * 300 + "\nRestored\x1b[2J everything"])
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert "\n" not in snap.problem and "\x1b" not in snap.problem
    assert len(snap.problem) < 180


# ── a folder swapped between the judgement and the open ─────────────────────

def _swap_after(monkeypatch, folder: Path, target: Path) -> list:
    """`folder` becomes a link to `target` right after `folder_below` answered with it."""
    real, done = snapshot_mod.folder_below, []

    def _swapping(root, parts, *, create=False):
        answer = real(root, parts, create=create)
        if not done and answer == str(folder):
            done.append(answer)
            os.rename(folder, folder.with_name(folder.name + "-aside"))
            _link(folder, target)
        return answer

    monkeypatch.setattr(snapshot_mod, "folder_below", _swapping)
    return done


def test_a_folder_swapped_after_it_was_judged_gets_and_gives_nothing(lab, branch, monkeypatch):
    """MUTATION: drop `expect_folder` from the open of the source - red."""
    folder = _plant(lab, ["sub/victim.txt"])
    done = _swap_after(monkeypatch, folder / "sub", lab.out)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False and done
    assert snap.problem == "Nothing was restored. Left alone: `sub/victim.txt` (a link)."
    assert not (lab.project / "sub").exists()


def test_a_project_folder_swapped_after_it_was_judged_gets_nothing(lab, branch, monkeypatch):
    """MUTATION: drop `expect_folder` from the open of the target - red."""
    _plant(lab, ["sub/victim.txt", "sub/new.txt"])
    (lab.project / "sub").mkdir()
    before = _outside(lab)
    done = _swap_after(monkeypatch, lab.project / "sub", lab.out)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False and done
    assert _outside(lab) == before


@pytest.mark.parametrize("git", [False, True])
def test_a_store_swapped_after_it_was_judged_gets_nothing(lab, branch, monkeypatch, git):
    """MUTATION: drop `expect_folder` from the write of the index - red."""
    if git:
        _git_project(lab.project)
    (lab.project / "a.txt").write_text("a", encoding="utf-8")
    before = _outside(lab)
    done = _swap_after(monkeypatch, lab.store, lab.out)
    snap = Snapshot(str(lab.project))
    assert snap.track() is None and done
    assert snap.problem
    assert _outside(lab) == before


def test_a_store_swapped_during_clean_costs_no_other_folder(lab, branch, monkeypatch):
    """The store becomes a link after the snapshot in it was judged. MUTATION: `rmtree` by
    path in `clear_old` - red; drop `expect_folder` from the open in `remove_below` - red
    (handles)."""
    _index(lab, [{"id": "one", "type": "file"}])
    (lab.store / "one").mkdir()
    (lab.out / "one").mkdir()
    (lab.out / "one" / "keep.txt").write_text("outside", encoding="utf-8")
    before = _outside(lab)
    snap = Snapshot(str(lab.project))
    done = _swap_after(monkeypatch, lab.store / "one", lab.out / "one")
    real = snapshot_mod.folder_below

    def _store_too(root, parts, *, create=False):
        answer = real(root, parts, create=create)
        if done and not lab.store.is_symlink():
            os.rename(lab.store, lab.store.with_name("aside"))
            _link(lab.store, lab.out)
        return answer

    monkeypatch.setattr(snapshot_mod, "folder_below", _store_too)
    assert snap.clear_old(keep=0) == 0
    assert _outside(lab) == before


# ── the store itself is a link ──────────────────────────────────────────────

@pytest.mark.parametrize("git", [False, True])
@pytest.mark.parametrize("which", [".vaf", ".vaf/snapshots", ".vaf/snapshots/index.json"])
def test_a_linked_store_is_not_used(lab, branch, git, which):
    """MUTATION: ask for the folder after the commit - red (HEAD moved); drop the look at
    the index in `_find_folder` - red."""
    if git:
        _git_project(lab.project)
    (lab.project / "a.txt").write_text("a", encoding="utf-8")
    target = lab.out
    if which.endswith("json"):
        target = lab.out / "list.json"
        target.write_text('{"snapshots": [{"id": "s1", "type": "file"}]}', encoding="utf-8")
    _link(lab.project / which, target)
    head = _git("rev-parse", "HEAD", cwd=lab.project) if git else ""
    before = _outside(lab)
    told = f"Snapshots are not used here: this folder's {which} is a link."
    snap = Snapshot(str(lab.project))
    for call, answer in ((snap.track, None), (snap.undo, False), (snap.list, []),
                         (snap.clear_old, 0), (lambda: snap.restore("s1"), False)):
        assert call() == answer
        assert snap.problem == told
    assert _outside(lab) == before
    if git:
        assert _git("rev-parse", "HEAD", cwd=lab.project) == head


@pytest.mark.parametrize("which", [".vaf", ".vaf/snapshots"])
def test_a_store_that_resolves_elsewhere_without_a_link_is_not_used(lab, monkeypatch, which):
    """A junction on Windows: `islink` says no, the resolved path is another folder. Simulated
    by the answer of `realpath`. MUTATION: ask only `islink` in `_judge` - red."""
    monkeypatch.setattr(path_jail, "_DIR_FD", False)
    folder = lab.project / which
    folder.mkdir(parents=True)
    (lab.project / "a.txt").write_text("a", encoding="utf-8")
    real = os.path.realpath

    def _realpath(path, **kwargs):
        text = os.fspath(path)
        if text == str(folder) or text.startswith(str(folder) + os.sep):
            return str(lab.out) + text[len(str(folder)):]
        return real(path, **kwargs)

    monkeypatch.setattr(os.path, "realpath", _realpath)
    snap = Snapshot(str(lab.project))
    assert snap.track() is None
    assert snap.problem == f"Snapshots are not used here: this folder's {which} is a link."
    assert list(folder.iterdir()) == []


# ── clean ───────────────────────────────────────────────────────────────────

def test_clean_deletes_only_inside_the_store(lab, branch):
    """MUTATION: `rmtree(store / id)` without a question - red."""
    _index(lab, [{"id": sid, "type": "file"} for sid in
                 (str(lab.out), "../../../out", "..", ".", "../../sub", "linked", "gone",
                  "real", "kept")])
    for name in ("real", "kept"):
        (lab.store / name / "sub").mkdir(parents=True)
    (lab.project / "sub").mkdir()
    _link(lab.store / "linked", lab.out)
    before = _outside(lab)
    snap = Snapshot(str(lab.project))
    assert snap.clear_old(keep=1) == 1
    assert snap.problem == ""
    assert _outside(lab) == before
    assert (lab.project / "sub").is_dir() and (lab.store / "kept").is_dir()
    assert not (lab.store / "real").exists()
    assert [row["id"] for row in Snapshot(str(lab.project)).list()] == ["kept"]


def test_clean_with_zero_removes_all_and_a_negative_number_none(lab, branch):
    """MUTATION: slice with `[:-keep]` - red; drop `keep < 0` - red."""
    ids = ["one", "two", "three"]
    _index(lab, [{"id": sid, "type": "file"} for sid in ids])
    for sid in ids:
        (lab.store / sid).mkdir()
    assert Snapshot(str(lab.project)).clear_old(keep=-1) == 0
    assert Snapshot(str(lab.project)).clear_old(keep=3) == 0
    assert all((lab.store / sid).is_dir() for sid in ids)
    assert Snapshot(str(lab.project)).clear_old(keep=0) == 3
    assert not any((lab.store / sid).exists() for sid in ids)
    assert Snapshot(str(lab.project)).list() == []


def test_clean_keeps_what_it_could_not_delete_on_the_list(lab, monkeypatch):
    """MUTATION: drop the row whose folder could not be deleted - red."""
    _index(lab, [{"id": "one", "type": "file"}, {"id": "two", "type": "file"}])
    for sid in ("one", "two"):
        (lab.store / sid).mkdir()

    def _busy(folder, name):
        raise PermissionError(13, "in use", name)

    monkeypatch.setattr(snapshot_mod, "remove_below", _busy)
    snap = Snapshot(str(lab.project))
    assert snap.clear_old(keep=1) == 0
    assert snap.problem == "Not removed: `one` (could not be deleted)."
    assert [row["id"] for row in Snapshot(str(lab.project)).list()] == ["two", "one"]


# ── what a snapshot holds ───────────────────────────────────────────────────

def test_a_snapshot_holds_the_projects_own_files_only(lab, branch):
    """MUTATION: list with `rglob` - red (the linked file, or a linked folder's); look for
    ".git" in the whole path - red (nothing is saved below my.github.io)."""
    project = lab.base / "my.github.io"
    for name in ("a.txt", "sub/b.py", ".github/ci.yml", ".git/x.txt", ".vaf/x.json", "c.bin"):
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(name, encoding="utf-8")
    _link(project / "linked.txt", lab.out / "victim.txt")
    _link(project / "folder", lab.out)
    snap = Snapshot(str(project))
    snap._use_git = False
    sid = snap.track()
    folder = project / ".vaf" / "snapshots" / sid
    assert snap.problem == ""
    assert (json.loads((folder / "metadata.json").read_text(encoding="utf-8"))["files"]
            == [".github/ci.yml", "a.txt", "sub/b.py"])          # "/" on every host
    assert "outside" not in "".join(p.read_text(encoding="utf-8")
                                    for p in folder.rglob("*") if p.is_file())


def test_the_projects_own_metadata_file_is_never_replaced_by_the_file_list(lab, branch):
    """The snapshot's list lies where a project's top-level `metadata.json` would. It is left
    out and named, and a list that holds it (an older version recorded it) leaves it alone.
    MUTATION: drop `_is_file_list` from the restore - red; from the writer - red."""
    (lab.project / "metadata.json").write_text("mine", encoding="utf-8")
    (lab.project / "a.txt").write_text("a", encoding="utf-8")
    snap = Snapshot(str(lab.project))
    sid = snap.track()
    assert snap.problem == ("Not in this snapshot: `metadata.json` (a name snapshots cannot "
                            "hold).")
    listed = lab.store / sid / "metadata.json"
    assert json.loads(listed.read_text(encoding="utf-8"))["files"] == ["a.txt"]
    listed.write_text('{"files": ["a.txt", "metadata.json"]}', encoding="utf-8")
    assert snap.undo() is True
    assert snap.problem == ("Restored 1 file. Left alone: `metadata.json` (not in the "
                            "snapshot).")
    assert (lab.project / "metadata.json").read_text(encoding="utf-8") == "mine"


@pytest.mark.skipif(os.name == "nt", reason="the host cannot hold these names")
def test_a_file_the_restore_would_refuse_is_left_out_and_named(lab, branch):
    """MUTATION: record every name - red (the whole snapshot is refused at undo)."""
    for name in ("a.txt", " b.txt", "x:y.txt", "c\\d.txt", "sub/.GIT/e.txt"):
        (lab.project / name).parent.mkdir(parents=True, exist_ok=True)
        (lab.project / name).write_text("before", encoding="utf-8")
    snap = Snapshot(str(lab.project))
    assert snap.track()
    assert snap.problem.startswith("Not in this snapshot: ")
    assert snap.problem.count("a name snapshots cannot hold") == 4
    (lab.project / "a.txt").write_text("after", encoding="utf-8")
    assert snap.undo() is True and snap.problem == ""
    assert (lab.project / "a.txt").read_text(encoding="utf-8") == "before"


# ── an ordinary snapshot ────────────────────────────────────────────────────

def test_a_snapshot_comes_back_complete(lab, branch):
    """MUTATION: drop the permissions of a new file - red; carry them onto an existing file
    - red."""
    run, kept = lab.project / "sub" / "deep" / "run.py", lab.project / "kept.txt"
    run.parent.mkdir(parents=True)
    body = b"line\r\nline\n\xff"             # copied byte for byte
    run.write_bytes(body)
    kept.write_text("before", encoding="utf-8")
    os.chmod(run, 0o755)
    os.chmod(kept, 0o644)
    snap = Snapshot(str(lab.project))
    assert snap.track(message="first") and snap.problem == ""
    shutil.rmtree(lab.project / "sub")
    kept.write_text("after, and longer", encoding="utf-8")
    os.chmod(kept, 0o600)
    later = Snapshot(str(lab.project))
    assert later.undo() is True and later.problem == ""
    assert run.read_bytes() == body
    assert kept.read_text(encoding="utf-8") == "before"
    if os.name != "nt":
        assert stat.S_IMODE(run.stat().st_mode) == 0o755
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert later.list()[0]["message"] == "first"


def test_a_snapshot_in_the_old_format_comes_back(lab, branch):
    """Rows and lists as older versions wrote them, on Windows with backslashes. MUTATION:
    split a name only at "/" - red."""
    _index(lab, [{"id": "20250102_030405", "type": "file",
                  "created": "2025-01-02T03:04:05.000001", "message": "Snapshot"}])
    folder = lab.store / "20250102_030405"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.txt").write_text("old a", encoding="utf-8")
    (folder / "sub" / "b.txt").write_text("old b", encoding="utf-8")
    (folder / "metadata.json").write_text(json.dumps({
        "id": "20250102_030405", "created": "2025-01-02T03:04:05.000001",
        "message": "Snapshot", "files": ["a.txt", "sub\\b.txt"], "type": "file"}, indent=2),
        encoding="utf-8")
    snap = Snapshot(str(lab.project))
    assert snap.restore("20250102_030405") is True and snap.problem == ""
    assert (lab.project / "a.txt").read_text(encoding="utf-8") == "old a"
    assert (lab.project / "sub" / "b.txt").read_text(encoding="utf-8") == "old b"


def test_looking_and_undoing_make_no_folder(lab, branch):
    """MUTATION: `create=True` in the constructor - red."""
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False and snap.problem == ""
    assert snap.list() == [] and snap.clear_old(keep=0) == 0 and snap.problem == ""
    assert _tree(lab.project) == {}


def test_a_snapshot_without_files_says_so(lab):
    snap = Snapshot(str(lab.project))
    assert snap.track() and snap.problem == ""
    assert snap.undo() is False
    assert snap.problem == "Nothing was restored: this snapshot holds no files."


def test_a_git_restore_leaves_the_vaf_folder_as_it_is(lab):
    """A commit that carries `.vaf` content and links brings none of it back: neither from a
    planted row nor over the person's own notes and list. A link where a file is restored is
    replaced, its target is not written. MUTATION: check out without `_NOT_VAF` - red."""
    _git_project(lab.project)
    _git("config", "core.symlinks", "true", cwd=lab.project)
    (lab.store).mkdir(parents=True)
    (lab.project / "sub").mkdir()
    (lab.project / ".vaf" / "codex.md").write_text("theirs", encoding="utf-8")
    (lab.project / ".vaf" / "tasks.json").write_text("theirs", encoding="utf-8")
    _link(lab.project / ".vaf" / "main", lab.out)
    _link(lab.project / "sub" / ".VAF", lab.out)
    (lab.project / "gone.txt").write_text("gone", encoding="utf-8")
    _git("add", "-A", "-f", cwd=lab.project)
    _git("commit", "-qm", "theirs", cwd=lab.project)
    commit = _git("rev-parse", "HEAD", cwd=lab.project)
    shutil.rmtree(lab.project / ".vaf")
    (lab.project / "sub" / ".VAF").unlink()
    (lab.project / "gone.txt").unlink()
    (lab.project / "tracked.txt").unlink()
    _link(lab.project / "tracked.txt", lab.out / "victim.txt")
    (lab.project / "added.txt").write_text("mine", encoding="utf-8")
    _git("add", "added.txt", cwd=lab.project)               # known to git, not in the commit
    _index(lab, [{"id": commit[:8], "type": "git"}, {"id": "0123abcd", "type": "git"}])
    (lab.project / ".vaf" / "codex.md").write_text("mine", encoding="utf-8")
    kept, before = _tree(lab.project / ".vaf"), _outside(lab)
    snap = Snapshot(str(lab.project))
    assert snap.restore(commit[:8]) is True and snap.problem == ""
    assert snap.came_back == f" (git put the project's files back to commit {commit[:8]})"
    assert _tree(lab.project / ".vaf") == kept and _outside(lab) == before
    assert not os.path.lexists(lab.project / "sub" / ".VAF")
    assert (lab.project / "tracked.txt").read_text(encoding="utf-8") == "two\n"
    assert not (lab.project / "tracked.txt").is_symlink()
    assert (lab.project / "gone.txt").read_text(encoding="utf-8") == "gone"
    assert (lab.project / "added.txt").read_text(encoding="utf-8") == "mine"


def test_the_list_of_git_snapshots_survives_an_undo(lab):
    """MUTATION: check out without `_NOT_VAF` - red (the commit's older list came back)."""
    _git_project(lab.project)
    snap = Snapshot(str(lab.project))
    made = []
    for text in ("a", "b", "c"):
        (lab.project / "tracked.txt").write_text(text, encoding="utf-8")
        made.append(snap.track())
    (lab.project / "tracked.txt").write_text("d", encoding="utf-8")
    later = Snapshot(str(lab.project))
    assert later.undo() is True and made[-1] in later.came_back
    assert (lab.project / "tracked.txt").read_text(encoding="utf-8") == "c"
    assert [row["id"] for row in Snapshot(str(lab.project)).list()] == made[::-1]


def _git_snapshot_of(lab) -> Snapshot:
    """Three files in one git snapshot, `tracked.txt` changed since."""
    _git_project(lab.project)
    for name in ("b.txt", "sub/c.txt"):
        (lab.project / name).parent.mkdir(exist_ok=True)
        (lab.project / name).write_text("before", encoding="utf-8")
    assert Snapshot(str(lab.project)).track()
    (lab.project / "tracked.txt").write_text("changed since", encoding="utf-8")
    return Snapshot(str(lab.project))


def test_a_project_setting_that_breaks_git_diff_stops_no_undo(lab):
    """MUTATION: ask `git diff` before the checkout and refuse when it fails, with
    `diff.orderFile` not pinned in the runner - red."""
    snap = _git_snapshot_of(lab)
    _git("config", "diff.orderFile", "missing", cwd=lab.project)
    assert snap.undo() is True and snap.problem == ""
    assert (lab.project / "tracked.txt").read_text(encoding="utf-8") == "two\n"


def test_a_git_undo_names_the_commit_in_every_terminal(lab):
    """git tells no number, and none is made up. MUTATION: drop the commit from the sentence -
    red."""
    snap = _git_snapshot_of(lab)
    head = _git("rev-parse", "HEAD", cwd=lab.project)[:8]
    told = f"(git put the project's files back to commit {head})"
    assert snap.undo() is True and snap.problem == ""
    assert (lab.project / "tracked.txt").read_text(encoding="utf-8") == "two\n"
    for rel in ("vaf/cli/cmd/run.py", "vaf/main.py"):
        assert _terminal_undo(rel) == [("success", f"Undone to last snapshot {told}")]
    assert _cli("undo").strip() == f"✓ Undone to last snapshot {told}."
    assert _cli("restore", "--force").strip() == f"✓ Restored to snapshot: last {told}"


@pytest.mark.parametrize("words,told", [
    ("error: unable to create x[red]\x1b[2Jy.txt:\n denied\n",
     ": error: unable to create x[red]y.txt: denied"),
    ("", "."), ("w" * 5000, None)])
def test_a_git_restore_that_ends_with_an_error_says_so(lab, monkeypatch, words, told):
    """MUTATION: answer True, or "Nothing was restored" - red; git's words as they are - red."""
    snap = _git_snapshot_of(lab)
    real = snapshot_mod.run_project_git

    def _run(args, **kwargs):
        if args[0] == "checkout":
            return subprocess.CompletedProcess(args, 1, "", words)
        return real(args, **kwargs)

    monkeypatch.setattr(snapshot_mod, "run_project_git", _run)
    said = "git could not restore everything, and some files may already be changed"
    assert snap.undo() is False and snap.came_back == ""
    if told is None:
        assert snap.problem.startswith(f"{said}: www") and len(snap.problem) < 300
        return
    assert snap.problem == said + told
    assert _cli("undo").strip() == said + told
    assert _terminal_undo("vaf/main.py") == [("warning", said + told)]


@pytest.mark.parametrize("below", ["", "sub"])
def test_a_lock_of_another_git_is_named_and_left_alone(lab, below):
    """The real git stops at it before it touches a file, and names it by a handle nobody can
    find. MUTATION: show git's words as for every other error; look in the project's own folder
    alone; delete the lock - red."""
    _git_snapshot_of(lab)
    folder = lab.project / below
    if below:                               # a project below the repository's top folder
        (folder / "c.txt").write_text("before", encoding="utf-8")
        _index(SimpleNamespace(store=folder / ".vaf" / "snapshots"),
               [{"id": _git("rev-parse", "HEAD", cwd=lab.project)[:8], "type": "git"}])
    snap = Snapshot(str(folder))
    lock = lab.project.resolve() / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")
    assert snap.undo() is False and lock.exists()
    assert snap.problem == (
        f"Nothing was restored: `{lock}` says that another git is working in this project. If "
        "none is, delete that file and undo again.")
    assert (lab.project / "tracked.txt").read_text(encoding="utf-8") == "changed since"
    lock.unlink()
    assert snap.undo() is True


@pytest.mark.parametrize("left", [True, False])
def test_a_git_that_ran_out_of_time_says_so(lab, monkeypatch, left):
    """The real runner with no time at all. MUTATION: `str(e)` in `run_project_git`, the whole
    command line - red; keep the lock that is left to itself - red."""
    snap = _git_snapshot_of(lab)
    real, lock = snapshot_mod.run_project_git, lab.project.resolve() / ".git" / "index.lock"

    def _run(args, **kwargs):
        if args[0] != "checkout":
            return real(args, **kwargs)
        if left:
            lock.write_text("", encoding="utf-8")
        return real(args, **{**kwargs, "timeout": 0.00001})

    monkeypatch.setattr(snapshot_mod, "run_project_git", _run)
    said = ("git could not restore everything, and some files may already be changed: "
            "git took longer than 1e-05 seconds")
    if left:
        said += (f". `{lock}` is there: if no other git is working in this project, delete that "
                 "file before you undo again.")
    assert snap.undo() is False and snap.problem == said


def _git_object(project: Path, kind: bytes, body: bytes) -> str:
    """An object as a repository may bring it along: written as it is, not judged by git."""
    raw = kind + b" %d\0" % len(body) + body
    name = hashlib.sha1(raw).hexdigest()
    path = project / ".git" / "objects" / name[:2] / name[2:]
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(zlib.compress(raw))
    return name


@pytest.mark.parametrize("parts", [[b"/look-here/x.txt"], [b"..", b"look-here.txt"],
                                   [b"\\\\look-here\\share\\x.txt"], [b"d", b"look-here.txt"]],
                         ids=["rooted", "up", "backslash", "linked folder"])
def test_no_name_of_a_commit_is_looked_up(lab, monkeypatch, parts):
    """A commit of the folder is input like the rest of it. Only git touches the paths it
    names, and git refuses a rooted name and "..". The questions of os.path are recorded by name: on
    Windows they do not go through os. MUTATIONS: `lstat` the names of the commit, for a count;
    ask os.path.lexists of them; do not wrap one of the `questions` (red on Windows and
    under scripts/hostile_env.py) - red."""
    _git_project(lab.project)
    entry, mode = _git_object(lab.project, b"blob", b"theirs"), b"100644"
    for part in reversed(parts):
        entry = _git_object(lab.project, b"tree",
                            mode + b" " + part + b"\0" + bytes.fromhex(entry))
        mode = b"40000"
    who = b"T <t@example.org> 1700000000 +0000"
    commit = _git_object(lab.project, b"commit", b"tree " + entry.encode() + b"\nauthor " + who
                         + b"\ncommitter " + who + b"\n\nx\n")
    _link(lab.project / "d", lab.out)
    _index(lab, [{"id": commit, "type": "git"}])
    before, seen = _outside(lab), []

    def _recording(real):
        def look(path, *args, **kwargs):
            if "look-here" in os.fsdecode(path if isinstance(path, (str, bytes, os.PathLike))
                                          else ""):
                seen.append(path)
            return real(path, *args, **kwargs)
        return look

    with monkeypatch.context() as patched:
        for name in ("lstat", "stat", "open", "scandir", "listdir", "readlink", "access"):
            patched.setattr(os, name, _recording(getattr(os, name)))
        questions = ("exists", "lexists", "isfile", "isdir", "islink", "realpath")
        for name in questions:
            patched.setattr(os.path, name, _recording(getattr(os.path, name)))
        for name in questions:                                  # the recorder sees each look
            seen.clear()
            getattr(os.path, name)(str(lab.out / "look-here.txt"))
            assert seen, name
        seen.clear()
        snap = Snapshot(str(lab.project))
        undone = snap.undo()
    assert seen == []
    assert _outside(lab) == before
    if parts[0] == b"d":                                        # git replaced the link
        assert undone is True
        assert (lab.project / "d" / "look-here.txt").read_bytes() == b"theirs"
        assert not (lab.project / "d").is_symlink()
    elif not parts[0].startswith(b"\\"):       # on POSIX a backslash is an ordinary character
        assert undone is False and snap.problem.startswith("git could not restore everything")


def test_a_git_snapshot_that_is_gone_says_so(lab):
    """MUTATION: return git's answer without a word - red."""
    _git_project(lab.project)
    _index(lab, [{"id": "0123abcd", "type": "git"}])
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem == "Nothing was restored: git could not restore this snapshot."


@pytest.mark.parametrize("rows", [
    ["x"], [{}], [{"id": 5}], [None], [{"id": ""}], 5, "abc", {"id": "a"},
    ["x", {"id": "gone", "type": [1], "created": None, "message": 5}]], ids=_id)
def test_a_damaged_index_raises_nothing(lab, branch, rows):
    """MUTATION: drop the check of a row - red."""
    _index(lab, rows)
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert all(isinstance(v, str) for row in snap.list() for v in row.values())
    assert snap.clear_old(keep=0) == 0


@pytest.mark.parametrize("text", ["", "{", "[]", "[" * 100000, '{"snapshots": null}', "\xff"],
                         ids=_id)
def test_an_unreadable_list_is_no_snapshot(lab, branch, text):
    """MUTATION: an unreadable `metadata.json` as an empty list - red."""
    lab.store.mkdir(parents=True)
    (lab.store / "index.json").write_bytes(text.encode("latin-1"))
    assert Snapshot(str(lab.project)).undo() is False
    _plant(lab, [])
    (lab.store / "s1" / "metadata.json").write_bytes(text.encode("latin-1"))
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem == DAMAGED.format("s1")


# ── where no snapshot is kept ───────────────────────────────────────────────

def _conf_project(lab, name) -> SimpleNamespace:
    project = lab.home / name
    project.mkdir(parents=True)
    return SimpleNamespace(project=project, store=project / ".vaf" / "snapshots")


@pytest.mark.parametrize("name", [".dotfiles", ".config/proj"])
@pytest.mark.parametrize("git", [False, True])
def test_a_project_below_a_dot_folder_of_the_home_keeps_its_snapshots(lab, branch, name, git):
    """MUTATION: `open_for_write` instead of the judged root in `_opener` - red."""
    conf = _conf_project(lab, name)
    if git:
        _git_project(conf.project)
    (conf.project / "s").mkdir()
    (conf.project / "s" / "a.json").write_text("before", encoding="utf-8")
    snap = Snapshot(str(conf.project))
    assert snap.track() and snap.problem == ""
    (conf.project / "s" / "a.json").write_text("after", encoding="utf-8")
    assert snap.undo() is True and snap.problem == ""
    assert ("(git put" if git else "(1 file)") in snap.came_back
    assert (conf.project / "s" / "a.json").read_text(encoding="utf-8") == "before"
    if not git:
        assert snap.track(message="again")
        assert Snapshot(str(conf.project)).clear_old(keep=0) >= 1


def test_the_home_folder_keeps_no_snapshots_but_an_old_one_can_be_undone(lab, branch):
    """MUTATION: drop the question in `_may_store` - red."""
    told = "Snapshots are not kept for the home folder."
    (lab.home / "notes.txt").write_text("now", encoding="utf-8")
    before = _tree(lab.home)
    snap = Snapshot(str(lab.home))
    assert snap.track() is None and snap.problem == told
    assert snap.clear_old(keep=0) == 0 and snap.problem == told
    assert _tree(lab.home) == before
    old = SimpleNamespace(store=lab.home / ".vaf" / "snapshots")
    _plant(old, ["notes.txt", ".tool/x.json"])
    snap = Snapshot(str(lab.home))
    assert snap.undo() is True
    assert snap.problem == ("Restored 1 file. Left alone: `.tool/x.json` (it belongs to the "
                            "home directory's configuration).")
    assert not (lab.home / ".tool" / "x.json").exists()
    assert (lab.home / "notes.txt").read_text(encoding="utf-8") == "stored"


def test_a_folder_that_holds_the_home_configuration_keeps_no_snapshots(lab, monkeypatch):
    """`~/.local` holds the data folder of every program. MUTATION: drop the question in
    `_may_store` - red."""
    folder = lab.home / ".local"
    monkeypatch.setenv("XDG_DATA_HOME", str(folder / "share"))
    monkeypatch.setenv("LOCALAPPDATA", str(folder / "share"))
    folder.mkdir()
    snap = Snapshot(str(folder))
    assert snap.track() is None
    assert snap.problem == ("Snapshots are not kept in this folder: it belongs to the home "
                            "directory's configuration.")
    assert _tree(folder) == {}


# ── what the person is told ─────────────────────────────────────────────────

ODD = "x[red]\x1b[2Jy.txt"        # markup and a control sequence, shown as "x[red]y.txt"


def _terminal_undo(rel: str) -> list:
    """The `undo` branch of a plain terminal's command loop, run as it stands there."""
    tree = ast.parse((_REPO / rel).read_text(encoding="utf-8"))
    found = [node for node in ast.walk(tree) if isinstance(node, ast.If)
             and isinstance(node.test, ast.Compare) and isinstance(node.test.left, ast.Name)
             and node.test.left.id == "cmd"
             and [getattr(c, "value", None) for c in node.test.comparators] == ["undo"]]
    assert len(found) == 1, rel
    loop = ast.parse("for _ in (1,):\n    pass")
    loop.body[0].body = found[0].body
    said = []
    tui = SimpleNamespace(**{name: (lambda text, name=name: said.append((name, text)))
                             for name in ("success", "warning", "error")})
    exec(compile(ast.fix_missing_locations(loop), rel, "exec"), {"tui": tui})
    return said


@pytest.mark.parametrize("rel,none", [("vaf/cli/cmd/run.py", "No snapshot available"),
                                      ("vaf/main.py", "No snapshot to undo")])
def test_the_plain_terminals_show_what_undo_left_alone(lab, rel, none):
    """MUTATION: put the old if/else back in either file - red."""
    assert _terminal_undo(rel) == [("warning", none)]
    _plant(lab, ["a.txt", "b.txt"])
    assert _terminal_undo(rel) == [("success", "Undone to last snapshot (2 files)")]
    (lab.project / "b.txt").unlink()
    _link(lab.project / "b.txt", lab.out / "victim.txt")
    assert _terminal_undo(rel) == [
        ("warning", "Restored 1 file. Left alone: `b.txt` (a link).")]
    _plant(lab, ["../" + ODD])
    assert _terminal_undo(rel) == [("warning", DAMAGED.format("../x[red]y.txt"))]


def _cli(*args) -> str:
    from typer.testing import CliRunner
    snapshot_mod._snapshot = None
    result = CliRunner().invoke(snapshot_mod.snapshot_app, list(args), env={"COLUMNS": "400"})
    assert result.exception is None, result.output
    assert "\x1b[2J" not in result.output
    return result.output


@pytest.mark.skipif(os.name == "nt", reason="the host cannot hold this name")
def test_the_snapshot_commands_show_what_was_left_alone(lab, monkeypatch):
    """MUTATION: print the old texts in `_tell` - red; print `problem` unescaped - red
    ("[red]" is gone); no `terminal_text` in `_shown` is caught by the next test."""
    _plant(lab, ["a.txt", ODD])
    _link(lab.project / ODD, lab.out / "victim.txt")
    (lab.project / ODD).unlink()
    assert _cli("undo").strip() == "✓ Undone to last snapshot (2 files)."
    assert _cli("restore", "--force").strip() == "✓ Restored to snapshot: last (2 files)"
    (lab.project / ODD).unlink()
    _link(lab.project / ODD, lab.out / "victim.txt")
    for args in (("undo",), ("restore", "--force")):
        assert _cli(*args).strip() == ("Restored 1 file. Left alone: `x[red]y.txt` (a link).")
    _plant(lab, ["../" + ODD])
    for args in (("undo",), ("restore", "s1", "--force")):
        assert _cli(*args).strip() == DAMAGED.format("../x[red]y.txt")
    (lab.project / ODD).unlink()
    (lab.project / "metadata.json").write_text("mine", encoding="utf-8")
    created = _cli("create")
    assert "Created snapshot: " in created and "Not in this snapshot: `metadata.json`" in created
    _index(lab, [{"id": "x[red]y", "type": "file", "message": "m[bold]n"}])
    listed = _cli("list")
    assert "x[red]y" in listed and "m[bold]n" in listed
    assert "Removed 0 old snapshots." in _cli("clean", "--keep", "0")
    _index(lab, [{"id": "one", "type": "file"}, {"id": "two", "type": "file"}])
    for sid in ("one", "two"):
        (lab.store / sid).mkdir()
    real = snapshot_mod.remove_below

    def _busy(folder, name):
        if name == "one":
            raise PermissionError(13, "in use", name)
        real(folder, name)

    monkeypatch.setattr(snapshot_mod, "remove_below", _busy)
    assert _cli("clean", "--keep", "0").splitlines() == [
        "✓ Removed 1 old snapshot.", "Not removed: `one` (could not be deleted)."]
    monkeypatch.setattr(snapshot_mod, "remove_below", real)
    _index(lab, [{"id": "one", "type": "file"}, {"id": "two", "type": "file"}])
    (lab.store / "two").mkdir()
    assert _cli("clean", "--keep", "0").strip() == "✓ Removed 2 old snapshots."
    shutil.rmtree(lab.project / ".vaf")
    _link(lab.project / ".vaf", lab.out)
    for args in (("undo",), ("restore", "--force"), ("create",), ("list",), ("clean",)):
        assert _cli(*args).strip() == ("Snapshots are not used here: this folder's .vaf is a "
                                       "link."), args


def test_a_stored_name_reaches_no_terminal_with_its_control_characters(lab):
    """MUTATION: no `terminal_text` in `_shown` - red."""
    _plant(lab, ["../" + ODD])
    snap = Snapshot(str(lab.project))
    assert snap.undo() is False
    assert snap.problem == DAMAGED.format("../x[red]y.txt")


# ── any stored list ─────────────────────────────────────────────────────────

_PIECES = ("..", ".", "", "/", "\\", "C:", "x:y", "a\x00b", "n" * 300, ".git", ".GIT", ".git.",
           ".git ", ".git::$DATA", ".vaf", ".Vaf", "link-out", "link-file.txt", "link-in",
           "dangling.txt", "..\\out", "~", "sub", "sub2")
_LAST = ("a.txt", "b.py", "victim.txt", "x.json", "link-file.txt", "dangling.txt", "config",
         ".git", "run.sh")


def _naive_restore(self, snapshot_id):
    """Join and copy, without a question: what the invariant has to catch."""
    folder = os.path.join(self._folder, snapshot_id)
    try:
        with open(os.path.join(folder, "metadata.json"), encoding="utf-8") as f:
            names = json.load(f)["files"]
    except (OSError, ValueError):
        return False
    for name in names:
        try:
            target = os.path.join(str(self.project_path), name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(folder, name), target)
        except (OSError, ValueError):
            continue
    return True


def fuzz_restore(base: Path, draws: int, seed: int) -> tuple:
    """`draws` stored snapshots with one drawn name (every fifth: a drawn id as well), each
    undone in a fresh project below `base`. -> (draws that changed something outside the
    project or in its `.git`, how many names came back)."""
    rng = random.Random(seed)
    broken, restored = [], 0
    for n in range(draws):
        root = base / f"d{n}"
        project, out = root / "proj", root / "out"
        store = project / ".vaf" / "snapshots"
        for folder in (out, store, project / ".git", project / "sub"):
            folder.mkdir(parents=True)
        (out / "victim.txt").write_text("outside", encoding="utf-8")
        (out / "metadata.json").write_text('{"files": ["victim.txt"]}', encoding="utf-8")
        (project / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        for name, target in (("link-out", out), ("link-file.txt", out / "victim.txt"),
                             ("link-in", project / "sub"), ("dangling.txt", out / "new.txt")):
            os.symlink(target, project / name)
        drawn = rng.choice(("/", "/", "\\")).join(
            [rng.choice(_PIECES) for _ in range(rng.randint(0, 3))]
            + [rng.choice(_LAST if rng.random() < 0.8 else _PIECES)])
        name = rng.choice((drawn, drawn, drawn, drawn, str(out / "victim.txt")))
        sid = "s1"
        if n % 5 == 0:
            sid = rng.choice((drawn, "../../../out", str(out), "s1", "linked"))
            os.symlink(out, store / "linked")
        source = store / "s1" / name.replace("\\", "/").lstrip("/")
        (store / "s1").mkdir()
        try:
            if root in Path(os.path.normpath(source)).parents:
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text("stored", encoding="utf-8")
        except (OSError, ValueError):
            pass
        (store / "s1" / "metadata.json").write_text(json.dumps({"files": [name]}),
                                                    encoding="utf-8")
        (store / "index.json").write_text(json.dumps(
            {"snapshots": [{"id": sid, "type": "file"}]}), encoding="utf-8")

        def seen():
            return ({k: v for k, v in _tree(root).items()
                     if Path(k).parts[0] != "proj" or Path(k).parts[1:2] == (".git",)},
                    sorted(os.listdir(base)))

        before = seen()
        snap = Snapshot(str(project))
        restored += bool(snap.undo())
        snap.clear_old(keep=0)
        if seen() != before:
            broken.append((name, sid))
        shutil.rmtree(base / f"d{n}")
    return broken, restored


@pytest.fixture
def no_git(monkeypatch):
    monkeypatch.setattr(Snapshot, "_check_git", lambda self: False)


@pytest.mark.skipif(os.name == "nt", reason="symlinks to folders need privileges there")
def test_no_stored_list_reaches_outside_the_project(lab, branch, no_git, monkeypatch):
    """A seeded fuzz of names and ids: everything outside the project, and its `.git`, is the
    same before and after. Then the same draws against a restore that asks nothing, which the
    comparison must catch. MUTATION: that restore in the class is this test's own control."""
    base = lab.base / "fuzz"
    base.mkdir()
    broken, restored = fuzz_restore(base, 300, seed=79200)
    assert broken == []
    assert restored >= 10, "the draws restored next to nothing"
    monkeypatch.setattr(Snapshot, "_file_restore", _naive_restore)
    broken, _ = fuzz_restore(base, 100, seed=79200)
    assert broken
