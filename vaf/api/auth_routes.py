# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Auth API: needs-setup, setup-code, bootstrap, login, 2FA setup/verify, logout, me.

Endpoints:
- GET  /api/auth/needs-setup
- POST /api/auth/setup-code
- POST /api/auth/bootstrap
- POST /api/auth/login
- POST /api/auth/setup-2fa
- POST /api/auth/verify-2fa
- POST /api/auth/choose-password             a password of one's own, before the first session
- POST /api/auth/logout
- GET  /api/auth/me
- POST /api/auth/change-password
- GET  /api/auth/sessions                    the caller's own live sessions
- DELETE /api/auth/sessions/{session_id}     end one of them
- POST /api/auth/sessions/end-others         end every one but the presenting session
- POST /api/auth/tokens                      a token for programs (the 2FA code)
- GET  /api/auth/second-factor               whether 2FA is set up, how many backup codes are left
- POST /api/auth/backup-codes                new backup codes (the 2FA code)
- POST /api/auth/second-factor/replace       move to a new authenticator app
"""

import asyncio
import io
import base64
import logging
import socket
import uuid as uuid_module
from datetime import datetime, timezone
from typing import Optional

import pyotp
import qrcode
from fastapi import APIRouter, HTTPException, status, Response, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vaf.auth.models import LocalUser, UserSession, account_named, utc_now_naive
from vaf.auth.database import get_auth_db
from vaf.auth import account_seal, owner_password, second_factor, sign_in_state, user_admin
from vaf.auth.access_token import (
    TOKEN_COOKIE,
    access_claims,
    bearer_token,
    cookie_token,
    presented_token,
)
from vaf.auth.caller import signed_in_identity
from vaf.auth.keys_answer import KeysRoute
from vaf.harness.ws_protocol import PROTOCOL_VERSION
from vaf.auth.sessions import end_account_sessions, end_session, open_session, signed_in_from
from vaf.auth.crypto import (
    password_fingerprint,
    verify_password_async,
    create_access_token,
    decode_token,
    token_hash_for_db,
    encrypt_totp_secret,
    KeyStoreUnavailable,
    generate_totp_secret,
    get_totp_uri,
)
from vaf.core.config import Config, get_local_admin_scope_id, get_local_admin_username
from vaf import describe_error

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"], route_class=KeysRoute)

# The life of the token /login answers a correct password with before the second factor.
TEMP_TOKEN_HOURS = 0.25

# A sign-in on the machine VAF runs on: the person is at their own desk, so 30 days and no
# inactivity limit (vaf/auth/sessions.py). Every other device gets the configured lifetime.
LOCAL_SESSION_HOURS = 30 * 24

# The first admin's own session from the wizard. It is past the second factor before one
# exists, so it lives only as long as the wizard needs; the wizard's 2FA step replaces it.
BOOTSTRAP_SESSION_HOURS = 1

# The `step` claim of the token between a password somebody else set and the first session.
NEW_PASSWORD_STEP = "new_password"

# An older sign-in page shows this sentence as it is.
PASSWORD_CHANGE_TEXT = ("An administrator set this password. Choose your own to finish signing in. "
                        "If this page has no step for that, reload it, or ask your administrator.")

_NO_STORE = {"Cache-Control": "no-store"}

# A second-factor code works once (vaf/auth/second_factor.py).
SPENT_CODE_TEXT = "This code was already used. Wait for the next code in your authenticator app."


def _client_ip(request: Request) -> str:
    """Who this request REALLY comes from - the device, not the socket peer.

    The integrated HTTPS proxy relays every LAN device to the backend over loopback, so
    ``request.client.host`` is 127.0.0.1 for all of them. Every decision in this module that
    means "the person is sitting at this machine" (long-lived tokens, the first-run setup
    code, the account window's exemption) and every record of "where did this come from"
    (the security log, session provenance) must use this instead, or it applies to the whole
    network.

    Delegates to the one shared resolver so this module, the auth middleware, the rate limiter,
    the WebSocket handshake and the OAuth callback exception cannot disagree.
    """
    from vaf.network.binding import connection_client_ip
    return connection_client_ip(request)


def close_account_sockets(user_scope_id: str) -> None:
    """Close every open WebSocket of an account whose sessions just ended: a socket keeps the
    identity it was opened with, and one opened with an ended token cannot reconnect. Never
    raises."""
    if not user_scope_id:
        return
    try:
        from vaf.harness.web_interface import WebInterfaceManager
        WebInterfaceManager().close_account_connections(user_scope_id)
    except Exception as e:
        logger.debug("Closing the account's sockets failed: %s", e)


def close_session_sockets(token: str = "", *, token_hash: str = "") -> None:
    """Close the open WebSockets that were opened with this access token, or with the token of
    this hash (its session just ended). Never raises."""
    if not token and not token_hash:
        return
    try:
        from vaf.harness.web_interface import WebInterfaceManager
        WebInterfaceManager().close_session_connections(token_hash or token_hash_for_db(token))
    except Exception as e:
        logger.debug("Closing the session's sockets failed: %s", e)


def _log_auth_failure(kind: str, request: Request, username: str = "", detail: str = "") -> None:
    """Record a failed login/2FA attempt in the security event log (never the
    password/code itself). Lazy + swallow-all: auditing must never break auth."""
    try:
        from vaf.core.security_events import log_security_event
        log_security_event(kind, ip=_client_ip(request), username=username, detail=detail)
    except Exception:
        pass


def _log_event(kind: str, request: Request, user, detail: str) -> None:
    """A change an account made to its own sign-in, in the security log. Never raises."""
    try:
        from vaf.core.security_events import log_security_event
        log_security_event(kind, ip=_client_ip(request), username=str(user.username or ""), detail=detail)
    except Exception:
        pass


def _cookie_max_age_for(token: str) -> int:
    """Cookie lifetime derived from the token's own exp claim.

    INVARIANT: the cookie must never outlive the JWT inside it. Hardcoded cookie
    lifetimes (30 days) longer than the JWT expiry (then 24h by default) left a
    present-but-expired cookie in the jar; the server-side route gate of that
    time (web/proxy.ts) correctly rejected it while a still-accepted bearer token
    bounced the client back - the / <-> /login navigation loop of the
    2026-07-22 live incident. Deriving the max_age here, at the single place
    that sets the cookie, removes that desync class structurally.
    """
    try:
        payload = decode_token(token)
        exp = payload.get("exp") if payload else None
        if isinstance(exp, (int, float)):
            remaining = int(exp - datetime.now(timezone.utc).timestamp())
            if remaining > 0:
                return remaining
    except Exception:
        pass
    # Fallback (fresh self-issued tokens always decode; this is belt-and-braces):
    # mirror the configured JWT expiry rather than any longer hardcoded value.
    try:
        from vaf.core.config import Config
        return int(float(Config.get("local_network_jwt_expiry_hours", 720)) * 3600)
    except Exception:
        return 24 * 3600


def _set_auth_cookie(request: Request, response: Response, token: str) -> None:
    """Set the auth cookie with dynamic Secure flag based on current request protocol.

    The max_age always comes from the token's exp claim (see _cookie_max_age_for);
    callers cannot pass a longer lifetime.
    """
    # Check if we are on HTTPS or behind an HTTPS proxy
    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"

    response.set_cookie(
        key=TOKEN_COOKIE,
        value=token,
        httponly=True,
        max_age=_cookie_max_age_for(token),
        samesite="lax",
        secure=is_https,
        path="/",
    )


# --- Request/Response models ---

class BootstrapRequest(BaseModel):
    username: str
    password: str
    # The name the agent calls itself, asked by the wizard the same way the
    # terminal setup asks it. Optional: an empty or missing value falls back to
    # the suggestion inside create_first_admin's workspace preparation.
    agent_name: Optional[str] = None
    # The first-run setup code (`vaf setup code`), needed from a browser that is not
    # on this machine (vaf/auth/user_admin.py).
    setup_code: Optional[str] = None


class SetupCodeRequest(BaseModel):
    code: str = ""


class LoginRequest(BaseModel):
    username: str
    password: str
    remember_me: bool = False


class Verify2FARequest(BaseModel):
    code: str
    temp_token: str
    # "My page can show backup codes". Without it none are made: an older page would not show them,
    # and the account would count codes nobody has.
    backup_codes: bool = False


class ChoosePasswordRequest(BaseModel):
    temp_token: str
    new_password: str
    backup_codes: bool = False


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str
    code: str = ""
    disconnect_apps: bool = False      # the account's paired Veyllo Apps are removed as well


class OwnCodeRequest(BaseModel):
    code: str = ""


class ReplaceSecondFactorRequest(BaseModel):
    current_password: str = ""
    code: str = ""
    # The paired Veyllo Apps go unless the person says otherwise. The other routes keep them: a new
    # authenticator app is mostly set up because a device is lost, sold or broken.
    disconnect_apps: bool = True


class ProgramTokenRequest(BaseModel):
    name: str = ""
    days: int = 30
    code: str = ""


class TestVeylloKeyRequest(BaseModel):
    api_key: str
    # Needed from a browser that is not on this machine, as for /bootstrap.
    setup_code: Optional[str] = None


# --- Endpoints ---

def _is_db_not_ready_error(exc: Exception) -> bool:
    """True for states expected while the stack is still booting: PostgreSQL not accepting
    connections yet (refused / "starting up"), transient overload, or the auth tables not
    created yet (the web server's background init may still be running). These must surface
    as a retryable 503, never as a hard 500 - the login page treats any needs-setup error as
    "no setup needed", so a fresh install would render login instead of the setup wizard.
    Permanent misconfiguration (DNS typo in the DSN, rejected credentials, missing
    role/database) is deliberately NOT matched: it must fail loudly, not look like a slow
    boot the frontend then polls against forever."""
    if isinstance(exc, socket.gaierror):
        return False  # unresolvable DB host = permanent DSN misconfig
    if isinstance(exc, OSError):
        return True
    s = str(exc).lower()
    if "pg_hba" in s or "password authentication failed" in s:
        return False  # the server is up and rejecting us - permanent
    # Missing auth TABLE = background init still running. Keep this narrower than a bare
    # "does not exist", which would also match permanent 'role/database ... does not exist'.
    if "undefinedtable" in s or ('relation "' in s and "does not exist" in s):
        return True
    return any(kw in s for kw in (
        "connect", "connection", "refused", "could not connect", "is the server running",
        "starting up", "shutting down", "in recovery", "too many clients", "too many connections",
    ))


def _temp_token(user) -> str:
    """The token of the step between the password and the second factor: it opens only
    /setup-2fa and /verify-2fa, for a quarter of an hour, and only while the account still has
    the password it was minted with (`pwv`). No browser keeps it: the page holds it in memory
    for the step."""
    return create_access_token(
        str(user.id),
        user.username,
        user.role,
        str(user.user_scope_id),
        expires_hours=TEMP_TOKEN_HOURS,
        is_2fa_verified=False,
        password_version=password_fingerprint(user.password_hash),
    )


def _new_password_token(user, *, app_code: bool) -> str:
    """The token of the step that replaces a password somebody else set. It is the step token of
    `_temp_token` with three claims more, so no route, page or socket takes it: `step`, which
    /choose-password alone asks for; whether the second factor was a code from the app (backup codes
    are then made, as at any sign-in); and the second factor itself, so a reset of it ends the step
    like a reset of the password does."""
    return create_access_token(
        str(user.id), user.username, user.role, str(user.user_scope_id),
        expires_hours=TEMP_TOKEN_HOURS, is_2fa_verified=False,
        password_version=password_fingerprint(user.password_hash),
        claims={"step": NEW_PASSWORD_STEP, "app_code": app_code,
                "factor": sign_in_state.factor_mark(user)},
    )


def _user_answer(user) -> dict:
    return {"id": str(user.id), "username": user.username, "role": user.role,
            "user_scope_id": str(user.user_scope_id)}


def _setup_code_required(request: Request) -> bool:
    """A browser that is not on this machine needs the first-run setup code, in every mode:
    the IP check admits the LAN, the VPN and on a VPS the provider's private network, and
    any of them would otherwise create the first admin."""
    from vaf.network.binding import is_localhost
    return not is_localhost(_client_ip(request))


@router.get("/needs-setup")
async def needs_setup(request: Request, present_name: bool = False):
    """
    Returns whether the first admin account must be created.
    Callable without auth. When true, show Create Admin flow instead of login.
    While PostgreSQL is still booting or the auth tables are still being created
    (both happen in parallel to this server on startup), responds 503 so the
    frontend keeps polling instead of falling back to the login form.
    `protocolVersion` stands in every answer: a sign-in page of one's own asks this before
    anybody is signed in, and no other promised route answers it then.
    """
    import asyncio
    last_exc: Exception | None = None
    # The keyring knows whether this installation has had an admin. Deleting, demoting or
    # deactivating every admin row in the database does not make it a fresh install again.
    if account_seal.admin_established():
        return {"needs_setup": False, "protocolVersion": PROTOCOL_VERSION}
    for attempt in range(3):
        try:
            async with get_auth_db() as db:
                result = await db.execute(
                    select(LocalUser).where(LocalUser.role == "admin", LocalUser.is_active == True)
                )
                has_admin = result.scalar_one_or_none() is not None
            if has_admin:
                return {"needs_setup": False, "protocolVersion": PROTOCOL_VERSION}
            # The suggestion travels with the answer so the wizard's name step can
            # offer the same shape the terminal setup offers - generated HERE, not
            # duplicated in JavaScript, which is also why the dice button in the
            # wizard simply asks this endpoint again. A page that asks for it (`present_name`)
            # gets the name the agent has already, but not a browser that has not shown the setup
            # code yet (`check_setup_code` answers it).
            from vaf.auth.user_admin import present_agent_name, suggest_agent_name
            from vaf.core.inference_profile import current as inference_profile
            # The profile tells the wizard whether skipping the provider step leaves a
            # local model to fall back on (only while no admin exists, like the rest).
            stranger = _setup_code_required(request)
            present = await asyncio.to_thread(present_agent_name) if present_name and not stranger else ""
            answer = {"needs_setup": True, "agent_name_suggestion": present or suggest_agent_name(),
                      "inference_profile": inference_profile(),
                      "setup_code_required": stranger,
                      "protocolVersion": PROTOCOL_VERSION}
            if answer["inference_profile"] == "local":
                # The wizard's engine choice: the verdict's class only. No GPU name or
                # numbers, since this answer needs no session; worked out once per process
                # (support_class), never per request, and never a reason to refuse setup.
                from starlette.concurrency import run_in_threadpool
                from vaf.core.local_engine import support_class
                verdict = await run_in_threadpool(support_class)
                if verdict is not None:
                    answer["vllm_support"] = {"level": verdict[0], "code": verdict[1]}
            return answer
        except Exception as exc:
            if not _is_db_not_ready_error(exc):
                raise
            last_exc = exc
            if attempt < 2:
                await asyncio.sleep(1.5)
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database is starting up",
    ) from last_exc


def _bring_whatsapp_along() -> None:
    """The WhatsApp login linked before the account, under the account's name. The bridge runs in
    this process and stops for it. Never fails the set-up: the next start finishes it."""
    from vaf.core.config import local_admin_former
    from vaf.auth.owner_claim import claim_names
    from vaf.core.whatsapp_auth import get_whatsapp_auth_dir, is_one_folder_name
    try:
        logins = [get_whatsapp_auth_dir(old) for old in local_admin_former(Config.load())["names"]
                  if is_one_folder_name(old) and get_whatsapp_auth_dir(old).exists()]
        if logins:
            from vaf.api.whatsapp_bridge import run_while_stopped
            run_while_stopped(lambda: claim_names(move_login=True), logins)
    except Exception as e:
        logger.warning("The WhatsApp login moves to the new account at the next start: %s", e)


@router.post("/bootstrap")
async def bootstrap(body: BootstrapRequest, request: Request, response: Response):
    """
    Create the first admin account. Only allowed when no admin exists. No auth required.

    On success the cookie carries the wizard's own session for its remaining steps (the soul,
    the settings), and the answer carries the step token for the second factor
    (`temp_token`, what /login answers a correct password with). No access token goes into
    JSON: the browser keeps only the HttpOnly cookie, which no page script can read.
    """
    try:
        async with get_auth_db() as db:
            # The account and everything that identifies it live in
            # vaf/auth/user_admin.py, so the terminal setup (`vaf setup`)
            # creates the exact same thing this route does. What stays here is
            # what only a browser needs: tokens, a session row and the cookie.
            from vaf.auth.user_admin import UserAdminError, create_first_admin
            try:
                new_user = await create_first_admin(
                    db, username=body.username, password=body.password,
                    agent_name=(body.agent_name or "").strip() or None,
                    setup_code=body.setup_code,
                    require_setup_code=_setup_code_required(request),
                )
            except UserAdminError as e:
                # The code travels with the sentence: a wrong setup code (a 401 the address
                # window counts) sends the wizard back to the step that asks for it, and a
                # refused user name or password (`username_characters`, `password_too_short`)
                # is said in the reader's language, with the numbers it names (`params`).
                return JSONResponse(status_code=e.http_status,
                                    content={"detail": e.message, "code": e.code,
                                             **({"params": e.params} if e.params else {})})
            await asyncio.to_thread(_bring_whatsapp_along)

            # The wizard's own session, for its remaining steps (the soul, the settings). It is
            # past the second factor before one exists, so it lives an hour, not the 30 days a
            # sign-in gets; the wizard's 2FA step ends it (_complete_sign_in).
            from vaf.network.binding import is_localhost
            access = create_access_token(
                str(new_user.id),
                new_user.username,
                new_user.role,
                str(new_user.user_scope_id),
                expires_hours=BOOTSTRAP_SESSION_HOURS,
                is_2fa_verified=True,
                this_machine=is_localhost(_client_ip(request)),
            )
            await open_session(db, new_user, access, ip=_client_ip(request),
                               user_agent=request.headers.get("user-agent", ""))

        _set_auth_cookie(request, response, access)
        return {
            "temp_token": _temp_token(new_user),
            "user": {**_user_answer(new_user), "requires_2fa_setup": new_user.requires_2fa_setup},
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Bootstrap failed: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Setup failed: {describe_error(e)}",
        ) from e


@router.post("/setup-code")
async def check_setup_code(body: SetupCodeRequest, request: Request):
    """First run only: whether a code is the setup code `vaf setup code` shows, so the wizard
    can say so before the rest of the setup is typed. 401 (counted by the address window,
    `_RATE_LIMITED_PATHS`) for a wrong one, 403 once this installation has an admin. A right one
    also answers the name the agent has already (`agent_name_suggestion`), when it has one."""
    import asyncio
    if account_seal.admin_established():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Setup already completed")
    from vaf.auth.user_admin import present_agent_name, setup_code_matches
    if not await asyncio.to_thread(setup_code_matches, body.code):
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED,
                            content={"detail": "The setup code is not right. Show it with "
                                               "`vaf setup code` in a terminal on the machine "
                                               "VAF runs on.", "code": "setup_code"})
    present = await asyncio.to_thread(present_agent_name)
    return {"ok": True, **({"agent_name_suggestion": present} if present else {})}


@router.post("/test-veyllo-key")
async def test_veyllo_key(body: TestVeylloKeyRequest, request: Request):
    """
    First-run-only: validate a Veyllo API key during onboarding (before an admin exists, so there is
    no session yet). Server-side so the key isn't exposed cross-origin and CORS doesn't block it.
    Gated exactly like /bootstrap (refuses once an admin exists) so it can't be abused as an open
    key-probe oracle; also rate-limited (see _RATE_LIMITED_PATHS). Returns {"ok": bool}.
    """
    # First-run gate: only usable while no admin exists, by the keyring and by the table.
    if account_seal.admin_established():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Setup already completed")
    try:
        async with get_auth_db() as db:
            result = await db.execute(
                select(LocalUser).where(LocalUser.role == "admin", LocalUser.is_active == True)
            )
            if result.scalar_one_or_none() is not None:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Setup already completed")
    except HTTPException:
        raise
    except Exception:
        # If the DB can't be reached we can't prove first-run -> refuse (fail closed).
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Setup state unavailable")

    # A browser that is not on this machine needs the setup code here as at /bootstrap: this
    # route tests any key against the provider for whoever asks while no admin exists, which
    # made it a key-validity oracle for every admitted address. The wizard
    # has the code from its first step. A wrong one is a 401 the address window counts.
    if _setup_code_required(request):
        import asyncio
        from vaf.auth.user_admin import setup_code_matches
        if not await asyncio.to_thread(setup_code_matches, body.setup_code or ""):
            return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED,
                                content={"detail": "The setup code is not right.", "code": "setup_code"})

    api_key = (body.api_key or "").strip()
    if not api_key:
        return {"ok": False, "error": "empty"}

    ok = False
    try:
        import httpx
        base = (Config.load().get("veyllo_base_url") or "https://api.veyllo.app/v1").rstrip("/")
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"{base}/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10.0,
            )
        ok = resp.status_code == 200
    except Exception as e:
        logger.info("Veyllo key test failed: %s", e)
        ok = False

    if not ok:
        # Feed the shared per-IP rate limiter (this route returns 200 even on failure).
        try:
            from vaf.auth.rate_limit import client_key, record_login_failure
            record_login_failure(client_key(request))
        except Exception:
            pass
    return {"ok": ok}


async def _second_factor_step_token(token: str, client_ip: Optional[str] = None,
                                    step: str = "") -> Optional[dict]:
    """The decoded token a step of the sign-in (/setup-2fa, /verify-2fa, /choose-password) was
    called with, or None.

    The three routes are exempt from the middleware, so they make its check themselves. They used
    to check only the signature: a token whose session had ended (a logout, an admin's 2FA
    reset, a terminal reset) still enrolled a new second factor and came back as a live
    session (measured: setup-2fa 200, verify-2fa 200, and the new token answered as the
    account). A token from after the second factor (the bootstrap's, a signed-in account's)
    must stand like on every other route; a token from before it is checked against the
    password it was minted with (`_minted_with_current_password`). `step` is the claim the token
    has to carry: the token of one step does not open another.

    The keys of the whole step are asked for here, before the row is locked (`need_keys`): one that
    cannot be read is this machine's fault, not a wrong token."""
    second_factor.need_keys()
    payload = access_claims(token)[0] if token else None
    if not payload or str(payload.get("step") or "") != step:
        return None
    if payload.get("is_2fa_verified") is True:
        from vaf.auth.middleware import token_account_stands
        if not await token_account_stands(payload, token, client_ip=client_ip):
            return None
    return payload


def _minted_with_current_password(payload: dict, user) -> bool:
    """A token from before the second factor works only while the account still has the
    password it was minted with: a reset password must not leave a waiting temp token that
    enrolls the old password holder's own second factor."""
    if payload.get("is_2fa_verified") is True:
        return True
    import hmac
    from vaf.auth.crypto import password_fingerprint
    return hmac.compare_digest(str(payload.get("pwv") or ""),
                               password_fingerprint(getattr(user, "password_hash", None)))


def qr_png_base64(text: str) -> str:
    """`text` as a QR code, a PNG in base64, rendered on this machine. Every QR the web UI
    shows comes from here, because what a QR carries is a credential (a 2FA secret, a pairing
    value): a renderer elsewhere would receive it in its request. The caller answers it
    `no-store` and never logs it."""
    buf = io.BytesIO()
    qrcode.make(text).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


@router.post("/setup-2fa")
async def setup_2fa(request: Request):
    """
    Generate TOTP secret and QR code for 2FA setup. Requires Bearer token.
    """
    token = presented_token(request)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    payload = await _second_factor_step_token(token, _client_ip(request))
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    user_id = payload.get("sub")
    async with get_auth_db() as db:
        user = await account_seal.row_for_update(
            db, LocalUser.id == uuid_module.UUID(user_id), LocalUser.is_active == True)  # noqa: E712
        if not user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        if not _minted_with_current_password(payload, user):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
        if not account_seal.check(user, where="/api/auth/setup-2fa", ip=_client_ip(request)):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=account_seal.REFUSAL_LOGIN)

        # Check if user already has 2FA configured and verified
        if user.totp_secret and user.totp_nonce and not user.requires_2fa_setup:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="2FA already configured"
            )

        secret = generate_totp_secret()
        uri = get_totp_uri(secret, user.username, issuer="VAF")
        ciphertext, nonce = encrypt_totp_secret(secret)
        user.totp_secret = ciphertext
        user.totp_nonce = nonce
        user.requires_2fa_setup = True
        await db.commit()

    # `secret` (base32) is returned so the UI can show it under the QR for manual entry
    # in an authenticator app. The QR already encodes it; this endpoint is auth-required.
    # The answer carries the TOTP secret twice, so no cache may keep it.
    return JSONResponse(content={"qr_code_base64": qr_png_base64(uri), "secret": secret},
                        headers={"Cache-Control": "no-store"})


@router.post("/verify-2fa")
async def verify_2fa(body: Verify2FARequest, request: Request, response: Response):
    """
    Verify the code and complete the sign-in (_complete_sign_in). The session's token goes into
    the HttpOnly cookie only, never into JSON: a page script must not be able to read it.
    """
    payload = await _second_factor_step_token(body.temp_token, _client_ip(request))
    if payload is None:
        _log_auth_failure("twofa_failed", request, detail="invalid temp token")
        # The code lets the page say what happened: most often the 15 minutes of the step ran
        # out, and "invalid code" would send the person typing codes into an expired step.
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED,
                            content={"detail": "Invalid temp token", "code": "sign_in_expired"})

    user_id = payload.get("sub")
    code = body.code or ""
    user_id_uuid = uuid_module.UUID(user_id)

    async with get_auth_db() as db:
        user = await account_seal.row_for_update(
            db, LocalUser.id == user_id_uuid, LocalUser.is_active == True)  # noqa: E712
        if user is not None and not _minted_with_current_password(payload, user):
            _log_auth_failure("twofa_failed", request, username=user.username or "",
                              detail="temp token from before a password change")
            # The same answer as an expired step: what the page should say is the same (sign
            # in again), and a holder of the old token learns nothing more from it.
            return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED,
                                content={"detail": "Invalid temp token", "code": "sign_in_expired"})
        if user is not None and payload.get("is_2fa_verified") is True and sign_in_state.must_change(user):
            # No password was checked on the way to this token (a token for programs, the wizard's
            # session), so it does not lead to the step that replaces the password.
            return _sign_in_over(request, user, "a token from after the sign-in, and a new password is due")
        if user is not None and not account_seal.check(user, where="/api/auth/verify-2fa",
                                                       ip=_client_ip(request)):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=account_seal.REFUSAL_LOGIN)
        if not user or not user.totp_secret or not user.totp_nonce:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="2FA not set up")

        reason = second_factor.check_second_factor(user, code, ip=_client_ip(request), backup=True)
        if reason == second_factor.THROTTLED:
            from vaf.auth.rate_limit import too_many_attempts
            return too_many_attempts(second_factor.held_for(user))
        if reason == second_factor.UNREADABLE:
            # The key of this installation is another one than the secret was stored under.
            sign_in_state.forget_second_factor(user)
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="2FA was reset (e.g. after config or restart). Please log in again and set up 2FA with the new QR code.",
            )
        if reason == second_factor.SPENT:
            # A right code, used already (a double submit): not a guess, so not a 401 the
            # address window counts.
            return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST,
                                content={"detail": SPENT_CODE_TEXT, "code": "code_spent"})
        if reason == second_factor.BACKUP_SPENT:
            return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={
                "detail": user_admin.BACKUP_CODE_SPENT, "code": "backup_code_spent"})
        if reason is not None:
            # 401 like a wrong password, so the address window counts it: as a 400 it was
            # counted nowhere, and whoever had the password guessed the six digits without
            # limit for the temp token's whole life (measured: 30 wrong codes, zero 429).
            # The account's own window counts it too (check_second_factor).
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid code")

        second_factor.signed_in(user)
        user.requires_2fa_setup = False
        user.last_login = utc_now_naive()
        app_code = not sign_in_state.backup_code(code)
        # One commit: the code that was used, and what it opened.
        await db.commit()
        second_factor.backup_code_accepted(user, code, ip=_client_ip(request))

        return await _finish_sign_in(db, request, response, user, app_code=app_code,
                                     backup_codes=body.backup_codes)


def _first_backup_codes(user, *, app_code: bool, wanted: bool) -> list:
    """Backup codes for an account that has no unused one, when the page can show them, at a sign-in
    with the app: whoever came in with a backup code may not have the app any more, and new codes are
    made with its code only. The caller holds the row's lock and commits."""
    if not (wanted and app_code) or sign_in_state.codes_left(user):
        return []
    try:
        return sign_in_state.make_codes(user)
    except Exception as e:
        # The codes can wait for the next sign-in; this one must not.
        logger.warning("No backup codes were made at this sign-in: %s", describe_error(e))
        return []


def _sign_in_over(request: Request, user, detail: str) -> JSONResponse:
    """This sign-in, or the step it waits in, does not stand any more: the person starts again."""
    _log_auth_failure("twofa_failed", request, username=str(getattr(user, "username", "") or ""),
                      detail=detail)
    return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED,
                        content={"detail": "This sign-in step is over. Sign in again.",
                                 "code": "sign_in_expired"})


async def _finish_sign_in(db, request: Request, response: Response, user, *, app_code: bool = False,
                          backup_codes: bool = False):
    """The password, and the second factor where there is one, are right and stored. A password
    somebody else set is replaced first: until then there is no session and no cookie, so there is
    no list of routes that are closed meanwhile and no route it could miss. Else the sign-in
    completes. `backup_codes`: the page can show new ones, and this answer is the only time it does.
    `app_code`: the code came from the app."""
    if sign_in_state.must_change(user):
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, headers=_NO_STORE, content={
            "detail": PASSWORD_CHANGE_TEXT, "code": "password_change_required",
            "temp_token": _new_password_token(user, app_code=app_code)})
    codes = await _complete_sign_in(db, request, response, user, app_code=app_code,
                                    backup_codes=backup_codes)
    if isinstance(codes, Response):
        return codes
    if codes:
        response.headers.update(_NO_STORE)
    return {"ok": True, **({"backup_codes": codes} if codes else {})}


def _coded(e) -> dict:
    """What a refusal of vaf/auth/user_admin.py says to a page: the sentence, its code and the
    numbers in it."""
    return {"detail": e.message, "code": e.code, **({"params": e.params} if e.params else {})}


@router.post("/choose-password")
async def choose_password(body: ChoosePasswordRequest, request: Request, response: Response):
    """The person replaces a password an administrator set and is then signed in: the step
    `/login` or `/verify-2fa` asked for with `password_change_required`, and its `temp_token`.

    The token stands for the password and the second factor it was made after, and for an account
    whose password is still to be replaced; the row is asked again under its lock, so a second
    request with one token, and one after another reset, changes nothing (401 `sign_in_expired`)."""
    def _stands(row) -> bool:
        return (row is not None and _minted_with_current_password(payload, row)
                and payload.get("factor") == sign_in_state.factor_mark(row)
                and sign_in_state.must_change(row))

    def _refused(row):
        if not _stands(row):
            return _sign_in_over(request, row, "choose-password: the step is over")
        if not account_seal.check(row, where="/api/auth/choose-password", ip=_client_ip(request)):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=account_seal.REFUSAL_LOGIN)
        return None

    payload = await _second_factor_step_token(body.temp_token, _client_ip(request), NEW_PASSWORD_STEP)
    if payload is None or payload.get("is_2fa_verified") is True:
        return _sign_in_over(request, None, "choose-password: the step is over")
    mine = (LocalUser.id == uuid_module.UUID(payload["sub"]), LocalUser.is_active == True)  # noqa: E712
    async with get_auth_db() as db:
        user = (await db.execute(select(LocalUser).where(*mine))).scalar_one_or_none()
    refused = _refused(user)
    if refused is not None:
        return refused
    # No database session is open while the passwords are hashed, as at `/login`.
    try:
        new_hash = await user_admin.judged_new_password(user, body.new_password)
    except user_admin.UserAdminError as e:
        return JSONResponse(status_code=e.http_status, content=_coded(e))
    async with get_auth_db() as db:
        user = await account_seal.row_for_update(db, *mine)
        refused = _refused(user)
        if refused is not None:
            return refused
        user.password_hash = new_hash
        sign_in_state.set_must_change(user, False)
        await db.commit()
        owner_password.mirror_if_owner(user.password_hash, username=user.username,
                                       user_scope_id=user.user_scope_id)
        _log_event("password_changed", request, user, "chosen at the sign-in")
        return await _finish_sign_in(db, request, response, user,
                                     app_code=payload.get("app_code") is True,
                                     backup_codes=body.backup_codes)


# How long an address that completed a sign-in for an account stays exempt from that
# account's window: the owner's own devices keep working while a stranger holds the name.
_KNOWN_ADDRESS_DAYS = 30


def _sign_in_hours(request: Request) -> Optional[float]:
    """The lifetime of a completed sign-in: 30 days on this machine, else the configured one
    (None). Keyed on the REAL client: behind the integrated HTTPS proxy every LAN device also
    arrives as 127.0.0.1."""
    from vaf.network.binding import is_localhost
    return LOCAL_SESSION_HOURS if is_localhost(_client_ip(request)) else None


def _granted_for(user) -> tuple:
    """What a sign-in was let in with. Another password or second factor is another sign-in."""
    return (user.password_hash, sign_in_state.factor_mark(user), bool(user.requires_2fa_setup))


async def _complete_sign_in(db, request: Request, response: Response, user, *, app_code: bool = False,
                            backup_codes: bool = False):
    """The one place a sign-in after the second factor ends: `/verify-2fa`, `/choose-password` and
    `/login` for an account without one come here (they once each minted, opened the session and set the
    cookie by hand, and the 30 days for the machine itself sat only in the branch no account
    VAF creates reaches). Mints the token, asks whether this address completed a sign-in for
    the account within 30 days BEFORE the new row makes it known, opens the session, ends the
    session of the cookie this browser carried (every sign-in left the previous one of the same
    browser live for its whole life), sets the cookie, and for a new address on another device
    records `login_new_address` and tells the account (vaf/auth/sign_in_alerts.py).

    The caller stored its part in a commit of its own. The session opens in the commit that reads
    the account again under its lock: a reset, a deactivation or a changed record in between leaves
    no session and no cookie, and the refusal is returned (401 `sign_in_expired`). A reset that
    comes later finds the session and ends it. Else the account's first backup codes, [] when there
    are none to show: made in that commit too, so a refused sign-in stores none nobody saw."""
    from vaf.network.binding import is_localhost
    ip = _client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    access = create_access_token(
        str(user.id),
        user.username,
        user.role,
        str(user.user_scope_id),
        expires_hours=_sign_in_hours(request),
        is_2fa_verified=True,
        this_machine=is_localhost(ip),
    )
    granted, known = _granted_for(user), True
    if not is_localhost(ip):
        try:
            known = await signed_in_from(db, user.username, ip, days=_KNOWN_ADDRESS_DAYS)
        except Exception as e:
            logger.warning("Whether the address is known could not be asked; no alert: %s", e)
    row = await account_seal.row_for_update(
        db, LocalUser.id == user.id, LocalUser.is_active == True)  # noqa: E712
    if (row is None or _granted_for(row) != granted or sign_in_state.must_change(row)
            or not account_seal.check(row, where="sign-in", ip=ip)):
        # Said before the rollback: after it the row can only be read by asking the store again.
        refused = _sign_in_over(request, row or user, "the account changed during the sign-in")
        await db.rollback()
        return refused
    codes = _first_backup_codes(row, app_code=app_code, wanted=backup_codes)
    await open_session(db, row, access, ip=ip, user_agent=user_agent)      # commits
    previous = cookie_token(request)
    if previous and previous != access:
        try:
            await end_session(db, previous)
            close_session_sockets(previous)
        except Exception as e:
            logger.warning("The session this browser signed in over was not ended: %s", e)
    _set_auth_cookie(request, response, access)
    if not known:
        from vaf.auth import sign_in_alerts
        from vaf.auth.sessions import device_label
        device = device_label(user_agent)
        try:
            from vaf.core.security_events import log_security_event
            log_security_event("login_new_address", ip=ip, username=str(user.username or ""),
                               detail=device)
        except Exception:
            pass
        sign_in_alerts.new_address(user, ip, user_agent)
    return codes


async def _account_window_refusal(request: Request, username: str):
    """The account window is closed for this name: its refusal, or None when this client is
    not held by it. A held account costs no hashing, and the answer is the same for known and
    unknown names.

    Not held: the machine itself, and an address that completed a sign-in for this account
    before (vaf/auth/rate_limit.py). Both are still held by the address window."""
    from vaf.auth.rate_limit import account_refusal_is_new, announce_throttled, too_many_attempts
    from vaf.network.binding import is_localhost
    ip = _client_ip(request)
    if is_localhost(ip):
        return None
    try:
        async with get_auth_db() as db:
            if await signed_in_from(db, username, ip, days=_KNOWN_ADDRESS_DAYS):
                return None
    except Exception as e:
        logger.warning("Known-address lookup failed, the account window holds: %s", e)
    if account_refusal_is_new(username):
        announce_throttled(ip, username, "account", "/api/auth/login")
        # Once per closure: the account and the admin hear that the password is being guessed.
        from vaf.auth import sign_in_alerts
        from vaf.auth.rate_limit import window_minutes
        sign_in_alerts.password_guessing(username, window_minutes())
    return too_many_attempts()


@router.post("/login")
async def login(body: LoginRequest, request: Request, response: Response):
    """
    Username/password login. If user has 2FA, returns temp_token for verify-2fa.
    """
    from vaf.auth.rate_limit import release_account_attempt, reserve_account_attempt
    username_clean = (body.username or "").strip()
    # The account window counts this login BEFORE anything is awaited (check and count in one
    # step) and takes it back once the login did not fail: checked here and counted after the
    # awaited password work, a burst of concurrent logins all passed (measured: 60 of 60
    # reached the password check, threshold 10). A client the closed window does not hold
    # (the machine itself, a known address) goes on uncounted and is counted if it fails.
    attempt = {"mark": reserve_account_attempt(username_clean), "failed": False}
    if attempt["mark"] is None:
        refusal = await _account_window_refusal(request, username_clean)
        if refusal is not None:
            return refusal
    try:
        return await _sign_in(body, request, response, username_clean, attempt)
    finally:
        if not attempt["failed"]:
            release_account_attempt(username_clean, attempt["mark"])


async def _sign_in(body: LoginRequest, request: Request, response: Response,
                   username_clean: str, attempt: dict):
    """The login past the account window. Sets attempt["failed"] for a wrong password or an
    unknown name, the only outcomes the account window keeps."""
    from vaf.auth.rate_limit import record_account_failure

    def _refuse(detail: str):
        attempt["failed"] = True
        if attempt["mark"] is None:
            record_account_failure(username_clean)
        _log_auth_failure("login_failed", request, username=username_clean, detail=detail)
        return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")

    # The lookup, the password check and the writes are three steps, and no database session
    # is open while the check waits: the Argon2 pool has two workers, so a burst of logins
    # queues there, and logins from many addresses for many names pass both windows. Each one
    # held its session, a connection on the service's off-main-thread engines, for the whole
    # wait (measured: 40 sessions open at once for 40 logins), so a burst could take the
    # connections the session and standing checks of every other request need.
    async with get_auth_db() as db:
        row = await account_named(db, username_clean, LocalUser.id, LocalUser.password_hash,
                                  where=(LocalUser.is_active == True,))  # noqa: E712
    # Exactly one Argon2 verification per login that passes the windows, a name without an
    # account included (against a dummy hash), so the answer's timing does not say which
    # names exist; on its own pool, so logins never stall the chats on this loop.
    password_ok = await verify_password_async(row.password_hash if row else None,
                                              body.password or "")
    if not row or not password_ok:
        raise _refuse("unknown user" if not row else "wrong password")
    second_factor.need_keys()
    async with get_auth_db() as db:
        user = await account_seal.row_for_update(
            db, LocalUser.id == row.id, LocalUser.is_active == True)  # noqa: E712
        # Deactivated or given a new password while the check ran: the password that was
        # checked is not this account's any more.
        if user is None or user.password_hash != row.password_hash:
            raise _refuse("account changed during the login")
        # After the password, so a stranger learns nothing about a row; before the terminal
        # door's hash copy below and before any token, so a hash set in the database alone
        # neither signs in nor unlocks the terminal.
        if not account_seal.check(user, where="/api/auth/login", ip=_client_ip(request)):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=account_seal.REFUSAL_LOGIN)

        # A secret stored under another key than this installation has can never check a code
        # again: the person sets 2FA up anew now, instead of failing later in /verify-2fa.
        if sign_in_state.factor_is_set_up(user) and second_factor.stored_secret(user) is None:
            sign_in_state.forget_second_factor(user)

        user.last_login = utc_now_naive()
        await db.commit()

        # Backfill the terminal door's hash copy. Every installation that
        # predates the door has an admin account whose password was set before
        # any mirroring existed, so without this the terminal would stay open
        # forever and tell the user no password was set. A verified login is the
        # one moment the correct hash and the confirmed identity are both here.
        # After the commit: it may ask the keyring, and the row is locked until then.
        owner_password.mirror_if_owner(user.password_hash, username=user.username,
                                       user_scope_id=user.user_scope_id,
                                       temporary=sign_in_state.must_change(user))

        # Check if 2FA is required
        has_2fa_configured = user.totp_secret and user.totp_nonce and not user.requires_2fa_setup
        needs_2fa_setup = user.requires_2fa_setup
        is_2fa_verified = not (needs_2fa_setup or has_2fa_configured)

        if not is_2fa_verified:
            # The step token: a quarter of an hour for the code, not the day it used to live.
            temp = _temp_token(user)

    if not is_2fa_verified:
        return {
            "requires_2fa": True,
            "needs_2fa_setup": needs_2fa_setup,  # True = show QR code, False = only code input
            "temp_token": temp,
        }

    # An account without a second factor: the sign-in completes here, as after the code. The
    # token is in the cookie only. remember_me changes nothing: the lifetime is the token's.
    async with get_auth_db() as db:
        done = await _finish_sign_in(db, request, response, user)
    return done if isinstance(done, Response) else {"user": _user_answer(user)}


def _presented_tokens(request: Request) -> list[str]:
    """Every token of the request, a program's Bearer token before the browser's cookie, so a
    stale cookie in the same client cannot shadow a valid one. `/me` tries them in this order and
    a logout ends them all."""
    return [t for t in dict.fromkeys((bearer_token(request), cookie_token(request))) if t]


async def _me_user_from_token(token: str) -> dict | None:
    """Resolve current user for one access JWT, or None to try the next candidate."""
    payload, reason = access_claims(token)
    if reason:
        return None
    user_id_str = payload.get("sub")
    if not user_id_str:
        return None
    try:
        user_id = uuid_module.UUID(user_id_str)
    except (ValueError, TypeError) as e:
        logger.warning("Invalid UUID in token sub: %s", e)
        return None

    import asyncio as _asyncio

    _DB_RETRIES = 5
    _DB_RETRY_DELAY = 1.0  # seconds between attempts

    for _attempt in range(_DB_RETRIES):
        try:
            async with get_auth_db() as db:
                result = await db.execute(
                    select(LocalUser).where(LocalUser.id == user_id, LocalUser.is_active == True)
                )
                user = result.scalar_one_or_none()
                if not user or not account_seal.check(user, where="/api/auth/me"):
                    return None

                # The one liveness rule (vaf/auth/sessions.py): active, not expired, and for a
                # sign-in from another device used within the inactivity limit.
                from vaf.auth import sessions as _sessions
                session = (await db.execute(
                    select(UserSession).where(UserSession.token_hash == token_hash_for_db(token))
                )).scalar_one_or_none()
                if session is None or not _sessions.session_row_live(
                        session.is_active, session.expires_at, session.last_activity,
                        session.device_info, _sessions.utc_now_naive()):
                    return None

                return {
                    "id": str(user.id),
                    "username": user.username,
                    "role": user.role,
                    "user_scope_id": str(user.user_scope_id),
                }
        except HTTPException:
            raise
        except OSError:
            pass  # connection refused — retry
        except Exception as _db_err:
            _err_str = describe_error(_db_err).lower()
            # Transient states must be RETRIED (not 401'd): a restart leaves Postgres briefly
            # "starting up" (asyncpg CannotConnectNowError) — that message has no "connect" keyword, so
            # it used to escape here → /me returned 401 + cleared the cookie → the user got logged out
            # after every backend/Docker restart. Include the PG startup/shutdown/recovery/overload states.
            if not any(kw in _err_str for kw in (
                "connect", "connection", "refused", "could not connect", "is the server running",
                "starting up", "shutting down", "in recovery", "too many clients", "too many connections",
            )):
                raise
            # transient DB error — retry

        if _attempt < _DB_RETRIES - 1:
            logger.warning("DB not ready for /me (attempt %d/%d) — retrying in %.0fs", _attempt + 1, _DB_RETRIES, _DB_RETRY_DELAY)
            await _asyncio.sleep(_DB_RETRY_DELAY)

    # All retries exhausted — fall back to JWT-only (DB temporarily unavailable)
    logger.warning("DB unavailable after %d retries for /me - falling back to JWT-only auth for user %s", _DB_RETRIES, payload["username"])
    return {
        "id": str(user_id),
        "username": payload["username"],
        "role": payload.get("role", "user"),
        "user_scope_id": payload["user_scope_id"],
    }


@router.get("/me")
async def me(request: Request, response: Response):
    """Get current user from JWT (Bearer preferred, then cookie). Validates user and session exist in DB."""
    try:
        for token in _presented_tokens(request):
            user_dict = await _me_user_from_token(token)
            if user_dict:
                return user_dict
        # Return JSONResponse directly so Set-Cookie (clear) is preserved.
        # HTTPException creates a new response object and drops headers set on `response`.
        resp = JSONResponse(status_code=401, content={"detail": "Not authenticated"})
        resp.delete_cookie(key=TOKEN_COOKIE, path="/")
        return resp
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unexpected error in /me: %s", e)
        resp = JSONResponse(status_code=401, content={"detail": "Auth session error"})
        resp.delete_cookie(key=TOKEN_COOKIE, path="/")
        return resp


@router.post("/logout")
async def logout(request: Request, response: Response):
    """End the session of every presented token (Bearer and cookie), then clear the cookie.

    Logging out used to delete the cookie and nothing else: the token itself kept answering
    200 for its whole life (measured), so a token copied from a shared or stolen device
    outlived every sign-out. A tokenless caller only loses the cookie, as before. The sockets
    opened with those tokens close too: a socket is checked only at its handshake."""
    tokens = _presented_tokens(request)
    if tokens:
        try:
            async with get_auth_db() as db:
                for token in tokens:
                    await end_session(db, token)
        except Exception as e:
            logger.warning("Logout could not end the session: %s", e)
        for token in tokens:
            close_session_sockets(token)
    response.delete_cookie(key=TOKEN_COOKIE, path="/")
    return {"ok": True}


async def _caller_account(db, request: Request):
    """The account an own-account route acts on: the authenticated caller's, and for the
    tokenless desktop the machine owner's account (by its configured name). None when there
    is no such active account, and for a sign-in that carries no usable id. One resolution for the password change, the session list and
    tokens for programs."""
    caller = signed_in_identity(request)
    if caller is not None:
        try:
            wanted = uuid_module.UUID(str(caller.get("user_id")))
        except ValueError:
            return None
        return (await db.execute(select(LocalUser).where(
            LocalUser.id == wanted, LocalUser.is_active == True))).scalar_one_or_none()  # noqa: E712
    return await account_named(db, get_local_admin_username(),
                               where=(LocalUser.is_active == True,))  # noqa: E712


_NO_ACCOUNT = "No account to show the sessions of"


@router.get("/sessions")
async def own_sessions(request: Request):
    """The caller's live sessions (browsers, this computer, tokens for programs), most recent
    use first; `current` marks the one this request came with. Never a token or its hash."""
    from vaf.auth import sessions
    async with get_auth_db() as db:
        user = await _caller_account(db, request)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_ACCOUNT)
        listed = await sessions.list_account_sessions(db, user.id,
                                                       current_token=presented_token(request))
    return {"sessions": listed, "idle_days": sessions.idle_days()}


@router.delete("/sessions/{session_id}")
async def end_own_session(session_id: str, request: Request):
    """Sign one device out, or revoke one token for programs: only a session of the caller's
    own account (404 for an unknown one or another account's), and not the session this
    request came with (409 `current`; signing out is the way there). Its open sockets close."""
    from vaf.auth import sessions
    from vaf.auth.models import UserSession
    async with get_auth_db() as db:
        user = await _caller_account(db, request)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_ACCOUNT)
        try:
            wanted = uuid_module.UUID(session_id)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such session")
        row = (await db.execute(select(UserSession.token_hash).where(
            UserSession.id == wanted, UserSession.user_id == user.id,
            UserSession.is_active == True))).first()  # noqa: E712
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such session")
        current = presented_token(request)
        if current and row[0] == token_hash_for_db(current):
            return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={
                "detail": "This is the session you are using; sign out instead.", "code": "current"})
        ended = await sessions.end_account_session(db, user.id, wanted)
    if not ended:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such session")
    close_session_sockets(token_hash=ended)
    return {"ok": True}


@router.post("/sessions/end-others")
async def end_other_sessions(request: Request):
    """Every session of the caller's account but the one this request came with ends: the
    other devices and the tokens for programs. The account's open sockets close; the current
    device reconnects with its cookie, as after a password change."""
    async with get_auth_db() as db:
        user = await _caller_account(db, request)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_ACCOUNT)
        ended = await end_account_sessions(db, user.id, keep_token=presented_token(request))
        scope, username = str(user.user_scope_id or ""), str(user.username or "")
    close_account_sockets(scope)
    await disconnect_apps(scope, by=username, reason="signed out every other device")
    return {"ended": ended}


async def disconnect_apps(scope: str, *, by: str, reason: str) -> Optional[int]:
    """The account's Veyllo App devices are devices too: where it signs its devices out, they pair
    again, and after a new password or second factor they do when the person asked for it. How many
    were removed, or None when that failed. Never raises: the change it belongs to has happened."""
    from vaf.core.app_link import pairing
    try:
        return await asyncio.to_thread(pairing.disconnect_account, scope, by=by, reason=reason)
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not remove the account's Veyllo App devices: %s", e)
        return None


def own_second_factor_refusal(user, code, *, ip: str, where: str, what: str):
    """The answer that refuses a credential confirmed with the account's OWN 2FA code, or
    None when the code is right. 400 when 2FA is not set up, the secret cannot be read or the
    code was spent; 401 for a wrong code (counted by the address window when the path is in
    `_RATE_LIMITED_PATHS`, and by the account's second-factor window); 429 while held. The
    one copy for every route that hands out something on the strength of that code: a token
    for programs, a Veyllo App pairing window."""
    if not (user.totp_secret and user.totp_nonce and not user.requires_2fa_setup):
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={
            "detail": f"Set up 2FA for this account first: {what} is confirmed with its code.",
            "code": "twofa_not_set_up"})
    second_factor.need_keys()
    reason = second_factor.check_second_factor(user, code, ip=ip, where=where)
    if reason == second_factor.THROTTLED:
        from vaf.auth.rate_limit import too_many_attempts
        return too_many_attempts(second_factor.held_for(user))
    if reason == second_factor.UNREADABLE:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={
            "detail": "The 2FA secret cannot be read on this machine", "code": "twofa_unreadable"})
    if reason == second_factor.SPENT:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST,
                            content={"detail": SPENT_CODE_TEXT, "code": "code_spent"})
    if reason is not None:
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED,
                            content={"detail": "The 2FA code is not right", "code": "wrong_code"})
    return None


@router.post("/tokens", status_code=status.HTTP_201_CREATED)
async def create_program_token(body: ProgramTokenRequest, request: Request):
    """A token for a program of the caller's own (Settings, Account): a name, a lifetime of
    7, 30, 90 or 365 days and the account's 2FA code. Shown once; it acts as the account and
    is listed and revoked with the sessions. The tokenless desktop gives the code too, so this
    route does not turn the tokenless trust of this machine into a token for programs. Named
    boundary: that is all it guarantees. A tokenless request from this machine (the agent's
    shell with a host grant among them) is the local admin and can create an account and sign
    in with it; closing that is the per-start IPC token docs/setup/NETWORK_FEATURES.md names. A
    wrong code is a 401, counted by the address window (`_RATE_LIMITED_PATHS`) and the
    account's second-factor window."""
    from vaf.auth import sessions
    async with get_auth_db() as db:
        user = await _caller_account(db, request)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_ACCOUNT)
        # The name and the lifetime are judged BEFORE the code: checking the code spends it.
        try:
            name = sessions.program_token_name(body.name)
            days = sessions.program_token_days(body.days)
        except sessions.ProgramTokenRefused as e:
            return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST,
                                content={"detail": e.message, "code": e.code})
        ip = _client_ip(request)
        refused = own_second_factor_refusal(user, body.code, ip=ip, where="token for programs",
                                            what="a token")
        if refused is not None:
            return refused
        try:
            token, session_id = await sessions.mint_program_token(
                db, user, name=name, days=days, ip=ip,
                user_agent=request.headers.get("user-agent", ""), where="Settings")
        except sessions.ProgramTokenRefused as e:
            status_code = (status.HTTP_403_FORBIDDEN if e.code == "record_changed"
                           else status.HTTP_400_BAD_REQUEST)
            return JSONResponse(status_code=status_code, content={"detail": e.message, "code": e.code})
    return {"token": token, "session": session_id}


def _own_change_refusal(e, request: Request, user, where: str) -> JSONResponse:
    """The refusal of a change an account makes to its own sign-in with its password and a code. The
    code travels with the sentence so the page can say it in the reader's language; the sentence
    stays for every other client. A hold names its wait."""
    from vaf.auth.rate_limit import client_key, record_login_failure
    if e.code == "wrong_code":
        # A 400, which RateLimitMiddleware does not count. A wrong password is a 401 and is counted
        # there already; counting it here too made it two. The account's own window and the event
        # come from check_second_factor.
        record_login_failure(client_key(request))
    if e.code == "wrong_password":
        _log_auth_failure("login_failed", request, username=user.username or "",
                          detail=f"{where}: wrong password")
    headers = None
    if e.code == "throttled":
        headers = {"Retry-After": str(max(1, int(second_factor.held_for(user))))}
    return JSONResponse(status_code=e.http_status, headers=headers, content=_coded(e))


@router.post("/change-password")
async def change_password(body: ChangePasswordRequest, request: Request):
    """The caller changes their OWN password: the current one, and the 2FA code when 2FA is set
    up (vaf/auth/user_admin.py change_own_password). The account is the authenticated caller's;
    the tokenless desktop is the machine owner's account. Rate-limited like the login, and a
    wrong password or code counts against the same window. Paired Veyllo Apps stay connected unless
    `disconnect_apps` asks otherwise; `apps_disconnected` is how many went, null when that failed."""
    from vaf.auth.user_admin import UserAdminError, change_own_password
    try:
        async with get_auth_db() as db:
            user = await _caller_account(db, request)
            if user is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                    detail="No account to change the password of")
            try:
                await change_own_password(db, user, body.current_password, body.new_password, body.code,
                                          ip=_client_ip(request))
            except UserAdminError as e:
                return _own_change_refusal(e, request, user, "change-password")
            username = user.username or ""
            scope = str(user.user_scope_id or "")
            # Every other session of the account ends: a password changed because it leaked
            # must throw the intruder out (measured before: the old token still answered 200).
            # The session that made the change stays; its own sockets reconnect with it.
            ended = await end_account_sessions(db, user.id, keep_token=presented_token(request))
    except (HTTPException, KeyStoreUnavailable):
        raise
    except Exception as e:
        logger.error("change-password failed: %s", e)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="The password could not be changed")
    close_account_sockets(scope)
    logger.info("Password changed for %s; %d other session(s) ended", username, ended)
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("password_changed", ip=_client_ip(request), username=username,
                           detail="changed by the account itself in Settings")
    except Exception:
        pass
    apps = 0
    if body.disconnect_apps:
        apps = await disconnect_apps(scope, by=username, reason="password changed")
    return {"ok": True, "apps_disconnected": apps}


# ── the account's own second factor ───────────────────────────────────────────

@router.get("/second-factor")
async def own_second_factor(request: Request):
    """Whether the caller's account has a second factor, and how many of its backup codes are
    still good. Never a code."""
    async with get_auth_db() as db:
        user = await _caller_account(db, request)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_OWN_FACTOR)
        return {"set_up": sign_in_state.factor_is_set_up(user),
                "backup_codes_left": sign_in_state.codes_left(user)}


_NO_OWN_FACTOR = "No account to show the second factor of"


@router.post("/backup-codes")
async def new_backup_codes(body: OwnCodeRequest, request: Request):
    """New backup codes for the caller's account, shown in this answer only; the old ones end. The
    code from the app confirms it and a backup code does not: one code from a sheet of paper would
    otherwise buy ten new ones."""
    second_factor.need_keys(backup_codes=True)
    async with get_auth_db() as db:
        user = await _caller_account(db, request)
        if user is not None:
            user = await account_seal.row_for_update(db, LocalUser.id == user.id)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_OWN_FACTOR)
        if not account_seal.check(user, where="/api/auth/backup-codes", ip=_client_ip(request)):
            return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={
                "detail": account_seal.REFUSAL_LOGIN, "code": "record_changed"})
        refused = own_second_factor_refusal(user, body.code, ip=_client_ip(request),
                                            where="backup codes", what="making backup codes")
        if refused is not None:
            return refused
        codes = sign_in_state.make_codes(user)
        await db.commit()
        _log_event("second_factor_changed", request, user, "new backup codes")
    return JSONResponse(content={"backup_codes": codes}, headers=_NO_STORE)


@router.post("/second-factor/replace")
async def replace_second_factor(body: ReplaceSecondFactorRequest, request: Request):
    """The caller moves to a new authenticator app: the current password and a code, from the app or
    a backup code (vaf/auth/user_admin.py replace_second_factor). Every session of the account ends,
    this one too, and the next sign-in shows the QR code. Its paired Veyllo Apps are disconnected unless
    `disconnect_apps` is false; `apps_disconnected` is how many went, null when that failed."""
    async with get_auth_db() as db:
        user = await _caller_account(db, request)
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_OWN_FACTOR)
        try:
            await user_admin.replace_second_factor(db, user, body.current_password, body.code,
                                                   ip=_client_ip(request))
        except user_admin.UserAdminError as e:
            return _own_change_refusal(e, request, user, "new authenticator app")
        scope, username = str(user.user_scope_id or ""), str(user.username or "")
        _log_event("second_factor_changed", request, user, "replaced by the account")
    close_account_sockets(scope)
    apps = 0
    if body.disconnect_apps:
        apps = await disconnect_apps(scope, by=username, reason="set up a new authenticator app")
    answer = JSONResponse(content={"ok": True, "apps_disconnected": apps})
    answer.delete_cookie(key=TOKEN_COOKIE, path="/")
    return answer

