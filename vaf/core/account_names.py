# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a new account may be called, and which folder a file kept by NAME belongs in.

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
"""
from __future__ import annotations

import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Set, Tuple

from vaf.core.path_jail import portable_entry_name, portable_name_key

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
