# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Creating local accounts: the rules, in one place.

WHY THIS MODULE EXISTS. Account creation lived in two HTTP routes that had
drifted apart while nobody was comparing them (the rules as they were then):

    /api/auth/bootstrap   duplicate check case-INsensitive, password >= 8,
                          keyring mirror unconditional, config identity written
    POST /api/users       duplicate check case-SENSITIVE, NO password rule,
                          mirror conditional, no config identity

So the same question - "may this username exist, is this password good enough" -
had two different answers depending on which door you came through, and
"Alice"/"alice" could both be created. A third caller (the terminal setup) would
have made it three. The rules live here now; the routes call in and carry only
what is genuinely theirs (tokens, cookies, sessions, HTTP shapes).

WHAT STAYS OUT. Anything that is about a web request rather than about an
account: access tokens, opening the UserSession row, the auth cookie. A
terminal setup needs an account, not a browser session. Ending sessions is the
exception, because it is an account rule: a reset password or second factor ends
every session of the account, whichever door made the reset. It goes through
vaf/auth/sessions.py, the one owner of the session rows.

THE PASSWORD RULE. A new password needs MIN_PASSWORD_LEN (12) characters and may not
be one of the 10,000 most common passwords of that length (data/common_passwords.txt,
SecLists, MIT; scripts/build_common_passwords.py rebuilds it), compared lowercased. One
rule for every door that sets a password: the first admin (browser and `vaf setup`), an
admin's new account, the account's own change, the terminal reset. Existing passwords keep
working: only an Argon2 hash is stored, so a stored password's length cannot be known, and
the rule applies to every new one. Not built: a check against the account name (ASVS
6.2.11), a breached-password service (an outbound call with a password's hash prefix), a
forced change of an older password. A missing list file logs ERROR once and skips the list
check, the length still applies: a packaging error must not block every password change,
and tests/test_wheel_ships_runtime_assets.py catches the error before a release.

ONE NAME, ONE ACCOUNT. What a new account may be called is decided in one place,
`vaf/core/account_names.py` (`check_account_name`), for every door here and for applications
built on VAF: its length, its characters, the names that are reserved, and the names that are
too close to another account's or to a deleted one's whose data is kept. Before an ordinary
account exists, everything an earlier account left under its name is set aside
(`account_end.free_the_name`): folders, connections, chat addresses, messenger chats. Deleting
one (`delete_account`) does the same at once. Named boundary: accounts created before a rule
keep their names and still sign in (login compares `lower()`), twins included.

THE FIRST-RUN SETUP CODE. While no admin exists, a browser that is not on this
machine must bring the code `vaf setup code` shows in a terminal on it
(`first_run_setup_code`, `setup_code_matches`, checked by `create_first_admin`).
The desktop window and `vaf setup` need none.

THE FIRST ADMIN TAKES OVER WHAT WAS THERE. Before an account exists, VAF works under a placeholder
scope and the name "admin". The first account gets that scope, so nothing kept by scope moves
(measured with a random one: automations no longer ran, and the calendar, reminders, memories and
paired devices were empty); what is kept by name is brought along by `owner_claim.claim_names`.
Every doubt gives a random scope: the placeholder is an account's or was one's, the settings or
the accounts cannot be read, or the keyring knows an earlier admin. An admin set up again after a
lost database gets a new scope too, never the recorded one, because tokens issued for that one
would be valid again; the old one is written down (`local_admin_former`).

NAMED BOUNDARY (Rule 0b). This is not exported on the framework facade. An
embedder brings their own user model - EMBEDDING.md tells them `user_scope` is
an assertion THEY make after authenticating their own users, so local account
management is not a primitive they are missing. If that changes, the measurement
comes first.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set, Tuple

from sqlalchemy import and_, or_, select

from vaf.auth import owner_password, sign_in_state
from vaf.auth.crypto import hash_password, hash_password_async
from vaf.auth.models import LocalUser
from vaf.core.account_names import AccountNameRefused, check_account_name, check_name_shape
from vaf.core.path_jail import describe_error

logger = logging.getLogger(__name__)

MIN_PASSWORD_LEN = 12

_COMMON_PASSWORDS_FILE = Path(__file__).resolve().parent / "data" / "common_passwords.txt"
_common: Optional[FrozenSet[str]] = None
_common_lock = threading.Lock()


class UserAdminError(Exception):
    """A rule said no. Carries the HTTP status the routes used to raise.

    The status travels with the error so both front ends can stay thin: the
    routes map it onto HTTPException, the CLI maps the `code` onto an exit
    code. Neither re-derives the rule.
    """

    def __init__(self, code: str, message: str, http_status: int = 400, *, file: str = "",
                 entry: str = "", entries: Tuple[str, ...] = (),
                 params: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.file = file                # the stored file that could not be read, if that is it
        self.entry = entry              # the places in config.json that name old connections
        self.entries = tuple(entries)   # the same, one by one (`forget_connection` takes one)
        self.params = dict(params or {})    # the numbers in the sentence, for one's own wording


_RECORD_FILE = "ended_accounts.json"


def _unreadable(file: str, before: str = "") -> UserAdminError:
    """The refusal for a stored file that is there and cannot be read: another name or other
    folder permissions do not help, so the text says what does and what it costs."""
    if file == _RECORD_FILE:
        return UserAdminError(
            "ended_accounts_unreadable",
            f"{before}VAF cannot read {file}, the list of deleted accounts whose data is kept. "
            "Until it can, no account is created or deleted. Restore the file or its key from a "
            "backup, or move the file away. The kept data then stays, but VAF no longer knows "
            "which accounts it belongs to.", 500, file=file)
    return UserAdminError(
        "passwords_unreadable",
        f"{before}VAF cannot read {file}, a file with stored passwords and sign-ins, so what an "
        "earlier account left under this user name could still be in it. Restore the file or its "
        "key from a backup, or move the file away. Everything stored in it then has to be "
        "entered again, for every account.", 500, file=file)


def _name_refusal(e: Exception) -> UserAdminError:
    """What the name rules and `account_end` say about a new account's name, as an error of this
    module."""
    if isinstance(e, AccountNameRefused):
        return UserAdminError(
            e.code, e.message,
            400 if e.code in ("username_invalid", "username_characters") else 409, params=e.params)
    if getattr(e, "file", ""):
        return _unreadable(e.file)
    if getattr(e, "entries", ()):
        entry = ", ".join(sorted(set(e.entries)))
        return UserAdminError(
            "keyring_silent",
            "The keyring of this computer does not answer, and it may still hold passwords and "
            "sign-ins of an earlier account with this user name. Start VAF where the keyring is "
            "unlocked and create the account again. If that keyring is gone for good, "
            "remove the old connection where the users are managed (POST "
            f"/api/users/ended/forget-connection): {entry}. By hand it is this entry in "
            "config.json, with VAF quit. Remove only that; the other entries of the same list belong to other accounts. Or choose another "
            "user name.", 500,
            entry=entry, entries=tuple(sorted(set(e.entries))))
    return UserAdminError(
        "login_leftover",
        "What an earlier account left under this user name could not be set aside "
        f"({describe_error(e)}). Choose another user name, or ask whoever runs this "
        "server to check the folder permissions.", 500)


ADMIN_IS_NEVER_LIMITED = ("An administrator may use every tool and workflow; a list does not apply "
                          "to this account.")


class _NamesHeld:
    """`account_end.names_held` around steps that alternate between the disk and the event loop's
    database session. The lock belongs to a thread, so one thread takes it, runs every disk step
    (`run`) and gives it back; the loop never waits on it. A caller that is cancelled gives it
    back after the step that is still running."""

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        from vaf.core.account_end import names_held
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="account-names")
        self._lock = names_held()
        self._held = False

    def _take(self) -> None:
        self._lock.__enter__()
        self._held = True

    def _give_back(self) -> None:
        if self._held:
            self._lock.__exit__(None, None, None)

    def _close(self) -> None:
        self._thread.submit(self._give_back)
        self._thread.shutdown(wait=False)

    async def run(self, fn, *args):
        import asyncio
        import contextvars
        return await asyncio.get_running_loop().run_in_executor(
            self._thread, contextvars.copy_context().run, fn, *args)

    async def __aenter__(self) -> "_NamesHeld":
        try:
            await self.run(self._take)
        except BaseException:
            self._close()
            raise
        return self

    async def __aexit__(self, *_exc) -> None:
        self._close()


def validate_username(username: str) -> str:
    """The rules for the first admin's name that need no database (`account_names`), for a set-up
    that asks for the name before one is there. Returns the name that must be stored."""
    try:
        return check_name_shape(username, first_admin=True)
    except AccountNameRefused as e:
        raise _name_refusal(e) from e


def _common_passwords() -> FrozenSet[str]:
    """The shipped list, loaded once. Empty (and logged once) when the file is missing."""
    global _common
    with _common_lock:
        if _common is None:
            try:
                text = _COMMON_PASSWORDS_FILE.read_bytes().decode("utf-8")
                _common = frozenset(line.strip() for line in text.splitlines()
                                    if line.strip() and not line.startswith("#"))
            except OSError as e:
                logger.error("The common-password list is missing (%s); new passwords are "
                             "checked for their length only", e)
                _common = frozenset()
        return _common


def validate_password(password: str) -> None:
    """The rule for every new password: MIN_PASSWORD_LEN characters, and not a common one."""
    if not password or len(password) < MIN_PASSWORD_LEN:
        raise UserAdminError(
            "password_too_short",
            f"Password must be at least {MIN_PASSWORD_LEN} characters",
            400,
        )
    if password.lower() in _common_passwords():
        raise UserAdminError(
            "password_common",
            "This password is one of the most common ones; choose another",
            400,
        )


async def active_admin(db) -> Optional[LocalUser]:
    """The admin that makes this machine "already set up", or None."""
    result = await db.execute(
        select(LocalUser).where(LocalUser.role == "admin", LocalUser.is_active == True)  # noqa: E712
    )
    return result.scalar_one_or_none()


async def create_local_user(
    db,
    *,
    username: str,
    password: str,
    role: str = "user",
    permissions: Optional[Dict[str, Any]] = None,
    requires_2fa_setup: bool = True,
    first_admin: bool = False,
    user_scope_id: Optional[uuid.UUID] = None,
    must_change_password: bool = False,
) -> LocalUser:
    """Insert one account. Validation, hashing and the keyring mirror included. Its scope is a
    random one unless `create_first_admin` names it (`user_scope_id`). Every rule on its name is
    `account_names.check_account_name`'s; ``first_admin`` is only passed by `create_first_admin`.
    ``must_change_password``: somebody else chose the password, so the person replaces it at the
    first sign-in (`sign_in_state`).

    Any account but the first admin starts empty: what an earlier account left under its name
    is set aside before the row exists (`account_end.free_the_name`), so nothing resolves the
    name to the new account while the old data is in place. The last look at the names, that step and the
    commit are one: nobody else's new name or deletion comes between them, or it would look at
    the folders without knowing this account. The password is hashed before, because that takes
    long. The first admin keeps its folder: the owner set up again after a lost database is the
    same person.

    The mirror runs AFTER the commit, which is a deliberate change from the
    order bootstrap used. Mirroring first meant a failed insert could leave the
    terminal door holding a password hash for an account that does not exist -
    the door would then ask for a password nobody can be sure of. The other
    direction is harmless and self-healing: a successful login mirrors the hash
    again (auth_routes login), so a mirror that fails here repairs itself the
    first time the owner signs in.
    """
    from vaf.core.account_end import AccountEndError, free_the_name
    try:
        cleaned = await asyncio.to_thread(check_account_name, username, await _names_and_scopes(db),
                                          first_admin=first_admin)
    except (AccountNameRefused, AccountEndError) as e:
        raise _name_refusal(e) from e
    validate_password(password)

    password_hash = await hash_password_async(password)
    user = LocalUser(
        username=cleaned,
        password_hash=password_hash,
        role=(role or "user").lower(),
        requires_2fa_setup=requires_2fa_setup,
    )
    if permissions is not None:
        user.permissions = permissions
    sign_in_state.set_must_change(user, must_change_password)
    if user_scope_id is not None:
        user.user_scope_id = user_scope_id
    if first_admin:
        db.add(user)
        await db.commit()
    else:
        try:
            async with _NamesHeld() as held:
                # Read again: the name can have been given since. `free_the_name` compares it.
                standing = await _names_and_scopes(db)
                try:
                    await held.run(free_the_name, cleaned, standing)
                except OSError as e:
                    raise _name_refusal(e) from e
                db.add(user)
                await db.commit()
        except (AccountNameRefused, AccountEndError) as e:
            raise _name_refusal(e) from e
    await db.refresh(user)

    # Only the machine owner's password opens the terminal door; a second admin
    # must not silently take that slot over.
    owner_password.mirror_if_owner(password_hash, username=cleaned,
                                   temporary=sign_in_state.must_change(user))

    return user


async def _names_and_scopes(db) -> List[Tuple[str, str]]:
    rows = (await db.execute(select(LocalUser))).scalars().all()
    return [(str(u.username or ""), str(u.user_scope_id or "")) for u in rows]


def refuse_dangerous_user_change(*, caller_id, caller_scope, target_id, target_scope,
                                 target_role, target_active, other_active_admins: int,
                                 new_role=None, new_is_active=None, deleting: bool = False):
    """Refusal reasons for changes that would saw off the branch someone sits on.

    ONE function for both the update and the delete route, because they can reach the same
    lockout by three different doors - deactivate, demote, delete - and a rule that lives
    in only one of them is not a rule. (Measured: the delete route's own guard counted
    admin rows by EXISTENCE, so deleting the last ACTIVE admin was allowed whenever a
    deactivated admin row remained. That leaves an instance where no admin can sign in,
    which flips it back to "needs setup" and re-opens the unauthenticated bootstrap
    endpoint to the LAN.)

    Self-protection: you cannot deactivate, demote or delete YOUR OWN account - the
    session issuing the request would keep rights its account no longer has, and another
    admin can always do it for you. Last-admin protection: nobody may deactivate, demote
    or delete the last ACTIVE admin. "Active" is the operative word - an
    existing-but-deactivated admin cannot log in to repair anything, so counting rows
    would call a system repairable that is not.

    Self is matched by id AND by scope; see :func:`caller_identity`. Returns a readable
    reason, or None to allow.
    """
    is_admin_target = (target_role or "").lower() == "admin"
    losing_access = deleting or (new_is_active is False and bool(target_active))
    demoting = (
        not deleting
        and new_role is not None
        and str(new_role).lower() != "admin"
        and is_admin_target
    )
    if not losing_access and not demoting:
        return None

    is_self = bool(
        (caller_id and target_id and str(caller_id) == str(target_id))
        or (caller_scope and target_scope and str(caller_scope) == str(target_scope))
    )
    if is_self and deleting:
        return "You cannot delete your own account - another admin can."
    if is_self and losing_access:
        return "You cannot deactivate your own account - another admin can."
    if is_self and demoting:
        return "You cannot remove your own admin role - another admin can."
    if is_admin_target and other_active_admins == 0:
        return (
            "Cannot delete the last active admin account."
            if deleting else
            "Cannot deactivate or demote the last active admin account."
        )
    return None


async def count_other_active_admins(db, target_id) -> int:
    """How many ACTIVE admins besides this one - the number both lockout guards need.

    Shared rather than written twice: the two call sites disagreeing about whether
    ``is_active`` counts is exactly how the delete route ended up permitting the lockout
    the update route refuses.
    """
    result = await db.execute(
        select(LocalUser).where(
            LocalUser.role == "admin",
            LocalUser.is_active == True,  # noqa: E712 - SQLAlchemy column comparison
            LocalUser.id != target_id,
        )
    )
    return len(result.scalars().all())


async def row_and_admins_for_update(db, user_id) -> Optional[LocalUser]:
    """`account_seal.row_for_update` for a change that can take an administrator away: every active
    administrator is locked with the row, in the order of the ids, before anybody counts who is
    left."""
    rows = (await db.execute(select(LocalUser).where(or_(
        LocalUser.id == user_id,
        and_(LocalUser.role == "admin", LocalUser.is_active == True)))  # noqa: E712
        .order_by(LocalUser.id).with_for_update().execution_options(
            populate_existing=True))).scalars().all()
    return next((row for row in rows if row.id == user_id), None)


def _end_not_recorded(e: Exception) -> UserAdminError:
    if getattr(e, "file", ""):
        return _unreadable(e.file, "The account was not deleted. ")
    return UserAdminError(
        "end_not_recorded",
        f"The account was not deleted: {describe_error(e)}. Try again, or ask whoever runs "
        "this server to check the disk space and the folder permissions.", 500)


async def _record_and_remove(db, user_id, caller: Tuple[Any, Any], delete_data: bool,
                             held: _NamesHeld) -> Tuple[Any, str, str]:
    """The record of the end and the removal of the row, for `delete_account`, which holds the
    lock on the names already: it can take a minute to get, and the rows that are locked here
    would keep every administrator's sign-in waiting. Every writer that needs both takes them in
    this order. Returns (the end, scope, name)."""
    from vaf.core.account_end import AccountEndError, OwnersData, begin_account_end
    caller_id, caller_scope = caller
    user = await row_and_admins_for_update(db, user_id)
    if user is None:
        raise UserAdminError("user_not_found", "This account does not exist any more.", 404)
    # Counted by ACTIVE admins: by rows, a deactivated admin's row let the last active one be
    # deleted, and nobody could sign in to repair it.
    reason = refuse_dangerous_user_change(
        caller_id=caller_id, caller_scope=caller_scope, target_id=user.id,
        target_scope=user.user_scope_id, target_role=user.role, target_active=user.is_active,
        deleting=True, other_active_admins=await count_other_active_admins(db, user.id))
    if reason:
        raise UserAdminError("own_account" if reason.startswith("You ") else "last_admin",
                             reason, 400)
    scope, username = str(user.user_scope_id or ""), str(user.username or "")
    try:
        end = await held.run(begin_account_end, scope, username, bool(delete_data))
    except OwnersData as e:
        raise UserAdminError("owners_data", f"The account was not deleted. {OWNERS_DATA}",
                             400) from e
    except (AccountEndError, OSError) as e:
        raise _end_not_recorded(e) from e
    try:
        await db.delete(user)
        await db.commit()
    except Exception:
        try:
            await db.rollback()
            if any(row_scope == scope for _name, row_scope in await _names_and_scopes(db)):
                await held.run(end.withdraw)
        except Exception as e:                                            # noqa: BLE001
            # The next start asks the store again and withdraws or finishes the record.
            logger.warning("Whether an account still stands could not be checked: %s",
                           describe_error(e))
        end.leave()
        raise
    return end, scope, username


async def delete_account(db, user: LocalUser, *, caller: Tuple[Any, Any],
                         delete_data: bool = False, by: str = "") -> Dict[str, Any]:
    """Remove one account for good, the one function behind the page, the route and the terminal.
    ``caller`` is the (id, scope) of who asks: nobody deletes their own account or the last
    active admin (`refuse_dangerous_user_change`). That the caller is an administrator is the
    door's check. What the account stored is kept where no later account finds it, or with
    ``delete_data`` deleted for good (vaf/core/account_end.py); the machine owner's data never is.

    The order is the point: the record first, then the row, then everything else. Without the
    record nothing is deleted (`UserAdminError`, 500). Once the row is gone the deletion stands,
    whatever fails after it: what is left is in the answer and in the record, and the next start
    tries again. ``{"data": "kept" | "deleted" | "partly_deleted", "left": [...], "kept_id": <id in
    ended_accounts, while there is one>}``. ``by`` is who deleted it, for the security log."""
    import asyncio
    from vaf.core.account_end import AccountEndError
    try:
        async with _NamesHeld() as held:
            end, scope, username = await _record_and_remove(db, user.id, caller, delete_data, held)
    except AccountEndError as e:
        raise _end_not_recorded(e) from e
    from vaf.auth.permissions import invalidate_permissions_cache
    from vaf.core import revocation
    # After the commit: before it, a lookup could cache the old answer again.
    invalidate_permissions_cache(scope)
    # On its own and first: whatever fails below, what the account has running stops now.
    try:
        await asyncio.to_thread(revocation.revoke_account, scope)
    except Exception as e:                                                # noqa: BLE001
        logger.error("The running work of a deleted account could not be stopped: %s",
                     describe_error(e))
    try:
        # Read while no account can be created, so that none is missing in the list.
        async with _NamesHeld() as held:
            try:
                accounts: Optional[List[Tuple[str, str]]] = await _names_and_scopes(db)
            except Exception as e:                                        # noqa: BLE001
                # `end_access` asks the directory itself then; while that is silent too, only the
                # access ends, and what lies under the name waits for the next start.
                logger.warning("The accounts could not be read after a deletion: %s",
                               describe_error(e))
                accounts = None
            await held.run(end.end_access, accounts)
        # Without the lock: it takes as long as the files take.
        report = await asyncio.to_thread(end.remove_data, accounts)
    except Exception as e:                                                # noqa: BLE001
        logger.error("The end of a deleted account is not finished: %s", describe_error(e))
        report = {"data": "partly_deleted" if delete_data else "kept", "left": [
            {"what": "the end of the account", "why": f"{describe_error(e)}; the next start of "
                                                      "VAF tries again"}]}
    _log_deletion(username, report, by)
    return _answer(report, end.id)


# What a row of ``left`` is about, for an interface that says it in its own language: the first
# word found in `what`. `what` itself is English and names folders. A new step: "other".
_PARTS = (("password", "sign_ins"), ("sign-in", "sign_ins"), ("login", "sign_ins"),
          ("access", "sign_ins"),
          ("grant", "sign_ins"), ("device", "sign_ins"), ("key", "sign_ins"),
          ("connection", "connections"), ("address", "connections"), ("browser", "browser"),
          ("room", "rooms"), ("environment", "environments"), ("memories", "memories"),
          ("project", "projects"), ("chat", "chats"), ("folder", "files"), ("file", "files"),
          ("users/", "files"))


def left_part(what: str) -> str:
    """``sign_ins``, ``connections``, ``chats``, ``rooms``, ``browser``, ``environments``,
    ``memories``, ``projects``, ``files`` or ``other``."""
    return next((part for word, part in _PARTS if word in what), "other")


def _with_parts(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{**row, "part": left_part(str(row.get("what") or ""))} for row in rows]


def _answer(report: Dict[str, Any], entry_id: str) -> Dict[str, Any]:
    return {**report, "left": _with_parts(report["left"]),
            **({} if report["data"] == "deleted" else {"kept_id": entry_id})}


def data_can_be_deleted() -> Callable[[Any], bool]:
    """Asked with an account's scope: whether deleting it may delete its data for good. False for
    the machine owner's, and for everybody while the settings cannot be read."""
    from vaf.core.account_end import AccountEndError, owners_scopes
    try:
        owners = {str(s or "").strip().casefold() for s in owners_scopes()}
    except (AccountEndError, OSError):
        return lambda scope: False
    return lambda scope: str(scope or "").strip().casefold() not in owners


OWNERS_DATA = ("The data of this account is the data of this computer's owner, so it is never "
                "deleted with the account.")


def _log_deletion(username: str, report: Dict[str, Any], by: str, later: bool = False) -> None:
    from vaf.core.security_events import log_security_event
    words = {"kept": "data kept", "deleted": "data deleted for good",
             "partly_deleted": "data deleted in part"}[report["data"]]
    log_security_event("account_deleted", username=username,
                       detail=("deleted earlier, now " if later else "") + words
                       + (f", by {by}" if by else "")
                       + (f", {len(report['left'])} left over" if report["left"] else ""))


async def ended_accounts_view() -> List[Dict[str, Any]]:
    """The deleted accounts for an administrator's screen: no scope and no folder of this
    machine. ``name_only`` marks one an earlier version deleted, of which only what lay under the
    name is known."""
    import asyncio
    from vaf.core.account_end import AccountEndError, ended_accounts
    try:
        entries = await asyncio.to_thread(ended_accounts)
    except (AccountEndError, OSError) as e:
        raise _kept_refusal(e) from e
    return [{"id": e["id"], "name": e["name"], "at": _iso_time(e["at"]), "state": e["state"],
             "left": _with_parts(e["left"]), "can_be_deleted": e["can_be_deleted"],
             "name_only": not e["user_scope_id"]}
            for e in sorted(entries, key=lambda e: e["at"], reverse=True)]


def _iso_time(at: str) -> str:
    from datetime import datetime
    try:
        return datetime.strptime(at, "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return ""


def _kept_refusal(e: Exception) -> UserAdminError:
    from vaf.core.account_end import NoSuchEnd, OwnersData, _why
    if isinstance(e, NoSuchEnd):
        return UserAdminError("not_there", "This entry is not there any more.", 404)
    if isinstance(e, OwnersData):
        return UserAdminError("owners_data", OWNERS_DATA, 400)
    if getattr(e, "file", ""):
        return _unreadable(e.file)
    # Some of it can have happened: the last write of a deletion comes after the removal.
    return UserAdminError("not_finished", f"This was not finished: {_why(e)}. What is left is in the "
                                          "list of deleted accounts; try again in a moment.", 500)


def confirm_name(name: str, given: Optional[str]) -> None:
    """A request that deletes data for good names the account it means. Raises otherwise."""
    if given is None or given.strip() != name.strip():
        raise UserAdminError(
            "name_needed", "Nothing was deleted. This cannot be undone, so the request has to carry "
                           "the user name of the account as `name`.", 400)


async def delete_kept_data(entry_id: str, *, name: str, by: str = "") -> Dict[str, Any]:
    """Delete the kept data of a deleted account for good, or try again what was left of it. The
    same function for the page and the terminal; the answer is `delete_account`'s. ``name`` is
    the account's, from whoever asks (`confirm_name`)."""
    import asyncio
    from vaf.core import account_end
    try:
        entries = await asyncio.to_thread(account_end.ended_accounts)
        entry = next((e for e in entries if e["id"] == entry_id), None)
        if entry is None:
            raise account_end.NoSuchEnd("there is no kept data under this id")
        confirm_name(entry["name"], name)
        report = await asyncio.to_thread(account_end.delete_kept_data, entry_id)
    except (account_end.AccountEndError, OSError) as e:
        raise _kept_refusal(e) from e
    _log_deletion(entry["name"], report, by, later=True)
    return _answer(report, entry_id)


async def retry_account_ends() -> Dict[str, Any]:
    """Try again what is left of every deletion. ``{"unfinished": n, "accounts": [...]}``."""
    import asyncio
    from vaf.core.account_end import AccountEndError, resume_account_ends
    try:
        unfinished = await asyncio.to_thread(resume_account_ends)
    except (AccountEndError, OSError) as e:
        raise _kept_refusal(e) from e
    return {"unfinished": unfinished, "accounts": await ended_accounts_view()}


async def forget_connection(entry: str, *, by: str = "") -> Dict[str, Any]:
    """Remove a deleted account's entry from a connection list in the settings
    (`account_end.forget_connections`), and finish the deletion that waited for it."""
    import asyncio
    from vaf.core.account_end import AccountEndError, forget_connections
    try:
        await asyncio.to_thread(forget_connections, entry)
    except (AccountEndError, OSError) as e:
        raise _kept_refusal(e) from e
    logger.warning("A deleted account's connection entry was removed by %s", by or "an admin")
    return await retry_account_ends()


LIST_CHANGED_MEANWHILE = ("What this account may use was changed by somebody else in the meantime. "
                          "Nothing was changed now. Look at the lists again and repeat the change.")


def log_permissions_change(username: str, before: Any, after: Any, by: str, *,
                           was_admin: bool = False, is_admin: bool = False) -> None:
    """One security event when two stored permissions of an account allow different tools or
    workflows, or one lets the agent run tools without asking and the other does not; none when they
    mean the same. Every way to store them ends here: `set_allowed_lists` and the web routes.
    `before` is None for an account that was just created. An administrator is never limited,
    whatever lists the record carries, so those count as no limit while the account is one."""
    from vaf.auth.permissions import _entries_from_permissions, same_list
    from vaf.core.security_events import log_security_event

    def names(entries) -> str:
        return ", ".join(sorted(entries)) or "nothing"
    said = []
    limits_before, limits_after = ({} if was_admin else before), ({} if is_admin else after)
    for key in ("tools", "workflows"):
        if same_list(key, limits_before, limits_after):
            continue
        old, new = (_entries_from_permissions(p, key) for p in (limits_before, limits_after))
        if before is None:
            said.append(f"{key} limited to {names(new)}")
        elif old is None:
            said.append(f"{key} limited to {names(new)} (no limit before)")
        elif new is None:
            said.append(f"{key} no longer limited (before: {names(old)})")
        else:
            said.append(f"{key} " + ", ".join(
                f"{word} {names(which)}" for word, which in (("removed", old - new), ("added", new - old))
                if which))
    was, now = (isinstance(p, dict) and p.get("confirmation_bypass") is True for p in (before, after))
    if was is not now:
        said.append(f"running tools without asking {'allowed' if now else 'no longer allowed'}")
    if said:
        new_account = "new account, " if before is None else ""
        log_security_event("account_tools_changed", username=username,
                           detail=f"by {by}: {new_account}" + "; ".join(said))


async def set_allowed_lists(db, user_id, change: Callable[[Any], Dict[str, List[str]]]) -> Dict[str, Any]:
    """Which tools and workflows an account may use, set in its sealed row without a running VAF
    (`vaf users tools`). `change` gets the stored permissions as they are under the row's lock and
    answers the new lists, by their key. A record changed outside VAF is refused, like in the web
    route, and so is an administrator, who is never limited. Returns the stored permissions."""
    from vaf.auth import account_seal
    from vaf.auth.models import utc_now_naive
    from vaf.core.config import is_admin_identity
    user = await account_seal.row_for_update(db, LocalUser.id == user_id)
    if user is None:
        raise UserAdminError("account_gone", "The account no longer exists; nothing was changed.", 404)
    if not account_seal.check(user, where="vaf users tools"):
        raise UserAdminError("record_changed", account_seal.REFUSAL_EDIT, 409)
    if is_admin_identity(user.role, str(user.user_scope_id)):
        raise UserAdminError("never_limited", ADMIN_IS_NEVER_LIMITED)
    # Never the loaded dict, nor a list in it: the seal reads the old value from the attribute's
    # history, and the event compares with what was stored before `change` ran.
    before, name = dict(user.permissions or {}), str(user.username)
    user.permissions = {**before, **change(copy.deepcopy(user.permissions))}
    user.updated_at = utc_now_naive()
    after = dict(user.permissions)
    await db.commit()
    log_permissions_change(name, before, after, "a terminal on this machine")
    return after


def apply_terminal_reset(user: LocalUser, new_password: str, *, must_change: bool = False) -> None:
    """The fields a terminal reset sets: a new password, whether its person replaces it at the next
    sign-in, and the second factor set up again there (the old one may be on a phone the owner no
    longer has, or the attacker's)."""
    validate_password(new_password)
    user.password_hash = hash_password(new_password)
    sign_in_state.forget_second_factor(user)
    sign_in_state.set_must_change(user, must_change)


async def find_user(db, username: str) -> Optional[LocalUser]:
    """The account a name typed in a terminal means, or None. Where it means several, which only
    accounts from before the rules on names can bring about, `UserAdminError` names them."""
    from vaf.auth.models import accounts_named
    found = await accounts_named(db, username)
    if len(found) > 1:
        names = ", ".join(sorted(repr(str(user.username)) for user in found))
        raise UserAdminError("name_ambiguous", f"More than one account matches this name: {names}. "
                             "Type the name exactly as it is written here.", 409)
    return found[0] if found else None


async def _check_own_password(user: LocalUser, current_password: str, where: str) -> None:
    """The first half of a change an account makes to its own sign-in: the record still verifies
    and the current password is right, so a session left open on someone else's screen is not
    enough. Not under the row's lock: Argon2 is slow."""
    from vaf.auth import account_seal, second_factor
    from vaf.auth.crypto import verify_password_async
    second_factor.need_keys()
    if not account_seal.check(user, where=where):
        raise UserAdminError("record_changed", account_seal.REFUSAL_LOGIN, 403)
    if not await verify_password_async(user.password_hash, current_password or ""):
        raise UserAdminError("wrong_password", "The current password is not right", 401)


async def _own_row_for_change(db, user: LocalUser, code: str, *, ip: str, where: str,
                              not_done: str) -> LocalUser:
    """The second half: the row read again under its lock, refused when the password is no longer
    the one that was checked, and the second factor's code when one is set up, from the app or a
    backup code (vaf/auth/second_factor.py: counted in the account's window, spent once). The code
    comes last, so no refusal costs the person their code. The caller changes the row and commits."""
    from vaf.auth import account_seal, second_factor
    checked = user.password_hash
    user = await account_seal.row_for_update(db, LocalUser.id == user.id)
    if user is None or not account_seal.check(user, where=where) or user.password_hash != checked:
        raise UserAdminError("record_changed_meanwhile", "This account was changed at the same "
                             f"moment, so {not_done}. Try again.", 409)
    if not sign_in_state.factor_is_set_up(user):
        return user
    reason = second_factor.check_second_factor(user, code, ip=ip, where=where, backup=True)
    if reason == second_factor.THROTTLED:
        raise UserAdminError("throttled", "Too many wrong 2FA codes. Try again later.", 429)
    if reason == second_factor.UNREADABLE:
        raise UserAdminError("twofa_unreadable", "The 2FA secret cannot be read on this machine", 400)
    if reason == second_factor.SPENT:
        raise UserAdminError("code_spent", "This code was already used. Wait for the next code "
                             "in your authenticator app.", 400)
    if reason == second_factor.BACKUP_SPENT:
        raise UserAdminError("backup_code_spent", BACKUP_CODE_SPENT, 400)
    if reason is not None:
        raise UserAdminError("wrong_code", "The 2FA code is not right", 400)
    return user


BACKUP_CODE_SPENT = "This backup code was already used. Take another one."


async def judged_new_password(user: LocalUser, new_password: str) -> str:
    """The hash of an account's new password once it passed: the rule for every new one, and not
    the password the account has now."""
    from vaf.auth.crypto import verify_password_async
    validate_password(new_password)
    if await verify_password_async(user.password_hash, new_password):
        raise UserAdminError("same_password", "The new password is the current one", 400)
    return await hash_password_async(new_password)


async def change_own_password(db, user: LocalUser, current_password: str, new_password: str,
                              code: str = "", *, ip: str = "") -> None:
    """An account changes its own password (Settings, Account): the current password, and the
    second factor's code when one is set up. The row must still verify
    (vaf/auth/account_seal.py); the write re-seals it. The owner's account also refreshes the
    terminal door's hash copy.

    The passwords are judged and hashed before the row is locked, and the new one before the code:
    checking the code spends it. The current password is verified first, so this order tells nobody
    anything new."""
    from vaf.auth import second_factor
    where = "change-password"
    await _check_own_password(user, current_password, where)
    new_hash = await judged_new_password(user, new_password)
    user = await _own_row_for_change(db, user, code, ip=ip, where=where,
                                     not_done="your password was not changed")
    had_factor = sign_in_state.factor_is_set_up(user)
    user.password_hash = new_hash
    sign_in_state.set_must_change(user, False)
    await db.commit()
    owner_password.mirror_if_owner(user.password_hash, username=user.username,
                                   user_scope_id=user.user_scope_id)
    if had_factor:
        second_factor.backup_code_accepted(user, code, ip=ip, where=where)


async def replace_second_factor(db, user: LocalUser, current_password: str, code: str, *,
                                ip: str = "") -> None:
    """An account moves to a new authenticator app (Settings, Account): the current password and a
    code, from the app or a backup code. The second factor, its backup codes and every session of
    the account end in one commit; the next sign-in shows the QR code. Until then the password alone
    leads there, as after an administrator's reset."""
    from vaf.auth import second_factor
    from vaf.auth.sessions import end_account_sessions
    where = "new authenticator app"
    await _check_own_password(user, current_password, where)
    user = await _own_row_for_change(db, user, code, ip=ip, where=where,
                                     not_done="nothing was changed")
    if not sign_in_state.factor_is_set_up(user):
        raise UserAdminError("twofa_not_set_up", "2FA is not set up for this account yet; the next "
                             "sign-in does it.", 400)
    left = sign_in_state.codes_left(user)
    sign_in_state.forget_second_factor(user)
    await end_account_sessions(db, user.id, commit=False)
    await db.commit()
    second_factor.backup_code_accepted(user, code, ip=ip, where=where, left=left)


RECORD_CHANGED_MEANWHILE = ("The account record changed while you typed; nothing was changed. "
                            "Run the command again.")


def terminal_reset_view(user: LocalUser) -> Dict[str, Any]:
    """What the terminal showed before it asked for the new password: every sealed column in
    the seal's canonical form, the seal itself and its verdict, and what it names on screen: the
    role, and whether the account is an administrator or the machine owner's (the scope says that,
    whatever the role). `reset_password_from_terminal` refuses a row that no longer matches it, so a
    change made while the password is typed is not re-sealed unseen. The canonical form, not
    the raw values: Python's `==` calls `1` and `true` equal, and a permission set from `1`
    (no right) to `true` (the right) on a confirmed record was sealed as confirmed."""
    from vaf.auth import account_seal
    from vaf.core.config import is_admin_identity
    scope = str(getattr(user, "user_scope_id", "") or "")
    return {"record": account_seal.canonical(account_seal.values_of(user)),
            "seal": getattr(user, "seal", None),
            "sealed": account_seal.is_sealed(user),
            "owner": _is_the_owners(user),
            "admin": is_admin_identity(getattr(user, "role", ""), scope),
            "role": str(getattr(user, "role", "") or "")}


def _is_the_owners(user: LocalUser) -> bool:
    """Whether the account is the one of this machine's owner, whatever its role says."""
    return owner_password.is_local_admin_account(
        username=str(getattr(user, "username", "") or ""),
        user_scope_id=str(getattr(user, "user_scope_id", "") or ""))


async def reset_password_from_terminal(db, user: LocalUser, new_password: str, *,
                                       seen: Dict[str, Any], keep: bool = False) -> Dict[str, Any]:
    """The way back in when the admin's password is gone (`vaf users reset-password`).

    Only the terminal calls it, after its own proof (a person at the terminal with the admin
    password or the recovery key). The row is re-sealed as it stands now
    (`account_seal.trusted_rewrite`), which is what makes this the recovery for a row changed
    outside VAF as well; the command shows such a row and asks before it gets here.

    `seen` is `terminal_reset_view` of the row as the command showed it (and, for a row changed
    outside VAF, as the person confirmed it). The reset reads the row again under a row lock
    and refuses (`record_changed_meanwhile`, nothing written) when it differs, and
    (`account_gone`) when the row was deleted in between: the trusted
    rewrite would otherwise seal a change made in the minutes the password was typed, unseen
    and unconfirmed (measured on PostgreSQL: a `user` row changed to `admin` during the prompt
    came out a sealed admin).

    The new password, the cleared second factor, the seal and the end of every session are
    ONE commit: committed separately, a failure between them left the password reset while
    the old sessions stayed active, and the command reported that nothing was reset.

    Whoever is not the machine's owner replaces the password at the next sign-in, because the
    person at this terminal knows it. `keep` leaves it in force, for somebody resetting their own.
    Returns `must_change`, and `copied`: whether the terminal knows the owner's new password (None
    for another account).
    """
    from sqlalchemy.exc import InvalidRequestError

    from vaf.auth import account_seal
    from vaf.auth.sessions import end_account_sessions
    # FOR UPDATE: no other writer changes the row between this comparison and the commit.
    try:
        await db.refresh(user, with_for_update=True)
    except InvalidRequestError:
        # The row was deleted after the caller loaded it ("Could not refresh instance").
        raise UserAdminError("account_gone", "The account no longer exists; nothing was changed.",
                             404)
    if terminal_reset_view(user) != seen:
        raise UserAdminError("record_changed_meanwhile", RECORD_CHANGED_MEANWHILE, 409)
    # Every session ends: the reset exists because the password is gone or no longer trusted.
    # The running service sees it within its session cache's few seconds; a socket it has open
    # stays until it reconnects or the service restarts (vaf/auth/sessions.py).
    with account_seal.trusted_rewrite():
        apply_terminal_reset(user, new_password, must_change=not keep and not _is_the_owners(user))
        await end_account_sessions(db, user.id, commit=False)
        await db.commit()
    return {"must_change": sign_in_state.must_change(user),
            "copied": owner_password.mirror_if_owner(
                user.password_hash, username=user.username, user_scope_id=user.user_scope_id)}


# ── the first-run setup code ───────────────────────────────────────────────────

# While no admin exists, the web setup creates one for whoever asks first, and every admitted
# address may ask (measured: from 10.1.2.3, needs-setup true, then bootstrap 200 with role
# admin). On a VPS the admitted private ranges include the provider's network and the Docker
# bridges. So a browser that is not on this machine must bring a code that only a terminal on
# the machine can show (`vaf setup code`). The desktop window and `vaf setup` never need it.
SETUP_CODE_NAME = "first_run_setup_code"
_SETUP_CODE_LENGTH = 16          # 80 bits


def first_run_setup_code() -> str:
    """The code a browser on another device needs to create the first admin, as
    XXXX-XXXX-XXXX-XXXX. Minted once into the data keyring (never config.json) and shown
    again on every call; "" once this installation has had an admin. Raises RuntimeError when
    the keyring cannot be read."""
    from vaf.auth import account_seal
    from vaf.core.data_keyring import peek_data_secret, set_data_secret
    stored = peek_data_secret(SETUP_CODE_NAME)
    if account_seal.admin_established():
        return ""
    if not stored:
        stored = sign_in_state.new_code(_SETUP_CODE_LENGTH)
        set_data_secret(SETUP_CODE_NAME, stored)
    return sign_in_state.shaped(stored)


def setup_code_matches(candidate: str) -> bool:
    """Whether `candidate` is the stored setup code, however it was typed (`sign_in_state.typed`),
    compared in constant time. False when no code was ever shown (nobody ran `vaf setup code`)
    or the keyring cannot be read."""
    import hmac
    try:
        from vaf.core.data_keyring import peek_data_secret
        stored = peek_data_secret(SETUP_CODE_NAME)
    except Exception:
        return False
    if not stored:
        return False
    return hmac.compare_digest(sign_in_state.typed(candidate).encode("utf-8"), stored.encode("utf-8"))


def _retire_setup_code() -> None:
    try:
        from vaf.core.data_keyring import delete_data_secret
        delete_data_secret(SETUP_CODE_NAME)
    except Exception as e:
        logger.warning("The first-run setup code could not be removed from the keyring: %s", e)


async def _first_admin_identity(db, username: str) -> Tuple[uuid.UUID, Dict[str, Any], Set[str]]:
    """The scope of the first admin account, what `local_admin_former` holds from then on, and
    the names of the accounts that are there.

    The owner of before counts as the same person unless an account still has their scope: then
    that account is theirs, nothing of theirs is handed on, and the placeholder counts as taken."""
    from vaf.auth import account_seal
    from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID, Config, local_admin_former
    from vaf.core.path_jail import portable_name_key
    fresh = uuid.uuid4()
    nothing = local_admin_former({"local_admin_former": {"placeholder_taken": True,
                                                         "earliest_done": True,
                                                         "admin_done": True}})
    stored = Config.stored_or_none()
    try:
        rows = (await db.execute(select(LocalUser.username, LocalUser.user_scope_id))).all()
    except Exception as e:
        logger.warning("The accounts could not be read (%s): the first admin gets a new scope", e)
        await db.rollback()
        rows = None
    if stored is None or rows is None:
        return fresh, nothing, set()
    names = {str(row[0]) for row in rows}
    scopes = {str(row[1]).lower() for row in rows}

    owner = str(stored.get("local_admin_scope_id") or LEGACY_LOCAL_ADMIN_SCOPE_ID).strip()
    if owner.lower() in scopes:
        return fresh, nothing, names
    former = local_admin_former(stored)
    former["placeholder_taken"] = former["placeholder_taken"] or LEGACY_LOCAL_ADMIN_SCOPE_ID in scopes
    taken = {portable_name_key(name) for name in names}
    before = str(stored.get("local_admin_username") or "admin").strip()
    former["names"] = [name for name in dict.fromkeys([*former["names"], before])
                       if name != username and portable_name_key(name) not in taken]

    if owner == LEGACY_LOCAL_ADMIN_SCOPE_ID and not former["placeholder_taken"]:
        # Whoever had it before the settings were lost cannot be told from here.
        doubt = account_seal.admin_established()
        former["placeholder_taken"] = True
        return (fresh if doubt else uuid.UUID(owner)), former, names
    former["scopes"] = list(dict.fromkeys([*former["scopes"], owner]))
    return fresh, former, names


async def create_first_admin(
    db,
    *,
    username: str,
    password: str,
    agent_name: Optional[str] = None,
    allow_established: bool = False,
    setup_code: Optional[str] = None,
    require_setup_code: bool = False,
) -> LocalUser:
    """Create THE admin of this machine: the account plus the identity around it.

    Ordering is chosen so that every prefix of this function leaves a state a
    human can understand:

    1. refuse if an admin already exists (the "first" in the name is a rule)
    2. the account row, with the scope VAF works under already (`_first_admin_identity`)
    3. the config identity - who the CLI and tokenless localhost are, and in the same write what
       the owner was called before
    4. what is kept under the owner's former name, then the user directory and the agent
       workspace: in this order, or the defaults would stand where the owner's files go

    If step 3 fails, the row from step 2 is removed again: a machine with an
    admin account whose identity was never recorded resolves every local caller
    to the legacy fallback scope, which is worse than having no account at all.
    If even the removal fails, the raised error names the two config lines to
    write by hand rather than leaving the operator guessing.
    """
    if await active_admin(db) is not None:
        raise UserAdminError("admin_exists", "An admin account already exists", 403)
    # The keyring knows whether this installation has had an admin; an empty table alone is
    # not a fresh install (rows deleted or demoted in the database). Only the terminal setup,
    # behind the terminal door, may set an admin up again (`allow_established`).
    from vaf.auth import account_seal
    if not allow_established and account_seal.admin_established():
        raise UserAdminError(
            "admin_established",
            "This installation already had an admin. Restore the database, or set the admin up "
            "again in a terminal on this machine: vaf setup", 403)
    # Before anything is created or hashed: a stranger's attempt costs nothing and leaves no row.
    if require_setup_code and not setup_code_matches(setup_code or ""):
        raise UserAdminError(
            "setup_code",
            "The setup code is not right. Show it with `vaf setup code` in a terminal on the "
            "machine VAF runs on.", 401)

    scope, former, other_names = await _first_admin_identity(db, validate_username(username))
    user = await create_local_user(
        db,
        username=username,
        password=password,
        role="admin",
        requires_2fa_setup=True,
        first_admin=True,
        user_scope_id=scope,
    )

    try:
        from vaf.core.config import Config
        with Config._locked():  # from load to save, so no other write in between is lost
            config = Config.load()
            config["local_admin_scope_id"] = str(user.user_scope_id)
            config["local_admin_username"] = user.username
            config["local_admin_former"] = former
            Config.save(config)
    except Exception as e:
        try:
            await db.delete(user)
            await db.commit()
        except Exception as cleanup_error:
            raise UserAdminError(
                "identity_not_written",
                "The account was created but its identity could not be written to "
                f"the config, and the account could not be removed either ({describe_error(e)}). "
                "Set these two keys by hand before starting VAF: "
                f'local_admin_scope_id = "{user.user_scope_id}", '
                f'local_admin_username = "{user.username}".',
                500,
            ) from cleanup_error
        raise UserAdminError(
            "identity_not_written",
            f"The admin identity could not be written to the config ({describe_error(e)}); "
            "nothing was created.",
            500,
        ) from e

    # Mirror AFTER the identity exists, and unconditionally. `create_local_user`
    # asks `is_local_admin_account` first, which reads the config - and at that
    # moment the config still says the owner is called "admin", so an account
    # named anything else fails the test and the terminal door never gets its
    # hash. Found live: `vaf setup` created the account, then the door still
    # believed no account existed. There is no ambiguity to resolve here - the
    # FIRST admin is the machine owner by definition.
    owner_password.mirror_admin_password_hash(user.password_hash)
    try:
        account_seal.mark_admin_established()
    except Exception as e:
        logger.warning("The keyring did not record the first admin: %s", e)
    # The code opened exactly this; it opens nothing more.
    _retire_setup_code()

    # Never raises; what it cannot finish, the next start does. In a thread: files and a database.
    from vaf.auth.owner_claim import claim_names
    await asyncio.to_thread(claim_names, in_use=other_names)
    _prepare_user_home(user.username, agent_name)
    return user


def _prepare_user_home(username: str, agent_name: Optional[str]) -> None:
    """The directories and files an account needs, best-effort.

    Both halves are needed and they are NOT the same place: `ensure_user_dir`
    makes the per-user config directory under the platform data dir, while the
    agent workspace (identity.json, soul.md) lives under ~/.vaf/users/<name>.
    Bootstrap only ever created the first one, so a web-created account never
    got the workspace its own system prompt reads - it was written later, on
    first access, with a random agent name.

    Failures here are logged and swallowed: the account exists and works, and
    every reader of these files creates them on demand.
    """
    try:
        from vaf.auth.user_config import UserConfig
        UserConfig.ensure_user_dir(username)
    except Exception as e:
        logger.warning("Could not create the user config directory: %s", e)

    try:
        from vaf.auth.user_workspace import UserWorkspace
        workspace = UserWorkspace(username)
        workspace.ensure_exists()
        wanted = (agent_name or "").strip()
        if wanted:
            identity = workspace.get_identity()
            identity["name"] = wanted
            workspace.save_identity(identity)
    except Exception as e:
        logger.warning("Could not prepare the agent workspace: %s", e)


def present_agent_name() -> str:
    """The name the agent of this machine has already, or "". Offered first by both set-ups: a
    suggestion nobody touched is taken as the answer, and a made-up one took the place of the name
    the person had given."""
    from vaf.auth.user_workspace import UserWorkspace
    from vaf.core.config import get_local_admin_username
    workspace = UserWorkspace(get_local_admin_username())
    return str(workspace.get_identity()["name"] or "").strip() if workspace.identity_file.is_file() else ""


def suggest_agent_name() -> str:
    """A name to offer when the user does not want to think of one.

    Same shape as the workspace default, generated here so a caller can SHOW it
    before the account (and therefore the workspace) exists.
    """
    import random
    return f"Nobel{random.randint(1, 9999)}{random.choice(_NAME_COLORS)}"


_NAME_COLORS = (
    "Red", "Green", "Blue", "Cyan", "Magenta", "Teal", "Navy", "Orange",
    "Lime", "Gold", "Indigo", "Violet", "SkyBlue", "Coral", "Crimson",
    "Khaki", "Lavender", "Amber", "Jade", "Onyx",
)
