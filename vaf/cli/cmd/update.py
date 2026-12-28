# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF self-update.

`vaf update` targets the latest published GitHub Release (a git tag `v<version>`)
and updates the in-place git checkout: check that the new version supports this
Python -> stop service -> fetch + checkout tag ->
reinstall deps -> invalidate web build -> run migrations -> restart -> verify,
with rollback to the previous commit on any failure. See docs/setup/RELEASING.md.

Safety rests on a verified fact: build artifacts (bin/, web/.next, node_modules,
venv) and all user state (~/.vaf) live OUTSIDE the git tree, so `git checkout`
only swaps tracked source and rollback is another checkout.
"""
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import typer

from vaf import __version__
from vaf.cli.cmd import service
from vaf.core import instance
from vaf.core.python_start import child_env, vaf_command
from vaf.cli.cmd.git import is_git_repo, run_git
from vaf.cli.ui import UI
# The check half of updating (is a newer release published, when was that last
# asked, has an update been left unfinished) lives in the framework: the web
# server needs the same answers, and importing vaf.cli from vaf.core to get
# them would point the dependency the wrong way round. Applying an update is
# what stays here.
from vaf.core import update_check

app = typer.Typer(help="Check for and apply VAF updates")

GITHUB_REPO = update_check.GITHUB_REPO
_REPO_URL = update_check.REPO_URL


class _UpdateError(Exception):
    """A recoverable failure during an update; triggers rollback."""


def _update_command() -> str:
    return update_check.update_command_hint()


def update_notice() -> str:
    """The one-line 'update available' hint for a terminal's start, or "".

    Opt-out via the `update_check_on_start` config flag; throttled to one network
    check per day via an on-disk cache. Fully defensive - any error is ignored,
    and it never applies an update.
    """
    try:
        from vaf.core.config import Config
        if not Config.get("update_check_on_start", True):
            return ""
        info = update_check.cached_or_fetch_latest()
        if info and info.get("relevant") and info.get("version"):
            return f"Update available: {__version__} -> {info['version']}. Run `{_update_command()}`."
    except Exception:
        pass
    return ""


def maybe_notify_update() -> None:
    """Print `update_notice()`, where the start's output stays readable (the prompt interfaces;
    the full-screen app shows it in its transcript)."""
    line = update_notice()
    if line:
        UI.event("Update", line)


# ── checkout / paths ─────────────────────────────────────────────────────────

def _repo_root() -> Path:
    guess = Path(__file__).resolve().parents[3]
    code, out, _ = run_git(["rev-parse", "--show-toplevel"], cwd=str(guess))
    if code == 0 and out.strip():
        return Path(out.strip())
    return guess


def _git(root: Path, *args):
    code, out, err = run_git(list(args), cwd=str(root))
    return code, (out or "").strip(), (err or "").strip()


# ── update steps (each effect goes through a mockable seam) ───────────────────

def _stop_service():
    """Stop the running VAF and return what it was (vaf/core/instance.py), so
    the restart after the checkout swap brings back the same kind: a windowed
    desktop app returns windowed, a headless service stays headless. Asked
    BEFORE the stop, while the instance can still be identified."""
    previous = instance.find_running()
    try:
        service.cmd_stop()
    except typer.Exit as e:  # server mode delegates to systemctl and raises Exit(rc)
        if e.exit_code not in (0, None):
            raise _UpdateError("failed to stop the VAF service")
    return previous


def _start_service(previous=None) -> None:
    """Start VAF again the way `previous` ran; headless when nothing was
    running (the documented default of `vaf start`)."""
    try:
        service.relaunch(previous)
    except typer.Exit as e:
        if e.exit_code not in (0, None):
            raise _UpdateError("failed to start the VAF service")


def _install_python_deps(root: Path) -> None:
    UI.info("Installing Python dependencies...")
    # Legacy no-op guard: checkouts before the pyproject.toml migration had a setup.py
    # post-install hook that read this. Updates can cross that boundary (downgrade, or
    # the checkout mid-update), so keep setting it - platform setup must never re-run here.
    env = {**os.environ, "VAF_SKIP_POSTINSTALL": "1"}
    # A server keeps the headless set; installing the full file would put the
    # desktop packages back on every update. A bare name with cwd=root, so the
    # argument is the same on every platform.
    requirements = update_check.requirements_file(root).name
    for args in (["-e", "."], ["-r", requirements]):
        r = subprocess.run([sys.executable, "-m", "pip", "install", *args], cwd=str(root), env=env)
        if r.returncode != 0:
            raise _UpdateError(f"pip install {' '.join(args)} failed")


# Files the update machinery ITSELF may dirty (fully derived from tracked
# sources, safe to restore). npm rewrote web/package-lock.json on install,
# which then DEADLOCKED every future update at the dirty-tree pre-check -
# live incident: a Mac stuck on a7 with four newer releases available.
_SELF_CHURN_PATHS = (
    "web/package-lock.json",
    # Next rewrites this generated file on every build (16.3 added a
    # root-params reference to it), so a machine that has ever built the
    # frontend carries the edit forever. It is the same deadlock as the
    # lockfile above, one file further along: the pre-check saw a dirty
    # tree the user never touched and refused every later update.
    "web/next-env.d.ts",
)


def _split_self_churn(porcelain: str) -> "tuple[list[str], list[str]]":
    """Split `git status --porcelain` output into (real_change_lines,
    self_churn_paths).

    Self-churn entries are modifications to _SELF_CHURN_PATHS - artifacts the
    updater/frontend tooling wrote itself; they are restored (by PATH, second
    return value), never a reason to abort. Everything else stays a hard
    abort (real user edits).

    Parsing is POSITION-INDEPENDENT (`split(maxsplit=1)`), never a fixed
    `line[3:]` offset: `_git` strips its output, so the porcelain line
    ' M web/package-lock.json' arrives WITHOUT its leading space in
    production - the a12 offset parse read 'eb/package-lock.json', never
    matched, and the self-heal silently never fired (live verification on
    the Mac caught it; the unit tests had fed the unstripped raw form).
    """
    real, churn_paths = [], []
    for line in (porcelain or "").splitlines():
        if not line.strip():
            continue
        parts = line.split(maxsplit=1)
        path = parts[1].strip() if len(parts) == 2 else ""
        if path in _SELF_CHURN_PATHS:
            churn_paths.append(path)
        else:
            real.append(line)
    return real, churn_paths


def _restore_self_churn(root: Path, paths: "list[str]") -> None:
    """Restore updater-managed files by exact path (git checkout --)."""
    for path in paths:
        _git(root, "checkout", "--", path)


def _install_web_deps(root: Path, prev_sha: str = "", force: bool = False) -> None:
    """Update frontend npm deps after a checkout. Without this, the lazy `npm run build` on the
    next start would build against stale node_modules and the Web UI could break. Runs
    `npm install` only when web/package.json|package-lock.json changed (or node_modules is
    missing, or force: on rollback, and after converting a ZIP install, which has no previous
    commit to diff against). Non-fatal: a failure warns but does not roll back."""
    web = root / "web"
    if not (web / "package.json").exists():
        return
    from vaf.core import node_runtime
    npm = node_runtime.find("npm")
    if not npm:
        if force or prev_sha:
            UI.warning("npm not found - skipping Web UI dependency update (install Node to update the dashboard).")
        return
    need = force or not (web / "node_modules").is_dir()
    if not need and prev_sha:
        _, changed, _ = _git(root, "diff", "--name-only", prev_sha, "HEAD",
                             "--", "web/package.json", "web/package-lock.json")
        need = bool(changed.strip())
    if not need:
        return
    # npm ci: installs EXACTLY the release's lockfile and never rewrites it
    # (npm install rewrote web/package-lock.json, deadlocking the next
    # update's dirty-tree check - live incident). Fallback to install when
    # there is no lockfile or ci fails (e.g. lock/manifest mismatch).
    use_ci = (web / "package-lock.json").exists()
    env = node_runtime.child_env(npm)
    UI.info(f"Updating frontend dependencies (npm {'ci' if use_ci else 'install'})...")
    r = subprocess.run([npm, "ci" if use_ci else "install"], cwd=str(web), env=env)
    if use_ci and r.returncode != 0:
        UI.warning("npm ci failed - retrying with npm install...")
        r = subprocess.run([npm, "install"], cwd=str(web), env=env)
    if r.returncode != 0:
        UI.warning("npm install failed; the Web UI may not rebuild. Run `cd web && npm install` manually.")
    # Belt: whatever npm did, the lockfile must leave the tree clean.
    try:
        _git(root, "checkout", "--", "web/package-lock.json")
    except Exception:
        pass


def _install_bridge_deps() -> None:
    """The WhatsApp bridge's node_modules follow its lockfile, every package of it; the
    bridge owns the install (it also runs it on first start), the update only triggers it
    so a release's dependency fixes are live before the bridge next starts. Non-fatal: a
    failure is a warning, the bridge repeats the attempt on its next start. The bridge
    keeps a working tree when the reinstall fails and still answers ok, so a tree that is
    still behind its lockfile afterwards is a warning too."""
    try:
        from vaf.api.whatsapp_bridge import bridge_deps_drift, ensure_bridge_deps
        ok, msg = ensure_bridge_deps()
        behind = bool(ok and bridge_deps_drift())
    except Exception as e:
        ok, msg, behind = False, str(e), False
    if behind:
        UI.warning(msg)
    elif ok:
        UI.info(msg)
    else:
        UI.warning(f"WhatsApp bridge dependencies not updated: {msg}")


def _invalidate_web_build(root: Path) -> None:
    # The web server builds VAF's own web interface when web/out is missing
    # (vaf/harness/ui_bundle.py, at the next start), so removing it is enough -
    # no build here. The service is stopped before this runs, so nothing serves
    # the folder while it goes. web/.next/BUILD_ID goes too: `next build` writes
    # it for an export as well, and a release from before the export (a
    # downgrade, a rollback) starts `next start` on whatever BUILD_ID it finds.
    import shutil
    try:
        out = root / "web" / "out"
        if out.is_dir() and not out.is_symlink():
            shutil.rmtree(out)
        elif out.exists() or out.is_symlink():
            out.unlink()
    except Exception:
        pass  # non-fatal
    try:
        (root / "web" / ".next" / "BUILD_ID").unlink()
    except Exception:
        pass  # none there, or not removable: non-fatal


def _run_migrations() -> None:
    # Config migrations run inside Config.load(); state migrations run on session load.
    try:
        from vaf.core.config import Config
        Config.load()
    except Exception:
        pass

    # DB schema reconcile (add missing columns / ordered migrations / dimension check). The memory
    # DB is a SEPARATE service (Docker) that may be down at update time (e.g. tray-only start); if so
    # we say it is deferred to the next start (get_engine runs the same reconcile) instead of failing
    # silently. The reconcile is idempotent, so running it here AND at startup is harmless.
    try:
        import asyncio
        from sqlalchemy import text as _text
        from vaf.memory.database import get_owner_engine, _run_schema_migrations

        async def _reconcile():
            engine = await get_owner_engine()
            async with engine.begin() as conn:   # connectivity probe - fails fast if the DB is down
                await conn.execute(_text("SELECT 1"))
            await _run_schema_migrations(engine)

        asyncio.run(_reconcile())
        UI.info("Database schema reconciled.")
    except Exception as e:
        UI.warning(
            f"Memory DB not reachable now - the schema reconcile will run on the next start. ({type(e).__name__})"
        )


def _verify(target_version: str) -> None:
    # In the checkout, not in the folder the update was typed in: an older version is started
    # in another form (vaf_command) that looks for `vaf` there.
    r = subprocess.run(vaf_command("--version"), capture_output=True, text=True, env=child_env(),
                       cwd=str(Path(__file__).resolve().parents[3]))
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    # Match the EXACT reported version, not a substring: '0.1.0' is contained in 'Version: 0.1.0a1',
    # so `target_version in out` would false-pass on an alpha->stable update or any tag/version.py
    # mismatch, silently masking a bad checkout instead of triggering rollback. Parse each token and
    # require an exact (PEP 440-normalized) version equality.
    matched = False
    try:
        from packaging.version import parse as _parse
        tv = _parse(target_version)
        for tok in out.replace("Version:", " ").split():
            try:
                if _parse(tok) == tv:
                    matched = True
                    break
            except Exception:
                continue
    except Exception:
        matched = target_version in out.split()  # packaging unavailable: word-boundary exact match
    if not matched:
        raise _UpdateError(f"post-update version check failed (expected {target_version}, got: {out[:80]})")


def _rollback(root: Path, anchor: str, previous=None) -> bool:
    """Best-effort restore to `anchor`. Returns True only when the checkout actually succeeded; a
    failed rollback checkout is surfaced loudly (not reported as success) so the caller can keep the
    breadcrumb and the user knows the tree may be in a mixed state. `previous` is the instance the
    run stopped, so the old version comes back the way it ran."""
    UI.info("Rolling back to the previous version...")
    code, _, err = _git(root, "checkout", anchor)
    if code != 0:
        UI.error(f"Rollback checkout to {str(anchor)[:12]} failed: {err or 'unknown error'}")
        UI.error("Your checkout may be in a mixed state. Resolve it manually (inspect `git status` in "
                 "the VAF directory, remove any colliding files) and re-run `vaf update --recover`.")
        return False
    try:
        _install_python_deps(root)
    except Exception:
        UI.error("Rollback dependency reinstall failed; you may need `pip install -e .` manually.")
    _install_web_deps(root, force=True)
    _install_bridge_deps()
    _invalidate_web_build(root)
    try:
        _start_service(previous)
    except Exception:
        UI.warning("VAF service did not restart after rollback; run `vaf start` "
                   "(or check `systemctl --user status vaf` in server mode).")
    return True


# ── does the new version run on this Python? ──────────────────────────────────

def _target_pyproject(root: Path, target: str, *, fetch: bool) -> str:
    """The target version's pyproject.toml, or "" when it cannot be read.

    `fetch` is a real update of a git checkout: the tag comes from the same remote the update
    checks out, into FETCH_HEAD, so no branch, tag or file of the checkout changes, and a
    failure here is one the update itself would meet. Any other run asks GitHub.
    """
    if not fetch:
        return update_check.released_pyproject(target)
    code, _, _ = _git(root, "fetch", "--no-tags", "origin", f"refs/tags/{target}")
    if code != 0:
        return ""
    code, text, _ = _git(root, "show", "FETCH_HEAD:pyproject.toml")
    return text if code == 0 else ""


def _refuse_unsupported_python(root: Path, target: str, target_version: str, *, dry_run: bool,
                               git_checkout: bool, churn_paths: "list[str]") -> None:
    """End the run when the target version does not support this Python; a dry run only warns.

    Asked before anything is stopped or changed: pip would refuse the new version after VAF
    was stopped and its files were swapped, and the rollback would not say what to do.
    """
    needed = update_check.unsupported_python_range(
        _target_pyproject(root, target, fetch=git_checkout and not dry_run))
    if not needed:
        return
    reason = (f"VAF {target_version} needs Python {update_check.python_range_in_words(needed)}, but this installation runs on "
              f"Python {platform.python_version()}.")
    unchanged = "Nothing was changed and VAF was not stopped."
    how = "To update, type these commands one after the other in a terminal, in the VAF folder"
    commands = update_check.replace_python_commands(target, git_checkout=git_checkout,
                                                    restore=churn_paths,
                                                    window=service.next_start_has_a_window())
    if dry_run:
        UI.warning(f"{reason} A real update would refuse before the first step and change nothing.")
    else:
        UI.error(f"{reason} {unchanged}")
    if not git_checkout:
        UI.print("The commands below need git (https://git-scm.com). They make this folder a git "
                 "checkout and reset VAF's own files in it to the release: changes you made to "
                 "those files are lost.")
    UI.print(f"{how} ({root}):")
    for command in commands:
        # Never broken at the console width: a command that is copied has to stay one line.
        UI.console.print(f"  {command}", soft_wrap=True, markup=False, highlight=False)
    UI.print("The installer replaces the Python environment; the last command starts VAF again.")
    if dry_run:
        return
    # One command a line, so each can be copied. The path comes last: the stored text has a
    # length limit, and no command may be cut off.
    typed = "\n".join(commands)
    update_check.write_update_result(
        "failed", __version__, target_version,
        error=f"{reason} {unchanged} {how}:\n{typed}\nVAF folder: {root}")
    raise typer.Exit(1)


# ── apply ─────────────────────────────────────────────────────────────────────

def _convert_to_git_checkout(root: Path, assume_yes: bool) -> bool:
    """Turn a NON-git VAF install (e.g. a downloaded ZIP) into a git checkout of the official
    repo, in place, so it can self-update now and in the future. State (~/.vaf) and gitignored
    build artifacts (venv, web/.next, node_modules) are NOT touched - only tracked source is
    reset to the release (done by the caller's `git reset --hard`). Prompts unless assume_yes.
    Returns True to proceed, False if the user declined or setup failed.
    """
    UI.warning(f"VAF at {root} is not a git checkout, so it cannot self-update.")
    UI.print("This usually means VAF was installed from a downloaded ZIP instead of `git clone`.")
    UI.print("VAF can convert this folder into a git checkout of the official repo so that updates")
    UI.print("work now and in the future. Your settings (~/.vaf) and build artifacts stay untouched;")
    UI.print("only tracked source files are reset to the release.")
    if not assume_yes:
        ans = UI.prompt("Convert this install to a git checkout now? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            UI.event("Update", "Cancelled. To update, re-install with `git clone` or the official "
                     "installer (see the README).")
            return False
    code, _, err = _git(root, "init")
    if code != 0:
        UI.error(f"git init failed: {err or 'unknown error'} (is git installed?)")
        return False
    # Point origin at the official repo (add, or fix an existing wrong URL).
    code, _, _ = _git(root, "remote", "get-url", "origin")
    if code == 0:
        _git(root, "remote", "set-url", "origin", _REPO_URL)
    else:
        _git(root, "remote", "add", "origin", _REPO_URL)
    return True


def _apply(dry_run: bool, assume_yes: bool, target_tag: str | None,
           include_prereleases: "bool | None" = None) -> None:
    root = _repo_root()
    # Source-tree guard: the self-updater may only ever operate on a real VAF
    # source tree. Two dangerous non-source cases end up here otherwise:
    # (a) a pip/wheel install, where _repo_root() resolves to site-packages
    # (parents[3] of this file) and the ZIP-conversion offer below would
    # git-init and hard-reset site-packages; (b) a venv nested in some OTHER
    # git repository, where `git rev-parse --show-toplevel` resolves to that
    # foreign repo and fetch/checkout would run against it.
    if not update_check.is_source_tree(root):
        UI.warning(f"{root} is not a VAF source checkout, so the self-updater does not apply.")
        UI.print("If VAF was installed with pip, update it with:  pip install -U --pre vaf")
        UI.print("(The git self-updater only manages source checkouts / installer setups.)")
        raise typer.Exit(1)
    # A non-git install (downloaded ZIP) has no history to fetch/checkout. Rather than refuse, we
    # offer to convert it into a git checkout (below, after the target is known) and then adopt the
    # tree at the target tag via `git reset --hard`.
    non_git = not is_git_repo(str(root))

    # Resolve the target tag/version.
    if target_tag:
        target = target_tag if target_tag.startswith("v") else f"v{target_tag}"
        target_version = target[1:]
        notes_url = ""
        # The manual --tag escape-hatch bypasses release resolution, so validate it here: reject a
        # typo'd / non-version tag up front, and make an explicit downgrade loud rather than silent.
        try:
            from packaging.version import parse as _parse
            _parse(target_version)
        except Exception:
            UI.error(f"--tag '{target_tag}' is not a valid version tag (expected like v0.1.0a1).")
            raise typer.Exit(1)
        if update_check.compare_versions(__version__, target_version) > 0:
            UI.warning(f"--tag {target} is OLDER than the installed {__version__} - this is a DOWNGRADE.")
    else:
        rel, why = update_check.resolve_latest_release(include_prereleases)
        if not rel or not rel.get("tag"):
            msg = update_check.resolve_failure_message(why)
            UI.error(f"Could not determine the latest release: {msg}")
            if not dry_run:
                update_check.write_update_result("failed", __version__, "", error=msg)
            raise typer.Exit(1)
        target, target_version, notes_url = rel["tag"], rel["version"], rel.get("html_url", "")
        if update_check.compare_versions(__version__, target_version) >= 0:
            UI.event("Update", f"Already up to date ({__version__}).")
            if dry_run:
                # Two lines, so the command never wraps in an 80-column terminal.
                UI.print("Nothing to plan.")
                UI.print("Preview a specific release: vaf update --dry-run --tag v<version>")
            # A web-started run can land here in a race (the release was
            # replaced between check and apply). Recording it as "failed" with
            # this sentence is what lets the waiting dialog stop instead of
            # spinning against a server that will never change version.
            if not dry_run:
                update_check.write_update_result("failed", __version__, target_version,
                                                 error=f"Already up to date ({__version__}).")
            raise typer.Exit(0)

    if non_git:
        # Nothing is tracked yet (conversion happens below); no clean-tree check, no rollback anchor.
        dirty, tree_dirty, cur_sha, cur_branch = "", False, "", ""
        churn_paths: "list[str]" = []
    else:
        # Clean-tree pre-check (untracked files are fine - build artifacts are gitignored).
        code, dirty, _ = _git(root, "status", "--porcelain", "--untracked-files=no")
        if code != 0:
            UI.error("git status failed; cannot update safely.")
            if not dry_run:
                update_check.write_update_result("failed", __version__, target_version,
                                                 error="git status failed; cannot update safely.")
            raise typer.Exit(1)
        # Self-heal the updater's own churn instead of deadlocking on it:
        # npm rewrote web/package-lock.json, and this very check then
        # aborted EVERY future update before anything happened (live
        # incident: Mac stuck on a7). Derived artifacts do not count as
        # dirty and are restored once the run is confirmed (below), so a
        # dry run, an abort and a declined prompt write nothing; real user
        # edits still abort below.
        real_changes, churn_paths = _split_self_churn(dirty)
        dirty = "\n".join(real_changes)
        tree_dirty = bool(real_changes)

        code, cur_sha, _ = _git(root, "rev-parse", "HEAD")
        _, cur_branch, _ = _git(root, "rev-parse", "--abbrev-ref", "HEAD")

    UI.event("Update", f"Update: {__version__} -> {target_version}  (tag {target})")
    if notes_url:
        UI.print(f"Release notes: {notes_url}")

    if dry_run:
        UI.event("Update", "Dry run - nothing will be changed. Planned steps:")
        checkout_steps = (
            ["convert to a git checkout (git init + remote origin -> the official repo)",
             "git fetch origin --tags",
             f"git reset --hard {target}"]
            if non_git else
            ["git fetch origin --tags", f"git checkout {target}"]
        )
        # A dirty tree aborts a real run before the restore, so it is no step of that plan.
        restore_steps = ([f"restore updater-managed files: {', '.join(churn_paths)}"]
                         if churn_paths and not tree_dirty else [])
        for s in [
            *restore_steps,
            "stop the VAF service",
            *checkout_steps,
            f"pip install -e .  +  pip install -r {update_check.requirements_file(root).name}",
            ("npm ci in web/ (always: no previous commit to compare the lockfile with)"
             if non_git else "npm ci in web/ (only if frontend deps changed)"),
            "npm ci in vaf/whatsapp_node (only if the bridge's packages differ from its lockfile)",
            "remove web/out (the web interface is rebuilt at the next start)",
            "run config/state migrations",
            "restart the VAF service",
            f"verify `vaf --version` == {target_version}",
        ]:
            UI.print(f"  - {s}")
        if non_git:
            UI.print("Rollback anchor: none (converting a non-git install).")
        else:
            UI.print(f"Rollback anchor: {cur_sha[:12]} ({cur_branch}).")
        if tree_dirty:
            UI.warning("Your checkout has local changes to tracked files; a real update would abort until they are committed/stashed.")
        _refuse_unsupported_python(root, target, target_version, dry_run=True,
                                   git_checkout=not non_git, churn_paths=churn_paths)
        raise typer.Exit(0)

    if tree_dirty:
        UI.error("Your VAF checkout has local changes to tracked files:")
        for line in dirty.splitlines()[:20]:
            UI.print(f"  {line}")
        UI.print("Commit or `git stash` them, then re-run `vaf update`.")
        update_check.write_update_result(
            "failed", __version__, target_version,
            error="The VAF checkout has local changes to tracked files; commit or stash them, "
                  "then run `vaf update` again.")
        raise typer.Exit(1)

    _refuse_unsupported_python(root, target, target_version, dry_run=False,
                               git_checkout=not non_git, churn_paths=churn_paths)

    if non_git:
        # The conversion prompt (with its own explanation) stands in for the normal confirm.
        if not _convert_to_git_checkout(root, assume_yes):
            raise typer.Exit(0)
    elif not assume_yes:
        ans = UI.prompt(f"Update VAF {__version__} -> {target_version}? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            UI.event("Update", "Cancelled.")
            raise typer.Exit(0)

    # Confirmed and past the tree check: the first write of the run. Still
    # before the fetch and the checkout, which the churn would otherwise block.
    if churn_paths:
        UI.info("Restoring updater-managed files (npm lockfile churn)...")
        _restore_self_churn(root, churn_paths)

    update_check.write_breadcrumb({
        "recorded_head": cur_sha,
        "branch": cur_branch,
        "from_version": __version__,
        "target_tag": target,
        "started_at": datetime.now(timezone.utc).isoformat(),
    })
    # From here the run is live: no result means "still running" (the breadcrumb
    # says so); every exit below writes exactly one.
    update_check.clear_update_result()

    previous = None
    try:
        UI.info("Stopping VAF service...")
        previous = _stop_service()

        UI.info(f"Fetching and checking out {target}...")
        # --force on tags: if a release tag was ever recreated on the remote
        # (history rewrite), a plain --tags fetch refuses to move the local
        # tag and the WHOLE update aborts mid-apply with a rollback (live
        # incident: tags a0-a7 differed on an old Mac install). Published
        # tags should be immutable, but the updater must survive it.
        if non_git:
            # Shallow-fetch only the target tag - a full history fetch of a fresh repo would be slow.
            code, _, err = _git(root, "fetch", "--depth", "1", "--force", "origin", "tag", target)
        else:
            code, _, err = _git(root, "fetch", "origin", "--tags", "--force")
        if code != 0:
            raise _UpdateError(f"git fetch failed: {err}")
        if non_git:
            # Adopt the existing files as a checkout of the target tag. reset --hard only rewrites
            # TRACKED files; gitignored build artifacts (venv, web/.next, node_modules) and ~/.vaf
            # state are left in place. `-f` was not needed for checkout because there is no prior HEAD.
            code, _, err = _git(root, "reset", "--hard", target)
            if code != 0:
                raise _UpdateError(f"git reset --hard {target} failed: {err}")
        else:
            code, _, err = _git(root, "checkout", target)
            if code != 0:
                if "untracked working tree files would be overwritten" in (err or "").lower():
                    raise _UpdateError(
                        f"checkout of {target} was blocked by local files that the new version now tracks:\n"
                        f"{err}\nMove or remove the listed file(s), then re-run `vaf update`."
                    )
                raise _UpdateError(f"git checkout {target} failed: {err}")

        _install_python_deps(root)
        # Without a previous commit there is nothing to diff the lockfile
        # against: a converted ZIP install keeps the node_modules its ZIP came
        # with, and "reinstall only when node_modules is missing" left those
        # stale packages in place. No previous SHA therefore always reinstalls.
        _install_web_deps(root, cur_sha, force=not cur_sha)
        _install_bridge_deps()
        _invalidate_web_build(root)
        _run_migrations()

        UI.info("Restarting VAF service...")
        _start_service(previous)
        _verify(target_version)

        update_check.clear_breadcrumb()
        update_check.write_update_result("succeeded", __version__, target_version)
        UI.success(f"VAF updated to {target_version}.")
        if notes_url:
            UI.print(f"Release notes: {notes_url}")
    except Exception as e:
        UI.error(f"Update failed: {e}")
        if non_git:
            # There is no prior commit to roll back to (this install was just being converted from a
            # non-git ZIP). The folder is now a git checkout, so simply re-running `vaf update` will
            # retry cleanly.
            UI.error("The install was being converted to a git checkout when this failed; it is now a "
                     "git checkout, so re-run `vaf update` to retry.")
            update_check.clear_breadcrumb()
            update_check.write_update_result("failed", __version__, target_version, error=str(e))
        elif _rollback(root, cur_sha or cur_branch or "HEAD", previous):
            update_check.clear_breadcrumb()
            update_check.write_update_result("rolled_back", __version__, target_version, error=str(e))
        else:
            UI.error("Automatic rollback did not complete - the update breadcrumb is kept. "
                     "Resolve the issue, then run `vaf update --recover`.")
            update_check.write_update_result("recover_needed", __version__, target_version, error=str(e))
        raise typer.Exit(1)


def _recover() -> None:
    p = update_check.last_update_breadcrumb_path()
    if not p.exists():
        UI.event("Update", "No interrupted update to recover.")
        raise typer.Exit(0)
    try:
        data = json.loads(p.read_text())
    except Exception:
        UI.error("Update breadcrumb is unreadable; remove ~/.vaf/last_update.json manually.")
        raise typer.Exit(1)
    root = _repo_root()
    # Same source-tree guard as _apply: never run git against site-packages or
    # a foreign repo. The breadcrumb is kept so recovery still works once the
    # user is back on the real checkout.
    if not update_check.is_source_tree(root):
        UI.warning(f"{root} is not a VAF source checkout; recovery does not apply here.")
        UI.print("(The update breadcrumb is kept for the real checkout.)")
        raise typer.Exit(1)
    anchor = data.get("recorded_head") or data.get("branch") or "main"
    from_version = str(data.get("from_version") or "")
    target_tag = str(data.get("target_tag") or "")
    target_version = target_tag[1:] if target_tag.startswith("v") else target_tag
    UI.info(f"Recovering an interrupted update - restoring {str(anchor)[:12]}...")
    if not _rollback(root, anchor, instance.find_running()):
        # Keep the breadcrumb so `--recover` can be retried after the user resolves the conflict.
        UI.error("Recovery did not complete; the update breadcrumb is kept. "
                 "Resolve the issue and re-run `vaf update --recover`.")
        update_check.write_update_result("recover_needed", from_version, target_version,
                                         error="Recovery did not complete; re-run `vaf update --recover`.")
        raise typer.Exit(1)
    update_check.clear_breadcrumb()
    # The interrupted update's final outcome: it ended rolled back (via recover).
    update_check.write_update_result("rolled_back", from_version, target_version)
    UI.success("Recovered to the previous version.")


# ── CLI ───────────────────────────────────────────────────────────────────────

@app.callback(invoke_without_command=True)
def _update_main(
    ctx: typer.Context,
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would happen; change nothing"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not prompt for confirmation"),
    tag: str = typer.Option(None, "--tag", help="Update to a specific tag instead of the latest release"),
    pre: bool = typer.Option(None, "--pre/--stable", help="Force including / excluding prereleases (default: auto by the installed version)"),
    recover: bool = typer.Option(False, "--recover", help="Recover from an interrupted update"),
):
    """Update VAF to the latest published release (bare `vaf update`)."""
    if ctx.invoked_subcommand is not None:
        return
    if recover:
        _recover()
        return
    _apply(dry_run=dry_run, assume_yes=yes, target_tag=tag, include_prereleases=pre)


@app.command("check")
def check(
    pre: bool = typer.Option(None, "--pre/--stable", help="Force including / excluding prereleases (default: auto by the installed version)"),
):
    """Check whether a newer VAF release is available (read-only)."""
    UI.event("Update", f"Installed version: {__version__}")
    if update_check.last_update_breadcrumb_path().exists():
        UI.warning("A previous update did not finish. Run `vaf update --recover`.")
    rel, why = update_check.resolve_latest_release(pre)
    if rel is None:
        UI.event("Update", update_check.resolve_failure_message(why), style="warning")
        raise typer.Exit(0)
    latest = rel["version"]
    if not latest:
        UI.event("Update", "No published release found yet.", style="warning")
        raise typer.Exit(0)
    cmp = update_check.compare_versions(__version__, latest)
    if cmp < 0:
        UI.event("Update", f"Update available: {__version__} -> {latest}")
        if rel.get("html_url"):
            UI.print(f"Release notes: {rel['html_url']}")
        UI.print(f"Run `{_update_command()}` to install it.")
    elif cmp == 0:
        UI.event("Update", f"VAF is up to date ({__version__}).")
    else:
        UI.event("Update", f"Installed version {__version__} is newer than the latest release ({latest}).")
