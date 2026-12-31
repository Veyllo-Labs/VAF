# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Gap B regression: in network-enabled mode the /ws auth must FAIL CLOSED for non-localhost clients.

Before the fix, an auth-phase exception (e.g. get_jwt_secret() raising, an import error, or a non-PyJWT
error) fell through to manager.connect() with user_context=None — an UNSCOPED connection, which
session.list()/rag treat as global/admin. The fix rejects any non-localhost client on an auth error,
while localhost still falls through (so a transient error never bricks the desktop)."""
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server_app import shared_app
from vaf.harness.web_server import manager

app = shared_app()

LAN = ("192.168.1.50", 40000)      # RFC1918, not localhost
LOCALHOST = ("127.0.0.1", 40000)


def _enable_network(monkeypatch):
    """Force network mode at call time (the endpoint reads Config.get live)."""
    from vaf.core.config import Config
    real_get = Config.get
    def fake(key, default=None):
        if key == "local_network_enabled":
            return True
        return real_get(key, default)
    monkeypatch.setattr(Config, "get", staticmethod(fake))


def _spy_connect(monkeypatch):
    """Record manager.connect calls; abort right after so we never enter the receive loop."""
    calls = []
    async def fake_connect(ws, hello=None):  # the server greets with auth_state
        calls.append(ws)
        try:
            await ws.accept()
        except Exception:
            pass
        raise RuntimeError("stop-after-connect")  # break out before `while True: receive`
    monkeypatch.setattr(manager, "connect", fake_connect)
    return calls


def _raise(*a, **k):
    raise RuntimeError("boom")


def test_ws_lan_no_token_rejected(monkeypatch):
    _enable_network(monkeypatch)
    calls = _spy_connect(monkeypatch)
    c = TestClient(app, client=LAN)
    with pytest.raises(WebSocketDisconnect) as ei:
        with c.websocket_connect("/ws"):
            pass
    assert ei.value.code == 4001
    assert calls == []


def test_ws_lan_invalid_token_rejected(monkeypatch):
    _enable_network(monkeypatch)
    calls = _spy_connect(monkeypatch)
    c = TestClient(app, client=LAN)
    with pytest.raises(WebSocketDisconnect) as ei:
        with c.websocket_connect("/ws?token=garbage"):
            pass
    assert ei.value.code == 4001          # caught by the inner InvalidTokenError handler
    assert calls == []


def test_ws_lan_auth_exception_fails_closed(monkeypatch):
    """THE regression: an auth-phase exception (get_jwt_secret raising) for a LAN client must CLOSE,
    not fall through to an unscoped connection. Pre-fix: manager.connect was called with no scope."""
    _enable_network(monkeypatch)
    import vaf.auth.crypto as crypto
    monkeypatch.setattr(crypto, "get_jwt_secret", _raise)
    calls = _spy_connect(monkeypatch)
    c = TestClient(app, client=LAN)
    with pytest.raises(WebSocketDisconnect) as ei:
        with c.websocket_connect("/ws?token=x"):
            pass
    assert ei.value.code == 4003
    assert calls == []                    # never reached connect


def test_ws_localhost_exception_falls_through(monkeypatch):
    """Desktop-not-bricked: a localhost client whose auth phase errors still reaches connect (localhost
    trust preserved). This pins the deliberate trade-off so a future 'reject localhost too' is caught."""
    _enable_network(monkeypatch)
    import vaf.auth.crypto as crypto
    monkeypatch.setattr(crypto, "get_jwt_secret", _raise)
    calls = _spy_connect(monkeypatch)
    c = TestClient(app, client=LOCALHOST)
    try:
        with c.websocket_connect("/ws?token=x"):
            pass
    except Exception:
        pass  # the spy aborts after connect; we only care that connect was reached
    assert calls, "localhost must still reach manager.connect despite the auth error"


def _signed_in_socket_world(monkeypatch):
    """The real /ws handler over the sign-in store of tests/auth_harness.py, one account
    signed in from the LAN. Returns (harness, token, recorded identities)."""
    from auth_harness import JWT_SECRET, Harness

    import vaf.auth.crypto as crypto
    h = Harness(monkeypatch)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: JWT_SECRET)
    h.add_user("alice", "alice-password-1", no_second_factor=True)
    token = h.sign_in(h.client("192.168.61.1"), "alice", "alice-password-1", None)
    _enable_network(monkeypatch)
    seen = []

    async def fake_connect(ws, hello=None):  # the server greets with auth_state
        await ws.accept()

    def fake_set_user(ws, scope, username=None, role=None):
        seen.append((str(scope), username))
        raise RuntimeError("stop-after-identity")

    monkeypatch.setattr(manager, "connect", fake_connect)
    monkeypatch.setattr(manager, "set_connection_user", fake_set_user)
    return h, token, seen


def test_the_cookie_alone_opens_the_socket(monkeypatch):
    """The web UI dials /ws with no ?token=: the HttpOnly cookie is its credential, and the
    socket is the account's. An ended session's cookie is refused with 4001.
    MUTATION: ignore websocket.cookies - red."""
    h, token, seen = _signed_in_socket_world(monkeypatch)
    c = TestClient(app, client=LAN)
    c.cookies.set("vaf_token", token)
    try:
        with c.websocket_connect("/ws"):
            pass
    except Exception:
        pass
    assert seen == [(str(h.user("alice").user_scope_id), "alice")]

    h.client("192.168.61.1").post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
    ended = TestClient(app, client=LAN)
    ended.cookies.set("vaf_token", token)
    with pytest.raises(WebSocketDisconnect) as ei:
        with ended.websocket_connect("/ws"):
            pass
    assert ei.value.code == 4001
    assert len(seen) == 1


def test_a_program_token_opens_the_socket_by_its_address(monkeypatch):
    """A program has no cookie: its token for programs goes in the address (`?token=`), which
    stays for exactly that. MUTATION: stop reading the token query parameter - red."""
    import asyncio

    from vaf.auth import sessions
    h, _token, seen = _signed_in_socket_world(monkeypatch)

    async def _mint(db):
        return await sessions.mint_program_token(db, h.user("alice"), name="sync", days=7)

    program, _id = h.run_db(_mint)
    c = TestClient(app, client=LAN)
    try:
        with c.websocket_connect(f"/ws?token={program}"):
            pass
    except Exception:
        pass
    assert seen == [(str(h.user("alice").user_scope_id), "alice")]
    assert asyncio.run(sessions.session_standing_async(program)) == "live"


def test_a_session_of_this_machine_opens_no_socket_elsewhere(monkeypatch):
    """The desktop window's session stands only for this machine: its cookie copied to another
    device opens no socket there. MUTATION: drop client_ip from the network lane's check - red."""
    from auth_harness import JWT_SECRET, Harness

    import vaf.auth.crypto as crypto
    h = Harness(monkeypatch)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: JWT_SECRET)
    h.add_user("alice", "alice-password-1", no_second_factor=True)
    desk = h.sign_in(h.client(None), "alice", "alice-password-1", None)
    _enable_network(monkeypatch)
    calls = _spy_connect(monkeypatch)
    c = TestClient(app, client=LAN)
    c.cookies.set("vaf_token", desk)
    with pytest.raises(WebSocketDisconnect) as ei:
        with c.websocket_connect("/ws"):
            pass
    assert ei.value.code == 4001 and calls == []


@pytest.mark.parametrize("network", [False, True], ids=["this-machine-only", "network"])
@pytest.mark.parametrize("claims, opened_as", [
    ({"role": "user", "username": "x"}, None),
    ({"role": "admin", "username": "admin", "user_scope_id": "", "sub": ""}, None),
    ({"role": "user", "username": "x", "sub": "7"}, None),
    ({"role": "user", "sub": "7", "user_scope_id": "s"}, None),
    ({"role": "user", "username": " ", "sub": "7", "user_scope_id": "s"}, None),
    ({"role": "user", "username": "x", "sub": "7", "user_scope_id": "s"}, ("s", "x", "user")),
], ids=["no-account", "empty-account", "only-an-id", "no-name", "blank-name", "with-both"])
def test_a_token_that_names_no_account_is_not_this_machines_owner(monkeypatch, network, claims, opened_as):
    """From this machine, with a token this server signed: it has to say whose it is by scope and by
    name, like a request (test_one_reader_of_who_asks.py). MUTATION: accept `sub` as the scope, or
    ask for the scope alone in `names_account` - red."""
    import jwt

    import vaf.auth.crypto as crypto
    import vaf.harness.web_server as ws
    if network:
        _enable_network(monkeypatch)

    async def stands(*_a, **_k):
        return True
    refusals = []
    monkeypatch.setattr(ws, "token_account_stands", stands)
    monkeypatch.setattr(ws, "_emit_sec_ws", lambda detail, ip="": refusals.append(detail))
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True, **claims}, "s" * 32, algorithm="HS256")
    connect = TestClient(app, client=LOCALHOST).websocket_connect(f"/ws?token={token}")
    if opened_as is None:
        with pytest.raises(WebSocketDisconnect) as ei:
            with connect:
                pass
        assert (ei.value.code, ei.value.reason) == (4001, "Invalid token")
        assert refusals == ["token without an account"]
        return
    with connect as sock:
        hello = sock.receive_json()
    assert (hello["accountId"], hello["username"], hello["role"]) == opened_as


@pytest.mark.parametrize("network", [False, True], ids=["this-machine-only", "network"])
@pytest.mark.parametrize("claims, code", [
    ({"type": "access", "is_2fa_verified": False, "role": "user"}, 4003),
    ({"type": "access", "role": "user"}, 4003),
    ({"type": "refresh", "is_2fa_verified": True, "role": "admin"}, 4001),
    ({"is_2fa_verified": True, "role": "admin"}, 4001),
], ids=["before-the-second-factor", "says-nothing-of-it", "a-refresh-token", "no-type"])
def test_only_a_finished_sign_in_opens_the_socket(monkeypatch, network, claims, code):
    """In both modes, with an account store that lets everything stand (it does while the database
    is down). MUTATION: ask the type or the second factor in the network lane only - red."""
    import jwt

    import vaf.auth.crypto as crypto
    import vaf.harness.web_server as ws
    if network:
        _enable_network(monkeypatch)

    async def stands(*_a, **_k):
        return True
    monkeypatch.setattr(ws, "token_account_stands", stands)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    calls = _spy_connect(monkeypatch)
    token = jwt.encode({"sub": "7", "username": "x", "user_scope_id": "s", **claims}, "s" * 32,
                       algorithm="HS256")
    with pytest.raises(WebSocketDisconnect) as ei:
        with TestClient(app, client=LOCALHOST).websocket_connect(f"/ws?token={token}"):
            pass
    assert ei.value.code == code and calls == []


@pytest.mark.parametrize("network, opened", [(False, False), (True, True)],
                         ids=["this-machine-only", "network"])
def test_an_admin_of_this_machine_before_the_second_factor(monkeypatch, network, opened):
    """The one exception: with Local Network on, an administrator's token on this machine.
    MUTATION: grant it with Local Network off too, or take it away - red."""
    import jwt

    import vaf.auth.crypto as crypto
    import vaf.harness.web_server as ws
    if network:
        _enable_network(monkeypatch)

    async def stands(*_a, **_k):
        return True
    monkeypatch.setattr(ws, "token_account_stands", stands)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    calls = _spy_connect(monkeypatch)
    token = jwt.encode({"type": "access", "sub": "7", "username": "x", "user_scope_id": "s",
                        "role": "admin"}, "s" * 32, algorithm="HS256")
    try:
        with TestClient(app, client=LOCALHOST).websocket_connect(f"/ws?token={token}"):
            pass
    except (WebSocketDisconnect, RuntimeError):
        pass
    assert bool(calls) is opened


def _undecodable() -> str:
    """A token whose header is thousands of nested brackets: the decoder ends in a
    RecursionError and not in one of its own errors."""
    import base64
    return base64.urlsafe_b64encode(b"[" * 20000 + b"]" * 20000).rstrip(b"=").decode() + ".e30.x"


@pytest.mark.parametrize("client", [LAN, LOCALHOST], ids=["network-client", "this-machine"])
def test_a_token_the_decoder_chokes_on_is_an_invalid_token(monkeypatch, client):
    """It says nothing about this machine's sign-in module, so it is refused like any other bad
    token, from this machine too, and the HTTP door reads it the same way.
    MUTATION: catch only `jwt.InvalidTokenError` in `crypto.open_token` - red."""
    import vaf.auth.crypto as crypto
    from vaf.auth.access_token import access_claims
    _enable_network(monkeypatch)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = _undecodable()
    assert access_claims(token) == (None, "invalid")
    calls = _spy_connect(monkeypatch)
    browser = TestClient(app, client=client)
    with pytest.raises(WebSocketDisconnect) as ei:
        with browser.websocket_connect(f"/ws?token={token}"):
            pass
    assert ei.value.code == 4001 and calls == []
    if client is LAN:
        answer = browser.get("/api/notifications", headers={"Authorization": f"Bearer {token}"})
        assert answer.status_code == 401


def test_a_sign_in_stands_while_the_database_is_down(monkeypatch):
    """The real standing check over a store that refuses to connect: every device would be signed
    out at each restart of the database otherwise. MUTATION: read an unreachable store as a
    refusal in `token_still_stands` - red."""
    import jwt

    import vaf.auth.crypto as crypto
    import vaf.auth.database as database
    from vaf.auth import permissions, sessions
    _enable_network(monkeypatch)

    def down(*_a, **_k):
        raise ConnectionRefusedError("store down")
    monkeypatch.setattr(database, "get_auth_db", down)
    permissions.invalidate_permissions_cache()
    sessions.forget_cached_sessions()
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True, "sub": "7", "role": "user",
                        "username": "x", "user_scope_id": "s"}, "s" * 32, algorithm="HS256")
    with TestClient(app, client=LOCALHOST).websocket_connect(f"/ws?token={token}") as sock:
        assert sock.receive_json()["accountId"] == "s"


def test_an_account_that_cannot_be_asked_does_not_make_the_owner(monkeypatch):
    """The owner's fallback of this machine is for a sign-in module that cannot be loaded. A good
    token whose account check fails is closed. MUTATION: ask the standing inside the try of
    `access_claims`, whose handler lets this machine through - red."""
    import jwt

    import vaf.auth.crypto as crypto
    import vaf.harness.web_server as ws
    _enable_network(monkeypatch)

    async def fails(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(ws, "token_account_stands", fails)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    calls = _spy_connect(monkeypatch)
    token = jwt.encode({"type": "access", "is_2fa_verified": True, "sub": "7", "role": "user",
                        "username": "x", "user_scope_id": "s"}, "s" * 32, algorithm="HS256")
    with pytest.raises(WebSocketDisconnect) as ei:
        with TestClient(app, client=LOCALHOST).websocket_connect(f"/ws?token={token}"):
            pass
    assert ei.value.code == 4003 and calls == []


def test_the_window_of_this_machine_stays_its_owner_after_its_token_ran_out(monkeypatch):
    """MUTATION: refuse every localhost connection without a user context, or call the owner
    "admin" whatever their name is - red."""
    import jwt

    import vaf.auth.crypto as crypto
    from vaf.core.config import Config, get_local_admin_scope_id
    _enable_network(monkeypatch)
    read = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: "dana" if key == "local_admin_username" else read(key, default)))
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "sub": "7", "role": "user", "exp": 1}, "s" * 32, algorithm="HS256")
    with TestClient(app, client=LOCALHOST).websocket_connect(f"/ws?token={token}") as sock:
        hello = sock.receive_json()
    assert (hello["accountId"], hello["username"], hello["role"]) == (
        str(get_local_admin_scope_id()), "dana", "admin")
