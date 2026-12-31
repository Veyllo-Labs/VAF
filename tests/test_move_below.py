# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""``move_file`` works in the two folders that were judged, and a move is complete or nothing.

The first part is what a move does, one row per behaviour. The second replaces the folder of the
source or of the target at every step of a move: nothing behind the link changes, and what is moved
is never lost. The third is a move to another file system, which is a copy and a removal. The last
compares random trees with ``shutil.move``."""
import errno
import os
import random
import shutil
import stat
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest
from windows_file_semantics import folders_replace_files

from vaf.core import path_jail
from vaf.core.path_jail import PathEscape, move_below

ALICE = "ab12cd34-0000-4000-8000-000000000000"
MTIME = 1_600_000_000_123_456_789


@pytest.fixture(params=[True, False], ids=["handles", "by path"])
def lab(request, tmp_path, monkeypatch):
    """Two chats of one account with a file each, and another account's folder with files under
    the same names. "by path" is the Windows lane, so a rename answers there as on Windows."""
    if request.param and not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    monkeypatch.setattr(path_jail, "_DIR_FD", request.param)
    if not request.param:
        folders_replace_files(monkeypatch)
    home = Path(os.path.realpath(tmp_path)) / "home"
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    import vaf.tools.filesystem as fs
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [])
    projects = home / "Documents" / "VAF_Projects"
    one, two, other = (projects / "ab12cd34" / "one", projects / "ab12cd34" / "two",
                       projects / "cafe1234" / "chat")
    for folder in (one, two, other):
        folder.mkdir(parents=True)
    (one / "a.txt").write_bytes(b"mine")
    for name in ("a.txt", "b.txt"):
        (other / name).write_bytes(b"theirs")
    return SimpleNamespace(home=home, one=one, two=two, other=other, account=one.parent)


def _tree(folder):
    """Every entry: a link by its text, a folder by its permissions, a file by both and its
    content."""
    out = {}
    for here, dirs, names in os.walk(folder):
        for name in dirs + names:
            path = Path(here) / name
            info, key = path.lstat(), path.relative_to(folder).as_posix()
            out[key] = (os.readlink(path) if path.is_symlink()
                        else info.st_mode if path.is_dir() else (info.st_mode, path.read_bytes()))
    return out


def _link(link, target, folder=None):
    try:
        os.symlink(target, link, target_is_directory=os.path.isdir(target))
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")


def _move(src, dst, role="user"):
    from vaf.tools.filesystem import MoveFileTool
    return MoveFileTool().run(src=str(src), dst=str(dst), user_scope_id=ALICE, user_role=role)


class _Os:
    """What `path_jail` calls `os`: the test's own renames are not the ones it changes."""

    def __getattr__(self, name):
        return getattr(os, name)


def _each_rename(monkeypatch, wrap):
    """``wrap(real)`` for both calls `_put_entry` makes: a folder by path has one of its own."""
    now, changed = path_jail.os, _Os()
    for name in ("replace", "rename"):
        setattr(changed, name, wrap(getattr(now, name)))
    monkeypatch.setattr(path_jail, "os", changed)


def _another_disk(monkeypatch):
    """Every rename between two folders answers as between two file systems; putting the finished
    copy in place is one in the same folder."""
    crossed = []

    def wrap(real):
        def replace(src, dst, **kwargs):
            if not os.path.basename(os.fspath(src)).startswith("vaf_"):
                crossed.append(src)
                raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))
            return real(src, dst, **kwargs)
        return replace
    _each_rename(monkeypatch, wrap)
    return crossed


@pytest.fixture(params=["one disk", "two disks"])
def disks(request, monkeypatch):
    if request.param == "two disks":
        _another_disk(monkeypatch)
    return request.param


# -- what a move does ----------------------------------------------------------------------

def _file(path, data=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _a_new_name(lab):
    return lab.one / "a.txt", lab.one / "z.txt", {"z.txt": b"mine"}


def _over_a_file(lab):
    _file(lab.two / "a.txt", b"old")
    return lab.one / "a.txt", lab.two / "a.txt", {"../two/a.txt": b"mine"}


def _into_a_folder(lab):
    return lab.one / "a.txt", lab.two, {"../two/a.txt": b"mine"}


def _into_a_missing_folder(lab):
    return lab.one / "a.txt", lab.two / "new" / "deeper" / "b.txt", {"../two/new/deeper/b.txt": b"mine"}


def _a_folder_into_a_folder(lab):
    _file(lab.one / "sub" / "f.txt")
    return lab.one / "sub", lab.two, {"../two/sub/f.txt": b"x"}


def _a_folder_to_a_missing_folder(lab):
    _file(lab.one / "sub" / "f.txt")
    return lab.one / "sub", lab.two / "new" / "sub", {"../two/new/sub/f.txt": b"x"}


def _with_a_slash(lab):
    _file(lab.one / "sub" / "f.txt")
    return str(lab.one / "sub") + "/", str(lab.two) + "/", {"../two/sub/f.txt": b"x"}


A_LINK = "the link that was moved"


def _a_link(lab):
    _link(lab.one / "way", lab.one / "a.txt")
    return lab.one / "way", lab.two / "way", {"../two/way": A_LINK, "a.txt": b"mine"}


def _a_link_to_nothing(lab):
    _link(lab.one / "way", "gone")
    return lab.one / "way", lab.two, {"../two/way": A_LINK}


def _a_link_into_the_folder_it_leads_to(lab):
    _link(lab.one / "way", lab.two)
    return lab.one / "way", lab.two, {"../two/way": A_LINK}


def _onto_itself(lab):
    return lab.one / "a.txt", lab.one / "a.txt", {"a.txt": b"mine"}


def _a_folder_onto_itself(lab):
    _file(lab.one / "sub" / "f.txt")
    return lab.one / "sub", lab.one / "sub", {"sub/f.txt": b"x"}


MOVES = {f.__name__.strip("_").replace("_", " "): f for f in (
    _a_new_name, _over_a_file, _into_a_folder, _into_a_missing_folder, _a_folder_into_a_folder,
    _a_folder_to_a_missing_folder, _with_a_slash, _a_link, _a_link_to_nothing,
    _a_link_into_the_folder_it_leads_to, _onto_itself, _a_folder_onto_itself)}


@pytest.mark.parametrize("case", MOVES)
def test_a_move_answers_as_before(lab, disks, case):
    """MUTATION, one each - red: no `make_folder` in `move_below`; no `_same_file` in
    `MoveFileTool.run`; the question whether the source is a link left out there."""
    if disks == "two disks" and "itself" in case:
        pytest.skip("one entry is on one disk")
    src, dst, wanted = MOVES[case](lab)
    before, whole = os.lstat(src), len(_tree(lab.account))
    # As the disk says it: Windows gives an absolute target back with `\\?\` in front.
    target = os.readlink(src) if os.path.islink(src) else None
    said = _move(src, dst)
    assert said == f"Moved {os.path.normpath(src)} to {os.path.normpath(dst)}"
    for name, content in wanted.items():
        path = lab.one / name
        if content is A_LINK:
            assert os.readlink(path) == target
        else:
            assert path.read_bytes() == content
    if "itself" not in case:
        assert not os.path.lexists(src)
    made = {"a folder to a missing folder": 1, "into a missing folder": 2, "over a file": -1}
    assert len(_tree(lab.account)) == whole + made.get(case, 0)
    assert before is not None and _tree(lab.other) == {
        n: (stat.S_IFREG | (lab.other / n).stat().st_mode & 0o7777, b"theirs") for n in ("a.txt", "b.txt")}


def _the_name_is_taken(lab):
    _file(lab.two / "a.txt", b"old")
    return lab.one / "a.txt", lab.two, "already exists"


def _the_name_is_an_empty_folder(lab):
    (lab.one / "sub").mkdir()
    (lab.two / "sub").mkdir()
    return lab.one / "sub", lab.two, "already exists"


def _the_name_is_a_link_to_nothing(lab):
    _link(lab.two / "a.txt", "gone")
    return lab.one / "a.txt", lab.two, "already exists"


def _a_folder_into_itself(lab):
    _file(lab.one / "sub" / "f.txt")
    return lab.one / "sub", lab.one / "sub" / "new" / "x", "into itself"


def _a_folder_into_one_of_its_own(lab):
    (lab.one / "sub" / "in").mkdir(parents=True)
    return lab.one / "sub", lab.one / "sub" / "in", "into itself"


def _a_folder_over_a_file(lab):
    (lab.one / "sub").mkdir()
    return lab.one / "sub", lab.one / "a.txt", ""


def _a_folder_over_a_link(lab):
    (lab.one / "sub").mkdir()
    _link(lab.one / "way", "gone")
    return lab.one / "sub", lab.one / "way", ""


def _nothing_there(lab):
    return lab.one / "gone.txt", lab.two / "new" / "x.txt", ""


def _below_a_file(lab):
    _file(lab.two / "b.txt")
    return lab.two / "b.txt", lab.one / "a.txt" / "x.txt", ""


REFUSED = {f.__name__.strip("_").replace("_", " "): f for f in (
    _the_name_is_taken, _the_name_is_an_empty_folder, _the_name_is_a_link_to_nothing,
    _a_folder_into_itself, _a_folder_into_one_of_its_own, _a_folder_over_a_file, _a_folder_over_a_link,
    _nothing_there, _below_a_file)}


@pytest.mark.parametrize("case", REFUSED)
def test_a_refused_move_changes_nothing(lab, disks, case):
    """MUTATION, one each - red: ``replace=True`` for every move in `MoveFileTool.run`; no
    `_drop_empty` in `move_below`; the folder made before the source is looked at (the same test,
    with no `_drop_empty`); the question about "into itself" left out; by path, `os.replace`
    for a folder in `_put_entry` (the file is gone)."""
    src, dst, words = REFUSED[case](lab)
    before = _tree(lab.home)
    said = _move(src, dst)
    assert "Error: " in said and words in said, said
    assert _tree(lab.home) == before


@pytest.mark.parametrize("appears", ["a file", "an empty folder"])
def test_what_appears_right_before_a_folder_is_renamed(lab, disks, monkeypatch, appears):
    """The last moment before each rename. A file stays and the folder does too. An empty folder
    gives its place, but not on Windows. MUTATION, by path, in `_put_entry`, one each - red: a look
    at the target and then `os.replace` (the file is gone); the `FileExistsError` of `os.rename`
    passed on for a file."""
    _file(lab.one / "sub" / "f.txt")
    there = lab.two / "sub"

    def wrap(real):
        def rename(src, dst, **kwargs):
            last = disks == "one disk" or os.path.basename(os.fspath(src)).startswith("vaf_")
            if last and not os.path.lexists(there):
                there.write_bytes(b"theirs") if appears == "a file" else there.mkdir()
            return real(src, dst, **kwargs)
        return rename
    _each_rename(monkeypatch, wrap)
    said = _move(lab.one / "sub", there)
    if appears == "an empty folder" and path_jail._DIR_FD:
        assert said.startswith("Moved ") and (there / "f.txt").read_bytes() == b"x", said
        return
    assert (os.strerror(errno.ENOTDIR) if appears == "a file" else "already exists") in said, said
    assert there.read_bytes() == b"theirs" if appears == "a file" else os.listdir(there) == []
    assert (lab.one / "sub" / "f.txt").read_bytes() == b"x" and os.listdir(lab.two) == ["sub"]


def _notes(lab, monkeypatch, kind):
    """`Notes`, a file or a folder, and `notes`, which the questions of the tool find too."""
    src = lab.one / "Notes" if kind == "folder" else _file(lab.one / "Notes")
    if kind == "folder":
        _file(src / "f.txt")
    dst = lab.one / "notes"
    if not dst.exists():
        isdir, samefile = os.path.isdir, os.path.samefile
        monkeypatch.setattr(os.path, "isdir", lambda p: isdir(src if str(p) == str(dst) else p))
        monkeypatch.setattr(os.path, "samefile", lambda a, b: samefile(*(
            src if str(p) == str(dst) else p for p in (a, b))))
        # pathlib compares paths without their case on Windows only.
        from vaf.tools import filesystem
        within = filesystem._within
        monkeypatch.setattr(filesystem, "_within", lambda target, root: within(
            PureWindowsPath(target), PureWindowsPath(root)))
    return src, dst


def _ignores_case(monkeypatch, fail=()):
    """A rename to the same name in another case does nothing and says nothing, as on Linux in a
    folder that ignores case. ``fail``: the names nothing can be renamed to by way of a third."""
    calls = []

    def wrap(real):
        def replace(src, dst, **kwargs):
            a, b = (os.path.basename(os.fspath(p)) for p in (src, dst))
            calls.append((a, b))
            if a != b and a.lower() == b.lower():
                return
            if b in fail:
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
            real(src, dst, **kwargs)
        return replace
    _each_rename(monkeypatch, wrap)
    return calls


KINDS = pytest.mark.parametrize("kind", ["file", "folder"])


@KINDS
def test_the_case_of_a_name_can_be_changed(lab, monkeypatch, kind):
    """A disk that ignores case finds the source under the new name too. Simulated: only the
    questions about what is there answer so. MUTATION, one each - red: no `_same_file` in
    `MoveFileTool.run`; the target itself, and not the folder it would lie in, asked for "into
    itself" there (a folder)."""
    src, dst = _notes(lab, monkeypatch, kind)
    said = _move(src, dst)
    assert said.startswith("Moved "), said
    assert "notes" in os.listdir(lab.one) and "Notes" not in os.listdir(lab.one)


@KINDS
def test_a_rename_that_changes_nothing_goes_by_a_third_name(lab, monkeypatch, kind):
    """MUTATION, one each - red: no `_respell_entry` in `move_below`; the third name not renamed
    to the new one."""
    src, dst = _notes(lab, monkeypatch, kind)
    before, calls = _tree(lab.one), _ignores_case(monkeypatch)
    said = _move(src, dst)
    assert said.startswith("Moved "), said
    assert _tree(lab.one) == {k.replace("Notes", "notes"): v for k, v in before.items()}
    assert len(calls) == 3


@KINDS
def test_a_rename_that_worked_is_not_done_again(lab, monkeypatch, kind):
    """The old name still finds the entry there, as on macOS and Windows. MUTATION: the folder is
    not asked for its spelling - red."""
    src, dst = _notes(lab, monkeypatch, kind)
    entry_stat, calls = path_jail._entry_stat, []

    def wrap(real):
        def replace(a, b, src_dir_fd=None, dst_dir_fd=None):
            """Changes the case on every disk, also where Linux would not."""
            calls.append((a, b))
            between = os.path.join(os.path.dirname(b), "between")
            real(a, between, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
            real(between, b, src_dir_fd=dst_dir_fd, dst_dir_fd=dst_dir_fd)
        return replace
    _each_rename(monkeypatch, wrap)
    monkeypatch.setattr(path_jail, "_entry_stat", lambda folder, fd, name: entry_stat(
        folder, fd, "notes" if calls and name == "Notes" else name))
    assert _move(src, dst).startswith("Moved ")
    assert "notes" in os.listdir(lab.one) and len(calls) == 1


@KINDS
def test_a_name_that_cannot_be_respelled_stays(lab, monkeypatch, kind):
    """MUTATION: no way back after the second step - red."""
    src, dst = _notes(lab, monkeypatch, kind)
    before = _tree(lab.home)
    _ignores_case(monkeypatch, fail=("notes",))
    said = _move(src, dst)
    assert "Error: " in said and os.strerror(errno.EACCES) in said, said
    assert _tree(lab.home) == before


@KINDS
def test_an_entry_without_a_way_back_is_named(lab, monkeypatch, kind):
    """MUTATION: the failed way back is passed over in silence - red."""
    src, dst = _notes(lab, monkeypatch, kind)
    _ignores_case(monkeypatch, fail=("notes", "Notes"))
    said = _move(src, dst)
    (left,) = [n for n in os.listdir(lab.one) if n.startswith("vaf_")]
    assert "Error: " in said and left in said and str(lab.one) not in said.split("failed: ")[1], said


@KINDS
@pytest.mark.parametrize("taken", ["new name", "third name"])
def test_respelling_replaces_nothing(lab, monkeypatch, kind, taken):
    """An entry that somebody puts at one of the two names. MUTATION: `rename` without the look
    at the new name - red."""
    src, dst = _notes(lab, monkeypatch, kind)
    _ignores_case(monkeypatch)
    theirs = lab.one / ("notes" if taken == "new name" else "vaf_0.tmp")

    def third_name():
        if taken == "third name":
            theirs.write_bytes(b"theirs")
        return "vaf_0.tmp"
    monkeypatch.setattr(path_jail, "_temporary_name", third_name)
    if taken == "new name":
        def wrap(step):
            def replace(a, b, **kwargs):
                step(a, b, **kwargs)
                if os.path.basename(os.fspath(b)) == "vaf_0.tmp":
                    theirs.write_bytes(b"theirs")
            return replace
        _each_rename(monkeypatch, wrap)
    said = _move(src, dst)
    assert "Error: " in said, said
    assert theirs.read_bytes() == b"theirs"
    (mine,) = [n for n in os.listdir(lab.one) if n not in ("a.txt", theirs.name)]
    # Where the disk itself ignores case, the old name is taken as well.
    assert mine == "Notes" or (mine == "vaf_0.tmp" and mine in said), said


def test_a_folder_that_keeps_its_own_spelling_says_so(lab, monkeypatch):
    """A share that turns every name into capitals. MUTATION: no second look at the names - red."""
    src, dst = _notes(lab, monkeypatch, "file")
    _ignores_case(monkeypatch)
    listdir = os.listdir
    monkeypatch.setattr(path_jail.os, "listdir", lambda p: [n.upper() for n in listdir(p)])
    said = _move(src, dst)
    assert "Error: " in said and "its own spelling" in said, said


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="permissions of a normal POSIX account")
@pytest.mark.parametrize("side", ["one", "two"])
def test_a_folder_that_cannot_be_listed_is_refused(lab, side):
    if not path_jail._DIR_FD:
        pytest.skip("no folder is opened there")
    (lab.two / "b.txt").write_bytes(b"x")
    folder = getattr(lab, side)
    folder.chmod(0o311)
    try:
        said = _move(lab.one / "a.txt", lab.two / "z.txt")
    finally:
        folder.chmod(0o755)
    assert "Error: " in said and (lab.one / "a.txt").read_bytes() == b"mine", said


def test_a_move_asks_about_protected_places_for_every_entry(lab, monkeypatch):
    """A file becomes a folder after it was looked at. MUTATION: `_protected_below` asked only when
    the source looks like a folder - red."""
    from vaf.tools import filesystem
    asked, real = [], path_jail._protected_below
    monkeypatch.setattr(filesystem, "_protected_below", lambda p: (asked.append(p), real(p))[1])
    assert _move(lab.one / "a.txt", lab.two).startswith("Moved ")
    assert asked == [str(lab.one / "a.txt"), str(lab.two / "a.txt")]


# -- a folder that is replaced ----------------------------------------------------------------

@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize("side", ["source", "target"])
def test_a_standing_link_is_no_place_to_move_from_or_to(lab, role, side):
    """The link itself can be moved by who may. MUTATION: `place_allowed` for one side only - red."""
    link = lab.one.with_name("way")
    _link(link, lab.other)
    before = _tree(lab.home)
    said = (_move(link / "a.txt", lab.two / "x.txt", role) if side == "source"
            else _move(lab.one / "a.txt", link / "new" / "x.txt", role))
    assert said.startswith("Source Error: " if side == "source" else "Dest Error: "), said
    assert "cafe1234" not in said and _tree(lab.home) == before
    if role == "admin":
        assert _move(link, lab.two / "way", role).startswith("Moved ")
        assert (lab.two / "way").is_symlink()


STEPS = ["asked", "named", "judged", "made", "held", "last", "copied", "removed"]


@pytest.mark.parametrize("below", ["", "new/deeper"], ids=["there", "missing"])
@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("side", ["one", "two"], ids=["source", "target"])
@pytest.mark.parametrize("role", ["user", "admin"])
def test_a_move_keeps_to_both_judged_folders(lab, monkeypatch, disks, role, side, step, below):
    """The folder becomes a link right before or after a step of the move. What was moved is in one
    of the account's own folders afterwards, whole.

    MUTATION, one each - red: ``shutil.move`` in `MoveFileTool.run`; the source's or the target's
    folder by path without ``expect_folder`` in `move_below`; ``os.makedirs`` for the missing
    folders; `place_for_write` asked again in it; `folder_error` as `describe_error`; no question
    after a copy whether the folder is still the target."""
    from vaf.tools import filesystem
    folder, before = getattr(lab, side), _tree(lab.other)

    def swap():
        if not folder.is_symlink():
            folder.rename(folder.with_name("moved"))
            _link(folder, lab.other)

    def around(module, name, first, only=lambda *a: True):
        real = getattr(module, name)

        def wrapped(*args, **kwargs):
            if first and only(*args):
                swap()
            answer = real(*args, **kwargs)
            if not first and only(*args):
                swap()
            return answer
        monkeypatch.setattr(module, name, wrapped)
    if step == "asked":
        around(filesystem, "place_for_write", True)
    elif step == "named":
        around(filesystem, "place_allowed", False)
    elif step == "judged":
        around(filesystem, "move_below", True)
    elif step == "made":
        around(path_jail, "make_folder", False)
    elif step == "held":
        around(path_jail, "_entry_stat", False)
    elif step == "last":
        # Between the last question and the rename lies the named boundary of a host without handles.
        around(*(path_jail.os, "replace") if path_jail._DIR_FD else (path_jail, "_put_entry"), True)
    elif step == "copied":
        around(path_jail, "_copy_entry", False)
        around(path_jail, "_copy_by_path", False)
    else:
        around(path_jail, "remove_below", True, lambda _f, name, *a: name == "a.txt")
    said = _move(lab.one / "a.txt", lab.two / below / "b.txt", role)
    if disks == "one disk" and step in ("copied", "removed"):
        assert said.startswith("Moved ") and not folder.is_symlink()
        return
    assert folder.is_symlink()
    assert _tree(lab.other) == before, said
    assert "cafe1234" not in said
    kept = [p for p in lab.account.rglob("*") if p.is_file() and p.read_bytes() == b"mine"]
    assert kept, said
    # Without handles a folder that was renamed away meanwhile is out of reach for the cleanup.
    assert not path_jail._DIR_FD or not list(lab.account.rglob("vaf_*")), said
    if step == "copied" and side == "two":      # it would lie where nobody looks for it
        assert not said.startswith("Moved "), said
    if not said.startswith("Moved "):
        where = lab.one if side == "two" else lab.account / "moved"
        assert (where / "a.txt").read_bytes() == b"mine", said
        assert len(kept) == 1 or not path_jail._DIR_FD or "the copy is complete" in said


# -- another file system -----------------------------------------------------------------------

def _album(lab):
    """A folder with everything a folder can hold."""
    top = lab.one / "album"
    (top / "deep" / "er").mkdir(parents=True)
    (top / "empty").mkdir()
    for path, data, mode in ((top / "plan.txt", b"plan\n", 0o755), (top / "deep" / "note", b"n", 0o640),
                             (top / "deep" / "er" / "big", os.urandom(3_000_000), 0o600)):
        path.write_bytes(data)
        path.chmod(mode)
    _link(top / "to a file", "plan.txt")
    _link(top / "to a folder", "deep")
    _link(top / "to nothing", "gone")
    _link(top / "out", lab.other)
    for number, path in enumerate(sorted(top.rglob("*"), reverse=True)):
        if not path.is_symlink():
            os.utime(path, ns=(MTIME + number, MTIME - number * 1_000_000_000))
    (top / "empty").chmod(0o711)
    os.utime(top, ns=(MTIME, MTIME))
    return top


def _times(folder):
    return {p.relative_to(folder).as_posix(): p.lstat().st_mtime_ns // 1000
            for p in [folder, *folder.rglob("*")]
            if not p.is_symlink() or os.utime in os.supports_follow_symlinks}


def test_extended_attributes_go_with_a_move_to_another_disk(lab, monkeypatch):
    """Where a file came from is one. MUTATION: `os.setxattr` left out - red."""
    src = lab.one / "a.txt"
    try:
        os.setxattr(src, "user.xdg.origin.url", b"https://example.com/a.txt")
    except (AttributeError, OSError):
        pytest.skip("no extended attributes here")
    _another_disk(monkeypatch)
    assert _move(src, lab.two / "b.txt").startswith("Moved ")
    assert os.getxattr(lab.two / "b.txt", "user.xdg.origin.url") == b"https://example.com/a.txt"


def test_a_copy_of_somebody_elses_program_runs_as_nobody_else(lab, monkeypatch):
    """The set-user bit of another user's file is not put on this user's copy; an own file keeps
    it. MUTATION: the permissions taken over whole - red."""
    if not path_jail._DIR_FD:
        pytest.skip("Windows has no such bit")
    src = lab.one / "a.txt"
    _another_disk(monkeypatch)
    for uid, mode in ((os.geteuid(), 0o4755), (os.geteuid() + 1, 0o755)):
        src.write_bytes(b"mine")
        src.chmod(0o4755)
        if not src.stat().st_mode & 0o4000:
            pytest.skip("no set-user bit here")
        with monkeypatch.context() as mp:
            real = path_jail._copy_attributes

            def as_of(a, b, info):
                real(a, b, SimpleNamespace(st_uid=uid, st_mode=info.st_mode,
                                           st_atime_ns=info.st_atime_ns, st_mtime_ns=info.st_mtime_ns))
            mp.setattr(path_jail, "_copy_attributes", as_of)
            assert _move(src, lab.two / "b.txt").startswith("Moved ")
        assert stat.S_IMODE((lab.two / "b.txt").stat().st_mode) == mode


def test_a_single_file_that_changes_is_not_moved(lab, monkeypatch):
    """MUTATION: `_unchanged` left out, one for each way of copying - red."""
    src, real = lab.one / "a.txt", shutil.copyfileobj

    def then_more(old, new, *args):
        real(old, new, *args)
        with open(src, "ab") as f:
            f.write(b" and more")
    monkeypatch.setattr(shutil, "copyfileobj", then_more)

    def copy2(old, new, **_kwargs):
        with open(old, "rb") as a, open(new, "wb") as b:
            then_more(a, b)
    monkeypatch.setattr(shutil, "copy2", copy2)
    _another_disk(monkeypatch)
    said = _move(src, lab.two / "b.txt")
    assert "changed while it was moved" in said and src.read_bytes() == b"mine and more"
    assert os.listdir(lab.two) == []


def test_a_source_that_could_not_be_removed_is_not_copied(lab, monkeypatch):
    """The source's own folder is asked before the copy. MUTATION: that question left out - red."""
    if not path_jail._DIR_FD or os.geteuid() == 0:
        pytest.skip("permissions of this kind are the handles' lane")
    _another_disk(monkeypatch)
    lab.one.chmod(0o555)
    try:
        said = _move(lab.one / "a.txt", lab.two / "b.txt")
    finally:
        lab.one.chmod(0o755)
    assert said.startswith("Error: ") and "the copy is complete" not in said, said
    assert os.listdir(lab.two) == [] and (lab.one / "a.txt").read_bytes() == b"mine"


@pytest.mark.parametrize("kind", ["file", "link", "folder"])
def test_a_move_to_another_disk_keeps_everything(lab, monkeypatch, kind):
    """MUTATION, one each - red: no permissions; no times; a folder's times before its content;
    links left out or followed."""
    src = _album(lab)
    if kind != "folder":
        src = src / {"file": "plan.txt", "link": "to a folder"}[kind]
    crossed = _another_disk(monkeypatch)
    holder = lab.one / "holder"
    holder.mkdir()
    wanted, theirs = (_tree(src.parent), _tree(lab.other))
    times = _times(src) if kind == "folder" else src.lstat().st_mtime_ns // 1000
    if kind == "link" and not path_jail._DIR_FD:
        times = None                                # as `shutil.move`: a link's own time is not kept
    assert _move(src, lab.two / "new" / src.name, "admin").startswith("Moved ")
    assert crossed and not os.path.lexists(src) and _tree(lab.other) == theirs
    there = lab.two / "new" / src.name
    found = _tree(there.parent)
    assert found == {k: v for k, v in wanted.items() if k.split("/")[0] == src.name}
    if kind == "folder":
        assert _times(there) == times
    elif times is not None:
        assert there.lstat().st_mtime_ns // 1000 == times


@pytest.mark.skipif(os.name == "nt", reason="POSIX names and permissions")
@pytest.mark.parametrize("why", ["full disk", "a pipe in it", "a file that cannot be read",
                                 "a folder that cannot be emptied", "the last step", "a taken name",
                                 "a file that changes", "a folder over a file"])
def test_a_move_to_another_disk_is_complete_or_nothing(lab, monkeypatch, why):
    """MUTATION, one each - red: the temporary copy kept; the source removed before the copy is in
    place; no question whether a folder can be emptied; `_unchanged` left out."""
    if not path_jail._DIR_FD and why in ("a folder that cannot be emptied",):
        pytest.skip("permissions of this kind are the handles' lane")
    if why.startswith("a f") and "cannot" in why and os.geteuid() == 0:
        pytest.skip("root reads and empties everything")
    top = _album(lab)
    dst = lab.two / "new" / "album"
    if why == "a pipe in it":
        os.mkfifo(top / "deep" / "er" / "pipe")
    elif why == "a file that cannot be read":
        (top / "deep" / "note").chmod(0)
    elif why == "a folder that cannot be emptied":
        (top / "deep").chmod(0o555)
    elif why == "a taken name":
        (lab.two / "album").mkdir()
        dst = lab.two
    elif why == "a folder over a file":
        dst = _file(lab.two / "f.txt", b"old")
    before = {k: v for k, v in _listing(lab.account).items()}
    _another_disk(monkeypatch)
    real, copied = shutil.copyfileobj, []
    big = (top / "deep" / "er" / "big").stat()

    def copy(old, new, *args):
        copied.append(1)
        if why == "full disk" and len(copied) == 2:
            new.write(b"half")
            raise OSError(errno.ENOSPC, "No space left on device")
        real(old, new, *args)
        if why == "a file that changes" and os.path.samestat(os.fstat(old.fileno()), big):
            with open(top / "deep" / "er" / "big", "ab") as f:
                f.write(b"more")
    if why in ("full disk", "a file that changes") and not path_jail._DIR_FD:
        def copy2(src, dst, **kwargs):              # what `copytree` calls for each file
            with open(src, "rb") as old, open(dst, "wb") as new:
                copy(old, new)
        monkeypatch.setattr(shutil, "copy2", copy2)
        monkeypatch.setitem(shutil.copytree.__kwdefaults__ or {}, "copy_function", copy2)
        if why == "a file that changes":
            pytest.skip("a tree is copied by its path there, see the named boundary")
        monkeypatch.setattr(shutil.copytree, "__defaults__", (True, None, copy2, False, False))
    else:
        monkeypatch.setattr(shutil, "copyfileobj", copy)
    if why == "the last step":
        def wrap(put):
            def refused(src, dst, **kwargs):
                if os.path.basename(os.fspath(src)).startswith("vaf_"):
                    raise OSError(errno.EIO, "Input/output error")
                return put(src, dst, **kwargs)
            return refused
        _each_rename(monkeypatch, wrap)
    try:
        said = _move(top, dst, "admin")
        monkeypatch.undo()
        if why == "a file that changes":
            assert (top / "deep" / "er" / "big").read_bytes().endswith(b"more")
            before.pop("one/album/deep/er/big")
        after = _listing(lab.account)
        after = {k: v for k, v in after.items() if k in before or "big" not in k}
        assert "Error: " in said and after == before, said
    finally:
        (top / "deep").chmod(0o755)


def _listing(folder):
    out = {}
    for here, dirs, names in os.walk(folder):
        for name in dirs + names:
            path = Path(here) / name
            info = path.lstat()
            readable = stat.S_ISREG(info.st_mode) and info.st_mode & 0o400
            out[path.relative_to(folder).as_posix()] = (
                info.st_mode, info.st_ino, path.read_bytes() if readable else None)
    return out


def test_an_original_that_cannot_be_removed_is_said(lab, monkeypatch):
    """The copy is complete by then and stays. MUTATION: the copy removed again when the removal
    fails, or "Moved" said - red."""
    _another_disk(monkeypatch)

    def refused(*_a, **_k):
        raise PermissionError(errno.EACCES, "Permission denied")
    monkeypatch.setattr(path_jail, "remove_below", refused)
    said = _move(lab.one / "a.txt", lab.two / "b.txt")
    assert said.startswith("Error: ") and "the copy is complete, but the original" in said, said
    assert (lab.one / "a.txt").read_bytes() == (lab.two / "b.txt").read_bytes() == b"mine"


def test_another_file_in_the_place_of_the_original_stays(lab, monkeypatch):
    """MUTATION: no comparison with the source that was copied before the removal - red."""
    _another_disk(monkeypatch)
    real, src = path_jail._put_entry, lab.one / "a.txt"

    def then_another(*args):
        real(*args)
        src.rename(lab.one / "kept.txt")
        src.write_bytes(b"newer")
    monkeypatch.setattr(path_jail, "_put_entry", then_another)
    said = _move(src, lab.two / "b.txt")
    assert "could not be removed: another file or folder is at that name now" in said, said
    assert src.read_bytes() == b"newer"


def _then_swapped(lab, monkeypatch, name, folder, make, first=False):
    """Around the function ``name`` another ORDINARY folder takes the place of ``folder``."""
    real = getattr(path_jail, name)

    def swap():
        if not folder.with_name("moved").exists():
            folder.rename(folder.with_name("moved"))
            folder.mkdir()
            make(folder)

    def wrapped(*args, **kwargs):
        if first:
            swap()
        answer = real(*args, **kwargs)
        swap()
        return answer
    monkeypatch.setattr(path_jail, name, wrapped)


@pytest.mark.parametrize("when", ["copied", "removed"])
@pytest.mark.parametrize("kind", ["file", "folder"])
def test_the_original_is_removed_from_the_folder_it_was_copied_from(lab, monkeypatch, kind, when):
    """Another folder with an entry of the same name is in the source's place after the copy, or
    right before the removal. MUTATION, one each - red: no `_still_held` for the source; the
    removal without the handle that is held."""
    if when == "removed" and not path_jail._DIR_FD:
        pytest.skip("between the last question and the removal lies the named boundary there")
    _another_disk(monkeypatch)
    entry = "a.txt" if kind == "file" else "album"
    if kind == "folder":
        _file(lab.one / "album" / "a.txt", b"mine")

    def make(folder):
        _file(folder / entry if kind == "file" else folder / entry / "a.txt", b"newer")
    if when == "removed":
        _then_swapped(lab, monkeypatch, "remove_below", lab.one, make, first=True)
    else:
        for name in ("_copy_entry", "_copy_by_path"):
            _then_swapped(lab, monkeypatch, name, lab.one, make)
    said = _move(lab.one / entry, lab.two / entry)
    old, new, copy = (p / entry / ("" if kind == "file" else "a.txt")
                      for p in (lab.account / "moved", lab.one, lab.two))
    assert new.read_bytes() == b"newer" and copy.read_bytes() == b"mine", said
    if when == "copied":
        assert "the copy is complete, but the original could not be removed: the folder of" in said \
            or not path_jail._DIR_FD and "could not be removed" in said, said
        assert old.read_bytes() == b"mine"
    else:
        assert said.startswith("Moved ") and not old.exists(), said


def test_a_copy_that_is_not_used_is_removed_where_it_was_made(lab, monkeypatch):
    """MUTATION: `_discard_entry` by the folder's path - red."""
    if not path_jail._DIR_FD:
        pytest.skip("needs folder handles")
    _another_disk(monkeypatch)
    _file(lab.one / "album" / "deep" / "a.txt", b"mine")
    _then_swapped(lab, monkeypatch, "_copy_entry", lab.two, lambda folder: None)
    said = _move(lab.one / "album", lab.two / "album")
    assert said.startswith("Error: ") and "copy is complete" not in said, said
    assert (lab.one / "album" / "deep" / "a.txt").read_bytes() == b"mine"
    assert not list(lab.account.rglob("vaf_*")) and not list(lab.two.iterdir())


def test_what_changes_after_its_copy_stays(lab, monkeypatch):
    """MUTATION, one each - red: `remove_below` without what was copied; only files asked about; no
    size and time of change in `_version`."""
    if not path_jail._DIR_FD:
        pytest.skip("a tree is removed by its path there, see the named boundary")
    _another_disk(monkeypatch)
    top, real = lab.one / "album", path_jail._copy_entry
    for name in ("a", "deep/b", "deep/c"):
        _file(top / name, b"v1")
    _link(top / "way", "a")

    def then_changed(*args):
        answer = real(*args)
        (top / "deep" / "b").write_bytes(b"v2 longer")
        (top / "new").write_bytes(b"new")
        (top / "empty").mkdir()
        return answer
    monkeypatch.setattr(path_jail, "_copy_entry", then_changed)
    said = _move(top, lab.two / "album")
    assert "the copy is complete, but the original could not be removed" in said, said
    assert "is new or changed while it was moved, and stays" in said, said
    assert {k for k in _tree(top)} == {"deep", "deep/b", "new", "empty"}
    assert (top / "deep" / "b").read_bytes() == b"v2 longer"
    assert {k for k in _tree(lab.two / "album")} == {"a", "way", "deep", "deep/b", "deep/c"}


def test_a_file_that_changes_after_its_copy_stays(lab, monkeypatch):
    """Both ways of copying. MUTATION: `_unchanged` before the removal left out - red without
    handles, where nothing else asks."""
    _another_disk(monkeypatch)
    real, src = path_jail._put_entry, lab.one / "a.txt"

    def then_edited(*args):
        real(*args)
        src.write_bytes(b"v2 longer")
    monkeypatch.setattr(path_jail, "_put_entry", then_edited)
    said = _move(src, lab.two / "b.txt")
    assert "could not be removed: a.txt changed while it was moved" in said, said
    assert src.read_bytes() == b"v2 longer" and (lab.two / "b.txt").read_bytes() == b"mine"


@pytest.mark.parametrize("kind", ["file", "in a folder", "folder"])
def test_what_was_not_read_is_not_removed(lab, monkeypatch, kind):
    """Another entry has the name only while it is copied, and the original is back afterwards: it
    stays. MUTATION, one each - red: what was copied noted from the name; no comparison with the
    entry that was to be moved."""
    if not path_jail._DIR_FD:
        pytest.skip("between a look and a copy by path lies the named boundary there")
    _another_disk(monkeypatch)
    top = lab.one / "album"
    page = lab.one / "a.txt" if kind == "file" else _file(top / "deep" / "a.txt", b"mine")
    entry = top / "deep" if kind == "folder" else page
    other = _file(lab.one / "other" / "a.txt", b"another")
    other = other.parent if kind == "folder" else other
    aside, real, real_open = lab.one / "aside", path_jail._copy_file, os.open

    def there():
        entry.rename(aside)
        other.rename(entry)

    def back():
        entry.rename(other)
        aside.rename(entry)

    def copy_file(*args):
        there()
        try:
            return real(*args)
        finally:
            back()

    def opened(path, *args, **kwargs):
        if path != "deep" or other.parent != lab.one or not other.exists():
            return real_open(path, *args, **kwargs)
        there()
        try:
            return real_open(path, *args, **kwargs)
        finally:
            back()
            monkeypatch.setattr(path_jail.os, "open", real_open)
    if kind == "folder":
        monkeypatch.setattr(path_jail.os, "open", opened)
    else:
        monkeypatch.setattr(path_jail, "_copy_file", copy_file)
    said = _move(page if kind == "file" else top, lab.two / "there")
    copy = lab.two / "there"
    assert said.startswith("Error: ") and page.read_bytes() == b"mine", said
    if kind == "file":
        assert "changed while it was moved" in said and not os.path.lexists(copy), said
    else:
        assert f"{entry.name} is new or changed while it was moved, and stays" in said, said
        assert (copy / "deep" / "a.txt").read_bytes() == b"another"


@pytest.mark.parametrize("error", [errno.ENOSPC, errno.EIO, errno.EPERM, errno.EOPNOTSUPP],
                         ids=["full", "broken", "not allowed", "not supported"])
@pytest.mark.parametrize("call", ["listxattr", "setxattr", "fchmod", "utime", "utime of a link"])
def test_only_what_the_other_disk_does_not_have_is_left_out(lab, monkeypatch, call, error):
    """MUTATION, one each - red: an `OSError` passed over in any of the four places; "not
    supported" raised."""
    if not path_jail._DIR_FD or not hasattr(os, "listxattr") and "xattr" in call:
        pytest.skip("no such call here")
    _another_disk(monkeypatch)
    src = lab.one / "a.txt"
    if call == "utime of a link":
        src.unlink()
        _link(src, "gone")
    called = call.split()[0]

    def fails(*_a, **_k):
        raise OSError(error, os.strerror(error))
    if call == "setxattr":
        monkeypatch.setattr(path_jail.os, "listxattr", lambda *a: ["user.a"])
        monkeypatch.setattr(path_jail.os, "getxattr", lambda *a: b"1")
    monkeypatch.setattr(path_jail.os, called, fails)
    said = _move(src, lab.two / "b.txt")
    if error in (errno.EPERM, errno.EOPNOTSUPP):
        assert said.startswith("Moved ") and not os.path.lexists(src), said
    else:
        assert os.strerror(error) in said and os.path.lexists(src), said
        assert os.listdir(lab.two) == []


@pytest.mark.skipif(not path_jail._DIR_FD, reason="needs folder handles")
def test_a_deep_tree_is_moved_whole_or_not_at_all(lab, monkeypatch):
    """Two handles a level while it is copied, one while it is removed: what could be copied can
    be removed. Room for 200 handles, so 250 levels do not fit and their path is still one macOS
    takes (1024 characters)."""
    if not path_jail._DIR_FD:
        pytest.skip("needs folder handles")
    _another_disk(monkeypatch)
    top = lab.one / "top"
    for levels, words in ((60, "Moved "), (250, "Error: ")):
        path_jail.make_folder(str(top) + "/d" * levels)
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        used = os.open(os.devnull, os.O_RDONLY)   # the next free number
        os.close(used)
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(used + 200, hard), hard))
        try:
            said = _move(top, lab.two / "top", "admin")
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        assert said.startswith(words), said
        assert os.path.isdir((lab.two if words == "Moved " else lab.one) / "top")
        assert sorted(os.listdir(lab.two)) == (["top"] if words == "Moved " else [])
        path_jail.remove_below(lab.two if words == "Moved " else lab.one, "top")


def test_a_move_across_two_disks_does_not_grow_with_the_square(lab, monkeypatch):
    """Counted: opened folders and files, for a tree of twice the depth and twice the files."""
    if not path_jail._DIR_FD:
        pytest.skip("needs folder handles")
    _another_disk(monkeypatch)
    counts = []
    for levels in (50, 100):
        top = lab.one / f"t{levels}"
        path_jail.make_folder(str(top) + "/d" * levels)
        here = top
        for _ in range(levels):
            (here / "f").write_bytes(b"x")
            here = here / "d"
        opened, real = [], os.open
        with monkeypatch.context() as mp:
            mp.setattr(path_jail.os, "open", lambda *a, **k: (opened.append(1), real(*a, **k))[1])
            assert _move(top, lab.two).startswith("Moved ")
        counts.append(len(opened))
    assert counts[1] < counts[0] * 2.2, counts


# -- random trees against shutil.move -------------------------------------------------------------

def _random_tree(rnd, root):
    folders, names = [root], [f"n{i}" for i in range(6)]
    for _ in range(rnd.randint(2, 9)):
        path = rnd.choice(folders) / rnd.choice(names)
        if os.path.lexists(path):
            continue
        kind = rnd.random()
        if kind < 0.4:
            path.mkdir()
            folders.append(path)
        elif kind < 0.7:
            path.write_bytes(rnd.randbytes(rnd.randint(0, 40)))
            path.chmod(rnd.choice((0o600, 0o644, 0o755)))
        else:
            os.symlink(rnd.choice(("n0", "n1/n2", "gone", ".", "..", "../n1", "loop", "/")), path)
    everything = [p for p in root.rglob("*")]
    ends = [f / rnd.choice(names) for f in folders]
    src = rnd.choice(everything) if everything and rnd.random() < 0.9 else rnd.choice(ends)
    folder = rnd.choice(folders)
    if rnd.random() < 0.3:
        folder = folder / "new" / "er"
    return src, folder / rnd.choice(names)


def fuzz_moves(base, cases, seed):
    """``(moved, mismatches)`` of `move_below` against ``shutil.move`` on a copy of the tree, half
    of the cases as between two disks. Named differences: a missing folder is made for a file too,
    and a folder is never moved into one that is there (`replace` is what the caller decides)."""
    rnd, moved, wrong = random.Random(seed), 0, []
    names = ("replace", "rename")
    reals = {name: getattr(os, name) for name in names}
    for case in range(cases):
        one, two = base / "a", base / "b"
        one.mkdir(parents=True)
        src, dst = _random_tree(rnd, one)
        shutil.copytree(one, two, symlinks=True)
        before = _tree(one)
        cross = rnd.random() < 0.5
        their_src, their_dst = (two / p.relative_to(one) for p in (src, dst))
        # Neither side follows a link on the way: the callers hand over real folders.
        ordinary = all(os.path.realpath(p.parent) == str(p.parent) for p in (src, dst))
        inside = src != dst and dst.is_relative_to(src) and src.is_dir() and not src.is_symlink()
        into = dst.is_dir()             # there `shutil.move` puts the entry below the folder
        replace = not dst.is_dir() or dst.is_symlink()

        def disks(real):
            def rename(a, b, **kwargs):
                # An entry is never on another disk than itself.
                if cross and src != dst and not os.path.basename(os.fspath(a)).startswith("vaf_"):
                    raise OSError(errno.EXDEV, "x")
                return real(a, b, **kwargs)
            return rename
        try:
            if inside:
                raise PathEscape("the caller's question")
            for name in names:
                setattr(path_jail.os, name, disks(reals[name]))
            move_below(src.parent, src.name, dst.parent, dst.name, replace=replace)
            ours = True
        except (OSError, PathEscape):
            ours = False
        finally:
            for name in names:
                setattr(path_jail.os, name, reals[name])
        after = _tree(one)
        if not ours:
            if after != before:
                wrong.append((case, "a refusal changed the tree", src, dst))
        elif not ordinary:
            wrong.append((case, "a link on the way was followed", src, dst))
        else:
            moved += 1
        if ordinary and not into:
            try:
                if os.path.lexists(their_src) and not inside:
                    their_dst.parent.mkdir(parents=True, exist_ok=True)
                os.rename(their_src, their_dst) if cross is None else shutil.move(their_src, their_dst)
                theirs = True
            except (OSError, shutil.Error):
                theirs = False
            if theirs != ours or (ours and _tree(two) != after):
                wrong.append((case, f"ours {ours}, shutil {theirs}, cross {cross}", src, dst))
        for path in (one, two):
            shutil.rmtree(path)
    return moved, wrong


@pytest.mark.skipif(os.name == "nt", reason="the other side of the comparison is POSIX's")
@pytest.mark.parametrize("handles", [True, False], ids=["handles", "by path"])
def test_random_trees_move_as_with_shutil(tmp_path, monkeypatch, handles):
    """300 seeded trees. MUTATION: a link followed in `_copy_entry`; the copy put in place without
    the source removed - red."""
    monkeypatch.setattr(path_jail, "_DIR_FD", handles and path_jail._DIR_FD)
    moved, wrong = fuzz_moves(Path(os.path.realpath(tmp_path)) / "fuzz", 300, 966)
    assert wrong == [] and moved > 100
