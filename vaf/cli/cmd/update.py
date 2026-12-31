# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF self-update.

`vaf update` targets the latest published GitHub Release (a git tag `v<version>`)
and updates the in-place git checkout: check that the new version supports this
Python -> fetch the tag, download and check its Python packages -> stop service ->
checkout tag -> install the packages -> invalidate web build -> run migrations ->
verify -> restart. A failure before the stop changes nothing, one after it rolls back
to the previous commit and its packages. See docs/setup/RELEASING.md.

Safety rests on a verified fact: build artifacts (bin/, web/.next, node_modules,
venv) and all user state (~/.vaf) live OUTSIDE the git tree, so `git checkout`
only swaps tracked source and rollback is another checkout.
"""
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import typer

from vaf import __version__
from vaf.cli.cmd import service
from vaf.core import instance
# Not where it is used: that is after the checkout, and the file on disk is the other version's.
from vaf.core import node_runtime
from vaf.core.python_start import child_env, command_to_type, vaf_command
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
    """A recoverable failure during an update; triggers rollback once VAF was stopped. ``code``
    is one of update_check.DOWNLOAD_ERROR_CODES, or None."""

    def __init__(self, message: str, code: "str | None" = None):
        super().__init__(message)
        self.code = code


class _NoLockError(_UpdateError):
    """A version without a list of exact packages, so nothing can be checked."""

    def __init__(self):
        super().__init__("This version has no list of exact package versions.")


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


def _git(root: Path, *args, **options):
    code, out, err = run_git(list(args), cwd=str(root), **options)
    return code, (out or "").strip(), (err or "").strip()


def _head(root: Path) -> "str | None":
    """The commit the checkout stands on. None in an archive whose conversion to a checkout was cut
    off (update_check.has_no_branch). Raises _UpdateError when git cannot say, or names none though
    the repository has branches: a reset there would take a person's work."""
    if update_check.has_no_branch(root):
        return None
    code, sha, err = _git(root, "rev-parse", "--verify", "-q", "HEAD")
    if code == 0 and sha:
        return sha
    raise _UpdateError("git could not read the commit of the VAF folder: "
                       + (err or "the current branch has none."))


def _staged_in_archive(root: Path) -> "list[str]":
    """Files a person has put into the index of an archive that has a `.git` without a commit.

    The updater leaves the index empty until its reset, and one that was cut off in the reset
    leaves exactly the release it had fetched. Its breadcrumb names that one (earlier updaters'
    as well): a tag a person made says nothing. A file changed since then counts too.

    Named boundary: a change the person told git to hide (`update-index --assume-unchanged`) is
    not seen."""
    code, listed, err = _git(root, "ls-files", "--cached")
    if code != 0:
        raise _UpdateError(f"git could not read the files of the VAF folder: {err or code}")
    if not listed:
        return []
    for tag in _fetched_tags():
        if _git(root, "diff", "--cached", "--quiet", f"refs/tags/{tag}")[0] == 0:
            # Not through `_git`: it strips, and the state of the first file may begin with a space.
            code, changed, err = run_git(["status", "--porcelain", "--untracked-files=no"], cwd=str(root))
            if code != 0:
                raise _UpdateError(f"git could not read the files of the VAF folder: {err or code}")
            # Without a commit every file is new: "A " as in the index, "AM" changed since.
            return [line for line in changed.splitlines()
                    if line[:2] != "A " and line.split(maxsplit=1)[-1] not in _SELF_CHURN_PATHS]
    return listed.splitlines()


def _fetched_tags() -> "list[str]":
    """The releases an unfinished run, and unfinished runs before it, had set out to install."""
    ended = update_check.read_last_update() or {}
    earlier = ended.get("earlier_tags")
    tags = [ended.get("target_tag"), *(earlier if isinstance(earlier, list) else [])]
    return list(dict.fromkeys(tag for tag in tags if isinstance(tag, str) and tag))


def _no_git_lock(root: Path) -> None:
    """Raise _UpdateError where git would refuse the checkout: another git is at work, or one was
    cut off and left its lock. Asked before VAF is stopped."""
    code, path, _ = _git(root, "rev-parse", "--git-path", "index.lock")
    if code == 0 and path and (root / path).exists():
        raise _UpdateError(
            f"Another git program is working in the VAF folder, or one was cut off: {root / path} "
            "exists. Close other git programs. If the file stays, delete it. Then run `vaf update` "
            "again with the same options.")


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


def _run_shown(argv: "list[str]", cwd: Path, env: dict) -> "tuple[int, list[str]]":
    """Run a program, show its output line by line as it comes, and return its exit code with
    the last lines."""
    tail: "deque[str]" = deque(maxlen=200)
    with subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8", errors="replace") as proc:
        for line in proc.stdout:
            line = line.rstrip()
            tail.append(line)
            UI.console.print(line, soft_wrap=True, markup=False, highlight=False)
    return proc.returncode, [line for line in tail if line.strip()]


# ── the Python packages of a version ─────────────────────────────────────────

_INSTALLER = "scripts/install_lock.py"
_PIP_LOCK = ".github/requirements/pip.lock"
_DOWNLOAD_PREFIX = "vaf-update-"
_FETCH_TIMEOUT = 1800   # seconds: a slow line may need long for the files of a version


def _downloads_parent() -> "str | None":
    """Where the downloads of an update lie: in the venv, on the disk the packages go to (the
    system's temporary folder can be small). None is that folder, for a Python without a venv."""
    return sys.prefix if sys.prefix != sys.base_prefix else None


def _new_download_folder() -> Path:
    """A folder of this run's own. What a killed run left there more than a day ago goes first."""
    parent = _downloads_parent()
    if parent:
        for left in Path(parent).glob(_DOWNLOAD_PREFIX + "*"):
            try:
                if left.stat().st_mtime < time.time() - 86400:
                    shutil.rmtree(left, ignore_errors=True)
            except OSError:
                pass
    return Path(tempfile.mkdtemp(prefix=_DOWNLOAD_PREFIX, dir=parent))


def _write_package_files(root: Path, commit: str, folder: Path) -> Path:
    """Write what installs the Python packages of ``commit`` into ``folder``, laid out as in a
    checkout: its locks, the lock of pip and its install_lock.py. A version from before the last
    two takes the ones of the running version. Raises _UpdateError for a version without a lock."""
    own = Path(__file__).resolve().parents[3]
    for name in (update_check.PACKAGE_LOCK, update_check.HEADLESS_LOCK, _PIP_LOCK, _INSTALLER):
        code, text, err = _git(root, "show", f"{commit}:{name}")
        if code < 0:        # git did not run or did not end: no word about the file
            raise _UpdateError(f"git could not read {name}: {err}")
        if code == 0 and text:
            data = (text + "\n").encode("utf-8")
        elif name == update_check.HEADLESS_LOCK:
            continue        # the full lock serves a server too
        elif name == update_check.PACKAGE_LOCK:
            raise _NoLockError()
        else:
            data = (own / name).read_bytes()
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return folder


def _install_python_deps(root: Path, files: Path, downloads: Path, *, check: bool = False) -> None:
    """Install the packages of the version whose files are in ``files``, and ``root`` as VAF
    itself. ``check`` only loads and checks what that would install; the same ``downloads``
    folder then keeps it from being loaded again."""
    temporary = downloads / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    # pip unpacks its downloads in the temporary folder, so that lies on the same disk.
    # VAF_SKIP_POSTINSTALL: checkouts before the pyproject.toml migration had a setup.py
    # post-install hook that read this, and platform setup must never run here.
    env = {**os.environ, "VAF_SKIP_POSTINSTALL": "1",
           **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temporary))}
    what = ["--check"] if check else ["--project", str(root)]
    code, said = _run_shown(
        [sys.executable, "-I", str(files / _INSTALLER), "--set", update_check.package_set(files),
         "--root", str(files), "--cache-dir", str(downloads / "cache"), *what], root, env)
    if code == 0:
        return
    reason = update_check.DOWNLOAD_ERROR_CODES.get(code)
    # The last line is the sentence for a person. Without a reason of its own it points to the
    # lines before it, so some of them come along.
    raise _UpdateError("\n".join(said[-1:] if reason else said[-4:])
                       or f"The package step ended with code {code}.", reason)


# FETCH_HEAD is everybody's: an editor that fetches in the same moment writes it too.
_FETCHED = "refs/vaf/update"


def _fetch_target(root: Path, target: str, *, shallow: bool = False) -> "tuple[str, str]":
    """Fetch the release tag and return what it names now on the remote, and its commit. It goes
    into a ref of its own, which is gone again afterwards: no branch, tag or file of the checkout
    changes. Raises _UpdateError."""
    depth = ["--depth", "1"] if shallow else []
    code, _, err = _git(root, "fetch", *depth, "--no-tags", "origin",
                        f"+refs/tags/{target}:{_FETCHED}", timeout=_FETCH_TIMEOUT)
    if code != 0:
        raise _UpdateError(f"git fetch failed: {err}",
                           update_check.DOWNLOAD_ERROR_CODES[5])
    ids = []
    for name in (_FETCHED, _FETCHED + "^{commit}"):
        code, found, err = _git(root, "rev-parse", "--verify", name)
        if code != 0:
            raise _UpdateError(f"git could not read {target}: {err}")
        ids.append(found)
    _git(root, "update-ref", "-d", _FETCHED)
    return ids[0], ids[1]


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
    next start would build against stale node_modules and the Web UI could break. Runs `npm ci`
    only when web/package.json|package-lock.json changed (or node_modules is missing, or force:
    on rollback, and after converting a ZIP install, which has no previous commit to diff
    against). A package that does not match its checksum raises _UpdateError; any other failure
    warns but does not roll back."""
    web = root / "web"
    if not (web / "package.json").exists():
        return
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
    # npm ci: installs EXACTLY the release's lockfile, checks every package against it and never
    # rewrites it (a rewritten lockfile deadlocks the next update's dirty-tree check).
    UI.info("Updating frontend dependencies (npm ci)...")
    code, said = _run_shown([npm, "ci"], web, node_runtime.child_env(npm))
    # Belt: whatever npm did, the lockfile must leave the tree clean.
    _git(root, "checkout", "--", "web/package-lock.json")
    if code != 0:
        if any("EINTEGRITY" in line for line in said):
            raise _UpdateError("A package of the web interface did not match the checksum recorded "
                               "for this VAF version, so it was not installed.",
                               update_check.DOWNLOAD_ERROR_CODES[3])
        UI.warning("npm ci failed; the Web UI may not rebuild. Run `cd web && npm ci` manually.")


def _install_bridge_deps() -> None:
    """The WhatsApp bridge's node_modules follow its lockfile, every package of it; the
    bridge owns the install (it also runs it on first start), the update only triggers it
    so a release's dependency fixes are live before the bridge next starts. Non-fatal: a
    failure is a warning, the bridge repeats the attempt on its next start. The bridge
    keeps a working tree when the reinstall fails and still answers ok, so a tree that is
    still behind its lockfile afterwards is a warning too. The bridge's own log records carry
    npm's raw output, and without a log handler Python prints them to this terminal, so its
    logger is detached meanwhile: the full text is in the log the last line names."""
    import logging
    bridge_log = logging.getLogger("vaf.api.whatsapp_bridge")
    quiet, propagated = logging.NullHandler(), bridge_log.propagate
    bridge_log.addHandler(quiet)
    bridge_log.propagate = False
    try:
        from vaf.api.whatsapp_bridge import bridge_deps_drift, ensure_bridge_deps
        ok, msg = ensure_bridge_deps()
        behind = bool(ok and bridge_deps_drift())
    except Exception as e:
        ok, msg, behind = False, str(e), False
    finally:
        bridge_log.propagate = propagated
        bridge_log.removeHandler(quiet)
    if ok and not behind:
        UI.info(msg)
        return
    UI.warning(msg if ok else f"WhatsApp bridge dependencies not updated: {msg}")
    from vaf.core.log_helper import append_lane_log, get_dated_log_path
    # Written here whatever the reason: the bridge logs its own "kept" notes only with debug
    # logging on, and the line below must not name a log that says nothing about it.
    append_lane_log("whatsapp_qr", f"[deps] vaf update: {msg}", always=True)
    log = get_dated_log_path("whatsapp_qr", "log")
    if log.is_file():
        UI.info(f"Details: {log}")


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


def _packages_by_hand(root: Path, error: Exception, *, previous=None, forward: bool = False) -> dict:
    """What a person types to give the version in ``root`` its packages (update_check.by_hand). A
    version without an install_lock.py has its installer for that. ``forward``: that version is the
    new one, VAF is stopped, and ``--recover`` does the rest of the update."""
    script = root / _INSTALLER
    step = (command_to_type([sys.executable, "-I", str(script), "--set", update_check.package_set(root)])
            if script.is_file() else update_check.installer_command())
    commands = [step, update_check.update_command("--recover")] if forward else \
        update_check.commands_around(
            [step], window=service._relaunch_mode(previous) == instance.MODE_TRAY)
    return update_check.by_hand(str(error), commands, root, solve_first=True)


def _update_again(root: Path, error: str, target: str, *, solve_first: bool = True) -> dict:
    """The command that begins a cut off conversion again. It names the version: the files of the
    folder may be that version's already, and a plain `vaf update` would find nothing to do."""
    return update_check.by_hand(
        error, [update_check.update_command(*(["--tag", target] if target else []))], root,
        solve_first=solve_first)


def _say_by_hand(headline: str, steps: dict) -> None:
    """Last, where it is seen, and never broken at the console width: it holds commands."""
    UI.error(headline)
    UI.console.print(update_check.by_hand_text(steps), soft_wrap=True, markup=False, highlight=False)


def _rollback(root: Path, anchor: str, downloads: Path, previous=None, *,
              forward: bool = False) -> "dict | None":
    """Best-effort restore to `anchor` and the packages of its lock. None when the checkout failed:
    that is surfaced loudly (not reported as success) so the caller can keep the breadcrumb and the
    user knows the tree may be in a mixed state. Otherwise empty, or what is left for the person to
    type (update_check.by_hand) because the packages could not be put back. `previous` is the instance the run stopped, so the
    old version comes back the way it ran. ``forward``: there is no old version, and ``anchor`` is
    the one that is there (a converted archive), which gets what the cut off run did not do."""
    UI.info("Finishing the update..." if forward else "Rolling back to the previous version...")
    # Before the checkout: a version from before install_lock.py takes the running one's, which
    # the checkout removes.
    packages_error = None
    files = downloads / "previous"
    try:
        _write_package_files(root, anchor, files)
    except Exception as e:
        packages_error = e
    code, _, err = _git(root, "checkout", anchor)
    if code != 0:
        UI.error(f"Rollback checkout to {str(anchor)[:12]} failed: {err or 'unknown error'}")
        UI.error("Your checkout may be in a mixed state. Resolve it manually (inspect `git status` in "
                 "the VAF directory, remove any colliding files) and re-run `vaf update --recover`.")
        return None
    left: dict = {}
    if packages_error is None:
        UI.info("Installing the packages..." if forward
                else "Putting the packages of the previous version back...")
        try:
            _install_python_deps(root, files, downloads)
        except Exception as e:
            packages_error = e
    if packages_error is not None:
        left = _packages_by_hand(root, packages_error, previous=previous, forward=forward)
    try:
        _install_web_deps(root, force=True)
    except _UpdateError as e:
        UI.warning(f"{e} The Web UI may not rebuild. Run `cd web && npm ci` later.")
    _install_bridge_deps()
    _invalidate_web_build(root)
    try:
        _start_service(previous)
    except Exception:
        UI.warning("VAF service did not restart after rollback; run `vaf start` "
                   "(or check `systemctl --user status vaf` in server mode).")
    if left:
        _say_by_hand("The new version is there, but not all of its packages." if forward
                     else "The previous version is back, but not all of its packages.", left)
    return left


# ── does the new version run on this Python? ──────────────────────────────────

def _target_pyproject(root: Path, target: str, *, fetch: bool) -> str:
    """The target version's pyproject.toml, or "" when it cannot be read.

    `fetch` is a real update of a git checkout: the tag comes from the same remote the update
    checks out, so no branch, tag or file of the checkout changes, and a
    failure here is one the update itself would meet. Any other run asks GitHub.
    """
    if not fetch:
        return update_check.released_pyproject(target)
    try:
        _, commit = _fetch_target(root, target)
    except _UpdateError:
        return ""
    code, text, _ = _git(root, "show", f"{commit}:pyproject.toml")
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
    _refuse_with_commands(root, target, target_version, reason,
                          "The installer replaces the Python environment; the last command starts VAF again.",
                          dry_run=dry_run, git_checkout=git_checkout, churn_paths=churn_paths)


_CUT_OFF = "An earlier update was cut off before it was finished."
_UNCHANGED = "Nothing was changed and VAF was not stopped."


def _refuse_with_commands(root: Path, target: str, target_version: str, reason: str, closing: str, *,
                          dry_run: bool, git_checkout: bool, churn_paths: "list[str]") -> None:
    """Say why the update does not run and what to type instead, and end the run; a dry run
    returns."""
    how = "To update, type these commands one after the other in a terminal, in the VAF folder"
    commands = update_check.replace_python_commands(target, git_checkout=git_checkout,
                                                    restore=churn_paths,
                                                    window=service.next_start_has_a_window())
    if dry_run:
        UI.warning(f"{reason} A real update would refuse before the first step and change nothing.")
    else:
        UI.error(f"{reason} {_UNCHANGED}")
    if not git_checkout:
        UI.print("The commands below need git (https://git-scm.com). They make this folder a git "
                 "checkout and reset VAF's own files in it to the release: changes you made to "
                 "those files are lost.")
    UI.print(f"{how} ({root}):")
    for command in commands:
        # Never broken at the console width: a command that is copied has to stay one line.
        UI.console.print(f"  {command}", soft_wrap=True, markup=False, highlight=False)
    UI.print(closing)
    if dry_run:
        return
    update_check.write_update_result(
        "failed", __version__, target_version,
        steps=update_check.by_hand(f"{reason} {_UNCHANGED}", commands, root))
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
    # The format is named because `has_no_branch` tells a cut off conversion by its files.
    code, _, err = _git(root, "-c", "init.defaultRefFormat=files", "init")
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


def _remove_git_folder(root: Path) -> None:
    """Remove the ``.git`` folder this run created. git's files are read-only, which Windows
    refuses to delete."""
    def writable(func, path, _):
        os.chmod(path, stat.S_IWRITE)
        func(path)

    folder = root / ".git"
    if not folder.exists():
        return
    try:
        shutil.rmtree(folder, **{"onexc" if sys.version_info >= (3, 12) else "onerror": writable})
    except OSError as e:
        UI.warning(f"{folder} could not be removed: {e}. Delete this folder, it is not needed.")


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
    # One whose conversion was cut off, by a kill for example, is the same install.
    own_files: "list[str]" = []
    try:
        is_repo = is_git_repo(str(root))
        non_git = not os.path.lexists(root / ".git") and not is_repo or _head(root) is None
        if is_repo:
            if non_git:
                own_files = _staged_in_archive(root)
            _no_git_lock(root)
    except _UpdateError as e:
        UI.error(f"{str(e).rstrip('.')}. Cannot update safely.")
        if not dry_run:
            update_check.write_update_result("failed", __version__, "", error=str(e))
        raise typer.Exit(1)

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
        ended = update_check.read_last_update()
        if update_check.compare_versions(__version__, target_version) >= 0 and ended:
            # The files are the new version's, and a run was cut off before it was done with them.
            left = (_update_again(root, _CUT_OFF, str(ended.get("target_tag") or ""), solve_first=False)
                    if non_git else update_check.by_hand(
                        _CUT_OFF, [update_check.update_command("--recover")], root))
            _say_by_hand(f"VAF {__version__} is not completely installed.", left)
            if not dry_run:
                update_check.write_update_result("recover_needed", __version__, target_version, steps=left)
            raise typer.Exit(1)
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
        # Nothing is tracked yet (conversion happens below); no rollback anchor. A person's own files
        # in the index end the run as local changes do.
        dirty, tree_dirty, cur_sha, cur_branch = "\n".join(own_files), bool(own_files), "", ""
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

        cur_sha = _head(root) or ""
        _, cur_branch, _ = _git(root, "rev-parse", "--abbrev-ref", "HEAD")

    UI.event("Update", f"Update: {__version__} -> {target_version}  (tag {target})")
    if notes_url:
        UI.print(f"Release notes: {notes_url}")

    if dry_run:
        UI.event("Update", "Dry run - nothing will be changed. Planned steps:")
        convert_steps = (
            ["convert to a git checkout (git init + remote origin -> the official repo)"]
            if non_git else [])
        # A dirty tree aborts a real run before the restore, so it is no step of that plan.
        restore_steps = ([f"restore updater-managed files: {', '.join(churn_paths)}"]
                         if churn_paths and not tree_dirty else [])
        for s in [
            *convert_steps,
            f"git fetch origin refs/tags/{target}",
            "download and check the packages (VAF keeps running)",
            "stop the VAF service",
            *restore_steps,
            f"git reset --hard {target}" if non_git else f"git checkout {target}",
            f"install the packages ({update_check.requirements_lock(root).name}, already downloaded)",
            ("npm ci in web/ (always: no previous commit to compare the lockfile with)"
             if non_git else "npm ci in web/ (only if frontend deps changed)"),
            "npm ci in vaf/whatsapp_node (only if the bridge's packages differ from its lockfile)",
            "remove web/out (the web interface is rebuilt at the next start)",
            "run config/state migrations",
            f"verify `vaf --version` == {target_version}",
            "restart the VAF service",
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
        UI.print("Commit or `git stash` them, then run `vaf update` again with the same options.")
        update_check.write_update_result(
            "failed", __version__, target_version,
            error="The VAF checkout has local changes to tracked files; commit or stash them, "
                  "then run `vaf update` again with the same options.")
        raise typer.Exit(1)

    _refuse_unsupported_python(root, target, target_version, dry_run=False,
                               git_checkout=not non_git, churn_paths=churn_paths)

    had_git = os.path.lexists(root / ".git")
    unfinished = update_check.read_last_update()
    if non_git:
        # The conversion prompt (with its own explanation) stands in for the normal confirm.
        if not _convert_to_git_checkout(root, assume_yes):
            raise typer.Exit(0)
    elif not assume_yes:
        ans = UI.prompt(f"Update VAF {__version__} -> {target_version}? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            UI.event("Update", "Cancelled.")
            raise typer.Exit(0)

    # From here no result means "still running"; every exit below writes exactly one.
    update_check.clear_update_result()

    downloads = None
    try:
        try:
            downloads = _new_download_folder()
            UI.info(f"Fetching {target}...")
            tag_object, commit = _fetch_target(root, target, shallow=non_git)
            files = _write_package_files(root, commit, downloads / "target")
            UI.info("Downloading and checking the packages. VAF keeps running...")
            _install_python_deps(root, files, downloads, check=True)
            churn_paths = _still_the_same_checkout(root, cur_sha)
            _no_git_lock(root)
            if update_check.read_last_update() != unfinished:
                raise _UpdateError("Another update began while the packages were downloaded. Wait "
                                   "until it has ended, then run `vaf update` again with the same "
                                   "options.")
        except BaseException as e:      # Ctrl+C too: the folder goes back to what it was
            if not had_git and not isinstance(e, _ChangedMeanwhile):    # it holds a person's files now
                _remove_git_folder(root)
            if isinstance(e, _NoLockError):
                _refuse_with_commands(
                    root, target, target_version,
                    f"VAF {target_version} has no list of exact package versions, so its packages "
                    "cannot be checked.",
                    "The installer of that version installs its packages; the last command starts "
                    "VAF again.",
                    dry_run=False, git_checkout=not non_git, churn_paths=churn_paths)
            if not isinstance(e, Exception):
                raise
            UI.error(f"Update failed: {e}")
            UI.print(_UNCHANGED)
            update_check.write_update_result("failed", __version__, target_version, error=str(e),
                                             error_code=getattr(e, "code", None))
            raise typer.Exit(1)
        _switch_version(root, target, target_version, notes_url, tag_object=tag_object,
                        commit=commit, files=files, downloads=downloads, non_git=non_git, cur_sha=cur_sha,
                        cur_branch=cur_branch, churn_paths=churn_paths)
    finally:
        if downloads is not None:
            shutil.rmtree(downloads, ignore_errors=True)


class _ChangedMeanwhile(_UpdateError):
    """Somebody changed the VAF folder while the packages were downloaded."""

    def __init__(self):
        super().__init__("The files of the VAF folder were changed while the packages were "
                         "downloaded. Run `vaf update` again with the same options.")


def _still_the_same_checkout(root: Path, cur_sha: str) -> "list[str]":
    """The updater's own changes in the checkout now. Raises _UpdateError when somebody else
    changed it while the packages were loaded: that can take long, and the way back leads to
    ``cur_sha``, or nowhere from an archive ("")."""
    if not cur_sha:
        if _head(root) is not None or _staged_in_archive(root):
            raise _ChangedMeanwhile()
        return []
    sha = _head(root)
    code, dirty, _ = _git(root, "status", "--porcelain", "--untracked-files=no")
    real, churn_paths = _split_self_churn(dirty)
    if code != 0 or sha != cur_sha or real:
        raise _ChangedMeanwhile()
    return churn_paths


def _switch_version(root: Path, target: str, target_version: str, notes_url: str, *,
                    tag_object: str, commit: str, files: Path, downloads: Path, non_git: bool, cur_sha: str,
                    cur_branch: str, churn_paths: "list[str]") -> None:
    """Stop VAF, put the fetched version and its checked packages in place and start it."""
    unfinished = update_check.read_last_update()
    earlier = _fetched_tags() if non_git else []
    # The breadcrumb says that VAF is being changed. While it exists the web server keeps the
    # update lane taken, so it must not be there before the check above has passed.
    update_check.write_breadcrumb({
        "recorded_head": cur_sha,
        "branch": cur_branch,
        "from_version": __version__,
        "target_tag": target,
        "earlier_tags": earlier,
        "started_at": datetime.now(timezone.utc).isoformat(),
    })
    previous = None
    try:
        UI.info("Stopping VAF service...")
        previous = _stop_service()
        if non_git:
            # Once more: the reset below asks nobody, and the stop can take a while.
            _still_the_same_checkout(root, "")

        if churn_paths:
            UI.info("Restoring updater-managed files (npm lockfile churn)...")
            _restore_self_churn(root, churn_paths)

        UI.info(f"Checking out {target}...")
        # The local tag becomes what was fetched and checked, also where a release tag was
        # created again on the remote and the checkout still had the old one.
        code, _, err = _git(root, "update-ref", f"refs/tags/{target}", tag_object)
        if code != 0:
            raise _UpdateError(f"git could not set the tag {target}: {err}")
        if non_git:
            # Adopt the existing files as a checkout of the target tag. reset --hard only rewrites
            # TRACKED files; gitignored build artifacts (venv, web/.next, node_modules) and ~/.vaf
            # state are left in place. `-f` was not needed for checkout because there is no prior HEAD.
            code, _, err = _git(root, "reset", "--hard", commit)
            if code != 0:
                raise _UpdateError(f"git reset --hard {target} failed: {err}")
        else:
            # The commit and not the tag: git takes a branch of the same name before the tag.
            code, _, err = _git(root, "checkout", commit)
            if code != 0:
                if "untracked working tree files would be overwritten" in (err or "").lower():
                    raise _UpdateError(
                        f"checkout of {target} was blocked by local files that the new version now tracks:\n"
                        f"{err}\nMove or remove the listed file(s), then run `vaf update` "
                        "again with the same options."
                    )
                raise _UpdateError(f"git checkout {target} failed: {err}")
        if _head(root) != commit:
            raise _UpdateError(f"The VAF folder does not hold {target} after the checkout.")

        UI.info("Installing the packages...")
        _install_python_deps(root, files, downloads)
        # Without a previous commit there is nothing to diff the lockfile
        # against: a converted ZIP install keeps the node_modules its ZIP came
        # with, and "reinstall only when node_modules is missing" left those
        # stale packages in place. No previous SHA therefore always reinstalls.
        _install_web_deps(root, cur_sha, force=not cur_sha)
        _install_bridge_deps()
        _invalidate_web_build(root)
        _run_migrations()

        # Before the start: what goes back to the old version must not leave the new one running,
        # which a second start would take for the VAF it is asked to start.
        _verify(target_version)
        UI.info("Restarting VAF service...")
        _start_service(previous)

        update_check.clear_breadcrumb()
        update_check.write_update_result("succeeded", __version__, target_version)
        UI.success(f"VAF updated to {target_version}.")
        if notes_url:
            UI.print(f"Release notes: {notes_url}")
    except Exception as e:
        UI.error(f"Update failed: {e}")
        reason = getattr(e, "code", None)
        if isinstance(e, _ChangedMeanwhile):
            # Nothing was changed yet: the version that ran starts again.
            if unfinished:
                update_check.write_breadcrumb(unfinished)
            else:
                update_check.clear_breadcrumb()
            try:
                _start_service(previous)
                UI.print("Nothing was changed, and VAF was started again.")
            except Exception:
                UI.warning("Nothing was changed, but VAF did not start again; run `vaf start`.")
            update_check.write_update_result("failed", __version__, target_version, error=str(e))
            raise typer.Exit(1)
        if non_git:
            # There is no version to go back to: this install was a downloaded archive. VAF stays
            # stopped and the breadcrumb stays, so the next run does not take the files for done.
            try:
                there = _head(root) is not None
            except _UpdateError:
                there = False
            left = (_packages_by_hand(root, e, forward=True) if there
                    else _update_again(root, str(e), target))
            _say_by_hand("The update was not finished, and VAF is stopped.", left)
            update_check.write_update_result("recover_needed", __version__, target_version, steps=left)
            raise typer.Exit(1)
        left = _rollback(root, cur_sha, downloads, previous)
        if left is None:
            UI.error("Automatic rollback did not complete - the update breadcrumb is kept. "
                     "Resolve the issue, then run `vaf update --recover`.")
            update_check.write_update_result("recover_needed", __version__, target_version,
                                             error=str(e), error_code=reason)
        else:
            update_check.clear_breadcrumb()
            # An interface that does not know `by_hand` shows its own sentence for a code and the
            # text, which holds the commands, only without one.
            update_check.write_update_result(
                "rolled_back", __version__, target_version, error=str(e),
                error_code=None if left else reason,
                steps={**left, "reason": f"{str(e)[:300]}\n{left['reason'][:300]}"} if left else None)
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
    try:
        converted = _head(root) is not None
        _no_git_lock(root)
    except _UpdateError as e:
        UI.error(str(e))
        raise typer.Exit(1)
    from_version = str(data.get("from_version") or "")
    target_tag = str(data.get("target_tag") or "")
    target_version = target_tag[1:] if target_tag.startswith("v") else target_tag
    if not converted:
        # A downloaded archive whose conversion to a git checkout was cut off. The next update
        # begins the conversion again and starts VAF. The breadcrumb stays until then.
        left = _update_again(root, "There is no earlier version to go back to: this folder was being "
                             "made a git checkout.", target_tag, solve_first=False)
        _say_by_hand("The update has to begin again.", left)
        update_check.write_update_result("recover_needed", from_version, target_version, steps=left)
        raise typer.Exit(1)
    # An archive that was converted has no version before: the files that are there get their packages.
    anchor = data.get("recorded_head") or data.get("branch") or "HEAD"
    forward = anchor == "HEAD"
    UI.info("Finishing an interrupted update..." if forward
            else f"Recovering an interrupted update - restoring {str(anchor)[:12]}...")
    downloads = _new_download_folder()
    try:
        # Somebody may have started VAF since then: it would go on with the files it had loaded.
        previous = _stop_service()
        left = _rollback(root, anchor, downloads, previous, forward=forward)
    except _UpdateError as e:
        UI.error(str(e))
        raise typer.Exit(1)
    finally:
        shutil.rmtree(downloads, ignore_errors=True)
    if left is None:
        if previous is not None:
            try:
                _start_service(previous)
            except _UpdateError as e:
                UI.warning(str(e))
        # Keep the breadcrumb so `--recover` can be retried after the user resolves the conflict.
        UI.error("Recovery did not complete; the update breadcrumb is kept. "
                 "Resolve the issue and re-run `vaf update --recover`.")
        update_check.write_update_result("recover_needed", from_version, target_version,
                                         error="Recovery did not complete; re-run `vaf update --recover`.")
        raise typer.Exit(1)
    if forward:
        if left:
            update_check.write_update_result("recover_needed", from_version, target_version, steps=left)
            raise typer.Exit(1)
        update_check.clear_breadcrumb()
        there = _head(root)
        if _git(root, "rev-parse", "--verify", "--quiet", f"refs/tags/{target_tag}^{{commit}}")[1] != there:
            # Somebody has put another version into the folder since then.
            update_check.write_update_result("rolled_back", from_version, target_version)
            UI.warning(f"The folder does not hold {target_tag}. The version that is in it has its "
                       "packages again. Run `vaf update` for the new one.")
            return
        update_check.write_update_result("succeeded", from_version, target_version)
        UI.success("The update is finished.")
        return
    update_check.clear_breadcrumb()
    # The interrupted update's final outcome: it ended rolled back (via recover).
    update_check.write_update_result("rolled_back", from_version, target_version, steps=left or None)
    if left:
        raise typer.Exit(1)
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
    if dry_run and not recover:
        _apply(dry_run=True, assume_yes=yes, target_tag=tag, include_prereleases=pre)
        return
    with update_check.only_updater() as alone:
        if not alone:
            # No result: the file belongs to the run that is at work.
            UI.error("Another VAF update is running. Wait until it has ended, then run `vaf update` "
                     "again with the same options.")
            raise typer.Exit(1)
        if recover:
            _recover()
            return
        _apply(dry_run=False, assume_yes=yes, target_tag=tag, include_prereleases=pre)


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
