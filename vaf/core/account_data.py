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
- A room goes when nobody else is in it: no other account that stands or is kept, and no guest
  without an account here. One that others are in stays, with its shared folder and with what
  this account wrote there.
- A folder that the file system shares between two names ("Alice" and "alice") is set aside for
  both and goes with the last of them.
- A messenger chat's id can be another account's by now. What is stored under the id alone (the
  working memory, a queued result) stays while a chat of somebody else has it.

"Deleted" is only said when everything is proven gone. Whatever cannot be removed, asked, read or
attributed stays, is named, and is tried again; the ids of the chats and rooms that went are kept
in the record until then, because what is stored under them is found by nothing else. Every step
can run twice.

NAMED BOUNDARIES:
- Logs and other short-lived files (`Store.account == "ages"`) are not searched; they are rotated.
- A copy of a long chat from before it was shortened (``context_archive``) that names neither an
  account nor a chat, or cannot be read, may be this account's. It is named until
  `context_archive_max_age_days` have taken it. One that names only a chat is not found when that
  chat was deleted before the account; the same number of days takes it. The working memory of a
  run without a chat is found by its start folder, which nothing records; it holds that run's plan
  and notes.
- An account that ended without a record (an earlier version's deletion) is known by its name
  alone. What lay under the name is removed; what is stored under its scope cannot be told from
  other old data and stays.
- Backups are not changed.
"""
from __future__ import annotations

import json
import logging
import os
import re
import stat
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Set, Tuple

from vaf.core.account_end import _why, is_there, remove_whole
from vaf.core.path_jail import PathEscape, portable_name_key, safe_entry_name

logger = logging.getLogger("vaf.core.account_data")

# Scopes that are words of the stores, not an account's.
_WORDS = frozenset({"default", "_default", "local", "ended", "admin"})

# What VAF's writers call a file they have not renamed into place yet, in a folder for all accounts:
# `secure_store.atomic_write_bytes`, `Config._write_config_file`, `<name>.json.tmp`, a chat's
# `.<id>.tmp`, and the mkstemp names of the lists of shared tools and skills.
_UNFINISHED = re.compile(r"\.tmp-.*\.part|.*\.json\.tmp|\..*\.tmp|tmp[a-z0-9_]{8}\.tmp(\.py)?")
# A write takes moments; one of this age was cut off. As for the files kept with a waiting send
# (`channel_message_store._HELD_FILE_GRACE_S`), and below the server's last pause between its tries.
_CUT_OFF_AFTER_S = 300.0
# How long a removal waits for a write that is running to finish.
_RUNNING_WRITE_S = 2.0

# The endings the stores with one entry per scope give it, and what a write leaves beside it.
_ENDINGS = ("", ".json", ".txt", ".last", ".json.lock", ".json.tmp", ".json.bak")


class _Work:
    """One removal: whose data, who else there is, and what is left so far."""

    def __init__(self, entry: Dict[str, Any], standing: Iterable[Any],
                 others: Iterable[Dict[str, Any]], accounts: Any = None):
        self.entry, self.scope, self.name = entry, entry["scope"], entry["name"]
        self.others, self.accounts = list(others), accounts
        self.mine = spellings(self.scope)
        self.left: List[Dict[str, Any]] = []
        self.know(standing)

    def know(self, standing: Iterable[Any]) -> None:
        from vaf.core.config import former_owner_scopes
        self.standing = list(standing)
        scopes = [s.scope for s in self.standing] + [e.get("scope") or "" for e in self.others]
        scopes += former_owner_scopes()
        self.foreign: Set[str] = set().union(*(spellings(s) for s in scopes)) if scopes else set()

    def remember(self, kind: str, ids: Set[str]) -> Set[str]:
        """The ids (``chats`` or ``rooms``) of this and every earlier try, written into the record
        before the first of them goes."""
        from vaf.core.account_end import _load, _put, names_held
        known = self.entry.setdefault("ids", {})
        everything = {*known.get(kind, ()), *ids}
        if everything != set(known.get(kind, ())):
            known[kind] = sorted(everything)
            with names_held():
                # Into what is stored: another account's end can have written to it meanwhile.
                stored = next((e for e in _load() if e["id"] == self.entry["id"]), None)
                if stored is not None:
                    _put({**stored, "ids": known})
        return everything

    def is_mine(self, value: Any) -> bool:
        return str(value or "").strip().casefold() in self.mine

    def stays(self, what: str, why: str, shared: bool = False) -> None:
        """``shared``: it is somebody else's as well, so no other try changes it."""
        self.left.append({"what": what, "why": why, **({"shared": True} if shared else {})})

    def attempt(self, what: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception as e:                                            # noqa: BLE001
            why = _why(e)
            logger.warning("%s of a deleted account could not be removed: %s", what, why)
            self.stays(what, why)

    def remove(self, what: str, path: Path) -> None:
        self.attempt(what, lambda: remove_whole(path))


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

        def clear() -> None:
            for name in _names(folder):
                if name.casefold() not in taken and any(
                        name.casefold() == mine + end for mine in work.mine for end in _ENDINGS) \
                        or name.casefold().startswith(tuple(f"{m}.json.damaged-" for m in work.mine)):
                    work.remove(store.pattern, folder / name)
        work.attempt(store.pattern, clear)


def project_digits(scope: Any) -> str:
    """The name of an account's folder below ``VAF_Projects``, "" without an id. Only asked, so
    an account that never had a folder gets none here; raises `AccountFolderUndecided` while
    nobody can say which one is its."""
    from vaf.core.account_names import account_key
    return account_key(scope, claim=False) if str(scope or "").strip(" -") else ""


def _may_be_named(scope: str, name: str) -> bool:
    from vaf.core.account_names import AccountFolderUndecided
    try:
        return project_digits(scope).casefold() == name.casefold()
    except AccountFolderUndecided:
        return scope.replace("-", "").lower().startswith(name)


def _projects(work: _Work, staying_rooms: Set[str]) -> None:
    from vaf.core.account_names import folder_shared_before
    from vaf.core.data_stores import projects_dir
    name = project_digits(work.scope)
    if not name or safe_entry_name(name) != name:
        return work.stays("the project folder", "its folder cannot be told from another account's")
    shared = folder_shared_before(work.scope)
    if shared:
        work.stays(f"the folder VAF_Projects/{shared}", "other accounts have used it as well, and "
                   "nothing says whose its files are", shared=True)
    folder = projects_dir() / name
    if not is_there(folder):
        return None
    if any(_may_be_named(s, name) for s in work.foreign):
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
    theirs = {f for other in work.others for f in other.get("folders") or ()}
    for recorded in list(work.entry.get("folders") or []):
        label, _, name = recorded.partition("/users/")
        path = places[label] / name if label in places else None
        if path is None or not _ASIDE.search(name) or safe_entry_name(name) != name:
            work.stays(f"the folder users/{name}", "it is not the name of a folder set aside")
            continue
        try:
            there = is_there(path)
            os.lstat(path.parent)               # without it nobody can say what is gone
        except OSError as e:
            work.stays(f"the folder users/{name}", _why(e))
            continue
        if not there:
            continue
        if recorded in theirs:
            work.stays(f"the folder users/{name}", "kept data of another deleted account is in it",
                       shared=True)
        elif folders.owner_of(path) is not None:
            work.stays(f"the folder users/{name}", "another account uses this folder")
        else:
            work.remove(f"the folder users/{name}", path)


# ── chats ─────────────────────────────────────────────────────────────────────

def _chat_files(work: _Work) -> Tuple[List[Tuple[str, Path]], Set[str]]:
    """(id, file) of every chat that is this account's, in use or archived, and the ids that
    are somebody else's as well."""
    from vaf.core.account_end import _is_link
    from vaf.core.session import (InvalidSessionId, SessionManager, default_sessions_dir,
                                  existing_session_files)
    base = default_sessions_dir()
    manager = SessionManager(str(base))
    archive = base / "archive"
    mine: List[Tuple[str, Path]] = []
    others: Set[str] = set()
    unclear: List[Path] = []
    unreadable = 0
    alike = [e for e in work.others if portable_name_key(e.get("name") or "")
             == portable_name_key(work.name)]
    last_of_its_name = work.scope or all(e.get("scope") for e in alike)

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
            if owner in work.foreign or portable_name_key(username) != portable_name_key(work.name):
                return
            if username != work.name and any(e.get("name") == username for e in alike):
                return                          # exactly the name of another deleted account
            if last_of_its_name:
                mine.append((sid, path))
            else:
                unclear.append(path)
        elif (owner in work.mine) if owner else own_place:
            mine.append((sid, path))
        else:
            others.add(sid)

    from vaf.core.deleted_chats import entry_folders
    deleted = entry_folders(base)

    def folders_of(place: Path) -> List[Path]:
        """An archive and the folders in it. No link: it leads to somebody else's place."""
        if _is_link(place):
            return []
        return [place] + [place / inner for inner in _names(place)
                          if stat.S_ISDIR(os.lstat(place / inner).st_mode)
                          and not _is_link(place / inner)]

    if work.scope:
        for path in chats(base):
            look(path, own_place=False, by_name=False)
        for place in _own_archives(work, archive):
            for folder in folders_of(place):
                for path in chats(folder):
                    look(path, own_place=True, by_name=False)
        for name, folder in deleted:
            for path in chats(folder) if name.casefold() in work.mine - work.foreign else ():
                look(path, own_place=True, by_name=False)
    else:
        # Its chats were put with nobody's, or under the owner they name, whom nobody knows now.
        for name in _names(archive):
            if name.casefold() in work.foreign or name in ("default", "_default"):
                continue
            for folder in folders_of(archive / name):
                for path in chats(folder):
                    look(path, own_place=False, by_name=True)
        unreadable = 0                          # none of them is known to be this account's
        if unclear:
            work.stays("the chats", "more than one deleted account had this name, and they do not "
                                    "say whose they are", shared=True)
    # The same id in any other place, archived there or not to be read, is somebody else's chat too.
    known = {path for _sid, path in mine}
    others |= {path.name.split(".json")[0] for place in [base] + [
        folder for name in _names(archive) for folder in folders_of(archive / name)] + [
        folder for _name, folder in deleted]
        for path in chats(place) if path not in known}
    if unreadable:
        work.stays("the chats", f"{unreadable} chat file(s) in {base.name} cannot be read, so it "
                                "is not known whose they are")
    return mine, others


def _own_archives(work: _Work, archive: Path) -> List[Path]:
    """The folders in the archive, or among the deleted chats, that are this account's by their
    whole name."""
    return [archive / name for name in _names(archive)
            if name.casefold() in work.mine and name.casefold() not in work.foreign]


def _chats(work: _Work, rooms: Set[str]) -> None:
    from vaf.core.main_persistence import SESSIONS_DIR, MainPersistenceManager, store_dir
    from vaf.core.session import CHAT_REWRITE_LOCK, default_sessions_dir, note_transcript_changed
    files, others = _chat_files(work)
    everything = work.remember("chats", {sid for sid, _path in files})
    ids, twice = everything - others, everything & others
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
    work.attempt("the copies of long chats", lambda: _context_archives(work, ids, twice))
    if everything or work.scope:
        from vaf.core.subagent_ipc import get_ipc

        def queued() -> None:
            if get_ipc().forget_account(work.is_mine, ids, rooms, twice):
                work.stays("the queued work", "it can be another account's, which has a chat of the "
                                              "same id", shared=True)
        work.attempt("the queued work", queued)
    if work.scope:
        from vaf.core import learn_ledger
        work.attempt("the records of learned files", lambda: learn_ledger.forget_account(
            work.is_mine, work.scope))
    for sid, path in files:
        with CHAT_REWRITE_LOCK:                 # a rewrite at the start would put the file back
            work.remove("a chat", path)
        note_transcript_changed(sid)
    # Nobody else's chat is put into its archive: what is still there is its own, unless a chat
    # names another owner.
    for place in _own_archives(work, default_sessions_dir() / "archive") if work.scope else []:
        if others and any(n.split(".json")[0] in others for _d, _dirs, names in os.walk(place)
                          for n in names):
            work.stays("the archive of its chats", "a chat of another account is in it",
                       shared=True)
        else:
            work.remove("the archive of its chats", place)
    for place in _own_archives(work, default_sessions_dir() / "trash") if work.scope else []:
        work.remove("its deleted chats", place)


def _context_archives(work: _Work, ids: Set[str], twice: Set[str]) -> None:
    """``twice`` are ids another account has a chat under as well. A copy that names
    the chat alone may be the other account's then and stays until that account's data goes."""
    from vaf.core import data_files
    from vaf.core.platform import Platform
    folder = Platform.vaf_dir() / "context_archive"
    unknown = both = 0
    for name in _names(folder) if ids or twice or work.scope else []:
        try:
            copy = json.loads(data_files.read_bytes(folder / name).decode("utf-8"))
            chat, owner = copy.get("chat"), copy.get("user_scope_id")
        except FileNotFoundError:
            continue
        except Exception:                                                 # noqa: BLE001
            chat = owner = None
        unknown += not chat and not owner
        both += chat in twice and not owner
        if work.is_mine(owner) or (not owner and chat in ids):
            os.unlink(folder / name)
    if both:
        work.stays("the copies of long chats", f"{both} of them can be another account's, which has "
                                               "a chat of the same id", shared=True)
    if unknown:
        raise ValueError(f"{unknown} of them do not say whose they are; they are removed when "
                         "they are old enough")


def _chats_by_name(work: _Work) -> None:
    """The chats of an account whose scope nobody knows. An account of the same name can have
    been created since the removal began, so who stands is asked again, and no new account can
    come in between."""
    from vaf.core.account_end import _standing, names_held
    with names_held():
        standing = _standing(work.accounts)
        if standing is None:
            return work.stays("the chats", "the list of accounts could not be read")
        work.know(standing)
        _chats(work, set())


# ── rooms ─────────────────────────────────────────────────────────────────────

def _rooms(work: _Work) -> Tuple[Set[str], Set[str]]:
    """Remove the rooms nobody else is in, a guest without an account here included.
    (removed, staying) ids; staying are those whose
    shared folder lies in this account's project folder."""
    from vaf.core.a2a.room import (PARTICIPANT_LANES, Room, conversation_key, derive_peer_id,
                                   owner_tenant, participant_key)
    from vaf.core.a2a.store import RoomStore, list_rooms, rooms_root
    from vaf.core.main_persistence import CONVERSATIONS_DIR, MainPersistenceManager, store_dir
    from vaf.core.platform import Platform
    removed: Set[str] = set()
    staying: Set[str] = set()
    known = work.remember("rooms", set())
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
        try:
            store = RoomStore(room_id)
            seats = {derive_peer_id(participant_key(lane, who), room_id)
                     for lane in PARTICIPANT_LANES for who in {*people, work.scope, *work.mine}}
            guests = set(Room.open(room_id).members()) - seats
            torn = len([n for n in _names(store.members_dir) if n.endswith(".json")]) \
                - len(store.members())
        except Exception:                                                 # noqa: BLE001
            guests, torn = set(), 1
        if guests or torn:
            unreadable += not guests
            if guests:
                work.stays("a room with a guest", "somebody from another computer is in it "
                                                  f"({room_id})", shared=True)
            staying.add(room_id)
            continue
        known = work.remember("rooms", known | {room_id})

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
    # A room an earlier try took apart without finishing has nothing left that names it.
    for room_id in sorted(known - removed - staying):
        if safe_entry_name(room_id) == room_id and not (rooms_root() / room_id / "room.json").exists():
            before = len(work.left)
            work.remove("a room", rooms_root() / room_id)
            work.remove("a room", Platform.vaf_dir() / "a2a" / "session" / room_id)
            if len(work.left) == before:
                removed.add(room_id)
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
    from vaf.core.last_interaction import SCOPE_FILES
    from vaf.core.secure_store import atomic_write_bytes, read_past_a_writer
    with SCOPE_FILES:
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
    """The long-term memory in the database. Rows without a scope are nobody's and stay. With
    the memory switched off the database is asked all the same: it can be from before."""
    import asyncio
    from vaf.memory.rag import delete_account_memories
    try:
        asyncio.run(delete_account_memories(work.scope))
    except (ConnectionError, OSError, TimeoutError):
        if not _never_had_the_database():
            raise


def _never_had_the_database() -> bool:
    """An application on the framework without VAF's memory database: the memory is switched off,
    the address of the database is still the one VAF comes with, and VAF's services were never
    started here (`service_stack.compose_env_file`, written before their first start)."""
    from vaf.core.config import Config
    from vaf.core.service_stack import compose_env_file
    return not Config.get("memory_enabled", True) and not is_there(compose_env_file()) \
        and Config.get("memory_db_url") == Config.DEFAULTS["memory_db_url"]


# ── writes that were cut off ──────────────────────────────────────────────────

def _shared_folders() -> List[Tuple[Path, Any, bool]]:
    """The folders of VAF's own stores in which files of several accounts lie side by side, with the
    names of an unfinished write in them, and whether a link leads there. Never the people's
    projects."""
    from vaf.core.account_end import _is_link
    from vaf.core.data_stores import STATE_ROOTS, STORES, roots
    named = roots()
    folders = [(r, "") for r in STATE_ROOTS]
    folders += [(s.root, s.pattern) for s in STORES if s.root in STATE_ROOTS
                and s.account in ("scope", "rows", "chats", "access") and "*" not in s.pattern]
    folders += [("vaf", f"subagent_queue/{n}") for n in ("task_payloads", "learn_ledgers")]
    found = []
    for root, inner in dict.fromkeys(folders):
        # Environments have names of their own, `<id>.tmp`.
        pattern = re.compile(r".*\.tmp") if inner == "environments" else _UNFINISHED
        steps = [named[root].joinpath(*inner.split("/")[:n + 1]) for n in range(inner.count("/") + 1)] \
            if inner else []
        found.append((named[root] / inner, pattern, any(_is_link(step) for step in steps)))
    return found


def _cut_off_writes(work: _Work) -> None:
    """A stop between writing a file and giving it its name leaves the copy, and what is in it can be
    this account's. An old one is removed, whoever wrote it: nothing reads such a file. A young one
    can be a write that is running; it is waited for, and named when it is still there. In a
    folder a link leads to, such a file can be somebody's own: it stays and is named."""
    def old(path: Path) -> bool:
        return os.lstat(path).st_mtime < time.time() - _CUT_OFF_AFTER_S

    young: List[Path] = []
    linked = 0
    for folder, unfinished, is_linked in _shared_folders():
        for name in _names(folder):
            path = folder / name
            try:
                if not unfinished.fullmatch(name) or not stat.S_ISREG(os.lstat(path).st_mode):
                    continue
                if is_linked:
                    linked += 1
                    continue
                if not old(path):
                    young.append(path)
                    continue
            except FileNotFoundError:
                continue
            work.remove("an unfinished file", path)
    if linked:
        work.stays("an unfinished file", f"{linked} of them lie in a folder a link leads to, so they can "
                                         "be somebody's own files", shared=True)
    end = time.monotonic() + _RUNNING_WRITE_S
    while young and time.monotonic() < end:
        young = [p for p in young if is_there(p)]
        time.sleep(0.05 if young else 0)
    if young:
        work.stays("an unfinished file", f"{len(young)} of them can belong to a write that is still "
                                         "running")


# The rows of the store list with one file for everybody, and the kinds that are covered as a
# kind. A row of the kind "rows" that is missing here is noticed by tests/test_account_data.py.
REMOVERS: Dict[str, Tuple[str, ...]] = {
    "account_end": ("config.json", "messaging_endpoints.json", "custom_tools", "skills"),
    "rows": ("tag_links.json", "thinking_notes.db", "thinking_notes.db*", "thinking_*.json",
             "last_interaction.json"),
    "rooms": ("a2a",), "environments": ("environments",)}


def remove_account_data(entry: Dict[str, Any], standing: Iterable[Any],
                        others: Iterable[Dict[str, Any]], accounts: Any = None) -> List[Dict[str, Any]]:
    """Remove for good what the ended account of `entry` stored. ``standing`` are the accounts
    that stand (`account_end._standing`, which got ``accounts``), ``others`` the other recorded
    ends. Returns what is left, as ``{"what", "why"}`` rows, with ``"shared"`` in one about
    something of another deleted account. Blocks for as long as the files take."""
    work = _Work(entry, standing, others, accounts)
    _remove_everything(work)
    work.attempt("an unfinished file", lambda: _cut_off_writes(work))
    return work.left


def _remove_everything(work: _Work) -> None:
    work.attempt("the account's folders", lambda: _named_folders(work))
    if not work.scope:
        return work.attempt("the chats", lambda: _chats_by_name(work))
    try:
        one_name = safe_entry_name(work.scope) == work.scope
    except PathEscape:
        one_name = False
    if not one_name or work.mine & (work.foreign | _WORDS):
        return work.stays("the data of the account", "it cannot be told from another account's")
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
    work.attempt("the files with one entry per account", lambda: _rows(work))
    work.attempt("the account's files", lambda: _scope_entries(work))
    if rooms_known:
        work.attempt("the project folder", lambda: _projects(work, rooms[1]))
    else:
        work.stays("the project folder", "the rooms cannot be listed, and it may hold the files "
                                         "of one that others are in")
