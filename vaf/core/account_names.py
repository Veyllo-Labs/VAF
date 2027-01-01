# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a new account may be called, which folder a file kept by NAME belongs in, and the short
name an account's own folder and default chat get from its id (`account_key`).

An account name is a folder name: `users/<name>/` in both data roots, the WhatsApp login in it, a
part of messenger and mail chat ids. So a new one has to open one folder, and only its own, on
Linux, Windows and macOS. `check_account_name` is the one place that decides it; the account
store, the first-run setup, `vaf setup` and an application built on VAF ask it.

Two stores look one file up under a REDUCED form of the name (letters, digits, `_` and `-`):
`front_office.json` and the contacts saved by name. "al.ice" and "alice" have one such form. A
new name of that kind is refused, but accounts from before can stand side by side.
`own_folder` and `readable_folder` say where such an account's file is written and read: in the
folder of its own name, and an older file under the reduced form only while that form is this
account's alone. Whose a shared file is cannot be told from the file, so the account whose name
IS the reduced form keeps it, and nobody else reads it. No file is moved here. When an account
ends, its own folder goes with that file; a shared one that is nobody's by its name stays and is
marked (`SHARED_MARK`), so that no name that is left becomes its reader (`account_end.py`).

NAMED BOUNDARIES:
- While the account directory answers nothing, only the recorded ends and the folders can tell
  that somebody else has the form. A folder that holds nothing but these two files then counts
  as the older one of whoever asks: an account whose name is the form, and which has never had a
  chat or an identity stored, can have its instructions read by a name with more signs until
  the directory answers again. Remembering the last answer would not help the first call of a
  process, which is when a store is not up yet.
- The rule on invisible characters holds for new names only. `path_jail.portable_entry_name`
  keeps them, because `config.account_name_for_scope` asks it about accounts that exist: a
  stricter answer there would take the folder of their scheduled work away.
- The reduced form drops combining marks, so two Thai names that differ in nothing else count as
  one ("taken"). Older files lie under those forms.
- On macOS and Windows accounts from before that differ in capitals alone open one folder by
  their own names, so there the mark does not separate them either.
- Names that look alike with visible letters (a Cyrillic letter for a Latin one) are two names,
  each with its own folder. Refusing mixed scripts would refuse real names.

**The name made from the id.** An account's folder below ``VAF_Projects``, its default chat, its
``scope_`` name and its learning records are named after the first 8 characters of its id. Two
ids can begin alike (a time-ordered UUID does for a minute, a small number always), so
``account_folders.json`` says which account holds 8 such characters. The first that asks gets
them, every other one is named by its whole id. What an account held stays its own after it ended.

Where a file cannot tell, what is known does: the account with recorded chats holds the folder;
with chats of several nobody does, the folder stays as it is and only an administrator opens it.
While that cannot be looked up (a chat cannot be read, or nobody has one and the account directory
is down), nothing is decided: an id that is random keeps the short name unless another known
account begins like it, for any other one `account_key` raises `AccountFolderUndecided` and the
file jail has no root.

What an account stores meanwhile is no evidence. A chat started then says so in its record
(`ACCOUNT_MARK`) and counts like a chat that is not there; one started by an account that goes by
its whole id says that, and keeps the account out of the question for good. The default chat and
the learning records say whose they are, so they are found under either name (`own_part`). A
``scope_`` folder does not: while one with the short name lies there and nobody can say whose it
is, the account has no such name (`scope_folder`), and otherwise it gets one by its whole id and
stays with it.

NAMED BOUNDARIES of that name:
- Not on the facade. An application passes ``user_scope`` and gets the separation; the names of
  these folders are VAF's own.
- A folder nobody is known for (no chat, no record, no directory entry) goes to the first account
  that asks with its 8 characters. The machine owner's scopes, earlier ones included, are always
  known, so a folder called like one of them that no other account is known for is the owner's.
- When the file is lost, an account with a whole-id name is recognised by its project folder or by
  a chat that says so. One with neither counts like any other, and two with chats leave the short
  name to nobody.
- An id that is no UUID and has capitals, or a ``-`` among its first 8 characters, had folders of
  another spelling before. Those of the machine owner are found under it. Of any other account they
  stay where they are and only an administrator opens them; the file jail never let the account in.
- A UUID of version 4 is taken for a random one. An application that builds such ids itself so that
  they begin alike has them told apart by chats, by the directory and by the file like any other.
  While the directory or a chat cannot be read and nothing readable names the other account, the
  first of them that asks in a process can open the folder; that is not recorded and ends with the next look
  after everything can be read. What an account without a user name stored in ``scope_`` with the
  short name in that time goes to whoever has the short name then.
- The attachments of a machine owner whose id is stored in another spelling than `_Id`'s were kept
  under the lower-case name, apart from the chat's other files. They stay there; the chat's entries
  hold their full paths, and only learning such a document again asks for it to be attached anew.
- The default chat of an account that goes by its whole id, and had the short name for it before,
  cannot be recognised while its file is in use. The account gets another default chat for that
  time; both stay in its list.
- One chat that cannot be read keeps ids that are not random from a folder that exists already,
  until it can be read or is taken out of the store: it could be another account's.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, NamedTuple, Optional, Set, Tuple

from vaf.core.path_jail import PathEscape, portable_entry_name, portable_name_key

logger = logging.getLogger("vaf.core.account_names")

MIN_NAME_LEN = 2
MAX_NAME_LEN = 50           # the width of the column, and room for the suffix of a folder set aside
_MOST_RAW = 200             # what is longer is refused before anything looks at it

_OWNERS = "This user name is reserved for this machine's owner. Choose another user name."
_TAKEN = ("This user name is already taken; names that differ only in capitals, accents or "
          "similar letters count as the same. Choose another user name.")
_TOO_CLOSE = ("This user name is too close to the name of another account, or of a deleted one "
              "whose data is kept: names that differ only in dots, spaces or other signs share "
              "some files. Choose another user name.")


# What is wrong with the characters of a name: nothing in it that could be read out; a dot at an
# end or ``scope_`` at the beginning; a sign no folder name has or nobody can see; a name or a
# short form that Windows keeps for itself.
REASONS = ("letters", "ends", "sign", "windows")


class AccountNameRefused(ValueError):
    """A new account may not have this name. ``code`` is ``username_invalid`` (its length,
    ``params`` has ``min`` and ``max``), ``username_characters`` (``params`` has ``reason``, one of
    `REASONS`), ``username_reserved`` or ``username_taken``; ``message`` is an English sentence for
    the person who chose the name."""

    def __init__(self, code: str, message: str, params: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.params = dict(params or {})


class NoOwnFolder(ValueError):
    """Nothing can be stored under this name: it is no folder name on every system, and what is
    left of it is another account's folder too."""


def reduced_name(name: str, *, lower: bool = False) -> str:
    """The name without everything but letters, digits, `_` and `-`; "" when nothing is left."""
    form = "".join(c for c in str(name or "").strip() if c.isalnum() or c in "_-")
    return form.lower() if lower else form


def reduced_forms(name: str) -> Set[str]:
    """The folder names the two stores made of an account name."""
    return {form for form in (reduced_name(name), reduced_name(name, lower=True)) if form}


# ── A new name ────────────────────────────────────────────────────────────────

def check_account_name(name: str, accounts: Iterable[Tuple[str, str]], *,
                       first_admin: bool = False) -> str:
    """The name to store for a new account, trimmed and in composed Unicode form, or
    `AccountNameRefused`. ``accounts`` are the accounts that stand, as (name, user_scope_id).
    Names of deleted accounts whose data is kept count as well; when their list cannot be read
    this raises `AccountEndError` with ``file``.

    ``first_admin`` is the set-up of the machine owner's own account: the names that are reserved
    for the owner are allowed, the name in the settings also when a new account could not have
    it, and only a twin of another account is refused."""
    cleaned = check_name_shape(name, first_admin=first_admin)
    accounts = [(str(n or ""), str(s or "")) for n, s in accounts]
    if first_admin:
        from vaf.core.account_end import _OWNER_LEGACY_FOLDER
        key = portable_name_key(cleaned)
        if key == portable_name_key(_OWNER_LEGACY_FOLDER) and not _is_the_recorded_owner(cleaned):
            raise AccountNameRefused("username_reserved",
                                     "This user name is reserved. Choose another user name.")
        if any(portable_name_key(other) == key for other, _scope in accounts):
            raise AccountNameRefused("username_taken", _TAKEN)
        return cleaned
    from vaf.core import account_end
    refuse_a_name_in_use(cleaned, account_end._standing(accounts) or [], account_end._load())
    return cleaned


def _is_the_recorded_owner(name: str) -> bool:
    from vaf.core.config import get_local_admin_username
    return name == get_local_admin_username()


def check_name_shape(name: str, *, first_admin: bool = False) -> str:
    """The rules that need no other account: the length and the characters."""
    raw = str(name or "")
    wanted = {"min": MIN_NAME_LEN, "max": MAX_NAME_LEN}
    length = AccountNameRefused(
        "username_invalid", f"A user name needs {MIN_NAME_LEN} to {MAX_NAME_LEN} characters.", wanted)
    if len(raw) > _MOST_RAW:
        raise length
    trimmed = raw.strip()
    # The data under the recorded name is this person's, whatever the name looks like.
    recorded = first_admin and _is_the_recorded_owner(trimmed)
    # Composed instead of refused: a name pasted from macOS arrives decomposed, and nothing on
    # the screen would tell the person what is wrong with it.
    cleaned = trimmed if recorded else unicodedata.normalize("NFC", trimmed)
    if not MIN_NAME_LEN <= len(cleaned) <= MAX_NAME_LEN:
        raise length
    if not recorded:
        why = _why_unusable(cleaned)
        if why:
            reason, said = why
            raise AccountNameRefused(
                "username_characters",
                f"This user name cannot be used, because VAF creates folders with it: it {said}. "
                "Choose another user name.", {"reason": reason})
    return cleaned


def _portable(name: str) -> bool:
    try:
        return portable_entry_name(name) == name
    except ValueError:          # PathEscape, and the encoding of half a surrogate pair
        return False


def _why_unusable(name: str) -> Optional[Tuple[str, str]]:
    """What is wrong with the characters of a name, one of `REASONS` and the words for it, or
    None. `portable_entry_name` decides about every folder rule; the cause is only looked for
    once it said no."""
    from vaf.core.terminal_text import unseen
    if any("\ud800" <= ch <= "\udfff" for ch in name):
        return "sign", "contains half a character"
    if any(unseen(ch) for ch in name):
        return "sign", "must not contain a character nobody can see"
    if not any(ch.isalnum() for ch in name):
        return "letters", "needs at least one letter or digit"
    if portable_name_key(name).startswith("scope_"):
        return "ends", "must not begin with scope_"
    if _portable(name):
        return None
    if name.startswith(".") or name.endswith("."):
        return "ends", "must not begin or end with a dot"
    sign = next((ch for ch in name if not unicodedata.combining(ch)
                 and not _portable(f"a{ch}b")), None)
    if sign is not None:
        return "sign", (f"must not contain {sign}" if sign.isprintable()
                        else "must not contain a control character")
    if re.search(r"~[0-9]", name):
        return "windows", ("must not contain ~ followed by a digit, the short form Windows gives "
                           "long names")
    return "windows", "is a name that Windows reserves"


def refuse_a_name_in_use(name: str, standing: list, entries: list) -> None:
    """`AccountNameRefused` for a name that is reserved, an account's, or would share a file with
    one. ``standing`` is `account_end._standing`'s list, the machine owner first; ``entries``
    are the recorded ends. A deleted account's own name may be given again: what lay under it is
    set aside. `account_end.free_the_name` asks this again under its lock, where no other name
    can come in between."""
    from vaf.core import account_end
    from vaf.core.config import is_local_admin_name
    owner = standing[0].name if standing else None
    key = portable_name_key(name)
    if is_local_admin_name(name, owner):
        raise AccountNameRefused("username_reserved", _OWNERS)
    if key == portable_name_key(account_end._OWNER_LEGACY_FOLDER):
        raise AccountNameRefused("username_reserved",
                                 "This user name is reserved. Choose another user name.")
    if account_end._ASIDE.search(name):
        raise AccountNameRefused("username_reserved",
                                 "This user name belongs to the kept data of a deleted account. "
                                 "Choose another user name.")
    for s in standing:
        if s.name and portable_name_key(s.name) == key:
            # One that stands without a scope is a name the machine owner answers to.
            raise (AccountNameRefused("username_taken", _TAKEN) if s.scope
                   else AccountNameRefused("username_reserved", _OWNERS))
    others = [s.name for s in standing if s.name] + [
        e["name"] for e in entries if portable_name_key(e["name"]) != key]
    forms = _form_keys(name)
    if any(is_local_admin_name(form, owner) for form in forms) or any(
            forms & _form_keys(other) for other in others):
        raise AccountNameRefused("username_taken", _TOO_CLOSE)


def _form_keys(name: str) -> Set[str]:
    return {portable_name_key(form) for form in reduced_forms(name)}


# ── Whose file it is ──────────────────────────────────────────────────────────

_told: Set[str] = set()

# An empty file in a reduced folder that two accounts could have written into, one of which ended.
SHARED_MARK = "of-more-than-one-account"
# What a file manager leaves in a folder it was shown, which says nothing about whose it is.
_LEFT_BY_THE_SYSTEM = frozenset({".ds_store", "thumbs.db", "desktop.ini", ".directory"})


def own_folder(root: Path, name: str, file: str = "", *, lower: bool = False) -> Path:
    """The folder under ``root`` where this account's ``file`` is written, or `NoOwnFolder`. The
    folder of the reduced form for a name that needs no reducing, else the one of the name
    itself; where that is no folder name on every system, the reduced one while it is this
    account's alone. ``lower``: the store has always written the reduced form in small letters,
    and a name that differs in nothing else goes on there, unless its file already lies under the
    name itself."""
    name = str(name or "").strip()
    form = reduced_name(name, lower=lower)
    if form and form == name:
        return root / form
    only_the_case = form and form == name.lower() and not (
        file and os.path.lexists(root / name / file))
    if _portable(name) and not (only_the_case and _only_ours(form, name)):
        return root / name
    if form and _only_ours(form, name):
        return root / form
    raise NoOwnFolder("this account's name is no folder name on every system, and what is left "
                      "of it is another account's folder")


def readable_folder(root: Path, name: str, file: str, *, lower: bool = False) -> Optional[Path]:
    """The folder under ``root`` this account's ``file`` is read from, or None when there is none
    that is certainly its own."""
    name = str(name or "").strip()
    form = reduced_name(name, lower=lower)
    if form and form == name:
        return root / form
    if _portable(name) and os.path.lexists(root / name / file):
        return root / name
    return older_folder(root, name, file, lower=lower)


def older_folder(root: Path, name: str, file: str, *, lower: bool = False,
                 entries: Tuple[str, ...] = ()) -> Optional[Path]:
    """The folder of the reduced form, when ``file`` (or one of ``entries``) lies in it and it is
    this account's alone."""
    form = reduced_name(name, lower=lower)
    if not form or not any(os.path.lexists(root / form / entry) for entry in (file, *entries)):
        return None
    if form == str(name or "").strip() or _only_ours(form, name):
        return root / form
    if form not in _told:
        _told.add(form)
        logger.warning("%s in the folder users/%s is not used for an account whose name only "
                       "looks like it: whose it is cannot be told", file, form)
    return None


def doubtful_folder(root: Path, name: str, file: str, *, lower: bool = False) -> Optional[Path]:
    """The folder of the reduced form, when ``file`` lies in it and could have been this
    account's as well as another one's: the case in which `older_folder` answers None."""
    name = str(name or "").strip()
    form = reduced_name(name, lower=lower)
    if not form or form == name or not os.path.lexists(root / form / file) or _only_ours(form, name):
        return None
    return root / form


def _only_ours(form: str, name: str, *, same: Iterable[str] = (),
               accounts: Iterable[Tuple[str, str]] = ()) -> bool:
    """Whether no other name has this reduced form: no account's that stands, the machine
    owner's present and former ones and "admin", no recorded end's, and no folder's. A name that
    IS the form but for capitals ("Alice") only gives way to one that is it as well. ``same``
    are other names of the same person, ``accounts`` what the caller knows beyond the directory.
    A list that cannot be read means no. A directory that does not answer leaves the folders:
    somebody whose folder is the reduced one has more in it than these two files."""
    from vaf.core import account_end
    name = str(name or "").strip()
    mine, key = {name, *same}, portable_name_key(form)
    try:
        standing = account_end._standing(list(accounts)) or []
        ended = {e["name"] for e in account_end._load()}
    except (account_end.AccountEndError, OSError):
        return False
    # One without a scope is a name the machine owner answers to.
    owner = standing[0].scope if standing else ""
    people = [("admin", owner)] + [(s.name, s.scope or owner) for s in standing if s.name]
    if name not in {n for n, _who in people}:
        # A spelling no account has ("ALICE" for alice) means the one account it can mean.
        meant = [(n, who) for n, who in people if portable_name_key(n) == portable_name_key(name)]
        if len({who for _n, who in meant}) == 1:
            mine |= {n for n, _who in meant}
    me = {who for n, who in people if n in mine}
    others = {n for n, who in people if who not in me} | (ended - mine)
    is_the_form = portable_name_key(name) == key
    if any(portable_name_key(other) == key or not is_the_form and key in _form_keys(other)
           for other in others):
        return False
    try:
        return not any(_somebody_elses(root, key, mine, is_the_form)
                       for root, _file in account_end._user_roots())
    except OSError:
        return False


def _somebody_elses(root: Path, key: str, mine: Set[str], is_the_form: bool) -> bool:
    """Whether `users/` holds a folder of another name with this reduced form."""
    from vaf.core.account_end import _entries
    mine = {unicodedata.normalize("NFC", name) for name in mine}
    for entry in _entries(root):
        if unicodedata.normalize("NFC", entry) in mine or key not in _form_keys(entry):
            continue
        if portable_name_key(entry) != key:
            if is_the_form:
                continue
            return True
        # The reduced folder itself: only the two stores write into it.
        if any(not inner.startswith("front_office") and inner != "contacts.json"
               and inner.lower() not in _LEFT_BY_THE_SYSTEM for inner in _entries(root / entry)):
            return True
    return False


# ── The name made from the id ─────────────────────────────────────────────────

# The format tag of the file; one without it is set aside and built again.
FOLDERS_FORMAT = "account-folders-1-03df60"
SHORT_LEN = 8
#: What an account's folder below ``VAF_Projects`` can be called when its id is a UUID.
ACCOUNT_FOLDER = re.compile(r"[0-9a-f]{8}|[0-9a-f]{32}")

_LOCK_SECONDS = 10
# How long an answer that could not be recorded counts before the evidence is looked at again.
_ASK_AGAIN_SECONDS = 30.0
# How much is known of an account: its chats; that it stands, ended or stored something; that it
# is one of the machine owner's scopes, which an installation has without anybody using it.
_CHATS, _KNOWN, _OWNERS_OWN = 2, 1, 0


class AccountFolderUndecided(PathEscape):
    """Whose folder the account's short name is cannot be said now. The text is for the person
    who wanted to open or save something."""


class _Id(NamedTuple):
    id: str             # one spelling per account: a UUID in its canonical form
    short: str          # "" when the first characters are no folder name
    long: str
    random: bool        # a UUID of version 4, which no other account's begins like


def _id_of(scope: Any) -> _Id:
    text = str(scope or "").strip()
    try:
        u = uuid.UUID(text)
        return _Id(str(u), u.hex[:SHORT_LEN], u.hex, u.version == 4)
    except ValueError:
        pass
    short = text.replace("-", "").lower()[:SHORT_LEN]
    return _Id(text.casefold(), short if _portable(short) else "",
               hashlib.sha256(text.casefold().encode("utf-8", "surrogatepass")).hexdigest()[:32],
               False)


_folders_lock = threading.RLock()
# By the path of the file, so another home has nothing of this one's.
_read: Dict[str, Tuple[Any, Dict[str, str]]] = {}          # what the file said: (stamp, holders)
_unsaved: Dict[str, Dict[str, str]] = {}                   # decided here, and not written
# (file, id, whether it was to be taken) -> (until when it counts, the file it was said beside,
# the name or None)
_for_now: Dict[Tuple[str, str, bool], Tuple[float, Any, Optional[str]]] = {}
# a chat's file -> (stamp, its owner, its `ACCOUNT_MARK`)
_chat_owners: Dict[str, Tuple[Tuple[int, int], str, str]] = {}

#: In the metadata of a chat whose account did not have the short name when it was started, and why.
ACCOUNT_MARK = "account_folder"
UNDECIDED, WHOLE_ID = "undecided", "whole id"


def _folders_path() -> Path:
    from vaf.core.platform import Platform
    return Platform.data_dir() / "account_folders.json"


def account_key(scope: Any, *, claim: bool = True) -> str:
    """The name of this account's own folder below ``VAF_Projects``, and the part of every other
    name made from its id: the first 8 characters of the id when this account holds them,
    otherwise all 32 hex digits (for text that is no UUID the first 32 of its SHA-256). Never the
    name of another account. Raises `AccountFolderUndecided` while that cannot be said, and
    ValueError without an id.

    ``claim=False`` only asks: a name nobody has used is answered and not taken."""
    me = _id_of(scope)
    name = _key_of(me, claim)
    return _owners_spelling(me, _is_project_folder) if name == me.short else name


def _key_of(me: _Id, claim: bool = True) -> str:
    """`account_key`, always in the spelling of `_Id`."""
    if not me.id:
        raise ValueError("no account id")
    if not me.short:
        return me.long
    path = _folders_path()
    holders = _holders_now(path)
    if holders is None or me.short not in holders:
        return _decide(path, me, claim)
    return me.short if holders[me.short] == me.id else me.long


def _owners_spelling(me: _Id, lies_there: Callable[[str], bool]) -> str:
    """The short name, or for the machine owner the first 8 characters of the id as it is stored,
    capitals and ``-`` included, when something lies there: older versions named it like that."""
    from vaf.core.config import former_owner_scopes, get_local_admin_scope_id
    for scope in (get_local_admin_scope_id(), *former_owner_scopes()):
        as_stored = str(scope)[:SHORT_LEN]
        if as_stored != me.short and _id_of(scope).id == me.id and _portable(as_stored) \
                and lies_there(as_stored):
            return as_stored
    return me.short


def look_up_the_folders() -> bool:
    """Have `account_folders.json` built now when it is missing, so the first look at every
    stored chat does not happen in a request. True when it is there. Reads from the disk: not
    for an event loop."""
    from vaf.core.config import get_local_admin_scope_id
    path = _folders_path()
    try:
        account_key(get_local_admin_scope_id(), claim=False)
    except AccountFolderUndecided:
        pass
    return _holders_now(path) is not None


def account_parts(scope: Any) -> Tuple[str, ...]:
    """Every part made from this id that the name of something of this account can have."""
    me = _id_of(scope)
    return tuple(part for part in (me.short, me.long) if part and me.id)


def own_part(scope: Any, lies_there: Callable[[str], bool], is_mine: Callable[[str], bool]) -> str:
    """The part made from the id in the name of something that says itself whose it is (a default
    chat, a learning record). `account_key`'s, unless it lies under the other one already: the
    short name was used before several accounts began like it, and the whole id is used while the
    short name is undecided. Both functions get such a part; ``is_mine`` is only asked about one
    that lies there."""
    me = _id_of(scope)
    try:
        key = _key_of(me)
    except AccountFolderUndecided:
        key = ""
    if not me.short or me.short == key and not lies_there(me.long):
        return _owners_spelling(me, lies_there) if key == me.short else me.long
    if lies_there(me.short) and is_mine(me.short):
        return me.short
    return me.long if lies_there(me.long) or key != me.short else key


def scope_folder(scope: Any) -> str:
    """The name an account without a user name has in the stores kept by name: ``scope_`` and the
    part made from its id. Nothing in such a folder says whose it is, so while the short name is
    undecided and lies there, this raises `AccountFolderUndecided`; otherwise the account gets its
    folder by the whole id then, and keeps it."""
    from vaf.core.account_end import _user_roots
    me = _id_of(scope)
    roots = [root for root, _file in _user_roots()]

    def lies_there(part: str) -> bool:
        return any(_lies_there(root / f"scope_{part}") for root in roots)
    try:
        key = _key_of(me)
    except AccountFolderUndecided:
        if not lies_there(me.long):
            if lies_there(me.short):
                raise
            try:
                (roots[0] / f"scope_{me.long}").mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise AccountFolderUndecided(_UNDECIDED) from e
        key = me.long
    return "scope_" + (me.long if key == me.long or lies_there(me.long) else me.short)


def mark_for_a_new_chat(scope: Any) -> str:
    """What a chat started now says in `ACCOUNT_MARK` about its account; "" when the account has
    the short name, or could not have it. A short name it has only for now is undecided too."""
    me = _id_of(scope)
    if not me.short:
        return ""
    try:
        if _key_of(me, claim=False) == me.long:
            return WHOLE_ID
    except AccountFolderUndecided:
        return UNDECIDED
    path = _folders_path()
    for_now = (str(path), me.id, False) in _for_now and me.short not in (_holders_now(path) or {})
    return UNDECIDED if for_now else ""


def _stamp(path: Path) -> Any:
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size, st.st_ino


def _stamp_or_none(path: Path) -> Any:
    try:
        return _stamp(path)
    except OSError:
        return None


def _holders_now(path: Path) -> Optional[Dict[str, str]]:
    """What the file says, from memory while it is the same file; None when it has to be looked
    at under the lock."""
    try:
        stamp, holders = _read[str(path)]
        return holders if stamp == _stamp(path) else None
    except (KeyError, OSError):
        return None


def _read_holders(path: Path) -> Optional[Dict[str, str]]:
    """The file's holders, or None when there is no file (any more): one that is damaged is set
    aside. An OSError means that it is there and cannot be read now."""
    from vaf.core.secure_store import read_past_a_writer, set_aside
    try:
        stamp = _stamp(path)
        raw = read_past_a_writer(path)
    except FileNotFoundError:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        if data["format"] != FOLDERS_FORMAT:
            raise ValueError("another format")
        holders = data["holders"]
        if not isinstance(holders, dict) or not all(isinstance(who, str) and short and (not who or _id_of(who).short == short)
                   for short, who in holders.items()):
            raise ValueError("an entry that cannot be")
    except (ValueError, KeyError, TypeError, AttributeError):
        try:
            aside = set_aside(path, "damaged").name
        except OSError:
            aside = ""
        logger.warning("%s cannot be used and is built again%s", path.name,
                       f"; the file is kept as {aside}" if aside else "")
        return None
    _read[str(path)] = (stamp, holders)
    return holders


_UNDECIDED = ("This account's own folder cannot be opened now, because VAF cannot check whose it "
              "is. Try again later. The log says what could not be read.")


def _decide(path: Path, me: _Id, claim: bool) -> str:
    """`account_key` for 8 characters nobody is recorded for, one caller at a time."""
    from vaf.core.secure_store import machine_lock
    with _folders_lock:
        beside = _stamp_or_none(path)
        until, said_beside, name = _for_now.get((str(path), me.id, claim), (0.0, None, None))
        if until <= time.monotonic() or said_beside != beside:
            with machine_lock(path.with_name(path.name + ".lock"), timeout=_LOCK_SECONDS) as held:
                name, recorded = _look(path, me, claim, held)
            _for_now.pop((str(path), me.id, claim), None)
            if not recorded:
                _for_now[(str(path), me.id, claim)] = (
                    time.monotonic() + _ASK_AGAIN_SECONDS, _stamp_or_none(path), name)
        if name is None:
            raise AccountFolderUndecided(_UNDECIDED)
        return name


def _look(path: Path, me: _Id, claim: bool, held: bool) -> Tuple[Optional[str], bool]:
    """(the name, or None while it is undecided; whether that answer stays). Stops at the first
    thing that says it: the file, what lies under the whole id, what is known of the accounts,
    and last the order of asking."""
    # A file that is gone says nothing any more; what this process knows from it still holds.
    known = {**_read.get(str(path), (None, {}))[1], **_unsaved.get(str(path), {})}
    there: Optional[Dict[str, str]] = {}
    readable = True
    try:
        there = _read_holders(path)
    except OSError as e:
        from vaf.core.path_jail import describe_error
        logger.warning("%s cannot be read now: %s", path.name, describe_error(e, log=False))
        readable = False
    holders = {**known, **(there or {})}
    if me.short in holders and there is not None and me.short in there:
        return (me.short if there[me.short] == me.id else me.long), True
    used = _in_use(me.short)
    evidence = _gather() if there is None or used else None
    if evidence is not None and evidence.unreadable and not evidence.out_of_reach:
        _say_what_is_unread(evidence)
    found: Dict[str, str] = {}
    if evidence is not None:
        found = {short: who for short in evidence.people if short not in holders
                 and (who := _holder(short, evidence)) is not None}
        _say_whose_nobody_is(found)
    found = {**{short: who for short, who in known.items() if short not in (there or {})}, **found}
    out_of_reach = evidence is not None and bool(evidence.out_of_reach)
    may_write = held and readable and not out_of_reach
    by_order = ""
    sure = evidence is None or not (evidence.out_of_reach or used and evidence.unreadable)
    if me.short not in {**holders, **found}:
        if _is_project_folder(me.long) or evidence is not None and me.id in evidence.apart:
            return me.long, _save(path, holders, found, may_write, there is None)
        if not sure and (not _vouched_for(me) or _others(me, evidence) or _given_to_another(path, me)):
            _save(path, holders, found, may_write, there is None)
            return _undecided(me, evidence.why())
        if not claim:
            return me.short, _save(path, holders, found, may_write, there is None) and sure
        found[me.short], by_order = me.id, me.short
        if used and not (evidence and evidence.people.get(me.short)):
            logger.warning("VAF_Projects/%s was there already, and no chat and no account says whose "
                           "it is. The first account that asked for it has it now.", me.short)
    name = me.short if {**holders, **found}[me.short] == me.id else me.long
    sure_here = not by_order or sure and _vouched_for(me)
    if _save(path, holders, found, may_write and (sure or not by_order), there is None, "" if sure_here else by_order):
        return name, True
    if by_order and not _vouched_for(me):
        # Another process cannot see who asked first here. The whole id is nobody else's.
        return _undecided(me, f"{path.name} cannot be written") if used else (me.long, False)
    return name, False


def _given_to_another(path: Path, me: _Id) -> bool:
    """Whether this process gave the short name to another account without recording it."""
    return any(file == str(path) and who != me.id and taken and name == me.short
               for (file, who, taken), (_until, _beside, name) in list(_for_now.items()))


_said_unread: Set[str] = set()


def _say_what_is_unread(evidence: _Evidence) -> None:
    """Once per process and file: no folder in use is recorded while a chat cannot be read, so each
    new process reads all chats again."""
    first = str(evidence.unreadable[0])
    if first not in _said_unread:
        _said_unread.add(first)
        logger.warning("%s. Until they can be read, or are moved out of the sessions folder, every new "
                       "VAF process reads all chats once more to see whose folder is whose.", evidence.why())


def _undecided(me: _Id, why: str) -> Tuple[None, bool]:
    logger.warning("Whose folder VAF_Projects/%s is cannot be said now (%s). Until then an account "
                   "whose id begins like that has no project folder.", me.short, why)
    return None, False


def _vouched_for(me: _Id) -> bool:
    """Whether the short name is this account's without a look at the others: no other id begins
    like a random one, and the machine owner may open every folder."""
    from vaf.core.config import former_owner_scopes, get_local_admin_scope_id
    return me.random or me.id in {_id_of(s).id for s in
                                  (get_local_admin_scope_id(), *former_owner_scopes())}


def folder_shared_before(scope: Any) -> str:
    """The name of the folder below ``VAF_Projects`` that is called like the beginning of this
    account's id and belongs to nobody, because several accounts have used it; "" without one.
    Files of this account can lie in it."""
    me = _id_of(scope)
    holders = _holders_now(_folders_path()) or {}
    return me.short if holders.get(me.short) == "" and _in_use(me.short) else ""


def _say_whose_nobody_is(found: Dict[str, str]) -> None:
    for short in sorted(short for short, who in found.items() if not who and _in_use(short)):
        logger.warning("More than one account has used VAF_Projects/%s. It stays as it is and "
                       "only an administrator opens it; each of these accounts gets a folder of "
                       "its own.", short)


def _save(path: Path, holders: Dict[str, str], found: Dict[str, str], may_write: bool,
          missing: bool, unsure: str = "") -> bool:
    """Write the file with what was ``found`` added, and also when there is none yet; True when
    it holds all of it. What cannot be written counts for this process, except for the short name
    that is ``unsure``."""
    from vaf.core.path_jail import describe_error
    from vaf.core.secure_store import atomic_write_bytes
    if not found and not missing:
        return True
    here = {short: who for short, who in found.items() if short != unsure}
    if not may_write:
        _unsaved.setdefault(str(path), {}).update(here)
        return False
    everything = {**holders, **found}
    try:
        atomic_write_bytes(path, json.dumps({"format": FOLDERS_FORMAT, "holders": everything},
                                            indent=1, sort_keys=True).encode("utf-8"))
    except OSError as e:
        logger.warning("%s cannot be written (%s); what it would say counts for this run only",
                       path.name, describe_error(e, log=False))
        _unsaved.setdefault(str(path), {}).update(here)
        return False
    _read[str(path)] = (_stamp(path), everything)
    _unsaved.pop(str(path), None)
    return True


def _lies_there(path: Path) -> bool:
    try:
        os.lstat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True             # it cannot be looked at, so it is not nothing


def _is_project_folder(name: str) -> bool:
    """Under a whole id it says that the account was told apart before: it is only ever made once
    that was decided. A default chat or a ``scope_`` folder can be from a time when it was not."""
    from vaf.core.data_stores import projects_dir
    return _lies_there(projects_dir() / name)


def _in_use(name: str) -> bool:
    """Whether something lies under this short name made from an id."""
    from vaf.core.account_end import _user_roots
    from vaf.core.session import DEFAULT_CHAT, default_sessions_dir, session_file_paths
    chats = session_file_paths(default_sessions_dir(), DEFAULT_CHAT + name)
    return (_is_project_folder(name)
            or any(_lies_there(root / f"scope_{name}") for root, _file in _user_roots())
            or any(map(_lies_there, chats)))


class _Evidence:
    """What is known of the accounts: for 8 characters, each id that begins with them and how
    much is known of it (`_CHATS`, `_KNOWN`, `_OWNERS_OWN`). ``apart``: ids a chat says of that they
    go by the whole id. ``out_of_reach``: the account directory or the list of deleted accounts
    cannot be read now, so somebody without a chat can be missing. ``unreadable``: chats nobody can
    say the owner of."""

    def __init__(self) -> None:
        self.people: Dict[str, Dict[str, int]] = {}
        self.apart: Set[str] = set()
        self.out_of_reach = ""
        self.unreadable: list = []

    def add(self, scope: Any, weight: int) -> None:
        who = _id_of(scope)
        if who.short:
            ids = self.people.setdefault(who.short, {})
            ids[who.id] = max(weight, ids.get(who.id, weight))

    def add_chat(self, scope: Any, mark: str) -> None:
        self.add(scope, _KNOWN if mark else _CHATS)
        if mark == WHOLE_ID:
            self.apart.add(_id_of(scope).id)

    def why(self) -> str:
        return self.out_of_reach or (f"{len(self.unreadable)} chat file(s) cannot be read, "
                                     f"{self.unreadable[0]!a} among them")


def _gather() -> _Evidence:
    from vaf.core.account_end import AccountEndError, ended_scopes
    from vaf.core.config import former_owner_scopes, get_local_admin_scope_id
    from vaf.core.tool_dispatch import AccountDirectoryUnread, _read_account_directory
    evidence = _Evidence()
    for scope in (get_local_admin_scope_id(), *former_owner_scopes()):
        evidence.add(scope, _OWNERS_OWN)
    for scope in _stored_scopes():
        evidence.add(scope, _KNOWN)
    try:
        for scope in [row["user_scope_id"] for row in _read_account_directory(strict=True)]:
            evidence.add(scope, _KNOWN)
        for scope in ended_scopes():
            evidence.add(scope, _KNOWN)
    except AccountDirectoryUnread:
        evidence.out_of_reach = "the list of accounts cannot be read"
    except AccountEndError as e:
        evidence.out_of_reach = str(e)
    _look_at_the_chats(evidence)
    return evidence


def _stored_scopes() -> Iterable[str]:
    """The accounts that have an entry of their own in a store kept by scope."""
    from vaf.core.data_stores import STORES, roots
    named = roots()
    for store in STORES:
        if store.account != "scope" or store.root == "projects":
            continue
        try:
            names = os.listdir(named[store.root] / store.pattern)
        except OSError:
            continue
        yield from (found.group(0) for name in names if (found := _UUID_NAME.match(name)))


_CHAT_FILE = re.compile(r"[^.].*\.json(?:\.gz)?")
_UUID_NAME = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?=\.|$)")


def _look_at_the_chats(evidence: _Evidence) -> None:
    """Every stored chat's owner; an archived one's by the folder it lies in. Only the accounts that
    say in a chat who they are count: one without an owner lies beside the accounts' folders."""
    from vaf.core.session import default_sessions_dir
    base = default_sessions_dir()
    try:
        with os.scandir(base) as entries:
            files = [e for e in entries if _CHAT_FILE.fullmatch(e.name)]
        try:
            archived = os.listdir(base / "archive")
        except (FileNotFoundError, NotADirectoryError):
            archived = []
    except FileNotFoundError:
        return
    except OSError:
        evidence.unreadable.append(base.name)
        return
    for name in archived:
        if _UUID_NAME.fullmatch(name):
            _look_at_the_archive(evidence, name, base / "archive" / name)
    # A deleted chat can come back, and its files still lie in its account's folder.
    from vaf.core.deleted_chats import entry_folders
    for name, folder in entry_folders(base):
        if _UUID_NAME.fullmatch(name):
            _look_at_the_archive(evidence, name, folder, "trash")
    for entry in files:
        try:
            evidence.add_chat(*_chat_owner(entry.path))
        except FileNotFoundError:
            continue
        except Exception:                                                 # noqa: BLE001
            evidence.unreadable.append(entry.name)
    if not evidence.unreadable and not evidence.out_of_reach:
        _chat_owners.clear()            # kept only for the next look at a store that is not whole


def _look_at_the_archive(evidence: _Evidence, scope: str, folder: Path, kind: str = "archive") -> None:
    """A folder alone says nothing: it stays when its last chat was deleted."""
    try:
        with os.scandir(folder) as entries:
            files = [e for e in entries if _CHAT_FILE.fullmatch(e.name)]
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError:
        evidence.unreadable.append(f"{kind}/{scope}")
        return
    for entry in files:
        try:
            mark = _chat_owner(entry.path)[1]
        except FileNotFoundError:
            continue
        except Exception:                                                 # noqa: BLE001
            evidence.add(scope, _KNOWN)     # the folder says whose it is, and nothing its mark
            evidence.unreadable.append(f"{kind}/{scope}/{entry.name}")
            continue
        evidence.add_chat(scope, mark)


def _chat_owner(path: str) -> Tuple[str, str]:
    """(the scope a chat's file names, "" for none; its `ACCOUNT_MARK`). Read again only when the
    file changed."""
    import gzip
    from vaf.core import data_files
    from vaf.core.secure_store import read_past_a_writer
    st = os.stat(path)
    stamp = (st.st_mtime_ns, st.st_size)
    kept = _chat_owners.get(path)
    if kept and kept[0] == stamp:
        return kept[1:]
    raw = read_past_a_writer(path)
    raw = gzip.decompress(raw) if path.endswith(".gz") else data_files.decrypt_bytes(raw)
    meta = json.loads(raw.decode("utf-8")).get("metadata") or {}
    owner, mark = str(meta.get("user_scope_id") or ""), str(meta.get(ACCOUNT_MARK) or "")
    _chat_owners[path] = (stamp, owner, mark)
    return owner, mark


def chat_is_of(path: Path, scope: Any) -> bool:
    """Whether the chat in this file names this account. False when it cannot be read."""
    try:
        return _id_of(_chat_owner(os.fspath(path))[0]).id == _id_of(scope).id
    except Exception:                                                     # noqa: BLE001
        return False


def _others(me: _Id, evidence: _Evidence) -> Set[str]:
    return set(evidence.people.get(me.short, ())) - {me.id}


def _holder(short: str, evidence: _Evidence) -> Optional[str]:
    """Who has these 8 characters by what is known: an id, "" for nobody ever, or None when that
    does not say it. An account that goes by its whole id was told apart before. Chats weigh most,
    so what the directory would say changes nothing beside them."""
    used = _in_use(short)
    known = evidence.people[short]
    apart = {who for who in known if who in evidence.apart or _is_project_folder(_id_of(who).long)}
    if any(known[who] == _CHATS for who in apart):
        return ""                # it has chats from before that, so several had chats then
    people = {who: weight for who, weight in known.items() if who not in apart}
    most = max(people.values(), default=0)
    if evidence.out_of_reach and most < _CHATS:
        return None
    if not people:
        return "" if used else None
    first = [who for who, weight in people.items() if weight == most]
    if most < _CHATS and not used and (len(first) > 1 or most == _OWNERS_OWN):
        return None
    if len(first) > 1:
        # A chat that cannot be read could say which of them it is.
        return None if evidence.unreadable and most < _CHATS else ""
    # A chat that cannot be read could say that somebody else has used it too.
    return None if evidence.unreadable else first[0]
