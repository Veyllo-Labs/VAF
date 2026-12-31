# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Shared OAuth session binding guards for network mode."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Dict, Optional

from fastapi import HTTPException, Request

from vaf.core.config import Config

logger = logging.getLogger("vaf.api.oauth_binding")


ACCOUNT_GONE = "The account that started this sign-in no longer exists or is switched off"


def _real_client_ip(request: Request) -> str:
    """The true remote peer IP, accounting for the integrated HTTPS proxy.

    Delegates to the single shared resolver so this loopback exception, the auth middleware and
    the WebSocket handshake can never disagree about who the client is.

    History worth keeping: this used to reimplement the rule with a docstring asserting that the
    proxy "OVERWRITES X-Forwarded-For, discarding any client-supplied value". It did not - it
    ADDED a second header under a different case, and the backend's Headers.get() returned the
    client's forged copy, so a LAN device could claim loopback and skip the callback actor
    binding below. The proxy now strips client copies before setting its own.
    """
    from vaf.network.binding import connection_client_ip
    return connection_client_ip(request)


def require_oauth_actor_in_network_mode(request: Request) -> dict:
    """
    Require authenticated actor in network mode.

    Returns request.state.user for callers that need it.
    """
    network_on = bool(Config.get("local_network_enabled", False))
    user = getattr(request.state, "user", None)
    if network_on and not isinstance(user, dict):
        raise HTTPException(status_code=401, detail="Login required before starting OAuth in network mode")
    return user if isinstance(user, dict) else {}


async def undo_if_account_gone(state_scope_id: Optional[str], forget: Callable[[], Any]) -> None:
    """Asked again when a callback has stored everything: getting the tokens takes a while, and an
    account that ended meanwhile was cleaned up before they came. ``forget`` removes what the
    callback stored. An account that ends after this question takes it along itself."""
    from vaf.core.revocation import account_stands
    if await asyncio.to_thread(account_stands, state_scope_id):
        return
    try:
        await asyncio.to_thread(forget)
    except Exception as e:                                                # noqa: BLE001
        logger.error("The sign-in of an account that is gone could not be removed: %s", e)
    raise HTTPException(status_code=403, detail=ACCOUNT_GONE)


def without_account(config: Dict[str, Any], account_id: str, save: Callable[[Dict[str, Any]], Any],
                    *, name: str = "", before: Optional[Dict[str, Any]] = None,
                    wrote: Optional[Dict[str, Any]] = None) -> None:
    """Take one connection out of a list of connections, and save it when it was there.

    A list that is kept by account name can be somebody else's by now: the name may have been
    given again. ``name`` is that name, ``before`` the entry as the callback found it and
    ``wrote`` the one it stored. An entry that is no longer the stored one is somebody's later
    sign-in and stays. While an account of the name stands, or nobody can say, ``before`` comes
    back instead."""
    accounts = list(config.get("accounts") or [])

    def mine(entry: Dict[str, Any]) -> bool:
        return entry == wrote if wrote is not None else entry.get("account_id") == account_id

    kept = [a for a in accounts if not mine(a)]
    if len(kept) == len(accounts):
        return
    if before is not None:
        from vaf.core.path_jail import portable_name_key
        from vaf.core.tool_dispatch import _read_account_directory
        rows = _read_account_directory()
        key = portable_name_key(name)
        if not rows or any(portable_name_key(r["username"]) == key for r in rows):
            kept = [before if mine(a) else a for a in accounts]
    save({**config, "accounts": kept})


def enforce_callback_actor_binding(
    request: Request,
    state_username: Optional[str],
    state_scope_id: Optional[str],
) -> None:
    """
    Refuse a sign-in whose account is gone, and in network mode ensure the callback actor matches
    the user encoded in OAuth state.

    The state outlives the account: it is valid for minutes, and the credentials it brings are
    stored under the account's name and scope, where the end of the account has just removed
    them. Asked first, because the state alone is trusted below. The answer can be a database
    query, so a callback calls this off the event loop.

    Loopback exception (desktop): when the OAuth provider redirects the user's SYSTEM browser to the
    callback, that browser is a different context than the Qt desktop window and carries no vaf_token
    cookie (the cookie lives on http://127.0.0.1:8005, the callback is https://localhost:8443), so
    request.state.user is unset and the strict check would 401. For a genuine loopback callback we
    therefore trust the server-side OAuth state alone (128-bit, 0600 on disk, 10-min TTL, single-use,
    PKCE-bound, and already carrying the initiating user set at the authenticated /oauth/start). LAN
    callers are unaffected and still require a matching session actor.
    """
    from vaf.core.revocation import account_stands
    if not account_stands(state_scope_id):
        raise HTTPException(status_code=403, detail=ACCOUNT_GONE)

    if not bool(Config.get("local_network_enabled", False)):
        return

    from vaf.network.binding import is_localhost
    if is_localhost(_real_client_ip(request)):
        logger.info("OAuth callback from loopback — trusting signed state (desktop system-browser flow)")
        return

    user = require_oauth_actor_in_network_mode(request)

    actor_username = str(user.get("username") or "").strip()
    actor_scope = str(user.get("user_scope_id") or "").strip()
    expected_username = str(state_username or "").strip()
    expected_scope = str(state_scope_id or "").strip()

    if expected_scope and actor_scope and expected_scope != actor_scope:
        raise HTTPException(status_code=403, detail="OAuth callback user scope mismatch")
    if expected_username and actor_username and expected_username.lower() != actor_username.lower():
        raise HTTPException(status_code=403, detail="OAuth callback user mismatch")
