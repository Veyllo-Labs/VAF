# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What happens to an account's data and access when the account ends.

Most of what an account stores lies under its scope, an id no later account gets. Some of it
lies under its NAME: the folders `users/<name>/` in both roots, three connection lists in the
config, chat endpoints, a legacy form of the credential keys, and the messenger and mail chats,
whose ids are built from the name. A name can be given again, so all of that was found by the
next account of that name. `vaf/core/data_stores.py` says of every store whose its entries are
(`Store.account`); this module acts on it.

The end has an order, and each step leaves something the next start can finish:

1. `begin_account_end` writes the record (``<data_dir>/ended_accounts.json``). Nothing else is
   touched. A record that cannot be read or written raises, and the caller deletes nothing.
2. The caller deletes its account row. From here on nobody can sign in.
3. `AccountEnd.finish`: the running work stops (`revocation.revoke_account`); logins,
   passwords, keys, grants and registered numbers go, the credentials before the lists that
   name them, because a keyring cannot be listed; what lies under the name is set aside
   (``alice.ended-<UTC time>``), nothing of it is deleted. The entry is `kept`.

That is the end with either choice. With ``delete_data=True``, or later through
`delete_kept_data`, the entry is `deleting` instead, everything the account stored is removed
(`vaf/core/account_data.py`), and the entry goes when nothing is left. The data of the machine
owner is refused before anything happens: it is the unscoped data of this machine.

`resume_account_ends` finishes at the next start what a crash or an unreachable account store
left unfinished, and withdraws a record whose account still stands. `free_the_name` does the
name half before a name is given again, also for accounts that ended without a record.

Every step can run twice. A step that fails is named in `left` and the others still run.

**Doubt keeps things where they are.** A folder that a standing account opens by any of its
spellings is never moved (`_owner_of`); without an answer from the account directory nothing
under a name is touched; a link is renamed itself, never followed.

NAMED BOUNDARIES:
- The machine owner's account: its data is the unscoped data of this machine, which the
  desktop without a sign-in works on. Its running work and what the registered steps know of
  end; everything else stays where it is, and `free_the_name` never sees the name, because
  account creation refuses it.
- The profile volume of a personal browser (``vaf-browser-profile-*``) of kept data stays. It is
  addressed by the scope, so no other account opens it.
- Once the data is deleted for good nothing records the account any more. While no account
  directory answers, `revocation.account_stands` then answers for its scope as for any unknown
  one.
- `front_office.json` and `contacts.json` are looked up under a reduced form of the name
  ("al.ice" opens the folder "alice"), so two accounts from before `free_the_name` refused
  such a pair can share one. Whose such a file is cannot be told from the file: while a
  standing account opens it, it stays.
- While no keyring answers, nobody can say whether a listed connection has a key in one that
  is out of reach. The end stays open and the list stays, so the key can be found when the
  keyring answers, unless the key was in a file and this installation has never had a keyring
  (`secure_store.keyring_was_used`, noted since that function exists). An older installation
  whose keyring has been out of reach ever since has no note; there the key in the file is
  taken for the only one.
- Of a standing account's folder that is a link, the way it leads is followed. A link deeper
  inside somebody's folder is not looked for.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, Iterator, List, NamedTuple, Optional, Set, Tuple

from vaf.core.path_jail import PathEscape, describe_error, portable_name_key, safe_entry_name

logger = logging.getLogger("vaf.core.account_end")

# The format tag of the record; a file without it is refused, not treated as empty.
ENDED_FORMAT = "ended-accounts-1-5be3d0"

ENDING, KEPT, DELETING = "ending", "kept", "deleting"
_LOCK_SECONDS = 60

# What `secure_store.set_aside` makes of a folder here. No account may be called like one.
_ASIDE = re.compile(r"\.(?:ended|previous)-\d{8}T\d{6}Z(?:-\d+)?$", re.IGNORECASE)

# ── Where the config holds an account's entries. tests/test_account_end.py compares this with
# Config.DEFAULTS, so a new key per account without a remover is noticed. ──────────────────────
CONFIG_BY_NAME = ("cloud_config_by_user", "github_config_by_user", "email_config_by_user")
CONFIG_BY_SCOPE = ("email_config_by_scope", "connection_enabled_by_scope", "tts_auto_speak_by_scope")
CONFIG_NESTED_BY_SCOPE = {
    "whatsapp_config": ("lid_to_e164_by_scope", "lid_learned_by_scope", "owner_control_by_scope")}
CONFIG_ENTRY_LISTS = {
    "telegram_config": ("whitelist", "relay_whitelist", "chat_activity"),
    "whatsapp_config": ("whitelist", "chat_activity"),
    "discord_config": ("chat_activity",)}

# The folder the machine owner's data lay in before the owner had a name of its own
# (vaf/auth/user_workspace.py still reads it).
_OWNER_LEGACY_FOLDER = "Local Admin"


class AccountEndError(RuntimeError):
    """The end of an account could not be recorded, or a name could not be freed. ``file`` is
    the name of the stored file that could not be read, when that is the reason; ``entries`` are
    the places in the settings that name connections whose passwords a keyring that does not
    answer may hold."""

    def __init__(self, message: str, *, file: str = "", entries: Iterable[str] = ()):
        super().__init__(message)
        self.file = file
        self.entries = list(entries)


class NoSuchEnd(AccountEndError):
    """No recorded end has this id (any more)."""


class OwnersData(AccountEndError):
    """The data is the machine owner's and is never deleted with an account."""


class NameReserved(AccountEndError):
    """The name is the name of a folder kept for a deleted account."""


class NameTaken(AccountEndError):
    """The name would share a file with another account, standing or deleted with its data kept."""


class NameStands(NameTaken):
    """The name is an account's that stands; ``owner`` when it is one of the machine owner's."""

    def __init__(self, message: str, *, owner: bool):
        super().__init__(message)
        self.owner = owner


class Standing(NamedTuple):
    """An account that exists: whose things stay where they are."""
    name: str
    scope: str


def _text(value: Any) -> str:
    return str(value or "").strip()


def _same_scope(a: Any, b: Any) -> bool:
    return bool(_text(a)) and _text(a).casefold() == _text(b).casefold()


# ── The record ────────────────────────────────────────────────────────────────

_tlock = threading.RLock()
_holds = 0          # how often the holder of _tlock entered; the file lock is taken once


def _record_path() -> Path:
    from vaf.core.platform import Platform
    return Platform.data_dir() / "ended_accounts.json"


@contextmanager
def names_held() -> Iterator[None]:
    """One end, or one new account name, at a time, across threads and processes: a name must
    not be given again between the look at a folder and its move. An application that creates
    accounts holds it from `free_the_name` until the new account's row is stored; the thread
    that holds it can call everything here."""
    global _holds
    from vaf.core.secure_store import _get_filelock_cls
    busy = "another account is being deleted or created right now"
    if not _tlock.acquire(timeout=_LOCK_SECONDS):
        raise AccountEndError(busy)
    lock = None
    try:
        cls = _get_filelock_cls() if not _holds else None
        if cls is not None:
            path = _record_path()
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                lock = cls(str(path) + ".lock")
                lock.acquire(timeout=_LOCK_SECONDS)
            except TimeoutError as e:
                lock = None
                raise AccountEndError(busy) from e
            except OSError as e:
                lock = None
                raise AccountEndError(
                    f"the list of deleted accounts cannot be locked ({describe_error(e)})") from e
        _holds += 1
        try:
            yield
        finally:
            _holds -= 1
    finally:
        if lock is not None:
            lock.release()
        _tlock.release()


def _load() -> List[Dict[str, Any]]:
    """The entries. No file is an empty list; a file that is there and cannot be read raises."""
    from vaf.core import data_files
    path = _record_path()
    try:
        raw = data_files.read_bytes(path)
        if not raw and not os.path.lexists(path):
            return []
        data = json.loads(raw.decode("utf-8"))
        if data["format"] != ENDED_FORMAT:
            raise ValueError("another format")
        entries = data["accounts"]
        if not isinstance(entries, list) or not all(
                isinstance(e, dict) and e.get("id") for e in entries):
            raise ValueError("not a list of entries")
        return entries
    except Exception as e:                                                # noqa: BLE001
        raise AccountEndError(
            f"the list of deleted accounts cannot be read ({describe_error(e)})",
            file=path.name) from e


def _save(entries: List[Dict[str, Any]]) -> None:
    from vaf.core import data_files
    try:
        data_files.write_json_atomic(_record_path(),
                                     {"format": ENDED_FORMAT, "accounts": entries})
    except Exception as e:                                                # noqa: BLE001
        raise AccountEndError(
            f"the list of deleted accounts cannot be written ({describe_error(e)})") from e


def _put(entry: Dict[str, Any]) -> None:
    """Store one entry over the one of the same id, or add it."""
    entries = [e for e in _load() if e["id"] != entry["id"]]
    _save(entries + [entry])


# The ends this process has begun and not finished yet, by the id of the entry.
_begun: Set[str] = set()


def _in_progress(entry: Dict[str, Any]) -> bool:
    """Whether whoever wrote the entry may still be about to remove the account row. The entry
    names the process (`by`); one that has died finishes nothing."""
    from vaf.core.browser_jar import _alive
    by = entry.get("by")
    if not isinstance(by, dict):
        return False
    if by.get("pid") == os.getpid():
        return entry["id"] in _begun
    return _alive(by)


def ended_scopes() -> Set[str]:
    """The scopes of every recorded end, casefolded. No account gets one of them again."""
    return {_text(e.get("scope")).casefold() for e in _load() if _text(e.get("scope"))}


def _new_entry(scope: str, name: str) -> Dict[str, Any]:
    return {"id": uuid.uuid4().hex[:12], "scope": scope, "name": name,
            "at": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), "choice": "keep",
            "state": ENDING, "name_freed": False, "folders": [], "left": []}


# ── Who stands ────────────────────────────────────────────────────────────────

def _machine_owner() -> Standing:
    """The local admin. The config is read strictly first: a file that cannot be read answers
    with the defaults, and the owner's account would look like an ordinary one."""
    from vaf.core.config import Config, get_local_admin_scope_id, get_local_admin_username
    try:
        Config._read_config_file(last_good=False)
    except FileNotFoundError:
        pass
    except Exception as e:                                                # noqa: BLE001
        raise AccountEndError(f"the configuration cannot be read ({describe_error(e)})") from e
    return Standing(_text(get_local_admin_username()), _text(get_local_admin_scope_id()))


def owners_scopes() -> Tuple[str, ...]:
    """The scopes whose data is the machine owner's: the present one and the earlier ones."""
    from vaf.core.config import former_owner_scopes
    return (_machine_owner().scope, *former_owner_scopes())


def _is_the_owners(scope: str) -> bool:
    return any(_same_scope(scope, s) for s in owners_scopes())


def _standing(accounts: Optional[Iterable[Any]], ended: str = "") -> Optional[List[Standing]]:
    """Every account that stands, the machine owner first; None when nobody can say. The
    account directory is asked past its per-context cache. It answers an unreachable store with
    an empty list, so on its own an empty answer means unknown. `accounts` is what the caller
    knows; an account the directory names beyond that (created since) stands as well."""
    from vaf.core.tool_dispatch import _read_account_directory
    listed = [Standing(_text(row["username"]), _text(row["user_scope_id"]))
              for row in _read_account_directory()]
    if accounts is None:
        if not listed:
            return None
        known = listed
    else:
        known = [Standing(_text(name), _text(scope)) for name, scope in accounts]
        known += [s for s in listed if s not in known and not _same_scope(s.scope, ended)]
    from vaf.core.config import Config, local_admin_former
    owner = _machine_owner()
    # The owner's former names too: a start brings what lies under them to the owner.
    former = [Standing(n, "") for n in local_admin_former(Config.load())["names"]]
    return [owner] + former + known


def _reduced(name: str) -> Set[str]:
    """The other folder names two lanes make of an account name."""
    from vaf.core import contacts_store, front_office_profile
    return {form for form in (front_office_profile._safe_username(name),
                              contacts_store._safe_username(name)) if form}


# ── What lies under the name: the two `users` folders ─────────────────────────

# Per `users` folder, the one file a lane looks up under the reduced form of the name.
def _user_roots() -> List[Tuple[Path, str]]:
    from vaf.core.config import Config
    from vaf.core.platform import Platform
    return [(Path(Config.APP_DIR) / "users", "front_office.json"),
            (Platform.data_dir() / "users", "contacts.json")]


def _entries(root: Path) -> List[str]:
    try:
        return sorted(os.listdir(root))
    except FileNotFoundError:
        return []


def _is_link(path: Path) -> bool:
    from vaf.core.path_jail import _is_linked_folder
    return _is_linked_folder(str(path))


class _Folders:
    """Which entries of `users/` are nobody's any more. The keys of the standing accounts are
    computed once, the file system is asked only about entries that could be the name's. ``mine``
    is the name that ended: a folder of exactly this name is not a folder of an account whose
    name only looks alike ("Alice" and "alice", from before names were compared folded), unless
    the file system says that both names open it. The machine owner's names are not judged so
    finely, several lanes find them in any spelling."""

    def __init__(self, standing: List[Standing], mine: str = ""):
        self.mine = mine
        self.exact = {s.name for s in standing[1:] if s.name and s.scope} - {
            s.name for s in standing if s is standing[0] or not s.scope}
        self.forms = {s.name: _reduced(s.name) for s in standing if s.name}
        self.forms.setdefault(_OWNER_LEGACY_FOLDER, set())      # a folder, not an account
        self.names = list(self.forms)
        self.owned = {portable_name_key(n): n for n in reversed(self.names)}
        self.shared: Dict[str, str] = {}
        for name, forms in self.forms.items():
            for form in forms:
                self.shared.setdefault(portable_name_key(form), name)

    def candidates(self, root: Path, name: str) -> List[Path]:
        keys = {portable_name_key(n) for n in {name} | _reduced(name)}
        return [root / entry for entry in _entries(root) if portable_name_key(entry) in keys]

    def owner_of(self, path: Path) -> Optional[str]:
        """The standing account whose folder this entry is, or None: by name, and by asking
        the file system about every spelling a standing account opens. A folder is also theirs when
        their own link leads into it or through it, and so is a link. A link that only leads to
        somebody's folder is not that folder and may be renamed."""
        key = portable_name_key(path.name)
        link = _is_link(path)
        alike = [name for name in self.names if portable_name_key(name) == key]
        if alike and (path.name in alike or path.name != self.mine or link
                      or not self.exact.issuperset(alike)):
            return self.owned[key]
        for name in self.names:
            for spelling in {name} | self.forms[name]:
                if spelling != name and portable_name_key(spelling) == key:
                    continue                    # one shared file, not the folder: `shares`
                other = path.parent / spelling
                try:
                    if (_leads_through(other, path) if _is_link(other)
                            else not link and os.path.samefile(other, path)):
                        return name
                except (FileNotFoundError, NotADirectoryError, ValueError):
                    continue
                except OSError:
                    if name in alike:
                        return name             # the file system does not say: it stays
        return None

    def shares(self, path: Path) -> Optional[str]:
        """The standing account that looks one file up in this folder through the reduced form
        of its name."""
        return self.shared.get(portable_name_key(path.name))


# The most links one path may lead through: Windows follows 63, Linux 40, macOS 32. The highest
# counts everywhere: a way too long for one system only makes a folder stay.
_MOST_LINKS = 63


def _leads_through(link: Path, entry: Path) -> bool:
    """Whether following `link` passes `entry`, a folder or itself a link: at the end of the way
    or anywhere on it, also when a folder in the middle is a link again. Compared by what the
    file system says an entry is, not by its spelling."""
    wanted = os.lstat(entry)
    here = os.path.realpath(os.path.dirname(link))
    ahead, links = [os.path.basename(link)], 0
    while ahead:
        part = ahead.pop(0)
        if part in ("", "."):
            continue
        if part == os.pardir:
            here = os.path.dirname(here)
            continue
        step = os.path.join(here, part)
        try:
            if os.path.samestat(os.lstat(step), wanted):
                return True
            target = os.readlink(step) if _is_link(Path(step)) else None
        except OSError:
            return False                        # it leads nowhere, and not through the entry
        if target is None:
            here = step
            continue
        links += 1
        if links > _MOST_LINKS:
            return False                        # a circle, which opens nothing
        anchor, rest = os.path.splitdrive(target)
        if anchor or rest.startswith(("/", os.sep)):
            here = anchor + os.sep
        ahead[:0] = rest.replace("/", os.sep).split(os.sep)
    return False


# An absolute path in a message, POSIX or Windows.
_A_PLACE = re.compile(r"(?<![\w.])/[^/\s]+/|(?<!\w)[A-Za-z]:[\\/]|\\\\")


def _why(e: BaseException) -> str:
    """The reason in words. An error without a text of its own (a store that does not decrypt
    raises one) still says that something could not be read. No folder of this machine: the
    answer and the log of a deletion name none."""
    text = describe_error(e, log=False) or "it cannot be read"
    if _A_PLACE.search(text):
        return f"it failed ({type(e).__name__})"
    return text


def is_there(path: Path) -> bool:
    """Whether something is at `path`, a dangling link included. Only a missing entry is gone:
    one that cannot be looked at raises, where `os.path.lexists` answers no."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def remove_whole(path: Path) -> None:
    """Remove one entry of a store with everything in it, or raise what it was. A link that
    leads to another place is left: removing it would hide what lies there, and that place is
    not VAF's to empty. One to an entry beside it or to nothing is only a link."""
    from vaf.core.verified_download import remove_tree_or_link
    if not is_there(path):
        return
    if _is_link(path) and os.path.dirname(os.path.realpath(path)) != os.path.realpath(path.parent):
        try:
            os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            pass
        else:
            raise AccountEndError("it is a link, and what lies at its other end was not removed")
    try:
        remove_tree_or_link(os.fspath(path))
    except OSError as e:
        if e.errno is not None:
            raise
        raise AccountEndError("something in it could not be removed") from None
    if is_there(path):
        raise AccountEndError("something in it could not be removed")


def _left(what: str, why: str, file: str = "", entries: Iterable[str] = ()) -> Dict[str, Any]:
    entries = list(entries)
    return {"what": what, "why": why, **({"file": file} if file else {}),
            **({"entries": entries} if entries else {})}


def _aside(path: Path, word: str) -> Path:
    from vaf.core.secure_store import set_aside
    return set_aside(path, word)


def _move_folder(path: Path, word: str, keep: Optional[str]) -> Optional[Path]:
    """Set one entry of `users/` aside; with `keep`, everything in it but that one file, which
    a standing account opens under this name. None when there was nothing else in it."""
    if keep is None or _is_link(path) or not (path / keep).exists():
        return _aside(path, word)
    others = [entry for entry in _entries(path) if entry != keep]
    if not others:
        return None
    stem = f"{path.name}.{word}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    target, n = path.with_name(stem), 1
    while True:
        try:
            target.mkdir(mode=0o700)
            break
        except FileExistsError:
            n += 1
            target = path.with_name(f"{stem}-{n}")
    for entry in others:
        os.rename(path / entry, target / entry)
    return target


def _login_is_there(path: Path) -> bool:
    return not _is_link(path) and os.path.lexists(path / "whatsapp")


class _Claims:
    """The other recorded ends a folder of `users/` belongs to as well.

    A folder that had to stay because a standing account opens it is written into the entry
    (``in_place``, "app/users/Alice", or with the file's name behind it when only that one file
    was this account's as well). When that other account ends, the folder is set aside for both,
    and `account_data._named_folders` removes it with the last of them. A folder of exactly the
    name of a recorded end is that end's."""

    def __init__(self, entry: Dict[str, Any], entries: Iterable[Dict[str, Any]]):
        self.entry = entry
        self.others = [e for e in entries if e["id"] != entry["id"]]

    def named(self, name: str) -> Optional[Dict[str, Any]]:
        """The latest other end of exactly this name; None for the name of the entry itself."""
        if name == self.entry["name"]:
            return None
        return max((e for e in self.others if e["name"] == name),
                   key=lambda e: e.get("at") or "", default=None)

    def whole(self, label: str, path: Path) -> List[Dict[str, Any]]:
        """Whose the folder itself is as well: written down, or reached by a link of theirs."""
        found = []
        for other in self.others:
            for place in [*(other.get("in_place") or ()), *(other.get("folders") or ())]:
                there, _, name = place.partition("/users/")
                if there != label or not name or "/" in name:
                    continue
                mark = path.parent / name
                try:
                    theirs = mark == path or (_is_link(mark) and _leads_through(mark, path))
                except (FileNotFoundError, NotADirectoryError):
                    theirs = False
                except OSError:
                    theirs = True               # it cannot be told: it is theirs too
                if theirs:
                    found.append(other)
                    break
        return found

    def of_file(self, place: str) -> List[Dict[str, Any]]:
        return [o for o in self.others if place in (o.get("in_place") or ())]

    def give(self, moved: str, name: str, others: Iterable[Dict[str, Any]], label: str) -> None:
        """Write a folder that was set aside (`moved`) into the other ends it belongs to, and
        take out what they said about it while it stood."""
        for other in {o["id"]: o for o in others}.values():
            other["folders"] = sorted({*(other.get("folders") or ()), moved})
            stood = f"{label}/users/{name}"
            other["in_place"] = [p for p in other.get("in_place") or ()
                                 if p != stood and not p.startswith(f"{stood}/")]
            for rows in ("left", "shared"):
                if other.get(rows):
                    other[rows] = [r for r in other[rows]
                                   if not str(r.get("what") or "").endswith(f"users/{name}")]
            _put(other)


def _set_folders_aside(entry: Dict[str, Any], folders: _Folders, word: str, login_may_run: bool,
                       claims: _Claims) -> Tuple[List[Dict[str, str]], bool]:
    """Set aside every folder that was this name's and is nobody's now. Returns what stays, and
    whether another try can change it."""
    left: List[Dict[str, str]] = []
    again = False
    key = portable_name_key(entry["name"])
    known = set(entry["folders"])
    in_place: Set[str] = set()
    for index, (root, shared_file) in enumerate(_user_roots()):
        label = ("app", "data")[index]
        found = folders.candidates(root, entry["name"])
        # A folder beside it that the ended account's own folder is a link to: first, while the
        # link still leads there.
        behind = {root / name for name in {os.path.basename(os.path.realpath(path)) for path in found
                  if portable_name_key(path.name) == key and _is_link(path)
                  and os.path.dirname(os.path.realpath(path)) == os.path.realpath(root)}
                  if is_there(root / name)} - set(found)
        for path in [*sorted(behind), *found]:
            what, place = f"the folder users/{path.name}", f"{label}/users/{path.name}"
            own = path in behind or portable_name_key(path.name) == key
            sharer = folders.shares(path)
            if folders.owner_of(path) is not None or (sharer is not None and not own):
                if own and path.name != entry["name"] and path.name in folders.forms \
                        and not _opens(root / entry["name"], path):
                    continue                    # another name's folder, never this one's
                if own:
                    left.append(_left(what, "another account uses this folder"))
                    in_place.add(place)
                elif (path / shared_file).exists():
                    left.append(_left(f"{shared_file} in users/{path.name}",
                                      "another account uses this file"))
                    in_place.add(f"{place}/{shared_file}")
                continue
            whole, named = claims.whole(label, path), claims.named(path.name)
            if named is not None and named not in whole:
                if named["state"] != KEPT and not named.get("name_freed"):
                    # Its own end is not through and takes it.
                    if _opens(root / entry["name"], path):
                        left.append(_left(what, "another deleted account used this folder"))
                        in_place.add(place)
                    continue
                whole.append(named)
            # Whether the ended account opened a folder that carries somebody else's exact name.
            mine = named is None or _opens(root / entry["name"], path) or (
                not own and (path / shared_file).exists())
            for_file = [o for o in claims.of_file(f"{place}/{shared_file}") if o not in whole]
            if label == "app" and _login_is_there(path):
                if login_may_run:
                    left.append(_left(what, "its WhatsApp login could not be removed yet"))
                    again = True
                    continue
                from vaf.core.whatsapp_auth import set_aside_login_in
                set_aside_login_in(path)
            keep = shared_file if sharer is not None else None
            # The one file another ended account used too goes into a folder of its own.
            steps = [(shared_file, whole), (None, whole + for_file)] if for_file and not keep \
                else [(keep, whole)]
            try:
                for stays, others in steps:
                    moved = _move_folder(path, word, stays)
                    if moved is None:
                        continue
                    claims.give(f"{label}/users/{moved.name}", path.name if stays is None else "",
                                others, label)
                    if mine:
                        known.add(f"{label}/users/{moved.name}")
                    logger.warning("The folder users/%s of a deleted account was set aside as "
                                   "users/%s", path.name, moved.name)
            except FileNotFoundError:
                continue
            except OSError as e:
                left.append(_left(what, _why(e)))
                again = True
                continue
            if keep is not None and (path / shared_file).exists():
                left.append(_left(f"{shared_file} in users/{path.name}",
                                  "another account uses this file"))
                in_place.add(f"{place}/{shared_file}")
    entry["folders"], entry["in_place"] = sorted(known), sorted(in_place)
    return left, again


def _opens(spelled: Path, path: Path) -> bool:
    """Whether a name leads to this folder; yes while the file system does not say."""
    try:
        return os.path.samefile(spelled, path)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return False
    except OSError:
        return True


def _adopt_moved(entry: Dict[str, Any], entries: List[Dict[str, Any]], word: str) -> None:
    """The folders a run set aside before it could write them down: of this name, not older
    than the entry, and in nobody's record. One that stood under the exact name of another end,
    or was written down as its as well, goes into that record."""
    recorded = {f for e in entries for f in e.get("folders") or []}
    keys = {portable_name_key(n) for n in {entry["name"]} | _reduced(entry["name"])}
    claims = _Claims(entry, entries)
    for index, (root, shared_file) in enumerate(_user_roots()):
        for name in _entries(root):
            shape = _ASIDE.search(name)
            where = ("app", "data")[index]
            label = f"{where}/users/{name}"
            if shape is None or label in recorded or f".{word}-" not in shape.group(0) \
                    or portable_name_key(name[:shape.start()]) not in keys:
                continue
            if shape.group(0).split("-", 1)[1][:16] >= entry["at"]:
                stood = name[:shape.start()]
                place, named = f"{where}/users/{stood}", claims.named(stood)
                others = claims.of_file(place) + claims.of_file(f"{place}/{shared_file}")
                claims.give(label, stood, others + ([named] if named else []), where)
                if named is None:
                    entry["folders"] = sorted({*entry["folders"], label})


# ── What lies under the name: chats whose id is built from it ─────────────────

def _chat_prefixes() -> Tuple[str, ...]:
    from vaf.core.channels import CHAT_SESSION_PREFIXES
    return CHAT_SESSION_PREFIXES + ("email_",)


def _name_prefixes(name: str) -> Tuple[str, ...]:
    from vaf.core.messaging_connections import whatsapp_session_id
    from vaf.mail.inbound import email_session_id
    return tuple(portable_name_key(p) for p in (
        whatsapp_session_id(name, "0")[:-1], email_session_id(name, "x")[:-1]))


# A chat that names no owner goes into a folder of its own inside the ended account's archive, or
# inside this one when that account has no scope either. Elsewhere such a chat is read as the
# machine owner's: under the empty scope's archive, and beside the chats that name their owner.
_NOBODYS_ARCHIVE, _NO_OWNER = "ended", "no-owner"


def _set_chats_aside(whose_archive: Callable[[str, Dict[str, Any]], Optional[Tuple[str, Dict[str, Any]]]],
                     found_memories: Callable[[Dict[str, Any], Set[str]], None],
                     may_be_mine: Callable[[str], bool]) -> List[Dict[str, str]]:
    """Move the messenger and mail chats `whose_archive(id, metadata)` answers for into an
    archive (`SessionManager.archive_dir`), and their working memory out of its place. The answer
    is the owner the chat names ("" for none) and the recorded end it belongs to; None leaves
    a chat alone. Such a chat's id is built from the account name or the
    messenger's own id, so the next account of that name, or the next to pair that messenger,
    would continue it. The files are moved unchanged; an archived chat is read by the owner it
    names alone, so one that is nobody's ("") is put with the chats of that end, where
    nobody reads it. The new names of the working memories go to `found_memories`, with that end,
    before the chat moves: a name says whose chat it was only by the chat's id, which another
    account can have by now. One a stopped run had moved already is found while its chat is still in
    place
    (`may_be_mine`: set aside since this end began, and in nobody's record)."""
    from vaf.core.main_persistence import SESSIONS_DIR, MainPersistenceManager, store_dir
    from vaf.core.session import (CHAT_REWRITE_LOCK, InvalidSessionId, SessionManager,
                                  default_sessions_dir, existing_session_files,
                                  note_transcript_changed)
    base = default_sessions_dir()
    prefixes = _chat_prefixes()
    found: List[Tuple[str, Path]] = []
    for sid in sorted({n.split(".json")[0] for n in _entries(base)
                       if n.startswith(prefixes) and ".json" in n}):
        try:
            found += [(sid, path) for path in existing_session_files(base, sid)]
        except InvalidSessionId:
            continue                            # no chat opens under such an id
    if not found:
        return []
    manager = SessionManager(str(base))
    left: List[Dict[str, str]] = []
    moved: List[str] = []

    def set_aside(sid: str, path: Path) -> None:
        try:
            data = manager._read_session_file(path)
            meta = data.get("metadata") or {}
        except FileNotFoundError:
            return
        except Exception as e:                                            # noqa: BLE001
            # Nobody continues a chat that cannot be read, and whose it is cannot be told.
            logger.warning("A chat could not be read and stays where it is: %s",
                           describe_error(e))
            return
        found = whose_archive(sid, meta) if isinstance(meta, dict) else None
        if found is None:
            return
        owner, end = found
        try:
            scope = owner or end["scope"] or _NOBODYS_ARCHIVE
            if safe_entry_name(scope) != scope:
                raise PathEscape("not one folder name")
            target = manager.archive_dir(scope)
            memory = store_dir() / SESSIONS_DIR / MainPersistenceManager._safe_session_dir(sid)
            names = {n for n in _entries(memory.parent)
                     if n.startswith(f"{memory.name}.ended-") and may_be_mine(n)}
            if is_there(memory):
                names.add(_aside(memory, "ended").name)
            if names:
                found_memories(end, names)
            os.rename(path, _free_chat_place(target, "" if owner else _NO_OWNER,
                                             path.name))
            note_transcript_changed(sid)
            moved.append(sid)
        except (OSError, PathEscape) as e:
            left.append(_left("a messenger or mail chat", _why(e)))

    for sid, path in found:
        with CHAT_REWRITE_LOCK:                 # a rewrite at the start would put the file back
            set_aside(sid, path)
    if moved:
        try:
            from vaf.memory.rag import forget_compaction_state
            forget_compaction_state(moved)
        except Exception as e:                                            # noqa: BLE001
            # The next chat of that id is summarized later than it could be; nothing is read.
            logger.warning("The summary state of a moved chat stays: %s", describe_error(e))
    return left


def _free_chat_place(archive: Path, inner: str, name: str) -> Path:
    """`name` in `archive`, or in its folder `inner`. A chat archived earlier under the same id
    stays; the later one goes into a numbered folder, because a chat's file is named after its
    id."""
    place, n = archive / inner, 1
    while os.path.lexists(place / name):
        n += 1
        place = archive / (f"{inner}-{n}" if inner else str(n))
    place.mkdir(parents=True, exist_ok=True)
    return place / name


# ── Config entries and endpoints ──────────────────────────────────────────────

class _Whose:
    """Whether a stored entry is the ended account's. An entry with a scope is decided by the
    scope, one without by the name, and a name a standing account answers to never counts."""

    def __init__(self, scope: str, name: str, standing: List[Standing]):
        from vaf.core.config import is_local_admin_name
        self.scope = scope
        self.key = portable_name_key(name)
        self.owner = standing[0].name
        self.live = {s.scope.casefold() for s in standing if s.scope}
        self.taken = {portable_name_key(s.name) for s in standing if s.name}
        self.by_name = (bool(self.key) and self.key not in self.taken
                        and not is_local_admin_name(name, self.owner))

    def name(self, value: Any) -> bool:
        return self.by_name and portable_name_key(_text(value)) == self.key

    def stands(self, value: Any) -> bool:
        """Whether this is the name of an account that stands, or one the machine owner has."""
        from vaf.core.config import is_local_admin_name
        name = _text(value)
        return bool(name) and (portable_name_key(name) in self.taken
                               or is_local_admin_name(name, self.owner))

    def entry(self, value: Any) -> bool:
        if not isinstance(value, dict):
            return False
        scope = _text(value.get("user_scope_id"))
        if scope:
            # Also one an account of this name left that ended without a record.
            return _same_scope(scope, self.scope) or (
                scope.casefold() not in self.live and self.name(value.get("vaf_username")))
        return self.name(value.get("vaf_username"))


# The lists that name connections, and the credential namespace their keys are in.
_CONNECTION_LISTS = {"cloud_config_by_user": "cloud", "github_config_by_user": "github",
                     "email_config_by_user": "email", "email_config_by_scope": "email"}


def _list_entries(scope: str, whose: _Whose) -> List[Tuple[str, str, Any]]:
    """(list, who, value) of every entry of a connection list that is this account's."""
    from vaf.core.config import Config
    lists = [(key, Config.get(key)) for key in _CONNECTION_LISTS]
    return [(key, who, value) for key, block in lists if isinstance(block, dict)
            for who, value in block.items()
            if (_same_scope(who, scope) if key.endswith("_by_scope") else whose.name(who))]


def _config_block(key: str) -> Dict[str, Any]:
    from vaf.core.config import Config
    block = Config.get(key)
    return block if isinstance(block, dict) else {}


def _strip_config(config: Dict[str, Any], whose: _Whose, needed: Set[str]) -> bool:
    """Take the account's entries out of a loaded config, but for the connection lists of the
    credential namespaces in `needed`. Whether anything was there."""
    changed = False

    def prune(holder: Dict[str, Any], key: str, mine: Callable[[str], bool]) -> None:
        nonlocal changed
        block = holder.get(key)
        if isinstance(block, dict) and any(mine(k) for k in block):
            holder[key] = {k: v for k, v in block.items() if not mine(k)}
            changed = True

    def scoped(k: str) -> bool:
        return _same_scope(k, whose.scope)

    for keys, mine in ((CONFIG_BY_NAME, whose.name), (CONFIG_BY_SCOPE, scoped)):
        for key in keys:
            if _CONNECTION_LISTS.get(key) not in needed:
                prune(config, key, mine)
    for block_name in {*CONFIG_NESTED_BY_SCOPE, *CONFIG_ENTRY_LISTS}:
        block = config.get(block_name)
        if not isinstance(block, dict):
            continue
        block = dict(block)
        before = changed
        changed = False
        for key in CONFIG_NESTED_BY_SCOPE.get(block_name, ()):
            prune(block, key, scoped)
        for key in CONFIG_ENTRY_LISTS.get(block_name, ()):
            rows = block.get(key)
            if isinstance(rows, list) and any(whose.entry(r) for r in rows):
                block[key] = [r for r in rows if not whose.entry(r)]
                changed = True
        if changed:
            config[block_name] = block
        changed = changed or before
    return changed


def _forget_config(whose: _Whose, needed: Set[str]) -> None:
    from vaf.core.config import Config
    with Config._locked():
        try:
            # `load` answers a file that cannot be parsed with the defaults, and saving those
            # would replace everybody's settings.
            Config._read_config_file(last_good=False)
        except FileNotFoundError:
            return
        config = Config.load()
        if _strip_config(config, whose, needed):
            Config.save(config)


def _connected_ids(scope: str, whose: _Whose) -> Set[Tuple[str, FrozenSet[str]]]:
    """(namespace, its ids) of every connection the config lists for this account: the only way
    to its credentials in a keyring, which cannot be listed."""
    found: Set[Tuple[str, FrozenSet[str]]] = set()
    for key, _who, value in _list_entries(scope, whose):
        rows = value.get("accounts") if isinstance(value, dict) else None
        for row in rows if isinstance(rows, list) else []:
            ids = {_text(row.get(k)) for k in ("account_id", "email")} - {""} \
                if isinstance(row, dict) else set()
            if ids:
                found.add((_CONNECTION_LISTS[key], frozenset(ids)))
    return found


# ── Access that is addressed by the scope ─────────────────────────────────────

def _scope_folders(scope: str) -> List[Tuple[str, Path]]:
    from vaf.core.platform import Platform
    base = Platform.vaf_dir()
    segment = "".join(c if c.isalnum() or c in "-_" else "_" for c in scope)
    return [("the SSH key", base / "ssh" / scope), ("the FTP access", base / "ftp" / scope),
            ("the browser logins", base / "browser_sessions" / segment),
            ("the tool grants", Platform.config_dir() / "trust" / f"{scope}.json")]


def _forget_shares(scope: str) -> None:
    """The scope leaves the lists of whom a tool or a skill is shared with. A list that is
    empty afterwards means the admin alone."""
    from vaf.core import custom_tools_registry, skills_registry
    for load, kind, store in (
            (custom_tools_registry.load_manifest, "tools",
             custom_tools_registry.update_tool_permissions),
            (skills_registry.load_manifest, "skills", skills_registry.update_skill_permissions)):
        for name, row in (load(to_write=True).get(kind) or {}).items():
            shared = row.get("shared_with") if isinstance(row, dict) else None
            if isinstance(shared, list) and any(_same_scope(s, scope) for s in shared):
                store(name, [s for s in shared if not _same_scope(s, scope)])


def _forget_mcp_sign_ins(scope: str) -> None:
    from vaf.core import data_keyring, mcp_oauth
    prefix, tail = "mcp_server.", f".oauth.{mcp_oauth.account_key(scope)}"
    for name in list(data_keyring.data_secret_names(prefix)):
        if name.endswith(tail):
            mcp_oauth.sign_out(name[len(prefix):-len(tail)], user_scope_id=scope)


def _end_access(scope: str, standing: List[Standing]) -> List[Dict[str, str]]:
    """What the scope alone addresses: grants, keys, browser logins, devices, shares."""
    left: List[Dict[str, str]] = []

    def attempt(what: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception as e:                                            # noqa: BLE001
            logger.warning("%s of a deleted account could not be removed: %s", what, _why(e))
            left.append(_left(what, _why(e)))

    def grants() -> None:
        from vaf.core.trust import revoke_standing_grants
        revoke_standing_grants(scope, everything=True)

    def devices() -> None:
        from vaf.core.app_link.devices import remove_account_devices
        remove_account_devices(scope, by="", reason="the account was deleted")

    try:
        one_name = safe_entry_name(scope) == scope and scope.casefold() != "default"
    except PathEscape:
        one_name = False
    taken = {portable_name_key(path.name) for s in standing if s.scope
             for _what, path in _scope_folders(s.scope)}
    for what, path in _scope_folders(scope):
        if not one_name or portable_name_key(path.name) in taken:
            left.append(_left(what, "its folder cannot be told from another account's"))
            continue
        if what == "the tool grants":
            attempt(what, grants)
        attempt(what, lambda p=path: remove_whole(p))
    attempt("the paired devices", devices)
    attempt("the sign-ins at tool servers", lambda: _forget_mcp_sign_ins(scope))
    attempt("the shared tools and skills", lambda: _forget_shares(scope))
    return left


# ── Steps of other parts of an application ────────────────────────────────────

_steps: Dict[str, Callable[[str, str, bool], Any]] = {}
_steps_lock = threading.Lock()


def add_account_end_step(name: str, fn: Callable[[str, str, bool], Any]) -> None:
    """Have ``fn(user_scope_id, username, delete_data)`` run at the end of every account, for
    what only that part of an application knows (a process, a login of its own, data of its own
    when ``delete_data`` is true). It returns
    what it could not end, as text or as ``{"what", "why"}`` rows; None or [] when nothing is
    left. It can run again for the same account and must then find nothing to do. The same name
    replaces the step. An exception is reported as left over and stops no other step."""
    with _steps_lock:
        _steps[str(name)] = fn


def _run_steps(scope: str, name: str, delete_data: bool) -> List[Dict[str, str]]:
    left: List[Dict[str, str]] = []
    with _steps_lock:
        steps = list(_steps.items())
    for what, fn in steps:
        try:
            rows = fn(scope, name, delete_data) or []
        except Exception as e:                                            # noqa: BLE001
            logger.warning("The step %r at the end of an account failed: %s", what, _why(e))
            rows = [_left(what, _why(e))]
        for row in [rows] if isinstance(rows, (str, dict)) else rows:
            left.append(_left(_text(row.get("what")) or what, _text(row.get("why")))
                        if isinstance(row, dict) else _left(what, _text(row)))
    return left


# ── The end ───────────────────────────────────────────────────────────────────

def _free_name(entry: Dict[str, Any], standing: List[Standing], word: str, login_may_run: bool,
               entries: Iterable[Dict[str, Any]]) -> Tuple[List[Dict[str, str]], bool]:
    """Everything that is found by the name: credentials, config entries, endpoints, chats,
    folders. Returns what stays, and whether another try can change it. The credentials come
    first: the config names the accounts whose keyring entries are to be found. Which keys were
    in a file is written into the entry before the first goes, and stands there until the
    connection lists are gone as well. ``entries`` are all recorded ends: what is another one's
    goes to it (`_Claims`)."""
    from vaf.core.credential_store import CredentialsLeft, forget_identity
    from vaf.core.messaging_connections import forget_endpoints
    scope, name = entry["scope"], entry["name"]
    whose = _Whose(scope, name, standing)
    claims = _Claims(entry, entries)
    left: List[Dict[str, str]] = []
    again = False
    if not whose.by_name and whose.stands(name) and any(
            who == name and not any(s.name == name for s in standing)
            for key in CONFIG_BY_NAME for who in (_config_block(key))):
        left.append(_left("the connections in the settings",
                          "another account answers to the same name"))

    def failed(what: str, e: BaseException) -> None:
        nonlocal again
        again = True
        logger.warning("%s of a deleted account could not be removed: %s", what, _why(e))
        silent = getattr(e, "silent", ())
        left.append(_left(what, _why(e), getattr(e, "file", ""), (
            f"{key} > {who}" for key, who, _value in _list_entries(scope, whose)
            if _CONNECTION_LISTS[key] in silent) if silent else ()))

    def note(keys: Dict[str, List[str]]) -> None:
        before = entry.get("keys") or {}
        known = {space: sorted({*before.get(space, ()), *keys.get(space, ())})
                 for space in {*before, *keys}}
        if known != before:
            _put({**entry, "keys": known})
            entry["keys"] = known

    needed: Optional[Set[str]] = None          # the lists that must still name what is left
    try:
        _machine_owner()                       # the lists below come from a readable config
        forget_identity(scope, name if whose.by_name else "", _connected_ids(scope, whose),
                        keep=[(s.scope, s.name) for s in standing],
                        in_files=entry.get("keys"), note=note)
        needed = set()
    except CredentialsLeft as e:
        needed = e.spaces
        failed("stored passwords and keys", e)
    except Exception as e:                                                # noqa: BLE001
        failed("stored passwords and keys", e)
    if needed is not None:
        try:
            _forget_config(whose, needed)
            if not needed:
                entry.pop("keys", None)
        except Exception as e:                                            # noqa: BLE001
            failed("the connections in the settings", e)
    try:
        forget_endpoints(lambda k: _same_scope(k, scope), whose.name)
    except Exception as e:                                                # noqa: BLE001
        failed("the registered chat addresses", e)

    prefixes = _name_prefixes(name) if whose.by_name else ()
    others = tuple(p for s in standing if s.name for p in _name_prefixes(s.name))

    unclear = 0

    def whose_archive(sid: str, meta: Dict[str, Any]) -> Optional[Tuple[str, Dict[str, Any]]]:
        nonlocal unclear
        owner = its_owner(sid, meta)
        said = _text(meta.get("username"))
        if owner is None:
            # Exactly this name, but an account whose name looks alike stands: it can be hers.
            unclear += not (_text(meta.get("user_scope_id")) or whose.by_name) and said == name \
                and not any(s.name == name for s in standing)
            return None
        # One that names another recorded end, by its owner or without one by the exact name, is
        # that end's.
        if owner:
            theirs = next((e for e in claims.others if _same_scope(e["scope"], owner)), None) \
                if not _same_scope(owner, scope) else None
        else:
            theirs = None if said == name else claims.named(said)
        return owner, theirs or entry

    def its_owner(sid: str, meta: Dict[str, Any]) -> Optional[str]:
        """The scope whose chat this is when it is the ended account's, "" for one without an
        owner, None for everybody else's."""
        owner, key = _text(meta.get("user_scope_id")), portable_name_key(sid)
        its_name, its_id = whose.name(meta.get("username")), bool(
            prefixes and key.startswith(prefixes))
        if owner.casefold() in whose.live:
            # The server gives a chat without an owner to the machine owner
            # (`SessionManager.claim_unscoped`). The name inside and the name in the id still
            # say whose it was.
            claimed = _same_scope(owner, standing[0].scope) and its_name and its_id
            return "" if claimed else None
        if _same_scope(owner, scope) or its_name:
            return owner
        # An id without an owner is only this account's when it is nobody's who stands: neither
        # by the name in the file nor by the id ("whatsapp_al_ice_1" begins like al's).
        if its_id and (owner or not (
                key.startswith(others) or whose.stands(meta.get("username")))):
            return owner
        return None
    noted = {m for e in [entry, *claims.others] for m in e.get("memories") or ()}

    def found_memories(end: Dict[str, Any], names: Set[str]) -> None:
        noted.update(names)                    # an id can have a second, older file of somebody else
        end["memories"] = sorted({*(end.get("memories") or ()), *names})
        _put(end)

    def may_be_mine(name: str) -> bool:
        return name not in noted and name.split(".ended-", 1)[1][:16] >= entry["at"]
    try:
        stuck = _set_chats_aside(whose_archive, found_memories, may_be_mine)
        left += stuck
        again = again or bool(stuck)
        if unclear:
            left.append(_left("messenger or mail chats", "another account answers to the same name"))
    except OSError as e:
        failed("the messenger and mail chats", e)
    try:
        stays, retry = _set_folders_aside(entry, _Folders(standing, name), word, login_may_run,
                                          claims)
        left += stays
        again = again or retry
    except OSError as e:
        failed("the account's folders", e)
    return left, again


def _finish(entry: Dict[str, Any], accounts: Optional[Iterable[Any]]) -> Dict[str, Any]:
    """The end of the access and of the name for one entry, under the lock. Stores and returns
    it; one whose data is to be deleted is `deleting` afterwards, for `_delete_data`."""
    entries = _load()
    stored = next((e for e in entries if e["id"] == entry["id"]), None)
    entry = stored or entry
    scope, name = entry["scope"], entry["name"]
    if entry["state"] == KEPT:
        return entry
    standing = _standing(accounts, scope)
    if standing and any(_same_scope(s.scope, scope) for s in standing[1:]):
        raise AccountEndError("the account still exists")
    left: List[Dict[str, str]] = []
    owner = _machine_owner()
    deleting = entry["choice"] == "delete" and not (scope and _is_the_owners(scope))
    if _same_scope(owner.scope, scope):
        left += _run_steps(scope, name, False)
        entry.update(state=ENDING if left else KEPT, left=left, name_freed=True)
        _put(entry)
        return entry
    again = False
    if scope:
        left += _run_steps(scope, name, deleting)
        left += _end_access(scope, standing or [owner])
        again = bool(left)
    shared = list(entry.get("shared") or [])        # what a standing account uses as well
    if standing is None:
        left.append(_left("what lies under the account's name",
                          "the list of accounts could not be read"))
        again = True
    elif not entry["name_freed"]:
        word = "ended" if scope else "previous"
        _adopt_moved(entry, entries, word)
        stays, retry = _free_name(entry, standing, word, "whatsapp" in _steps, entries)
        again = again or retry
        entry["name_freed"] = not retry
        if retry:
            left += stays
        else:                                  # kept apart: a later try does not look again
            shared = stays
    elif entry.get("in_place"):
        # Folders that stood because a standing account opened them; it can be gone by now.
        try:
            stays, retry = _set_folders_aside(
                entry, _Folders(standing, name), "ended" if scope else "previous",
                "whatsapp" in _steps, _Claims(entry, entries))
        except OSError as e:
            stays, retry = [_left("the account's folders", _why(e))], True
        shared = [r for r in shared if "users/" not in str(r.get("what"))]
        if retry:
            # The next try looks at everything under the name again: what could not be moved now is
            # in neither list, and what moved before a stop is found by its name alone.
            left, again, entry["name_freed"] = left + stays, True, False
        else:
            shared += stays
    entry.pop("by", None)                      # the row is gone; whoever comes next goes on
    if deleting:
        # Without the list of accounts nothing is removed: it says what is somebody else's too.
        entry.update(state=DELETING, left=left, shared=shared, listed=standing is not None)
        _put(entry)
        return entry
    entry.update(state=ENDING if again else KEPT, left=left, shared=shared)
    if not scope and not again and not entry["folders"] and not entry.get("memories"):
        _save([e for e in _load() if e["id"] != entry["id"]])
    else:
        _put(entry)
    return entry


_removing = threading.Lock()


def _delete_data(entry: Dict[str, Any], accounts: Optional[Iterable[Any]]) -> Dict[str, Any]:
    """Remove for good what a `deleting` entry's account stored, and the entry with it when
    nothing is left. Without `names_held`, because it takes as long as the files take: what is
    removed is found by the scope, or lies in folders whose names no account can get. Returns
    the entry; `left` says what remains."""
    from vaf.core.account_data import remove_account_data
    from vaf.core.secure_store import machine_lock
    if not entry.get("listed"):
        return entry
    access = list(entry["left"])               # of this run; the stored row may be another's
    # One at a time, here and over processes: what a removal found is known to the next one, and of
    # two ends with a common folder the last one sees that it is the last.
    path = _record_path()
    with _removing, machine_lock(path.with_name(f"{path.name}.removing.lock"), _LOCK_SECONDS) as held:
        if not held:
            return {**entry, "left": access + [_left("the data of the account",
                                                     "another deletion is running right now, or its "
                                                     "lock file cannot be used")]}
        with names_held():
            entries = _load()
            stored = next((e for e in entries if e["id"] == entry["id"]), None)
            if stored is None:                 # another request removed the rest meanwhile
                return {**entry, "left": []}
            entry, standing = stored, _standing(accounts, entry["scope"])
            if standing is None:
                entry["left"] = access + [_left("the data of the account",
                                                "the list of accounts could not be read")]
                _put(entry)
                return entry
        rows = remove_account_data(entry, standing, [e for e in entries if e["id"] != entry["id"]],
                                   accounts)
        with names_held():
            entries = _load()
            stored = next((e for e in entries if e["id"] == entry["id"]), None)
            if stored is None:
                return {**entry, "left": []}
            # What another account's end wrote into the entry meanwhile (`_Claims.give`,
            # `found_memories`).
            came = set(stored["folders"]) - set(entry["folders"])
            entry["folders"] = sorted({*entry["folders"], *came})
            memories = set(stored.get("memories") or ()) - set(entry.get("memories") or ())
            if memories:
                entry["memories"] = sorted({*(entry.get("memories") or ()), *memories})
            entry["left"] = access + [r for r in rows if not r.get("shared")] + [
                _left(f"the folder {f.partition('/')[2]}", "it was found only now")
                for f in sorted(came)]
            if memories:
                entry["left"].append(_left("the working memory of a chat", "it was found only now"))
            entry["another_ends"] = [r for r in rows if r.get("shared")]     # of this run alone
            if entry["left"]:
                _put(entry)
            else:
                _save([e for e in entries if e["id"] != entry["id"]])
    return entry


def _report(entry: Dict[str, Any]) -> Dict[str, Any]:
    """What `finish` answers. What a standing account uses as well is named, and does not make
    a deletion a partial one: it is not this account's alone."""
    left = _left_rows(entry)
    if entry["state"] != DELETING:
        return {"data": "kept", "left": left}
    return {"data": "partly_deleted" if entry["left"] else "deleted", "left": left}


def _left_rows(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What is left, with ``shared`` in a row about something a standing account uses as well:
    no other try changes that. In a finished end every row is one (`_free_name`)."""
    rows = [{**row, **({"shared": True} if entry["state"] == KEPT else {})}
            for row in entry.get("left") or []]
    return rows + [{**row, "shared": True} for key in ("shared", "another_ends")
                   for row in entry.get(key) or []]


class AccountEnd:
    """The end of one account, begun with `begin_account_end`."""

    def __init__(self, entry: Dict[str, Any]):
        self._entry = entry

    @property
    def id(self) -> str:
        """The id of the entry in `ended_accounts`."""
        return self._entry["id"]

    def withdraw(self) -> None:
        """The account row could not be removed: the record goes, nothing else happened."""
        with names_held():
            entries = _load()
            _save([e for e in entries if e["id"] != self.id])
        _begun.discard(self.id)

    def leave(self) -> None:
        """Whether the account row is gone cannot be told now. The record stays, and the next
        `resume_account_ends` finishes or withdraws it, also in this process."""
        _begun.discard(self.id)

    def finish(self, accounts: Optional[Iterable[Tuple[str, str]]] = None) -> Dict[str, Any]:
        """End the access and set the account's data aside. Call it after the account row is
        gone. ``accounts`` are the accounts that still stand, as (username, user_scope_id);
        without it the registered account directory is asked, and while that answers nothing,
        what lies under the name waits for `resume_account_ends`.

        ``{"data": "kept", "left": [{"what", "why"}]}``, a row with ``"file"`` when a stored file
        could not be read, with ``"shared": True`` for what a standing account uses as well. When the data was to be deleted, ``data`` is ``"deleted"``, or
        ``"partly_deleted"`` while something is left; the record stays then, and
        `resume_account_ends` and `delete_kept_data` try again. Blocks for as long as the
        files take. Never raises for a step that failed, only when the account still
        stands (then nothing was changed) or the record cannot be written."""
        accounts = None if accounts is None else list(accounts)
        self.end_access(accounts)
        return self.remove_data(accounts)

    def end_access(self, accounts: Optional[Iterable[Tuple[str, str]]] = None) -> None:
        """The first half of `finish`: everything but the removal of the data. For a caller that
        holds `names_held` around it and not around the removal, which can take minutes."""
        from vaf.core import revocation
        from vaf.core.tool_dispatch import _read_account_directory
        scope = self._entry["scope"]
        accounts = None if accounts is None else list(accounts)
        # Before the first change: a call for an account that stands must not end its access.
        there = [row["user_scope_id"] for row in _read_account_directory()] \
            if accounts is None else [s for _name, s in accounts]
        if any(_same_scope(s, scope) for s in there):
            raise AccountEndError("the account still exists")
        revocation.revoke_account(scope)
        try:
            with names_held():
                self._entry = _finish(self._entry, accounts)
        finally:
            _begun.discard(self.id)

    def remove_data(self, accounts: Optional[Iterable[Tuple[str, str]]] = None) -> Dict[str, Any]:
        """The second half of `finish`, and its answer. Nothing is removed when the data is kept."""
        if self._entry["state"] == DELETING:
            self._entry = _delete_data(self._entry, accounts)
        return _report(self._entry)


def begin_account_end(user_scope_id: Any, username: str,
                      delete_data: bool = False) -> AccountEnd:
    """Write down that this account is about to end, and touch nothing else. ``delete_data``
    is the choice about what the account stored: kept, or deleted for good. Raises
    `AccountEndError` when that cannot be written, and `OwnersData` for the machine owner's data
    with ``delete_data``: delete nothing then. Next remove the account
    row, then call ``finish()``, or ``withdraw()`` when the row could not be removed. A process
    that dies in between is finished by `resume_account_ends`, which leaves the record alone
    while this process lives and has done neither."""
    from vaf.core.browser_jar import _own_identity
    scope, name = _text(user_scope_id), _text(username)
    if not scope:
        raise AccountEndError("an account without a scope cannot be ended")
    if scope.casefold() == "default":          # what the stores call the machine owner's scope
        raise AccountEndError("this scope is the machine owner's, not an account's")
    pid, started = _own_identity()
    with names_held():
        _machine_owner()                       # an unreadable config is found out before, not after
        if delete_data and _is_the_owners(scope):
            raise OwnersData("this is the data of the machine owner")
        entry = next((e for e in _load() if e["state"] == ENDING
                      and _same_scope(e["scope"], scope) and e["name"] == name), None)
        # Two at once, and one of them chose to keep the data: kept data can still be deleted.
        keep = not delete_data or (entry is not None and entry["choice"] == "keep"
                                   and _in_progress(entry))
        entry = {**(entry or _new_entry(scope, name)), "by": {"pid": pid, "started": started},
                 "choice": "keep" if keep else "delete"}
        _put(entry)
        _begun.add(entry["id"])
        return AccountEnd(entry)


def ended_accounts() -> List[Dict[str, Any]]:
    """The deleted accounts whose data is kept, or whose end is not finished: ``id``, ``name``,
    ``at`` (UTC), ``state`` ("kept", "ending" or "deleting"), ``folders`` set aside, ``left``, and
    ``can_be_deleted``, which is false for the machine owner's data. An entry without a scope is
    what an account that ended without a record left under its name."""
    with names_held():
        owners = owners_scopes()
        return [{"id": e["id"], "name": e.get("name", ""), "at": e.get("at", ""),
                 "user_scope_id": e.get("scope", ""), "state": e.get("state", ENDING),
                 "folders": list(e.get("folders") or []),
                 "can_be_deleted": not any(_same_scope(e.get("scope"), s) for s in owners),
                 "left": _left_rows(e)} for e in _load()]


def delete_kept_data(entry_id: str) -> Dict[str, Any]:
    """Delete for good what the deleted account of one entry of `ended_accounts` stored, or try
    again what was left of it. Answers like `AccountEnd.finish`. Raises `NoSuchEnd` for an entry
    that is not there, `OwnersData` for the machine owner's data, and `AccountEndError` when
    the account still stands, when nobody can say which accounts stand, or when the record cannot
    be written; nothing was changed then. Who may ask is the application's question."""
    from vaf.core import revocation
    with names_held():
        entry = next((e for e in _load() if e["id"] == _text(entry_id)), None)
        if entry is None:
            raise NoSuchEnd("there is no kept data under this id")
        if entry["scope"] and _is_the_owners(entry["scope"]):
            raise OwnersData("this is the data of the machine owner")
        standing = _standing(None)
        if standing is None:
            raise AccountEndError("the list of accounts could not be read")
        if entry["scope"] and any(_same_scope(s.scope, entry["scope"]) for s in standing):
            raise AccountEndError("the account still exists")
        if entry["state"] == KEPT:
            # What the end left over then is a standing account's as well (`_free_name`); whether
            # it still is, `_finish` asks for the folders.
            entry.update(state=DELETING, left=[],
                         shared=[*entry["left"], *(entry.get("shared") or ())])
        entry["choice"] = "delete"
        _put(entry)
    if entry["scope"]:
        revocation.revoke_account(entry["scope"])
    with names_held():
        entry = _finish(entry, None)
    return _report(_delete_data(entry, None))


def forget_connections(entry: str) -> None:
    """Remove one entry of a connection list in the settings ("github_config_by_user > alice"),
    as `AccountEndError.entries` and a row of `left` name it: the entry of a deleted account
    whose passwords may be in a keyring that never answers again. Until then the entry is kept,
    because it is the only way to them; a password that is still in that keyring stays there and
    nothing in VAF names it any more. Raises `AccountEndError` for anything but an entry
    nobody who stands uses.

    NAMED BOUNDARY: not on the facade, like `free_the_name`: the lists are the settings of VAF's
    own connections."""
    from vaf.core.config import Config
    list_name, sep, who = _text(entry).partition(" > ")
    if not sep or not who or list_name not in _CONNECTION_LISTS:
        raise AccountEndError("this is not an entry of a list of connections")
    with names_held():
        standing = _standing(None)
        if standing is None:
            raise AccountEndError("the list of accounts could not be read")
        whose = _Whose("", "", standing)
        if whose.stands(who) or who.casefold() in whose.live or _is_the_owners(who) \
                or who.casefold() == "default":  # what the stores call the machine owner's scope
            raise AccountEndError("this connection belongs to an account that exists")
        with Config._locked():
            Config._read_config_file(last_good=False)
            config = Config.load()
            block = config.get(list_name)
            if not isinstance(block, dict) or who not in block:
                raise NoSuchEnd("this entry is not there any more")
            config[list_name] = {k: v for k, v in block.items() if k != who}
            Config.save(config)


def resume_account_ends() -> int:
    """Finish what a crash or an unreachable account store left unfinished, a deletion of the
    data included; kept data stays kept. An entry whose
    account still stands is withdrawn when the process that began it is gone: it died before the
    row was. While that process lives the row may still go, so the entry stays and counts. While
    the account directory answers nothing, nothing is decided. Call it when an application
    starts; returns how many entries are still unfinished."""
    if not os.path.lexists(_record_path()):
        return 0
    with names_held():
        waiting = [e for e in _load() if e["state"] != KEPT]
    unfinished = 0
    for entry in waiting:
        with names_held():
            standing = _standing(None)
            if standing is None:
                return len(waiting)
            if entry["scope"] and any(_same_scope(s.scope, entry["scope"]) for s in standing[1:]):
                # Read again: an attempt can have begun since the list above.
                entry = next((e for e in _load() if e["id"] == entry["id"]), None)
                if entry is not None and _in_progress(entry):
                    unfinished += 1
                elif entry is not None:
                    AccountEnd(entry).withdraw()
                continue
        if entry["scope"]:
            from vaf.core import revocation
            revocation.revoke_account(entry["scope"])
        with names_held():
            entry = _finish(entry, None)
        if entry["state"] == DELETING:
            entry = _delete_data(entry, None)
        unfinished += entry["state"] != KEPT and bool(entry["left"])
    return unfinished


def free_the_name(username: str, accounts: Iterable[Tuple[str, str]]) -> None:
    """Before an account of this name is created: nothing an earlier account left under it may
    be found by the new one. ``accounts`` are the accounts that stand, as (username,
    user_scope_id).

    An unfinished end of that name is finished as far as the name goes. What an account that
    ended without a record left is set aside as ``<name>.previous-<UTC time>`` and recorded
    without a scope; while something of it could not be moved, that record stays open and the
    next start or the next try goes on. Raises `NameReserved` for the name of a folder that is
    kept, `NameTaken` for a name that would share a file with another account (`_reduced`) or is
    one's (`NameStands`), and
    `AccountEndError` when something under the name can be neither moved nor left to a standing
    account; then the account must not be created. Hold `names_held` around this call and the
    storing of the new account, and take ``accounts`` inside it: otherwise somebody else's end
    or new name does not know this account yet when it looks at the folders.

    NAMED BOUNDARY: not on the facade. An application that ends its accounts through
    `begin_account_end` has their names freed by it; only an account store that deleted
    accounts before this module existed has older leftovers, and VAF's is the one known. The
    refusal of a name that would share a file is the other half; docs/EMBEDDING.md gives an
    application that names its accounts itself the rule, which is one comparison."""
    name = _text(username)
    if _ASIDE.search(name):
        raise NameReserved("this is the name of a folder kept for a deleted account")
    with names_held():
        entries = _load()
        standing = _standing(list(accounts)) or []
        live = {s.scope.casefold() for s in standing if s.scope}
        key = portable_name_key(name)
        _refuse_a_shared_name(name, standing, entries)
        problems: List[Dict[str, str]] = []
        for entry in entries:
            if entry["state"] == KEPT or entry["name_freed"] or entry["scope"].casefold() in live \
                    or portable_name_key(entry["name"]) != key:
                continue
            word = "ended" if entry["scope"] else "previous"
            _adopt_moved(entry, entries, word)
            stays, retry = _free_name(entry, standing, word, False, entries)
            entry["name_freed"] = not retry
            entry["left"], entry["shared"] = (stays, []) if retry else ([], stays)
            if entry["scope"] or retry or entry["folders"] or entry.get("memories"):
                if not entry["scope"] and not retry and entry["state"] == ENDING:
                    entry["state"] = KEPT               # its name was all there was to end
                _put(entry)
            else:
                AccountEnd(entry).withdraw()
            problems += stays if retry else []
        _refuse_with(problems)
        old = _new_entry("", name)
        folders = _Folders(standing, name)
        if any(folders.owner_of(path) is None
               for root, _file in _user_roots() for path in folders.candidates(root, name)):
            # Written before the first folder moves, so a crash leaves no folder unnamed.
            _put(old)
        stays, retry = _free_name(old, standing, "previous", False, _load())
        recorded = any(e["id"] == old["id"] for e in _load())
        if retry and recorded:
            old["left"] = stays                         # still ENDING, the name not freed
            _put(old)
        elif old["folders"] or old.get("memories"):
            old.update(state=KEPT, name_freed=True, left=stays)
            _put(old)
        elif recorded:
            AccountEnd(old).withdraw()
        _refuse_with((stays if retry else []) + _still_there(name))


def _refuse_with(problems: List[Dict[str, Any]]) -> None:
    if problems:
        raise AccountEndError(
            "; ".join(f"{p['what']}: {p['why']}" for p in problems[:3]),
            file=next((p["file"] for p in problems if p.get("file")), ""),
            entries=[entry for p in problems for entry in p.get("entries") or ()])


def _refuse_a_shared_name(name: str, standing: List[Standing],
                          entries: List[Dict[str, Any]]) -> None:
    """Two names whose reduced forms meet read one front office profile and one contact list. So
    a new one is refused next to an account that stands, "admin" (the machine owner's in every
    lane without a name) and an account whose data is kept. The deleted account's own name may
    be given again: what lay under it was set aside."""
    from vaf.core.config import is_local_admin_name
    key = portable_name_key(name)
    for s in standing:
        if s.name and portable_name_key(s.name) == key:
            # One that stands without a scope is a name the machine owner answers to.
            raise NameStands("an account of this name stands",
                             owner=s is standing[0] or not s.scope)
    forms = {portable_name_key(form) for form in _reduced(name)}
    others = [s.name for s in standing if s.name] + [
        e["name"] for e in entries if portable_name_key(e["name"]) != key]
    if any(is_local_admin_name(form, standing[0].name) for form in forms if form) or any(
            portable_name_key(form) in forms for other in others for form in _reduced(other)):
        raise NameTaken("another account's name differs only in signs that file names leave out")


def _still_there(name: str) -> List[Dict[str, str]]:
    """What a new account of this name would still open: its folder, or the one file that is
    looked up under a reduced form of the name. A link of a standing account can keep both."""
    left = []
    for root, shared_file in _user_roots():
        for form in _reduced(name) - {name}:
            if os.path.lexists(root / form / shared_file):
                left.append(_left(f"users/{form}", "another account's folder is linked to it"))
        try:
            there = os.path.lexists(root / name)
        except ValueError:
            there = True
        if there:
            left.append(_left(f"users/{name}", "another folder or account answers to this name"))
    return left
