# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Deleted chats: where they stay for a while, how they come back, how they go for good.

A deleted chat is moved, never rewritten: its file goes from the store to
``<sessions>/trash/<account>/<entry>/<chat id>.json``. The entry is a folder named after the time of
the deletion (``20270101T120000000000Z-3fa9c1``), so the time needs no second file, two chats of one
id can lie there, and the file keeps the name every reader of a chat checks. A rename is the whole
step: after a stop the chat is in the list or among the deleted ones, never in both, never gone.

Whose it is comes from the record, never from who deleted it: a chat an administrator deletes goes to
its owner's deleted chats, and every function here answers for one account alone. An entry of
somebody else and one that does not exist get the same answer.

How long is the installation's setting ``deleted_chats_keep_days`` (30; 0 keeps none). Entries past it
are not offered any more and the clean-up removes them (`purge`, from the garbage collector, at
the start of a terminal, and when the setting changes).

Going for good has two steps. The entry is renamed first (``...gone``): from then on nobody is offered
it and every later clean-up finishes it. Then goes what belongs to the chat outside (attachments,
their index, the working memory, the copies from before a long chat was shortened), and the chat last,
so a stop in between is only repeated, and so is a step the disk refused. Files the agent made stay
where they are, and so do what it memorised and the backups. Attachments stay as well while another
chat, in the list, archived or deleted, uses the folder, and while nobody can say which folder it is;
the log says so.

One at a time: whatever moves an entry holds the lock of the trash, in every process, and a chat
leaves the list or comes back only under its own lock, taken first, so never between the load and
the save of one of its turns. Who cannot have a lock in time changes nothing and says "try again"
(`session.ChatNotRemoved`, `DeletedChatError`); the clean-up leaves the rest to its next run. An
entry the disk refuses is left out and named in the log, and never stops the others.

Nothing goes for good because something could not be read:
- Settings that cannot be read, or a value that is no whole number from 0 up: chats are kept and the
  clean-up removes nothing.
- A record that cannot be read: a chat deleted in that state is kept under ``_unreadable``, without
  a day until which it could come back, and comes to its owner's deleted chats once it can be read.
  The clean-up leaves an unreadable entry; its person can still remove it, and an administrator those
  that name nobody (`delete_unreadable`), by their number alone. Only 0, which is the administrator's
  word, empties everything.
- A shorter time nobody saved: settings that broke are written anew with the default. Everything here
  and the settings page go by the longer time (`keep_days`) until an administrator saves one
  (`setting_changed`), so a shorter number written into the file by hand counts only after that as well.
- A clock that jumped (`_clock_holds`): the clean-up waits until the clock has run on for a day.
- The database is away: the chat goes, its index entries expire by themselves.

NAMED BOUNDARIES: what this process deleted for good is known to this process only, so a turn that
runs in another one can store its chat again. The chat's own lock is this process's as well: a chat
a terminal brings back while the service stores a first message under its id can be lost. What
stayed for another chat's sake is named in the log alone, because the removal ends after the answer.
A chat whose id is taken comes back under a new id, and its attachment index does not follow; the
files do. Backups are not changed. Not on the facade: an application cannot delete a chat through
it, so there is nothing to bring back.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

logger = logging.getLogger("vaf.core.deleted_chats")

SETTING = "deleted_chats_keep_days"
DEFAULT_DAYS = 30
MAX_DAYS = 365

CLOCK_FORMAT = "deleted-chats-clock-1-5c21f7"

_DAY = 86400.0
# The clean-up runs twice a day. A longer step is a machine that was off, or a clock that is wrong.
_LONGEST_STEP = 7 * _DAY
_CLOCK_BACK = 3600.0

_TRASH = "trash"                          # "sessions/trash" in data_stores
UNREADABLE = "_unreadable"
_GONE = ".gone"
_FROM_ARCHIVE = ".from-archive"           # beside a chat that was deleted from the archive
_ENTRY = re.compile(r"([0-9]{8}T[0-9]{12})Z-[0-9a-f]{6}")
_TIME = "%Y%m%dT%H%M%S%f"
# The id of a chat that came back under another one: `_new_id`.
_CAME_BACK = re.compile(r"[a-z]+[0-9]{6}-[0-9a-f]{10}")
# In the metadata of such a chat: the folders its attachments lie in, and what it came back from.
EARLIER_FOLDERS = "earlier_folders"
CAME_FROM = "came_back_from"
# How much of an id every kind of chat folder name keeps at least (`session.chat_folder_name`).
_NAME_BEGINS = 20


class DeletedChatError(Exception):
    """A deleted chat could not be brought back or removed now; the text says why."""


class _Entry(NamedTuple):
    path: Path
    at: float           # when it was deleted
    gone: bool          # being removed for good

    @property
    def name(self) -> str:
        return self.path.name


# ── the setting ───────────────────────────────────────────────────────────────

def keep_days(manager=None, settings: Optional[Dict[str, Any]] = None) -> Optional[int]:
    """For how many days a deleted chat can be brought back; 0 for not at all, None when the
    settings cannot be read or hold something else there (nothing is removed then). The one answer
    for the list, the way back, every date, the settings page and the clean-up: what the settings
    say, or the longer time an administrator saved last. A file that broke is written anew with the
    default, and that is nobody's word for a shorter time."""
    days = _days_in_settings(settings)
    if manager is None:
        from vaf.core.session import SessionManager
        manager = SessionManager()
    return None if days is None else max(days, _read_clock(manager)[2] or 0)


def _days_in_settings(stored: Optional[Dict[str, Any]] = None) -> Optional[int]:
    from vaf.core.config import Config
    stored = Config.stored_or_none() if stored is None else stored
    if stored is None:
        return None
    value = stored.get(SETTING, DEFAULT_DAYS)
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip().lstrip("0")[:9] or "0")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return min(value, MAX_DAYS)


def shown_days() -> int:
    """`keep_days` for a sentence to a person."""
    days = keep_days()
    return DEFAULT_DAYS if days is None else days


def question(label: str, *, for_good: bool = False) -> str:
    """What a terminal asks before it deletes a chat."""
    days = shown_days()
    if for_good or not days:
        return f"Delete session {label} for good, with its attachments? It cannot be brought back."
    return (f"Delete session {label}? 'vaf session restore' brings it back for {days} "
            f"day{'' if days == 1 else 's'}.")


# ── the place ─────────────────────────────────────────────────────────────────

def _root(manager) -> Path:
    return manager.storage_dir / _TRASH


def _folder(manager, owner: Optional[str]) -> Path:
    """The folder of an account's deleted chats; `owner` None is a record nobody could read."""
    from vaf.core.cost import _scope_key
    from vaf.core.path_jail import PathEscape, safe_entry_name
    if owner is None:
        return _root(manager) / UNREADABLE
    folder = _root(manager) / _scope_key(owner)
    try:
        safe_entry_name(folder.name)
    except PathEscape:
        return _root(manager) / UNREADABLE
    return folder if folder.parent == _root(manager) else _root(manager) / UNREADABLE


def _time_of(name: str) -> Optional[float]:
    found = _ENTRY.fullmatch(name.removesuffix(_GONE)) if isinstance(name, str) else None
    if not found:
        return None
    try:
        return datetime.strptime(found.group(1), _TIME).replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _entries(folder: Path) -> List[_Entry]:
    """What lies in one account's folder, newest first. No links: only VAF writes here."""
    from vaf.core.account_end import _is_link
    if _is_link(folder):
        return []
    rows = []
    try:
        with os.scandir(folder) as found:
            for e in found:
                at = _time_of(e.name)
                if at is not None and e.is_dir(follow_symlinks=False) and not _is_link(folder / e.name):
                    rows.append(_Entry(folder / e.name, at, e.name.endswith(_GONE)))
    except (FileNotFoundError, NotADirectoryError):
        return []
    return sorted(rows, key=lambda e: (e.at, e.name), reverse=True)


def _folders(manager) -> List[Path]:
    try:
        with os.scandir(_root(manager)) as found:
            return sorted(Path(e.path) for e in found
                          if not e.name.startswith(".") and e.is_dir(follow_symlinks=False))
    except (FileNotFoundError, NotADirectoryError):
        return []


def _all(manager, *, strict: bool = False) -> List[_Entry]:
    """Every entry. A folder the disk refuses is left out, or raised with `strict`."""
    rows: List[_Entry] = []
    for folder in _folders(manager):
        try:
            rows += _entries(folder)
        except OSError as e:
            if strict:
                raise
            _skipped(e)
    return rows


def _skipped(e: BaseException) -> None:
    logger.warning("A deleted chat is left out, the disk refuses it: %s", _why(e))


def _with_chats(entries: Iterable[_Entry]) -> Iterator[Tuple[_Entry, Path]]:
    """These entries with the chat in each; without those that hold none, are being removed or
    cannot be opened."""
    for entry in entries:
        try:
            path = None if entry.gone else _chat_file(entry.path)
        except OSError as e:
            _skipped(e)
            continue
        if path is not None:
            yield entry, path


def _is_chat_name(name: str) -> bool:
    """A chat's file, plain or from before (compressed), and not an unfinished one of VAF's own."""
    return not name.startswith(".") and name.removesuffix(".gz").endswith(".json")


def _chat_file(entry: Path) -> Optional[Path]:
    """The chat in an entry, the plain file before the legacy compressed one."""
    try:
        names = sorted(n for n in os.listdir(entry) if _is_chat_name(n))
    except (FileNotFoundError, NotADirectoryError):
        return None
    return entry / min(names, key=lambda n: n.endswith(".gz")) if names else None


def _id_of(path: Path) -> str:
    return path.name.removesuffix(".gz").removesuffix(".json")


def files(manager) -> Iterator[Path]:
    """Every deleted chat's file, of every account; for the passes over the whole store."""
    for entry in _all(manager):
        try:
            path = _chat_file(entry.path)
        except OSError as e:
            _skipped(e)
            continue
        if path is not None:
            yield path


def entry_folders(storage_dir: Path) -> List[Tuple[str, Path]]:
    """(the account's folder name, one entry of it) for every deleted chat below this store."""
    from types import SimpleNamespace
    return [(e.path.parent.name, e.path)
            for e in _all(SimpleNamespace(storage_dir=Path(storage_dir)), strict=True)]


def _lock(manager, timeout: float = 30):
    from vaf.core.secure_store import machine_lock
    return machine_lock(_root(manager) / ".lock", timeout=timeout)


@contextlib.contextmanager
def moving(manager, wait: float = 2) -> Iterator[None]:
    """While a chat leaves the list or the archive. Inside the chat's own lock, never around it."""
    from vaf.core.session import ChatNotRemoved
    with _lock(manager, timeout=wait) as held:
        if not held:
            raise ChatNotRemoved("The deleted chats are in use. Try again in a moment.")
        yield


@contextlib.contextmanager
def _coming_back(manager, session_id: str) -> Iterator[None]:
    """While a chat goes back into the list: a turn that found no file there has stored its own
    first, and the chat then gets another id instead of being written over."""
    from vaf.core.session import ChatNotRemoved, _not_while_saving
    try:
        with _not_while_saving(session_id), moving(manager):
            yield
    except ChatNotRemoved as e:
        raise DeletedChatError(str(e)) from None


# ── what this process deleted ─────────────────────────────────────────────────
#
# A turn that is still writing must not store its chat again. The trash says it for a chat that is
# kept; this says it for one that is archived or gone for good, and gives the deletion's own time.

class _Deleted(NamedTuple):
    when: float                     # a turn asked for before it is not stored; 0.0 stops none
    entry_at: Optional[float]       # the time in its entry while it can come back
    unread: bool                    # kept, and nobody can read it


_deleted_here: Dict[str, _Deleted] = {}
_deleted_guard = threading.Lock()
_MOST_REMEMBERED = 2000


def note(session_id: str, entry_at: Optional[float] = None, *, unread: bool = False,
         from_list: bool = True) -> None:
    """This chat was deleted now; `entry_at` is the time in its entry when it can come back. A copy
    deleted from the archive is not `from_list`: another chat can have its id, and its turns are
    stored as ever. An agent that still has the chat in its head reads it anew."""
    from vaf.core.session import note_transcript_changed
    with _deleted_guard:
        before = _deleted_here.pop(session_id, None)
        when = time.time() if from_list else before.when if before else 0.0
        _deleted_here[session_id] = _Deleted(when, entry_at, unread)
        while len(_deleted_here) > _MOST_REMEMBERED:
            _deleted_here.pop(next(iter(_deleted_here)))
    if from_list:
        note_transcript_changed(session_id)


def _came_back(session_id: str) -> None:
    from vaf.core.session import note_transcript_changed
    with _deleted_guard:
        _deleted_here.pop(session_id, None)
    note_transcript_changed(session_id)


def recoverable_until(session_id: str) -> Optional[str]:
    """Until when the chat this process deleted last under this id can be brought back (ISO 8601,
    UTC), or None: it is gone for good, in the archive, or cannot be read (`kept_unreadable`)."""
    with _deleted_guard:
        here = _deleted_here.get(session_id)
    return _iso(here.entry_at + shown_days() * _DAY) if here and here.entry_at is not None else None


def kept_unreadable(session_id: str) -> bool:
    """Whether the chat this process deleted last under this id is kept although nobody can read
    it, so nobody can say when it comes back."""
    with _deleted_guard:
        here = _deleted_here.get(session_id)
    return bool(here and here.unread)


def deleted_after(manager, session_id: str, when: Any) -> bool:
    """Whether this chat was deleted after `when` (wall clock): what a turn asks before it stores.
    A chat that has the id by now is another one and does not get the old answer. A copy deleted
    from the archive does not count. A time that lies ahead says nothing, because the clock was set
    back: a message too many is stored rather than one lost. Never raises."""
    try:
        asked = float(when or 0)
        now = time.time()
        if asked <= 0:
            return False
        with _deleted_guard:
            here = _deleted_here.get(session_id)
        if here is not None and asked <= here.when <= now:
            return True
        for entry, path in _with_chats(e for e in _all(manager) if asked <= e.at):
            if _id_of(path) == session_id and not (entry.path / _FROM_ARCHIVE).exists():
                # The entry's time can be ahead of the clock (`_now_name`), its folder's is not.
                if asked <= min(entry.at, entry.path.stat().st_mtime) <= now:
                    return True
    except Exception as e:                                                # noqa: BLE001
        logger.warning("Whether a chat was deleted meanwhile cannot be said: %s", type(e).__name__)
    return False


# ── the clock ─────────────────────────────────────────────────────────────────

def _clock_path(manager) -> Path:
    return _root(manager) / ".clock.json"


def _read_clock(manager) -> Tuple[Optional[float], Optional[float], Optional[int]]:
    """(the last time a clean-up believed, the time it saw first after a jump, the days an
    administrator saved last)."""
    from vaf.core.secure_store import read_past_a_writer
    try:
        data = json.loads(read_past_a_writer(_clock_path(manager)))
        if data["format"] != CLOCK_FORMAT:
            return None, None, None
        seen, jumped, days = data["seen"], data.get("jumped"), data.get("days")
        return (float(seen), None if jumped is None else float(jumped),
                None if days is None else int(days))
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None, None, None


def _write_clock(manager, seen: Optional[float], jumped: Optional[float],
                 days: Optional[int] = None) -> None:
    from vaf.core.secure_store import atomic_write_bytes
    atomic_write_bytes(_clock_path(manager), json.dumps(
        {"format": CLOCK_FORMAT, "seen": seen or 0.0, "jumped": jumped,
         "days": _read_clock(manager)[2] if days is None else days}).encode("utf-8"))


def _note_days(manager, days: int) -> None:
    """Keep the time that counts now. The caller holds the lock of the trash."""
    seen, jumped, saved = _read_clock(manager)
    if days != saved:
        _write_clock(manager, seen, jumped, days)


def _clock_holds(manager, now: float, entries: List[_Entry]) -> bool:
    """Whether the clean-up may go by the clock. Not right after it jumped, by more than a week
    ahead or an hour back: with a wrong clock every chat is too old at once. A machine that was off
    for that long looks the same, so the clean-up then only waits: a day later, by the same
    clock, it goes on. Without an earlier time the newest deletion stands in for it."""
    seen, jumped, _days = _read_clock(manager)
    before = seen or max((e.at for e in entries if e.at <= now), default=now)
    if -_CLOCK_BACK <= now - before <= _LONGEST_STEP or (jumped is not None and now - jumped >= _DAY):
        _write_clock(manager, now, None)
        return True
    if jumped is None or now < jumped:
        jumped = now
    _write_clock(manager, seen, jumped)
    logger.warning("The clock is %d day(s) away from the last clean-up. Deleted chats are not removed "
                   "before it has run on for a day.", int((now - before) / _DAY))
    return False


def _now_name(manager, suffix: str = "") -> Tuple[str, float]:
    """A new entry's name and time. Never before the last clean-up: a clock that starts in the
    past would make the chat too old as soon as it is set right."""
    at = max(time.time(), _read_clock(manager)[0] or 0.0)
    stamp = datetime.fromtimestamp(at, timezone.utc).strftime(_TIME)
    return f"{stamp}Z-{secrets.token_hex(3)}{suffix}", at


def _iso(at: float) -> Optional[str]:
    try:
        return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return None


# ── deleting ──────────────────────────────────────────────────────────────────

def put_away(manager, paths: List[Path], owner: Optional[str], *, for_good: bool,
             from_archive: bool = False) -> _Entry:
    """Move a chat's file(s) into an entry of its owner's. `for_good`: into one that only waits to
    be finished (`finish`). The caller holds the lock (`moving`). Raises `ChatNotRemoved` when the
    disk refuses; the chat then is where it was."""
    from vaf.core.session import ChatNotRemoved, _make_private_dir
    folder = _folder(manager, owner)
    name, at = _now_name(manager, _GONE if for_good else "")
    target = folder / name
    moved: List[Path] = []
    try:
        for place in (_root(manager), folder):
            _make_private_dir(place)
        target.mkdir(mode=0o700)
        if from_archive:
            (target / _FROM_ARCHIVE).touch(0o600)
        # The plain file last: it is the one that counts, and until it moves the chat is in
        # the list.
        for src in reversed(paths):
            src.replace(target / src.name)
            moved.append(src)
    except OSError as e:
        for src in moved:
            try:
                (target / src.name).replace(src)
            except OSError as stuck:
                logger.warning("An older file of a chat that was not deleted stays in %s: %s",
                               target, _why(stuck))
        _drop_empty(target)
        raise ChatNotRemoved(f"The chat could not be deleted: {_why(e)}") from e
    for src in moved:
        _forget_values(target / src.name)
    return _Entry(target, at, for_good)


def _forget_values(path: Path) -> None:
    """Passwords forgotten in this chat do not stay in the copy either (`forget_secrets`). The
    file's time orders the list, and this is no news."""
    from vaf.core import forget_secrets
    from vaf.core.at_rest_migration import _keep_mtime
    env = forget_secrets.session_env(_id_of(path))
    if env:
        scrub(path, env, _keep_mtime)


def scrub(path: Path, env: Dict[str, str], keep_mtime) -> None:
    from vaf.core import forget_secrets
    try:
        before = path.stat()
        if path.suffix == ".gz":
            import gzip
            from vaf.core.secure_store import atomic_write_bytes, read_past_a_writer
            text = gzip.decompress(read_past_a_writer(path)).decode("utf-8")
            new = forget_secrets.scrub_text(text, env)
            if new != text:
                atomic_write_bytes(path, gzip.compress(new.encode("utf-8")))
        else:
            forget_secrets.scrub_file(path, env)
        keep_mtime(path, before)
    except (OSError, ValueError, EOFError) as e:
        logger.warning("A forgotten password could not be taken out of a deleted chat: %s", type(e).__name__)


def forget(session_id: Optional[str], env: Dict[str, str]) -> None:
    """Replace forgotten passwords in every deleted copy of this chat. Never raises."""
    from vaf.core.at_rest_migration import _keep_mtime
    from vaf.core.session import SessionManager
    try:
        for path in files(SessionManager()) if session_id else ():
            if _id_of(path) == session_id:
                scrub(path, env, _keep_mtime)
    except Exception as e:                                                # noqa: BLE001
        logger.warning("The deleted chats could not be searched for a forgotten password: %s",
                       type(e).__name__)


# ── the list ──────────────────────────────────────────────────────────────────

def _expired(entry: _Entry, now: float, days: Optional[int]) -> bool:
    return days is not None and now - entry.at > days * _DAY


def _record(manager, path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = manager._read_session_file(path)
        return data if isinstance(data, dict) else None
    except Exception:                                                     # noqa: BLE001
        return None


def _is_of(data: Dict[str, Any], folder: Path) -> bool:
    """Whether the record names the account the folder is called after."""
    from vaf.core.cost import _scope_key
    return _scope_key((data.get("metadata") or {}).get("user_scope_id")) == folder.name


def list_deleted(manager, user_scope_id: Optional[str]) -> List[Dict[str, Any]]:
    """This account's deleted chats, newest first, each file read once. One whose time is over is
    left out. One that cannot be read has `readable` False, its id as its name and no `until`: it
    cannot come back now, nobody can say when it goes, and its person can still remove it."""
    days, now = keep_days(manager), time.time()
    if days == 0:
        return []
    kept = (DEFAULT_DAYS if days is None else days) * _DAY
    folder = _folder(manager, str(user_scope_id or ""))
    rows: List[Dict[str, Any]] = []
    for entry, path in _with_chats(_entries(folder)):
        data = _record(manager, path)
        if data is not None and _expired(entry, now, days):
            continue
        if data is not None and not _is_of(data, folder):
            continue
        rows.append({
            "entry": entry.name, "id": _id_of(path),
            "name": str((data or {}).get("name") or _id_of(path)),
            "deleted_at": _iso(entry.at),
            "until": None if data is None else _iso(entry.at + kept),
            "message_count": len((data or {}).get("messages") or []), "readable": data is not None})
    return rows


def _own(manager, entry: Any, user_scope_id: Optional[str]) -> Optional[_Entry]:
    """The entry of this account's that has exactly this name, or None: an unknown name, somebody
    else's and one that is being removed are the same answer."""
    at = _time_of(entry)
    if at is None or entry.endswith(_GONE):
        return None
    path = _folder(manager, str(user_scope_id or "")) / entry
    return next((e for e in _entries(path.parent) if e.name == entry), None)


# ── bringing back ─────────────────────────────────────────────────────────────

def restore_deleted(manager, entry: str, user_scope_id: Optional[str]) -> Optional[str]:
    """Put one of this account's deleted chats back into the list, at its old place, and return
    its id; None when there is none of that name (any more). Raises `DeletedChatError` when it is
    there and cannot come back now."""
    days = keep_days(manager)
    found = _own(manager, entry, user_scope_id)
    path = _chat_file(found.path) if found else None
    if path is None or days == 0:
        return None
    with _coming_back(manager, _id_of(path)):
        if not path.exists():
            return None
        data = _record(manager, path)
        if data is None:
            raise DeletedChatError("This chat cannot be read now, so it stays among the deleted chats.")
        if _expired(found, time.time(), days) or not _is_of(data, path.parent.parent):
            return None
        session_id = _bring_back(manager, path, data, found.name)
        try:
            _remove_entry(found.path)
        except Exception as e:                                            # noqa: BLE001
            logger.warning("A chat is back in the list, and its copy among the deleted ones stays: %s",
                           _why(e))
    return session_id


def restore_archived(manager, session_id: str, user_scope_id: Optional[str]) -> Optional[str]:
    """Put one of this account's archived chats back into the list and return its id, or None
    when there is none. Raises `DeletedChatError` like `restore_deleted`."""
    from vaf.core.session import InvalidSessionId, existing_session_files
    folder = manager.archive_dir(user_scope_id)
    try:
        if not existing_session_files(folder, session_id, first=True):
            return None
    except InvalidSessionId:
        return None
    with _coming_back(manager, session_id):
        found = existing_session_files(folder, session_id, first=True)
        if not found:
            return None
        data = _record(manager, found[0])
        if data is None:
            raise DeletedChatError("This chat cannot be read now, so it stays in the archive.")
        if not _is_of(data, folder):
            return None
        was = found[0].stat()
        back = _bring_back(manager, found[0], data, f"archive/{session_id}/{was.st_mtime_ns}")
        # Under its own id the file itself went back, and one of that name here now is another
        # chat. Under a new id the archived file is the copy that was read, if it still is that one.
        if back != session_id and os.path.samestat(was, found[0].stat()):
            os.unlink(found[0])
    return back


def _bring_back(manager, path: Path, data: Dict[str, Any], came_from: str) -> str:
    """The chat in `path` in the list again, under its own id or, when a chat has that one, under a
    new one. Never over another chat. Repeated after a stop it finds what it did."""
    from vaf.core.session import existing_session_files
    session_id = _id_of(path)
    there = existing_session_files(manager.storage_dir, session_id)
    if any(_same_file(path, f) for f in there):         # a stop after the link, before the unlink
        os.unlink(path)
        _came_back(session_id)
        return session_id
    if not there and _place(path, manager.storage_dir / path.name):
        _came_back(session_id)
        _unlabel(session_id, data)
        return session_id
    return _under_a_new_id(manager, path, data, came_from)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _place(src: Path, target: Path) -> bool:
    """Give `src` the name `target`, False when something has it. In one step where the file system
    has hard links; where it has none the name is taken first, empty, and then filled."""
    try:
        os.link(src, target)
    except FileExistsError:
        return False
    except OSError:
        try:
            os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            return False
        try:
            os.replace(src, target)
        except OSError:
            os.unlink(target)
            raise
        return True
    os.unlink(src)
    return True


def _earlier_folders(meta: Dict[str, Any]) -> List[str]:
    """The folders a record names, each one plain name: a path in a record that was changed or
    came from elsewhere leads to somebody else's files."""
    from vaf.core.path_jail import PathEscape, safe_entry_name
    names = meta.get(EARLIER_FOLDERS)
    found = []
    for name in names if isinstance(names, list) else []:
        try:
            if isinstance(name, str) and safe_entry_name(name) == name:
                found.append(name)
        except PathEscape:
            continue
    return found


def give_way(manager, folder: Path, session_id: str) -> None:
    """Before a chat goes to the archive folder: an older one of its id there stays beside it, under
    a new id. Raises `ChatNotRemoved` when that one cannot be read, because it would be lost. The
    caller holds the lock (`moving`)."""
    from vaf.core.session import ChatNotRemoved, existing_session_files
    for path in existing_session_files(folder, session_id):
        data = _record(manager, path)
        if data is None:
            raise ChatNotRemoved("The archive holds an older chat of this id that cannot be read now.")
        _under_a_new_id(manager, path, data, f"archive/{path.name}/{path.stat().st_mtime_ns}", folder)
        path.unlink()


def _under_a_new_id(manager, path: Path, data: Dict[str, Any], came_from: str,
                    folder: Optional[Path] = None) -> str:
    """The chat once more under a new id, in the list or, with `folder`, in an archive. The id is
    made from where the chat came from, so a second try after a stop finds the first one's chat. It
    says by its form that the chat's attachments lie in an earlier chat's folder."""
    from vaf.core import data_files
    from vaf.core.at_rest_migration import _keep_mtime
    from vaf.core.channels import CHAT_CHANNELS
    from vaf.core.secure_store import atomic_write_bytes
    from vaf.core.session import SESSION_COLOURS, chat_folder_name, existing_session_files
    meta = dict(data.get("metadata") or {})
    folders = _earlier_folders(meta)
    own = chat_folder_name(_id_of(path), metadata=meta)
    for key in ("telegram_chat_id", "discord_channel_id", "whatsapp_chat_jid"):
        meta.pop(key, None)                 # the messenger writes into the chat that has the id
    if meta.get("source") in CHAT_CHANNELS:
        meta.pop("source")
    meta.update({EARLIER_FOLDERS: [*folders, *([own] if own and own not in folders else [])],
                 CAME_FROM: came_from})
    before = path.stat()
    for turn in range(100):
        digest = hashlib.sha256(f"{came_from}/{turn}".encode("utf-8", "surrogatepass")).hexdigest()
        new_id = (f"{SESSION_COLOURS[int(digest[:4], 16) % len(SESSION_COLOURS)]}"
                  f"{int(digest[4:12], 16) % 1_000_000:06d}-{digest[12:22]}")
        there = existing_session_files(folder or manager.storage_dir, new_id, first=True)
        if there:
            other = _record(manager, there[0])
            if other and (other.get("metadata") or {}).get(CAME_FROM) == came_from:
                if folder is None:
                    _came_back(new_id)
                return new_id
            continue
        payload = json.dumps({**data, "id": new_id, "metadata": meta}, indent=2,
                             ensure_ascii=False).encode("utf-8", errors="replace")
        part = path.parent / f".{new_id}.part"
        if path.suffix != ".gz" and not data_files.is_encrypted(data_files._head(path)):
            atomic_write_bytes(part, payload)
        else:
            data_files.write_bytes_atomic(part, payload)
        _keep_mtime(part, before)
        if _place(part, (folder or manager.storage_dir) / f"{new_id}.json"):
            if folder is None:
                _came_back(new_id)
            return new_id
        os.unlink(part)
    raise DeletedChatError("No free id was found for the chat.")


def _unlabel(session_id: str, data: Dict[str, Any]) -> None:
    """The folder got the chat's title when the chat was deleted (`_preserve_workspace_title`). With
    the chat back in the list its title says it again, and keeps saying it after a rename."""
    from vaf.core.path_jail import remove_below
    from vaf.core.session import (WORKSPACE_LABEL_FILE, folder_where_it_lies,
                                  get_session_workspace_dir, read_workspace_label)
    try:
        folder = get_session_workspace_dir(
            session_id, user_scope_id=(data.get("metadata") or {}).get("user_scope_id"))
        if folder is None or read_workspace_label(folder) != str(data.get("name") or "").strip():
            return
        real = folder_where_it_lies(folder)
        if real is not None:
            remove_below(real, WORKSPACE_LABEL_FILE, file=True)
    except Exception as e:                                                # noqa: BLE001
        logger.debug("A folder keeps its label: %s", type(e).__name__)


# ── for good ──────────────────────────────────────────────────────────────────

def _remove_entry(path: Path) -> None:
    from vaf.core.account_end import remove_whole
    remove_whole(path)


def _mark(entry: _Entry) -> Optional[_Entry]:
    """The entry as one that is being removed, in one step; None when it is not there any more."""
    target = entry.path.with_name(entry.name + _GONE)
    try:
        os.replace(entry.path, target)
    except FileNotFoundError:
        return None
    return _Entry(target, entry.at, True)


def delete_deleted(manager, entry: Optional[str], user_scope_id: Optional[str]) -> int:
    """Remove one (or, with None, every one) of this account's deleted chats for good; how many."""
    folder = _folder(manager, str(user_scope_id or ""))
    wanted = [e for e in _entries(folder) if not e.gone] if entry is None \
        else [e for e in (_own(manager, entry, user_scope_id),) if e]
    return _delete(manager, wanted, lambda data: data is None or _is_of(data, folder))


def _delete(manager, entries: List[_Entry], wanted) -> int:
    """Remove those of the entries for good whose record (None: unreadable) is `wanted`; how many.
    One the disk refuses stays and does not stop the others. Raises `DeletedChatError` when a
    clean-up does not end in time; nothing was removed then."""
    marked = []
    with _lock(manager, timeout=10) as held:
        if not held:
            raise DeletedChatError("The deleted chats are being cleaned up. Try again in a moment.")
        for entry, path in _with_chats(entries):
            try:
                if wanted(_record(manager, path)) and (gone := _mark(entry)) is not None:
                    marked.append(gone)
            except OSError as e:
                _skipped(e)
    finish(manager, marked)
    return len(marked)


def unreadable(manager) -> List[_Entry]:
    """The deleted chats that name nobody, because they cannot be read: on nobody's list."""
    return [entry for entry, path in _with_chats(_entries(_folder(manager, None)))
            if _record(manager, path) is None]


def delete_unreadable(manager) -> int:
    """Remove them for good; how many. For an administrator, who learns no more than the number.
    Raises `DeletedChatError` while VAF has no key to read them with: they can come back."""
    from vaf.core.at_rest_migration import _locked_by_key
    entries = unreadable(manager)
    if any(_locked_by_key(path) for _entry, path in _with_chats(entries)):
        raise DeletedChatError("VAF cannot reach its key now. These chats may be readable again with it.")
    return _delete(manager, entries, lambda data: data is None)


def finish(manager, entries: Optional[List[_Entry]] = None) -> None:
    """Complete the removal of these entries, or of every one that was begun. What belongs to the
    chat outside goes first and the chat last, so a stop in between is repeated. Never raises: what
    cannot be removed stays begun, offered to nobody, and the next clean-up tries again."""
    index = True
    begun = entries if entries is not None else [e for e in _all(manager) if e.gone]
    # The folder is read once for all the chats that go together.
    from vaf.core.context import archived_histories
    copies = functools.lru_cache(maxsize=None)(lambda: list(archived_histories()))
    if begun:
        with contextlib.suppress(Exception):
            copies()                    # many and long ones: before the lock, for which others wait
    for n, entry in enumerate(begun):
        if n:
            time.sleep(0.01)            # a person who deletes a chat now waits for the lock
        try:
            with _lock(manager) as held:
                if not held:
                    return
                path = _chat_file(entry.path)
                left, rows, again = (_clear_outside(manager, path, copies) if path is not None
                                     else ([], None, False))
            if rows is not None:
                if index:
                    index = _clear_index(*rows)
                if not index:
                    left.append("the index of its attachments (the database does not answer; it "
                                "expires by itself)")
            for what in left:
                logger.warning("A chat was deleted for good, but this stays: %s", what)
            if not again:
                _remove_entry(entry.path)
        except Exception as e:                                            # noqa: BLE001
            logger.warning("A deleted chat could not be removed and is tried again: %s", _why(e))


def _why(e: BaseException) -> str:
    from vaf.core.account_end import _why as why
    return why(e)


def _clear_copies(copies: List[Tuple[Path, Any, Any]], session_id: str, owner: str) -> None:
    """Those the context kept of this chat and this owner from before it was shortened, or of this
    chat alone when they name no owner."""
    from vaf.core.cost import _scope_key
    for path, chat, scope in copies:
        if chat == session_id and (not scope or _scope_key(scope) == _scope_key(owner)):
            path.unlink(missing_ok=True)


def _clear_outside(manager, path: Path, copies: Callable[[], List[Tuple[Path, Any, Any]]]
                   ) -> Tuple[List[str], Optional[Tuple[str, str]], bool]:
    """Remove what belongs to this chat alone outside its file. Returns what stays and why, (id,
    owner) when its attachment index is to go as well, and whether a step failed and is to be
    tried again, for which the entry has to stay."""
    from vaf.core.account_names import AccountFolderUndecided
    from vaf.core.session import _owner_in, chat_folder_name
    session_id, data = _id_of(path), _record(manager, path)
    if data is None:
        return ["everything outside its file, because the chat cannot be read"], None, False
    left: List[str] = []
    again = False
    owner, meta = _owner_in(data), data.get("metadata") or {}
    others = _Others(manager, path.parent)
    folders = [chat_folder_name(session_id, metadata=meta), *_earlier_folders(meta)]
    for folder in dict.fromkeys(f for f in folders if f):
        try:
            left += _clear_attachments(folder, session_id, owner, others)
        except AccountFolderUndecided:
            left.append("its attachments, because VAF cannot say now which folder is the account's")
        except Exception as e:                                            # noqa: BLE001
            left.append(f"its attachments, which are tried again ({_why(e)})")
            again = True
    if others.has(session_id):
        left.append("its working memory and the copies from before it was shortened, because another "
                    "chat has its id")
        return left, None, again
    for what, step in (("working memory", lambda: _clear_memory(session_id)),
                       ("copies from before it was shortened",
                        lambda: _clear_copies(copies(), session_id, owner))):
        try:
            step()
        except Exception as e:                                            # noqa: BLE001
            left.append(f"its {what}, which are tried again ({_why(e)})")
            again = True
    thinking = session_id.startswith("thinking_") or meta.get("source") == "thinking"
    return left, None if thinking else (session_id, owner), again


class _Others:
    """Every other stored chat, in the list, archived or deleted, by its file name; only those that
    can matter are opened."""

    def __init__(self, manager, but: Path):
        self.manager, self.whole, self.paths = manager, True, []
        store = manager.storage_dir
        for folder in (store, store / "archive", _root(manager)):
            self._look(folder, but, 0 if folder == store else 3)

    def _look(self, folder: Path, but: Path, deeper: int) -> None:
        try:
            with os.scandir(folder) as found:
                for entry in found:
                    if entry.is_dir(follow_symlinks=False):
                        if deeper and Path(entry.path) != but:
                            self._look(Path(entry.path), but, deeper - 1)
                    elif _is_chat_name(entry.name):
                        self.paths.append(Path(entry.path))
        except FileNotFoundError:
            pass
        except OSError:
            self.whole = False

    def has(self, session_id: str) -> bool:
        return not self.whole or any(_id_of(p).casefold() == session_id.casefold() for p in self.paths)

    def use(self, folder: str, session_id: str, place: Path) -> bool:
        """Whether one of them has the chat folder `place`, or may have it: what cannot be read
        counts."""
        from vaf.core.session import _owner_in, chat_folder_name
        if self.has(session_id):
            return True
        for path in self.paths:
            other = _id_of(path)
            # Every kind of folder name begins with the id's first plain signs; only those are read.
            start = re.sub(r"[^a-zA-Z0-9_-]", "", other)[:_NAME_BEGINS]
            if not folder.casefold().startswith(start.casefold()) and not _CAME_BACK.fullmatch(other):
                continue
            data = _record(self.manager, path)
            if data is None:
                return True
            meta = data.get("metadata") or {}
            theirs = {chat_folder_name(other, metadata=meta), *_earlier_folders(meta)}
            if folder.casefold() not in {t.casefold() for t in theirs}:
                continue
            try:
                if place in _places(folder, other, _owner_in(data)):
                    return True
            except Exception:                                             # noqa: BLE001
                return True
        return False


def _places(folder: str, session_id: str, owner: str) -> List[Path]:
    """Where a chat of this owner has this folder: below the account's own, and for the machine
    owner the flat one from before the accounts' folders. Raises `AccountFolderUndecided`."""
    from vaf.core.account_names import ACCOUNT_FOLDER, account_key
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core.data_stores import projects_dir
    from vaf.core.session import former_account_folder
    projects = projects_dir()
    found = [projects / (former_account_folder(owner, folder) or account_key(owner, claim=False))
             / folder]
    if owner == get_local_admin_scope_id() and folder == session_id and not ACCOUNT_FOLDER.fullmatch(folder):
        found.append(projects / folder)
    return found


def _clear_attachments(folder: str, session_id: str, owner: str, others: _Others) -> List[str]:
    """Remove the attachments in the chat's folder, and the folder when nothing else is in it."""
    from vaf.core.account_names import folder_shared_before
    from vaf.core.data_stores import projects_dir
    from vaf.core.path_jail import remove_below
    from vaf.core.session import _workspace_has_real_content, folder_where_it_lies
    left: List[str] = []
    for place in _places(folder, session_id, owner):
        if not os.path.lexists(place / "attachments"):
            continue
        if others.use(folder, session_id, place):
            left.append("its attachments, because another chat uses the folder, or may use it")
            continue
        real = folder_where_it_lies(place)
        if real is None:
            left.append("its attachments, because the folder is a link")
            continue
        remove_below(real, "attachments", keep_going=True)
        if not _workspace_has_real_content(real):
            remove_below(real.parent, real.name, keep_going=True)
    shared = folder_shared_before(owner)
    if shared and os.path.lexists(projects_dir() / shared / folder / "attachments"):
        left.append(f"attachments in VAF_Projects/{shared}, which several accounts have used")
    return left


def _clear_memory(session_id: str) -> None:
    from vaf.core.main_persistence import SESSIONS_DIR, MainPersistenceManager, store_dir
    from vaf.memory.rag import forget_compaction_state
    _remove_entry(store_dir() / SESSIONS_DIR / MainPersistenceManager._safe_session_dir(session_id))
    forget_compaction_state([session_id])


def _clear_index(session_id: str, owner: str) -> bool:
    """Whether the database answered. Without the memory there is none to ask."""
    from vaf.core.config import Config
    if not Config.get("memory_enabled", True) or not Config.get("attachment_rag_enabled", False):
        return True
    try:
        from vaf.memory.attachment_rag import clear_session_attachments_or_raise
        clear_session_attachments_or_raise(session_id, owner)
        return True
    except Exception as e:                                                # noqa: BLE001
        logger.warning("The index of a deleted chat's attachments was not cleared: %s", _why(e))
        return False


# ── the clean-up ──────────────────────────────────────────────────────────────

def _over(entry: _Entry, now: float, days: int) -> bool:
    return not entry.gone and (days == 0 or _expired(entry, now, days))


def count_over(manager, days: int) -> int:
    """How many deleted chats of the whole installation would go if they were kept for `days`. One
    that cannot be read goes with 0 alone."""
    now = time.time()
    return sum(1 for _e, path in _with_chats(e for e in _all(manager) if _over(e, now, days))
               if not days or _record(manager, path) is not None)


def purge(manager, now: Optional[float] = None) -> int:
    """Remove what is too old, of every account, and finish what was begun. How many were too old.
    The module's text says when it removes nothing. Every run can be repeated."""
    now = time.time() if now is None else now
    entries = _all(manager)
    marked = unread = 0
    goes = False
    with _lock(manager) as held:
        if not held:
            return 0
        days = keep_days(manager)
        if days is not None:
            if days != _days_in_settings():
                logger.warning("Deleted chats are kept for %d days, longer than the settings file says: "
                               "no administrator saved the shorter time.", days)
            _note_days(manager, days)
            goes = days == 0 or _clock_holds(manager, now, entries)
    for entry in entries if goes else ():
        try:
            with _lock(manager) as held:
                if not held:
                    return marked
                # Asked again for every chat: a longer time saved meanwhile counts at once.
                days = keep_days(manager)
                if days is None:
                    break
                found = _purge_one(manager, entry, now, days)
        except OSError as e:
            _skipped(e)
            continue
        marked += found is True
        unread += found is None
    if days is None and entries:
        logger.warning("No deleted chat is removed now: %s cannot be read from the settings", SETTING)
    if unread:
        logger.warning("%d deleted chat(s) are too old and cannot be read. They are kept until "
                       "they can, or are removed by hand.", unread)
    finish(manager)
    return marked


def _purge_one(manager, entry: _Entry, now: float, days: int) -> Optional[bool]:
    """Whether this entry is too old and was marked to go, or None: too old, and unreadable."""
    path = None if entry.gone else _chat_file(entry.path)
    if path is None:
        if not entry.gone and now - entry.at > _CLOCK_BACK:
            _drop_empty(entry.path)
        return False
    if days and entry.at > now + _DAY:              # deleted while the clock was ahead
        _move_to(entry, entry.path.parent, now)
        return False
    if entry.path.parent.name == UNREADABLE and days:
        entry = _to_its_owner(manager, entry, path) or entry
        path = _chat_file(entry.path)
    if path is None or not _over(entry, now, days):
        return False
    if days and _record(manager, path) is None:
        return None
    return _mark(entry) is not None


def _drop_empty(path: Path) -> None:
    """An entry a stop left without a chat. One with anything but VAF's own unfinished file stays."""
    try:
        names = os.listdir(path)
        if all(n.startswith(".") for n in names):
            _remove_entry(path)
    except Exception as e:                                                # noqa: BLE001
        logger.debug("An empty entry stays: %s", type(e).__name__)


def _move_to(entry: _Entry, folder: Path, at: float) -> Optional[_Entry]:
    from vaf.core.session import _make_private_dir
    stamp = datetime.fromtimestamp(at, timezone.utc).strftime(_TIME)
    target = folder / f"{stamp}Z-{secrets.token_hex(3)}"
    try:
        _make_private_dir(folder)
        os.replace(entry.path, target)
    except OSError as e:
        logger.warning("A deleted chat stays where it is: %s", _why(e))
        return None
    return _Entry(target, at, False)


def _to_its_owner(manager, entry: _Entry, path: Path) -> Optional[_Entry]:
    """An entry filed elsewhere, in the folder of the owner its record names now. With its time."""
    from vaf.core.session import _owner_in
    data = _record(manager, path)
    folder = None if data is None else _folder(manager, _owner_in(data))
    if folder is None or folder == entry.path.parent or entry.gone:
        return None
    return _move_to(entry, folder, entry.at)


def claim(manager, claim_file) -> int:
    """The machine owner's deleted chats from before the first account, with the claim of the
    chats (`SessionManager.claim_unscoped`): `claim_file(path)` gives one its present owner. Every
    entry ends up with the owner its record names. How many got their owner."""
    claimed = 0
    for entry, path in _with_chats(_all(manager)):
        claimed += bool(claim_file(path))
        _to_its_owner(manager, entry, path)
    return claimed


def setting_changed(*_change: Any) -> None:
    """An administrator saved the days, the same number again included: a shorter time takes effect
    at once. The removal goes on in the background, so the save is answered. The thread is no daemon:
    a command in a terminal ends when it is done."""
    from vaf.core.session import SessionManager
    if _days_in_settings() is not None:
        manager = SessionManager()
        threading.Thread(target=_purge_quietly, args=(_saved_days_count(manager, 2),),
                         name="deleted-chats-purge", daemon=False).start()


def _saved_days_count(manager, wait: float) -> bool:
    """Note what the settings say now as an administrator's word; False without the lock. Read
    under it, so of two saves the later one counts, whichever gets here first."""
    with _lock(manager, timeout=wait) as held:
        days = _days_in_settings()
        if held and days is not None:
            _note_days(manager, days)
        return held


def purge_at_start() -> None:
    """For a terminal: without the service nothing else runs the clean-up."""
    threading.Thread(target=_purge_quietly, name="deleted-chats-purge", daemon=True).start()


def _purge_quietly(noted: bool = True) -> None:
    from vaf.core.session import SessionManager
    try:
        manager = SessionManager()
        for _try in range(10):
            if noted or (noted := _saved_days_count(manager, 30)):
                break
        purge(manager)
    except Exception as e:                                                # noqa: BLE001
        logger.warning("The deleted chats were not cleaned up: %s", _why(e))
