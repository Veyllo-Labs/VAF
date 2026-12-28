# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import json
import types
from pathlib import Path

import pytest
import typer

import vaf.cli.cmd.update as upd
import vaf.core.update_check as uc


class FakeGit:
    """Records git calls; can inject a failure on a given subcommand."""

    def __init__(self):
        self.calls = []
        self.fail_on = None  # e.g. "checkout" -> that subcommand always fails
        self.fail_checkout_to = None  # fail `checkout <ref>` only for this ref (target fails, rollback ok)
        self.checkout_err = "checkout failed"
        self.dirty = ""

    def __call__(self, args, cwd="."):
        a = list(args)
        self.calls.append(a)
        if a[:1] == ["rev-parse"] and "--show-toplevel" in a:
            return 0, "/fake/root", ""
        if a == ["rev-parse", "HEAD"]:
            return 0, "abcdef1234567890", ""
        if a[:2] == ["rev-parse", "--abbrev-ref"]:
            return 0, "main", ""
        if a[:1] == ["status"]:
            return 0, self.dirty, ""
        if a[:1] == ["checkout"]:
            ref = a[1] if len(a) > 1 else ""
            if self.fail_on == "checkout" or (self.fail_checkout_to and ref == self.fail_checkout_to):
                return 1, "", self.checkout_err
            return 0, "", ""
        if a and a[0] == self.fail_on:
            return 1, "", f"{self.fail_on} failed"
        return 0, "", ""


@pytest.fixture
def patched(monkeypatch, tmp_path):
    fg = FakeGit()
    monkeypatch.setattr(upd, "run_git", fg)
    monkeypatch.setattr(upd, "is_git_repo", lambda p: True)
    # The fake root is not a real VAF tree on disk; the source-tree guard has
    # its own dedicated tests below.
    monkeypatch.setattr(uc, "is_source_tree", lambda p: True)

    events = {"stopped": 0, "started": 0, "modes": []}
    monkeypatch.setattr(upd.service, "cmd_stop", lambda: events.__setitem__("stopped", events["stopped"] + 1))

    def fake_relaunch(previous=None):
        events["started"] += 1
        events["modes"].append(previous.mode if previous is not None else None)
        return 4242

    monkeypatch.setattr(upd.service, "relaunch", fake_relaunch)
    # Nothing is running as far as the updater can tell. Patched, not left to
    # the real lookup: that one scans the process table and would find the
    # developer's own VAF.
    monkeypatch.setattr(upd.instance, "find_running", lambda: None)

    state = {"verify_version": "9.9.9", "pip_fail": False}

    def fake_run(cmd, **kw):
        if "pip" in cmd:
            return types.SimpleNamespace(returncode=1 if state["pip_fail"] else 0, stdout="", stderr="")
        if "--version" in cmd:
            return types.SimpleNamespace(returncode=0, stdout=state["verify_version"], stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(upd.subprocess, "run", fake_run)
    monkeypatch.setattr(upd, "_run_migrations", lambda: None)
    # The bridge's install works on the real vaf/whatsapp_node (it stages into a folder next to
    # node_modules), and the fake subprocess.run above is the global one; its own tests are in
    # test_whatsapp_outbound_model.py.
    monkeypatch.setattr(upd, "_install_bridge_deps", lambda: None)

    bc = tmp_path / "last_update.json"
    monkeypatch.setattr(uc, "last_update_breadcrumb_path", lambda: bc)
    rp = tmp_path / "update_result.json"
    monkeypatch.setattr(uc, "update_result_path", lambda: rp)
    monkeypatch.setattr(uc, "resolve_latest_release", lambda pre=None: ({
        "tag": "v9.9.9", "version": "9.9.9", "html_url": "u", "body": "", "prerelease": False
    }, None))
    # What a dry run and a ZIP install ask GitHub for; "" is "could not be read".
    monkeypatch.setattr(uc, "released_pyproject", lambda tag: "")
    return types.SimpleNamespace(git=fg, events=events, state=state, breadcrumb=bc, result=rp)


def _result(patched):
    """The recorded outcome file, parsed (None when no run wrote one)."""
    if not patched.result.exists():
        return None
    return json.loads(patched.result.read_text())


def test_apply_happy_path(patched):
    upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    seq = [c[0] for c in patched.git.calls]
    assert "fetch" in seq and "checkout" in seq
    assert patched.events["stopped"] == 1 and patched.events["started"] == 1
    assert not patched.breadcrumb.exists()  # cleared on success
    # The run's outcome is recorded: this is what the waiting dialog reads.
    r = _result(patched)
    assert r and r["outcome"] == "succeeded" and r["target_version"] == "9.9.9"


def test_apply_non_git_converts_and_resets(patched, monkeypatch):
    # A non-git (ZIP) install must be converted into a git checkout in place - git init + an origin
    # remote pointing at the official repo - and adopt the target tag via `git reset --hard`
    # (not `git checkout`, since there is no prior HEAD).
    monkeypatch.setattr(upd, "is_git_repo", lambda p: False)
    upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    calls = patched.git.calls
    heads = [c[0] for c in calls]
    assert "init" in heads                                   # converted to a git checkout
    assert any(c[0] == "remote" and uc.REPO_URL in c for c in calls)  # origin -> official repo
    assert ["reset", "--hard", "v9.9.9"] in calls            # adopts the tag
    assert "checkout" not in heads                           # never uses checkout in the non-git path
    assert patched.events["stopped"] == 1 and patched.events["started"] == 1
    assert not patched.breadcrumb.exists()                   # cleared on success


def test_apply_non_git_dry_run_changes_nothing(patched, monkeypatch):
    monkeypatch.setattr(upd, "is_git_repo", lambda p: False)
    with pytest.raises(typer.Exit):
        upd._apply(dry_run=True, assume_yes=True, target_tag=None)
    heads = [c[0] for c in patched.git.calls]
    assert "init" not in heads and "reset" not in heads and "fetch" not in heads
    assert patched.events["stopped"] == 0 and patched.events["started"] == 0


def test_apply_dirty_tree_aborts_without_touching_service(patched):
    patched.git.dirty = " M vaf/core/agent.py"
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 1
    assert patched.events["stopped"] == 0
    assert not patched.breadcrumb.exists()
    # An abort BEFORE anything was mutated: recorded as failed, so a
    # web-started run does not leave the dialog spinning against a server
    # that never went away.
    r = _result(patched)
    assert r and r["outcome"] == "failed" and "local changes" in (r["error"] or "")


def test_apply_checkout_failure_rolls_back(patched):
    patched.git.fail_checkout_to = "v9.9.9"  # only the target checkout fails; rollback checkout succeeds
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 1
    checkouts = [c for c in patched.git.calls if c[0] == "checkout"]
    assert len(checkouts) >= 2  # failed target checkout + rollback checkout
    assert patched.events["started"] >= 1
    assert not patched.breadcrumb.exists()
    # Rolled back and restarted on the old version: without this record the
    # outside world cannot tell the failure from "nothing ever happened".
    r = _result(patched)
    assert r and r["outcome"] == "rolled_back" and r["error"]


def test_apply_verify_failure_rolls_back(patched):
    patched.state["verify_version"] = "0.0.0"  # mismatch -> verify fails
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 1
    checkouts = [c for c in patched.git.calls if c[0] == "checkout"]
    assert len(checkouts) >= 2
    assert not patched.breadcrumb.exists()


def test_apply_dry_run_changes_nothing(patched, monkeypatch):
    msgs = _capture_ui(monkeypatch)
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=True, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 0
    seq = [c[0] for c in patched.git.calls]
    assert "fetch" not in seq and "checkout" not in seq
    assert patched.events["stopped"] == 0
    assert not patched.breadcrumb.exists()
    assert _result(patched) is None   # a dry run records no outcome
    # A clean tree has no churn: no (empty) restore step in the plan.
    assert any("nothing will be changed" in m for m in msgs)
    assert not any("restore updater-managed files" in m for m in msgs)


# The updater's own churn (web/package-lock.json, web/next-env.d.ts) is restored
# only once a real run is confirmed and past the tree check: a dry run, an abort
# and a declined prompt write nothing.

def _churn_restores(patched):
    return [c for c in patched.git.calls if c[:2] == ["checkout", "--"]]


def test_a_dry_run_leaves_the_updater_churn_in_place(patched, monkeypatch):
    msgs = _capture_ui(monkeypatch)
    patched.git.dirty = " M web/package-lock.json"
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=True, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 0
    assert not any(c[0] == "checkout" for c in patched.git.calls)
    steps = [m for m in msgs if m.startswith("  - ")]
    assert steps[0] == "  - restore updater-managed files: web/package-lock.json"
    # The churn is no reason to warn about a dirty tree.
    assert not any("local changes" in m for m in msgs)
    assert _result(patched) is None


def test_a_dry_run_with_real_edits_promises_no_restore(patched, monkeypatch):
    """Real edits abort a real run before the restore, so the plan must not list it."""
    msgs = _capture_ui(monkeypatch)
    patched.git.dirty = " M vaf/core/agent.py\n M web/package-lock.json"
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=True, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 0
    assert not any("restore updater-managed files" in m for m in msgs)
    assert any("would abort" in m for m in msgs)
    assert not any(c[0] == "checkout" for c in patched.git.calls)


def test_a_real_update_restores_the_churn_before_the_checkout(patched):
    patched.git.dirty = " M web/package-lock.json"
    upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    calls = patched.git.calls
    restore = calls.index(["checkout", "--", "web/package-lock.json"])
    # The fetch of the update itself; the one before it only looks at the target version.
    fetch = calls.index(["fetch", "origin", "--tags", "--force"])
    assert restore < fetch < calls.index(["checkout", "v9.9.9"])
    assert _result(patched)["outcome"] == "succeeded"


def test_an_aborted_or_declined_update_leaves_the_churn(patched, monkeypatch):
    # Real edits next to the churn: the run aborts on the tree check.
    patched.git.dirty = " M vaf/core/agent.py\n M web/package-lock.json"
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 1
    assert _churn_restores(patched) == []

    # Only the churn, and the person says no at the prompt.
    patched.git.calls.clear()
    patched.git.dirty = " M web/package-lock.json"
    monkeypatch.setattr(upd.UI, "prompt", lambda *a, **k: "n")
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=False, assume_yes=False, target_tag=None)
    assert ei.value.exit_code == 0
    assert _churn_restores(patched) == []
    assert patched.events["stopped"] == 0


def test_an_up_to_date_dry_run_plans_nothing_and_records_nothing(patched, monkeypatch):
    """No --tag and the installed version is the newest release: nothing to plan.
    `--dry-run --tag v<version>` is the way to preview a specific release."""
    msgs = _capture_ui(monkeypatch)
    monkeypatch.setattr(uc, "resolve_latest_release", lambda pre=None: ({
        "tag": f"v{upd.__version__}", "version": upd.__version__, "html_url": "u",
        "body": "", "prerelease": False}, None))
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=True, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 0
    assert any(f"Already up to date ({upd.__version__})." in m for m in msgs)
    # Two lines that fit 80 columns, the whole command on one of them.
    assert "Nothing to plan." in msgs
    hint = "Preview a specific release: vaf update --dry-run --tag v<version>"
    assert hint in msgs and len(hint) <= 80
    assert not any(c[0] == "status" for c in patched.git.calls)
    assert _result(patched) is None

    # A real run records the same sentence, so a waiting web dialog stops; no preview hint.
    msgs.clear()
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 0
    r = _result(patched)
    assert r and r["outcome"] == "failed" and "Already up to date" in r["error"]
    assert any("Already up to date" in m for m in msgs)
    assert not any("--dry-run --tag" in m for m in msgs)


def test_the_updater_says_nothing_with_an_em_dash():
    source = Path(upd.__file__).read_bytes().decode("utf-8")
    assert "nothing will be changed" in source
    assert "\u2014" not in source


def test_recover_with_breadcrumb_rolls_back(patched):
    patched.breadcrumb.write_text(json.dumps({
        "recorded_head": "deadbeef", "branch": "main",
        "from_version": "1.0.0", "target_tag": "v9.9.9",
    }))
    upd._recover()
    checkouts = [c for c in patched.git.calls if c[0] == "checkout"]
    assert checkouts and checkouts[0][1] == "deadbeef"
    assert not patched.breadcrumb.exists()
    # The interrupted update's final outcome, versions taken from the breadcrumb.
    r = _result(patched)
    assert r and r["outcome"] == "rolled_back"
    assert r["from_version"] == "1.0.0" and r["target_version"] == "9.9.9"


# ── _verify: exact version match, not substring (the alpha->stable false-pass) ──────────────────

def _fake_version_out(monkeypatch, text):
    monkeypatch.setattr(
        upd.subprocess, "run",
        lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout=text, stderr=""),
    )


def test_verify_rejects_substring_false_pass(monkeypatch):
    # The tree still reports the alpha build, but we targeted stable 0.1.0 -> must NOT pass
    # ('0.1.0' is a substring of 'Version: 0.1.0a1', which the old containment check accepted).
    _fake_version_out(monkeypatch, "Version: 0.1.0a1")
    with pytest.raises(upd._UpdateError):
        upd._verify("0.1.0")


def test_verify_accepts_exact_match(monkeypatch):
    _fake_version_out(monkeypatch, "Version: 0.1.0a1")
    upd._verify("0.1.0a1")  # exact -> no raise


def test_verify_accepts_bare_version_output(monkeypatch):
    _fake_version_out(monkeypatch, "9.9.9")  # output without the 'Version:' prefix
    upd._verify("9.9.9")


# ── rollback / recover honesty when the rollback checkout itself fails ──────────────────────────

def test_apply_failed_rollback_keeps_breadcrumb(patched):
    # Every checkout fails (target AND rollback) -> rollback cannot restore -> keep the breadcrumb,
    # do not restart the service, do not claim success.
    patched.git.fail_on = "checkout"
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 1
    assert patched.breadcrumb.exists()      # kept for `vaf update --recover`
    assert patched.events["started"] == 0   # no false restart on a failed rollback
    r = _result(patched)
    assert r and r["outcome"] == "recover_needed"


def test_recover_failed_checkout_keeps_breadcrumb(patched):
    patched.breadcrumb.write_text(json.dumps({"recorded_head": "deadbeef", "branch": "main"}))
    patched.git.fail_on = "checkout"
    with pytest.raises(typer.Exit) as ei:
        upd._recover()
    assert ei.value.exit_code == 1
    assert patched.breadcrumb.exists()      # not cleared -> retryable


# ── --tag escape-hatch: validation + explicit downgrade warning ─────────────────────────────────

def _capture_ui(monkeypatch):
    msgs = []
    for name in ("error", "warning", "info", "success", "print", "event"):
        monkeypatch.setattr(upd.UI, name, lambda *a, **k: msgs.append(" ".join(str(x) for x in a)))
    return msgs


def test_apply_invalid_tag_errors(patched):
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=False, assume_yes=True, target_tag="not-a-version")
    assert ei.value.exit_code == 1
    assert patched.events["stopped"] == 0   # bailed before touching the service
    assert not any(c[0] == "checkout" for c in patched.git.calls)


def test_apply_tag_downgrade_warns(patched, monkeypatch):
    msgs = _capture_ui(monkeypatch)
    # installed __version__ is the real 0.1.0a0; pinning to an older stable tag is a downgrade.
    with pytest.raises(typer.Exit):
        upd._apply(dry_run=True, assume_yes=True, target_tag="v0.0.1")
    assert any("DOWNGRADE" in m for m in msgs)


def test_is_vaf_source_tree_layouts(tmp_path):
    """Git checkouts and ZIP installs qualify; pip/foreign layouts do not."""
    # Empty dir (site-packages-like): no markers.
    assert not uc.is_source_tree(tmp_path)
    # Only the package marker (a wheel install DOES ship vaf/version.py).
    (tmp_path / "vaf").mkdir()
    (tmp_path / "vaf" / "version.py").write_text('__version__ = "0.0.0"\n', encoding="utf-8")
    assert not uc.is_source_tree(tmp_path)
    # Full source layout (checkout or ZIP): both markers present.
    (tmp_path / "requirements.txt").write_text("typer\n", encoding="utf-8")
    assert uc.is_source_tree(tmp_path)


def test_apply_refuses_non_source_layout(monkeypatch, tmp_path, capsys):
    """On a pip-install layout, _apply must exit with the pip hint before any action."""
    monkeypatch.setattr(upd, "_repo_root", lambda: tmp_path)
    with pytest.raises(typer.Exit) as ei:
        upd._apply(dry_run=True, assume_yes=True, target_tag=None)
    assert ei.value.exit_code == 1
    out = capsys.readouterr().out
    assert "pip install -U --pre vaf" in out


# ── the restart keeps the kind of VAF that was running ───────────────────────

def _tray_instance():
    from vaf.core.instance import Instance
    return Instance(pid=77, mode="tray", python="/venv/bin/python", cwd="/checkout")


def test_apply_restarts_the_kind_of_vaf_that_was_running(patched, monkeypatch):
    """A windowed desktop app is stopped and comes back windowed. The mode is
    asked BEFORE the stop, while the instance can still be identified; a
    restart that always chose headless took the window and tray icon away."""
    monkeypatch.setattr(upd.instance, "find_running", _tray_instance)
    upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert patched.events["stopped"] == 1
    assert patched.events["modes"] == ["tray"]


def test_rollback_restarts_the_same_kind_too(patched, monkeypatch):
    """The old version comes back the way it ran, not as a headless service."""
    monkeypatch.setattr(upd.instance, "find_running", _tray_instance)
    patched.git.fail_checkout_to = "v9.9.9"
    with pytest.raises(typer.Exit):
        upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert patched.events["modes"] == ["tray"]


def test_apply_with_nothing_running_starts_headless(patched):
    """No instance to copy: the documented default of `vaf start`."""
    upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert patched.events["modes"] == [None]


# ── a server keeps the headless set across updates ───────────────────────────

def _checkout_with_both_requirement_files(tmp_path):
    (tmp_path / "requirements.txt").write_text("-r requirements-headless.txt\n", encoding="utf-8")
    (tmp_path / uc.HEADLESS_REQUIREMENTS).write_text("typer\n", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("server_mode, expected", [
    (True, "requirements-headless.txt"),
    (False, "requirements.txt"),
])
def test_the_update_installs_the_requirements_file_of_this_installation(
        monkeypatch, tmp_path, server_mode, expected):
    """An update on a server installs the headless set again, so the desktop packages
    never come back with it. MUTATION: put the literal "requirements.txt" back into
    _install_python_deps - the server case goes red."""
    root = _checkout_with_both_requirement_files(tmp_path)
    monkeypatch.setattr(uc, "_server_mode", lambda: server_mode)
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw.get("cwd")))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(upd.subprocess, "run", fake_run)
    upd._install_python_deps(root)
    assert [c[0][-2:] for c in calls] == [["-e", "."], ["-r", expected]]
    assert all(cwd == str(root) for _, cwd in calls)


def test_the_rollback_installs_the_headless_set_on_a_server(patched, monkeypatch, tmp_path):
    """The rollback reinstalls through the same function, on the tree it went back to."""
    root = _checkout_with_both_requirement_files(tmp_path)
    monkeypatch.setattr(upd, "_repo_root", lambda: root)
    monkeypatch.setattr(uc, "_server_mode", lambda: True)
    pip = []
    real_run = upd.subprocess.run

    def recording_run(cmd, **kw):
        if "pip" in cmd:
            pip.append(cmd[-2:])
        return real_run(cmd, **kw)

    monkeypatch.setattr(upd.subprocess, "run", recording_run)
    patched.git.fail_checkout_to = "v9.9.9"   # the target checkout fails, the rollback runs
    with pytest.raises(typer.Exit):
        upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert ["-r", "requirements-headless.txt"] in pip
    assert ["-r", "requirements.txt"] not in pip


def test_the_dry_run_names_the_requirements_file_it_would_install(patched, monkeypatch, tmp_path):
    root = _checkout_with_both_requirement_files(tmp_path)
    monkeypatch.setattr(upd, "_repo_root", lambda: root)
    monkeypatch.setattr(uc, "_server_mode", lambda: True)
    msgs = _capture_ui(monkeypatch)
    with pytest.raises(typer.Exit):
        upd._apply(dry_run=True, assume_yes=True, target_tag=None)
    assert "  - pip install -e .  +  pip install -r requirements-headless.txt" in msgs


def test_the_dry_run_lists_the_bridge_dependency_step(patched, monkeypatch):
    """The real run installs the WhatsApp bridge's packages; the plan must say so.
    MUTATION: drop the line from the plan - red."""
    msgs = _capture_ui(monkeypatch)
    with pytest.raises(typer.Exit):
        upd._apply(dry_run=True, assume_yes=True, target_tag=None)
    assert ("  - npm ci in vaf/whatsapp_node (only if the bridge's packages differ from its lockfile)"
            in msgs)


def _web_tree(root):
    """A checkout with web/ manifests and an existing node_modules, as a ZIP install has it."""
    web = root / "web"
    (web / "node_modules").mkdir(parents=True)
    (web / "package.json").write_text("{}", encoding="utf-8")
    (web / "package-lock.json").write_text("{}", encoding="utf-8")
    return web


def _record_npm(monkeypatch, root):
    """Point the update at ``root`` with npm present, and record every npm call."""
    from vaf.core import node_runtime
    monkeypatch.setattr(upd, "_repo_root", lambda: root)
    monkeypatch.setattr(node_runtime, "find", lambda name: "npm")
    monkeypatch.setattr(node_runtime, "child_env", lambda tool, base=None: {})
    calls = []
    inner = upd.subprocess.run

    def run(cmd, **kw):
        if cmd and cmd[0] == "npm":
            calls.append(list(cmd))
        return inner(cmd, **kw)

    monkeypatch.setattr(upd.subprocess, "run", run)
    return calls


def test_a_converted_zip_install_reinstalls_the_web_packages(patched, monkeypatch, tmp_path):
    """A ZIP install converted to a git checkout has no previous commit, so there is no
    lockfile diff to decide by, and its node_modules exist: the old rule (reinstall only
    when node_modules is missing) kept the ZIP's packages, a vulnerable one included,
    while the update reported success.
    MUTATION: the call back to `_install_web_deps(root, cur_sha)` - red."""
    _web_tree(tmp_path)
    npm = _record_npm(monkeypatch, tmp_path)
    monkeypatch.setattr(upd, "is_git_repo", lambda p: False)
    upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert ["npm", "ci"] in npm
    assert _result(patched)["outcome"] == "succeeded"


def test_a_git_update_with_an_unchanged_lockfile_does_not_reinstall(patched, monkeypatch, tmp_path):
    """The counterpart: with a previous commit and no lockfile change, node_modules stay.
    MUTATION: force the web install on every update - red."""
    _web_tree(tmp_path)
    npm = _record_npm(monkeypatch, tmp_path)
    upd._apply(dry_run=False, assume_yes=True, target_tag=None)
    assert npm == []
    assert ["diff", "--name-only", "abcdef1234567890", "HEAD",
            "--", "web/package.json", "web/package-lock.json"] in patched.git.calls
