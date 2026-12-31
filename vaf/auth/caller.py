# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Who a web request belongs to. Every route asks here, and nothing else reads
`request.state.user`, which only the HTTP door (vaf/auth/middleware.py) sets.

It lives beside the accounts and not beside the routes, because the memory routes
(vaf/memory/routes.py) need the same answer and import nothing from `vaf.api`.
"""
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request, status

from vaf.auth.access_token import names_account
from vaf.core.config import get_local_admin_scope_id, get_local_admin_username, is_admin_identity

# What a sign-in that names no account is told: it has to sign in again, nothing else helps.
UNLINKED_SIGN_IN = "This sign-in is not linked to an account. Sign out and sign in again."


def signed_in_identity(request: Request) -> Optional[Dict[str, Any]]:
    """The identity the request signed in with, None without a sign-in (this machine itself).
    Raw: whoever needs the account asks `request_account`."""
    user = getattr(getattr(request, "state", None), "user", None)
    return user if user and isinstance(user, dict) else None


def request_account(request: Request) -> Dict[str, str]:
    """The account a request acts for: {"user_id", "user_scope_id", "username", "role"}, four
    texts. Usable as it is and as `Depends(request_account)`.

    A request without a sign-in comes from this machine and is its owner: the owner's scope and
    configured name, role `admin`, no `user_id`. A sign-in has to name its account by scope AND
    name; one without either is refused (400, `UNLINKED_SIGN_IN`) and nothing is filled in. A
    missing scope or name filled in with the owner's would be right for nobody: a write lands
    on the owner's entries, a send leaves through the owner's process, a read shows the owner's
    chats.

    The memory routes ask the same rule and keep one exception
    (`vaf/memory/routes.get_current_user_scope`): without a sign-in they stay closed while
    Local Network is on."""
    identity = signed_in_identity(request)
    if identity is None:
        return {"user_id": "", "user_scope_id": str(get_local_admin_scope_id()),
                "username": get_local_admin_username(), "role": "admin"}
    if not names_account(identity):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=UNLINKED_SIGN_IN)
    return {"user_id": str(identity.get("user_id") or ""),
            "user_scope_id": identity["user_scope_id"].strip(),
            "username": identity["username"].strip(),
            "role": str(identity.get("role") or "").strip().lower() or "user"}


def caller_is_admin(request: Request) -> bool:
    """Whether the caller has admin rights: `config.is_admin_identity` over the account's role
    and scope. A sign-in that names no account is no admin, whatever its role says.

    The one answer every route gives. The routes used to carry checks of their own (the
    Telegram, WhatsApp and Discord routes, the supervisor, the voice catalog) and they
    disagreed: a second admin account was an admin for Discord and for the config save, an
    ordinary user for Telegram and WhatsApp (their checks knew only the local admin's
    scope), and `require_admin` knew only the role."""
    identity = signed_in_identity(request)
    if identity is not None and not names_account(identity):
        return False
    account = request_account(request)
    return is_admin_identity(account["role"], account["user_scope_id"])
