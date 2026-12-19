# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Regression: the integrated HTTPS proxy must construct without crashing.

Starlette 1.0 REMOVED the on_startup/on_shutdown __init__ arguments in favor of a `lifespan` context
manager. The proxy still passed `on_shutdown=[_shutdown_clients]`, so create_proxy_app() raised
`TypeError: Starlette.__init__() got an unexpected keyword argument 'on_shutdown'` at startup — the proxy
never bound the LAN port and remote devices got connection-refused. These tests pin the modern API and
that the shared httpx clients are still closed on shutdown.
"""
import asyncio
from pathlib import Path

from starlette.datastructures import Headers

import vaf.network.https_proxy as proxy


def test_create_proxy_app_does_not_raise():
    app = proxy.create_proxy_app()
    assert app is not None  # would TypeError on the old on_shutdown= API


def test_lifespan_closes_httpx_clients():
    class _FakeClient:
        def __init__(self):
            self.is_closed = False

        async def aclose(self):
            self.is_closed = True

    # One pooled client: every path, the pages included, goes to the backend.
    assert not hasattr(proxy, "_frontend_client")
    bc = _FakeClient()
    proxy._backend_client = bc

    app = proxy.create_proxy_app()

    async def _drive():
        msgs = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])

        async def receive():
            return next(msgs)

        async def send(_msg):
            pass

        await app({"type": "lifespan"}, receive, send)

    asyncio.run(_drive())
    # The lifespan shutdown must have awaited _shutdown_clients(), closing the pooled client
    # and dropping it, so the next app builds a fresh one.
    assert bc.is_closed and proxy._backend_client is None


def test_stop_https_proxy_signals_exit_and_resets_status():
    """Disabling LAN/TLS (or a restart) must actually STOP the proxy — otherwise the LAN port stays open
    after hosting is turned off. stop_https_proxy() signals the server to exit and clears the runtime
    status so the UI no longer advertises a port nothing serves."""
    from vaf.network import runtime_status

    class _Srv:
        def __init__(self):
            self.should_exit = False

    runtime_status.set_proxy_bound(8443, 443)
    srv = _Srv()
    proxy._running_server = srv
    proxy.stop_https_proxy()
    assert srv.should_exit is True
    assert proxy._running_server is None
    assert runtime_status.get_proxy_status()["bound"] is False


def test_forward_websocket_relays_large_frames_without_size_cap():
    """The backend's history_update can embed inline base64 images, producing a single WS frame far
    over the websockets client default max_size (1 MB). The relay MUST connect with max_size=None,
    otherwise it raises PayloadTooBig on that frame, drops the LAN connection, and the WebUI reconnects
    into an endless flap (auto-loading the same heavy session each time → "connection lost")."""
    import websockets as _ws

    captured = {}

    class _BackendWS:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

        async def send(self, _):
            pass

    def _fake_connect(uri, **kwargs):
        captured.update(kwargs)
        captured["uri"] = uri
        return _BackendWS()

    class _ClientWS:
        url = type("U", (), {"query": ""})()
        scope = {"headers": []}
        client = type("C", (), {"host": "192.168.1.50"})()
        # A real WebSocket carries its headers; the relay asks the resolver for the client.
        headers = Headers(scope=scope)

        accepted_subprotocol = "unset"

        async def accept(self, subprotocol=None):
            # The relay mirrors the client's offered subprotocol; a VNC client
            # that offered one and got nothing back refuses to speak.
            type(self).accepted_subprotocol = subprotocol

        async def send_text(self, _):
            pass

        async def send_bytes(self, _):
            pass

        async def receive(self):
            # receive(), not receive_text(): the relay carries BINARY frames too
            # (the interactive browser's VNC stream is binary end to end), and a
            # text-only read raises on the first frame and kills the relay half.
            raise RuntimeError("client gone")  # ends the from_client relay loop

        async def close(self):
            pass

    orig = _ws.connect
    _ws.connect = _fake_connect
    try:
        asyncio.run(proxy._forward_websocket(_ClientWS()))
    finally:
        _ws.connect = orig

    assert "max_size" in captured and captured["max_size"] is None
    assert str(captured.get("uri", "")).startswith("ws://127.0.0.1:8005/ws")
    # The relay must read frames in a way that survives binary payloads. Pinned on
    # the source because the fake above can only prove it is not receive_text().
    _relay_src = Path(proxy.__file__).read_text(encoding="utf-8")
    assert "await websocket.receive()" in _relay_src, (
        "the client->backend relay must use receive(); receive_text() raises on the "
        "first binary frame and that half of the relay dies silently"
    )
    assert 'message.get("bytes")' in _relay_src, "binary frames must be forwarded as bytes"


def test_the_relay_asks_the_backend_first():
    """The client is accepted only after the backend accepted the relayed handshake. The
    relay used to accept first, so a socket the backend refused opened on the device and
    closed with 1000 (measured), and the web UI reconnected again and again instead of going
    to the sign-in page. A refused backend now closes the client before accept, which the
    device sees as a failed handshake. MUTATION: accept before connect (the old order) - red."""
    import websockets as _ws
    from websockets.datastructures import Headers as WsHeaders
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response as WsResponse

    order = []

    class _BackendWS:
        close_code = 1000
        close_reason = ""

        async def __aenter__(self):
            order.append("connect")
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

        async def send(self, _):
            pass

    class _Refusing:
        async def __aenter__(self):
            order.append("connect")
            raise InvalidStatus(WsResponse(403, "Forbidden", WsHeaders()))

        async def __aexit__(self, *a):
            return False

    class _ClientWS:
        url = type("U", (), {"query": ""})()
        scope = {"path": "/ws", "headers": []}
        client = type("C", (), {"host": "192.168.1.50"})()
        headers = Headers(scope=scope)

        async def accept(self, subprotocol=None):
            order.append("accept")

        async def receive(self):
            raise RuntimeError("client gone")

        async def send_text(self, _):
            pass

        async def send_bytes(self, _):
            pass

        async def close(self, code=1000, reason=""):
            order.append(f"close {code}")

    orig = _ws.connect
    try:
        _ws.connect = lambda uri, **kw: _Refusing()
        asyncio.run(proxy._forward_websocket(_ClientWS()))
        assert order == ["connect", "close 1000"], order    # never accepted

        order.clear()
        _ws.connect = lambda uri, **kw: _BackendWS()
        asyncio.run(proxy._forward_websocket(_ClientWS()))
        assert order[:2] == ["connect", "accept"], order
    finally:
        _ws.connect = orig
