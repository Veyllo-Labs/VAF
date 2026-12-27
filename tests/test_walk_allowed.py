# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A tool that walks a folder judges every entry like a direct read of it.

`vaf.walk_allowed` (vaf/tools/filesystem.py) is that walk, `JudgedWalk`
(vaf/core/path_jail.py) its mechanics. Pinned here: its answers are those of `is_safe_path`
over random trees, shortcuts included; what was judged is what is read, also when an entry is
swapped in between; every tool that walks a folder goes through it; and a new walk in
``vaf/tools`` that does not is refused by name.

Every root lies under ``tmp_path``. Each test names the mutation that turns it red."""
import ast
import contextlib
import io
import os
import random
import tarfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import path_jail
from vaf.core.path_jail import JudgedWalk, PathEscape
from vaf.core.platform import Platform
from vaf.tools import filesystem as fs
from vaf.tools.filesystem import is_safe_path, user_jail, walk_allowed

_REPO = Path(__file__).resolve().parents[1]
ALICE = "ab12cd34-0000-0000-0000-000000000000"
CALLERS = {"account": {"user_scope_id": ALICE, "user_role": "user"},
           "owner": {"user_scope_id": None, "user_role": "admin"}}


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this host makes no links")


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = (tmp_path / "home").resolve()
    (home / "Documents" / "VAF_Projects").mkdir(parents=True)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(home / "Library" / "Application Support"))
    for var in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "xdg-config"))
    monkeypatch.chdir(home)
    Platform.data_dir().mkdir(parents=True, exist_ok=True)
    return home


@pytest.fixture
def project(home):
    """An account's project with an ordinary file, a link inside it, and everything a read of
    its own is refused for: names, and links to VAF's data and to another account."""
    root = home / "Documents" / "VAF_Projects"
    mine, other = root / "ab12cd34" / "site", root / "cafe1234" / "site"
    for folder in (mine / "src", mine / "docs", mine / "node_modules", other):
        folder.mkdir(parents=True)
    (mine / "app.py").write_text("INSIDE = 1\n")
    (other / "other_file.py").write_text("OTHER_TEXT = 1\n")
    (Platform.data_dir() / "state_file.py").write_text("STATE_TEXT = 1\n")
    (mine / ".env").write_text("NAMED_TEXT = 1\n")
    (mine / "id_rsa").write_text("NAMED_TEXT = 1\n")
    (mine / "node_modules" / "module_file.py").write_text("NAMED_TEXT = 1\n")
    _link(mine / "src" / "alias.py", mine / "app.py")
    _link(mine / "to_state.py", Platform.data_dir() / "state_file.py")
    _link(mine / "README.md", Platform.data_dir() / "state_file.py")
    _link(mine / "main.py", Platform.data_dir() / "state_file.py")
    _link(mine / "to_other.py", other / "other_file.py")
    _link(mine / "to_folder", other)
    return mine


def _entries(walk):
    return {e.path: e for _here, dirs, files in walk for e in dirs + files}


# -- 1. the same answers as is_safe_path ---------------------------------------------------

def _expected(root):
    """What a walk may name, from `is_safe_path` alone: every entry in a folder that is itself
    allowed, down to the first link or refused folder. A link to nothing is not named."""
    def allowed(path):
        if not os.path.exists(path):
            return False
        real = os.path.realpath(path)
        return (is_safe_path(path, read_only=True) == (True, path)
                and is_safe_path(real, read_only=True) == (True, real))
    out, todo = set(), [root]
    while todo:
        here = todo.pop()
        for name in os.listdir(here):
            path = os.path.join(here, name)
            if allowed(path):
                out.add(path)
                if os.path.isdir(path) and not os.path.islink(path):
                    todo.append(path)
    return out


@contextlib.contextmanager
def _jail(info):
    token = fs.set_librarian_scope(info)
    try:
        yield
    finally:
        fs.reset_librarian_scope(token)


NAMES = ["a", "b.py", "src", ".env", ".ENV", ".git", "id_rsa", "node_modules", ".vaf", ".VAF",
         "cafe1234", "ab12cd34", "VAF_Projects", "vaf", "skills", "Windows", "windows",
         "System32", "VAF-BackThisUp.md", "a\\.env", ".ssh", "x ", "...", "Documents", "etc"]


@pytest.mark.parametrize("system", ["this host", "macos", "windows names"])
def test_the_walk_answers_like_is_safe_path_over_random_trees(home, monkeypatch, system):
    """Seeded fuzz, `is_safe_path` asked about every entry as the oracle.

    MUTATION: `_holds_no_place` answers True always - red (VAF's data below the home folder is
    named); leave the projects folder out of its places - red for the last jail. `_plain_name`
    answers True always - red (.env). Leave `one_name` out of
    `_holds_no_place` or the case-folding out of `_plain_name` - red on macos."""
    if system != "this host":
        if os.name == "nt":
            pytest.skip("the simulated rules read this host's own paths, which start with a drive")
        monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: system == "macos"))
        monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: system != "macos"))
    rnd = random.Random(880)
    projects = home / "Documents" / "VAF_Projects"
    data = Platform.data_dir()
    folders = [home, home / "Documents", projects, data, home / ".vaf" / "skills",
               projects / "ab12cd34", projects / "cafe1234"]
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
    made = list(folders)
    for i in range(500):
        parent, name = rnd.choice(folders), rnd.choice([rnd.choice(NAMES), f"n{i}", f"n{i}.py"])
        if os.name == "nt" and ("\\" in name or name != name.rstrip(" .")):
            continue
        path = parent / name
        if os.path.lexists(path):
            continue
        kind = rnd.random()
        if kind < 0.45:
            path.mkdir()
            folders.append(path)
        elif kind < 0.8:
            path.write_text("x")
        else:
            _link(path, rnd.choice([*made, *made, parent / name, parent / name / "x", home / "gone"]))
        made.append(path)
    compared = 0
    jails = [user_jail(c["user_scope_id"], c["user_role"], mode="read") for c in CALLERS.values()]
    # A jail that allows the folder of all accounts still keeps the others out of it.
    jails.append(_jail({"is_admin": False, "uid8": "ab12cd34", "allowed_roots": [projects]}))
    for jail in jails:
        with jail:
            for start in rnd.sample(folders, 20) + [home, projects, projects / "ab12cd34"]:
                start = str(start)
                if is_safe_path(start, read_only=True) != (True, start):
                    with pytest.raises(PathEscape):
                        list(walk_allowed(start))
                    continue
                walked = _entries(walk_allowed(start))
                assert set(walked) == _expected(start), start
                compared += len(walked)
    assert compared > 300


def test_a_refused_start_answers_with_the_file_tools_sentence(home):
    """MUTATION: hand JudgedWalk the root without asking is_safe_path - red."""
    with pytest.raises(PathEscape, match="VAF's own data directory"):
        walk_allowed(str(Platform.data_dir()))
    with pytest.raises(PathEscape, match="network share"):
        walk_allowed("//server/share")


class _FollowsNothing:
    """A judge that sees only the text of a path, unlike `is_safe_path`."""
    def __init__(self):
        self.asked = []

    def __call__(self, path):
        self.asked.append(path)
        return "refused" if "cafe1234" in path else ""


def test_both_the_path_and_the_path_without_links_are_judged(project):
    """For a judge that does not resolve by itself, at the start and below it.
    MUTATION: judge the spelled path only (`_refused`, `_judge_target`) - red."""
    other = project.parents[1] / "cafe1234"
    _link(project.parent / "way", other)
    with pytest.raises(PathEscape):
        list(JudgedWalk(project.parent / "way", _FollowsNothing()))
    judge = _FollowsNothing()
    names = {e.name for e in _entries(JudgedWalk(project, judge)).values()}
    assert "app.py" in names and "to_other.py" not in names and "to_folder" not in names
    (project.parents[1] / "alias").mkdir()
    _link(project.parents[1] / "alias" / "in", project)
    judge = _FollowsNothing()
    list(JudgedWalk(project.parents[1] / "alias" / "in", judge))
    for name in ("app.py", "id_rsa"):
        assert {str(project.parents[1] / "alias" / "in" / name), str(project / name)} <= set(judge.asked)


# -- 1b. links that do not end cost nothing ------------------------------------------------------

def _loops(folder: Path, shape: str) -> int:
    """Links that lead nowhere, and how many: one into itself, four in a circle, a chain longer
    than any system call follows, and the last two behind a name that does not exist, where the
    kernel stops at once and a resolver goes on."""
    gone = os.path.join("no-such-folder", "..", "")
    make = {
        "itself": (1, lambda i: f"l{i}/b"), "circle": (4, lambda i: f"l{(i + 1) % 4}/x"),
        "chain": (300, lambda i: f"l{i + 1}"),
        "circle behind nothing": (4, lambda i: f"{gone}l{(i + 1) % 4}/x"),
        "chain behind nothing": (300, lambda i: f"{gone}l{i + 1}"),
    }[shape]
    for i in range(make[0]):
        try:
            (folder / f"l{i}").symlink_to(make[1](i))
        except (OSError, NotImplementedError):
            pytest.skip("this host makes no links")
    (folder / f"l{make[0]}").write_text("end")
    return make[0]


SHAPES = ["itself", "circle", "chain", "circle behind nothing", "chain behind nothing"]


@pytest.fixture
def followed(monkeypatch):
    """How many links Python follows itself, whatever the machine's speed."""
    count, real = [0], os.readlink

    def readlink(path, **kw):
        count[0] += 1
        return real(path, **kw)
    monkeypatch.setattr(os, "readlink", readlink)
    return count


@pytest.mark.skipif(os.name == "nt", reason="Windows resolves links in the system, with its own limit")
@pytest.mark.parametrize("read_only", [True, False])
@pytest.mark.parametrize("shape", SHAPES)
def test_one_path_of_links_without_an_end_is_refused_at_once(home, followed, shape, read_only):
    """For a read and a write, for the link and for a name below it. MUTATION: resolve before
    asking (`links_without_end`) - red, by the count and for a loop by the answer."""
    folder = home / "Documents" / "x"
    folder.mkdir()
    _loops(folder, shape)
    for path in (folder / "l0", folder / "l0" / "new.txt"):
        followed[0] = 0
        ok, answer = is_safe_path(str(path), read_only=read_only)
        assert not ok and "links that have no end" in answer
        assert followed[0] <= 130        # about three for each of the forty links it counts


@pytest.mark.parametrize("shape", ["itself", "circle"])
def test_a_path_that_never_resolves_is_not_asked_again_and_again(home, monkeypatch, shape):
    """The second wall, for a circle that closes after the first look, and for a system that
    names it with another error. MUTATION: ask the rule about every new spelling - red."""
    folder = home / "Documents" / "x"
    folder.mkdir()
    _loops(folder, shape)
    monkeypatch.setattr(path_jail, "links_without_end", lambda _path: False)
    asked, real = [0], fs.is_safe_path

    def counted(*args, **kw):
        asked[0] += 1
        assert asked[0] < 5
        return real(*args, **kw)
    monkeypatch.setattr(fs, "is_safe_path", counted)
    counted(str(folder / "l0"), read_only=True)
    assert asked[0] < 5


def test_a_link_below_a_start_spelled_through_a_link_is_judged_whole(home):
    """A folder of skills may be read, also under another name; a link in it is a question of
    its own. MUTATION: judge such a link by its last name - red."""
    skill = home / ".vaf" / "skills" / "one"
    skill.mkdir(parents=True)
    (home / "Documents" / "x").mkdir()
    _link(skill / "out", home / "Documents" / "x")
    (home / "Documents" / "y").mkdir()
    way = home / "Documents" / "y" / ".vaf"
    _link(way, skill)
    if is_safe_path(str(way), read_only=True)[0]:
        assert set(_entries(walk_allowed(str(way)))) == _expected(str(way)) == set()


@pytest.mark.skipif(os.name == "nt", reason="Windows resolves links in the system, with its own limit")
@pytest.mark.parametrize("shape", SHAPES)
def test_a_folder_of_links_without_an_end_is_walked_at_once(home, followed, shape):
    """MUTATION: resolve a link before the kernel is asked (`_linked`) - red."""
    folder = home / "Documents" / "x"
    folder.mkdir()
    made = _loops(folder, shape)
    walk = walk_allowed(str(folder))
    names = {e.name for e in _entries(walk).values()}
    assert f"l{made}" in names and "l0" not in names
    assert walk.left_out == made + 1 - len(names)
    # Each link is followed forty steps at most, however long the chain is.
    assert followed[0] <= 130 * made + 41 * 41 * 6


@pytest.mark.skipif(os.name == "nt", reason="Windows resolves links in the system, with its own limit")
def test_links_of_very_long_text_are_refused_before_they_are_resolved(home, monkeypatch):
    """The kernel opens such a chain. A few long links are ordinary enough and stay. A link's
    text holds about a thousand characters here, what macOS allows in one.
    MUTATION: count the links and not their length - red."""
    folder = home / "Documents" / "x"
    (folder / "d").mkdir(parents=True)
    (folder / "end.txt").write_text("x")
    around = "d/../" * 190
    names = ["end.txt"] + [f"l{i}" for i in range(8)]
    for before, name in zip(names, names[1:]):
        (folder / name).symlink_to(around + before)
    assert (folder / "l7").read_text() == "x"
    resolved, real = [], os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, **kw: resolved.append(str(p)) or real(p, **kw))
    assert is_safe_path(str(folder / "l0"), read_only=True)[0]
    resolved.clear()
    ok, answer = is_safe_path(str(folder / "l7"), read_only=True)
    assert not ok and "too long" in answer
    assert not any(p.endswith("l7") for p in resolved)
    names = {e.name for e in _entries(walk_allowed(str(folder))).values()}
    assert names == {"d", "end.txt", "l0", "l1", "l2", "l3"}


def test_many_good_links_ask_the_rule_once_for_their_folder(home, monkeypatch):
    """MUTATION: judge every link whole - red (two or more questions for each)."""
    folder = home / "Documents" / "x"
    folder.mkdir()
    (folder / "end.txt").write_text("x")
    for i in range(200):
        _link(folder / f"l{i}", folder / "end.txt")
    asked, real = [0], fs.is_safe_path

    def counted(*args, **kw):
        asked[0] += 1
        return real(*args, **kw)
    monkeypatch.setattr(fs, "is_safe_path", counted)
    assert len(_entries(walk_allowed(str(folder)))) == 201
    assert asked[0] < 20


def test_what_is_no_folder_is_not_listed_as_an_empty_one(project):
    """MUTATION: leave the kind of the start unasked in `list_allowed` or `open_allowed` - red."""
    with pytest.raises(NotADirectoryError):
        fs.list_allowed(str(project / "app.py"))
    with pytest.raises(FileNotFoundError):
        fs.list_allowed(str(project / "missing"))
    with pytest.raises(PathEscape):
        fs.open_allowed(str(project / "src"))
    with fs.open_allowed(str(project / "app.py")) as fh:
        assert fh.read().startswith(b"INSIDE = 1")
    out = fs.ListFilesTool().run(path=str(project / "missing"), **CALLERS["account"])
    assert "Total files found" not in out


def test_an_entry_that_vanishes_costs_only_itself(project, monkeypatch):
    """MUTATION: let its error end the listing of the folder - red."""
    real = os.scandir

    class Gone:
        def __init__(self, item):
            self.item, self.name = item, item.name

        def __getattr__(self, name):
            if name == "stat" and self.name == "id_rsa.pub":
                raise FileNotFoundError(2, "gone")
            return getattr(self.item, name)

    class Listing:
        def __init__(self, folder):
            self.items = real(folder)

        def __enter__(self):
            return [Gone(i) for i in self.items]

        def __exit__(self, *_exc):
            self.items.close()
    if not path_jail._DIR_FD:
        pytest.skip("stats are read later on this host")
    (project / "id_rsa.pub").write_text("x")
    monkeypatch.setattr(path_jail.os, "scandir", Listing)
    names = {e.name for e in _entries(walk_allowed(str(project), stats=True)).values()}
    assert "app.py" in names and "alias.py" in names and "id_rsa.pub" not in names


def test_a_file_as_the_start_is_that_one_file(project):
    """MUTATION: return nothing for a start that is no folder - red."""
    ((here, dirs, files),) = list(walk_allowed(str(project / "app.py")))
    assert (here, dirs, [f.path for f in files]) == (str(project), [], [str(project / "app.py")])
    assert list(walk_allowed(str(project / "missing.py"))) == []


def test_a_folder_below_one_that_cannot_be_listed_is_walked(project):
    """A home below a folder with search permission only is an ordinary server's.
    MUTATION: open the folder above the start first - red."""
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("needs POSIX permissions that bind this user")
    above = project.parent
    above.chmod(0o311)
    try:
        assert str(project / "app.py") in _entries(walk_allowed(str(project)))
    finally:
        above.chmod(0o755)


# -- 2. what it leaves out, and how it is steered ---------------------------------------------

def test_a_linked_folder_is_named_and_not_entered(project):
    """MUTATION: descend into links too - red (and a link to its own parent never ends)."""
    _link(project / "again", project)
    walk = walk_allowed(str(project))
    walked = _entries(walk)
    assert str(project / "again") in walked and walked[str(project / "again")].is_dir
    assert not any(p.startswith(str(project / "again") + os.sep) for p in walked)
    assert str(project / "src" / "alias.py") in walked


def test_skipped_folders_are_neither_opened_nor_judged(project, monkeypatch):
    """The cost of a large tree: what a search leaves out by name costs nothing.

    MUTATION: ask the judge before `skip` - red. List a skipped folder - red."""
    asked, listed = [], []
    real = os.scandir
    monkeypatch.setattr(path_jail.os, "scandir", lambda f: listed.append(f) or real(f))
    walk = JudgedWalk(project, lambda p: asked.append(p) or "", skip=lambda n: n == "node_modules",
                      wanted=lambda n: n == "app.py")
    names = {e.name for e in _entries(walk).values()}
    assert "app.py" in names and "node_modules" not in names and "id_rsa" not in names
    assert not any("node_modules" in p or "id_rsa" in p for p in asked)
    assert len(listed) == 3                                     # site, src, docs


def test_refused_entries_are_counted_without_their_names(project):
    """MUTATION: do not count a refused link, or count what `wanted` left out - red."""
    walk = walk_allowed(str(project), wanted=lambda name: name.endswith(".py"))
    with user_jail(ALICE, "user", mode="read"):
        list(walk)
    # node_modules, to_state.py, main.py, to_other.py. README.md and .env were not wanted, and
    # neither was the name of the linked folder: a refused link counts by its name alone.
    assert walk.left_out == 4
    note = fs.left_out_note(walk.left_out)
    assert note.startswith("4 entries were not shown") and "to_state" not in note
    assert fs.left_out_note(0) == ""


@pytest.mark.parametrize("name, counted", [("probe", 0), ("probe.py", 1), ("skipped.py", 1)])
def test_the_count_does_not_tell_what_a_refused_link_leads_to(project, name, counted):
    """The same for a folder, a file and nothing. MUTATION: look at the kind of the target
    before it is judged - red."""
    other = project.parents[1] / "cafe1234"
    counts = set()
    for target in (other, other / "site" / "other_file.py", other / "no-such", Platform.data_dir(),
                   Platform.data_dir() / "state_file.py"):
        folder = project / "only"
        folder.mkdir()
        try:
            (folder / name).symlink_to(target)
        except (OSError, NotImplementedError):
            pytest.skip("this host makes no links")
        walk = walk_allowed(str(folder), wanted=lambda n: n.endswith(".py"),
                            skip=lambda n: n == "skipped.py")
        with user_jail(ALICE, "user", mode="read"):
            assert _entries(walk) == {}
        counts.add(walk.left_out)
        (folder / name).unlink()
        folder.rmdir()
    assert counts == {counted}


def test_an_unreadable_folder_reaches_onerror(project, monkeypatch):
    """MUTATION: swallow the OSError without handing it on - red."""
    real = os.scandir
    def broken(folder):
        if broken.count == 1:
            broken.count += 1
            raise PermissionError(13, "no")
        broken.count += 1
        return real(folder)
    broken.count = 0
    monkeypatch.setattr(path_jail.os, "scandir", broken)
    seen = []
    list(walk_allowed(str(project), onerror=seen.append))
    assert [type(e) for e in seen] == [PermissionError]


# -- 3. judging and reading are about one file ------------------------------------------------

@pytest.mark.parametrize("handles", [True, False])
@pytest.mark.parametrize("what", ["the file", "its folder", "a folder above"])
def test_a_file_swapped_for_a_link_after_the_walk_is_not_read(project, monkeypatch, handles, what):
    """Both branches, the Windows one forced here. MUTATION: `JudgedEntry.open` opens the path
    with `open()` - red. Drop ``expect_folder`` there - red for the folders."""
    if handles and not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    monkeypatch.setattr(path_jail, "_DIR_FD", handles)
    other = project.parents[1] / "cafe1234"
    (project / "a" / "b").mkdir(parents=True)
    (project / "a" / "b" / "f.txt").write_text("mine")
    (other / "a" / "b").mkdir(parents=True)
    (other / "a" / "b" / "f.txt").write_text("OTHER_TEXT")
    entry = _entries(walk_allowed(str(project)))[str(project / "a" / "b" / "f.txt")]
    with entry.open() as fh:
        assert fh.read() == b"mine"
    below = {"the file": "a/b/f.txt", "its folder": "a/b", "a folder above": "a"}[what]
    (project / below).rename(project / "gone")
    _link(project / below, other / below)
    with pytest.raises((PathEscape, OSError)):
        entry.open()


@pytest.mark.parametrize("handles", [True, False])
def test_a_folder_swapped_for_a_link_before_it_is_listed_is_not_entered(project, monkeypatch, handles):
    """MUTATION: list the folder by its path without comparing it - red."""
    if handles and not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    monkeypatch.setattr(path_jail, "_DIR_FD", handles)
    other = project.parents[1] / "cafe1234" / "site"
    names, swapped = [], False
    walk = walk_allowed(str(project))
    for _here, dirs, files in walk:
        names += [e.name for e in dirs + files]
        if not swapped:
            (project / "src").rename(project.parent / "src-was")
            _link(project / "src", other)
            swapped = True
    assert "other_file.py" not in names and "alias.py" not in names
    assert walk.left_out


def test_a_stat_does_not_follow_a_swapped_link(project):
    """MUTATION: os.stat(self.path) - red."""
    entry = _entries(walk_allowed(str(project)))[str(project / "app.py")]
    (project / "app.py").unlink()
    _link(project / "app.py", Platform.data_dir() / "state_file.py")
    import stat
    assert stat.S_ISLNK(entry.stat().st_mode)


# -- 4. every tool that walks ------------------------------------------------------------------

def _tar_text(data) -> str:
    out = []
    with tarfile.open(fileobj=io.BytesIO(data) if isinstance(data, bytes) else data) as tar:
        for member in tar.getmembers():
            body = tar.extractfile(member).read().decode() if member.isreg() else ""
            out.append(f"{member.name} {member.linkname} {body}")
    return "\n".join(out)


def _codesearch(project, who, _monkeypatch):
    from vaf.tools.codesearch import CodeSearchTool
    return CodeSearchTool().run(query="= 1", path=str(project), **who)


def _codesearch_from_home(project, who, _monkeypatch):
    from vaf.tools.codesearch import CodeSearchTool
    if who["user_role"] == "user":
        return CodeSearchTool().run(query="= 1", path=str(project), search_type="regex", **who)
    return CodeSearchTool().run(query="= 1", path=str(Path.home()), search_type="regex", **who)


def _linter(project, who, monkeypatch):
    from vaf.tools import linter
    seen = []

    def run(command, cwd, **_kw):
        seen.extend(f"{p} {p.read_text()}" for p in sorted(Path(cwd).rglob("*")) if p.is_file())
        seen.extend(map(str, command))
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(linter.subprocess, "run", run)
    monkeypatch.setattr(linter.LinterTool, "_program", staticmethod(
        lambda name: None if name == "javac" else f"/usr/bin/{name}"))
    out = linter.LinterTool().run(path=str(project), **who)
    return "\n".join([out, *seen])


def _librarian(method, *args):
    def call(project, who, _monkeypatch):
        from vaf.tools.librarian import LibrarianTool
        tool = LibrarianTool()
        with user_jail(who["user_scope_id"], who["user_role"]):
            return getattr(tool, method)(project, *args)
    return call


def _librarian_window(project, who, _monkeypatch):
    from vaf.tools.librarian import LibrarianTool
    tool = LibrarianTool()
    tool.fs_map.build_map = lambda **_kw: {}
    tool._browse_path = str(project)
    with user_jail(who["user_scope_id"], who["user_role"]):
        return repr(tool._build_librarian_state("x")["currentFolder"])


def _run_tests(project, who, _monkeypatch):
    from vaf.tools.sandbox_test_runner import _project_tarball
    with user_jail(who["user_scope_id"], who["user_role"], mode="read"):
        return _tar_text(_project_tarball(str(project))[0])


def _copy_in(project, who, monkeypatch):
    from vaf.core import environments as core
    from vaf.tools import environments as tools
    sent = []
    manager = object.__new__(core.EnvironmentManager)
    manager.get = lambda *_a: SimpleNamespace(container="c")
    manager._ensure_running = manager._touch = lambda _env: None
    monkeypatch.setattr(core.containers, "docker", lambda _a, **kw: sent.append(kw["input"])
                        or SimpleNamespace(returncode=0, stderr=b""))
    monkeypatch.setattr(tools, "_manager", lambda: manager)
    answer = tools.SandboxTransferTool().run(action="copy_in", environment="e",
                                             host_path=str(project), **who)
    return answer + _tar_text(sent[0])


def _ssh(project, who, _monkeypatch):
    from vaf.tools.ssh import SshTool
    with user_jail(who["user_scope_id"], who["user_role"]):
        return _tar_text(SshTool._folder_stream(project, 10_000_000)[0])


def _ftp(project, who, _monkeypatch):
    from vaf.core import ftp
    sent = []
    session = SimpleNamespace(ftp=SimpleNamespace(
        mkd=lambda _p: None,
        storbinary=lambda command, fh, callback=None: sent.append(command + fh.read().decode())))
    with user_jail(who["user_scope_id"], who["user_role"]):
        result = ftp.upload(session, project, "web")
    assert result["left_out"] and result["files"] == len(sent)
    return "\n".join(sent)


def _browser_mirror(project, who, monkeypatch):
    from vaf.core import browser_interactive as bi, session
    sent = []
    monkeypatch.setattr("vaf.core.containers.docker", lambda *_a, **_k: SimpleNamespace(returncode=0))
    monkeypatch.setattr(session, "get_user_projects_root", lambda _scope: project)
    monkeypatch.setattr(bi, "_tar_stream_to_container", lambda _name, tar: sent.append(
        _tar_text(Path(tar).read_bytes())) or 0)
    _sig, paths = bi._sync_workspace_to_container("c", who["user_scope_id"], None)
    return "\n".join(paths + sent)


def _coder_orientation(project, _who, _monkeypatch):
    from vaf.tools.coder import _build_orientation_summary
    return _build_orientation_summary(str(project))


def _coder_goal(project, _who, _monkeypatch):
    from vaf.tools.coder import _verify_task_goal
    seen = []
    _verify_task_goal("x", [], str(project), llm_verify=lambda p: seen.append(p) or "YES")
    return "".join(seen)


def _coder_documents(project, _who, monkeypatch):
    from vaf.tools import coder
    seen = []
    monkeypatch.setattr(coder, "_detect_run_changes", lambda *_a: ["app.py", "to_state.py", "to_other.py"])
    tool = SimpleNamespace(query_llm=lambda messages, **_k: seen.append(messages[0]["content"]))
    coder.CodingAgentTool._run_document_phase(tool, str(project), "")
    return "".join(seen).replace("- to_state.py", "").replace("- to_other.py", "")


def _coder_lint(project, who, monkeypatch):
    """What the coder posts after it wrote a file, with the caller of its run."""
    from vaf.tools import coder, linter
    if not Platform.which("ruff"):
        pytest.skip("ruff is not installed")
    (project / "to_other.py").unlink()
    _link(project / "to_other.py", project.parents[1] / "cafe1234" / "site" / "other_file.py")
    (project.parents[1] / "cafe1234" / "site" / "other_file.py").write_text("print(OTHER_TEXT)\n")
    (Platform.data_dir() / "state_file.py").write_text("print(STATE_TEXT)\n")
    tools, out = {"linter": linter.LinterTool()}, ["INSIDE = 1"]
    say = {"scope": who["user_scope_id"], "role": who["user_role"]}
    for name in ("app.py", "to_other.py", "to_state.py"):
        message, _failed = coder._lint_feedback_message(str(project / name), tools, **say)
        out.append((message or {}).get("content", "").replace(f"File: {name}", ""))
    history = []
    coder._run_linter_for_files([str(project / "to_other.py"), str(project / "to_state.py")],
                                history, tools, **say)
    out += [m["content"].partition("\n")[2] for m in history]
    assert "STATE_TEXT" not in "".join(out)
    if who["user_role"] == "admin":             # may read the other account, as with read_file
        assert "OTHER_TEXT" in "".join(out)
        return "INSIDE = 1"
    return "\n".join(out)


def _coder_names(project, _who, _monkeypatch):
    from vaf.tools import coder
    return repr([coder._build_file_tree(str(project), []), coder._existing_docs(str(project)),
                 coder._sibling_file_note(str(project / "x" / "to_state.py"), str(project)),
                 coder._sibling_file_note(str(project / "x" / "app.py"), str(project))])


WALKERS = {
    "codesearch": (_codesearch, "content"),
    "codesearch from the home folder": (_codesearch_from_home, "content"),
    "linter": (_linter, "content"),
    "find_files": (lambda p, who, _m: fs.FinderTool().run(path=str(p), pattern="*", **who), "names"),
    "tree": (lambda p, who, _m: fs.TreeTool().run(path=str(p), depth=5, **who), "names"),
    "list_files": (lambda p, who, _m: fs.ListFilesTool().run(path=str(p), **who), "names"),
    "folder_size": (lambda p, who, _m: fs.FolderSizeTool().run(path=str(p), top_n=50, **who), "names"),
    "librarian list": (_librarian("_list_files"), "names"),
    "librarian find": (_librarian("_find_files", "*"), "names"),
    "librarian window": (_librarian_window, "names"),
    "run_tests": (_run_tests, "content"),
    "sandbox copy_in": (_copy_in, "content"),
    "ssh upload": (_ssh, "content"),
    "ftp upload": (_ftp, "content"),
    "browser mirror": (_browser_mirror, "content"),
    "coder orientation": (_coder_orientation, "names"),
    "coder goal check": (_coder_goal, "content"),
    "coder document phase": (_coder_documents, "content"),
    "coder names": (_coder_names, "names"),
    "coder lint": (_coder_lint, "content"),
}


@pytest.mark.parametrize("caller", sorted(CALLERS))
@pytest.mark.parametrize("walker", sorted(WALKERS))
def test_no_walker_hands_on_what_a_read_is_refused_for(project, monkeypatch, walker, caller):
    """One project, every tool that walks a folder. MUTATION: put a walker back on os.walk,
    rglob, os.listdir or walk_without_links - red for it."""
    run, shows = WALKERS[walker]
    who = CALLERS[caller]
    if walker == "browser mirror" and caller == "owner":
        who = {"user_scope_id": ALICE, "user_role": "admin"}
    out = run(project, dict(who), monkeypatch)
    out = out.replace(fs.left_out_note(2).partition("not ")[2].partition("(")[2], "")
    assert "INSIDE = 1" in out if shows == "content" else "app.py" in out, out
    refused = ["STATE_TEXT", "NAMED_TEXT", "to_state", "state_file", "id_rsa", ".env", "node_modules",
               "module_file"]
    if caller == "account" or walker.startswith("coder"):   # the coder stays in its project
        refused += ["OTHER_TEXT", "to_other", "other_file", "to_folder"]
    assert [word for word in refused if word in out] == [], out


@pytest.mark.parametrize("look", ["orientation", "goal check"])
def test_what_the_coder_reads_is_what_it_judged(project, monkeypatch, look):
    """The file it chose becomes a link before it is read. MUTATION: read_text() or open() in
    `_build_orientation_summary` or `_verify_task_goal` - red for that one."""
    from vaf.tools import coder
    chosen = project / ("README.md" if look == "orientation" else "main.py")
    chosen.unlink()
    chosen.write_text("INSIDE = 1\n")

    def swap():
        chosen.unlink()
        _link(chosen, Platform.data_dir() / "state_file.py")
    seen = []
    if look == "orientation":
        real = coder._read_project_text
        monkeypatch.setattr(coder, "_read_project_text", lambda *a: swap() or real(*a))
        monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: seen.append("read by path"))
        seen.append(coder._build_orientation_summary(str(project)))
        assert "README.md" in seen[-1]
    else:
        real = coder._pick_main_deliverable
        monkeypatch.setattr(coder, "_pick_main_deliverable", lambda base: (real(base), swap())[0])
        coder._verify_task_goal("x", [], str(project), llm_verify=lambda p: seen.append(p) or "YES")
    assert "STATE_TEXT" not in "".join(seen) and "read by path" not in seen


def test_a_linked_file_reaches_the_browser_with_its_content(project, monkeypatch):
    """A link would point nowhere in the container. MUTATION: put the link itself into the
    archive - red."""
    _link(project / "again.txt", project / "app.py")
    assert "again.txt  INSIDE = 1" in _browser_mirror(
        project, {"user_scope_id": ALICE}, monkeypatch)


def test_the_counts_leave_the_same_things_out(project):
    """MUTATION: count with iterdir - red."""
    from vaf.tools.librarian import LibrarianTool
    with user_jail(ALICE, "user"):
        out = LibrarianTool()._count_files(project)
    assert "**Files:** 1" in out and "**Folders:** 2" in out


def test_the_machines_folder_map_shows_a_caller_only_its_own_folders(home):
    """The map is one per machine; an account sees none of the owner's folders in it, and
    building it in an account's turn does not empty it for the owner.

    MUTATION: hand out `self.fs_map` in `_callers_map` - red. Scan inside the running jail -
    red, the owner's map has no Documents."""
    from vaf.tools.librarian import LibrarianTool
    (home / "Documents" / "taxes").mkdir()
    (home / "Documents" / "letter.pdf").write_text("x")
    tool = LibrarianTool()
    tool.fs_map.cache_file = home / "map.json"
    with user_jail(ALICE, "user"):
        text = tool.get_system_prompt_addition()
        assert "DOCUMENTS" not in text and "taxes" not in text
        assert tool._callers_map().query_fast("how many pdfs in documents") is None
    assert "taxes" in tool.get_system_prompt_addition()


# -- 5. what an ordinary search still finds, and in which order ---------------------------------

def test_a_search_keeps_the_order_of_rglob(tmp_path):
    """The hits are capped, so the order decides which ones a person sees. The reference is the
    `Path.rglob` walk codesearch had, as Python 3.13 walks; before that rglob had another order,
    and there the search now has this one.

    MUTATION: take the walk's own order - red."""
    import sys
    if sys.version_info < (3, 13):
        pytest.skip("rglob walks in another order before 3.13")
    from vaf.tools.codesearch import ALL_CODE_EXTENSIONS, SKIP_DIRS, CodeSearchTool
    rnd, folders = random.Random(880), [tmp_path]
    for i in range(90):
        folder = rnd.choice(folders) / rnd.choice([f"d{i}"] * 8 + ["build", ".hid"])
        if not folder.exists():
            folder.mkdir()
            folders.append(folder)
        (folder / f"f{i}.{rnd.choice(['py', 'md', 'bin'])}").write_text("x")
    expected = [str(p) for p in tmp_path.rglob("*") if p.is_file()
                and p.suffix in ALL_CODE_EXTENSIONS
                and not any(q in SKIP_DIRS or q.startswith(".")
                            for q in p.relative_to(tmp_path).parts[:-1])]
    assert len(expected) > 20
    assert [e.path for e in CodeSearchTool()._get_files(tmp_path)[0]] == expected


def test_a_project_below_a_hidden_or_build_folder_is_searched(home):
    """MUTATION: skip by the folders above the start too - red."""
    from vaf.tools.codesearch import CodeSearchTool
    folder = home / "build" / ".work" / "app"
    folder.mkdir(parents=True)
    (folder / "x.py").write_text("NEEDLE = 1\n")
    assert "x.py:1" in CodeSearchTool().run(query="NEEDLE", path=str(folder))


def test_a_link_inside_the_project_stays_one_in_the_sandbox(project):
    """One to the project itself too; one that leads out of it is left out, also where its owner
    may read the target. MUTATION: drop links from the copy, or write the target's content -
    red. Keep every link the rule allows - red."""
    from vaf.tools.sandbox_test_runner import _project_tarball
    _link(project / "src" / "project", project)
    _link(project / "out", project.parents[1] / "cafe1234")
    data, left_out = _project_tarball(str(project))
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        member = tar.getmember("src/alias.py")
        names = tar.getnames()
        up = tar.getmember("src/project")
    assert member.issym() and member.linkname == "../app.py"
    assert up.issym() and up.linkname == ".."
    assert "out" not in names and "README.md" not in names
    assert left_out


# -- 6. the linter works on a copy ---------------------------------------------------------------

def _ruff(monkeypatch):
    import shutil
    import sys
    beside = Path(sys.executable).parent
    monkeypatch.setenv("PATH", os.pathsep.join([str(beside), os.environ.get("PATH", "")]))
    if not shutil.which("ruff"):
        pytest.skip("ruff is not installed")


def test_the_linter_uses_the_projects_rules_and_leaves_no_trace(project, monkeypatch):
    """MUTATION: stage without the settings from the folder above - red (E501 is off by
    default). Write into the project - red."""
    _ruff(monkeypatch)
    from vaf.tools.linter import LinterTool
    (project / "pyproject.toml").write_text("[tool.ruff]\nline-length = 20\n[tool.ruff.lint]\nselect = ['E501']\n")
    (project / "src" / "long.py").write_text("value = 'a line that is longer than twenty'\n")
    before = sorted(p.name for p in project.rglob("*"))
    for path in (project / "src", project / "src" / "long.py"):
        out = LinterTool().run(path=str(path), file_type="py", **CALLERS["account"])
        assert "long.py:1:" in out and "E501" in out, out
    assert sorted(p.name for p in project.rglob("*")) == before


def test_a_configuration_that_extends_a_refused_file_is_not_quoted(project, monkeypatch):
    """MUTATION: hand ruff the project's own configuration file - red."""
    _ruff(monkeypatch)
    from vaf.tools.linter import LinterTool
    target = Platform.data_dir() / "state_file.py"
    target.write_text("STATE_TEXT without any meaning\n")
    (project / "ruff.toml").write_text(f"extend = {str(target)!r}\n")
    (project / "app.py").write_text("import os\n")
    out = LinterTool().run(path=str(project), **CALLERS["account"])
    assert "STATE_TEXT" not in out
    assert "extends another file" in out and "F401" in out


# -- 7. no new walk of its own -------------------------------------------------------------------

_WALKS = {"walk", "fwalk", "rglob", "glob", "iglob", "iterdir", "scandir", "listdir", "copytree",
          "make_archive", "walk_without_links"}
# (file, function) -> (calls, why they may). A walk over a folder somebody named goes through
# `walk_allowed`; what stays here looks at VAF's own folders. THIS LIST MAY ONLY SHRINK.
OWN_WALKS = {
    ("vaf/core/environments.py", "EnvironmentManager._clear_orphans"):
        (1, "VAF's own records of its environments"),
    ("vaf/core/environments.py", "EnvironmentManager.readopt"):
        (1, "VAF's own records of its environments"),
    ("vaf/tools/agent_workflow_builder.py", "AgentWorkflowBuilderTool._list_agent_workflows"):
        (1, "the names in VAF's own workflows folder"),
    ("vaf/tools/browser_agent.py", "_sweep_stale_session_tmp"):
        (1, "removes VAF's own temporary files in its session folder"),
    ("vaf/tools/cloud_storage.py", "_action_list"):
        (1, "VAF's own sync folder in its data directory; an entry gets there only through "
            "contained_path"),
    ("vaf/tools/coder.py", "CodingAgentTool.run"):
        (1, "removes the PARTIAL_ files the run itself left in its project; reads and shows none"),
}
# Beside vaf/tools: the core modules that carry a tool's folder somewhere.
_CARRIERS = ("vaf/core/ftp.py", "vaf/core/environments.py", "vaf/core/fs_map.py",
             "vaf/core/browser_interactive.py")


def _walk_calls(source: str):
    found = Counter()

    def visit(node, stack):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(child, stack + [child.name])
                continue
            if isinstance(child, ast.Call):
                func = child.func
                name = getattr(func, "attr", getattr(func, "id", ""))
                base = getattr(getattr(func, "value", None), "id", "")
                if name in _WALKS and base != "ast":
                    found[".".join(stack)] += 1
            visit(child, stack)

    visit(ast.parse(source), [])
    return found


def test_no_tool_walks_a_folder_by_itself():
    """MUTATION: an os.walk, rglob, listdir or iterdir in any tool - red, with its place."""
    found = {}
    for path in [*sorted((_REPO / "vaf" / "tools").rglob("*.py")), *(_REPO / c for c in _CARRIERS)]:
        for where, count in _walk_calls(path.read_text(encoding="utf-8")).items():
            found[(path.relative_to(_REPO).as_posix(), where)] = count
    assert found == {place: count for place, (count, _why) in OWN_WALKS.items()}


def test_the_guard_sees_the_shapes_it_names():
    for source in ("os.walk(p)", "p.rglob('*')", "os.listdir(p)", "p.iterdir()", "scandir(p)",
                   "glob.glob(p)", "shutil.copytree(a, b)", "walk_without_links(p)"):
        assert _walk_calls(source), source
    assert not _walk_calls("ast.walk(t)") and not _walk_calls("walk_allowed(p)")
