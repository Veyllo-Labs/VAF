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

A name has 2 to 50 characters. ONE NAME, ONE ACCOUNT. A new name is refused when an existing account's name, "admin" or
the local admin's name has the same `path_jail.portable_name_key` (NFC, casefolded, NFC
again): the per-account folder `users/<name>/` and the WhatsApp login inside it are keyed by
the name, and Windows and macOS open "Straße" and "strasse", or a composed and a decomposed
"josé", as one folder. Only the first admin may carry "admin" or the owner's name. Before an
ordinary account exists, everything an earlier account left under its name is set aside
(`account_end.free_the_name`): folders, connections, chat addresses, messenger chats. Deleting
one (`delete_account`) does the same at once. A name that differs from another account's, or
from a deleted one's whose data is kept, only in signs that file names leave out ("al.ice",
"alice") is refused too: both would open one `front_office.json` and one `contacts.json`. Named boundary: accounts created before this rule keep their
names and still sign in (login compares `lower()`), twins included; only a NEW name that
collides with one of them is refused.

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
import logging
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from sqlalchemy import func, select

from vaf.auth import owner_password
from vaf.auth.crypto import hash_password, hash_password_async
from vaf.auth.models import LocalUser
from vaf.core.path_jail import describe_error

logger = logging.getLogger(__name__)

MIN_USERNAME_LEN = 2
MAX_USERNAME_LEN = 50       # the column's width (vaf/auth/models.py)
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
                 entry: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.file = file                # the stored file that could not be read, if that is it
        self.entry = entry              # the places in config.json that name old connections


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


_OWNERS_NAME = "This user name is reserved for this machine's owner. Choose another user name."
_NAME_TAKEN = ("This user name is already taken; names that differ only in capitals, accents or "
               "similar letters count as the same. Choose another user name.")


def _name_refusal(e: Exception) -> UserAdminError:
    """What `account_end` says about a new account's name, in the words of this module."""
    from vaf.core.account_end import NameReserved, NameStands, NameTaken
    if isinstance(e, NameReserved):
        return UserAdminError("username_reserved",
                              "This user name belongs to the kept data of a deleted account. "
                              "Choose another user name.", 409)
    if isinstance(e, NameStands):
        return UserAdminError("username_reserved", _OWNERS_NAME, 409) if e.owner \
            else UserAdminError("username_taken", _NAME_TAKEN, 409)
    if isinstance(e, NameTaken):
        return UserAdminError(
            "username_taken",
            "This user name is too close to the name of another account, or of a deleted one "
            "whose data is kept: names that differ only in dots, spaces or other signs share "
            "some files. Choose another user name.", 409)
    if getattr(e, "file", ""):
        return _unreadable(e.file)
    if getattr(e, "entries", ()):
        entry = ", ".join(sorted(set(e.entries)))
        return UserAdminError(
            "keyring_silent",
            "The keyring of this computer does not answer, and it may still hold passwords and "
            "sign-ins of an earlier account with this user name. Start VAF where the keyring is "
            "unlocked and create the account again. If that keyring is gone for good, quit VAF "
            f"and remove this entry from config.json: {entry}. Remove only that; the other entries "
            "of the same list belong to other accounts. Or choose another user name.", 500,
            entry=entry)
    return UserAdminError(
        "login_leftover",
        "What an earlier account left under this user name could not be set aside "
        f"({describe_error(e)}). Choose another user name, or ask whoever runs this "
        "server to check the folder permissions.", 500)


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
    """Trim and check. Returns the cleaned name that must be stored."""
    cleaned = (username or "").strip()
    if len(cleaned) < MIN_USERNAME_LEN:
        raise UserAdminError(
            "username_invalid",
            f"Username must be at least {MIN_USERNAME_LEN} characters",
            400,
        )
    if len(cleaned) > MAX_USERNAME_LEN:
        raise UserAdminError(
            "username_invalid",
            f"Username must be at most {MAX_USERNAME_LEN} characters",
            400,
        )
    return cleaned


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


async def username_taken(db, username: str) -> bool:
    """Whether an account already has this name, by `path_jail.portable_name_key`: names
    that differ only in letter case or Unicode form count as the same.

    A case-sensitive check let "Alice" and "alice" coexist while every lookup that matters -
    login, and `is_local_admin_account` - compares lowercased. The `lower()` that replaced it
    folds ASCII only (SQLite's, and the comparison neither store makes in one Unicode form),
    so "Straße" next to "strasse", "ſam" next to "sam" and a decomposed "josé" next to the
    composed one were all accepted, and each pair is one `users/<name>/` folder on Windows
    or macOS. Compared in Python over every stored name, since neither SQLite nor PostgreSQL
    computes NFC plus casefold; accounts are counted in tens.
    """
    from vaf.core.path_jail import portable_name_key
    key = portable_name_key(username)
    result = await db.execute(select(LocalUser.username))
    return any(portable_name_key(name) == key for name in result.scalars().all())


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
) -> LocalUser:
    """Insert one account. Validation, hashing and the keyring mirror included. Its scope is a
    random one unless `create_first_admin` names it (`user_scope_id`).

    Any account but the first admin (`first_admin`, only `create_first_admin` passes it) is
    refused a name `config.is_local_admin_name` holds ("admin" or the owner's name, in any
    case or Unicode form), and starts empty: what an earlier account left under its name is set
    aside before the row exists (`account_end.free_the_name`), so nothing resolves the name to
    the new account while the old data is in place. The last look at the names, that step and the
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
    cleaned = validate_username(username)
    validate_password(password)
    # What the owner was called before "admin": the start brings that folder to the owner.
    from vaf.auth.owner_claim import EARLIEST_NAME
    from vaf.core.path_jail import portable_name_key
    if portable_name_key(cleaned) == portable_name_key(EARLIEST_NAME):
        raise UserAdminError("username_reserved",
                             "This user name is reserved. Choose another user name.", 409)
    if not first_admin:
        from vaf.core.config import is_local_admin_name
        if is_local_admin_name(cleaned):
            raise UserAdminError("username_reserved", _OWNERS_NAME, 409)
    if await username_taken(db, cleaned):
        raise UserAdminError("username_taken", _NAME_TAKEN, 409)

    password_hash = await hash_password_async(password)
    user = LocalUser(
        username=cleaned,
        password_hash=password_hash,
        role=(role or "user").lower(),
        requires_2fa_setup=requires_2fa_setup,
    )
    if permissions is not None:
        user.permissions = permissions
    if user_scope_id is not None:
        user.user_scope_id = user_scope_id
    if first_admin:
        db.add(user)
        await db.commit()
    else:
        from vaf.core.account_end import AccountEndError, free_the_name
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
        except AccountEndError as e:
            raise _name_refusal(e) from e
    await db.refresh(user)

    # Only the machine owner's password opens the terminal door; a second admin
    # must not silently take that slot over.
    owner_password.mirror_if_owner(password_hash, username=cleaned)

    return user


async def _names_and_scopes(db) -> List[Tuple[str, str]]:
    rows = (await db.execute(select(LocalUser))).scalars().all()
    return [(str(u.username or ""), str(u.user_scope_id or "")) for u in rows]


async def delete_account(db, user: LocalUser, *, by: str = "") -> Dict[str, Any]:
    """Remove one account for good; its data is kept where no later account finds it
    (vaf/core/account_end.py). The caller has decided that this account may go.

    The order is the point: the record first, then the row, then everything else. Without the
    record nothing is deleted (`UserAdminError`, 500). Once the row is gone the deletion stands,
    whatever fails after it: what is left is in the answer and in the record, and the next start
    tries again. ``{"data": "kept", "left": [...], "kept_id": <id in ended_accounts>}``.
    ``by`` is who deleted it, for the security log."""
    import asyncio
    from vaf.core.account_end import AccountEndError, begin_account_end
    from vaf.core.security_events import log_security_event
    scope, username = str(user.user_scope_id or ""), str(user.username or "")
    try:
        end = await asyncio.to_thread(begin_account_end, scope, username)
    except (AccountEndError, OSError) as e:
        if getattr(e, "file", ""):
            raise _unreadable(e.file, "The account was not deleted. ") from e
        raise UserAdminError(
            "end_not_recorded",
            f"The account was not deleted: {describe_error(e)}. Try again, or ask whoever runs "
            "this server to check the disk space and the folder permissions.", 500) from e
    try:
        await db.delete(user)
        await db.commit()
    except Exception:
        try:
            await db.rollback()
            if any(row_scope == scope for _name, row_scope in await _names_and_scopes(db)):
                await asyncio.to_thread(end.withdraw)
        except Exception as e:                                            # noqa: BLE001
            # The next start asks the store again and withdraws or finishes the record.
            logger.warning("Whether an account still stands could not be checked: %s",
                           describe_error(e))
        end.leave()
        raise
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
                # `finish` asks the directory itself then; while that is silent too, only the
                # access ends, and what lies under the name waits for the next start.
                logger.warning("The accounts could not be read after a deletion: %s",
                               describe_error(e))
                accounts = None
            report = await held.run(end.finish, accounts)
    except Exception as e:                                                # noqa: BLE001
        logger.error("The end of a deleted account is not finished: %s", describe_error(e))
        report = {"data": "kept", "left": [
            {"what": "the end of the account", "why": f"{describe_error(e)}; the next start of "
                                                      "VAF tries again"}]}
    log_security_event("account_deleted", username=username,
                       detail="data kept" + (f", by {by}" if by else "")
                       + (f", {len(report['left'])} left over" if report["left"] else ""))
    return {**report, "kept_id": end.id}


def apply_terminal_reset(user: LocalUser, new_password: str) -> None:
    """The fields a terminal reset sets: a new password, and the second factor set up again at
    the next login (the old one may be on a phone the owner no longer has, or the attacker's)."""
    validate_password(new_password)
    user.password_hash = hash_password(new_password)
    user.totp_secret = None
    user.totp_nonce = None
    user.requires_2fa_setup = True


async def find_user(db, username: str) -> Optional[LocalUser]:
    result = await db.execute(
        select(LocalUser).where(func.lower(LocalUser.username) == str(username or "").strip().lower())
    )
    return result.scalar_one_or_none()


async def change_own_password(db, user: LocalUser, current_password: str, new_password: str,
                              code: str = "", *, ip: str = "") -> None:
    """An account changes its own password (Settings, Account): the current password, and the
    second factor's code when one is set up, so a session left open on someone else's screen
    is not enough. The code is checked like at sign-in (vaf/auth/second_factor.py: counted in
    the account's window, spent once). The row must still verify (vaf/auth/account_seal.py);
    the write re-seals it. The owner's account also refreshes the terminal door's hash copy."""
    from vaf.auth import account_seal, second_factor
    from vaf.auth.crypto import verify_password_async
    if not account_seal.check(user, where="change own password"):
        raise UserAdminError("record_changed", account_seal.REFUSAL_LOGIN, 403)
    if not await verify_password_async(user.password_hash, current_password or ""):
        raise UserAdminError("wrong_password", "The current password is not right", 401)
    # The new password is judged BEFORE the code: checking the code spends it, so a refusal
    # for the new password afterwards cost the person their code for the next half minute.
    # The current password is verified, so this order tells nobody anything new.
    validate_password(new_password)
    if await verify_password_async(user.password_hash, new_password):
        raise UserAdminError("same_password", "The new password is the current one", 400)
    if user.totp_secret and user.totp_nonce and not user.requires_2fa_setup:
        reason = second_factor.check_second_factor(user, code, ip=ip, where="change-password")
        if reason == second_factor.THROTTLED:
            raise UserAdminError("throttled", "Too many wrong 2FA codes. Try again later.", 429)
        if reason == second_factor.UNREADABLE:
            raise UserAdminError("twofa_unreadable", "The 2FA secret cannot be read on this machine", 400)
        if reason == second_factor.SPENT:
            raise UserAdminError("code_spent", "This code was already used. Wait for the next code "
                                 "in your authenticator app.", 400)
        if reason is not None:
            raise UserAdminError("wrong_code", "The 2FA code is not right", 400)
    user.password_hash = await hash_password_async(new_password)
    await db.commit()
    owner_password.mirror_if_owner(user.password_hash, username=user.username,
                                   user_scope_id=user.user_scope_id)


RECORD_CHANGED_MEANWHILE = ("The account record changed while you typed; nothing was changed. "
                            "Run the command again.")


def terminal_reset_view(user: LocalUser) -> Dict[str, Any]:
    """What the terminal showed before it asked for the new password: every sealed column in
    the seal's canonical form, the seal itself and its verdict, and the role it names on
    screen. `reset_password_from_terminal` refuses a row that no longer matches it, so a
    change made while the password is typed is not re-sealed unseen. The canonical form, not
    the raw values: Python's `==` calls `1` and `true` equal, and a permission set from `1`
    (no right) to `true` (the right) on a confirmed record was sealed as confirmed."""
    from vaf.auth import account_seal
    return {"record": account_seal.canonical(account_seal.values_of(user)),
            "seal": getattr(user, "seal", None),
            "sealed": account_seal.is_sealed(user),
            "role": str(getattr(user, "role", "") or "")}


async def reset_password_from_terminal(db, user: LocalUser, new_password: str, *,
                                       seen: Dict[str, Any]) -> None:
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
        apply_terminal_reset(user, new_password)
        await end_account_sessions(db, user.id, commit=False)
        await db.commit()
    owner_password.mirror_if_owner(user.password_hash, username=user.username,
                                   user_scope_id=user.user_scope_id)


# ── the first-run setup code ───────────────────────────────────────────────────

# While no admin exists, the web setup creates one for whoever asks first, and every admitted
# address may ask (measured: from 10.1.2.3, needs-setup true, then bootstrap 200 with role
# admin). On a VPS the admitted private ranges include the provider's network and the Docker
# bridges. So a browser that is not on this machine must bring a code that only a terminal on
# the machine can show (`vaf setup code`). The desktop window and `vaf setup` never need it.
SETUP_CODE_NAME = "first_run_setup_code"
# Crockford's base32: no I, L, O or U, so a code read off a screen is typed back right.
_SETUP_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_SETUP_CODE_LENGTH = 16          # 80 bits


def _setup_code_shape(raw: str) -> str:
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


def first_run_setup_code() -> str:
    """The code a browser on another device needs to create the first admin, as
    XXXX-XXXX-XXXX-XXXX. Minted once into the data keyring (never config.json) and shown
    again on every call; "" once this installation has had an admin. Raises RuntimeError when
    the keyring cannot be read."""
    import secrets as _secrets

    from vaf.auth import account_seal
    from vaf.core.data_keyring import peek_data_secret, set_data_secret
    stored = peek_data_secret(SETUP_CODE_NAME)
    if account_seal.admin_established():
        return ""
    if not stored:
        stored = "".join(_secrets.choice(_SETUP_CODE_ALPHABET) for _ in range(_SETUP_CODE_LENGTH))
        set_data_secret(SETUP_CODE_NAME, stored)
    return _setup_code_shape(stored)


def setup_code_matches(candidate: str) -> bool:
    """Whether `candidate` is the stored setup code: case, dashes and spaces do not matter,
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
    given = "".join(ch for ch in str(candidate or "").upper() if not ch.isspace() and ch != "-")
    return hmac.compare_digest(given.encode("utf-8"), stored.encode("utf-8"))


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
                                                         "admin_store_done": True}})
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
