# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Automation Planner - Per-user notes and todos for the automation calendar.
Stored under automation_planner / user_scope_id so data is isolated per user.

The machine owner has one folder, whatever name a caller gives them: no scope, "default" and the
configured local-admin scope all resolve to it (`thinking_mode.scope_data_id`). Entries that lie
under one of the owner's other names (`_locate`) are merged into that folder the
first time it is used. Without that, a note written without a scope was stored and never shown:
the calendar asks for the scope.

A caller with a blank scope ("") is nobody in particular. Its entries go to `_default`, as they
always did, and end up with the machine owner like everything else without an account.

A file that cannot be read is never written over: a list and a change of it both raise
`PlannerUnreadable`, so nobody takes it for an empty one.

An entry is not changed or deleted while an old copy of it cannot be removed
(`PlannerOldCopyLeft`): the next merge would bring the old state back. Named limit: while the
settings cannot be read, nobody is known to be the owner and no old copy is looked for, so an
entry the owner deletes then can come back.
"""
import contextlib
import hashlib
import json
import logging
import threading
import time
import uuid
from pathlib import Path
from datetime import datetime
from typing import Any, Iterable, List, Optional, Tuple

from vaf.core.platform import Platform

logger = logging.getLogger("vaf.core.automation_planner")

_NO_SCOPE_DIR = "_default"
_LOCK_NAME = ".planner.lock"
_LOCK_TIMEOUT_S = 5.0
# A list does not need the merge to be done now; the next one can do it.
_LIST_MERGE_WAIT_S = 0.2
_lock = threading.Lock()
_reported: set = set()


class PlannerStoreBusy(OSError):
    """Another writer held the store past the wait. The same call may succeed later."""


class PlannerUnreadable(OSError):
    """The stored file is there and cannot be read, or holds no list."""


class PlannerOldCopyLeft(OSError):
    """An old copy of the entries could not be removed after the merge and would undo the change.
    The log names the file."""


def _base_dir() -> Path:
    return Platform.vaf_dir() / "automation_planner"


@contextlib.contextmanager
def _store_lock(wait_s: Optional[float] = None):
    """One reader-changer-writer at a time, in this process and across processes, or
    `PlannerStoreBusy` after `wait_s`. The merge removes a file after moving its entries, so a
    change that read the owner's list before the merge and wrote it afterwards would lose them.
    Not reentrant. A plain read needs no lock: files are replaced whole."""
    from vaf.core.secure_store import _get_filelock_cls
    wait_s = _LOCK_TIMEOUT_S if wait_s is None else wait_s
    until = time.monotonic() + wait_s
    if not _lock.acquire(timeout=wait_s):
        raise PlannerStoreBusy("the notes and to-dos are being changed elsewhere")
    try:
        lock_cls = _get_filelock_cls()
        if lock_cls is None:
            yield
            return
        from filelock import Timeout
        _base_dir().mkdir(parents=True, exist_ok=True)
        held = lock_cls(str(_base_dir() / _LOCK_NAME), timeout=max(0.0, until - time.monotonic()))
        try:
            held.acquire()
        except Timeout:     # an OSError whose text names the path
            raise PlannerStoreBusy("the notes and to-dos are being changed elsewhere") from None
        except OSError as e:
            logger.warning("Planner lock file not opened: %r", e)
            raise OSError("the lock of the notes and to-dos could not be opened") from None
        try:
            yield
        finally:
            held.release()
    finally:
        _lock.release()


def _report_once(path: Path, what: str) -> None:
    if str(path) not in _reported:
        _reported.add(str(path))
        logger.warning("%s: %s", what, path)


def _read_entries(path: Path) -> Optional[List[Any]]:
    """The entries of a file; [] when there is none or it is empty, None when it cannot be read
    or holds no list."""
    from vaf.core.secure_store import read_past_a_writer
    try:
        raw = read_past_a_writer(path)
        data = json.loads(raw.decode("utf-8")) if raw.strip() else []
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, list):
        _report_once(path, "Notes or to-dos that cannot be read, left as they are")
        return None
    return data


def _entries_of(path: Path) -> List[Any]:
    entries = _read_entries(path)
    if entries is None:
        raise PlannerUnreadable("the stored notes or to-dos cannot be read; nothing was changed")
    return entries


def _save_json(path: Path, data: List[Any]) -> None:
    """Replaced whole, so a crash leaves the old file. Plain JSON: the at-rest sweep and the
    backup list this store as one that is not encrypted."""
    from vaf.core.data_files import write_json_atomic
    write_json_atomic(path, data, encrypt=False, indent=2)


def _placeholder_is_the_owner() -> bool:
    """Whether the placeholder scope really stands for the owner: no admin account is set up. The
    settings answer the same placeholder when `config.json` could not be read (some of those
    answers carry no mark), and then the owner's own folder is another one."""
    from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID, Config
    try:
        stored = Config._read_config_file(last_good=False)
    except FileNotFoundError:
        return True
    except Exception:
        return False
    return isinstance(stored, dict) and (
        stored.get("local_admin_scope_id") or LEGACY_LOCAL_ADMIN_SCOPE_ID) == LEGACY_LOCAL_ADMIN_SCOPE_ID


def _locate(user_scope_id: Optional[str], name: str) -> Tuple[Path, List[Path]]:
    """The caller's file called `name`, and the files under the machine owner's other names that
    belong into it: entries without a scope, the alias "default", and the scopes the owner worked
    under before (`claimable_owner_scopes`, asked only when such a file is there). None of those
    for every other account and when it is not certain who the owner is.

    Both from one answer about who the owner is, which every caller passes on: the settings can
    change between two questions, and the file in use would then count as one to merge away."""
    from vaf.core.config import (LEGACY_LOCAL_ADMIN_SCOPE_ID, claimable_owner_scopes,
                                 former_owner_scopes)
    from vaf.core.thinking_mode import scope_data_id, scope_storage_key
    is_owner = scope_storage_key(user_scope_id) == "default"
    own = scope_data_id(user_scope_id)
    path = _base_dir() / (own or _NO_SCOPE_DIR) / name
    if not is_owner or not own:
        return path, []

    def _others(folders: Iterable[str]) -> List[Path]:
        found = [_base_dir() / folder / name for folder in folders if folder != own]
        return [p for p in found if _is_another_file(p, path)]

    strays = _others((_NO_SCOPE_DIR, "default"))
    if _others(former_owner_scopes()):
        strays += _others(claimable_owner_scopes(own))
    if strays and own == LEGACY_LOCAL_ADMIN_SCOPE_ID and not _placeholder_is_the_owner():
        return path, []
    return path, strays


def _is_another_file(stray: Path, path: Path) -> bool:
    """Whether `stray` exists and is not the file in use, also not under a linked folder: it is
    removed after the merge. A file that went away meanwhile, or cannot be asked, is nothing to
    merge."""
    try:
        return stray != path and stray.exists() and not (path.exists() and stray.samefile(path))
    except OSError:
        return False


def _with_new_id(entry: dict, merged: List[Any], ids: set) -> dict:
    """`entry` under a free id made from its own content, so a merge that is repeated finds the
    entry it already moved instead of adding it again."""
    text = json.dumps(entry, sort_keys=True)
    n = 0
    while True:
        moved = dict(entry, id=hashlib.sha256(f"{n}:{text}".encode("utf-8")).hexdigest()[:8])
        if moved["id"] not in ids or moved in merged:
            return moved
        n += 1


def _merge_entries(own: List[Any], other: List[Any]) -> List[Any]:
    """`own` plus the entries of `other` it does not have. One that shares its id with another
    entry is kept under a new id."""
    merged = list(own)
    ids = {e["id"] for e in merged if isinstance(e, dict) and isinstance(e.get("id"), str)}
    for entry in other:
        if entry in merged:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            if entry["id"] in ids:
                entry = _with_new_id(entry, merged, ids)
                if entry in merged:
                    continue
            ids.add(entry["id"])
        merged.append(entry)
    return merged


def _merge(path: Path, strays: List[Path]) -> bool:
    """Move the entries of `strays` into `path`; the caller holds the store lock. The owner's file
    is written before the other one is removed, so a crash in between repeats the merge and loses
    nothing. When either file cannot be read, or a step fails, both stay as they are. False when
    entries were taken over and their old file is still there: the next merge brings them back
    as they were, whatever happens to them until then."""
    done = True
    for source in strays:
        if not _is_another_file(source, path):
            continue
        taken_over = False
        try:
            own, other = _read_entries(path), _read_entries(source)
            if own is None or other is None:
                continue
            merged = _merge_entries(own, other)
            if len(merged) != len(own):
                _save_json(path, merged)
            taken_over = bool(other)
            source.unlink(missing_ok=True)
        except (OSError, ValueError) as e:
            done = done and not taken_over
            _report_once(source, f"Notes or to-dos not moved to the machine owner ({type(e).__name__})")
    return done


def _path_to_change(user_scope_id: Optional[str], name: str, *, adding: bool = False) -> Path:
    """The caller's file with everything that belongs into it. Under the store lock. Refused when
    an old copy could undo the change; a new entry (`adding`) has none."""
    path, strays = _locate(user_scope_id, name)
    if not _merge(path, strays) and not adding:
        raise PlannerOldCopyLeft("an old copy of the notes or to-dos could not be removed; nothing was changed")
    return path


def _list_entries(user_scope_id: Optional[str], name: str) -> List[dict]:
    path, strays = _locate(user_scope_id, name)
    if strays:
        try:
            with _store_lock(_LIST_MERGE_WAIT_S):
                _merge(path, strays)
        except OSError as e:
            logger.warning("Notes or to-dos not merged now: %s", e)
    return [e for e in _entries_of(path) if isinstance(e, dict) and e.get("id")]


def _delete_entry(user_scope_id: Optional[str], name: str, entry_id: str) -> bool:
    with _store_lock():
        path = _path_to_change(user_scope_id, name)
        entries = _entries_of(path)
        kept = [e for e in entries if not (isinstance(e, dict) and e.get("id") == entry_id)]
        if len(kept) == len(entries):
            return False
        _save_json(path, kept)
        return True


# --- Notes ---

def list_notes(user_scope_id: Optional[str] = None, include_handled: bool = False) -> List[dict]:
    """Return notes for the user. Each note: id, title (optional), content, created_at, handled.
    By default HANDLED notes are excluded so a note that was already processed does not re-surface
    (e.g. in the thinking-run gather) and effectively disappears from the list. Pass
    include_handled=True for an audit/full view."""
    notes = _list_entries(user_scope_id, "notes.json")
    if not include_handled:
        notes = [n for n in notes if not bool(n.get("handled"))]
    return notes


def add_note(
    user_scope_id: Optional[str],
    content: str,
    title: Optional[str] = None,
) -> dict:
    """Add a note. Returns the created note with id and created_at."""
    note = {
        "id": str(uuid.uuid4())[:8],
        "title": (title or "").strip() or None,
        "content": (content or "").strip(),
        "created_at": datetime.now().isoformat(),
        "handled": False,
    }
    with _store_lock():
        path = _path_to_change(user_scope_id, "notes.json", adding=True)
        _save_json(path, _entries_of(path) + [note])
    return note


def set_note_handled(user_scope_id: Optional[str], note_id: str, handled: bool = True) -> bool:
    """Mark a note handled (so it stops re-surfacing) or un-handle it. Returns True if found.
    Used to stop a processed note from being re-processed every run; reversible (handled=False)."""
    with _store_lock():
        path = _path_to_change(user_scope_id, "notes.json")
        notes = _entries_of(path)
        for n in notes:
            if isinstance(n, dict) and n.get("id") == note_id:
                n["handled"] = bool(handled)
                n["handled_at"] = datetime.now().isoformat() if handled else None
                _save_json(path, notes)
                return True
    return False


def delete_note(user_scope_id: Optional[str], note_id: str) -> bool:
    """Remove a note by id. Returns True if removed."""
    return _delete_entry(user_scope_id, "notes.json", note_id)


# --- Todos ---

def list_todos(user_scope_id: Optional[str] = None) -> List[dict]:
    """Return all todos for the user. Each todo: id, text, created_at, due_at, done."""
    return _list_entries(user_scope_id, "todos.json")


def add_todo(
    user_scope_id: Optional[str],
    text: str,
    due_at: Optional[str] = None,
) -> dict:
    """Add a todo. due_at can be ISO8601 or YYYY-MM-DD. Returns the created todo."""
    todo = {
        "id": str(uuid.uuid4())[:8],
        "text": (text or "").strip(),
        "created_at": datetime.now().isoformat(),
        "due_at": (due_at or "").strip() or None,
        "done": False,
    }
    with _store_lock():
        path = _path_to_change(user_scope_id, "todos.json", adding=True)
        _save_json(path, _entries_of(path) + [todo])
    return todo


def update_todo(
    user_scope_id: Optional[str],
    todo_id: str,
    text: Optional[str] = None,
    done: Optional[bool] = None,
    due_at: Optional[str] = None,
) -> Optional[dict]:
    """Update a todo by id. Returns the updated todo or None if not found."""
    with _store_lock():
        path = _path_to_change(user_scope_id, "todos.json")
        todos = _entries_of(path)
        for t in todos:
            if isinstance(t, dict) and t.get("id") == todo_id:
                if text is not None:
                    t["text"] = text.strip()
                if done is not None:
                    t["done"] = bool(done)
                if due_at is not None:
                    t["due_at"] = due_at.strip() or None
                _save_json(path, todos)
                return t
    return None


def delete_todo(user_scope_id: Optional[str], todo_id: str) -> bool:
    """Remove a todo by id. Returns True if removed."""
    return _delete_entry(user_scope_id, "todos.json", todo_id)
