# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Veyllo App routes: the pairing window opens with the caller's own second factor, no
route pairs for another account, answers are not cached, and the direct WebSocket gives
nothing without the inner TLS, to this machine no more than to the LAN."""
import contextlib
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app_link_client import paired_device
from app_link_env import SCOPE_A, SCOPE_B, app_link_home  # noqa: F401  (fixture)
from vaf.api import app_link_routes
from vaf.core.app_link import bridge, devices, pairing


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    bridge.reset()
    pairing.reset()
    monkeypatch.setattr(pairing, "direct_addresses", lambda: ["wss://10.0.0.1:8443/api/app-link"])
    from vaf.auth import rate_limit
    monkeypatch.setattr(rate_limit, "_tracker", rate_limit._AttemptTracker())
    yield
    pairing.reset()
    bridge.reset()


ACCOUNTS = {
    SCOPE_A: SimpleNamespace(username="alice", user_scope_id=SCOPE_A, totp_secret="s", totp_nonce="n",
                             requires_2fa_setup=False, id="a"),
    SCOPE_B: SimpleNamespace(username="bob", user_scope_id=SCOPE_B, totp_secret="s", totp_nonce="n",
                             requires_2fa_setup=False, id="b"),
}


def _app(monkeypatch, *, as_scope=SCOPE_A, role="user", codes=None):
    """The router behind a stand-in for the auth middleware; the account behind the caller
    is ACCOUNTS[as_scope], and `codes` is the set of 2FA codes that are right."""
    from vaf.api import auth_routes
    from vaf.auth import second_factor

    @contextlib.asynccontextmanager
    async def _db():
        yield None

    import vaf.auth.database as database
    monkeypatch.setattr(database, "get_auth_db", _db)
    monkeypatch.setattr(auth_routes, "get_auth_db", _db)

    async def _account(db, request):
        return ACCOUNTS[request.state.user["user_scope_id"]]
    monkeypatch.setattr(auth_routes, "_caller_account", _account)
    right = set(codes or {"123456"})
    monkeypatch.setattr(second_factor, "check_second_factor",
                        lambda user, code, ip=None, where="": None if code in right else "wrong")

    class _Who(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            request.state.user = {"username": ACCOUNTS[as_scope].username, "role": role,
                                  "user_scope_id": as_scope}
            return await call_next(request)

    app = FastAPI()
    app.include_router(app_link_routes.router)
    from vaf.auth.rate_limit import RateLimitMiddleware
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(_Who)
    return TestClient(app)


def test_window_needs_own_2fa(app_link_home, monkeypatch):
    client = _app(monkeypatch)
    r = client.post("/api/app-link/pairings", json={"mode": "local"})
    assert r.status_code == 409 and r.json()["code"] == "window_closed"
    r = client.post("/api/app-link/pairing-window", json={"code": "000000"})
    assert r.status_code == 401 and r.json()["code"] == "wrong_code"
    assert client.post("/api/app-link/pairings", json={"mode": "relay"}).status_code == 409
    r = client.post("/api/app-link/pairing-window", json={"code": "123456"})
    assert r.status_code == 200 and r.json()["open_until"] > 0
    for mode in ("relay", "local"):
        r = client.post("/api/app-link/pairings", json={"mode": mode})
        assert r.status_code == 200 and r.json()["qr"].startswith("https://veyllo.app/link#")


def test_a_wrong_code_is_counted(app_link_home, monkeypatch):
    from vaf.auth.rate_limit import _RATE_LIMITED_PATHS
    assert "/api/app-link/pairing-window" in _RATE_LIMITED_PATHS
    client = _app(monkeypatch)
    codes = [client.post("/api/app-link/pairing-window", json={"code": "000000"}).status_code
             for _ in range(8)]
    assert 429 in codes


def test_no_store(app_link_home, monkeypatch):
    client = _app(monkeypatch)
    client.post("/api/app-link/pairing-window", json={"code": "123456"})
    for response in (client.post("/api/app-link/pairings", json={"mode": "local"}),
                     client.get("/api/app-link/pairings/current"),
                     client.post("/api/app-link/pairings/current/confirm", json={"accept": False}),
                     client.delete("/api/app-link/pairings/current"),
                     client.get("/api/app-link/status"),
                     client.get("/api/app-link/devices")):
        assert response.headers.get("cache-control") == "no-store", response.request.url


def test_the_confirmation_says_why_a_pairing_failed(app_link_home, monkeypatch):
    """A reason where there is one, and no such field otherwise. MUTATION: the state alone - red."""
    client = _app(monkeypatch)
    for state, current, said in (("failed", {"reason": "list_format"}, {"state": "failed", "reason": "list_format"}),
                                 ("failed", {}, {"state": "failed"}), ("paired", {"reason": "x"}, {"state": "paired"})):
        monkeypatch.setattr(pairing, "confirm", lambda *a, state=state: state)
        monkeypatch.setattr(pairing, "current", lambda *a, current=current: current)
        assert client.post("/api/app-link/pairings/current/confirm", json={"accept": True}).json() == said


def test_no_foreign_account(app_link_home, monkeypatch):
    pairing.open_window(SCOPE_B, "bob")
    client = _app(monkeypatch, as_scope=SCOPE_A)
    r = client.post("/api/app-link/pairings", json={"mode": "local", "user_scope_id": SCOPE_B,
                                                    "username": "bob"})
    assert r.status_code == 409 and r.json()["code"] == "window_closed"
    client.post("/api/app-link/pairing-window", json={"code": "123456", "user_scope_id": SCOPE_B})
    r = client.post("/api/app-link/pairings", json={"mode": "local", "user_scope_id": SCOPE_B})
    assert r.status_code == 200
    assert pairing._issued[SCOPE_A].scope == SCOPE_A and SCOPE_B not in pairing._issued


def test_devices_own_and_all(app_link_home, monkeypatch):
    mine = paired_device(SCOPE_A)[0]
    theirs = paired_device(SCOPE_B, username="bob")[0]
    client = _app(monkeypatch, as_scope=SCOPE_A)
    listed = client.get("/api/app-link/devices").json()["devices"]
    assert [d["id"] for d in listed] == [mine["device_id"]]
    assert "spki_sha256" not in listed[0] and "cert_serial" not in listed[0]
    assert client.get("/api/app-link/devices?all=1").status_code == 403
    assert client.delete(f"/api/app-link/devices/{theirs['device_id']}").status_code == 404
    assert devices.get(theirs["device_id"]) is not None
    assert client.delete(f"/api/app-link/devices/{mine['device_id']}").json() == {"removed": True}
    admin = _app(monkeypatch, as_scope=SCOPE_A, role="admin")
    assert [d["username"] for d in admin.get("/api/app-link/devices?all=1").json()["devices"]] == ["bob"]
    assert admin.delete(f"/api/app-link/devices/{theirs['device_id']}").json() == {"removed": True}


def test_end_others(app_link_home, monkeypatch):
    import asyncio

    from vaf.api import auth_routes
    paired_device(SCOPE_A)
    paired_device(SCOPE_B, username="bob")
    _app(monkeypatch, as_scope=SCOPE_A)

    async def _ended(db, user_id, keep_token=None):
        return 2
    monkeypatch.setattr(auth_routes, "end_account_sessions", _ended)
    monkeypatch.setattr(auth_routes, "close_account_sockets", lambda scope: None)
    monkeypatch.setattr(auth_routes, "presented_token", lambda request: None)
    request = SimpleNamespace(state=SimpleNamespace(user={"user_scope_id": SCOPE_A}))
    out = asyncio.run(auth_routes.end_other_sessions(request))
    assert out == {"ended": 2}
    assert devices.for_scope(SCOPE_A) == [] and len(devices.for_scope(SCOPE_B)) == 1


# ── the direct WebSocket ─────────────────────────────────────────────────────

PROXY_PEER = ("127.0.0.1", 40000)


@pytest.fixture
def network_on(monkeypatch):
    from vaf.core.config import Config
    real_get = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: True if key == "local_network_enabled" else real_get(key, default)))


def _door():
    from starlette.applications import Starlette
    from starlette.routing import WebSocketRoute

    from vaf.auth import middleware as mw
    app = Starlette(routes=[WebSocketRoute("/api/app-link", app_link_routes.app_link_socket)])
    app.add_middleware(mw.NetworkModeLayers)
    return app


def _client(ip):
    c = TestClient(_door(), client=PROXY_PEER)
    if ip:
        c.headers["X-Forwarded-For"] = ip
    return c


def test_direct_ws_admission(app_link_home, network_on, monkeypatch):
    import vaf.core.security_events as se
    seen = []
    monkeypatch.setattr(se, "log_security_event", lambda kind, **f: seen.append(kind))
    from vaf.auth import middleware as mw
    monkeypatch.setattr(mw, "_emit_security_event", lambda kind, **f: seen.append(kind))
    with pytest.raises(WebSocketDisconnect) as refused:
        with _client("203.0.113.9").websocket_connect("/api/app-link"):
            pass
    assert refused.value.code == 4003 and "ip_blocked" in seen
    from vaf.network.https_proxy import _WS_ALLOWED
    assert _WS_ALLOWED.match("/api/app-link")
    assert not _WS_ALLOWED.match("/api/app-link/x") and not _WS_ALLOWED.match("/api/app-links")


def _answer(ip):
    """What the door says to a client that sends a plain message instead of TLS."""
    got = []
    with _client(ip).websocket_connect("/api/app-link") as ws:
        ws.send_text('{"t":"hello"}')
        ws.send_bytes(b"\x01\x00\x00\x00\x05hello")
        try:
            while True:
                message = ws.receive()
                if message.get("type") == "websocket.close":
                    break
                got.append(message.get("bytes") or message.get("text"))
        except WebSocketDisconnect:
            pass
    return got


def test_loopback_no_rights(app_link_home, network_on):
    lan = _answer("192.168.1.20")
    loopback = _answer(None)
    assert lan == loopback
    assert all(isinstance(b, (bytes, type(None))) for b in lan)
    assert not any(b and b"welcome" in b for b in lan)
    assert bridge._sessions == {}


def test_relay_routes_are_for_admins_and_dissolve_needs_the_code(app_link_home, monkeypatch):
    from vaf.core.app_link import relay
    calls = []

    class _Connector:
        async def rotate(self, username=""):
            calls.append(("rotate", username))
            return True

        async def dissolve(self, username=""):
            calls.append(("dissolve", username))
            return True

        def status(self):
            return {"enabled": True, "state": "idle"}

        def wake(self, reset_hold=False):
            pass
    monkeypatch.setattr(relay, "connector", lambda: _Connector())
    user = _app(monkeypatch, as_scope=SCOPE_B, role="user")
    assert user.put("/api/app-link/relay", json={"enabled": False}).status_code == 403
    assert user.post("/api/app-link/relay/rotate").status_code == 403
    admin = _app(monkeypatch, as_scope=SCOPE_A, role="admin")
    assert admin.put("/api/app-link/relay", json={"enabled": False}).status_code == 200
    from vaf.core.app_link import settings
    assert settings()["relay_enabled"] is False
    assert "app_relay_changed" in app_link_home.kinds()
    assert admin.post("/api/app-link/relay/dissolve", json={"code": "000000"}).status_code == 401
    assert calls == []
    assert admin.post("/api/app-link/relay/dissolve", json={"code": "123456"}).status_code == 200
    assert admin.post("/api/app-link/relay/rotate").status_code == 200
    assert calls == [("dissolve", "alice"), ("rotate", "alice")]


def test_a_signed_in_caller_without_a_scope_gets_nothing(app_link_home, monkeypatch):
    from vaf.api import app_link_routes as r

    class _NoScope(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            request.state.user = {"username": "ghost", "role": "admin", "user_scope_id": ""}
            return await call_next(request)
    paired_device(SCOPE_A)
    app = FastAPI()
    app.include_router(r.router)
    app.add_middleware(_NoScope)
    client = TestClient(app)
    for method, path in (("GET", "/api/app-link/status"), ("GET", "/api/app-link/devices?all=1"),
                         ("GET", "/api/app-link/pairings/current"), ("PUT", "/api/app-link/relay")):
        response = client.request(method, path, json={"enabled": False} if method == "PUT" else None)
        assert response.status_code == 400, path
    from vaf.core.app_link import settings
    assert settings()["relay_enabled"] is True


def test_status_shows_an_account_only_the_relay_fields_it_may_know(app_link_home, monkeypatch):
    from vaf.core.app_link import relay
    monkeypatch.setattr(relay, "status", lambda: {
        "enabled": True, "state": "connected", "instance": True, "connected_since": 1.0,
        "last_error": "", "members": 7, "devices_on_relay": 5, "secret": True, "down_since": None})
    user = _app(monkeypatch, as_scope=SCOPE_B, role="user")
    assert set(user.get("/api/app-link/status").json()["relay"]) == {
        "enabled", "state", "instance", "connected_since", "last_error"}
    admin = _app(monkeypatch, as_scope=SCOPE_A, role="admin")
    assert admin.get("/api/app-link/relay").json()["members"] == 7


def test_refusals_say_what_to_do_next(app_link_home, monkeypatch):
    client = _app(monkeypatch)
    r = client.post("/api/app-link/pairings", json={"mode": "local"})
    assert r.json()["code"] == "window_closed" and "2FA code" in r.json()["detail"]
    assert " " in client.post("/api/app-link/pairings", json={"mode": "fax"}).json()["detail"]
    assert "vaf devices list" in client.delete("/api/app-link/devices/nope").json()["detail"]


def test_every_pairing_refusal_has_a_sentence():
    """A new refusal code in pairing.py without a sentence would reach the person as a bare
    code."""
    import ast
    from pathlib import Path

    from vaf.core.app_link import pairing as pairing_mod
    tree = ast.parse(Path(pairing_mod.__file__).read_text(encoding="utf-8"))
    codes = {node.args[0].value for node in ast.walk(tree)
             if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "PairingRefused"
             and node.args and isinstance(node.args[0], ast.Constant)}
    assert codes == {"window_closed", "relay_off", "no_direct_path"}, codes
    assert codes <= set(app_link_routes._REFUSALS)
    assert all(app_link_routes._REFUSALS[c].endswith(".") for c in codes)


def _room_refusal_codes():
    """Every code `room.post` can refuse with, read from the code: the literal code of each
    `RoomRefused(...)` (positional or `code=`), and for a code computed by a function of the module (as
    `_no_capable_reason`) every string that function returns."""
    import ast
    from pathlib import Path

    from vaf.core.app_link import room as room_mod
    tree = ast.parse(Path(room_mod.__file__).read_text(encoding="utf-8"))
    functions = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
    codes = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "RoomRefused"):
            continue
        # The code as the first positional argument or as `code=`; a call with neither is a
        # refusal this test cannot read, which fails it.
        keyword = [k.value for k in node.keywords if k.arg == "code"]
        first = node.args[0] if node.args else (keyword[0] if keyword else None)
        if first is None:
            raise AssertionError(f"a RoomRefused without a code: {ast.dump(node)}")
        if isinstance(first, ast.Constant):
            codes.add(first.value)
        elif isinstance(first, ast.Call) and getattr(first.func, "id", "") in functions:
            for inner in ast.walk(functions[first.func.id]):
                if isinstance(inner, ast.Return) and isinstance(inner.value, ast.Constant):
                    codes.add(inner.value.value)
        else:
            raise AssertionError(f"a refusal code this test cannot read: {ast.dump(first)}")
    return codes


def test_every_room_refusal_has_a_sentence():
    """A refusal of a room line reaches `vaf devices say` as the route's sentence; a code
    without one would print the bare code with no next step. MUTATION: drop the
    `not_connected_yet` sentence - red."""
    codes = _room_refusal_codes()
    assert {"not_connected_yet", "needs_newer_app", "failed", "already_sent_again"} <= codes
    missing = codes - set(app_link_routes._ROOM_REFUSALS)
    assert not missing, missing
    assert all(app_link_routes._ROOM_REFUSALS[c].endswith(".") for c in codes)
    assert "Open it once" in app_link_routes._ROOM_REFUSALS["not_connected_yet"]


def test_a_pairing_answers_its_qr_as_an_image(app_link_home, monkeypatch):
    """The window shows the QR as an image drawn on this machine, of exactly the QR string,
    with this machine's clock for the countdown, and nothing of it is cached."""
    import base64
    import time

    from vaf.api import auth_routes
    drawn = []
    real = auth_routes.qr_png_base64

    def _draw(text):
        drawn.append(text)
        return real(text)
    monkeypatch.setattr(auth_routes, "qr_png_base64", _draw)
    client = _app(monkeypatch)
    client.post("/api/app-link/pairing-window", json={"code": "123456"})
    for mode in ("relay", "local"):
        # This machine's clock, bracketed by the test's own readings: the route answers
        # int(time.time()), never a value from before the request or after it.
        before = time.time()
        r = client.post("/api/app-link/pairings", json={"mode": mode})
        after = time.time()
        body = r.json()
        assert r.status_code == 200 and r.headers.get("cache-control") == "no-store"
        assert drawn[-1] == body["qr"] == pairing._issued[SCOPE_A].qr
        assert base64.b64decode(body["qr_png"]).startswith(b"\x89PNG\r\n\x1a\n")
        assert int(before) <= body["server_time"] <= after, (before, body["server_time"], after)
        assert body["expires_at"] - body["server_time"] > 500


def test_current_carries_server_time(app_link_home, monkeypatch):
    """MUTATION: answer int(time.time()) - 5 - red (the bracket of the test's own clock
    readings around the request)."""
    import time
    client = _app(monkeypatch)
    for _ in range(2):
        before = time.time()
        r = client.get("/api/app-link/pairings/current")
        after = time.time()
        assert r.headers.get("cache-control") == "no-store"
        assert int(before) <= r.json()["server_time"] <= after, (before, r.json(), after)
        client.post("/api/app-link/pairing-window", json={"code": "123456"})
        client.post("/api/app-link/pairings", json={"mode": "local"})
    assert r.json()["state"] == "issued"


def test_relay_failures_name_their_reason(app_link_home, monkeypatch):
    """A failed rotate or dissolve says which of the three kinds it was, so the window can
    word it in the reader's language; the English sentence stays beside it."""
    from vaf.core.app_link import relay

    class _Failing:
        last_error = ""

        async def rotate(self, username=""):
            return False

        async def dissolve(self, username=""):
            return False

        def status(self):
            return {"enabled": True, "state": "idle"}
    stub = _Failing()
    monkeypatch.setattr(relay, "connector", lambda: stub)
    admin = _app(monkeypatch, as_scope=SCOPE_A, role="admin")
    for error, reason in (("not_set_up", "not_set_up"), ("unreachable:ConnectError", "unreachable"),
                          ("rotate:409", "refused")):
        stub.last_error = error
        for path, body in (("/api/app-link/relay/rotate", None),
                           ("/api/app-link/relay/dissolve", {"code": "123456"})):
            r = admin.post(path, json=body)
            assert r.status_code == 502 and r.json()["reason"] == reason, (path, error, r.text)
            assert r.json()["detail"] == relay.admin_failure(error)


def test_busy_reason_carries_retry_after(app_link_home, monkeypatch):
    """A relay that asked to wait: the route says `busy` and how long, for the window to word
    it. MUTATION: drop `retry_after` from `_admin_failed` - red."""
    from vaf.core.app_link import relay

    class _Busy:
        last_error = "busy:41"

        async def rotate(self, username=""):
            return False

        async def dissolve(self, username=""):
            return False

        def status(self):
            return {"enabled": True, "state": "idle"}
    monkeypatch.setattr(relay, "connector", lambda: _Busy())
    admin = _app(monkeypatch, as_scope=SCOPE_A, role="admin")
    for path, body in (("/api/app-link/relay/rotate", None),
                       ("/api/app-link/relay/dissolve", {"code": "123456"})):
        r = admin.post(path, json=body)
        assert r.status_code == 502, r.text
        assert r.json()["reason"] == "busy" and r.json()["retry_after"] == 41
        assert r.json()["detail"] == "The Veyllo relay is busy; nothing was changed. Try again in 41 seconds."
    _Busy.last_error = "rotate:409"
    assert "retry_after" not in admin.post("/api/app-link/relay/rotate").json()
