# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf update` asks whether the new version supports this Python before it touches anything.

The failure this pins: an installation on Python 3.14 stopped VAF, checked out a version whose
pyproject.toml says `requires-python = ">=3.10,<3.14"`, failed in pip, rolled back and never
said what to do. The runs below go through the real git, against a remote in a folder.
"""
import json
import subprocess
import sys
import types
from collections import namedtuple
from pathlib import Path

import pytest
import typer

import vaf.cli.cmd.update as upd
import vaf.core.update_check as uc
from vaf.cli.cmd import service
from vaf.harness import display_platform

_next_start_has_a_window = service.next_start_has_a_window
ROOT = Path(__file__).resolve().parents[1]
_Version = namedtuple("version_info", "major minor micro releaselevel serial")


def _pyproject(needed):
    return f'[project]\nname = "vaf"\nrequires-python = "{needed}"\n'


def _python(monkeypatch, *numbers, level="final"):
    monkeypatch.setattr(uc, "sys", types.SimpleNamespace(
        version_info=_Version(*numbers, level, 0)))
    monkeypatch.setattr(upd.platform, "python_version", lambda: ".".join(map(str, numbers)))


# ── the question itself ───────────────────────────────────────────────────────

def test_the_range_of_this_very_checkout_is_read():
    """Against a real TOML reader, so the text pattern cannot drift from the file it reads."""
    tomllib = pytest.importorskip("tomllib")
    text = (ROOT / "pyproject.toml").read_bytes().decode("utf-8")
    assert uc.required_python(text) == tomllib.loads(text)["project"]["requires-python"] != ""


@pytest.mark.parametrize("text, expected", [
    ("[project]\r\nname = 'vaf'\r\nrequires-python = '>=3.11'  # why\r\n", ">=3.11"),
    ("[build-system]\nrequires = []\n[project]\nrequires-python=\">=3.11\"\n", ">=3.11"),
    ("[tool.other]\nrequires-python = \">=3.99\"\n[project]\nname = \"vaf\"\n", ""),
    ("[project]\nname = \"vaf\"\n[tool.other]\nrequires-python = \">=3.99\"\n", ""),
    ("[project]\n# requires-python = \">=3.99\"\n", ""),
    # TOML allows indentation, of the key and of the header that ends the table.
    ("  [project]\n\trequires-python = \">=3.10\"\n  [tool.x]\nrequires-python = \">=3.99\"\n",
     ">=3.10"),
    ("[project]\nname = \"vaf\"\n  [tool.x]\nrequires-python = \">=3.99\"\n", ""),
    ("", ""),
])
def test_only_the_project_table_counts(text, expected):
    assert uc.required_python(text) == expected


@pytest.mark.parametrize("numbers, level, needed, refused", [
    ((3, 14, 0), "final", ">=3.10,<3.14", True),
    ((3, 14, 0), "candidate", ">=3.10,<3.14", True),
    ((3, 13, 9), "final", ">=3.10,<3.14", False),
    ((3, 10, 4), "final", ">=3.11,<3.15", True),       # a version that drops an old Python
    ((3, 11, 2), "final", ">=3.11.4", True),
    ((3, 14, 0), "final", "around 3.13", False),       # nothing readable: go on as before
    ((3, 14, 0), "final", "", False),
])
def test_the_running_python_is_compared_with_the_range(monkeypatch, numbers, level, needed, refused):
    _python(monkeypatch, *numbers, level=level)
    assert uc.unsupported_python_range(_pyproject(needed)) == (needed if refused else "")


@pytest.mark.parametrize("needed, words", [
    (">=3.10,<3.14", "3.10 or newer, below 3.14"), (">= 3.11", "3.11 or newer"),
    ("~=3.11", "~=3.11"), (">=3.10,!=3.12.1,<3.14", ">=3.10,!=3.12.1,<3.14")])
def test_the_range_is_said_in_words_where_it_is_simple(needed, words):
    assert uc.python_range_in_words(needed) == words


def test_a_release_file_that_cannot_be_read_is_empty(monkeypatch):
    asked = []

    def answer(status, text):
        def get(url, **kw):
            asked.append((url, kw["params"], kw["timeout"]))
            return types.SimpleNamespace(status_code=status, text=text)
        monkeypatch.setattr(uc.requests, "get", get)

    answer(200, _pyproject(">=3.11"))
    assert uc.released_pyproject("v9.9.9") == _pyproject(">=3.11")
    assert asked == [("https://api.github.com/repos/Veyllo-Labs/VAF/contents/pyproject.toml",
                      {"ref": "v9.9.9"}, 5)]
    answer(403, "rate limited")
    assert uc.released_pyproject("v9.9.9") == ""

    def offline(*a, **k):
        raise uc.requests.ConnectionError("offline")

    monkeypatch.setattr(uc.requests, "get", offline)
    assert uc.released_pyproject("v9.9.9") == ""


# ── what the person is told to type ──────────────────────────────────────────

@pytest.fixture(autouse=True)
def git_on_path(monkeypatch):
    monkeypatch.setattr(uc, "Platform", types.SimpleNamespace(which=lambda name: "/bin/" + name))


@pytest.fixture(autouse=True)
def a_start_with_a_window(monkeypatch):
    """Not the running VAF or the screen of the machine the tests run on."""
    monkeypatch.setattr(service, "next_start_has_a_window", lambda: True)


@pytest.mark.parametrize("os_name, server, first, installer, start", [
    ("posix", False, "vaf stop", "./install.sh", "vaf tray"),
    ("posix", True, "vaf stop", "./install.sh --server", "vaf start"),
    ("nt", False, r".\run_vaf.bat stop", r".\install.bat", r".\run_vaf.bat"),
])
def test_the_commands_put_the_new_installer_in_place_and_run_it(monkeypatch, os_name, server,
                                                                first, installer, start):
    monkeypatch.setattr(uc, "os", types.SimpleNamespace(name=os_name))
    monkeypatch.setattr(uc, "_server_mode", lambda: server)
    commands = uc.replace_python_commands("v9.9.9", restore=["web/a", "web/b"])
    assert commands == [first, "git checkout -- web/a web/b", "git fetch origin --tags --force",
                        "git checkout v9.9.9", installer, start]
    assert (ROOT / installer.split()[0].lstrip(".\\/")).is_file()
    zip_install = uc.replace_python_commands("v9.9.9", git_checkout=False)
    assert zip_install == [first, "git init", f"git remote add origin {uc.REPO_URL}",
                           "git fetch --depth 1 --force origin tag v9.9.9",
                           "git reset --hard v9.9.9", installer, start]
    windowless = uc.replace_python_commands("v9.9.9", window=False)
    assert windowless[-1] == (r".\run_vaf.bat start" if os_name == "nt" else "vaf start")


@pytest.mark.parametrize("mode, screen, window", [
    ("tray", True, True), ("tray", False, False), ("headless", True, False),
    (None, True, True), (None, False, False)])
def test_without_a_screen_the_last_command_starts_vaf_without_a_window(monkeypatch, mode, screen,
                                                                       window):
    """A start with the window ends at once on a machine without a screen, and VAF stayed down
    after the last command. MUTATION: return True from next_start_has_a_window - red."""
    monkeypatch.setattr(service, "next_start_has_a_window", _next_start_has_a_window)
    modes = {"tray": service.instance.MODE_TRAY, "headless": service.instance.MODE_HEADLESS}
    running = service.Instance(pid=1, mode=modes[mode]) if mode else None
    monkeypatch.setattr(service.instance, "find_running", lambda: running)
    monkeypatch.setattr(service.platform, "system", lambda: "Linux")
    monkeypatch.setattr(display_platform, "no_display_reason", lambda: "" if screen else "none")
    assert service.next_start_has_a_window() is window
    typed = []
    monkeypatch.setattr(uc, "replace_python_commands",
                        lambda *a, window, **k: typed.append(window) or [])
    monkeypatch.setattr(upd, "_target_pyproject", lambda *a, **k: _pyproject(">=3.99"))
    upd._refuse_unsupported_python(Path("vaf"), "v9.9.9", "9.9.9", dry_run=True,
                                   git_checkout=True, churn_paths=[])
    assert typed == [window]


@pytest.mark.parametrize("git, typed", [
    (r"C:\Users\alice\git\cmd\git.exe", r"C:\Users\alice\git\cmd\git.exe checkout v9.9.9"),
    (r"C:\Users\Alice B\git.exe", r"""powershell -c "& 'C:\Users\Alice B\git.exe' checkout v9.9.9""" + '"'),
])
def test_a_git_that_is_not_on_path_is_named_in_full(monkeypatch, git, typed):
    """MUTATION: always print `git` - red: after stopping VAF the person is told that git is
    not a known command."""
    monkeypatch.setattr(uc, "Platform", types.SimpleNamespace(which=lambda name: None))
    monkeypatch.setattr(uc, "resolve_git", lambda: git)
    assert typed in uc.replace_python_commands("v9.9.9")


# ── the whole run ─────────────────────────────────────────────────────────────

def _run_git(folder, *args):
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          cwd=folder, capture_output=True, text=True)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout.strip()


def _snapshot(root):
    """Everything an untouched installation keeps: files, refs, HEAD and the tree's state."""
    files = {p.relative_to(root).as_posix(): p.read_bytes()
             for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}
    return (files, _run_git(root, "for-each-ref"), _run_git(root, "rev-parse", "HEAD"),
            _run_git(root, "status", "--porcelain"))


@pytest.fixture
def installation(tmp_path, monkeypatch):
    """A git checkout of 1.0.0 whose remote has v9.9.9, a tag the checkout does not know."""
    remote, root = tmp_path / "remote", tmp_path / "installation"
    (remote / "web").mkdir(parents=True)
    (remote / "vaf").mkdir()
    _run_git(remote, "init", "-q", "-b", "main")
    (remote / "requirements.txt").write_bytes(b"")
    (remote / "web" / "package-lock.json").write_bytes(b"{}\n")
    (remote / "vaf" / "version.py").write_bytes(b'__version__ = "1.0.0"\n')
    (remote / "pyproject.toml").write_bytes(_pyproject(">=3.10").encode())
    _run_git(remote, "add", ".")
    _run_git(remote, "commit", "-q", "-m", "1.0.0")
    _run_git(tmp_path, "clone", "-q", "-c", "core.autocrlf=false", str(remote), str(root))

    events = []
    monkeypatch.setattr(upd, "_repo_root", lambda: root)
    monkeypatch.setattr(upd, "_stop_service", lambda: events.append("stop"))
    monkeypatch.setattr(upd, "_start_service", lambda previous=None: events.append("start"))
    monkeypatch.setattr(upd, "_install_python_deps", lambda r: events.append("pip"))
    for step in ("_install_web_deps", "_install_bridge_deps", "_invalidate_web_build",
                 "_run_migrations", "_verify"):
        monkeypatch.setattr(upd, step, lambda *a, **k: None)
    monkeypatch.setattr(uc, "last_update_breadcrumb_path", lambda: tmp_path / "last_update.json")
    monkeypatch.setattr(uc, "update_result_path", lambda: tmp_path / "update_result.json")
    monkeypatch.setattr(uc, "_server_mode", lambda: False)
    monkeypatch.setattr(uc, "resolve_latest_release", lambda pre=None: ({
        "tag": "v9.9.9", "version": "9.9.9", "html_url": "", "body": "", "prerelease": False
    }, None))
    said = []
    for name in ("print", "error", "warning", "info"):
        monkeypatch.setattr(upd.UI, name, lambda m="", *a, **k: said.append(str(m)))
    monkeypatch.setattr(upd.UI, "console", types.SimpleNamespace(
        print=lambda m="", **k: said.append(str(m))))
    monkeypatch.setattr(upd.UI, "event", lambda title, m="", *a, **k: said.append(str(m)))
    monkeypatch.setattr(upd.UI, "prompt", lambda *a, **k: pytest.fail("asked before the check"))

    def release(pyproject):
        (remote / "pyproject.toml").write_bytes(pyproject.encode())
        _run_git(remote, "commit", "-q", "-a", "--allow-empty", "-m", "9.9.9")
        _run_git(remote, "tag", "-f", "v9.9.9")
        # GitHub shows the same file the remote holds.
        monkeypatch.setattr(uc, "released_pyproject", lambda tag: pyproject)

    return types.SimpleNamespace(root=root, remote=remote, events=events, said=said,
                                 release=release, result=tmp_path / "update_result.json",
                                 breadcrumb=tmp_path / "last_update.json")


def _apply(expected_exit, **kw):
    args = {"dry_run": False, "assume_yes": True, "target_tag": None, **kw}
    with pytest.raises(typer.Exit) as ei:
        upd._apply(**args)
    assert ei.value.exit_code == expected_exit


@pytest.mark.parametrize("run", [
    {},                                                # what the web UI starts: `vaf update --yes`
    {"target_tag": "v9.9.9"},
    {"assume_yes": False},                             # a terminal: refused before the question
])
def test_an_unsupported_python_is_refused_before_anything_changes(installation, monkeypatch, run):
    """MUTATION: move the check behind the stop, or drop it - red."""
    installation.release(_pyproject(">=3.10,<3.14"))
    _python(monkeypatch, 3, 14, 0)
    # The updater's own churn stays too: restoring it would already be a change.
    (installation.root / "web" / "package-lock.json").write_bytes(b'{"churn": 1}\n')
    before = _snapshot(installation.root)
    _apply(1, **run)
    assert installation.events == []
    assert _snapshot(installation.root) == before
    assert not installation.breadcrumb.exists()

    result = json.loads(installation.result.read_text())
    assert result["outcome"] == "failed" and result["target_version"] == "9.9.9"
    commands = uc.replace_python_commands("v9.9.9", restore=["web/package-lock.json"])
    for told in (result["error"], "\n".join(installation.said)):
        assert "Python 3.10 or newer, below 3.14" in told and "Python 3.14.0" in told
        assert "Nothing was changed and VAF was not stopped." in told
        # One command a line, so each can be copied.
        lines = [line.strip() for line in told.splitlines()]
        assert [line for line in lines if line in commands] == commands, told


def test_the_check_reads_the_tag_the_remote_has_now(installation, monkeypatch):
    """A tag made again on the remote: the update checks out the remote's, so that one counts.
    MUTATION: read the local tag instead of FETCH_HEAD - red."""
    installation.release(_pyproject(">=3.10"))
    _run_git(installation.root, "fetch", "-q", "--tags")
    installation.release(_pyproject(">=3.10,<3.14"))
    _python(monkeypatch, 3, 14, 0)
    _apply(1)
    assert installation.events == []


def test_the_stored_reason_keeps_every_command(installation, monkeypatch):
    """The outcome file caps the text. The longest list (a git outside PATH in a folder with a
    space, both files of the updater's own) must survive it, whatever the folder is called.
    MUTATION: put the folder first - red."""
    monkeypatch.setattr(uc, "Platform", types.SimpleNamespace(which=lambda name: None))
    monkeypatch.setattr(uc, "resolve_git", lambda: r"C:\Users\alice Longlastname\AppData\Local"
                                                  r"\Veyllo\git\cmd\git.exe")
    _python(monkeypatch, 3, 14, 10)
    monkeypatch.setattr(upd, "_target_pyproject", lambda *a, **k: _pyproject(">=3.10,<3.14"))
    with pytest.raises(typer.Exit):
        upd._refuse_unsupported_python(Path("/" + "f" * 900), "v0.1.0a100", "0.1.0a100",
                                       dry_run=False, git_checkout=True,
                                       churn_paths=list(upd._SELF_CHURN_PATHS))
    error = uc.read_update_result()["error"]
    commands = uc.replace_python_commands("v0.1.0a100", restore=upd._SELF_CHURN_PATHS)
    assert "\n".join(commands) + "\nVAF folder: " in error


def test_a_long_command_stays_one_line_in_a_narrow_terminal(monkeypatch):
    """MUTATION: print the commands with `UI.print` - red: Rich breaks them at the width."""
    import io

    from rich.console import Console
    screen = io.StringIO()
    long = "git fetch origin --tags --force " + "x" * 120
    monkeypatch.setattr(upd.UI, "console", Console(file=screen, width=40))
    monkeypatch.setattr(uc, "replace_python_commands", lambda *a, **k: [long])
    monkeypatch.setattr(upd, "_target_pyproject", lambda *a, **k: _pyproject(">=3.99"))
    upd._refuse_unsupported_python(Path("vaf"), "v9.9.9", "9.9.9", dry_run=True,
                                   git_checkout=True, churn_paths=[])
    assert f"  {long}" in screen.getvalue().splitlines()


@pytest.mark.parametrize("pyproject", [
    _pyproject(">=3.10"), _pyproject("not a range"), '[project]\nname = "vaf"\n', "<<<not toml"])
def test_a_supported_python_or_an_unreadable_range_updates_as_before(installation, monkeypatch,
                                                                     pyproject):
    installation.release(pyproject)
    _python(monkeypatch, 3, 14, 0)
    upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert installation.events == ["stop", "pip", "start"]
    assert _run_git(installation.root, "rev-parse", "HEAD") == \
        _run_git(installation.remote, "rev-parse", "v9.9.9")
    assert json.loads(installation.result.read_text())["outcome"] == "succeeded"


def test_a_remote_that_does_not_answer_ends_as_before(installation, monkeypatch):
    """The look at the target is no new way to fail: the update's own fetch says what is wrong."""
    installation.release(_pyproject(">=3.10,<3.14"))
    _python(monkeypatch, 3, 14, 0)
    _run_git(installation.root, "remote", "set-url", "origin", str(installation.root / "none"))
    _apply(1)
    result = json.loads(installation.result.read_text())
    assert result["outcome"] == "rolled_back" and "git fetch failed" in result["error"]


def test_a_dry_run_warns_and_shows_the_way(installation, monkeypatch):
    """MUTATION: leave the check out of the dry run - red."""
    installation.release(_pyproject(">=3.10,<3.14"))
    _python(monkeypatch, 3, 14, 0)
    before = _snapshot(installation.root)
    _apply(0, dry_run=True)
    said = "\n".join(installation.said)
    assert "Python 3.10 or newer, below 3.14" in said
    assert "A real update would refuse before the first step" in said
    assert "git checkout v9.9.9" in said
    assert installation.events == [] and _snapshot(installation.root) == before
    assert not (installation.root / ".git" / "FETCH_HEAD").exists()
    assert not installation.result.exists()

    installation.said.clear()
    _python(monkeypatch, 3, 13, 0)
    _apply(0, dry_run=True)
    assert not any("needs Python" in m for m in installation.said)


def test_a_zip_install_is_refused_before_it_becomes_a_checkout(installation, monkeypatch, tmp_path):
    """MUTATION: ask after the conversion - red."""
    installation.release(_pyproject(">=3.10,<3.14"))
    _python(monkeypatch, 3, 14, 0)
    folder = tmp_path / "zip"
    (folder / "vaf").mkdir(parents=True)
    (folder / "vaf" / "version.py").write_bytes(b"")
    (folder / "requirements.txt").write_bytes(b"")
    monkeypatch.setattr(upd, "_repo_root", lambda: folder)
    monkeypatch.setattr(upd, "is_git_repo", lambda p: False)
    _apply(1)
    assert installation.events == [] and not (folder / ".git").exists()
    said = "\n".join(installation.said)
    # The warning and the need for git stand before the first command.
    assert said.index("need git") < said.index("reset VAF's own files") \
        < said.index("one after the other") < said.index("git reset --hard v9.9.9")


def test_the_updater_installs_with_the_python_that_was_checked():
    """The check looks at the running interpreter, so pip has to be that one's."""
    assert "[sys.executable, \"-m\", \"pip\", \"install\"" in \
        Path(upd.__file__).read_bytes().decode("utf-8")
    assert uc.sys is sys
