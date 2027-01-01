# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The machine owner's password hash, copied into the data keyring.

The terminal's door (vaf/cli/gate.py) checks the owner's password without the account database,
which is a container that may not run. The copy it checks against belongs to the accounts: whoever
stores a password there calls `mirror_if_owner` right after its commit, so the door never holds a
password the account does not have. There is one slot, for one account, the owner's.

NAMED BOUNDARY: not on the public facade. Its writers are VAF's own accounts and its one reader
VAF's own terminal; an application built on `vaf` has its own sign-in.
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger("vaf.auth.owner_password")

#: The key in the data keyring. Renamed, every installation would lose its terminal password.
RING_KEY = "admin_password_hash"

#: The fingerprint of a copied hash whose password another administrator set. It is compared with
#: the copy, so a later password, which has another one, needs nothing cleared.
TEMPORARY_KEY = "admin_password_temporary"


def is_local_admin_account(username: str = "", user_scope_id: str = "") -> bool:
    """Is this the machine owner - the identity the terminal door belongs to?

    One slot, so it has to be the RIGHT account: keying it on "any admin role"
    let a second admin, or an admin password reset for someone else, silently
    take over who can open the terminal.
    """
    try:
        from vaf.core.config import Config
        owner_name = str(Config.get("local_admin_username", "") or "").strip().lower()
        owner_scope = str(Config.get("local_admin_scope_id", "") or "").strip()
    except Exception:
        return False
    if user_scope_id and owner_scope:
        return str(user_scope_id).strip() == owner_scope
    if username and owner_name:
        return str(username).strip().lower() == owner_name
    # Nothing recorded yet: the bootstrap account IS the owner.
    return not owner_name and not owner_scope


def mirror_admin_password_hash(password_hash: str) -> bool:
    """Copy an Argon2 hash into the keyring so the terminal can verify offline, and say whether it
    is there. Never raises: a failure here must not break the password change itself, and the
    owner's next sign-in in the web interface writes the copy again."""
    try:
        if not password_hash:
            return False
        from vaf.core.data_keyring import set_data_secret
        set_data_secret(RING_KEY, password_hash)
        return True
    except Exception as e:  # noqa: BLE001 - never block a password change
        logger.warning("The terminal keeps asking for the owner's password of before: the new one "
                       "could not be stored for it (%s)", e)
        return False


def mirror_if_owner(password_hash: str, *, username: str = "", user_scope_id: str = "",
                    temporary: bool = False) -> Optional[bool]:
    """`mirror_admin_password_hash` when the account is the machine owner's, else nothing (None).
    For every place that stored or verified an account's password, after its commit. ``temporary``:
    another administrator set this password (`is_temporary`). Never raises."""
    if not is_local_admin_account(username=str(username or ""), user_scope_id=str(user_scope_id or "")):
        return None
    if temporary:
        try:
            from vaf.auth.crypto import password_fingerprint
            from vaf.core.data_keyring import set_data_secret
            set_data_secret(TEMPORARY_KEY, password_fingerprint(password_hash))
        except Exception as e:  # noqa: BLE001 - only the terminal's note is lost
            logger.warning("The terminal will not say that the owner's password is a temporary "
                           "one: %s", e)
    return mirror_admin_password_hash(password_hash)


def is_temporary(password_hash: str) -> bool:
    """Whether this copied hash is of a password another administrator set. Never raises."""
    try:
        from vaf.auth.crypto import password_fingerprint
        from vaf.core.data_keyring import peek_data_secret
        return peek_data_secret(TEMPORARY_KEY) == password_fingerprint(password_hash)
    except Exception as e:  # noqa: BLE001 - a note at the door, never a reason to keep it shut
        logger.debug("Whether the owner's password is temporary could not be read: %s", e)
        return False


def stored_hash() -> tuple:
    """(hash, unreadable). Those two must not collapse into one empty string.

    An unreadable keyring answered "" like a fresh install, so the door opened
    AND told the user no password was set - the most misleading combination
    available: it fails open exactly when something is wrong.
    """
    try:
        from vaf.core.data_keyring import peek_data_secret
        return (peek_data_secret(RING_KEY) or "", False)
    except Exception as e:
        logger.error("The key store could not be read while checking the password: %s", e)
        return ("", True)
