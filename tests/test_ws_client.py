# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A program's connection to the running service's `/ws` (vaf/harness/ws_client.py).

A stub `websockets` server on a free loopback port plays the service: it greets the way
`websocket_endpoint` does, or refuses the way it does (close 4001, 4003), or greets with
something this client must not talk to. The token travels as the `vaf_token` cookie and never
in an address, a message or a log record. Each test names the mutation it catches.
"""
import contextlib
import json
import logging
import socket
import threading
from types import SimpleNamespace

import pytest

TOKEN = "eyJ.test-terminal-token.sig"


@contextlib.contextmanager
def stub_service(handler):
    """A websockets server on 127.0.0.1 and a free port, running `handler(connection)`;
    yields (base address, the requests it saw)."""
    from websockets.sync.server import serve

    seen = []

    def _handle(connection):
        seen.append({"path": connection.request.path,
                     "cookie": connection.request.headers.get("Cookie", ""),
                     "origin": connection.request.headers.get("Origin")})
        handler(connection)

    # The stub's own log is not the client's: it logs the request headers at debug level,
    # and the tests below search the log for the token the client sent.
    quiet = logging.Logger("stub-service", level=logging.CRITICAL)
    quiet.addHandler(logging.NullHandler())
    server = serve(_handle, "127.0.0.1", 0, logger=quiet)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", seen
    finally:
        server.shutdown()
        thread.join(5)


def _greeting(**over):
    frame = {"type": "auth_state", "authenticated": True, "accountId": "ab12cd34",
             "username": "admin", "role": "admin", "protocolVersion": 2}
    frame.update(over)
    return frame


def _greets(frame, then=None):
    def handler(connection):
        connection.send(json.dumps(frame))
        if then is not None:
            then(connection)
        else:
            with contextlib.suppress(Exception):
                connection.recv(timeout=5)
    return handler


def test_a_vaf_greeting_opens_and_the_token_is_a_cookie():
    """The greeting is kept, the token is the `vaf_token` cookie, the address is `/ws` with no
    query, and no Origin is sent. MUTATION: put the token in the query string."""
    from vaf.harness.ws_client import ServiceSocket
    with stub_service(_greets(_greeting())) as (base, seen):
        sock = ServiceSocket.connect(TOKEN, base=base, open_timeout=5)
        try:
            assert sock.greeting["accountId"] == "ab12cd34"
            # A service that never answers the closing handshake holds the quit 2 s at most.
            assert sock._socket.close_timeout == 2.0
        finally:
            sock.close()
    assert seen[0]["path"] == "/ws"
    assert seen[0]["cookie"] == f"vaf_token={TOKEN}"
    assert seen[0]["origin"] is None


@pytest.mark.parametrize("frame, words, final", [
    ({"type": "session_list", "sessions": []}, "greeting", "no greeting"),
    (_greeting(authenticated=False), "did not sign this terminal in", "signed out"),
    (_greeting(authenticated="yes"), "did not sign this terminal in", "signed out"),
    (_greeting(protocolVersion=1), "version 1", "other version"),
    (_greeting(protocolVersion=0), "version 0", "other version"),
    (_greeting(protocolVersion=True), "version True", "other version"),
    (_greeting(protocolVersion=None), "version None", "other version"),
])
def test_a_greeting_this_client_cannot_talk_to_is_refused(frame, words, final):
    """Every greeting that is not VAF's, signed in, at this protocol version: closed and
    refused, for good. MUTATION: accept any first frame; compare the version with >=; leave out
    `final` - red."""
    from websockets.exceptions import ConnectionClosed

    from vaf.harness.ws_client import ServiceRefused, ServiceSocket
    closed = threading.Event()

    def then(connection):
        # Only a close the client made counts: a receive that times out leaves it unset.
        try:
            connection.recv(timeout=5)
        except ConnectionClosed:
            closed.set()
        except Exception:
            pass

    with stub_service(_greets(frame, then)) as (base, _seen):
        with pytest.raises(ServiceRefused) as caught:
            ServiceSocket.connect(TOKEN, base=base, open_timeout=5)
        assert closed.wait(5), "the client left the refused connection open"
    assert words in caught.value.reason and caught.value.final == final
    assert TOKEN not in str(caught.value)


def test_a_service_that_stays_silent_did_not_answer_in_time():
    """It upgrades the connection and sends nothing: it closed nothing. MUTATION: say that it
    closed the connection - red."""
    from vaf.harness.ws_client import ServiceRefused, ServiceSocket
    over = threading.Event()
    with stub_service(lambda connection: over.wait(10)) as (base, _seen):
        with pytest.raises(ServiceRefused) as caught:
            ServiceSocket.connect(TOKEN, base=base, open_timeout=0.5)
        over.set()
    assert caught.value.reason == ("The VAF service did not answer in time. `vaf health` shows "
                                   "why.")


def test_the_look_comes_after_the_port_answered_and_before_the_token():
    """Another program took the port between the first look and the connection: it gets the
    connection and not one byte. MUTATION: look before connecting; send the handshake first -
    red."""
    from vaf.harness.ws_client import ServiceSocket
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(5)
    order = []

    def _look():
        peer, _ = listener.accept()             # it has answered by now
        peer.settimeout(5)
        order.append(peer)
        raise RuntimeError("not the service's")
    try:
        with pytest.raises(RuntimeError) as _held:          # keeps the socket from the collector
            ServiceSocket.connect(TOKEN, base=f"http://127.0.0.1:{listener.getsockname()[1]}",
                                  open_timeout=5, look=_look)
        assert order[0].recv(100) == b""
    finally:
        listener.close()
        for peer in order:
            peer.close()


@pytest.mark.parametrize("status, final", [(403, "signed out"), (404, ""), (503, "")])
def test_a_refused_handshake_is_final_only_for_the_sign_in(status, final):
    """A server that is still starting may answer anything; 403 is the handler's word on the
    token. MUTATION: take every HTTP answer for final - red."""
    from websockets.http11 import Response
    from websockets.datastructures import Headers
    from websockets.sync.server import serve

    from vaf.harness.ws_client import ServiceRefused, ServiceSocket
    quiet = logging.Logger("stub-service", level=logging.CRITICAL)
    quiet.addHandler(logging.NullHandler())
    server = serve(lambda c: None, "127.0.0.1", 0, logger=quiet, process_request=lambda c, r: Response(
        status, "no", Headers({"Content-Length": "0"}), b""))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(ServiceRefused) as caught:
            ServiceSocket.connect(TOKEN, open_timeout=5,
                                  base=f"http://127.0.0.1:{server.socket.getsockname()[1]}")
    finally:
        server.shutdown()
    assert caught.value.final == final


def test_the_handshake_and_the_greeting_share_one_limit(monkeypatch):
    """And the close after them waits for nothing: the library's own closing handshake would add
    `close_timeout` for a service that is silent there too (measured: 2 s). MUTATION: give the
    greeting the whole limit again (twice as long in all); close with the usual wait - red."""
    import websockets.sync.client as client

    from vaf.harness import ws_client
    clock, waited, closed = SimpleNamespace(now=50.0), [], []

    def _recv(timeout=None):
        waited.append(timeout)
        raise TimeoutError
    monkeypatch.setattr(ws_client, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(ws_client, "socket", SimpleNamespace(create_connection=(
        lambda *a, **k: SimpleNamespace(settimeout=lambda s: None))))
    for handshake in (7.0, 12.0):
        def _connect(url, **k):
            clock.now += handshake
            connection = SimpleNamespace(recv=_recv, close_timeout=k["close_timeout"])
            connection.close = lambda: closed.append(connection.close_timeout)
            return connection
        monkeypatch.setattr(client, "connect", _connect)
        with pytest.raises(ws_client.ServiceRefused):
            ws_client.ServiceSocket.connect(TOKEN, base="http://127.0.0.1:1", open_timeout=10.0)
    assert waited == [3.0, 0.0] and closed == [0, 0]


def test_one_limit_from_the_connection_to_the_greeting(monkeypatch):
    """What the connection took is gone from the handshake's limit. MUTATION: connect without a
    limit; give the handshake the whole one - red."""
    import websockets.sync.client as client

    from vaf.harness import ws_client
    clock, given = SimpleNamespace(now=50.0), []

    def _opened(where, timeout=None):
        given.append(timeout)
        clock.now += 4.0
        return SimpleNamespace(settimeout=lambda s: None)

    def _handshake(url, open_timeout=None, **k):
        given.append(open_timeout)
        raise TimeoutError
    monkeypatch.setattr(ws_client, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(ws_client, "socket", SimpleNamespace(create_connection=_opened))
    monkeypatch.setattr(client, "connect", _handshake)
    with pytest.raises(ws_client.ServiceRefused):
        ws_client.ServiceSocket.connect(TOKEN, base="http://127.0.0.1:1", open_timeout=10.0)
    assert given == [10.0, 6.0]


def test_an_idle_connection_outlives_the_limit_for_opening_it():
    """MUTATION: leave the connection's limit on the socket - red (a terminal nobody types in loses
    its connection after ten seconds)."""
    from vaf.harness.ws_client import ServiceSocket
    ask = threading.Event()

    def then(connection):
        ask.wait(10)
        connection.send(json.dumps({"type": "session_list"}))
        connection.recv(timeout=5)
    with stub_service(_greets(_greeting(), then)) as (base, _seen):
        sock = ServiceSocket.connect(TOKEN, base=base, open_timeout=0.4)
        try:
            with pytest.raises(TimeoutError):
                sock.recv(timeout=1.2)              # nothing came, and it is still open
            ask.set()
            assert sock.recv(timeout=5) == {"type": "session_list"}
        finally:
            sock.close()


@pytest.mark.parametrize("base, port", [("http://127.0.0.1", 80), ("https://127.0.0.1", 443),
                                        ("http://127.0.0.1:8001", 8001)])
def test_an_address_without_a_port_has_its_schemes(monkeypatch, base, port):
    """MUTATION: hand over the port as it stands in the address - red."""
    from vaf.harness import ws_client
    asked = []

    def _refused(where, timeout=None):
        asked.append(where)
        raise ConnectionRefusedError
    monkeypatch.setattr(ws_client, "socket", SimpleNamespace(create_connection=_refused))
    with pytest.raises(ws_client.ServiceRefused):
        ws_client.ServiceSocket.connect(TOKEN, base=base)
    assert asked == [("127.0.0.1", port)]


@pytest.mark.parametrize("code", [4001, 4003])
def test_the_handlers_close_codes_are_refusals(code):
    """MUTATION: map the close codes to nothing (a generic sentence, code 0) - red."""
    from vaf.harness.ws_client import CLOSE_REASONS, ServiceRefused, ServiceSocket

    def handler(connection):
        connection.close(code, "Authentication required")

    with stub_service(handler) as (base, _seen):
        with pytest.raises(ServiceRefused) as caught:
            ServiceSocket.connect(TOKEN, base=base, open_timeout=5)
    assert caught.value.code == code
    assert caught.value.reason == CLOSE_REASONS[code] and caught.value.final == "signed out"


def test_a_port_nobody_answers_on_is_a_refusal_without_the_token(caplog):
    """MUTATION: let the OSError through; name the token in the reason; call it final - red."""
    from vaf.harness.ws_client import ServiceRefused, ServiceSocket
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    port = holder.getsockname()[1]
    holder.close()
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ServiceRefused) as caught:
        ServiceSocket.connect(TOKEN, base=f"http://127.0.0.1:{port}", open_timeout=3)
    assert caught.value.reason == (f"VAF's web server does not answer at "
                                   f"http://127.0.0.1:{port}. `vaf health` shows why.")
    assert caught.value.final == ""                 # a service that restarts looks like this
    assert TOKEN not in str(caught.value) and TOKEN not in caplog.text


def test_the_handshake_is_never_logged_with_the_cookie(caplog):
    """The websockets client logs the request headers at debug level; its logger writes
    nowhere here. MUTATION: pass no logger (the module's default) - red."""
    from vaf.harness.ws_client import ServiceSocket
    caplog.set_level(logging.DEBUG)
    with stub_service(_greets(_greeting())) as (base, _seen):
        ServiceSocket.connect(TOKEN, base=base, open_timeout=5).close()
    assert TOKEN not in caplog.text


def test_send_refuses_a_type_the_server_does_not_dispatch_on():
    """MUTATION: drop the CLIENT_TYPES check - red."""
    from vaf.harness.ws_client import ServiceSocket
    got = []
    heard = threading.Event()

    def then(connection):
        try:
            got.append(json.loads(connection.recv(timeout=5)))
        except Exception:
            pass
        heard.set()

    with stub_service(_greets(_greeting(), then)) as (base, _seen):
        sock = ServiceSocket.connect(TOKEN, base=base, open_timeout=5)
        try:
            with pytest.raises(ValueError):
                sock.send("not_a_type", content="x")
            sock.send("get_sessions")
            assert heard.wait(5), "the stub never received the frame"
        finally:
            sock.close()
    assert got == [{"type": "get_sessions"}]


def test_frames_yield_every_dict_and_end_with_the_connection():
    from vaf.harness.ws_client import ServiceSocket

    def then(connection):
        connection.send(json.dumps({"type": "a_type_from_a_newer_server"}))
        connection.send("not json")
        connection.send(json.dumps([1, 2]))
        connection.send(json.dumps({"type": "session_list", "sessions": []}))

    with stub_service(_greets(_greeting(), then)) as (base, _seen):
        sock = ServiceSocket.connect(TOKEN, base=base, open_timeout=5)
        frames = list(sock.frames())
    assert [f["type"] for f in frames] == ["a_type_from_a_newer_server", "session_list"]


def test_the_address_is_this_machines_server_and_8005_with_tls(monkeypatch):
    """The one address rule for a process on this machine (`internal_api_base`): 8001, and
    the plain internal port 8005 while TLS is on. MUTATION: hardcode 8001 - red."""
    from vaf.core.config import Config
    from vaf.harness.ws_client import service_ws_url
    real_get = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: True if key == "local_network_tls_enabled"
        else real_get(key, default)))
    assert service_ws_url() == "ws://127.0.0.1:8005/ws"
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: False if key == "local_network_tls_enabled"
        else real_get(key, default)))
    assert service_ws_url() == "ws://127.0.0.1:8001/ws"


def test_the_module_imports_without_the_web_server():
    """`import vaf.harness.ws_client` loads neither fastapi nor websockets (the server
    extra is needed only to open a socket)."""
    import subprocess
    import sys
    code = ("import sys; import vaf.harness.ws_client; "
            "print(sorted(m for m in ('fastapi', 'websockets', 'vaf.harness.web_server') "
            "if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_frames_that_are_not_objects_do_not_extend_the_wait():
    """A peer that sends a non-object frame every 0.2 s: `recv(timeout=1)` still ends with
    TimeoutError, one deadline for the whole call. MUTATION: pass the full timeout again after
    every skipped frame (the call never ends) - red."""
    from vaf.harness.ws_client import ServiceSocket
    stop = threading.Event()

    def then(connection):
        while not stop.is_set():
            with contextlib.suppress(Exception):
                connection.send("[1]")
            stop.wait(0.2)

    with stub_service(_greets(_greeting(), then)) as (base, _seen):
        sock = ServiceSocket.connect(TOKEN, base=base, open_timeout=5)
        box = {}

        def _call():
            try:
                sock.recv(timeout=1)
            except TimeoutError:
                box["timed_out"] = True
        caller = threading.Thread(target=_call, daemon=True)
        caller.start()
        caller.join(6)
        stop.set()
        sock.close()
    assert box.get("timed_out") is True



@pytest.mark.parametrize("url, shown", [
    ("ws://127.0.0.1:8001/ws", "http://127.0.0.1:8001"),
    ("wss://127.0.0.1:8443/ws", "https://127.0.0.1:8443"),
    ("ws://wsbox:8001/ws", "http://wsbox:8001"),
    ("ws://127.0.0.1:8001", "http://127.0.0.1:8001"),
    ("ws://ws", "http://ws"),
    ("ws://ws/ws", "http://ws"),
])
def test_the_address_a_refusal_names(url, shown):
    """Only a trailing /ws comes off, and wss reads as https. MUTATION: split on the first
    /ws (a host named ws... is cut) - red."""
    from vaf.harness.ws_client import http_address
    assert http_address(url) == shown
