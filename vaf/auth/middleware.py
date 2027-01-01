# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Authentication, admission and origin middleware for the web server.

Middleware stack as ``vaf/harness/web_server.py`` registers it (outermost -> innermost; Starlette
puts the LAST ``add_middleware`` call outermost):
  SecurityHeaders -> ForeignOriginGuard -> NetworkModeLayers -> OwnOriginCORSMiddleware
    -> route handler
NetworkModeLayers is registered in every mode and chooses on every request: in network mode
AdmissionGuard -> AuthMiddleware -> RateLimitMiddleware, with Local Network off an
AdmissionGuard that admits this machine only.

ForeignOriginGuard refuses what a browser marks as coming from another web page (HTTP and
WebSocket alike), before any identity is looked at.
AdmissionGuard (``vaf/network/admission.py``) refuses every HTTP request and WebSocket
handshake from a client outside the admitted networks (binding.inbound_policy).
Every client address here comes from ``binding.connection_client_ip`` (the real client behind
the integrated proxy), never from the socket peer.
AuthMiddleware enforces JWT authentication for non-localhost clients.
Public paths (login, bootstrap, needs-setup, static assets) are exempt from auth.
"""

import logging
from typing import Callable, Optional

from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketClose

# Module level on purpose: network mode must never start without its admission check and its
# rate limit, so a failed import fails the web server's import instead of leaving them out.
from vaf.auth.rate_limit import RateLimitMiddleware
from vaf.network.admission import AdmissionGuard, ByLocalNetwork, this_machine_only


logger = logging.getLogger(__name__)

# Paths that do NOT require authentication (login flow, health check, static)
AUTH_EXEMPT_PATHS: set[str] = {
    "/api/auth/needs-setup",
    "/api/auth/bootstrap",
    "/api/auth/login",
    "/api/auth/verify-2fa",
    # The step between a password somebody else set and the first session with it. It checks the
    # token of that step itself and is rate-limited.
    "/api/auth/choose-password",
    "/api/auth/setup-2fa",
    # First-run only: the onboarding wizard live-tests a Veyllo key BEFORE /bootstrap, so no token
    # can exist yet. The endpoint gates itself (403 once an admin exists) and is rate-limited, so
    # exempting it opens nothing after setup. Needed for a headless/LAN first run, where the
    # tokenless-localhost path no longer covers a browser on another device.
    "/api/auth/test-veyllo-key",
    # First run only, like /bootstrap: a browser on another device checks the setup code from
    # `vaf setup code` before it has any account. It answers 403 once an admin exists and is
    # rate-limited.
    "/api/auth/setup-code",
    "/api/network/ws-config",  # So frontend can build wss:// URL when TLS is on
    # The installation's health for a monitor, which holds no account. It answers one word
    # (ok, degraded, down) from a cached snapshot; the checks behind it are admin-only at
    # /api/system/health. The network admission (AdmissionGuard) still applies.
    "/api/health",
    # The A2A guest lane: a foreign harness holds a join ticket, not an account,
    # so it cannot authenticate here - and must not need to. Both files are
    # public by design (the CA certificate's private key never leaves this
    # machine; the client file is public repository content), and the invitation
    # carries their checksums by another route, which is what makes fetching
    # them over an unverified channel safe for the guest.
    "/api/a2a/client.py",
    "/api/a2a/ca.pem",
    # NOT here: the API documentation (/docs, /openapi.json). It was, and every device on the
    # network read the whole route table without an account (measured: 200 for a tokenless LAN
    # client). The machine itself still opens it on the tokenless path. Named boundary:
    # every signed-in account can read it; it holds no data, and the source of the same
    # routes is public.
}

AUTH_EXEMPT_PREFIXES: tuple[str, ...] = (
    # The room workspace lane for remote SEAT holders (list/fetch/push). A seat
    # is a room credential, not an account, so these routes cannot pass the JWT
    # gate - they authenticate every request themselves against the room's own
    # seat record (web_server._a2a_workspace_for_seat) and refuse without one.
    "/api/a2a/rooms/",
    # The interactive-browser stream lane. The KasmVNC client is loaded in a
    # cross-origin iframe, so the SameSite JWT cookie cannot ride along on its
    # asset and socket requests - instead the lease TICKET in the path is the
    # credential, validated on every request against the current lease
    # (vaf/core/browser_interactive.py). No ticket, no bytes.
    "/api/browser-vnc/t/",
)


# The paths the backend answers itself; every other path is the web interface, which the web
# server serves from the UI bundle (vaf/harness/ui_bundle.py). One list, read by the auth
# exemption below, by the UI route (it never answers one of these, so an unknown /api/x keeps
# FastAPI's JSON 404) and by the security headers (a page gets the page set, an API answer the
# backend's). It lives in the auth layer because that layer may not import vaf.harness
# (tests/test_engine_upward_calls_ratchet.py). tests/test_ui_bundle.py walks every route of
# `create_app()` and fails when one lies outside these paths: such a route would be exempt
# from the sign-in check as a page.
BACKEND_PATHS: tuple[str, ...] = ("/api", "/ws", "/sounds", "/docs", "/redoc", "/openapi.json")


def is_ui_path(path: str) -> bool:
    """True for a path of the web interface: not one of BACKEND_PATHS, nor below one."""
    for reserved in BACKEND_PATHS:
        if path == reserved or path.startswith(reserved + "/"):
            return False
    return True


def _is_auth_exempt(path: str) -> bool:
    """Check if a request path is exempt from authentication.

    A page of the web interface is exempt: it holds no data, the API and /ws stay the
    authority, and the UI route runs its own page gate (vaf/harness/ui_bundle.py), which sends
    a browser without a valid session to the sign-in page instead of a 401 JSON. Admission runs
    outside this layer, so a client from a network VAF does not answer never gets a page."""
    if path in AUTH_EXEMPT_PATHS:
        return True
    if path.startswith(AUTH_EXEMPT_PREFIXES):
        return True
    return is_ui_path(path)


# ---------------------------------------------------------------------------
# Origin guard (always on, every mode)
# ---------------------------------------------------------------------------

class ForeignOriginGuard:
    """Refuse a request a browser marks as coming from a page that is not VAF's own.

    Why this is a door and not a route check: the trust it protects is handed out in many
    places. A tokenless request from this machine is the owner (the local-admin fallback lives
    in route helpers all over ``vaf/api``, and in single-user mode AuthMiddleware does not even
    run), and the ``vaf_token`` cookie rides along to every localhost port. Neither can
    tell the desktop from another page open in the same browser; only the browser's own marks
    can (``Origin``, ``Sec-Fetch-Site``, the ``Host`` it dialled), and those are read ONCE here,
    by ``vaf.network.binding.foreign_request_reason``.

    Pure ASGI rather than BaseHTTPMiddleware because the WebSocket handshake is the same door:
    ``/ws`` accepts the cookie, so a page on another localhost port could open it with the
    owner's session. A refused socket is closed before accept (4003), which the browser sees as
    a failed handshake. A client that sends no browser marks (CLI, sub-agent IPC, the tray, a
    script) is not judged and passes unchanged.

    Named boundary: the guard is plain ASGI and depends on nothing in the web server, so a
    second front door (an embedder serving an agent over HTTP) could mount it as it is. There is
    one door today, so it is not on the framework surface.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        from vaf.network.binding import connection_client_ip, foreign_request_reason

        headers = Headers(scope=scope)
        reason = foreign_request_reason(headers, scheme=scope.get("scheme") or "http",
                                        method=scope.get("method") or "GET")
        if reason is None:
            await self.app(scope, receive, send)
            return

        ip = connection_client_ip(HTTPConnection(scope))
        path = scope.get("path") or ""
        shown = headers.get("origin") or headers.get("x-forwarded-host") or headers.get("host") or ""
        logger.warning("Refused %s from another origin (%s: %s) %s", scope["type"], reason, shown, path)
        _emit_security_event("foreign_origin_blocked", ip=ip, path=path, detail=f"{reason}: {shown[:120]}")
        if scope["type"] == "websocket":
            await WebSocketClose(code=4003, reason="Request from another web origin refused")(
                scope, receive, send)
            return
        await JSONResponse(status_code=403,
                           content={"detail": "Request from another web origin refused"})(
            scope, receive, send)


class OwnOriginCORSMiddleware(CORSMiddleware):
    """CORS for the one origin that may call the backend cross-origin: the web interface's
    development server on this machine, and only when ``VAF_WEB_UI_DEV_ORIGIN`` names it
    (``binding.is_own_frontend_origin``). Without that variable the allow list is empty.

    Everything else reaches the backend same-origin (the pages the backend serves itself, the
    HTTPS proxy) and needs no CORS at all. This used to be a regex admitting every localhost
    and RFC 1918 origin WITH credentials, which let any page from those addresses read the
    owner's answers.
    """

    def __init__(self, app) -> None:
        super().__init__(app, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

    def is_allowed_origin(self, origin: str) -> bool:
        from vaf.network.binding import is_own_frontend_origin
        return is_own_frontend_origin(origin)


# ---------------------------------------------------------------------------
# The network layers, chosen per request
# ---------------------------------------------------------------------------

class NetworkModeLayers(ByLocalNetwork):
    """Address check, sign-in check and rate limit for network mode, chosen on every request.

    Why per request: these layers used to be added to the app at import time, and only when
    Local Network was on then. The tray served a settings toggle by starting a new uvicorn on
    the SAME app object, so a VAF started with Local Network off and switched on later ran the
    HTTPS proxy in front of an app without them (measured: a relayed `203.0.113.9` got
    `GET /api/config` with every key, the admin-only remote-access route and the account list,
    200, as the local admin) until the next full restart. The `/ws` handler reads the setting
    per connection and was not affected. The tray now builds a new instance per restart
    (`create_app` in vaf/harness/web_server.py), and the choice stays per request all the same,
    for the cases below where the setting changes under a running instance.

    Network mode: admission (AdmissionGuard, HTTP and WebSocket alike) -> Auth -> rate limit
    -> the app. Admission is outermost, so a client outside the admitted networks is refused
    as `ip_blocked` (403) before any token of its is decoded or looked up in the account and
    session stores, and before the rate limiter counts it; with Auth outside, a tokenless
    public client got 401 and was recorded as `unauthenticated_blocked`, which the doctor's
    count of public refusals does not read. Local Network off: this machine only
    (`this_machine_only`, the same door the HTTPS proxy uses then); a request from anywhere
    else is refused (HTTP 403, WebSocket 4003 before accept), as the `/ws` handler has always
    refused one. Off must not mean "no checks": the HTTPS proxy outlives the switch until the
    tray's restart stops it, and a `config.json` that does not parse reads as the defaults,
    so a device that needed a sign-in a moment ago would otherwise get the local admin's
    route floors.

    Both chains are built once here; the rate limiter's windows are module state either way.
    """

    def __init__(self, app) -> None:
        super().__init__(network=AdmissionGuard(AuthMiddleware(RateLimitMiddleware(app))),
                         this_machine=this_machine_only(app))


# ---------------------------------------------------------------------------
# Layer 3: JWT Authentication Middleware
# ---------------------------------------------------------------------------

async def token_account_stands(payload: dict, token: str, *, client_ip: Optional[str] = None) -> bool:
    """Whether the account behind a decoded access token still stands, and the token's own
    session has not ended.

    A valid signature is not enough: the account must still exist, be active and hold the
    role the token was issued with, or a deactivation would leave a day of access and a
    demotion would leave admin rights for the token's whole lifetime. And the session the
    token belongs to must not have ended: a logout, a password change, an admin's reset or a
    deactivation ends it (vaf/auth/sessions.py), and before, none of them ended a token at
    all. Every token reader asks this one function - the HTTP middleware below, both
    WebSocket lanes (`vaf/harness/web_server.py`) and the A2A room door (`vaf/main.py`). An auth
    store that cannot be asked keeps the token (`unknown`, the desktop default).

    `client_ip` is the real client (`binding.connection_client_ip`): a session of the window on
    this machine stands only for this machine (vaf/auth/sessions.py). Every reader passes it;
    None skips that rule. A token that says it is such a session (its claim) is refused for
    another client first, from the token alone, before the account lookup asks the store."""
    from vaf.auth.sessions import ENDED, refused_by_claim, session_standing_async
    from_this_machine = None
    if client_ip is not None:
        from vaf.network.binding import is_localhost
        from_this_machine = is_localhost(client_ip)
    if refused_by_claim(payload, from_this_machine):
        return False
    from vaf.auth.permissions import account_standing_async, token_still_stands
    if not token_still_stands(await account_standing_async(payload.get("user_scope_id")),
                              payload.get("role")):
        return False
    return await session_standing_async(token, from_this_machine=from_this_machine,
                                        claims=payload) != ENDED


class AuthMiddleware(BaseHTTPMiddleware):
    """
    Enforce JWT authentication for non-localhost network clients.

    Localhost clients are allowed without a token (backward-compatible with
    single-user desktop mode).  Network clients must present a valid JWT
    either as a Bearer token or the sign-in cookie (``access_token.presented_token``).
    """

    async def dispatch(self, request: Request, call_next: Callable):
        # Skip auth for exempt paths (login, the web interface's pages). The path from the
        # scope, as the router, the admission and the origin guard read it: request.url is
        # rebuilt from the Host header, and a Starlette that let `Host: x?` through would make
        # an API path read as a page here while the router still answers it as the API.
        if _is_auth_exempt(request.scope.get("path") or ""):
            return await call_next(request)

        # NOTE: real WebSocket handshakes are scope=="websocket" and never reach this
        # HTTP middleware (BaseHTTPMiddleware skips non-http scopes); the /ws route
        # self-authenticates. An "Upgrade: websocket" header on an HTTP-scope request
        # is therefore only ever an auth-bypass attempt: it must NOT skip auth.
        from vaf.network.binding import connection_client_ip, is_localhost

        # A 127.0.0.1 peer is NOT proof of a local client: the integrated HTTPS proxy terminates TLS
        # on 0.0.0.0 and relays every LAN device to the backend over loopback, so the socket peer
        # is 127.0.0.1 for remote users too, which made every tokenless LAN request pass the checks
        # below and reach the route-level local-admin floors. Resolve the REAL client from the
        # proxy-authored X-Forwarded-For instead (the proxy strips any client-supplied copy first, so
        # a hop can only be ADDED, never removed). Still local, still tokenless, still working:
        # internal loopback IPC (/api/subagent/stream, /api/workflow/update, /api/heartbeat), the
        # desktop window on this machine's own port (sets no forwarding header) and the same-host OAuth
        # callback (relayed hop is 127.0.0.1). A LAN client without a valid token now gets 401.
        client_ip = connection_client_ip(request)

        from vaf.auth.access_token import access_claims, presented_token
        from vaf.auth.crypto import KeyStoreUnavailable
        from vaf.auth.keys_answer import keys_unavailable
        token = presented_token(request)

        # Honor a presented JWT regardless of the peer IP. The integrated HTTPS proxy forwards LAN
        # clients to the backend over loopback (the backend binds 127.0.0.1), so a "localhost" peer
        # may actually be a remote user. Previously a localhost peer returned here BEFORE the token
        # was read, so an authenticated LAN user's token was ignored and downstream fell back to the
        # local admin scope — that is the cross-user data leak (one user seeing another's RAG/sessions).
        # Now: a valid token always establishes the real identity. no identity is set for
        # a tokenless localhost request, so internal loopback IPC and the single-user desktop keep
        # working without a token (those non-user-data paths do not rely on an identity).
        if token:
            try:
                payload, reason = access_claims(token)
            except KeyStoreUnavailable as e:
                # That is this machine's fault and says nothing about the token: a device is told
                # to come back, and keeps its cookie. The machine itself goes on below, as with any
                # token that opens nothing.
                if not is_localhost(client_ip):
                    return keys_unavailable(e)
                payload, reason = None, "invalid"
            except Exception as e:
                logger.warning("Auth middleware token decode error for %s: %s", client_ip, e)
                payload, reason = None, "invalid"

            if reason == "no_account":
                # Refused from this machine too: falling through to the tokenless path below
                # would make a token that belongs to nobody the machine's owner.
                from vaf.auth.caller import UNLINKED_SIGN_IN
                _emit_security_event("token_rejected", ip=client_ip, path=request.url.path,
                                     detail="token without an account")
                return _refuse_token(request, token, 400, UNLINKED_SIGN_IN)

            if reason == "second_factor" and not is_localhost(client_ip):
                # A token from before the second factor (the login's temp_token) is for the
                # 2FA endpoints only, which are exempt above and check it themselves. This
                # used to read a `requires_2fa_setup` claim no token carries, so a password
                # alone opened every route. A localhost client falls through to the tokenless
                # path like a stale cookie does: what that path allows needs no token at all.
                # Asked BEFORE the standing below, as in the socket lane: such a token has no
                # session yet, and it must keep its 403 rather than read as ended.
                _emit_security_event("token_rejected", ip=client_ip, path=request.url.path,
                                     username=str(payload.get("username") or ""),
                                     detail="second factor not given")
                return JSONResponse(
                    status_code=403,
                    content={"detail": "2FA verification required"},
                )

            if not reason and await token_account_stands(payload, token, client_ip=client_ip):
                # The one identity of the request. Routes read it through vaf/auth/caller.py.
                request.state.user = {
                    "user_id": payload.get("sub"),
                    "username": payload.get("username"),
                    "role": payload.get("role"),
                    "user_scope_id": payload.get("user_scope_id"),
                }
                return await call_next(request)

            # Token present but invalid/expired: a network client is rejected; a localhost client
            # (local desktop with a stale cookie) is not locked out — it falls through to the
            # tokenless localhost path below rather than getting a hard 401.
            if not is_localhost(client_ip):
                _emit_security_event("token_rejected", ip=client_ip, path=request.url.path)
                return _refuse_token(request, token, 401, "Invalid or expired token")

        # No valid identity established.
        if is_localhost(client_ip):
            return await call_next(request)
        _emit_security_event("unauthenticated_blocked", ip=client_ip, path=request.url.path)
        return JSONResponse(
            status_code=401,
            content={"detail": "Authentication required"},
        )


def _emit_security_event(kind: str, **fields) -> None:
    """Record a rejected access attempt in the security event log (dashboard +
    security_<date>.log). Lazy import + swallow-all: auditing must never be able
    to break or slow the request path. The writer itself throttles floods."""
    try:
        from vaf.core.security_events import log_security_event
        log_security_event(kind, **fields)
    except Exception:
        pass


def _refuse_token(request: Request, token: str, status_code: int, detail: str) -> JSONResponse:
    """The answer to a presented token that opens nothing.

    A refused COOKIE is deleted in the same answer: the browser cannot delete the HttpOnly
    cookie itself, and a cookie whose session had ended (a password change elsewhere, a reset, a
    logout on another device) would stay behind on every later request. The page gate
    (vaf/harness/ui_bundle.py) asks the same questions as the door and deletes it too. A Bearer
    token of its own leaves the cookie alone."""
    from vaf.auth.access_token import TOKEN_COOKIE, cookie_token
    refused = JSONResponse(status_code=status_code, content={"detail": detail})
    if token == cookie_token(request):
        refused.delete_cookie(TOKEN_COOKIE, path="/")
    return refused
