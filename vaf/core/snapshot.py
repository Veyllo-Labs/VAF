# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Snapshot - Git-based code change tracking and undo
Track file changes and revert to previous states

A folder's stored snapshots are UNTRUSTED. They live in the folder itself
(`.vaf/snapshots`: `index.json`, and per file snapshot a folder with its files and their
list, `metadata.json`), so whoever supplies the folder supplies them: a cloned repository
carries them, links included. So a snapshot id, a file name and every folder on the way are
judged before anything is read, written or deleted by them:

- Nothing outside the project is read, written or deleted, and nothing below `.git` or
  `.vaf` is restored (git starts programs its config names, and `.vaf` holds the project
  notes, the task state and this list).
- A name VAF never writes (it leaves the snapshot, names `.git` or `.vaf`, or has a type VAF
  does not store) refuses the whole snapshot, before the first write: the list was not
  written by VAF.
- A link in the project is left alone and named, and the other files are restored: links in
  a project are normal, and a snapshot of an older version may list files below one.
- A `.vaf`, `.vaf/snapshots` or `index.json` that is a link is not used at all.

In a git project a snapshot is a commit, and undo is git's own checkout of the project folder
without `.vaf`; no name the commit holds is looked up here. git replaces a link that lies
where it restores a file and writes nothing through it; a link the commit holds comes back
as a link.

Every file is opened through `vaf.core.path_jail` in a folder judged by `folder_below`, and
a snapshot is deleted by `remove_below`; what is left on Windows is named there. The project
folder is judged once (`JudgedRoot`). In the home folder, and in a folder that holds
its configuration, every file is asked for instead: no snapshot is kept in the home folder,
whose `.vaf` is VAF's own state, and undoing an older one there leaves the configuration alone.

Named boundaries. The content stays the folder's: undoing a planted snapshot can still
replace project files with planted text, among them files other programs read as settings. So
undo says how many files it wrote, or which commit git went back to. A hard link is not
seen, as for every writer.
"""
import contextlib
import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

# The folder can be a coding agent's project, whose .git its jailed shell writes: git runs
# through the project runner, which starts no hook, filter or driver that config names.
from vaf.core.git_runner import resolve_commit, run_project_git
from vaf.core.path_jail import (JudgedRoot, PathEscape, WriteRefused, _protected,
                                contained_path, describe_error, discard_written, folder_below,
                                open_for_read, open_for_write, remove_below, safe_entry_name,
                                walk_without_links)

_SNAPSHOTS = (".vaf", "snapshots")
_INDEX = "index.json"
_METADATA = "metadata.json"
# Never part of a snapshot, at any depth.
_NOT_OURS = (".git", ".vaf")
# The same for git: `.vaf` in any case, at any depth, as a folder, a file or a link.
_NOT_VAF = (":(top,exclude,icase,glob)**/.vaf", ":(top,exclude,icase,glob)**/.vaf/**")
# The text files a file snapshot keeps (simplified). A type may be added, never removed: a
# list that holds another one is refused, and older snapshots hold these.
_SUFFIXES = (".py", ".js", ".ts", ".json", ".yaml", ".yml", ".md", ".txt", ".toml", ".cfg")

_NOT_USED = "Snapshots are not used here: this folder's "
_NOT_STORED = "The snapshot could not be stored in this folder's .vaf/snapshots."


# ═══════════════════════════════════════════════════════════════════════════════
# JUDGING WHAT A STORED SNAPSHOT NAMES
# ═══════════════════════════════════════════════════════════════════════════════

def _is_itself(path: str) -> bool:
    """No link (junction, short name) at `path` or above it."""
    return os.path.normcase(os.path.realpath(path)) == os.path.normcase(path)


def _file_parts(folder: str, name) -> tuple:
    """The parts of a file name in a snapshot's list, or `PathEscape` (a ValueError) for one
    VAF never writes. `folder` is the real folder the name is read below. Backslashes are
    read as separators: a snapshot made on Windows lists them."""
    from vaf.core.data_stores import _norm_parts
    if not isinstance(name, str):
        raise PathEscape("not a file name")
    target = contained_path(folder, name)
    parts = tuple(name.replace("\\", "/").split("/"))
    if Path(parts[-1]).suffix not in _SUFFIXES:
        raise PathEscape("not a type VAF stores")
    if target != Path(folder, *parts):          # a link below `folder`, or outer whitespace
        raise PathEscape("not the path it names")
    for part in parts:
        plain = _norm_parts(part)               # empty for "" and "." (and "...")
        if not plain or plain[0] in _NOT_OURS:
            raise PathEscape("not a file of the project")
    return parts


def _is_file_list(parts: tuple) -> bool:
    """The snapshot's own `metadata.json` lies where a project's file of that name would."""
    from vaf.core.data_stores import _norm_parts
    return _norm_parts(parts[0]) == (_METADATA,)


class _Folders:
    """`folder_below` for the many files of one tree: each folder is judged once. A tree that
    is written has the opener of its judged root."""

    def __init__(self, root: str, opener=None):
        self.root = root
        self.open_for_write = opener
        self._create = opener is not None
        self._known: Dict[str, object] = {}

    def real(self, parts) -> str:
        here = self.root
        for name in parts:
            want = os.path.join(here, name)
            if want not in self._known:
                try:
                    self._known[want] = folder_below(here, (name,), create=self._create)
                except (OSError, ValueError) as exc:
                    self._known[want] = exc
            known = self._known[want]
            if isinstance(known, Exception):
                raise known.with_traceback(None)
            here = known
        return here


def _why_not(path: str, exc: Exception, verb: str) -> str:
    """Why `path` could not be `verb` ("read", "written"), for the person."""
    if not _is_itself(path):
        return "a link"
    if isinstance(exc, WriteRefused):
        what = _protected(path)
        return f"it belongs to {what}" if what else f"could not be {verb}: not a file"
    if isinstance(exc, PermissionError):
        read_only = os.path.isfile(path) and not os.stat(path).st_mode & 0o222
        return "read-only" if verb == "written" and read_only else "no permission"
    if isinstance(exc, OSError):
        return f"could not be {verb}: {describe_error(exc, log=False)}"
    return ("could not be read: not a file" if verb == "read"
            else "could not be written: a file is where its folder was")


def _copy_file(sources: _Folders, targets: _Folders, parts: tuple, missing: str) -> str:
    """Copy one judged file from one tree to the other. "", or why it was left alone. A new
    file gets the source's permissions, an existing one keeps its own."""
    try:
        folder = sources.real(parts[:-1])
        source = open_for_read(os.path.join(folder, parts[-1]), expect_folder=folder)
    except FileNotFoundError:
        return missing
    except (OSError, ValueError) as exc:
        return _why_not(os.path.join(sources.root, *parts), exc, "read")
    target = os.path.join(targets.root, *parts)
    with source:
        try:
            folder = targets.real(parts[:-1])
            new = not os.path.lexists(target)
            out = targets.open_for_write(target, expect_folder=folder)
        except (OSError, ValueError) as exc:
            return _why_not(target, exc, "written")
        try:
            with out:
                try:
                    shutil.copyfileobj(source, out)
                    out.flush()
                except OSError:
                    if new:
                        discard_written(target, out)
                    raise
                # Windows keeps no permission bits, only a read-only flag that would make
                # the snapshot's own copy undeletable.
                if new and os.name != "nt":
                    with contextlib.suppress(OSError):      # a file system without modes
                        os.fchmod(out.fileno(), os.fstat(source.fileno()).st_mode & 0o777)
        except OSError as exc:
            why = describe_error(exc, log=False)
            return f"could not be written: {why}" if new else f"only partly written: {why}"
    return ""


def _shown(name, limit: int = 60) -> str:
    """A name from a stored snapshot, or git's own words, for one line on a terminal."""
    from vaf.core.terminal_text import terminal_text
    from vaf.core.tool_dispatch import clip_middle
    text = name if isinstance(name, str) else type(name).__name__
    text = terminal_text(clip_middle(text, 400, marker="..."))
    return " ".join(clip_middle(" ".join(text.split()), limit, marker="...").split())


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _listed(files) -> str:
    """`(name, why)` rows as text, the first five and a count."""
    text = ", ".join(f"`{_shown(name)}` ({why})" for name, why in files[:5])
    return text + (f" and {len(files) - 5} more" if len(files) > 5 else "")


# ═══════════════════════════════════════════════════════════════════════════════
# SNAPSHOT CLASS
# ═══════════════════════════════════════════════════════════════════════════════

class Snapshot:
    """
    Manages file snapshots for undo functionality.
    Uses Git when available, falls back to file-based snapshots.

    `problem` is what the last call has to tell the person, or "": what it left alone, or why
    it did nothing. It is one line of plain text without control characters; a caller shows
    it instead of claiming success, and escapes it where it prints markup. `came_back` is what
    the last restore did, to put behind a sentence: the number of files it wrote
    (" (12 files)"), or in a git project the commit git went back to. git tells no number.
    """
    
    def __init__(self, project_path: str = None):
        self.project_path = Path(project_path or ".").resolve()
        self.problem = ""
        self.came_back = ""
        self._folder: Optional[str] = None      # the real .vaf/snapshots, None without one
        self._blocked = ""                      # why it is not used, or ""
        self._open_for_write = self._opener()
        self._use_git = self._check_git()
        self._snapshots: List[Dict] = []
        # Looking makes no folder: `undo` in a folder without snapshots leaves it as it is.
        self._find_folder()
        self._load_index()
    
    def _check_git(self) -> bool:
        """Check if we can use Git for snapshots."""
        result = run_project_git(["rev-parse", "--is-inside-work-tree"], cwd=str(self.project_path))
        return result.returncode == 0
    
    def _find_folder(self, create: bool = False) -> bool:
        """Judge the snapshot folder, made only with `create`. False: it is not used."""
        self._folder, self._blocked = None, ""
        try:
            folder = folder_below(str(self.project_path), _SNAPSHOTS, create=create)
            index = os.path.join(folder, _INDEX)
            if os.path.lexists(index) and not (_is_itself(index) and os.path.isfile(index)):
                raise PathEscape(f"{index} is a link or not a file")
            self._folder = folder
        except FileNotFoundError:
            if create:                          # the project folder itself is gone
                self._blocked = f"{_NOT_USED}.vaf/snapshots cannot be opened."
                return False
        except (OSError, ValueError):
            for rel in (".vaf", ".vaf/snapshots", f".vaf/snapshots/{_INDEX}"):
                if not _is_itself(str(self.project_path / rel)):
                    self._blocked = f"{_NOT_USED}{rel} is a link."
                    return False
            self._blocked = f"{_NOT_USED}.vaf/snapshots cannot be opened."
            return False
        return True
    
    def _opener(self):
        """How a file in the project is opened to write it: the project judged once, or, where
        it holds more than a project, every file asked for."""
        try:
            return JudgedRoot(self.project_path).open_for_write
        except WriteRefused:
            return open_for_write
    
    def _may_store(self, create: bool) -> bool:
        """Whether snapshots are kept here, asked before a commit or a deletion."""
        what = (_protected(self.project_path.joinpath(*_SNAPSHOTS))
                if self._open_for_write is open_for_write else "")
        if what:
            home = os.path.realpath(os.path.expanduser("~"))
            self.problem = ("Snapshots are not kept for the home folder."
                            if str(self.project_path) == home else
                            f"Snapshots are not kept in this folder: it belongs to {what}.")
            return False
        self._find_folder(create)
        self.problem = self._blocked
        return not self._blocked
    
    @staticmethod
    def _read_json(folder: str, name: str):
        with open_for_read(os.path.join(folder, name), expect_folder=folder) as f:
            return json.load(f)
    
    def _write_json(self, folder: str, name: str, data) -> None:
        with self._open_for_write(os.path.join(folder, name), "w", encoding="utf-8",
                                  expect_folder=folder) as f:
            json.dump(data, f, indent=2)
    
    def _load_index(self):
        """Load snapshot index. A row without a text id is dropped, every field is text."""
        self._snapshots = []
        if self._folder is None:
            return
        try:
            rows = self._read_json(self._folder, _INDEX)["snapshots"]
            self._snapshots = [
                {"id": row["id"], "type": str(row.get("type") or "file"),
                 "created": str(row.get("created") or ""),
                 "message": str(row.get("message") or "")}
                for row in rows
                if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]]
        except Exception:
            self._snapshots = []
    
    def _save_index(self, rows: List[Dict]):
        """Save snapshot index."""
        self._write_json(self._folder, _INDEX, {"snapshots": rows})
        self._snapshots = rows
    
    # ═══════════════════════════════════════════════════════════════════════════
    # GIT-BASED SNAPSHOTS
    # ═══════════════════════════════════════════════════════════════════════════
    
    def _git_snapshot(self, message: str = None) -> Optional[str]:
        """Create a Git-based snapshot (stash or commit)."""
        cwd = str(self.project_path)
        status = run_project_git(["status", "--porcelain"], cwd=cwd)
        if status.returncode != 0 or not status.stdout.strip():
            return None  # No changes, or no git

        run_project_git(["add", "-A"], cwd=cwd)

        # Create commit with VAF marker
        msg = message or f"VAF snapshot {datetime.now().isoformat()}"
        result = run_project_git(["commit", "-m", f"[VAF] {msg}"], cwd=cwd)
        if result.returncode == 0:
            hash_result = run_project_git(["rev-parse", "HEAD"], cwd=cwd)
            return hash_result.stdout.strip()[:8] or None
        return None
    
    def _git_restore(self, commit_hash: str) -> bool:
        """Restore the project folder to a Git commit, all but `.vaf`: the commit's copy of it
        would replace the project notes and this list with older ones."""
        # The id comes from an index file inside the project: only a commit id it resolves
        # to reaches the command line, never an option-shaped value.
        commit = resolve_commit(commit_hash, str(self.project_path))
        if not commit:
            self.problem = "Nothing was restored: git could not restore this snapshot."
            return False
        # The folder by its absolute (resolved) path, not ".": git runs in the repository's top
        # folder, so "." would restore the whole repository from a subfolder. literal: a
        # folder named "s[1]" must not match "s1" as a glob.
        # No name out of the commit is looked up here, not even to count: a tree can hold a
        # rooted name or "..", and a link in the project can lead a name outside. git judges
        # its own names.
        result = run_project_git(
            ["checkout", commit, "--", f":(literal){self.project_path}", *_NOT_VAF],
            cwd=str(self.project_path))
        if result.returncode != 0:
            why = _shown(result.stderr or "", 200)
            # A git that is ended at its time limit leaves its lock behind, and every later git
            # stops at it. It is never deleted here: another git may hold it.
            lock = self._index_lock()
            if lock and "index.lock" in (result.stderr or ""):      # git takes it first of all
                self.problem = (f"Nothing was restored: `{lock}` says that another git is working "
                                "in this project. If none is, delete that file and undo again.")
                return False
            self.problem = ("git could not restore everything, and some files may already be "
                            "changed" + (f": {why}" if why else "."))
            if lock:
                self.problem += (f". `{lock}` is there: if no other git is working in this "
                                 "project, delete that file before you undo again.")
            return False
        self.came_back = f" (git put the project's files back to commit {commit[:8]})"
        return True

    def _index_lock(self) -> str:
        """The lock git holds while it changes the index of the repository this folder lies in,
        as a path to show; "" when there is none."""
        for folder in (self.project_path, *self.project_path.parents):
            if (folder / ".git").is_dir():
                lock = folder / ".git" / "index.lock"
                return _shown(str(lock), 300) if os.path.lexists(lock) else ""
        return ""

    def _git_diff(self, commit_hash: str = None) -> str:
        """Get Git diff."""
        args = ["diff"]
        if commit_hash:
            # `git diff --output=<file>` would write over that file: a commit id only.
            commit = resolve_commit(commit_hash, str(self.project_path))
            if not commit:
                return ""
            args.append(commit)
        return run_project_git(args, cwd=str(self.project_path)).stdout or ""
    
    # ═══════════════════════════════════════════════════════════════════════════
    # FILE-BASED SNAPSHOTS (fallback)
    # ═══════════════════════════════════════════════════════════════════════════
    
    def _snapshot_folder(self, snapshot_id: str, create: bool = False) -> str:
        """The real folder of a file snapshot, or an error: the id comes from the index."""
        if safe_entry_name(snapshot_id) != snapshot_id:
            raise PathEscape("not a snapshot id")
        return folder_below(self._folder, (snapshot_id,), create=create)
    
    def _file_snapshot(self, message: str = None) -> str:
        """Create file-based snapshot. Links are not part of it, nor what is below one."""
        project = str(self.project_path)
        snapshot_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        folder = self._snapshot_folder(snapshot_id, create=True)
        sources, targets = _Folders(project), _Folders(folder, self._open_for_write)
        saved, left = [], []
        
        def unreadable(exc):
            left.append((os.path.relpath(exc.filename or project, project), "could not be read"))
        
        for name, is_folder in walk_without_links(project, skip=_NOT_OURS, onerror=unreadable):
            if is_folder or Path(name).suffix not in _SUFFIXES:
                continue
            # Judged as a restore will judge it: what that would refuse is not recorded.
            try:
                parts = _file_parts(project, name)
                usable = "/".join(parts) == name and not _is_file_list(parts)
            except (OSError, ValueError):
                usable = False
            why = (_copy_file(sources, targets, parts, "no longer there") if usable
                   else "a name snapshots cannot hold")
            if why:
                left.append((name, why))
            else:
                saved.append(name)
        
        self._write_json(folder, _METADATA, {
            "id": snapshot_id,
            "created": datetime.now().isoformat(),
            "message": message or "Snapshot",
            "files": saved,
            "type": "file"
        })
        if left:
            self.problem = f"Not in this snapshot: {_listed(left)}."
        return snapshot_id
    
    def _file_restore(self, snapshot_id: str) -> bool:
        """Restore from file-based snapshot: every name is judged first, then the files are
        written one by one."""
        judged = snapshot_id
        wanted: Dict[tuple, str] = {}
        try:
            folder = self._snapshot_folder(snapshot_id)
            names = self._read_json(folder, _METADATA)["files"]
            if not isinstance(names, list):
                raise ValueError("no list of files")
            for judged in names:
                wanted[_file_parts(folder, judged)] = judged
        except Exception:
            self.problem = ("Nothing was restored: the snapshot list in this folder is damaged "
                            f"or was not written by VAF (`{_shown(judged)}`).")
            return False
        
        sources = _Folders(folder)
        targets = _Folders(str(self.project_path), self._open_for_write)
        left = []
        for parts, name in wanted.items():
            missing = "not in the snapshot"
            why = (missing if _is_file_list(parts)
                   else _copy_file(sources, targets, parts, missing))
            if why:
                left.append((name, why))
        
        restored = len(wanted) - len(left)
        if not wanted:
            self.problem = "Nothing was restored: this snapshot holds no files."
        elif left:
            self.problem = ((f"Restored {_count(restored, 'file')}." if restored
                             else "Nothing was restored.") + f" Left alone: {_listed(left)}.")
        self.came_back = f" ({_count(restored, 'file')})"
        return restored > 0
    
    # ═══════════════════════════════════════════════════════════════════════════
    # PUBLIC API
    # ═══════════════════════════════════════════════════════════════════════════
    
    def track(self, message: str = None) -> Optional[str]:
        """
        Create a snapshot of the current state.
        Returns snapshot ID or None if no changes.
        """
        self.problem = ""
        if not self._may_store(create=True):
            return None
        try:
            if self._use_git:
                snapshot_id = self._git_snapshot(message)
            else:
                snapshot_id = self._file_snapshot(message)
            if snapshot_id:
                self._save_index(self._snapshots + [{
                    "id": snapshot_id,
                    "type": "git" if self._use_git else "file",
                    "created": datetime.now().isoformat(),
                    "message": message or "Snapshot"
                }])
        except (OSError, ValueError):
            self.problem = _NOT_STORED
            return None
        return snapshot_id
    
    def restore(self, snapshot_id: str = None) -> bool:
        """
        Restore to a previous snapshot.
        If no ID given, restores to previous snapshot.
        True when at least one file came back, or git went back to its commit; `problem` names
        what did not.
        """
        self.problem, self.came_back = self._blocked, ""
        if self._blocked or not self._snapshots:
            return False
        if not snapshot_id:
            # Find last snapshot
            snapshot_id = self._snapshots[-1]["id"]
        
        # Find snapshot info
        snapshot_info = None
        for s in self._snapshots:
            if s["id"] == snapshot_id:
                snapshot_info = s
                break
        
        if not snapshot_info:
            return False
        
        if snapshot_info["type"] == "git":
            return self._git_restore(snapshot_id)
        return self._file_restore(snapshot_id)
    
    def diff(self, snapshot_id: str = None) -> str:
        """Get diff from snapshot to current state."""
        if self._use_git:
            return self._git_diff(snapshot_id)
        else:
            # Basic file-based diff (simplified)
            return "File-based diff not fully implemented. Use Git for full diff support."
    
    def list(self, limit: int = 20) -> List[Dict]:
        """List available snapshots."""
        self.problem = self._blocked
        return self._snapshots[-limit:][::-1]  # Most recent first
    
    def undo(self) -> bool:
        """Undo to the previous snapshot."""
        return self.restore()
    
    def clear_old(self, keep: int = 50) -> int:
        """Remove old snapshots, keeping the most recent ones. A git row only leaves the
        list; a file row names a folder, which is deleted only inside `.vaf/snapshots`."""
        self.problem = ""
        if (not self._may_store(create=False) or self._folder is None
                or keep < 0 or len(self._snapshots) <= keep):
            return 0
        
        cut = len(self._snapshots) - keep
        removed, stuck = 0, []
        for row in self._snapshots[:cut]:
            if row["type"] == "git":
                continue
            try:
                self._snapshot_folder(row["id"])
            except (OSError, ValueError):
                continue
            try:
                remove_below(self._folder, row["id"])
                removed += 1
            # RecursionError: on the Windows branch `rmtree` may call itself for every level.
            except (OSError, ValueError, RecursionError):
                stuck.append(row)
        if stuck:
            self.problem = "Not removed: " + _listed(
                [(row["id"], "could not be deleted") for row in stuck]) + "."
        
        try:
            self._save_index(stuck + self._snapshots[cut:])
        except (OSError, ValueError):
            self.problem = "The snapshot list in this folder could not be written."
        return removed


# ═══════════════════════════════════════════════════════════════════════════════
# CLI COMMANDS
# ═══════════════════════════════════════════════════════════════════════════════

import typer

snapshot_app = typer.Typer(help="Manage code snapshots and undo")

_snapshot: Optional[Snapshot] = None

def get_snapshot() -> Snapshot:
    global _snapshot
    if _snapshot is None:
        _snapshot = Snapshot()
    return _snapshot


def _tell(console, snap: Snapshot, text: str, also: bool = False) -> None:
    """`text`, or what the snapshot has to say instead of it (or, with `also`, after it): a
    stored name is not markup."""
    from vaf.core.terminal_text import escape_markup
    if also or not snap.problem:
        console.print(text)
    if snap.problem:
        console.print(f"[yellow]{escape_markup(snap.problem)}[/yellow]")


@snapshot_app.command("create")
def create_snapshot(
    message: str = typer.Option(None, "--message", "-m", help="Snapshot message")
):
    """Create a new snapshot of current state."""
    from vaf.core.terminal_text import TerminalConsole
    
    console = TerminalConsole()
    snap = get_snapshot()
    
    with console.status("Creating snapshot..."):
        snapshot_id = snap.track(message=message)
    
    if snapshot_id:
        _tell(console, snap, f"[green]✓ Created snapshot: {snapshot_id}[/green]", also=True)
    else:
        _tell(console, snap, "[yellow]No changes to snapshot.[/yellow]")


@snapshot_app.command("list")
def list_snapshots(
    limit: int = typer.Option(20, "--limit", "-n", help="Maximum snapshots to show")
):
    """List available snapshots."""
    from vaf.core.terminal_text import TerminalConsole
    from rich.table import Table
    from rich.text import Text
    
    console = TerminalConsole()
    snap = get_snapshot()
    snapshots = snap.list(limit=limit)
    
    if not snapshots:
        _tell(console, snap, "[yellow]No snapshots available.[/yellow]")
        return
    
    table = Table(title="Code Snapshots", show_header=True)
    table.add_column("ID", style="cyan")
    table.add_column("Type")
    table.add_column("Created")
    table.add_column("Message")
    
    # `Text`, not a string: the rows come from the folder, and a string is read as markup.
    for s in snapshots:
        table.add_row(
            Text(s["id"]),
            Text(s["type"]),
            Text(s["created"][:16] or "?"),
            Text(s["message"][:40]),
        )
    
    console.print(table)


@snapshot_app.command("restore")
def restore_snapshot(
    snapshot_id: str = typer.Argument(None, help="Snapshot ID to restore (default: last)"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation")
):
    """Restore to a previous snapshot."""
    from vaf.core.terminal_text import TerminalConsole
    
    console = TerminalConsole()
    snap = get_snapshot()
    
    if not force:
        msg = f"Restore to snapshot {snapshot_id or 'last'}?" if snapshot_id else "Restore to last snapshot?"
        if not typer.confirm(msg):
            console.print("[yellow]Cancelled.[/yellow]")
            return
    
    with console.status("Restoring..."):
        success = snap.restore(snapshot_id)
    
    _tell(console, snap, f"[green]✓ Restored to snapshot: {snapshot_id or 'last'}"
          f"{snap.came_back}[/green]"
          if success else "[red]✗ Failed to restore snapshot.[/red]")


@snapshot_app.command("undo")
def undo_changes():
    """Undo to the last snapshot (shortcut for restore)."""
    from vaf.core.terminal_text import TerminalConsole
    
    console = TerminalConsole()
    snap = get_snapshot()
    
    with console.status("Undoing changes..."):
        success = snap.undo()
    
    _tell(console, snap, f"[green]✓ Undone to last snapshot{snap.came_back}.[/green]"
          if success else "[red]✗ No snapshot to undo to.[/red]")


@snapshot_app.command("diff")
def show_diff(
    snapshot_id: str = typer.Argument(None, help="Snapshot ID to diff against")
):
    """Show diff from snapshot to current state."""
    from vaf.core.terminal_text import TerminalConsole
    from rich.syntax import Syntax
    
    console = TerminalConsole()
    snap = get_snapshot()
    
    diff_output = snap.diff(snapshot_id)
    
    if diff_output:
        syntax = Syntax(diff_output, "diff", theme="dracula")
        console.print(syntax)
    else:
        console.print("[yellow]No differences found.[/yellow]")


@snapshot_app.command("clean")
def clean_snapshots(
    keep: int = typer.Option(50, "--keep", "-k", help="Number of snapshots to keep")
):
    """Remove old snapshots."""
    from vaf.core.terminal_text import TerminalConsole
    
    console = TerminalConsole()
    snap = get_snapshot()
    
    removed = snap.clear_old(keep=keep)
    _tell(console, snap, f"[green]✓ Removed {_count(removed, 'old snapshot')}.[/green]", also=removed > 0)

