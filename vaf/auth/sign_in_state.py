# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What an account's sign-in remembers beside its password and its second factor: the backup codes,
and whether the password was set by somebody else and has to be replaced at the next sign-in.

WHERE. In the account row, as ``permissions["sign_in"]``, which the seal covers
(vaf/auth/account_seal.py). This module is its only reader and writer. No columns of its own: a new
sealed column would change every seal, so an account sealed again by this version could not sign in
after going back to the one before, and a column that could not be added at the start would stop
every sign-in. A row without the key has no codes and nothing due.

BACKUP CODES. Ten codes of 60 bits, each good once in place of the code from the app. The row keeps
no code, only an HMAC of each under ``backup_code_key`` from the data keyring: a plain fast hash of 60
bits could be searched by whoever reads the database, and Argon2 would hold the row's lock for up to
ten checks. The HMAC covers the account and the nonce of its second factor, so the codes belong to
THIS second factor: however it is reset, they are worth nothing afterwards.

NAMED BOUNDARY: that a code was used is written in the account row and nowhere else. A database
restored from a backup, or an account row put back as it was, has its state of then, seal included:
codes used since are good again. The password is still asked, and new codes end all older ones, so
make new ones after a restore.

WRITING. Every function here that changes something changes the row it is given and nothing else. The
caller read that row under its lock (`account_seal.row_for_update`) and commits. Before it takes the
lock it calls `second_factor.need_keys`, which reads the key of the codes too (`load_key`): the
keyring may be slow, so nothing here asks it under the lock.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SPENT = "backup_code_spent"
WRONG = "wrong_code"

KEY_NAME = "backup_code_key"
CODES = 10
CODE_LENGTH = 12        # 60 bits
# Crockford's base32: no I, L, O or U, so a code read off paper or a screen is typed back right.
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_LONGEST_TYPED = 64
_LOOK_ALIKES = str.maketrans("OIL", "011")

_FIELD = "sign_in"
_DUE = "must_change_password"
_BACKUP = "backup_codes"

_key_cache: Optional[bytes] = None


# ── codes a person types ──────────────────────────────────────────────────────

def new_code(length: int) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def shaped(raw: str) -> str:
    """A code in groups of four: XXXX-XXXX-XXXX."""
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


def typed(text: Any) -> str:
    """A code the way it was made, from what a person typed: case, blanks and dashes do not matter,
    O is read as 0, I and L as 1. "" for a text longer than any code."""
    text = str(text or "")
    if len(text) > _LONGEST_TYPED:
        return ""
    return "".join(ch for ch in text.upper() if not ch.isspace() and ch != "-").translate(_LOOK_ALIKES)


def backup_code(text: Any) -> str:
    """The backup code in a typed text, or "" when it cannot be one (six digits of an app never
    are)."""
    code = typed(text)
    return code if len(code) == CODE_LENGTH and all(ch in ALPHABET for ch in code) else ""


# ── the stored state ──────────────────────────────────────────────────────────

def _state(user: Any) -> Dict[str, Any]:
    permissions = getattr(user, "permissions", None)
    state = permissions.get(_FIELD) if isinstance(permissions, dict) else None
    return state if isinstance(state, dict) else {}


def _store(user: Any, field: str, value: Any) -> None:
    """Set one field of the state, or take it away (None). A new dict each time: the seal reads the
    old one from the ORM's history."""
    state = {k: v for k, v in _state(user).items() if k != field}
    if value is not None:
        state[field] = value
    permissions = {k: v for k, v in (getattr(user, "permissions", None) or {}).items() if k != _FIELD}
    if state:
        permissions[_FIELD] = state
    if permissions != (getattr(user, "permissions", None) or {}):
        user.permissions = permissions


def must_change(user: Any) -> bool:
    """Whether the password was set by somebody else and is replaced before the next session."""
    return _state(user).get(_DUE) is True


def set_must_change(user: Any, due: bool) -> None:
    _store(user, _DUE, True if due else None)


# ── the second factor and its backup codes ────────────────────────────────────

def factor_is_set_up(user: Any) -> bool:
    return bool(getattr(user, "totp_secret", None) and getattr(user, "totp_nonce", None)
                and not getattr(user, "requires_2fa_setup", False))


def factor_mark(user: Any) -> str:
    """Names the second factor an account has now; another one after every reset, "" without one."""
    nonce = getattr(user, "totp_nonce", None)
    return hashlib.sha256(bytes(nonce)).hexdigest()[:16] if nonce else ""


def load_key() -> bool:
    """Read the key of the codes once per process, for a caller about to lock a row. Never raises:
    a sign-in with the app does not need it, and whoever does need it is refused by `_key`. Whether
    it is there."""
    global _key_cache
    if _key_cache is not None:
        return True
    try:
        from vaf.core.data_keyring import get_data_key
        _key_cache = get_data_key(KEY_NAME)
    except Exception as e:  # noqa: BLE001
        logger.warning("The key of the backup codes could not be read: %s", type(e).__name__)
    return _key_cache is not None


def _key() -> bytes:
    """The key `load_key` read. Not asked again here: the caller holds the row's lock."""
    if _key_cache is None:
        from vaf.auth.crypto import KeyStoreUnavailable
        raise KeyStoreUnavailable("the key of the backup codes could not be read from the data keyring")
    return _key_cache


def _mac(user: Any, code: str) -> str:
    said = f"backup-code|v1|{user.id}|{bytes(user.totp_nonce).hex()}|{code}"
    return hmac.new(_key(), said.encode("ascii"), hashlib.sha256).hexdigest()


def _entries(user: Any) -> List[Dict[str, Any]]:
    """The codes made for the second factor the account has now, used ones included."""
    kept = _state(user).get(_BACKUP)
    mark = factor_mark(user)
    if not mark or not isinstance(kept, dict) or kept.get("for") != mark:
        return []
    return [e for e in kept.get("codes") or [] if isinstance(e, dict)]


def codes_left(user: Any) -> int:
    return sum(1 for e in _entries(user) if e.get("used") is False)


def make_codes(user: Any) -> List[str]:
    """Ten new codes, to be shown once. All older ones end."""
    from vaf.auth.sessions import utc_now_naive
    codes: List[str] = []
    while len(codes) < CODES:
        code = new_code(CODE_LENGTH)
        if code not in codes:
            codes.append(code)
    _store(user, _BACKUP, {
        "for": factor_mark(user), "made": utc_now_naive().isoformat(timespec="seconds"),
        "codes": [{"mac": _mac(user, code), "used": False} for code in codes]})
    return [shaped(code) for code in codes]


def use_code(user: Any, code: str) -> Optional[str]:
    """None when `code` is an unused backup code of this account, which is used from now on; else
    `SPENT` or `WRONG`. Every entry is compared, in constant time."""
    code = backup_code(code)
    entries = _entries(user)
    if not code or not entries:
        return WRONG
    mac, found = _mac(user, code), None
    for index, entry in enumerate(entries):
        if hmac.compare_digest(str(entry.get("mac") or "").encode("utf-8"), mac.encode("ascii")):
            found = index
    if found is None:
        return WRONG
    if entries[found].get("used") is not False:
        return SPENT
    _store(user, _BACKUP, {**_state(user)[_BACKUP], "codes": [
        {**entry, "used": True} if index == found else entry for index, entry in enumerate(entries)]})
    return None


def forget_second_factor(user: Any) -> None:
    """The second factor is set up again at the next sign-in, and its backup codes go with it. The
    one place that clears it: an administrator's reset, the terminal's, an account's own move to a
    new app, and a stored secret the key does not open (`second_factor.stored_secret`)."""
    user.totp_secret = None
    user.totp_nonce = None
    user.requires_2fa_setup = True
    _store(user, _BACKUP, None)
