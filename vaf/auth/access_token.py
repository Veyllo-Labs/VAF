# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The token a request or a socket carries: where it is read from and what it has to be.

Every reader of a token asks this module, so no two of them can take a different token from the
same request or accept a different kind of one: the HTTP door (vaf/auth/middleware.py), the page
gate (vaf/harness/ui_bundle.py), `/api/auth/me`, logout and the 2FA steps
(vaf/api/auth_routes.py), `/ws` (vaf/harness/web_server.py) and the room door (vaf/main.py). Each
keeps its own answer to a refusal; the table is in docs/setup/NETWORK_FEATURES.md.

Two readers look at a token with `crypto.decode_token` instead, for one claim and never to let
anybody in: the cookie's lifetime (`auth_routes._cookie_max_age_for`) and the session row's
expiry (vaf/auth/sessions.py). The steps of a sign-in (`auth_routes._second_factor_step_token`) take
the claims of a token from before the second factor, which `access_claims` refuses to everybody else.

No web package is imported here: the terminal app's client (vaf/harness/ws_client.py) reads the
cookie's name from this module.
"""
from typing import Any, Dict, Optional, Tuple

# The HttpOnly cookie the web interface, the terminal app and the desktop window sign in with.
TOKEN_COOKIE = "vaf_token"


def bearer_token(conn) -> str:
    """The token of an `Authorization: Bearer <token>` header, "" for another scheme or none.
    The scheme's name is compared without case, as HTTP defines it."""
    parts = str(conn.headers.get("Authorization") or "").split(None, 1)
    return parts[1].strip() if len(parts) == 2 and parts[0].lower() == "bearer" else ""


def cookie_token(conn) -> str:
    """The token of the sign-in cookie, "" without one."""
    return str((getattr(conn, "cookies", None) or {}).get(TOKEN_COOKIE) or "").strip()


def presented_token(conn) -> str:
    """The token a request signs in with: the header before the cookie, so a cookie left over in
    the same client cannot shadow the token a program sends."""
    return bearer_token(conn) or cookie_token(conn)


def names_account(identity: Dict[str, Any]) -> bool:
    """Whether `identity` (a token's claims, or a request's identity) says whose it is: a scope
    and a name, both text and not blank. VAF's own sign-ins always carry both."""
    return all(isinstance(identity.get(key), str) and identity[key].strip()
               for key in ("user_scope_id", "username"))


def access_claims(token: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """(claims, reason) of a token that wants to act for an account; reason "" lets it in.

    `invalid`: not signed here, damaged, or no access token (a refresh token carries no scope).
    `expired`: signed here, and over. `no_account`: it does not say whose it is
    (`names_account`). `second_factor`: from before the second factor, good for the 2FA steps
    only. The claims come along for `no_account`, `second_factor` and "".

    Raises when the signing secret cannot be read: that is this machine's fault and says nothing
    about the token. Whether the account and the session still stand is the next question, and
    `middleware.token_account_stands` answers it."""
    import jwt
    from vaf.auth.crypto import open_token, second_factor_done
    try:
        claims = open_token(token)
    except jwt.ExpiredSignatureError:
        return None, "expired"
    except jwt.InvalidTokenError:
        return None, "invalid"
    if claims.get("type") != "access":
        return None, "invalid"
    if not names_account(claims):
        return claims, "no_account"
    if not second_factor_done(claims):
        return claims, "second_factor"
    return claims, ""
