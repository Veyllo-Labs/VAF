# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What the machine owner has under an earlier scope comes to the present one, in every store.

The first account takes over the scope the owner worked under (`vaf/auth/user_admin.py`), so
nothing kept by scope has to move. An account that an earlier version created has a scope of its
own, and so has one set up again after the accounts were lost: there automations, reminders, the
calendar, paired devices and the memories lie under the scope from before. `claim_owner_data` is
the one claim both starts call (the web server, the terminal app): the chats
(`SessionManager.claim_unscoped`), the stores (`CLAIMS`), the names (`owner_claim.claim_names`),
and the memory database in a thread of its own.

Whose data it is: exactly the scopes `config.claimable_owner_scopes` answers, asked once. An
account that has or had the scope, accounts that cannot be read, or unreadable settings: nothing
is touched, and the next start asks again.

Every claim writes the new place first and lets go of the old one after, so a start that was cut
off is repeated and finds what it moved already (the same id, the same content). A store that
fails is logged by its name and does not stop the others. What both sides have under one name
stays the present owner's; the earlier one is left where it is.

Nothing leaves the machine through this: queued mail, calendar changes waiting for the provider,
overdue reminders and one-time automations whose time has passed are not carried out, and mail from
before is not answered by the agent. What the person has to know about it is told once, after the
name has moved, because their language comes with it.

`CLAIMS` has an answer for every store `vaf/core/data_stores.py` says an account has entries in:
the function that brings them along, or the reason why nothing has to. tests/test_owner_claim.py
compares the two lists, and fills and reads every store.

Named boundaries: the folder ``VAF_Projects/<eight digits>`` is not moved, because chats hold
absolute paths into it; chats and rooms find their files there (`session.former_account_folder`).
In an agent room the owner joins under a new handle, because the old one is made from the scope
and stands in signed records. The volume of the personal browser keeps its name, so its pages ask
for the sign-in again; a voice confirmation that was waiting is asked again; the working notes of
an agent without a chat (``main/folders``) begin anew. When a device was paired again since, the
chat of the app is the new one and the earlier one is an ordinary chat in the list. The stamp in an
earlier mail's subject and Message-ID is made from the scope and proves nothing any more; the ids of
the sent mails came along, and by them a reply still finds its case.

Writing beside it: chats, reminders, requests, suggestions, automations, devices, rooms, settings and
the key ring have a lock that other processes take too. The lists of addresses, skills and own tools
are locked in one process only, so an entry another process writes into one of them within the
milliseconds between reading and writing it here is lost; that can only be at the one start that
finds something. A notice that was not told before VAF was ended is not told again, and the list of
notifications keeps two days.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable, ContextManager, Deque, Dict, List, Optional, Tuple, Union

from vaf.auth.owner_claim import _move_file, _move_tree, claim_names

logger = logging.getLogger(__name__)

Claim = Callable[[str, str], None]


# What `_claim_stores` has to tell the person: (catalogue, whether something runs again, text of the forms).
_notices: Deque[Tuple[str, bool, Callable[[List[str]], str]]] = deque()


def claim_owner_data(sessions: Any = None, *, move_login: bool = False,
                     say: Callable[[str], None] = lambda text: None) -> int:
    """Bring the machine owner's earlier data along; how many chats got their owner. Never raises,
    and a second run changes nothing. `move_login` as in `claim_names`. `say` gets every text the
    owner is told, for a start that shows no notifications."""
    from vaf.core.config import get_local_admin_scope_id
    chats = 0
    try:
        if sessions is None:
            from vaf.core.session import SessionManager
            sessions = SessionManager()
        chats = sessions.claim_unscoped(str(get_local_admin_scope_id()))
    except Exception as e:  # noqa: BLE001 - the chats must not cost the rest
        logger.warning("The owner's earlier chats keep their owner until the next start: %s", e)
    try:
        scope, former = _claim_stores()
    except Exception as e:  # noqa: BLE001
        logger.warning("The owner's earlier data is not looked at until the next start: %s", e)
        scope, former = "", ()
    claim_names(move_login=move_login)
    _tell(scope, say)
    if former:
        # Apart: the database can be slow, and nobody waits for it.
        _in_background(lambda: _claim_memories(former, scope))
    return chats


def _claim_stores() -> Tuple[str, Tuple[str, ...]]:
    """The owner's scope, and the earlier ones whose entries were given to it."""
    from vaf.core.config import (Config, claimable_owner_scopes, former_owner_scopes,
                                 get_local_admin_scope_id)
    from vaf.core.secure_store import machine_lock
    if Config.stored_or_none() is None or not former_owner_scopes():
        return "", ()
    # The web server and a terminal can start together.
    with machine_lock(Config.APP_DIR / "owner_claim.lock") as held:
        scope = get_local_admin_scope_id()
        former = claimable_owner_scopes(scope) if held else ()
        for old in former:
            for (_root, name), claim in CLAIMS.items():
                if callable(claim):
                    try:
                        claim(old, scope)
                    except Exception as e:  # noqa: BLE001 - one store must not cost the others
                        logger.warning("What the owner has in %r under an earlier scope could not "
                                       "be brought along (%s: %s). The next start tries again.",
                                       name, type(e).__name__, e)
        return scope, former


def _in_background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="owner-memories", daemon=True).start()


def _claim_memories(former: Tuple[str, ...], scope: str) -> None:
    import asyncio
    from vaf.memory.rag import reown_memories
    try:
        moved = asyncio.run(reown_memories(former, scope))
    except Exception as e:  # noqa: BLE001 - the next start asks the database again
        logger.warning("The owner's earlier memories keep their owner until the next start: %s",
                       type(e).__name__)
        return
    if moved:
        logger.info("%d of the owner's earlier memories are found again", moved)


# ── entries inside a file ────────────────────────────────────────────────────────────

def _reowned(value: Any, old: str, new: str) -> Any:
    """`value` with every text that is `old` as `new`, as a key and as a value. Where both have an
    entry, the new one's stays and gets what it lacks."""
    if isinstance(value, str):
        return new if value == old else value
    if isinstance(value, list):
        return [_reowned(v, old, new) for v in value if not (v == old and new in value)]
    if isinstance(value, dict):
        out = {k: _reowned(v, old, new) for k, v in value.items() if k != old}
        if old in value:
            out[new] = _both(out[new], _reowned(value[old], old, new)) if new in out \
                else _reowned(value[old], old, new)
        return out
    return value


def _both(own: Any, earlier: Any) -> Any:
    if isinstance(own, list) and isinstance(earlier, list):
        have = {e.get("account_id") for e in own if isinstance(e, dict)} - {None}
        return own + [e for e in earlier if e not in own
                      and not (isinstance(e, dict) and e.get("account_id") in have)]
    if not (isinstance(own, dict) and isinstance(earlier, dict)):
        return own
    return {**earlier, **{k: _both(v, earlier[k]) if k in earlier else v for k, v in own.items()}}


def _read(path: Path) -> Tuple[Any, bool]:
    """(what the file holds, whether it is encrypted); (None, False) without the file. Raises when
    it is there and cannot be read: nothing may be written over it then."""
    from vaf.core import data_files
    from vaf.core.secure_store import read_past_a_writer
    try:
        raw = read_past_a_writer(path)
    except FileNotFoundError:
        return None, False
    sealed = data_files.is_encrypted(raw)
    return json.loads(data_files.decrypt_bytes(raw) if sealed else raw), sealed


def _write(path: Path, data: Any, sealed: bool) -> None:
    from vaf.core import data_files
    data_files.write_json_atomic(path, data, encrypt=sealed, indent=2)


def _rewrite(path: Path, old: str, new: str, *, lock: Optional[ContextManager] = None) -> None:
    with lock or contextlib.nullcontext():
        data, sealed = _read(path)
        after = _reowned(data, old, new)
        if after != data:
            _write(path, after, sealed)


def _devices(old: str, new: str) -> None:
    from vaf.core.app_link import devices
    if devices._path().exists():
        _rewrite(devices._path(), old, new, lock=devices._locked())


def _endpoints(old: str, new: str) -> None:
    from vaf.core import messaging_connections as mc
    _rewrite(mc._endpoints_path(), old, new, lock=mc._ENDPOINTS_LOCK)


def _skills(old: str, new: str) -> None:
    from vaf.core import skills_registry
    _rewrite(skills_registry._manifest_path(), old, new, lock=skills_registry._manifest_lock)


def _custom_tools(old: str, new: str) -> None:
    from vaf.core import custom_tools_registry
    _rewrite(custom_tools_registry._manifest_path(), old, new, lock=custom_tools_registry._manifest_lock)


def _rooms(old: str, new: str) -> None:
    from vaf.core.a2a.room import owner_tenant
    from vaf.core.a2a.store import iter_room_stores
    failed: Optional[Exception] = None
    for room in iter_room_stores():
        try:
            record = room.manifest() or {}
            # An older room can name its owner with the lane in front (`owner_tenant`).
            after = {"owner_scope": new} if owner_tenant(record.get("owner_scope")) == old else {}
            tenants = _reowned(record.get("tenants"), old, new)
            if tenants != record.get("tenants"):
                after["tenants"] = tenants
            if after:
                room.update_manifest(**after)
        except Exception as e:  # noqa: BLE001 - one room must not cost the others
            failed = e
    if failed:
        raise failed


def _ledgers(old: str, new: str) -> None:
    from vaf.core.learn_ledger import LearnLedger
    from vaf.core.secure_store import atomic_write_bytes
    for path in sorted(LearnLedger._dir().glob("*__*.json")):
        try:
            data, _sealed = _read(path)
        except ValueError:
            continue                                    # cut off; nobody can say whose it is
        if not isinstance(data, dict) or data.get("user_scope_id") != old:
            continue
        target = LearnLedger.path_for(path.name.removesuffix(".json").rpartition("__")[0], new)
        if not target.exists():
            atomic_write_bytes(target, json.dumps({**data, "user_scope_id": new}, ensure_ascii=False,
                                                  indent=1).encode("utf-8"))
        elif _read(target)[0] != {**data, "user_scope_id": new}:
            continue                                    # begun again under the present scope
        if target != path:
            path.unlink()


def _sign_ins(old: str, new: str) -> None:
    from vaf.core import data_keyring, mcp_oauth, mcp_secrets
    end, mine = f".oauth.{mcp_oauth.account_key(old)}", mcp_oauth.account_key(new)
    start = mcp_secrets._ring_name("", "")[:-1]          # "mcp_server."
    for name in data_keyring.data_secret_names(start):
        if not name.endswith(end):
            continue
        server, account = name[len(start):-len(end)], mcp_oauth.account_key(old)
        # Not `oauth_record`, which answers a key ring that cannot be read with "not signed in".
        record, own = (data_keyring.peek_data_secret(mcp_secrets._oauth_name(server, who))
                       for who in (account, mine))
        if record and not own:
            mcp_secrets.set_oauth_record(server, mine, json.loads(record))
            own = record
        if record and own == record:
            mcp_secrets.clear_oauth_record(server, account)


def _settings(old: str, new: str) -> None:
    from vaf.core.account_end import CONFIG_BY_SCOPE, CONFIG_ENTRY_LISTS, CONFIG_NESTED_BY_SCOPE
    from vaf.core.config import Config
    with Config._locked():
        config = Config.load()
        after = {key: _reowned(config.get(key), old, new) for key in CONFIG_BY_SCOPE}
        for key in dict.fromkeys([*CONFIG_ENTRY_LISTS, *CONFIG_NESTED_BY_SCOPE]):
            block = config.get(key)
            if not isinstance(block, dict):
                continue
            after[key] = {k: _without_twins(v, old, new) if k.endswith("whitelist") and isinstance(v, list)
                          else _reowned(v, old, new) for k, v in block.items()}
        if any(config.get(key) != value for key, value in after.items()):
            config.update(after)
            Config.save(config)


def _without_twins(entries: List[Any], old: str, new: str) -> List[Any]:
    """A list of paired numbers with the earlier ones as the owner's, without those the owner
    paired again since."""
    def number(entry: Any) -> str:
        from vaf.core.contacts_store import phone_digits_canonical
        return str(entry.get("telegram_user_id") or phone_digits_canonical(
            str(entry.get("phone_number") or ""))) if isinstance(entry, dict) else ""

    own = {number(e) for e in entries if isinstance(e, dict) and e.get("user_scope_id") == new} - {""}
    return [_reowned(e, old, new) for e in entries
            if not (isinstance(e, dict) and e.get("user_scope_id") == old and number(e) in own)]


# ── files and folders named after the scope ──────────────────────────────────────────

def _root(name: str) -> Path:
    from vaf.core.data_stores import roots
    return roots()[name]


def _folder(root: str, folder: str) -> Claim:
    def claim(old: str, new: str) -> None:
        source = _root(root) / folder / old
        if source.is_dir():
            _move_tree(source, _root(root) / folder / new, "")
    return claim


def _profile_cache(old: str, new: str) -> None:
    folder = _root("app") / "user_profile_cache"
    _move_file(folder / f"{old}.txt", folder / f"{new}.txt")


def _voices(old: str, new: str) -> None:
    """The owner's voice as a whole or not at all: its files belong together, and the one that
    makes it a profile goes last. The voices of other people are files of their own."""
    source, target = (_root("vaf") / "speaker_profiles" / scope for scope in (old, new))
    if not source.is_dir():
        return
    if (source / "others").is_dir():
        _move_tree(source / "others", target / "others", "")
    if not (target / "profile.json").exists():
        target.mkdir(parents=True, exist_ok=True)
        for entry in sorted(source.iterdir(), key=lambda p: (p.name == "profile.json", p.name)):
            if entry.is_file():
                os.replace(entry, target / entry.name)
    with contextlib.suppress(OSError):
        source.rmdir()                                  # something stays in it


def _entries(store: str, file: str) -> Claim:
    def claim(old: str, new: str) -> None:
        from vaf.core.data_files import merge_entries
        from vaf.core.secure_store import store_lock
        source, target = (_root("vaf") / store / scope / file for scope in (old, new))
        if not source.exists():
            return
        with store_lock(store, must=True):
            earlier, was_sealed = _read(source)
            own, sealed = _read(target)
            if not isinstance(earlier, list) or not isinstance(own, (list, type(None))):
                raise ValueError("not a list of entries")
            merged = merge_entries(own or [], _reowned(earlier, old, new))
            if merged != own:
                _write(target, merged, sealed or was_sealed)
            source.unlink()
        with contextlib.suppress(OSError):
            source.parent.rmdir()
    return claim


# ── stores with rules of their own ───────────────────────────────────────────────────

def _reminders(old: str, new: str) -> None:
    from vaf.core.reminders import take_over
    take_over(old, new)


def _scopes(old: str, new: str) -> None:
    from vaf.core.calendar_store import CalendarStore
    from vaf.mail.store import MailStore
    try:
        CalendarStore.take_over(old, new)
    finally:                                            # the calendar must not cost the mail
        left = MailStore.take_over(old, new)
        if left:
            _notices.append(("mail_left_behind", False, lambda forms: _named(forms, left)))


def _named(forms: List[str], mails: List[Tuple[str, str]], most: int = 10) -> str:
    """Recipient and subject of each, a line for each, and how many more there are after `most`."""
    lines = [" ".join(": ".join(part for part in mail if part).split())[:200] for mail in mails[:most]]
    more = len(mails) - most
    return "\n".join([forms[0], *(f"- {line}" for line in lines),
                      *([forms[1].format(count=more)] if more > 0 else [])])


def _automations(old: str, new: str) -> None:
    from vaf.core.automation import refresh_scheduler_from_disk, take_over_automations
    running: List[str] = []
    off: List[str] = []
    try:
        take_over_automations(old, new, running, off)
    finally:
        if running or off:
            refresh_scheduler_from_disk(origin="owner claim")
            # Those that ask for a decision come first: the list can be long.
            _notices.append(("automations_back", bool(running), lambda forms: "\n".join(
                line for form, names in ((forms[1], off), (forms[0], running)) if names
                for line in (form, *(f"- {name}" for name in sorted(names, key=str.casefold))))))


def _tell(scope: str, say: Callable[[str], None]) -> None:
    """One notification for each of `_notices`, in the owner's language. Never raises."""
    from vaf.core.config import get_local_admin_username
    from vaf.core.user_notifications import append_notification
    from vaf.core.vocab import phrasings, resolve_user_language
    while True:
        try:
            catalogue, good, write = _notices.popleft()
        except IndexError:                              # also when another start told the last one
            return
        try:
            title, *forms = phrasings(catalogue, resolve_user_language(scope, get_local_admin_username()))
            text = write(forms)
            append_notification(scope, kind="automation", title=title, summary=text,
                                status="success" if good else "skipped")
            say(f"{title}\n{text}")
        except Exception as e:  # noqa: BLE001 - what was brought along stays
            logger.warning("The owner could not be told what came along (%s): %s", catalogue, e)


# ── the list ─────────────────────────────────────────────────────────────────────────

_OWN_KEY = "the owner's entries have a key of their own (\"default\"), whatever the scope is"
_BY_NAME = "kept by name: owner_claim.claim_names"
_NO_SCOPE = "the owner's entries carry no scope"

CLAIMS: Dict[Tuple[str, str], Union[Claim, str]] = {
    ("app", "config.json"): _settings,
    ("app", "users"): _BY_NAME,
    ("app", "users/*/whatsapp"): _BY_NAME,
    ("app", "users/*/whatsapp.previous-*"): _BY_NAME,
    ("app", "users/*/whatsapp.before-7*"): _BY_NAME,
    ("app", "users/*/whatsapp_avatars"): _BY_NAME,
    ("app", "user_profile_cache"): _profile_cache,
    ("app", "tag_links.json"): _OWN_KEY,
    ("app", "compaction_state.json"): "by chat, and a chat keeps its id",
    ("vaf", "sessions"): "SessionManager.claim_unscoped",
    ("vaf", "sessions/trash"): "SessionManager.claim_unscoped, with deleted_chats.claim",
    ("vaf", "context_archive"): "by chat, and a chat keeps its id",
    ("vaf", "handoff_bundles"): _folder("vaf", "handoff_bundles"),
    ("vaf", "subagent_queue"): _ledgers,
    ("vaf", "automations"): _automations,
    ("vaf", "automation_planner"): "automation_planner merges them on first use",
    ("vaf", "reminders"): _reminders,
    ("vaf", "thinking_requests"): _entries("thinking_requests", "requests.json"),
    ("vaf", "thinking_suggestions"): _entries("thinking_suggestions", "suggestions.json"),
    ("vaf", "thinking_mode_logs"): _OWN_KEY,
    ("vaf", "thinking_notes.db"): _OWN_KEY,
    ("vaf", "a2a"): _rooms,
    ("vaf", "a2a/session"): "by room and handle; the owner joins under a new handle",
    ("vaf", "ssh"): _OWN_KEY,
    ("vaf", "ftp"): _OWN_KEY,
    ("vaf", "environments"): "EnvironmentManager looks for the earlier scopes as well",
    ("vaf", "app_link"): _devices,
    ("vaf", "browser_sessions"): _folder("vaf", "browser_sessions"),
    ("vaf", "speaker_profiles"): _voices,
    ("vaf", "speaker_confirm"): "a confirmation that was waiting; it is asked again",
    ("vaf", "skills"): _skills,
    ("vaf", "autosuggest"): _OWN_KEY,
    ("vaf", "main"): "by chat, and a chat keeps its id",
    ("data", "*.enc"): _sign_ins,
    ("data", "scopes"): _scopes,
    ("data", "users"): _BY_NAME,
    ("data", "users/*/cloud_sync"): _BY_NAME,
    ("data", "users/*/github_activity.json"): _BY_NAME,
    ("data", "workspaces"): _OWN_KEY,
    ("data", "spend"): _OWN_KEY,
    ("data", "notifications"): _OWN_KEY,
    ("data", "thinking_notes.db*"): _OWN_KEY,
    ("data", "thinking_*.json"): _OWN_KEY,
    ("data", "last_interaction.json"): _OWN_KEY,
    ("data", "messaging_endpoints.json"): _endpoints,
    ("data", "custom_tools"): _custom_tools,
    ("config", "trust"): _OWN_KEY,
    ("projects", "*"): "not moved; session.former_account_folder finds a chat's and a room's files",
    ("external", "postgres"): "the memories: _claim_memories; the accounts have their own scope",
    ("external", "environment volumes"): "EnvironmentManager looks for the earlier scopes as well",
    ("external", "browser profiles"): "not moved; signing in again fills the new one",
    ("external", "os keyring"): _NO_SCOPE,
}
