# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Deleting for good what a deleted account stored.

`vaf/core/account_end.py` ends an account and decides whether its data is kept; this module
removes that data, from every store `vaf/core/data_stores.py` says an account has entries in.
`REMOVERS` names the store kinds and the stores it covers, and tests/test_account_data.py fills
every one of them and looks afterwards, so a new store without a remover is noticed.

What is removed belongs to this account and to nobody else:
- An entry is this account's when its whole name is the account's scope (with one of the endings
  the stores use), or when it says so inside. Never by a prefix.
- The project folder is named after eight digits of the scope. It stays while another account,
  standing or kept, has the same eight.
- A room goes when nobody else who stands or is kept is in it. One that others are in stays, with
  its shared folder and with what this account wrote there.
- A messenger chat's id can be another account's by now. What is stored under the id alone (the
  working memory, a queued result) stays while a chat of somebody else has it.

Whatever cannot be removed, read or attributed stays, is named, and is tried again. Every step can
run twice.

NAMED BOUNDARIES:
- Logs and other short-lived files (`Store.account == "ages"`) are not searched; they are rotated.
- A copy of a long chat from before it was shortened (``context_archive``) names its chat since
  this module exists. An older one names nobody and goes with the others after
  `context_archive_max_age_days`. The working memory of a run without a chat is found by its
  start folder, which nothing records; it holds that run's plan and notes.
- An account that ended without a record (an earlier version's deletion) is known by its name
  alone. What lay under the name is removed; what is stored under its scope cannot be told from
  other old data and stays.
- Backups are not changed.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Set, Tuple

from vaf.core.path_jail import PathEscape, describe_error, portable_name_key, safe_entry_name

logger = logging.getLogger("vaf.core.account_data")

# Scopes that are words of the stores, not an account's.
_WORDS = frozenset({"default", "_default", "local", "ended", "admin"})

# The endings the stores with one entry per scope give it, and what a write leaves beside it.
_ENDINGS = ("", ".json", ".txt", ".last", ".json.lock", ".json.tmp", ".json.bak")


class _Work:
    """One removal: whose data, who else there is, and what is left so far."""

    def __init__(self, entry: Dict[str, Any], standing: Iterable[Any],
                 others: Iterable[Dict[str, Any]]):
        from vaf.core.config import former_owner_scopes
        self.entry, self.scope, self.name = entry, entry["scope"], entry["name"]
        self.standing = list(standing)
        self.others = list(others)
        self.mine = spellings(self.scope)
        scopes = [s.scope for s in self.standing] + [e.get("scope") or "" for e in self.others]
        scopes += former_owner_scopes()
        self.foreign: Set[str] = set().union(*(spellings(s) for s in scopes)) if scopes else set()
        self.left: List[Dict[str, Any]] = []

    def is_mine(self, value: Any) -> bool:
        return str(value or "").strip().casefold() in self.mine

    def stays(self, what: str, why: str) -> None:
        self.left.append({"what": what, "why": why})

    def attempt(self, what: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception as e:                                            # noqa: BLE001
            why = describe_error(e) or type(e).__name__
            logger.warning("%s of a deleted account could not be removed: %s", what, why)
            self.stays(what, why)

    def remove(self, what: str, path: Path) -> None:
        from vaf.core.verified_download import remove_tree_or_link
        self.attempt(what, lambda: remove_tree_or_link(os.fspath(path)))


def spellings(scope: Any) -> Set[str]:
    """The ways a store writes one scope: as given, and a UUID in its canonical form."""
    text = str(scope or "").strip().casefold()
    found = {text} if text else set()
    try:
        found.add(str(uuid.UUID(text)))
    except ValueError:
        pass
    return found


def _names(folder: Path) -> List[str]:
    try:
        return sorted(os.listdir(folder))
    except (FileNotFoundError, NotADirectoryError):
        return []


# ── stores with one entry per scope ───────────────────────────────────────────

def _scope_entries(work: _Work) -> None:
    from vaf.core.data_stores import STORES, roots
    named = roots()
    taken = work.foreign
    for store in STORES:
        if store.account != "scope" or store.root == "projects":
            continue
        folder = named[store.root] / store.pattern

        def found() -> List[str]:
            return [n for n in _names(folder) if n.casefold() not in taken and any(
                n.casefold() == mine + end for mine in work.mine for end in _ENDINGS)]
        for name in found():
            work.remove(store.pattern, folder / name)


def project_digits(scope: Any) -> str:
    """The name of an account's folder below ``VAF_Projects``."""
    from vaf.core.session import get_user_projects_root
    folder = get_user_projects_root(str(scope or ""))
    return "" if folder is None else folder.name


def _projects(work: _Work, staying_rooms: Set[str]) -> None:
    from vaf.core.data_stores import projects_dir
    name = project_digits(work.scope)
    if not name or safe_entry_name(name) != name:
        return work.stays("the project folder", "its folder cannot be told from another account's")
    folder = projects_dir() / name
    if not os.path.lexists(folder):
        return None
    if any(project_digits(s) == name for s in work.foreign):
        return work.stays("the project folder", "another account uses a folder of the same name")
    from vaf.core.account_end import _is_link
    if not staying_rooms or _is_link(folder):
        return work.remove("the project folder", folder)
    for entry in _names(folder):
        if entry not in staying_rooms:
            work.remove("the project folder", folder / entry)


# ── what was set aside under the name ─────────────────────────────────────────

def _named_folders(work: _Work) -> None:
    from vaf.core.account_end import _ASIDE, _Folders, _user_roots
    places = {label: root for label, (root, _file) in zip(("app", "data"), _user_roots())}
    folders = _Folders(work.standing)
    for recorded in list(work.entry.get("folders") or []):
        label, _, name = recorded.partition("/users/")
        path = places[label] / name if label in places else None
        if path is None or not _ASIDE.search(name) or safe_entry_name(name) != name:
            work.stays(f"the folder users/{name}", "it is not the name of a folder set aside")
        elif os.path.lexists(path):
            if folders.owner_of(path) is not None:
                work.stays(f"the folder users/{name}", "another account uses this folder")
            else:
                work.remove(f"the folder users/{name}", path)


# ── chats ─────────────────────────────────────────────────────────────────────

def _chat_files(work: _Work) -> Tuple[List[Tuple[str, Path]], Set[str]]:
    """(id, file) of every chat that is this account's, in use or archived, and the ids that
    are somebody else's as well."""
    from vaf.core.session import (InvalidSessionId, SessionManager, default_sessions_dir,
                                  existing_session_files)
    base = default_sessions_dir()
    manager = SessionManager(str(base))
    archive = base / "archive"
    mine: List[Tuple[str, Path]] = []
    others: Set[str] = set()
    unreadable = 0
    last_of_its_name = work.scope or not any(
        not e.get("scope") and portable_name_key(e.get("name") or "")
        == portable_name_key(work.name) for e in work.others)

    def chats(folder: Path) -> List[Path]:
        found: List[Path] = []
        for sid in sorted({n.split(".json")[0] for n in _names(folder) if ".json" in n}):
            try:
                found += existing_session_files(folder, sid)
            except InvalidSessionId:            # a name no chat can have
                continue
        return found

    def look(path: Path, own_place: bool, by_name: bool) -> None:
        nonlocal unreadable
        sid = path.name.split(".json")[0]
        try:
            meta = manager._read_session_file(path).get("metadata") or {}
            owner = str(meta.get("user_scope_id") or "").strip().casefold()
            username = str(meta.get("username") or "")
        except FileNotFoundError:
            return
        except Exception:                                                 # noqa: BLE001
            if own_place:                       # its own folder: nobody else's chat is put there
                mine.append((sid, path))
            else:
                unreadable += 1
            return
        if by_name:
            if owner not in work.foreign and portable_name_key(username) \
                    == portable_name_key(work.name):
                mine.append((sid, path))
        elif (owner in work.mine) if owner else own_place:
            mine.append((sid, path))
        else:
            others.add(sid)

    if work.scope:
        for path in chats(base):
            look(path, own_place=False, by_name=False)
        for name in _names(archive):
            if name.casefold() in work.mine and name.casefold() not in work.foreign:
                for folder in [archive / name] + [
                        archive / name / inner for inner in _names(archive / name)
                        if (archive / name / inner).is_dir()]:
                    for path in chats(folder):
                        look(path, own_place=True, by_name=False)
    elif last_of_its_name:
        # Its chats were put with nobody's, or under the owner they name, whom nobody knows now.
        for name in _names(archive):
            if name.casefold() in work.foreign or name in ("default", "_default"):
                continue
            for folder in [archive / name] + [archive / name / inner
                                              for inner in _names(archive / name)
                                              if (archive / name / inner).is_dir()]:
                for path in chats(folder):
                    look(path, own_place=False, by_name=True)
        others = {p.name.split(".json")[0] for p in chats(base)}
        unreadable = 0                          # none of them is known to be this account's
    if unreadable:
        work.stays("the chats", f"{unreadable} chat file(s) in {base.name} cannot be read, so it "
                                "is not known whose they are")
    return mine, others


def _chats(work: _Work, rooms: Set[str]) -> None:
    from vaf.core.main_persistence import SESSIONS_DIR, MainPersistenceManager, store_dir
    from vaf.core.session import CHAT_REWRITE_LOCK, default_sessions_dir, note_transcript_changed
    files, others = _chat_files(work)
    ids = {sid for sid, _path in files} - others
    memories = store_dir() / SESSIONS_DIR
    # First what is found by the chat's id: once the chat is gone nobody knows the id.
    for sid in sorted(ids):
        work.remove("the working memory of a chat",
                    memories / MainPersistenceManager._safe_session_dir(sid))
    for name in work.entry.get("memories") or []:
        if safe_entry_name(name) == name and ".ended-" in name:
            work.remove("the working memory of a chat", memories / name)
    if ids:
        from vaf.memory.rag import forget_compaction_state
        work.attempt("the summary state of the chats", lambda: forget_compaction_state(sorted(ids)))
    work.attempt("the copies of long chats", lambda: _context_archives(ids))
    if ids or work.scope:
        from vaf.core.subagent_ipc import get_ipc
        work.attempt("the queued work", lambda: get_ipc().forget_account(
            work.is_mine, ids, rooms))
    for sid, path in files:
        with CHAT_REWRITE_LOCK:                 # a rewrite at the start would put the file back
            work.remove("a chat", path)
        note_transcript_changed(sid)
    archive = default_sessions_dir() / "archive"
    for name in _names(archive) if work.scope else []:
        if name.casefold() in work.mine and name.casefold() not in work.foreign:
            _drop_empty(archive / name)


def _drop_empty(folder: Path) -> None:
    for name in _names(folder):
        try:
            os.rmdir(folder / name)
        except OSError:
            pass
    try:
        os.rmdir(folder)
    except OSError:
        pass


def _context_archives(ids: Set[str]) -> None:
    from vaf.core import data_files
    from vaf.core.platform import Platform
    folder = Platform.vaf_dir() / "context_archive"
    for name in _names(folder) if ids else []:
        try:
            chat = json.loads(data_files.read_bytes(folder / name).decode("utf-8")).get("chat")
        except Exception:                                                 # noqa: BLE001
            continue                            # whose it is cannot be told; it ages out
        if chat in ids:
            os.unlink(folder / name)


# ── rooms ─────────────────────────────────────────────────────────────────────

def _rooms(work: _Work) -> Tuple[Set[str], Set[str]]:
    """Remove the rooms nobody else is in. (removed, staying) ids; staying are those whose
    shared folder lies in this account's project folder."""
    from vaf.core.a2a.room import (PARTICIPANT_LANES, Room, conversation_key, derive_peer_id,
                                   owner_tenant, participant_key)
    from vaf.core.a2a.store import RoomStore, list_rooms
    from vaf.core.main_persistence import CONVERSATIONS_DIR, MainPersistenceManager, store_dir
    from vaf.core.platform import Platform
    removed: Set[str] = set()
    staying: Set[str] = set()
    unreadable = 0
    for room_id in list_rooms():
        try:
            manifest = RoomStore(room_id).manifest()
        except Exception:                                                 # noqa: BLE001
            manifest = None
        if not manifest:
            unreadable += 1
            staying.add(room_id)                # its shared folder may be anybody's
            continue
        host = owner_tenant(manifest.get("owner_scope"))
        people = [host] + [owner_tenant(t) for t in manifest.get("tenants") or [] if t]
        if not any(work.is_mine(p) for p in people):
            continue
        # A room without a host is the machine owner's.
        if not host or any(spellings(p) & work.foreign for p in people if not work.is_mine(p)):
            staying.add(room_id)
            continue

        def remove() -> None:
            room = Room.open(room_id)
            member = next(filter(None, (room.identity_for(participant_key(lane, host), scope_id=host)
                                        for lane in PARTICIPANT_LANES)), None)
            if member is not None:
                room.delete(member)
            else:
                room.destroy_with_files()
            if room.files_left:
                raise OSError("its shared folder could not be removed")
        before = len(work.left)
        work.attempt("a room", remove)
        if len(work.left) == before:
            removed.add(room_id)
            work.remove("a room", Platform.vaf_dir() / "a2a" / "session" / room_id)
        else:
            staying.add(room_id)
    if unreadable:
        work.stays("the rooms", f"{unreadable} room(s) cannot be read, so it is not known whose "
                                "they are")
    # What its agent kept for itself in any room, also one that stays or is gone.
    folder = store_dir() / CONVERSATIONS_DIR
    for name in _names(folder):
        room_id, sep, _peer = name.rpartition(".p-")
        if sep and any(name == MainPersistenceManager._safe_session_dir(
                conversation_key(room_id, derive_peer_id(participant_key(lane, who), room_id)))
                for lane in PARTICIPANT_LANES for who in {work.scope, *work.mine}):
            work.remove("the notes of its agent in a room", folder / name)
    return removed, staying


# ── one store for all accounts ────────────────────────────────────────────────

def _drop_keys(path: Path, work: _Work) -> None:
    """Take the account's entry out of a file that holds one entry per scope."""
    from vaf.core.secure_store import atomic_write_bytes, read_past_a_writer
    try:
        raw = read_past_a_writer(path)
    except FileNotFoundError:
        return
    data = json.loads(raw) if raw.strip() else {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} does not hold one entry per account")
    kept = {k: v for k, v in data.items() if not work.is_mine(k)}
    if len(kept) != len(data):
        atomic_write_bytes(path, json.dumps(kept, indent=2, ensure_ascii=False).encode("utf-8"),
                           keep_mode=True)


def _rows(work: _Work) -> None:
    from vaf.core import thinking_notes
    from vaf.core.platform import Platform
    from vaf.memory import tag_links
    data = Platform.data_dir()
    for name in _names(data):
        if name == "last_interaction.json" or (
                name.startswith("thinking_") and name.endswith(".json")):
            work.attempt(name, lambda n=name: _drop_keys(data / n, work))
    work.attempt("the notes of the background runs",
                 lambda: thinking_notes.forget_account(work.scope))
    work.attempt("the tag links", lambda: tag_links.forget_account(work.scope))


def _environments(work: _Work) -> None:
    from vaf.core import environments
    ids = environments.get_environment_manager().delete_everything_of(work.scope)
    if ids:
        work.stays("the sandbox environments",
                   "Docker did not remove " + ", ".join(ids))


def _browser(work: _Work) -> None:
    from vaf.core.browser_pool import remove_profile
    why = remove_profile(work.scope)
    if why:
        work.stays("the browser profile", why)


def _memories(work: _Work) -> None:
    """The long-term memory in the database. Rows without a scope are nobody's and stay."""
    import asyncio
    from vaf.core.config import Config
    from vaf.memory.rag import delete_account_memories
    try:
        asyncio.run(delete_account_memories(work.scope))
    except (ConnectionError, OSError, TimeoutError):
        # Switched off and out of reach is an application without this database.
        if Config.get("memory_enabled", True):
            raise


# The rows of the store list with one file for everybody, and the kinds that are covered as a
# kind. A row of the kind "rows" that is missing here is noticed by tests/test_account_data.py.
REMOVERS: Dict[str, Tuple[str, ...]] = {
    "account_end": ("config.json", "messaging_endpoints.json", "custom_tools", "skills"),
    "rows": ("tag_links.json", "thinking_notes.db", "thinking_notes.db*", "thinking_*.json",
             "last_interaction.json"),
    "rooms": ("a2a",), "environments": ("environments",)}


def remove_account_data(entry: Dict[str, Any], standing: Iterable[Any],
                        others: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Remove for good what the ended account of `entry` stored. ``standing`` are the accounts
    that stand (`account_end._standing`), ``others`` the other recorded ends. Returns what is
    left, as ``{"what", "why"}`` rows. Blocks for as long as the files take."""
    work = _Work(entry, standing, others)
    work.attempt("the account's folders", lambda: _named_folders(work))
    if not work.scope:
        work.attempt("the chats", lambda: _chats(work, set()))
        return work.left
    try:
        one_name = safe_entry_name(work.scope) == work.scope
    except PathEscape:
        one_name = False
    if not one_name or work.mine & (work.foreign | _WORDS):
        work.stays("the data of the account", "it cannot be told from another account's")
        return work.left
    rooms: Tuple[Set[str], Set[str]] = (set(), set())

    def the_rooms() -> None:
        nonlocal rooms
        rooms = _rooms(work)
    before = len(work.left)
    work.attempt("the rooms", the_rooms)
    rooms_known = len(work.left) == before or any(rooms)
    work.attempt("the chats", lambda: _chats(work, rooms[0]))
    work.attempt("the sandbox environments", lambda: _environments(work))
    work.attempt("the browser profile", lambda: _browser(work))
    work.attempt("the memories", lambda: _memories(work))
    _rows(work)
    work.attempt("the account's files", lambda: _scope_entries(work))
    if rooms_known:
        work.attempt("the project folder", lambda: _projects(work, rooms[1]))
    else:
        work.stays("the project folder", "the rooms cannot be listed, and it may hold the files "
                                         "of one that others are in")
    return work.left
