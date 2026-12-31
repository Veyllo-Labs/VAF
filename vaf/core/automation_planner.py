# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Automation Planner - Per-user notes and todos for the automation calendar.
Stored under automation_planner / user_scope_id so data is isolated per user.

The machine owner has one folder, whatever name a caller gives them: no scope, "default" and the
configured local-admin scope all resolve to it (`thinking_mode.scope_data_id`). Entries that lie
under one of the owner's other names (`_owner_folders_to_merge`) are merged into that folder the
first time it is used. Without that, a note written without a scope was stored and never shown:
the calendar asks for the scope.

A caller with a blank scope ("") is nobody in particular. Its entries go to `_default`, as they
always did, and end up with the machine owner like everything else without an account.

A file that cannot be read is never written over: lists answer without it, a change raises.
"""
import contextlib
import hashlib
import json
import logging
import threading
import uuid
from pathlib import Path
from datetime import datetime
from typing import List, Optional, Any

from vaf.core.platform import Platform

logger = logging.getLogger("vaf.core.automation_planner")

_NO_SCOPE_DIR = "_default"
_LOCK_TIMEOUT_S = 5.0
_lock = threading.Lock()
_reported: set = set()


def _base_dir() -> Path:
    return Platform.vaf_dir() / "automation_planner"


def _planner_dir(user_scope_id: Optional[str]) -> Path:
    from vaf.core.thinking_mode import scope_data_id
    return _base_dir() / (scope_data_id(user_scope_id) or _NO_SCOPE_DIR)


@contextlib.contextmanager
def _store_lock():
    """One reader-changer-writer at a time, in this process and across processes. The merge
    removes a file after moving its entries, so a change that read the owner's list before the
    merge and wrote it afterwards would lose them. Not reentrant. A plain read needs no lock:
    files are replaced whole."""
    from vaf.core.secure_store import _get_filelock_cls
    if not _lock.acquire(timeout=_LOCK_TIMEOUT_S):
        raise OSError("the notes and to-dos are being written by another process")
    try:
        lock_cls = _get_filelock_cls()
        if lock_cls is None:
            yield
            return
        _base_dir().mkdir(parents=True, exist_ok=True)
        held = lock_cls(str(_base_dir() / ".planner.lock"), timeout=_LOCK_TIMEOUT_S)
        try:
            held.acquire()
        except OSError:     # filelock's Timeout is one, and its text names the path
            raise OSError("the notes and to-dos are being written by another process") from None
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


def _entries_to_change(path: Path) -> List[Any]:
    entries = _read_entries(path)
    if entries is None:
        raise OSError(f"{path.name} cannot be read, so nothing was changed in it")
    return entries


def _save_json(path: Path, data: List[Any]) -> None:
    """Replaced whole, so a crash leaves the old file. Plain JSON: the at-rest sweep and the
    backup list this store as one that is not encrypted."""
    from vaf.core.data_files import write_json_atomic
    write_json_atomic(path, data, encrypt=False, indent=2)


def _owner_folders_to_merge(user_scope_id: Optional[str], name: str) -> List[Path]:
    """The files called `name` under the machine owner's other names, when `user_scope_id` is the
    owner: entries without a scope, the alias "default", and the placeholder scope that stands
    for the owner until the first admin account exists (or while the settings cannot be read).
    Empty for every other account and when no owner scope can be read."""
    from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID
    from vaf.core.thinking_mode import scope_data_id, scope_storage_key
    if scope_storage_key(user_scope_id) != "default":
        return []
    own = scope_data_id(user_scope_id)
    if not own:
        return []
    target = _base_dir() / own / name
    paths = [_base_dir() / folder / name
             for folder in (_NO_SCOPE_DIR, "default", LEGACY_LOCAL_ADMIN_SCOPE_ID) if folder != own]
    # A folder that is a link to the owner's own holds the same file: removing it "after the
    # merge" would remove the only copy.
    return [p for p in paths if p.exists() and not (target.exists() and p.samefile(target))]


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


def _merge_owner_files(user_scope_id: Optional[str], path: Path) -> None:
    """Move the owner's stray entries into `path`; the caller holds the store lock. The owner's
    file is written before the other one is removed, so a crash in between repeats the merge and
    loses nothing. When either file cannot be read, or a step fails, both stay as they are."""
    for source in _owner_folders_to_merge(user_scope_id, path.name):
        try:
            own, other = _read_entries(path), _read_entries(source)
            if own is None or other is None:
                continue
            merged = _merge_entries(own, other)
            if len(merged) != len(own):
                _save_json(path, merged)
            source.unlink()
        except (OSError, ValueError) as e:
            _report_once(source, f"Notes or to-dos not moved to the machine owner ({type(e).__name__})")


def _path_to_change(user_scope_id: Optional[str], name: str) -> Path:
    """The caller's file with everything that belongs into it. Under the store lock."""
    path = _planner_dir(user_scope_id) / name
    _merge_owner_files(user_scope_id, path)
    return path


def _list_entries(user_scope_id: Optional[str], name: str) -> List[dict]:
    if _owner_folders_to_merge(user_scope_id, name):
        try:
            with _store_lock():
                _path_to_change(user_scope_id, name)
        except OSError as e:
            logger.warning("Notes or to-dos not merged now: %s", e)
    raw = _read_entries(_planner_dir(user_scope_id) / name) or []
    return [e for e in raw if isinstance(e, dict) and e.get("id")]


def _delete_entry(user_scope_id: Optional[str], name: str, entry_id: str) -> bool:
    with _store_lock():
        path = _path_to_change(user_scope_id, name)
        entries = _entries_to_change(path)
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
        path = _path_to_change(user_scope_id, "notes.json")
        _save_json(path, _entries_to_change(path) + [note])
    return note


def set_note_handled(user_scope_id: Optional[str], note_id: str, handled: bool = True) -> bool:
    """Mark a note handled (so it stops re-surfacing) or un-handle it. Returns True if found.
    Used to stop a processed note from being re-processed every run; reversible (handled=False)."""
    with _store_lock():
        path = _path_to_change(user_scope_id, "notes.json")
        notes = _entries_to_change(path)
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
        path = _path_to_change(user_scope_id, "todos.json")
        _save_json(path, _entries_to_change(path) + [todo])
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
        todos = _entries_to_change(path)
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
