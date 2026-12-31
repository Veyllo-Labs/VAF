# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
WhatsApp auth directory resolution per VAF user.

Each user has isolated credentials at ~/.vaf/users/<username>/whatsapp/. The linked
WhatsApp account is that user's AGENT number: the agent writes to contacts from it, and
the user never chats with the agent from that phone. One user, one account, one Node
process; there is deliberately no fallback to another user's credentials, because two
Baileys sockets on one credential set evict each other.

The folder is keyed by the account NAME, and the bridge runs every linked folder whose name
resolves to an active account. So a login must not outlive its account under that name:
deleting an account removes its login and its picture cache (`remove_login`, called by the
bridge once no Node runs on the folder any more), and creating an account moves aside a
login an earlier version left under a name that one of the three file systems opens as the
new name's folder (`set_aside_login`, to `whatsapp.previous-<UTC time>` beside it, which
`linked_usernames` never reads). Measured before: a new account named like a deleted one ran
the deleted account's linked WhatsApp as its own agent number, with its `linked_phone`.

Named boundaries: the folder is not re-keyed by scope. That would move every existing login on
disk; the name is kept to one account instead (`user_admin.username_taken`). And an account
name is not checked for its shape when the account is created (`validate_username` checks the
length only), so `get_whatsapp_auth_dir` of a name such as "alice/", "./admin" or ".." opens
another account's folder or one outside `users/`. Everything that REMOVES a login therefore
first asks whether the name is one folder name (`is_one_folder_name`) and removes nothing
otherwise: measured before, deleting an account named "admin/" removed the owner's login and
one named ".." removed `APP_DIR/whatsapp`.

Baileys 7 rewrites a login of Baileys 6 the first time it connects with it, and Baileys 6
cannot read the result. Until that first connection there is a way back to an older VAF, so
`keep_login_copy` copies the folder to `whatsapp.before-7` beside it before the first start,
and `note_connected` removes the copy once WhatsApp is connected: from then on the other
side's keys have moved on, and the old state cannot read the next message.
"""
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from vaf.core.config import Config

logger = logging.getLogger(__name__)


def get_whatsapp_auth_dir(username: str) -> Path:
    """
    Return the WhatsApp auth directory for the given VAF username.
    Credentials (creds.json, Baileys multi-file state) are stored here.

    Args:
        username: VAF username (e.g. from session or local_admin_username)

    Returns:
        Path to user's WhatsApp auth directory
    """
    return Config.APP_DIR / "users" / username / "whatsapp"


class LoginCopyFailed(RuntimeError):
    """The login could not be copied before Baileys 7 changes it. Its text is the English
    sentence for the person, `reason` the system's part of it."""

    def __init__(self, text: str, reason: str = "") -> None:
        super().__init__(text)
        self.reason = reason


def _login_copy_paths(auth_dir: Path) -> Tuple[Path, Path]:
    """(the copy, the unfinished copy) of the login folder ``auth_dir``."""
    copy = auth_dir.with_name(auth_dir.name + ".before-7")
    return copy, copy.with_name(copy.name + ".partial")


# In the login folder: {"format": CONNECTED_FORMAT, "me": the ``me.id`` of the login Baileys 7 has
# connected with}. Without that format tag, or with another one, it says nothing.
_CONNECTED_MARK = "vaf-connected-7.json"
CONNECTED_FORMAT = "waconnected-1-5b33ae"


def _used_by_baileys_7(auth_dir: Path) -> bool:
    """Whether Baileys 7 has connected with this login (`note_connected`). Its own files do not
    say so: it stores `lid-mapping-*.json` while it still logs in."""
    from vaf.core.secure_store import read_past_a_writer
    try:
        mark = json.loads(read_past_a_writer(auth_dir / _CONNECTED_MARK).decode("utf-8"))
    except (OSError, ValueError):
        return False
    linked = _linked_id(auth_dir)
    return linked is not None and mark == {"format": CONNECTED_FORMAT, "me": linked}


def note_connected(auth_dir: Path) -> None:
    """WhatsApp is connected with this login: record it in the folder, then remove the copy
    (`drop_login_copy`). A record that cannot be written is logged and stops nothing: the next
    start copies the login once more, and its connection removes that copy again."""
    linked = _linked_id(auth_dir)
    if linked and not _used_by_baileys_7(auth_dir):
        from vaf.core.secure_store import atomic_write_bytes
        try:
            atomic_write_bytes(auth_dir / _CONNECTED_MARK,
                               json.dumps({"format": CONNECTED_FORMAT, "me": linked}).encode("utf-8"))
        except OSError as e:
            logger.warning("WhatsApp: could not record that %s has connected: %s", auth_dir, e)
    drop_login_copy(auth_dir)


def keep_login_copy(auth_dir: Path) -> bool:
    """Copy a linked login that Baileys 7 has not used yet to `whatsapp.before-7` beside it;
    whether a copy was made. The caller makes sure no Node runs on the folder.

    The copy is as protected as the login (the folder 0700 before anything is in it, the files
    0600; on Windows the profile's permissions), and links in the folder are copied as links. It
    is built under another name and renamed, so `whatsapp.before-7` is always whole. A copy of
    this login that is there stays: it may be the only state from before. One of another login
    (its ``me.id`` differs: the account was linked anew under an older VAF) is replaced.

    Raises `LoginCopyFailed`: the first connection cannot be undone, so WhatsApp must not start
    without the copy."""
    copy, partial = _login_copy_paths(auth_dir)
    linked = _linked_id(auth_dir)
    if linked is None or _used_by_baileys_7(auth_dir):
        return False
    if os.path.lexists(copy) and _linked_id(copy) in (linked, None):
        return False
    from vaf.core.secure_store import _retry_sharing_violation
    from vaf.core.verified_download import remove_tree_or_link
    failed: List[OSError] = []

    def copy_file(src, dst):
        try:
            return shutil.copy2(src, dst, follow_symlinks=False)
        except OSError as e:
            failed.append(e)        # copytree collects the errors as text only
            raise
    try:
        remove_tree_or_link(os.fspath(partial))
        partial.mkdir(mode=0o700)
        shutil.copytree(auth_dir, partial, symlinks=True, dirs_exist_ok=True, copy_function=copy_file)
        harden_auth_dir(partial)
        remove_tree_or_link(os.fspath(copy))
        _retry_sharing_violation(lambda: os.rename(partial, copy))
    except OSError as e:
        from vaf.core.path_jail import describe_error
        reason = describe_error(failed[0] if failed else e)
        try:
            remove_tree_or_link(os.fspath(partial))
        except OSError:
            logger.warning("WhatsApp: the unfinished copy %s could not be removed", partial, exc_info=True)
        raise LoginCopyFailed("VAF could not make a copy of the login before updating WhatsApp "
                              f"({reason}). Free some disk space or check the permissions of "
                              "the .vaf folder, then start WhatsApp again.", reason) from e
    logger.info("WhatsApp: the login is copied to %s until WhatsApp is connected", copy)
    return True


def _remove_login_copy(auth_dir: Path) -> None:
    from vaf.core.verified_download import remove_tree_or_link
    for path in _login_copy_paths(auth_dir):
        remove_tree_or_link(os.fspath(path))


def drop_login_copy(auth_dir: Path) -> bool:
    """Remove the copy `keep_login_copy` made and what an interrupted one left; True when neither
    is there afterwards, False (logged) otherwise. The next VAF start tries again
    (`harden_linked_auth_dirs`)."""
    try:
        _remove_login_copy(auth_dir)
        return True
    except OSError as e:
        logger.warning("WhatsApp: the copy of the login %s could not be removed: %s", auth_dir, e)
        return False


def get_whatsapp_avatar_dir(username: str) -> Path:
    """The account's cache of profile pictures, beside its login (never shared between
    accounts: the pictures belong to the people this account's agent talks to)."""
    return Config.APP_DIR / "users" / username / "whatsapp_avatars"


def is_one_folder_name(username: str) -> bool:
    """Whether `users/<username>` is exactly one entry under `users/` that opens only itself on
    Linux, Windows and macOS (`path_jail.portable_entry_name` leaves it unchanged): no
    separator, no `.` or `..`, no trailing dot, composed Unicode. Only such a name's login may
    be removed: "alice/" opens alice's folder, "admin/" the owner's, ".." one outside `users/`."""
    from vaf.core.path_jail import portable_entry_name
    try:
        return portable_entry_name(username) == username
    except ValueError:      # PathEscape
        return False


def remove_login(username: str, *, avatars: bool = False) -> bool:
    """Remove this account's WhatsApp login folder, its copy (`drop_login_copy`) and, with
    `avatars`, its picture cache.
    A link in their place is unlinked, never followed (`verified_download.remove_tree_or_link`).
    True when neither is there afterwards; False (logged) when something of them is left, and
    when the name is not one folder name (`is_one_folder_name`), in which case nothing is
    removed. The caller makes sure no Node runs on the folder (`whatsapp_bridge.login_in_use`):
    a running one would write a new login into the path."""
    from vaf.core.verified_download import remove_tree_or_link
    if not is_one_folder_name(username):
        logger.warning("WhatsApp: the login of %r was not removed, the name is not one folder "
                       "name and could open another folder", username)
        return False
    targets = [get_whatsapp_auth_dir(username)]
    if avatars:
        targets.append(get_whatsapp_avatar_dir(username))
    ok = True
    for target in targets:
        try:
            remove_tree_or_link(os.fspath(target))
        except OSError as e:
            logger.warning("WhatsApp: %s could not be removed: %s", target, e)
            ok = False
    return drop_login_copy(get_whatsapp_auth_dir(username)) and ok


def _login_paths_named_like(username: str) -> List[Path]:
    """`users/<entry>/whatsapp`, there or not, of every account folder whose name has the same
    `path_jail.portable_name_key` as `username`: the folders Windows or macOS may open as this
    name's, and the ones the bridge resolves to it by a casefolded match
    (`config.account_for_username`). Sorted; empty when there is no `users` folder. Any other
    error listing it (no permission) propagates: an empty answer would let an account be
    created next to a login nobody looked at."""
    from vaf.core.path_jail import portable_name_key
    key = portable_name_key(str(username or "").strip())
    if not key:
        return []
    try:
        entries = sorted((Config.APP_DIR / "users").iterdir())
    except FileNotFoundError:
        return []
    return [entry / "whatsapp" for entry in entries if portable_name_key(entry.name) == key]


def logins_named_like(username: str) -> List[Path]:
    """Every login folder among `_login_paths_named_like`, a link in its place included."""
    return [login for login in _login_paths_named_like(username) if os.path.lexists(login)]


def set_aside_login(username: str) -> List[Path]:
    """Move every login an earlier account left under this name aside, before an account of
    that name exists: `users/<entry>/whatsapp` becomes `whatsapp.previous-<UTC
    %Y%m%dT%H%M%SZ>` (`-2`, `-3` when taken; no colon, which Windows refuses), and the picture
    cache beside it is removed. A copy of a login (`keep_login_copy`) is removed as well, also
    where the login itself is gone. A link in place of the folder is moved itself, never followed.
    Returns the new paths. An OSError propagates: the account must not be created while the
    old login is still under its name.

    Moved, not removed: whose login it is cannot be known here (an account deleted before
    deletion removed its login, or a row removed outside VAF), and an admin who created the
    same person again renames it back. `linked_usernames` reads only `whatsapp/creds.json`,
    so a moved folder is never run and never hardened again (it keeps its 0700)."""
    from vaf.core.secure_store import set_aside
    from vaf.core.verified_download import remove_tree_or_link
    moved = []
    for login in logins_named_like(username):
        target = set_aside(login, "previous")
        remove_tree_or_link(os.fspath(login.with_name("whatsapp_avatars")))
        moved.append(target)
    for login in _login_paths_named_like(username):
        _remove_login_copy(login)
    return moved


def harden_auth_dir(auth_dir: Path) -> int:
    """Make a linked account's session directory owner-only: the directory 0700, every file
    in it 0600. Returns how many files it touched.

    The directory is the WhatsApp login itself. Baileys keeps the Signal-protocol state in
    it, one file per key (creds.json with the identity key, pre-keys, sessions, sender
    keys, app-state keys), and wrote them with the process's default umask: measured on a
    linked install, 379 of 381 files were readable by every account on the machine and only
    creds.json was not. The bridge now starts Node with umask 077, so new files are born
    0600; this pass fixes what an earlier start already wrote. POSIX only, like every
    chmod: on Windows the profile directory's ACL is what protects the files
    (secure_store.harden_path says why).
    """
    from vaf.core.secure_store import harden_dir, harden_path
    if not auth_dir.is_dir():
        return 0
    harden_dir(auth_dir)
    touched = 0
    for entry in auth_dir.iterdir():
        if entry.is_file() and not entry.is_symlink():
            harden_path(entry)
            touched += 1
    return touched


def harden_linked_auth_dirs() -> int:
    """harden_auth_dir over every linked account; returns how many files it touched.

    Run at startup whatever the bridge's switch says. The bridge corrects a directory each
    time it starts Node, but it only starts when WhatsApp is switched on: a linked account
    that is switched off still holds a working login on disk and would otherwise keep the
    files an older release wrote readable by every account on the machine indefinitely.

    It also removes a copy (`drop_login_copy`) that is no way back any more: the one of a login
    Baileys 7 has connected with, for a VAF that ended before the removal, and one with no login
    beside it, which an older VAF's reset left and no screen shows."""
    for copy in (Config.APP_DIR / "users").glob("*/whatsapp.before-7*"):
        login = copy.with_name("whatsapp")
        if _used_by_baileys_7(login) or not os.path.lexists(login):
            drop_login_copy(login)
    return sum(harden_auth_dir(get_whatsapp_auth_dir(name)) for name in linked_usernames())


def whatsapp_auth_exists(username: str) -> bool:
    """Whether the login folder of this NAME is linked (creds.json present); "" is no name. A
    caller that has an account asks with `login_name`."""
    if not username:
        return False
    auth_dir = get_whatsapp_auth_dir(username)
    creds_path = auth_dir / "creds.json"
    return creds_path.exists() and creds_path.is_file()


def _linked_id(auth_dir: Path) -> Optional[str]:
    """``me.id`` of the login in ``auth_dir``, or None when it is not linked to a number."""
    from vaf.core.secure_store import read_past_a_writer
    try:
        data = json.loads(read_past_a_writer(auth_dir / "creds.json").decode("utf-8"))
    except (OSError, ValueError):
        return None
    me = data.get("me") if isinstance(data, dict) else None
    return (str(me.get("id") or "") or None) if isinstance(me, dict) else None


def get_linked_phone(username: str) -> Optional[str]:
    """E.164 number of the WhatsApp account this user linked (the agent's own number), or
    None when nothing is linked. Baileys records the paired account as ``me.id``
    (``<digits>[:<device>]@s.whatsapp.net``) in creds.json at pairing time."""
    if not username:
        return None
    jid = _linked_id(get_whatsapp_auth_dir(username)) or ""
    digits = jid.split("@", 1)[0].split(":", 1)[0].strip()
    if not digits.isdigit() or not (7 <= len(digits) <= 15):
        return None
    return "+" + digits


def linked_usernames() -> List[str]:
    """Every VAF username with a linked WhatsApp account (a creds.json under its user dir).
    The bridge starts one Node process per name; the whitelist plays no part in it."""
    users_root = Config.APP_DIR / "users"
    try:
        entries = sorted(p for p in users_root.iterdir() if p.is_dir())
    except OSError:
        return []
    return [p.name for p in entries if (p / "whatsapp" / "creds.json").is_file()]


# Folders `linked_accounts` has warned about: it is asked on every status read.
_reported_unknown: Set[str] = set()


def linked_accounts() -> List[Tuple[str, str]]:
    """(user_scope_id, name) of every account with a linked login, its switch not asked: the
    login is `get_whatsapp_auth_dir(name)`. Reads the account directory once.

    A folder is the account's when its name is the stored name, or when it is the stored name's
    folder on this file system (Windows and macOS may keep an older spelling on disk); the entry
    carries the stored name either way, once. Another folder whose name matches only by letter
    case is a login of its own, a deleted account's for example, and is ignored: read as the
    account's, it got a second process for the same account. An account is listed once by its
    scope, not by its name: the configuration and the account's row can spell the local admin's
    name differently, and the configured spelling, which its lanes send under, wins. A login
    that lies under the other spelling as well is left where it is and not used."""
    from vaf.core.config import account_for_username, get_local_admin_username
    from vaf.core.tool_dispatch import account_directory_once
    found: Dict[str, str] = {}
    admin_name = get_local_admin_username()
    with account_directory_once():
        for folder in sorted(linked_usernames(), key=lambda name: name != admin_name):
            account = account_for_username(folder)
            if account and _is_folder_of(folder, account[1]):
                found.setdefault(str(account[0]), account[1])
            elif folder not in _reported_unknown:
                _reported_unknown.add(folder)
                logger.warning("WhatsApp: linked credentials for unknown account %r ignored", folder)
    return list(found.items())


def _is_folder_of(folder: str, username: str) -> bool:
    """Whether the login folder named `folder` is the one this account name opens."""
    if folder == username:
        return True
    try:
        return os.path.samefile(get_whatsapp_auth_dir(folder), get_whatsapp_auth_dir(username))
    except OSError:
        return False


def login_name(username: str, user_scope_id: Optional[str]) -> str:
    """The name whose folder holds the login of the account that signed in as `username` with
    this scope, whatever its switch says: the linked one (`linked_accounts`), which for the
    local admin may carry the configured spelling while the sign-in carries the account row's;
    without a linked one the account's stored name, where a new login goes. "" when the name is
    another account's. A name the directory cannot settle, or a call without a scope, stands
    for itself: nothing is guessed. Reads the account directory, so not for the event loop."""
    name, scope = (username or "").strip(), str(user_scope_id or "").strip()
    if not name or not scope:
        return name
    from vaf.core.config import account_for_username
    from vaf.core.tool_dispatch import account_directory_once
    with account_directory_once():
        account = account_for_username(name)
        if account is None:
            return name
        if str(account[0]) != scope:
            return ""
        return dict(linked_accounts()).get(scope, account[1])
