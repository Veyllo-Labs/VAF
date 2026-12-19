# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Regression: a LAN device relayed by the integrated HTTPS proxy must not be treated as local.

The incident: the proxy terminates TLS on 0.0.0.0 and forwards to the backend over loopback, so
``request.client.host`` was 127.0.0.1 for every remote user. The auth middleware read only that
peer address, so any LAN device reached every non-exempt route with NO token at all - and the
route-level local-admin floors then promoted it to admin (user management, log viewer, the whole
security dashboard). Reproduced live against the running app before the fix: a tokenless
``GET /api/users`` through the proxy returned 200 with the full user list, and an INVALID token
returned 200 as well.

Two halves of the same fix, which is why they are tested together:
  1. ``binding.effective_client_ip`` resolves the real client, honouring X-Forwarded-For only when
     the peer is loopback (i.e. our proxy relayed it). A hop can only be ADDED, never removed, so a
     client can make itself look more remote but never more local.
  2. The proxy STRIPS any client-supplied forwarding header before setting its own. Without this,
     half 1 is bypassable: Starlette lowercases incoming header names, so writing
     "X-Forwarded-For" used to ADD a second header and the backend's Headers.get() returned the
     client's forged copy.

What must keep working, and is pinned below: internal loopback IPC (no token, no forwarding
header), the desktop window on the backend's own port (same shape), and the same-host OAuth
callback relayed by the proxy with a loopback hop. And the pages: an admitted device without a
session gets the sign-in page through the proxy, not a 401 JSON.
"""
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from vaf.auth.middleware import AuthMiddleware
from vaf.network.admission import AdmissionGuard
from vaf.network.binding import effective_client_ip

# The peer the backend sees for ANYTHING relayed by the integrated HTTPS proxy.
PROXY_PEER = ("127.0.0.1", 40000)
LAN_DEVICE = "192.168.1.77"
VPN_DEVICE = "10.8.0.2"         # a WireGuard/OpenVPN client address
PUBLIC_DEVICE = "203.0.113.7"   # TEST-NET-3, a documentation address


async def _ok(request):
    return JSONResponse({"ok": True})


def _app():
    app = Starlette(routes=[
        # A non-exempt route guarded by a local-admin floor in production.
        Route("/api/users", _ok),
        Route("/api/auth/login", _ok, methods=["GET", "POST"]),  # exempt
        Route("/api/auth/test-veyllo-key", _ok, methods=["GET", "POST"]),  # exempt (first-run)
    ])
    app.add_middleware(AuthMiddleware)
    return app


# --------------------------------------------------------------------------- the vulnerability

def test_proxied_lan_client_without_token_is_rejected():
    """THE regression. Peer is the proxy (127.0.0.1) but the hop names a LAN device -> 401.

    Pre-fix this returned 200 and the route floors handed out the local admin identity.
    """
    c = TestClient(_app(), client=PROXY_PEER)
    r = c.get("/api/users", headers={"X-Forwarded-For": LAN_DEVICE})
    assert r.status_code == 401


def test_proxied_lan_client_cannot_forge_loopback():
    """A forged hop must not buy trust. Even if the header claims 127.0.0.1, the value the backend
    reads is the one OUR proxy set (see the proxy-strip test below); a client-controlled hop is
    only ever honoured when it makes the client look more remote."""
    c = TestClient(_app(), client=PROXY_PEER)
    # Two hops: the forged one first, ours last - the resolver takes the first, so a client that
    # prepends its own value is exactly the case that must NOT be trusted more than a plain LAN hop.
    r = c.get("/api/users", headers={"X-Forwarded-For": f"{LAN_DEVICE}, 127.0.0.1"})
    assert r.status_code == 401


# --------------------------------------------------------------------------- must keep working

def test_internal_loopback_ipc_still_passes_without_token():
    """Internal callers (/api/subagent/stream, /api/workflow/update, /api/heartbeat) hold no token
    and set no forwarding header. Breaking them would break sub-agent result delivery (invariant:
    sub-agent results are delivered exactly once by the runner drain)."""
    c = TestClient(_app(), client=PROXY_PEER)
    assert c.get("/api/users").status_code == 200


def test_same_host_browser_through_proxy_still_passes():
    """The desktop OAuth callback opens in the system browser on the host; the proxy relays it with
    a loopback hop, so it stays genuinely local."""
    c = TestClient(_app(), client=PROXY_PEER)
    assert c.get("/api/users", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 200


def test_first_run_endpoints_stay_reachable_for_a_lan_browser():
    """A headless/LAN first run has no token by definition. /bootstrap and /login were already
    exempt; the onboarding key test must be too, or setup dead-ends at the Veyllo-key step."""
    c = TestClient(_app(), client=PROXY_PEER)
    hop = {"X-Forwarded-For": LAN_DEVICE}
    assert c.post("/api/auth/login", headers=hop).status_code == 200
    assert c.post("/api/auth/test-veyllo-key", headers=hop).status_code == 200


# --------------------------------------------------------------------------- the admission check (Layer 2)

def _ip_checked_app():
    app = Starlette(routes=[
        Route("/api/users", _ok),
        Route("/api/auth/bootstrap", _ok, methods=["POST"]),  # creates the first admin
    ])
    app.add_middleware(AdmissionGuard)
    return app


def _full_app():
    """Auth outside the admission check, the order the network mode runs them in."""
    app = Starlette(routes=[Route("/api/users", _ok)])
    app.add_middleware(AdmissionGuard)
    app.add_middleware(AuthMiddleware)
    return app


def test_ip_check_refuses_a_public_client_relayed_by_the_proxy():
    """THE Layer 2 regression. The check judged the socket peer, which is 127.0.0.1 for
    everything the proxy relays, so a public address that reached the proxy port passed on HTTP
    - the first-admin route included - while only the WebSocket refused it.

    Measured before the fix: 200 relayed, 403 only for a direct connection.
    """
    c = TestClient(_ip_checked_app(), client=PROXY_PEER)
    hop = {"X-Forwarded-For": PUBLIC_DEVICE}
    assert c.post("/api/auth/bootstrap", headers=hop).status_code == 403
    assert c.get("/api/users", headers=hop).status_code == 403


def test_ip_check_lets_lan_and_vpn_devices_through():
    """A home LAN and a VPN client (RFC 1918 addresses) are the devices this mode is for."""
    c = TestClient(_ip_checked_app(), client=PROXY_PEER)
    for device in (LAN_DEVICE, VPN_DEVICE):
        assert c.get("/api/users", headers={"X-Forwarded-For": device}).status_code == 200


def test_ip_check_keeps_internal_loopback_callers():
    """Internal IPC and the desktop through the Next.js route carry no forwarding header."""
    c = TestClient(_ip_checked_app(), client=PROXY_PEER)
    assert c.get("/api/users").status_code == 200


def test_ip_check_fails_closed_without_client_info():
    """The proxy writes "unknown" when it has no client address. That is no address at all."""
    c = TestClient(_ip_checked_app(), client=PROXY_PEER)
    assert c.get("/api/users", headers={"X-Forwarded-For": "unknown"}).status_code == 403


def test_ip_check_records_the_device_not_the_proxy(monkeypatch):
    """The security log entry must name who knocked, or every refusal reads 127.0.0.1."""
    import vaf.core.security_events as se

    events = []
    monkeypatch.setattr(se, "log_security_event", lambda kind, **f: events.append((kind, f)))
    c = TestClient(_ip_checked_app(), client=PROXY_PEER)
    c.get("/api/users", headers={"X-Forwarded-For": PUBLIC_DEVICE})
    assert events == [("ip_blocked", {"ip": PUBLIC_DEVICE, "detail": "/api/users"})]


# --------------------------------------------------------------------------- the resolver itself

def test_effective_client_ip_polarity():
    """A hop REMOVES trust, never grants it."""
    # Relayed by our proxy -> the hop is the truth.
    assert effective_client_ip("127.0.0.1", LAN_DEVICE) == LAN_DEVICE
    # Direct non-loopback peer -> the socket wins, a claimed hop is ignored.
    assert effective_client_ip(LAN_DEVICE, "127.0.0.1") == LAN_DEVICE
    # No hop -> the peer, unchanged (internal IPC, desktop via the Next.js route).
    assert effective_client_ip("127.0.0.1", None) == "127.0.0.1"
    assert effective_client_ip("127.0.0.1", "") == "127.0.0.1"
    # Chains: the rightmost hop that is not this machine is the client; whatever a client
    # wrote sits to the LEFT of it and is never read.
    assert effective_client_ip("127.0.0.1", f"{LAN_DEVICE}, 10.0.0.1") == "10.0.0.1"
    # Missing client info fails closed: "unknown" is not a valid IP, so is_localhost() is False.
    assert effective_client_ip(None, None) == "unknown"


@pytest.mark.parametrize("peer,forwarded,client", [
    ("192.168.1.5", "127.0.0.1", "192.168.1.5"),           # a direct peer ignores the header
    ("127.0.0.1", None, "127.0.0.1"),                      # internal IPC
    ("127.0.0.1", "203.0.113.9", "203.0.113.9"),           # one relay, one client
    ("127.0.0.1", "192.168.1.66, 127.0.0.1", "192.168.1.66"),
    ("127.0.0.1", "127.0.0.1, 192.168.1.66", "192.168.1.66"),
    ("127.0.0.1", "203.0.113.9, 127.0.0.1, 127.0.0.1", "203.0.113.9"),
    ("127.0.0.1", "127.0.0.1", "127.0.0.1"),               # the desktop through the Next door
    ("127.0.0.1", "::ffff:192.168.1.7", "192.168.1.7"),    # a dual-stack listener's IPv4 client
    ("127.0.0.1", "::ffff:127.0.0.1", "127.0.0.1"),        # ... and its loopback
    ("127.0.0.1", "[::1]", "127.0.0.1"),
    ("127.0.0.1", "localhost", "unknown"),                 # a name is not an address
    ("127.0.0.1", "1.2.3.4:5678", "unknown"),
    ("127.0.0.1", "garbage", "unknown"),
    ("127.0.0.1", "192.168.1.66, garbage", "unknown"),     # the walk ends at the first non-IP
    (None, None, "unknown"),
])
def test_the_client_is_the_rightmost_hop_no_client_wrote(peer, forwarded, client):
    """A relay appends what it saw, and a client can only write to the LEFT of it, so the
    rightmost hop that is not this machine is the nearest one no client controls.

    The first hop is whatever the client wrote. In the running server uvicorn's default
    proxy-header handling hid that on the HTTPS port; the HTTPS port now switches it off and
    the resolver is the only rule there.
    MUTATIONS, each red here: take the first hop; stop skipping loopback hops; accept a
    non-IP hop; drop the IPv4-mapped normalization."""
    from vaf.network.binding import is_localhost
    got = effective_client_ip(peer, forwarded)
    if client == "127.0.0.1":
        assert is_localhost(got), got
    else:
        assert got == client


def test_mapped_loopback_is_this_machine():
    from vaf.network.binding import is_localhost
    assert is_localhost("::ffff:127.0.0.1")
    assert not is_localhost("::ffff:192.168.1.7")


def test_a_relay_on_this_machine_is_not_the_owner():
    """A tunnel or reverse proxy on this machine connects from loopback; with the client it
    names on the right, the request is a stranger's (401 or 403), whatever the client wrote
    on the left. In process, without uvicorn's proxy-header middleware: the resolver alone
    decides. MUTATION: read the first hop again - 200."""
    c = TestClient(_full_app(), client=PROXY_PEER)
    r = c.get("/api/users", headers={"X-Forwarded-For": f"127.0.0.1, {PUBLIC_DEVICE}"})
    assert r.status_code in (401, 403)
    # Internal IPC, no hop at all, is unchanged.
    assert c.get("/api/users").status_code == 200


def test_proxy_strips_client_supplied_forwarding_headers():
    """Half 2 of the fix, pinned at the source.

    Starlette hands the proxy lowercased header names. Writing "X-Forwarded-For" without stripping
    first left BOTH keys in the outgoing dict, and the backend's Headers.get() returns the first
    match - the client's forged value. This test walks the proxy's own normaliser to prove the
    client's copy is gone before ours is set.
    """
    from vaf.network.https_proxy import _normalize_headers_for_upstream

    headers = {
        "x-forwarded-for": "127.0.0.1",      # forged by a LAN client
        "x-forwarded-proto": "https",
        "x-forwarded-host": "evil.example",
        "host": "vaf.local",
        "authorization": "Bearer keep-me",   # must survive: real users authenticate through it
    }
    _normalize_headers_for_upstream(headers, "http://127.0.0.1:8005", "vaf.local")

    assert not any(k.lower() == "x-forwarded-for" for k in headers), (
        "a client-supplied X-Forwarded-For must be stripped, or the backend reads the forged value"
    )
    assert headers["authorization"] == "Bearer keep-me"
    assert headers["Host"] == "127.0.0.1:8005"


# --------------------------------------------------------------------------- the proxy writes it

class _RecordingUpstream:
    """Stands in for the proxy's pooled httpx client: records what reached the backend."""

    """The proxy's pooled client: a real httpx client over a recording transport. Each
    request's headers are kept as sent, a repeated header as two entries."""

    def __init__(self):
        import httpx
        self.headers = []

        def _answer(request):
            self.headers.append(list(request.headers.multi_items()))
            return httpx.Response(200, headers={"content-type": "text/plain"},
                                  stream=httpx.ByteStream(b"ok"))

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(_answer))


@pytest.mark.parametrize("peer,incoming,written", [
    # A tunnel on this machine names its visitor: the backend must hear the visitor. (A
    # public visitor never gets this far: the door refuses it, tests/test_proxy_door_admission.py.)
    ("127.0.0.1", "192.168.1.66", "192.168.1.66"),
    # A LAN device cannot buy loopback with a header of its own.
    ("192.168.1.20", "127.0.0.1", "192.168.1.20"),
    # A browser on this machine, no relay in front: this machine.
    ("127.0.0.1", None, "127.0.0.1"),
])
def test_the_proxy_writes_the_resolved_client(monkeypatch, peer, incoming, written,
                                               local_network_on):
    """The proxy wrote its OWN peer into X-Forwarded-For, which is 127.0.0.1 for a tunnel or
    reverse proxy on this machine unless uvicorn's default proxy-header handling had already
    replaced it. It writes the resolver's answer now, once, after stripping the client's
    copies, so it does not hang on that default. MUTATION: write request.client.host again -
    red for the first row (no uvicorn middleware here)."""
    import vaf.network.https_proxy as proxy

    upstream = _RecordingUpstream()

    async def _client(_origin):
        return upstream.client

    monkeypatch.setattr(proxy, "_get_client", _client)
    c = TestClient(proxy.create_proxy_app(), client=(peer, 40000))
    hdrs = {"X-Forwarded-For": incoming} if incoming else {}
    assert c.get("/api/users", headers=hdrs).status_code == 200
    sent = upstream.headers[-1]
    values = [v for k, v in sent if k.lower() == "x-forwarded-for"]
    assert values == [written]


def test_the_proxys_header_path_asks_no_dns_in_a_test(monkeypatch, local_network_on):
    """An answer through the proxy decides HSTS for the dialled Host, `testserver` here, a
    DNS name, so it looks the machine's names up: that was one real reverse lookup in this
    file (measured), with the real machine's name as its answer. tests/conftest.py answers
    getfqdn() for every test. MUTATION: drop that fixture - red."""
    import socket

    import vaf.network.binding as binding
    import vaf.network.https_proxy as proxy
    asked = []

    def _gethostbyaddr(*args):
        asked.append(args)
        raise OSError("no DNS in a test")

    monkeypatch.setattr(socket, "gethostbyaddr", _gethostbyaddr)
    monkeypatch.setattr(binding, "_OWN_LABELS", {})
    upstream = _RecordingUpstream()

    async def _client(_origin):
        return upstream.client

    monkeypatch.setattr(proxy, "_get_client", _client)
    c = TestClient(proxy.create_proxy_app(), client=(LAN_DEVICE, 40000))
    assert c.get("/api/users").status_code == 200
    assert asked == []


def test_the_socket_relay_always_names_the_client(monkeypatch, local_network_on):
    """The WebSocket half sent the header only when a peer was known, and then the peer
    itself. A relayed handshake without the header reads as the machine; with the peer,
    a tunnel on this machine does. MUTATION: send the header only for a known client, or
    send websocket.client.host - red."""
    import contextlib

    import websockets

    import vaf.network.https_proxy as proxy

    seen = []

    class _Backend:
        close_code = 1000
        close_reason = ""

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

        async def send(self, _msg):
            pass

    @contextlib.asynccontextmanager
    async def _connect(uri, additional_headers=None, **_kw):
        seen.append(list(additional_headers or []))
        yield _Backend()

    monkeypatch.setattr(websockets, "connect", _connect)

    for peer, incoming, written in (("127.0.0.1", "192.168.1.66", "192.168.1.66"),
                                    ("192.168.1.20", "127.0.0.1", "192.168.1.20"),
                                    ("127.0.0.1", None, "127.0.0.1")):
        c = TestClient(proxy.create_proxy_app(), client=(peer, 40000) if peer else None)
        hdrs = {"X-Forwarded-For": incoming} if incoming else {}
        with contextlib.suppress(Exception):
            with c.websocket_connect("/ws", headers=hdrs) as ws:
                ws.receive()
        forwarded = [v for k, v in seen[-1] if k.lower() == "x-forwarded-for"]
        assert forwarded == [written], (peer, incoming, seen[-1])

    # No client at all reads as "unknown" and a public one is not admitted: the door refuses
    # both at the handshake, so the relay never dials the backend for them.
    dialled = len(seen)
    for peer, incoming in ((None, None), ("127.0.0.1", "203.0.113.9")):
        c = TestClient(proxy.create_proxy_app(), client=(peer, 40000) if peer else None)
        hdrs = {"X-Forwarded-For": incoming} if incoming else {}
        with pytest.raises(WebSocketDisconnect) as refused:
            with c.websocket_connect("/ws", headers=hdrs):
                pass
        assert refused.value.code == 4003
    assert len(seen) == dialled


def test_the_proxy_reads_no_client_address_itself():
    """AC: the proxy asks the resolver like every other site (the one-reader guard holds it
    for all of vaf/; this pins the file the guard used to exempt)."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "vaf" / "network" / "https_proxy.py").read_text(
        encoding="utf-8")
    assert ".client.host" not in src
    assert 'scope.get("client")' not in src


def test_a_tokenless_lan_page_through_the_proxy_is_the_sign_in_page(tmp_path, monkeypatch,
                                                                   local_network_on):
    """The proxy relays the pages to the backend (8005), which serves them itself: a tokenless
    admitted device gets `/` as a 307 to /login, `/login` with the page headers from the
    backend and the HSTS from the proxy, and the API still answers it 401. MUTATIONS: route
    pages to another origin than BACKEND_ORIGIN; remove is_ui_path from the auth exemption -
    red."""
    import httpx

    import vaf.network.https_proxy as proxy
    from server_app import shared_app
    from ui_bundle_fixture import make_bundle, use_bundle
    use_bundle(monkeypatch, make_bundle(tmp_path / "out"))
    dialled = []

    async def _record(request):
        dialled.append(f"{request.url.scheme}://{request.url.netloc.decode()}")

    async def _client(origin):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=shared_app()),
                                 event_hooks={"request": [_record]})

    monkeypatch.setattr(proxy, "_get_client", _client)
    device = TestClient(proxy.create_proxy_app(), client=("192.168.1.20", 40000))
    host = {"Host": "vaf.lan:8443"}
    r = device.get("/", headers=host, follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/login")
    r = device.get("/login", headers=host)
    assert r.status_code == 200 and ">login<" in r.text
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert "permissions-policy" not in r.headers
    assert r.headers["strict-transport-security"] == "max-age=31536000"
    assert device.get("/api/users", headers=host).status_code == 401
    assert set(dialled) == {proxy.BACKEND_ORIGIN}
    source = (Path(__file__).resolve().parents[1] / "vaf" / "network" / "https_proxy.py").read_text(
        encoding="utf-8")
    assert "3000" not in source


@pytest.mark.parametrize("forwarded,allowed", [
    ("203.0.113.9", False),               # a relay names a public visitor
    ("127.0.0.1, 203.0.113.9", False),    # ... after whatever the client wrote
    ("192.168.1.66, 127.0.0.1", False),   # relays chained on this machine
    ("localhost", False),                 # a name is not this machine
    ("127.0.0.1", True),                  # a relay on this machine for the machine itself
    (None, True),                         # internal IPC
])
def test_behind_uvicorns_proxy_headers_the_answer_is_the_same(forwarded, allowed):
    """The backend's loopback listeners (8001, 8005) keep uvicorn's default proxy_headers,
    which replaces a 127.0.0.1 peer with the rightmost X-Forwarded-For entry that is not
    127.0.0.1 before VAF reads the connection (the doors other devices reach switch it off,
    vaf/network/door.py). Both layers must agree. The one they did not: uvicorn passes a "localhost"
    entry through as the client, and is_localhost accepts that name, so the first-hop rule
    made it this machine. MUTATION: accept a non-IP hop again - red for that row."""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    c = TestClient(ProxyHeadersMiddleware(_full_app(), trusted_hosts="127.0.0.1"),
                   client=PROXY_PEER)
    hdrs = {"X-Forwarded-For": forwarded} if forwarded else {}
    status = c.get("/api/users", headers=hdrs).status_code
    assert (status == 200) is allowed, status
