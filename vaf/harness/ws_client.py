# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A program's connection to the running VAF service over its versioned `/ws`.

The terminal app attached to the service (`vaf/cli/tui_app/service_bridge.py`) is the first
client of it that is not a browser. `ServiceSocket.connect` opens the socket on this machine's
own address of the server (`parent_relay.internal_api_base()`: port 8001, or the plain internal
port 8005 while TLS is on), checks the greeting, and hands back a socket that sends only
the registered client types (`ws_protocol.CLIENT_TYPES`) and yields every frame the server
sends as a dict.

THE TOKEN never forms part of an address. It travels as the `vaf_token` cookie, the way the
web UI's own socket carries it: an address is what gets written down (the websockets client
logs its request line at debug level, a proxy logs what it relays, an exception names the
address it failed on), and a token in the query string would be in each of them. The
websockets client logs to a logger of its own here that writes nowhere, since at debug level
it also logs the request headers. No message this module raises names the token or the
address it was sent with.

THE GREETING decides whether this is a VAF it can talk to: the first frame must be
`auth_state`, `authenticated` must be true, and `protocolVersion` must equal this side's
`PROTOCOL_VERSION`. Anything else closes the socket and raises `ServiceRefused`, as does a port
that nobody answers on. A refusal of the sign-in or of the address arrives at the handshake:
the handler closes (4001, 4003) before it accepts, and the client sees HTTP 403. A server that
closes after accepting is mapped by the close code.

Harness, not framework, for the reason `ws_protocol.py` gives: `/ws` is VAF's product wire,
and a stranger's own harness never speaks it. Stdlib, the `vaf` facade and `ws_protocol` at
import; `websockets` (the `server` extra) only when a socket is opened, so importing this
module needs no fastapi.
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
from typing import Any, Callable, Dict, Iterator, Optional
from urllib.parse import urlsplit

from vaf.harness.ws_protocol import CLIENT_TYPES, PROTOCOL_VERSION

__all__ = ["NO_GREETING", "OTHER_VERSION", "SIGNED_OUT", "ServiceRefused", "ServiceSocket",
           "check_greeting", "service_ws_url"]

# The cookie the server reads the token from (`VAF_TOKEN_COOKIE` in vaf/harness/web_server.py,
# which this module may not import: that one needs fastapi).
TOKEN_COOKIE = "vaf_token"

# What the handler's refusals mean for this client (`websocket_endpoint`): before it accepts,
# a close is an HTTP 403 at the handshake; after, the close code.
REFUSED_AT_HANDSHAKE = ("The VAF service refused this terminal's sign-in. Run `vaf run` again. "
                        "If it keeps happening, `vaf users sessions NAME` shows the "
                        "account's sign-ins, the terminal's among them (`vaf users list` "
                        "names the accounts).")
CLOSE_REASONS = {
    4001: "The VAF service did not accept this terminal's sign-in.",
    4003: "The VAF service refused the connection from this machine.",
}


NO_ANSWER = "VAF's web server does not answer at {address}. `vaf health` shows why."

# Why a refusal is final (`ServiceRefused.final`).
SIGNED_OUT = "signed out"
OTHER_VERSION = "other version"
NO_GREETING = "no greeting"


class ServiceRefused(Exception):
    """The service could not be reached, or refused this client. `reason` is a sentence for a
    person; `code` the close code (0 when there was none). Neither ever names the token.
    `final`: why another try with the same token changes nothing (SIGNED_OUT: the sign-in is not
    accepted; OTHER_VERSION: the two speak no common protocol; NO_GREETING: its first frame is
    none this side knows), "" when it may help."""

    def __init__(self, reason: str, code: int = 0, final: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = int(code or 0)
        self.final = final


def _quiet_logger() -> logging.Logger:
    """A logger outside the logging tree that writes nowhere: the websockets client logs the
    handshake's request line and headers, the cookie among them, at debug level, and the
    root logger of the process (or a test's capture) must never receive them."""
    quiet = logging.Logger("vaf.harness.ws_client.wire", level=logging.CRITICAL)
    quiet.addHandler(logging.NullHandler())
    quiet.propagate = False
    return quiet


def service_ws_url(base: Optional[str] = None) -> str:
    """`ws://...:port/ws` of this machine's VAF server: `base` (an `http://` address), else
    `parent_relay.internal_api_base()`, the one address rule for a process on this machine."""
    if base is None:
        from vaf.core.parent_relay import internal_api_base
        base = internal_api_base()
    base = str(base).rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    return f"{base}/ws"


def http_address(url: str) -> str:
    """The server's address a person can read, from its socket address: `wss` read as
    `https` and `ws` as `http`, and a path of `/ws` taken off. The path is read apart from
    the host, so a host named `ws` stays whole."""
    parts = urlsplit(str(url))
    scheme = {"wss": "https", "ws": "http"}.get(parts.scheme, parts.scheme)
    path = "" if parts.path in ("/ws", "/ws/") else parts.path
    return f"{scheme}://{parts.netloc}{path}" if scheme else str(url)


def check_greeting(frame: Any) -> None:
    """Raise `ServiceRefused` unless `frame` is the greeting of a VAF this client can talk to:
    `auth_state`, `authenticated` true, `protocolVersion` equal to `PROTOCOL_VERSION`."""
    if not isinstance(frame, dict) or frame.get("type") != "auth_state":
        raise ServiceRefused("The VAF service did not answer with its greeting.",
                             final=NO_GREETING)
    if frame.get("authenticated") is not True:
        raise ServiceRefused("The VAF service did not sign this terminal in.", final=SIGNED_OUT)
    version = frame.get("protocolVersion")
    if isinstance(version, bool) or version != PROTOCOL_VERSION:
        raise ServiceRefused(
            f"The VAF service speaks version {version!r} of its connection protocol and this "
            f"terminal speaks version {PROTOCOL_VERSION}. Update VAF (`vaf update`) and restart "
            "the service (`vaf restart`) so both run the same version.", final=OTHER_VERSION)


class ServiceSocket:
    """One connection to the running service's `/ws`."""

    def __init__(self, connection, greeting: Dict[str, Any]) -> None:
        self._socket = connection
        self.greeting = greeting
        self._send_lock = threading.Lock()

    @classmethod
    def connect(cls, token: str, *, base: Optional[str] = None, open_timeout: float = 10.0,
                look: Optional[Callable[[], None]] = None) -> "ServiceSocket":
        """`look` is asked once the port has answered and before anything is sent, the token
        included: it raises when the port is not the service's any more."""
        from websockets.exceptions import InvalidHandshake
        from websockets.sync.client import connect

        from vaf.core.log_helper import WS_MAX_SIZE_BYTES

        # One limit for the handshake and the greeting together.
        deadline = time.monotonic() + open_timeout
        url = service_ws_url(base)
        address = http_address(url)
        try:
            where = urlsplit(url)
            port = where.port or (443 if where.scheme == "wss" else 80)
            opened = socket.create_connection((where.hostname, port), timeout=open_timeout)
        except OSError:
            raise ServiceRefused(NO_ANSWER.format(address=address)) from None
        try:
            if look is not None:
                look()
        except BaseException:
            opened.close()
            raise
        opened.settimeout(None)         # that limit was for connecting: a chat can be idle for hours
        try:
            connection = connect(
                url,
                sock=opened,
                additional_headers={"Cookie": f"{TOKEN_COOKIE}={token}"},
                # A program, not a page: no Origin, so the origin guard does not judge it.
                origin=None,
                # The address is this machine's: a proxy from the environment would see the
                # cookie, and has no business with a loopback connection.
                proxy=None,
                max_size=WS_MAX_SIZE_BYTES,
                open_timeout=max(0.0, deadline - time.monotonic()),
                # A clean closing handshake is not needed on the way out: a service that does
                # not answer it holds the quit at most this long.
                close_timeout=2.0,
                logger=_quiet_logger(),
            )
        except InvalidHandshake as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 403:
                raise ServiceRefused(REFUSED_AT_HANDSHAKE, final=SIGNED_OUT) from None
            raise ServiceRefused(
                "The VAF service refused the connection"
                + (f" (HTTP {status})." if status else ".")) from None
        except (OSError, TimeoutError):
            raise ServiceRefused(NO_ANSWER.format(address=address)) from None
        try:
            greeting = json.loads(connection.recv(timeout=max(0.0, deadline - time.monotonic())))
        except TimeoutError:
            connection.close_timeout = 0        # it is silent: nothing to wait for
            _close_quietly(connection)
            raise ServiceRefused("The VAF service did not answer in time. `vaf health` shows "
                                 "why.") from None
        except Exception:
            code = _close_code(connection)
            _close_quietly(connection)
            raise ServiceRefused(
                CLOSE_REASONS.get(code, "The VAF service closed the connection before its "
                                        "greeting."), code=code,
                final=SIGNED_OUT if code in CLOSE_REASONS else "") from None
        try:
            check_greeting(greeting)
        except ServiceRefused:
            _close_quietly(connection)
            raise
        return cls(connection, greeting)

    def send(self, type: str, **fields: Any) -> None:
        """Send one frame. A `type` the server does not dispatch on (`CLIENT_TYPES`) is refused
        here, before anything is sent. Safe from any thread."""
        if type not in CLIENT_TYPES:
            raise ValueError(f"not a /ws client type: {type!r}")
        frame = dict(fields)
        frame["type"] = type
        with self._send_lock:
            self._socket.send(json.dumps(frame, ensure_ascii=False))

    def recv(self, timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """The next frame as a dict, None once the connection has ended. Raises TimeoutError
        when `timeout` passes without a frame. A frame that is not a JSON object is skipped,
        within the same `timeout`: one deadline for the whole call."""
        from websockets.exceptions import ConnectionClosed
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                raw = self._socket.recv(timeout=left)
            except ConnectionClosed:
                return None
            try:
                frame = json.loads(raw)
            except Exception:
                continue
            if isinstance(frame, dict):
                return frame

    def frames(self) -> Iterator[Dict[str, Any]]:
        """Every frame the server sends, until the connection ends. A type the protocol table
        does not list is yielded too: a newer server may add types, and a reader skips what it
        does not know."""
        while True:
            frame = self.recv()
            if frame is None:
                return
            yield frame

    @property
    def close_code(self) -> int:
        return _close_code(self._socket)

    def close(self) -> None:
        _close_quietly(self._socket)

    def __enter__(self) -> "ServiceSocket":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _close_code(connection) -> int:
    try:
        return int(getattr(connection, "close_code", None) or 0)
    except Exception:
        return 0


def _close_quietly(connection) -> None:
    try:
        connection.close()
    except Exception:
        pass
