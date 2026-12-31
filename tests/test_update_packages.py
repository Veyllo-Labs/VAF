# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf update` downloads and checks the packages of the new version while VAF runs, installs
exactly those, and puts the packages of the old version back when something fails afterwards.

The runs go through the real git, against a remote in a folder (tests/_update_checkout.py). Most
write the package step down instead of running it; the last ones run the real
scripts/install_lock.py and the real pip in a throwaway venv, against an index on this machine."""
import http.server
import os
import shutil
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest
import typer
from _update_checkout import (  # noqa: F401
    LOCKS,
    TOOLS,
    checkout,
    files_of,
    run_git,
    snapshot,
    typed_vaf,
)
from test_install_lock import World

import vaf.cli.cmd.update as upd
import vaf.core.update_check as uc
from vaf.core import node_runtime

ROOT = Path(__file__).resolve().parents[1]
SENTENCES = {3: "A package did not match the checksum.", 4: "x was not found.", 5: "Not downloaded."}


def _apply(exit_code=None, **kw):
    args = {"dry_run": False, "assume_yes": True, "target_tag": None, **kw}
    if exit_code is None:
        upd._apply(**args)
        return
    with pytest.raises(typer.Exit) as ended:
        upd._apply(**args)
    assert ended.value.exit_code == exit_code


# ── the check, while VAF runs ────────────────────────────────────────────────

@pytest.mark.parametrize("code, reason", [
    (3, "package_checksum"), (4, "package_unavailable"), (5, "package_download"), (1, None)])
def test_a_failed_check_changes_nothing(checkout, code, reason):  # noqa: F811
    """VAF is not stopped, no file (the updater's own changes included), tag, commit or breadcrumb
    changes, the downloads are gone, and the result names the reason. MUTATION: check after the
    stop; restore the churn or write the breadcrumb before the check; drop the code - red."""
    checkout.release()
    (checkout.root / "web" / "package-lock.json").write_bytes(b'{"churn": 1}\n')
    before = snapshot(checkout.root)
    checkout.answers = [(code, ["pip says a", "pip says b", SENTENCES.get(code, "The lines above say why.")])]
    _apply(1)
    assert checkout.events == ["check"] and checkout.steps[0].breadcrumb is False
    assert snapshot(checkout.root) == before
    assert not checkout.breadcrumb.exists() and checkout.left_downloads == []
    result = checkout.outcome
    assert (result["outcome"], result["error_code"]) == ("failed", reason)
    # The sentence alone, or with the lines it points to.
    assert result["error"] == (SENTENCES.get(code) or "pip says a\npip says b\nThe lines above say why.")
    assert "Nothing was changed and VAF was not stopped." in checkout.said


def test_a_failed_check_frees_the_update_lane_of_the_web_server(checkout, monkeypatch):  # noqa: F811
    """The dialog can start the next update without a restart of VAF: the outcome is this run's
    and no breadcrumb says that an update is at work. The updater runs here in the place of the
    process the route starts. MUTATION: write the breadcrumb before the check - red."""
    from vaf.api import system_routes as routes
    from vaf.core import container_jobs
    monkeypatch.setattr(routes, "describe_update_ability", lambda: (True, ""))
    monkeypatch.setattr(routes, "_restart_blocker", lambda: None)
    monkeypatch.setattr(routes, "_start_job", lambda *a, **k: pytest.fail("a job was started"))
    monkeypatch.setattr(routes, "repair_service_stack", lambda *a, **k: pytest.fail("a repair ran"))
    monkeypatch.setattr(routes, "_update_started_at", None)
    runs = []

    def spawn(*a, **k):
        runs.append(1)
        _apply(1)
        return {"pid": 1, "log": "l", "via": "popen", "command": "c"}

    monkeypatch.setattr(routes, "spawn_update_process", spawn)
    checkout.release()
    checkout.answers = [(3, [SENTENCES[3]]), (5, [SENTENCES[5]])]
    try:
        routes.update_apply({})
        assert container_jobs.running() == container_jobs.UPDATE
        state = routes.update_state({})
        assert state["last_result"]["error_code"] == "package_checksum" and state["last_update"] is None
        assert container_jobs.running() is None
        routes.update_apply({})
        assert len(runs) == 2 and routes.update_state({})["last_result"]["error_code"] == "package_download"
    finally:
        container_jobs.release(container_jobs.UPDATE)


def test_an_unexpected_error_in_the_check_is_a_result_too(checkout, monkeypatch):  # noqa: F811
    """A full disk, for example. MUTATION: catch _UpdateError only - red."""
    checkout.release()

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(upd.tempfile, "mkdtemp", full)
    _apply(1)
    assert checkout.events == [] and checkout.outcome["outcome"] == "failed"
    assert "No space left" in checkout.outcome["error"] and checkout.outcome["error_code"] is None


def test_a_checkout_changed_during_the_download_is_left_alone(checkout, monkeypatch):  # noqa: F811
    """Loading takes long: meanwhile a person edits a file, or a second update finishes. What the
    updater's own tools changed does not count. MUTATION: drop the look before the stop - red."""
    checkout.release()

    def meanwhile(change):
        def step(argv, cwd, env):
            if argv[-1] == "--check":
                change()
            return checkout.package_step(argv, cwd, env)
        monkeypatch.setattr(upd, "_run_shown", step)

    edited = checkout.root / "vaf" / "version.py"
    meanwhile(lambda: edited.write_bytes(b"edited\n"))
    _apply(1)
    assert checkout.events == ["check"] and edited.read_text() == "edited\n"
    assert "were changed while" in checkout.outcome["error"]
    run_git(checkout.root, "checkout", "--", ".")

    meanwhile(lambda: run_git(checkout.root, "commit", "-q", "--allow-empty", "-m", "another run"))
    _apply(1)
    assert checkout.events == ["check"] * 2 and checkout.outcome["outcome"] == "failed"

    meanwhile(lambda: (checkout.root / "web" / "package-lock.json").write_bytes(b"churn\n"))
    _apply()
    assert checkout.outcome["outcome"] == "succeeded"
    assert run_git(checkout.root, "status", "--porcelain") == ""


@pytest.mark.parametrize("answer", [(-1, "", "timed out"), (128, "", "fatal")])
def test_a_commit_git_cannot_name_ends_the_update_before_the_stop(checkout, monkeypatch, answer):  # noqa: F811
    """It is neither a commit called HEAD nor an archive. MUTATION: take any failure for a
    repository without a commit - red."""
    checkout.release()
    real = upd.run_git
    monkeypatch.setattr(upd, "run_git", lambda args, **kw: (
        answer if args[0] == "rev-parse" and args[-1] == "HEAD" and "--verify" in args else real(args, **kw)))
    _apply(1)
    assert checkout.events == [] and checkout.outcome["outcome"] == "failed"
    assert "could not read the commit" in checkout.outcome["error"]


def test_an_update_that_began_meanwhile_is_left_alone(checkout, monkeypatch):  # noqa: F811
    """Its breadcrumb was not there at the start, and it stays. MUTATION: drop the look - red."""
    checkout.release()
    other = {"recorded_head": "x", "target_tag": "v8"}

    def step(argv, cwd, env):
        uc.write_breadcrumb(other)
        return checkout.package_step(argv, cwd, env)

    monkeypatch.setattr(upd, "_run_shown", step)
    _apply(1)
    assert checkout.events == ["check"] and uc.read_last_update() == other
    assert "Another update" in checkout.outcome["error"]


@pytest.mark.parametrize("options", [["--yes"], ["--recover"]])
def test_a_second_updater_does_not_start(checkout, options):  # noqa: F811
    """It writes no result: a page would take it for the one of the run at work. The first holds the
    lock while it downloads, and a dry run needs none. MUTATION: do not take the lock; write a
    result - red."""
    from typer.testing import CliRunner
    checkout.release()
    uc.write_breadcrumb({"recorded_head": "x"})
    with uc.only_updater() as alone:
        assert alone
        second = CliRunner().invoke(upd.app, options)
        assert second.exit_code == 1 and any("Another VAF update is running" in m for m in checkout.said)
        assert checkout.events == [] and not checkout.result.exists() and checkout.breadcrumb.exists()
        assert CliRunner().invoke(upd.app, ["--dry-run"]).exit_code == 0
    uc.clear_breadcrumb()
    held = []
    checkout.monkeypatch.setattr(upd, "_run_shown", lambda argv, cwd, env: (
        held.append(uc.updater_running()) or checkout.package_step(argv, cwd, env)))
    assert CliRunner().invoke(upd.app, ["--yes"]).exit_code == 0
    assert held == [True, True] and uc.updater_running() is False


# ── what is run, and from where ──────────────────────────────────────────────

def test_the_update_installs_what_it_checked(checkout):  # noqa: F811
    """The new version's own script and locks, from one folder in the venv, with one cache for
    both runs; pip's temporary files lie there too. The files are the tag's, not the checkout's.
    MUTATION: read them from the working tree; another cache for the installation; drop the
    `finally` that removes the folder - red."""
    checkout.release()
    _apply()
    assert checkout.events == ["check", "stop", "install", "start"]
    check, install = checkout.steps
    for step in (check, install):
        assert step.lock == "# requirements.lock of 9.9.9" and step.set == "desktop"
        assert step.script == "# scripts/install_lock.py of 9.9.9"
        assert step.pip_lock == "# .github/requirements/pip.lock of 9.9.9"
        assert Path(step.cache).parents[1] == checkout.venv
        assert {step.env[name] for name in ("TMPDIR", "TEMP", "TMP")} == {step.env_tmp}
        assert Path(step.env_tmp).parents[1] == checkout.venv
        assert step.env["VAF_SKIP_POSTINSTALL"] == "1" and step.env["PATH"] == os.environ["PATH"]
    assert (check.cache, check.folder) == (install.cache, install.folder)
    assert check.project is None and install.project == str(checkout.root)
    assert '"1.0.0"' in check.version and '"9.9.9"' in install.version
    assert (check.breadcrumb, install.breadcrumb) == (False, True)
    assert checkout.left_downloads == [] and not checkout.breadcrumb.exists()
    assert run_git(checkout.root, "rev-parse", "HEAD") == run_git(checkout.remote, "rev-parse", "v9.9.9")


def test_a_tag_made_again_after_the_last_fetch_is_the_one_that_is_installed(checkout):  # noqa: F811
    """What was checked is what is checked out, also where the checkout still has the old tag.
    MUTATION: leave the local tag as it is - red."""
    checkout.release()
    run_git(checkout.root, "fetch", "-q", "--tags")
    checkout.release(**{"requirements.lock": "# made again\n"})
    _apply()
    assert checkout.steps[0].lock == "# made again"
    assert (checkout.root / "requirements.lock").read_text() == "# made again\n"


def test_a_branch_named_like_the_tag_is_not_checked_out(checkout):  # noqa: F811
    """git takes the branch. MUTATION: check out the name - red."""
    checkout.release()
    run_git(checkout.root, "branch", "v9.9.9")
    _apply()
    assert run_git(checkout.root, "rev-parse", "HEAD") == run_git(checkout.remote, "rev-parse", "refs/tags/v9.9.9")
    assert checkout.outcome["outcome"] == "succeeded"


def test_a_fetch_of_somebody_else_does_not_change_the_target(checkout, monkeypatch):  # noqa: F811
    """An editor fetches between the updater's fetch and its look at it. MUTATION: read
    FETCH_HEAD - red."""
    checkout.release()
    tag = run_git(checkout.remote, "rev-parse", "v9.9.9")
    checkout.files(checkout.remote, "9.9.10-not-released")
    run_git(checkout.remote, "commit", "-q", "-a", "-m", "not released")
    real = upd.run_git

    def with_an_editor(args, **kw):
        done = real(args, **kw)
        if args[0] == "fetch":
            run_git(checkout.root, "fetch", "-q", "origin", "main")
        return done

    monkeypatch.setattr(upd, "run_git", with_an_editor)
    _apply()
    assert checkout.steps[0].lock == "# requirements.lock of 9.9.9"
    assert run_git(checkout.root, "rev-parse", "HEAD") == tag
    assert "refs/vaf" not in run_git(checkout.root, "for-each-ref")


def test_nothing_is_installed_over_another_commit(checkout, monkeypatch):  # noqa: F811
    """A hook, or somebody at the same moment, moved the checkout on. MUTATION: drop the
    comparison - red."""
    checkout.release()
    real = upd.run_git

    def moved(args, **kw):
        done = real(args, **kw)
        if args[0] == "checkout" and len(checkout.events) == 2:
            run_git(checkout.root, "commit", "-q", "--allow-empty", "-m", "moved")
        return done

    monkeypatch.setattr(upd, "run_git", moved)
    _apply(1)
    assert checkout.events == ["check", "stop", "install", "start"]
    assert checkout.steps[-1].lock == "# requirements.lock of 1.0.0"
    assert checkout.outcome["outcome"] == "rolled_back"


@pytest.mark.parametrize("server", [True, False])
def test_an_older_version_is_installed_with_the_script_of_this_one(checkout, monkeypatch, server):  # noqa: F811
    """0.1.0a39 and older have no install_lock.py and no lock for servers, 0.1.0a36 and older no
    lock of pip: this version's script and pip, the full lock of the older version. The checkout
    is clean afterwards. MUTATION: read the script only from the tag; name the headless set for
    every server - red."""
    monkeypatch.setattr(uc, "_server_mode", lambda: server)
    checkout.release(version="0.1.0a36", without=(LOCKS[1], *TOOLS))
    _apply(target_tag="v0.1.0a36")
    assert checkout.events == ["check", "stop", "install", "start"]
    for step in checkout.steps:
        assert (step.set, step.lock) == ("desktop", "# requirements.lock of 0.1.0a36")
        for name, text in zip(TOOLS, (step.pip_lock, step.script)):
            assert text == (ROOT / name).read_text(encoding="utf-8").strip()
    assert run_git(checkout.root, "status", "--porcelain") == ""
    assert not (checkout.root / TOOLS[1]).exists()


def test_a_server_installs_the_headless_lock(checkout, monkeypatch):  # noqa: F811
    """MUTATION: ignore server mode in package_set - red."""
    monkeypatch.setattr(uc, "_server_mode", lambda: True)
    checkout.release()
    _apply()
    assert [(s.set, s.lock) for s in checkout.steps] == [("headless", "# requirements-headless.lock of 9.9.9")] * 2


def test_a_version_without_a_lock_is_refused_with_the_way_to_go(checkout, monkeypatch):  # noqa: F811
    """MUTATION: install it from its ranges, or refuse without the commands - red."""
    monkeypatch.setattr(upd.service, "next_start_has_a_window", lambda: False)
    checkout.release(version="0.0.9", without=LOCKS)
    before = snapshot(checkout.root)
    _apply(1, target_tag="v0.0.9")
    assert checkout.events == [] and snapshot(checkout.root) == before
    assert checkout.outcome["outcome"] == "failed" and not checkout.breadcrumb.exists()
    commands = uc.replace_python_commands("v0.0.9", window=False)
    assert "\n".join(commands) in checkout.outcome["error"]
    assert [m.strip() for m in checkout.said if m.strip() in commands] == commands


def test_a_git_that_does_not_end_is_no_missing_lock(checkout, monkeypatch):  # noqa: F811
    """MUTATION: take every failed read for a file the version does not have - red."""
    checkout.release()
    real = upd.run_git
    monkeypatch.setattr(upd, "run_git", lambda args, **kw: (
        (-1, "", "timed out") if args[0] == "show" and "headless" in args[1] else real(args, **kw)))
    _apply(1)
    assert checkout.events == [] and "timed out" in checkout.outcome["error"]


def test_the_downloads_lie_in_the_venv_and_an_old_leftover_goes(tmp_path, monkeypatch):
    """A killed run cannot clean up. A folder of today may belong to a run that is going on.
    MUTATION: drop the age, or the removal - red."""
    monkeypatch.setattr(upd, "sys", types.SimpleNamespace(prefix=str(tmp_path), base_prefix="/usr"))
    old, today, other = (tmp_path / n for n in ("vaf-update-old", "vaf-update-now", "lib"))
    for folder in (old, today, other):
        (folder / "cache").mkdir(parents=True)
    for folder in (old, other):
        os.utime(folder, (1, 1))
    made = upd._new_download_folder()
    assert made.parent == tmp_path and not old.exists() and today.exists() and other.exists()
    monkeypatch.setattr(upd, "sys", types.SimpleNamespace(prefix="/usr", base_prefix="/usr"))
    assert upd._downloads_parent() is None


# ── a failure after the stop ─────────────────────────────────────────────────

def test_a_failed_update_brings_back_the_commit_and_its_packages(checkout, monkeypatch):  # noqa: F811
    """The new version was never started: a second start would leave it running over the old files.
    MUTATION: install the new version's lock in the rollback; leave the downloads; look at the
    version after the start - red."""
    checkout.release()
    before = snapshot(checkout.root)[0], run_git(checkout.root, "rev-parse", "HEAD")

    def not_the_version(target):
        raise upd._UpdateError("post-update version check failed")

    monkeypatch.setattr(upd, "_verify", not_the_version)
    _apply(1)
    assert checkout.events == ["check", "stop", "install", "install", "start"]
    back = checkout.steps[-1]
    assert (back.lock, back.script) == ("# requirements.lock of 1.0.0", "# scripts/install_lock.py of 1.0.0")
    assert back.project == str(checkout.root) and '"1.0.0"' in back.version
    assert back.cache == checkout.steps[0].cache
    assert (files_of(checkout.root), run_git(checkout.root, "rev-parse", "HEAD")) == before
    assert checkout.outcome["outcome"] == "rolled_back" and not checkout.breadcrumb.exists()
    assert checkout.left_downloads == []


def test_a_reason_in_the_installation_reaches_the_result(checkout):  # noqa: F811
    """The connection ends between the check and the installation."""
    checkout.release()
    checkout.answers = [(0, []), (5, [SENTENCES[5]])]
    _apply(1)
    assert checkout.events == ["check", "stop", "install", "install", "start"]
    assert (checkout.outcome["outcome"], checkout.outcome["error_code"]) == ("rolled_back", "package_download")


@pytest.mark.parametrize("tray", [True, False])
def test_packages_that_cannot_be_put_back_name_the_command(checkout, monkeypatch, tray):  # noqa: F811
    """The old version runs again, and the text holds what to type, whole. No code goes with it:
    an interface would show its own sentence in place of the commands. MUTATION: keep the code;
    put the commands after an uncut reason - red."""
    checkout.release()
    if tray:
        monkeypatch.setattr(upd, "_stop_service", lambda: upd.instance.Instance(pid=1, mode="tray"))
    monkeypatch.setattr(upd.service, "_relaunch_mode", lambda previous: previous.mode if previous else "headless")
    checkout.answers = [(0, []), (3, ["y" * 900]), (5, ["z" * 900])]
    _apply(1)
    assert checkout.events[-1] == "start"
    result = checkout.outcome
    assert (result["outcome"], result["error_code"]) == ("rolled_back", None)
    typed = upd.command_to_type([sys.executable, "-I", str(checkout.root / TOOLS[1]), "--set", "desktop"])
    commands = "\n".join(uc.commands_around([typed], window=tray))
    assert commands in result["error"], result["error"]
    left = uc.read_update_result()["by_hand"]
    assert left["commands"] == uc.commands_around([typed], window=tray)
    assert left["folder"] == str(checkout.root) and left["solve_first"] is True
    assert "Solve the cause above first" in result["error"]
    # The errors alone: an interface says in its own language what to do about them.
    assert left["reason"].split("\n")[-1] == "z" * 300 and "y" * 200 in left["reason"]
    assert "pip install -e" not in "\n".join(checkout.said)
    assert any(commands in m for m in checkout.said)


def test_what_needs_powershell_is_said_below_the_commands(checkout, monkeypatch, typed_vaf):  # noqa: F811
    """On a line of its own, and only where it is so. MUTATION: drop the note; add it always - red."""
    from vaf.core import python_start
    checkout.release()
    for needed in (True, False):
        monkeypatch.setattr(uc, "powershell_only", lambda commands: needed)
        checkout.answers = [(0, []), (1, ["y"]), (5, ["z"])]
        _apply(1)
        lines = checkout.outcome["error"].splitlines()
        assert lines[lines.index(f"{typed_vaf} start") + 1:] == ([python_start.POWERSHELL_NOTE] if needed else [])
        assert uc.read_update_result()["by_hand"]["powershell"] is needed


def _interrupted(checkout, monkeypatch, old_files):  # noqa: F811
    """An update of an older version that ended after the checkout: 9.9.9 lies on the disk."""
    checkout.release(version="0.9.0", **old_files)
    run_git(checkout.root, "fetch", "-q", "--tags")
    run_git(checkout.root, "checkout", "-q", "v0.9.0")
    old = run_git(checkout.root, "rev-parse", "HEAD")
    checkout.release()
    run_git(checkout.root, "fetch", "-q", "--tags")
    run_git(checkout.root, "checkout", "-q", "v9.9.9")
    uc.write_breadcrumb({"recorded_head": old, "branch": "HEAD", "from_version": "0.9.0", "target_tag": "v9.9.9"})
    return old


@pytest.mark.parametrize("without", [(), (LOCKS[1], *TOOLS)])
def test_recover_brings_back_the_commit_and_its_packages(checkout, monkeypatch, without):  # noqa: F811
    """With the old version's own script, or the running version's where it has none, which the
    checkout then removes from the folder. MUTATION: read the files after the checkout; use the
    target's lock - red."""
    old = _interrupted(checkout, monkeypatch, {"without": without})
    # The updater that runs is the one in the folder, so the checkout takes its files away.
    monkeypatch.setattr(upd, "__file__", str(checkout.root / "vaf" / "cli" / "cmd" / "update.py"))
    upd._recover()
    (step,) = checkout.steps
    assert step.lock == "# requirements.lock of 0.9.0" and step.project == str(checkout.root)
    assert step.script == f"# scripts/install_lock.py of {'9.9.9' if without else '0.9.0'}"
    assert run_git(checkout.root, "rev-parse", "HEAD") == old
    assert run_git(checkout.root, "status", "--porcelain") == ""
    assert checkout.outcome["outcome"] == "rolled_back" and checkout.outcome["error"] is None
    assert checkout.left_downloads == [] and not checkout.breadcrumb.exists()


@pytest.mark.parametrize("without", [(), TOOLS])
def test_recover_without_a_connection_names_the_command(checkout, monkeypatch, without):  # noqa: F811
    """A version without the script has its own installer for that. MUTATION: name a script that is
    not there; report success - red."""
    _interrupted(checkout, monkeypatch, {"without": without})
    checkout.answers = [(5, [SENTENCES[5]])]
    with pytest.raises(typer.Exit) as ended:
        upd._recover()
    assert ended.value.exit_code == 1
    error = checkout.outcome["error"]
    assert SENTENCES[5] in error and ("install_lock.py" in error) is (not without)
    assert (uc.installer_command() in error.splitlines()) is bool(without)


# ── a downloaded archive ─────────────────────────────────────────────────────

@pytest.fixture
def archive(checkout, tmp_path, monkeypatch):  # noqa: F811
    """The installation is a folder without git; the official repository is the remote."""
    folder = tmp_path / "archive"
    shutil.copytree(checkout.root, folder, ignore=shutil.ignore_patterns(".git"))
    checkout.root = folder
    monkeypatch.setattr(upd, "_repo_root", lambda: folder)
    monkeypatch.setattr(upd, "_REPO_URL", str(checkout.remote))
    checkout.release()
    return checkout


@pytest.mark.parametrize("how", ["check", "stopped by hand", "fetch"])
def test_an_archive_whose_check_fails_stays_an_archive(archive, monkeypatch, how):
    """No `.git` is left, read-only objects included. MUTATION: keep it; remove it for an ordinary
    error only - red."""
    before = files_of(archive.root)
    if how == "check":
        archive.answers = [(3, [SENTENCES[3]])]
        _apply(1)
    elif how == "fetch":
        monkeypatch.setattr(upd, "_REPO_URL", str(archive.remote / "none"))
        _apply(1)
    else:
        def interrupted(*a):
            raise KeyboardInterrupt
        monkeypatch.setattr(upd, "_run_shown", interrupted)
        with pytest.raises(KeyboardInterrupt):
            _apply()
    assert not (archive.root / ".git").exists() and files_of(archive.root) == before
    assert "stop" not in archive.events and archive.left_downloads == []
    assert archive.result.exists() is (how != "stopped by hand")


def _killed_while_loading(archive, monkeypatch):
    """What a killed run leaves: a `.git` without a commit, the downloads, no result."""
    with monkeypatch.context() as m:
        def killed(*a):
            raise KeyboardInterrupt
        m.setattr(upd, "_run_shown", killed)
        m.setattr(upd, "_remove_git_folder", lambda root: None)
        m.setattr(upd.shutil, "rmtree", lambda *a, **k: None)
        with pytest.raises(KeyboardInterrupt):
            _apply()
    assert (archive.root / ".git").is_dir() and not archive.result.exists()
    assert subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=archive.root).returncode == 1


@pytest.mark.parametrize("ran_again", [False, True])
def test_an_archive_whose_update_was_killed_can_be_updated(archive, monkeypatch, ran_again, typed_vaf):  # noqa: F811
    """Also one where a run or `--recover` in between left a breadcrumb that names no commit.
    MUTATION: ask only whether there is a repository; take the failed `rev-parse HEAD` as its text;
    let the recovery go back to nothing - red."""
    _killed_while_loading(archive, monkeypatch)
    if ran_again:
        uc.write_breadcrumb({"recorded_head": "HEAD", "branch": "HEAD", "from_version": "1.0.0",
                             "target_tag": "v9.9.9"})
        before = files_of(archive.root)
        with pytest.raises(typer.Exit) as ended:
            upd._recover()
        assert ended.value.exit_code == 1 and files_of(archive.root) == before
        assert archive.outcome["outcome"] == "recover_needed" and archive.breadcrumb.exists()
        assert archive.outcome["by_hand"]["commands"] == [f"{typed_vaf} update --tag v9.9.9"]
    _apply()
    assert archive.events == ["check", "stop", "install", "start"]
    assert run_git(archive.root, "rev-parse", "HEAD") == run_git(archive.remote, "rev-parse", "v9.9.9")
    assert archive.outcome["outcome"] == "succeeded" and not archive.breadcrumb.exists()


def _cut_off_in_the_reset(archive):
    """git writes the files, then the index, then the branch; here it got as far as the index."""
    run_git(archive.root, "init", "-q")
    run_git(archive.root, "fetch", "-q", "--depth", "1", str(archive.remote), "tag", "v9.9.9")
    run_git(archive.root, "read-tree", "v9.9.9")
    run_git(archive.root, "checkout-index", "-f", "-a")
    uc.write_breadcrumb({"recorded_head": "", "branch": "", "from_version": "1.0.0", "target_tag": "v9.9.9"})


def test_an_archive_cut_off_in_the_reset_goes_on(archive, monkeypatch, typed_vaf):  # noqa: F811
    """Its files are the new version's, and the release after it is out by now: the index is the
    one of the release it had fetched. MUTATION: ask for an empty index; compare with the newest
    release; take "up to date" for done - red."""
    _cut_off_in_the_reset(archive)
    monkeypatch.setattr(upd, "__version__", "9.9.9")
    _apply(1)
    assert archive.events == [] and archive.outcome["outcome"] == "recover_needed"
    assert archive.outcome["by_hand"]["commands"] == [f"{typed_vaf} update --tag v9.9.9"]
    archive.release("9.9.10")
    _apply(target_tag="v9.9.10")
    assert archive.events == ["check", "stop", "install", "start"]
    assert run_git(archive.root, "rev-parse", "HEAD") == run_git(archive.remote, "rev-parse", "v9.9.10")


def _state(root):
    return (files_of(root), run_git(root, "ls-files", "-s"), run_git(root, "for-each-ref"),
            (root / ".git" / "HEAD").read_bytes(), (root / ".git" / "config").read_bytes())


def _own_repository(checkout, how):  # noqa: F811
    """A `.git` without a commit that is no cut off conversion. Returns what the update says."""
    root = checkout.root
    if how in ("staged", "tagged", "changed after the reset", "added after the reset"):
        shutil.move(root / ".git", root.parent / "git-of-before")
        if how in ("staged", "tagged"):
            run_git(root, "init", "-q")
            run_git(root, "remote", "add", "origin", "https://example.invalid/mine.git")
        else:
            _cut_off_in_the_reset(checkout)
    elif how == "emptied branch":
        (root / ".git" / "refs" / "heads" / "main").write_bytes(b"")
        (root / ".git" / "packed-refs").unlink(missing_ok=True)
    else:
        run_git(root, "checkout", "-q", "--orphan", "mine")
        if how == "orphan, packed":
            run_git(root, "pack-refs", "--all")
            assert not (root / ".git" / "refs" / "heads" / "main").exists()
        else:
            (root / ".git" / "packed-refs").unlink(missing_ok=True)
    (root / "requirements.txt").write_text("changed by the person\n")
    (root / "own.txt").write_text("a file of the person\n")
    if how == "changed after the reset":
        return "local changes"
    if how == "added after the reset":       # git lists it first, and its state begins with a space
        run_git(root, "checkout-index", "-f", "-a")
        (root / ".aaa").write_text("a file of the person\n")
        run_git(root, "add", "-N", ".aaa")
        return "local changes"
    if how != "emptied branch":
        run_git(root, "add", "-A")
    if how == "tagged":
        run_git(root, "tag", "vmine", run_git(root, "write-tree"))
    return "local changes" if how in ("staged", "tagged") else "could not read the commit"


@pytest.mark.parametrize("command", ["update", "dry run", "recover"])
@pytest.mark.parametrize("how", ["staged", "tagged", "changed after the reset",
                                 "added after the reset", "orphan", "orphan, packed", "emptied branch"])
def test_a_repository_of_a_person_is_never_reset(checkout, how, command):  # noqa: F811
    """No file, staged file, branch or `origin` changes, VAF is not stopped, and the button does not
    do it either: it is off, or runs into the same end. MUTATION: take any `.git` without a commit
    for a cut off conversion; do not look into the index; do not look whether the files still are
    the index's; look for the branch of HEAD only; take every tag for a fetched release; strip
    what git lists - red."""
    checkout.release()
    reason = _own_repository(checkout, how)
    before = _state(checkout.root)
    if command == "recover":
        uc.write_breadcrumb({"recorded_head": "", "from_version": "1.0.0", "target_tag": "v9.9.9"})
        with pytest.raises(typer.Exit) as ended:
            upd._recover()
        assert ended.value.exit_code == 1 and checkout.breadcrumb.exists()
    else:
        _apply(0 if (command, reason) == ("dry run", "local changes") else 1, dry_run=command == "dry run")
        assert any(reason in line for line in checkout.said)
        assert checkout.result.exists() is (command == "update")
        assert command == "dry run" or reason in checkout.outcome["error"]
    assert _state(checkout.root) == before and checkout.events == []
    # What the button asks: no terminal, no conversion.
    assert uc.describe_update_ability(checkout.root)[0] is (reason != "local changes")


@pytest.mark.parametrize("what", ["staged", "committed"])
def test_files_a_person_adds_during_the_download_end_the_conversion(archive, monkeypatch, what):
    """MUTATION: look at them only before the download; remove the `.git` they are in - red."""
    def step(argv, cwd, env):
        run_git(archive.root, "add", "requirements.txt")
        if what == "committed":
            run_git(archive.root, "commit", "-q", "-m", "mine")
        return archive.package_step(argv, cwd, env)

    monkeypatch.setattr(upd, "_run_shown", step)
    before = files_of(archive.root)
    _apply(1)
    assert archive.events == ["check"] and files_of(archive.root) == before
    assert run_git(archive.root, "ls-files") == "requirements.txt"


@pytest.mark.parametrize("cut_off_before", [False, True])
@pytest.mark.parametrize("what", ["staged", "committed"])
def test_files_a_person_adds_during_the_stop_are_kept(archive, monkeypatch, what, cut_off_before):
    """Nothing is reset and VAF runs again. MUTATION: look at them only before the stop; leave VAF
    stopped; keep the breadcrumb of this run - red."""
    if cut_off_before:
        _cut_off_in_the_reset(archive)
    crumb = uc.read_last_update()
    stop = upd._stop_service

    def stopping():
        (archive.root / "own.txt").write_text("a file of the person\n")
        run_git(archive.root, "add", "own.txt")
        if what == "committed":
            run_git(archive.root, "commit", "-q", "-m", "mine")
        return stop()

    monkeypatch.setattr(upd, "_stop_service", stopping)
    before = files_of(archive.root)
    _apply(1)
    assert archive.events == ["check", "stop", "start"]
    assert files_of(archive.root) == {**before, "own.txt": files_of(archive.root)["own.txt"]}
    assert archive.outcome["outcome"] == "failed" and uc.read_last_update() == crumb


def test_an_archive_cut_off_twice_goes_on(archive):
    """The index is the first run's release, the breadcrumb the second one's. MUTATION: forget the
    earlier release - red."""
    _cut_off_in_the_reset(archive)
    archive.release("9.9.10")
    uc.write_breadcrumb({"recorded_head": "", "target_tag": "v9.9.10", "earlier_tags": upd._fetched_tags()})
    _apply(target_tag="v9.9.10")
    assert archive.events == ["check", "stop", "install", "start"]


def test_an_archive_becomes_a_checkout_whatever_format_git_prefers(archive, monkeypatch):
    """MUTATION: leave the format to git's settings - red where git knows reftable."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "init.defaultRefFormat")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "reftable")
    _apply()
    assert archive.events == ["check", "stop", "install", "start"]
    assert not (archive.root / ".git" / "reftable").exists()


def test_a_recovery_of_another_version_is_no_success(archive):
    """The person put a version of their own into the folder. MUTATION: record "succeeded"
    whatever lies there - red."""
    _cut_off_in_the_reset(archive)
    run_git(archive.root, "commit", "-q", "-m", "mine")
    upd._recover()
    assert archive.outcome["outcome"] == "rolled_back" and not archive.breadcrumb.exists()


def test_an_archive_whose_packages_fail_names_what_finishes_it(archive, monkeypatch, typed_vaf):  # noqa: F811
    """The new files lie there, VAF is stopped, and there is no way back. "Up to date" would leave
    it so. MUTATION: say `vaf update`; clear the breadcrumb; let the recovery record a way back it
    did not go - red."""
    archive.answers = [(0, []), (5, ["No connection."])]
    _apply(1)
    typed = upd.command_to_type([sys.executable, "-I", str(archive.root / TOOLS[1]), "--set", "desktop"])
    for again in range(2):
        left = archive.outcome
        assert left["outcome"] == "recover_needed" and archive.breadcrumb.exists()
        assert archive.events == ["check", "stop", "install"]
        if not again:
            assert left["by_hand"]["commands"] == [typed, f"{typed_vaf} update --recover"]
            assert left["by_hand"]["reason"] == "No connection." and left["by_hand"]["solve_first"] is True
            monkeypatch.setattr(upd, "__version__", "9.9.9")
            _apply(1)
    assert left["by_hand"]["commands"] == [f"{typed_vaf} update --recover"]
    archive.answers = [(5, ["No connection."])]
    with pytest.raises(typer.Exit):
        upd._recover()
    assert archive.outcome["by_hand"]["commands"] == [typed, f"{typed_vaf} update --recover"]
    assert archive.outcome["outcome"] == "recover_needed" and archive.breadcrumb.exists()
    upd._recover()
    assert archive.steps[-1].lock == "# requirements.lock of 9.9.9" and archive.events[-1] == "start"
    assert archive.outcome["outcome"] == "succeeded" and not archive.breadcrumb.exists()


def test_an_archive_that_could_not_be_reset_names_the_version(archive, monkeypatch, typed_vaf):  # noqa: F811
    """A part of its files may be the new version's. MUTATION: say `vaf update` alone - red."""
    real = upd.run_git
    with monkeypatch.context() as m:
        m.setattr(upd, "run_git", lambda args, **kw: (1, "", "disk full") if args[0] == "reset" else real(args, **kw))
        _apply(1)
    assert archive.events == ["check", "stop"] and archive.outcome["outcome"] == "recover_needed"
    assert archive.outcome["by_hand"]["commands"] == [f"{typed_vaf} update --tag v9.9.9"]
    assert "disk full" in archive.outcome["by_hand"]["reason"]
    _apply(target_tag="v9.9.9")
    assert archive.outcome["outcome"] == "succeeded"


@pytest.mark.parametrize("dry_run", [True, False])
def test_up_to_date_does_not_hide_a_cut_off_update(checkout, monkeypatch, dry_run, typed_vaf):  # noqa: F811
    """Killed after the checkout: the files are the new version's, the packages are not.
    MUTATION: say "Already up to date" - red."""
    monkeypatch.setattr(upd, "__version__", "9.9.9")
    uc.write_breadcrumb({"recorded_head": "x", "target_tag": "v9.9.9"})
    _apply(1, dry_run=dry_run)
    assert any(f"{typed_vaf} update --recover" in line for line in checkout.said)
    assert not any("up to date" in line for line in checkout.said) and checkout.breadcrumb.exists()
    if not dry_run:
        assert checkout.outcome["by_hand"]["commands"] == [f"{typed_vaf} update --recover"]
    uc.clear_breadcrumb()
    _apply(0, dry_run=dry_run)
    assert any("Already up to date" in line for line in checkout.said)


@pytest.mark.parametrize("when", ["before", "during the download", "recover"])
def test_a_lock_git_left_behind_ends_the_run_before_the_stop(checkout, monkeypatch, when):  # noqa: F811
    """git would refuse the checkout with VAF stopped. MUTATION: look only at the start, or only
    after the download - red."""
    checkout.release()
    lock = checkout.root / ".git" / "index.lock"

    def step(argv, cwd, env):
        lock.touch()
        return checkout.package_step(argv, cwd, env)

    if when == "during the download":
        monkeypatch.setattr(upd, "_run_shown", step)
    else:
        lock.touch()
    if when == "recover":
        uc.write_breadcrumb({"recorded_head": run_git(checkout.root, "rev-parse", "HEAD"), "target_tag": "v9.9.9"})
        with pytest.raises(typer.Exit):
            upd._recover()
        assert checkout.breadcrumb.exists()
    else:
        _apply(1)
    assert checkout.events == (["check"] if when == "during the download" else [])
    assert any(str(lock) in line and "delete it" in line for line in checkout.said)


def test_an_archive_killed_after_its_conversion_gets_its_packages(archive):
    """The new files lie there and no version was before. MUTATION: go back to a branch named
    main - red, where git names the first branch another way."""
    _apply()
    run_git(archive.root, "branch", "-m", "trunk")
    archive.steps.clear()
    uc.write_breadcrumb({"recorded_head": "", "branch": "", "from_version": "1.0.0", "target_tag": "v9.9.9"})
    upd._recover()
    assert [s.lock for s in archive.steps] == ["# requirements.lock of 9.9.9"]
    assert not archive.breadcrumb.exists() and archive.outcome["outcome"] == "succeeded"


def test_an_archive_with_a_git_folder_of_its_own_keeps_it(archive):
    """Only a `.git` this run created goes. MUTATION: remove it without asking whose it is - red."""
    (archive.root / ".git").mkdir()
    (archive.root / ".git" / "note").write_bytes(b"mine")
    archive.answers = [(3, [SENTENCES[3]])]
    _apply(1)
    assert (archive.root / ".git" / "note").read_bytes() == b"mine"


def test_an_archive_becomes_a_checkout_of_the_checked_version(archive):
    _apply()
    assert archive.events == ["check", "stop", "install", "start"]
    assert run_git(archive.root, "rev-parse", "HEAD") == run_git(archive.remote, "rev-parse", "v9.9.9")
    assert archive.steps[0].lock == "# requirements.lock of 9.9.9"
    assert (archive.root / "requirements.lock").read_text() == "# requirements.lock of 9.9.9\n"


# ── the web interface's packages ─────────────────────────────────────────────

@pytest.mark.parametrize("output, outcome", [
    (["npm error code EINTEGRITY"], "rolled_back"), (["npm error code ENOTFOUND"], "succeeded")])
def test_a_web_package_with_another_checksum_ends_the_update(checkout, monkeypatch, output, outcome):  # noqa: F811
    """Any other failure of npm stays a warning. Only `npm ci` runs, once in each direction: npm
    must not resolve the versions again. The rollback does not end on it. MUTATION: `npm install`
    as a second try; ignore the checksum; let the rollback raise - red."""
    checkout.release(**{"web/package-lock.json": '{"new": 1}\n'})
    monkeypatch.setattr(node_runtime, "find", lambda name: "npm")
    monkeypatch.setattr(node_runtime, "child_env", lambda tool, base=None: {})
    npm = []

    def step(argv, cwd, env):
        if argv[0] != "npm":
            return checkout.package_step(argv, cwd, env)
        npm.append((argv[1:], Path(cwd).name))
        return 1, output

    monkeypatch.setattr(upd, "_run_shown", step)
    _apply(1 if outcome == "rolled_back" else None)
    assert npm == [(["ci"], "web")] * (2 if outcome == "rolled_back" else 1)
    assert checkout.outcome["outcome"] == outcome
    assert checkout.outcome["error_code"] == ("package_checksum" if outcome == "rolled_back" else None)
    assert checkout.events[-1] == "start"


def test_the_output_of_a_step_is_shown_and_its_last_lines_kept(monkeypatch, tmp_path):
    """MUTATION: drop the error output; keep empty lines - red."""
    shown = []
    monkeypatch.setattr(upd.UI, "console", types.SimpleNamespace(print=lambda m, **k: shown.append((m, k))))
    code, said = upd._run_shown(
        [sys.executable, "-I", "-c", "import sys; print('[a]'); print(); sys.stdout.flush();"
         "print('b', file=sys.stderr); sys.exit(3)"], tmp_path, dict(os.environ))
    assert (code, said) == (3, ["[a]", "b"]) and [m for m, _ in shown] == ["[a]", "", "b"]
    assert all(k == {"soft_wrap": True, "markup": False, "highlight": False} for _, k in shown)


# ── with the real script and the real pip ────────────────────────────────────

@pytest.fixture(scope="module")
def packages(tmp_path_factory):
    return World(tmp_path_factory.mktemp("update-packages"))


@pytest.fixture
def index(packages):
    """The index folder over HTTP, with the caching PyPI allows for a file. ``.loaded`` are the
    files that were asked for, by name."""
    loaded = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a):
            super().__init__(*a, directory=str(packages.index))

        def end_headers(self):
            if self.path.endswith(".whl"):
                loaded.append(self.path.rsplit("/", 1)[-1])
                self.send_header("Cache-Control", "max-age=365000000, immutable, public")
            super().end_headers()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield types.SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/", loaded=loaded)
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def real(checkout, packages, index, monkeypatch):  # noqa: F811
    """The package step for real, in the throwaway venv. 1.0.0 locks alpha-pkg 0.9 and is installed,
    9.9.9 locks 1.0."""
    done = []

    def step(argv, cwd, env):
        assert argv[0] == str(packages.python)
        run = REAL_RUN(argv, cwd=cwd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       timeout=600)
        done.append(run.stdout)
        checkout.events.append("check" if argv[-1] == "--check" else "install")
        return run.returncode, [line for line in run.stdout.splitlines() if line.strip()]

    popen = subprocess.Popen

    class WithPython(popen.__mro__[1]):
        def __init__(self, args, *rest, **kw):
            assert Path(args[0]) == packages.python or Path(args[0]).stem == "git", args
            super().__init__(args, *rest, **kw)

    REAL_RUN = subprocess.run
    monkeypatch.setattr(subprocess, "Popen", WithPython)
    monkeypatch.setattr(upd, "_run_shown", step)
    monkeypatch.setattr(upd, "sys", types.SimpleNamespace(
        executable=str(packages.python), version_info=sys.version_info))
    for name in [n for n in os.environ if n.upper().startswith("PIP_")] + ["PYTHONPATH"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("PIP_INDEX_URL", index.url)
    monkeypatch.setenv("PIP_TRUSTED_HOST", "127.0.0.1")     # pip caches nothing of a plain http host
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)

    def files(version, wrong=()):
        packages.locks(shared=(("alpha-pkg", version),), wrong=wrong)
        texts = {name: (packages.root / name).read_text() for name in
                 (*LOCKS, TOOLS[0], "pyproject.toml", "backend.py")}
        return {**texts, TOOLS[1]: (ROOT / TOOLS[1]).read_text(encoding="utf-8")}

    checkout.files(checkout.remote, "1.0.0", **files("0.9"))
    run_git(checkout.remote, "add", "-A")
    run_git(checkout.remote, "commit", "-q", "-m", "1.0.0 with packages")
    run_git(checkout.root, "pull", "-q")
    first = REAL_RUN([str(packages.python), "-I", str(ROOT / TOOLS[1]), "--root", str(checkout.root)],
                     capture_output=True, text=True, timeout=600)
    assert first.returncode == 0, first.stdout
    index.loaded.clear()
    return types.SimpleNamespace(checkout=checkout, output=done, files=files, loaded=index.loaded,
                                 alpha=lambda: packages.installed()["alpha-pkg"])


def test_the_real_steps_load_once_and_the_rollback_restores(real, packages, monkeypatch):
    """The installation takes every file from the check's download, and the rollback gives back the
    version of the old lock. MUTATION: another cache for the installation; the new lock in the
    rollback - red."""
    c = real.checkout
    c.release(**real.files("1.0"))
    seen = []

    def verify(version):
        seen.append(real.alpha())
        raise upd._UpdateError("post-update version check failed")

    monkeypatch.setattr(upd, "_verify", verify)
    _apply(1)
    assert c.events == ["check", "stop", "install", "install", "start"], real.output
    assert seen == ["1.0"] and real.alpha() == "0.9"
    # The check loads pip and setuptools for itself; the installation loads nothing again.
    assert [f for f in real.loaded if f.startswith("alpha")] == [
        "alpha_pkg-1.0-py3-none-any.whl", "alpha_pkg-0.9-py3-none-any.whl"], real.loaded
    assert len(real.loaded) == len(set(real.loaded)), real.loaded
    assert c.outcome["outcome"] == "rolled_back" and c.outcome["error"] == "post-update version check failed"
    assert c.left_downloads == []


def test_a_real_wrong_checksum_leaves_the_installation_as_it_was(real):
    c = real.checkout
    c.release(**real.files("1.0", wrong=("alpha-pkg",)))
    before = snapshot(c.root)
    _apply(1)
    assert c.events == ["check"] and real.alpha() == "0.9" and snapshot(c.root) == before
    assert (c.outcome["outcome"], c.outcome["error_code"]) == ("failed", "package_checksum")
    assert "did not match the checksum" in c.outcome["error"]
