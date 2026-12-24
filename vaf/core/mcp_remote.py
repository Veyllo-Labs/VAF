# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Remote MCP servers: one live session per server, over the protocol as the specification
defines it, through the official `mcp` SDK.

What this replaces, measured: the HTTP path POSTed `{"name", "arguments"}` to
`<url>/tools/call` and `{}` to `<url>/tools/list` - no JSON-RPC, no `initialize`, no
`Mcp-Session-Id`, no `Authorization` - so no server that implements the specification ever
answered it, and the SSE path returned "not yet fully implemented". Hosted MCP servers are
remote and speak Streamable HTTP; none of them could be used.

The shape:
- One background thread runs one asyncio loop for every remote session in the process. A
  session is held open by a task of its own (the SDK's transports are anyio contexts, which
  must be entered and left in the same task); calls from any thread are submitted to the loop
  and waited for with a timeout. The caller's thread blocks, the loop never does.
- A session that ends while calls wait on it (the server went away, or its sign-in stopped
  working and the SDK's authorization flow raised inside the request) fails those calls at
  once with its reason. They used to wait for an answer nobody would send, until the call
  timeout, because the SDK ends the transport's task group but not the caller's request.
- A session is keyed by transport, URL, a digest of the headers and the account it signs in
  as (`RemoteAuth.account`, empty for a server without a sign-in), so a changed token opens a
  new one and two accounts signed in to the same server never share a session. A session idle for `IDLE_PING_SECONDS` is pinged before it is used (a ping is
  idempotent); if the ping fails, the session is reopened. A `tools/call` is never retried: a
  tool may have acted before its answer was lost, and doing it twice is worse than an error.
- `transport` is "http" (Streamable HTTP, the current transport) or "sse" (the older one).

stdio servers are not here: they are local processes and keep their own loop in
vaf/tools/mcp_client.py. Named boundary: that loop is hand-written and works; moving it onto
the SDK is a separate change with its own risk (Windows process flags, the warm-process cache).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TRANSPORTS = ("http", "sse")
IDLE_PING_SECONDS = 60.0
CONNECT_TIMEOUT_SECONDS = 20.0
CALL_TIMEOUT_SECONDS = 120.0


class RemoteMcpError(Exception):
    """A remote MCP server could not be reached or refused the request; the message says why."""


class McpSignInRequired(RemoteMcpError):
    """The account has to sign in to the server first (again, once a sign-in has run out); the
    message says where. Raised before any request when there is no sign-in at all, and from the
    SDK's authorization flow when a stored one no longer works (vaf/core/mcp_oauth.py)."""


class RemoteMcpUnauthorized(RemoteMcpError):
    """The server answered 401: no token, a wrong one, or it wants a sign-in."""


@dataclass(frozen=True)
class RemoteAuth:
    """How a session signs in: `account` keeps one account's session apart from another's (it
    is part of the pool key), `make()` builds the `httpx.Auth` a new session is opened with."""
    account: str
    make: Callable[[], Any]


def _chain(exc: BaseException) -> List[BaseException]:
    """Every exception inside `exc`: anyio wraps errors in groups, httpx chains causes."""
    seen: List[BaseException] = []
    stack = [exc]
    while stack:
        cur = stack.pop()
        seen.append(cur)
        inner = getattr(cur, "exceptions", None)
        if inner:
            stack.extend(inner)
        elif cur.__cause__ is not None:
            stack.append(cur.__cause__)
    return seen


def _describe(exc: BaseException) -> str:
    """One readable reason out of whatever the transport raised."""
    seen = _chain(exc)
    for cur in seen:
        if isinstance(cur, McpSignInRequired):
            return str(cur)
    # The destination guard's refusal travels as the cause of an httpx.ConnectError: its
    # reason, not "could not be reached".
    from vaf.network.egress import EgressRefused
    for cur in seen:
        if isinstance(cur, EgressRefused):
            return str(cur)
    for cur in seen:
        if type(cur).__name__ in ("OAuthFlowError", "OAuthTokenError", "OAuthRegistrationError"):
            return f"the sign-in failed: {cur}"
    for cur in seen:
        response = getattr(cur, "response", None)
        status = getattr(response, "status_code", None)
        if status == 401:
            return "the server refused the access (401): the token is missing or wrong"
        if status == 403:
            return "the server refused the access (403)"
        if status:
            return f"the server answered HTTP {status}"
    for cur in seen:
        name = type(cur).__name__
        if name in ("ConnectError", "ConnectTimeout", "ReadTimeout", "RemoteProtocolError"):
            return f"the server could not be reached ({name})"
    leaf = seen[-1] if seen else exc
    return str(leaf) or type(leaf).__name__


def error_line(message: Any) -> str:
    """The text of a tool result that reports an error, for both lanes (this one and the
    stdio lane in `vaf.tools.mcp_client`): `MCP Error:` and the result's message, or a
    fallback when the message is missing, empty or only whitespace."""
    text = "" if message is None else str(message)
    return f"MCP Error: {text if text.strip() else 'the tool reported an error'}"


def render_result(result: Any) -> str:
    """A CallToolResult as the text a tool returns: text parts joined, other parts named, the
    structured result when there is no text, `MCP Error:` in front of an error result."""
    parts: List[str] = []
    for item in getattr(result, "content", None) or []:
        kind = getattr(item, "type", "")
        if kind == "text":
            parts.append(str(getattr(item, "text", "")))
        elif kind in ("image", "audio"):
            parts.append(f"[{kind}: {getattr(item, 'mimeType', '') or 'unknown type'}]")
        elif kind == "resource_link":
            parts.append(f"[resource: {getattr(item, 'uri', '')}]")
        elif kind == "resource":
            res = getattr(item, "resource", None)
            text = getattr(res, "text", None)
            parts.append(str(text) if text is not None else f"[resource: {getattr(res, 'uri', '')}]")
    text = "\n".join(p for p in parts if p)
    if not text and getattr(result, "structuredContent", None) is not None:
        text = json.dumps(result.structuredContent, ensure_ascii=False)
    if getattr(result, "isError", False):
        return error_line(text)
    return text


class _Session:
    def __init__(self) -> None:
        self.session: Any = None
        self.closed: Optional[asyncio.Event] = None
        self.ended: Optional[asyncio.Event] = None    # set when the holding task is over
        self.error: Optional[BaseException] = None    # why it ended, when it failed
        self.task: Optional[asyncio.Task] = None
        self.last_used = 0.0
        self.dead = False

    async def run(self, coro):
        """Run one request on this session; if the session ends first, fail with its reason
        instead of waiting for a response that can no longer come."""
        request = asyncio.ensure_future(coro)
        ended = asyncio.ensure_future(self.ended.wait())
        try:
            await asyncio.wait({request, ended}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            request.cancel()
            raise
        finally:
            ended.cancel()
        if request.done():
            return request.result()
        request.cancel()
        if self.error is not None:
            raise self.error
        raise RemoteMcpError("the session to the server ended")


class RemotePool:
    """The process's remote MCP sessions. Thread-safe; every method may be called from any
    thread except the pool's own loop."""

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._start_lock = threading.Lock()
        self._sessions: Dict[Tuple[str, str, str, str], _Session] = {}
        self._key_locks: Dict[Tuple[str, str, str, str], asyncio.Lock] = {}

    # -- the loop -------------------------------------------------------------------------

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._start_lock:
            if self._loop is None or not self._loop.is_running():
                loop = asyncio.new_event_loop()
                ready = threading.Event()

                def _run() -> None:
                    asyncio.set_event_loop(loop)
                    loop.call_soon(ready.set)
                    loop.run_forever()

                self._thread = threading.Thread(target=_run, name="vaf-mcp-remote", daemon=True)
                self._thread.start()
                ready.wait(5)
                self._loop = loop
            return self._loop

    def _submit(self, coro, timeout: float):
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:     # Python 3.10: not the builtin TimeoutError
            future.cancel()
            raise RemoteMcpError(f"no answer within {int(timeout)} s")
        except RemoteMcpError:
            raise
        except BaseException as exc:  # noqa: BLE001 - one readable reason for the caller
            chain = _chain(exc)
            if any(isinstance(cur, McpSignInRequired) for cur in chain):
                raise McpSignInRequired(_describe(exc)) from exc
            if any(getattr(getattr(cur, "response", None), "status_code", None) == 401 for cur in chain):
                raise RemoteMcpUnauthorized(_describe(exc)) from exc
            raise RemoteMcpError(_describe(exc)) from exc

    # -- sessions -------------------------------------------------------------------------

    @staticmethod
    def _key(transport: str, url: str, headers: Optional[Dict[str, str]],
             auth: Optional[RemoteAuth] = None, egress=None) -> Tuple:
        """The policy is part of the key: a session opened for a server an administrator
        registered (allowed on this machine) must never answer a call that came with the
        model's own URL and the strict policy."""
        digest = hashlib.sha256(json.dumps(headers or {}, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        return (transport, url, digest, auth.account if auth is not None else "", egress)

    async def _run_session(self, entry: _Session, transport: str, url: str,
                           headers: Dict[str, str], ready: "asyncio.Future",
                           auth: Optional[RemoteAuth] = None, egress=None) -> None:
        """Hold one session open until `entry.closed` is set; the SDK's contexts are entered and
        left in this one task. Every request of the session - the transport, a sign-in's
        discovery and token calls, each redirect - goes through the destination guard."""
        from functools import partial

        from mcp import ClientSession
        from mcp.types import Implementation
        from vaf.network.egress import egress_httpx_client
        from vaf.version import __version__

        info = Implementation(name="VAF", version=__version__)
        try:
            http_auth = auth.make() if auth is not None else None
            if transport == "sse":
                from mcp.client.sse import sse_client
                async with sse_client(url, headers=headers or None, timeout=CONNECT_TIMEOUT_SECONDS,
                                      auth=http_auth,
                                      httpx_client_factory=partial(egress_httpx_client, policy=egress)
                                      ) as (read, write):
                    async with ClientSession(read, write, client_info=info) as session:
                        await session.initialize()
                        entry.session = session
                        ready.set_result(session)
                        await entry.closed.wait()
            else:
                from mcp.client.streamable_http import streamable_http_client
                async with egress_httpx_client(headers=headers or None, auth=http_auth, policy=egress) as http:
                    async with streamable_http_client(url, http_client=http) as (read, write, _session_id):
                        async with ClientSession(read, write, client_info=info) as session:
                            await session.initialize()
                            entry.session = session
                            ready.set_result(session)
                            await entry.closed.wait()
        except BaseException as exc:  # noqa: BLE001 - reported to the waiter, the entry is dropped
            entry.error = exc
            if not ready.done():
                ready.set_exception(exc)
            else:
                logger.info("MCP session to %s ended: %s", url, _describe(exc))
        finally:
            entry.dead = True
            entry.session = None
            entry.ended.set()

    async def _session(self, transport: str, url: str, headers: Dict[str, str],
                       auth: Optional[RemoteAuth] = None,
                       connect_timeout: float = CONNECT_TIMEOUT_SECONDS, egress=None):
        """The open session's entry for this key, or a new one. `connect_timeout` bounds opening
        it, which for a sign-in includes the person finishing it in their browser. `egress` is
        the destination policy (vaf.network.egress.EgressPolicy); None means the instance's."""
        if egress is None:
            from vaf.network.egress import EgressPolicy
            egress = EgressPolicy.from_config()
        key = self._key(transport, url, headers, auth, egress)
        lock = self._key_locks.setdefault(key, asyncio.Lock())
        async with lock:
            entry = self._sessions.get(key)
            if entry is not None and not entry.dead and entry.session is not None:
                if time.monotonic() - entry.last_used > IDLE_PING_SECONDS:
                    try:
                        await asyncio.wait_for(entry.session.send_ping(), timeout=10)
                    except BaseException:  # noqa: BLE001 - a session that does not answer a ping is gone
                        await self._close_entry(key)
                        entry = None
                if entry is not None and not entry.dead:
                    entry.last_used = time.monotonic()
                    return entry
            entry = _Session()
            entry.closed = asyncio.Event()
            entry.ended = asyncio.Event()
            ready = asyncio.get_running_loop().create_future()
            entry.task = asyncio.create_task(self._run_session(entry, transport, url, headers, ready, auth,
                                                               egress))
            try:
                await asyncio.wait_for(ready, timeout=connect_timeout)
            except BaseException:
                entry.closed.set()
                raise
            entry.last_used = time.monotonic()
            self._sessions[key] = entry
            return entry

    async def _close_entry(self, key) -> None:
        entry = self._sessions.pop(key, None)
        if entry is not None and entry.closed is not None:
            entry.closed.set()
            if entry.task is not None:
                try:
                    await asyncio.wait_for(entry.task, timeout=5)
                except BaseException:  # noqa: BLE001 - closing is best effort
                    pass

    # -- the calls ------------------------------------------------------------------------

    def list_tools(self, transport: str, url: str, headers: Optional[Dict[str, str]] = None,
                   timeout: float = CONNECT_TIMEOUT_SECONDS,
                   auth: Optional[RemoteAuth] = None, egress=None) -> List[Dict[str, Any]]:
        """The server's tools as plain dicts (name, description, inputSchema, execution...)."""
        async def _go():
            entry = await self._session(transport, url, dict(headers or {}), auth, egress=egress)
            result = await entry.run(entry.session.list_tools())
            return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in result.tools]
        return self._submit(_go(), timeout)

    def call_tool(self, transport: str, url: str, tool: str, arguments: Optional[Dict[str, Any]] = None,
                  headers: Optional[Dict[str, str]] = None, timeout: float = CALL_TIMEOUT_SECONDS,
                  auth: Optional[RemoteAuth] = None, egress=None) -> str:
        """One `tools/call`, rendered as text. Never retried (see the module docstring)."""
        async def _go():
            entry = await self._session(transport, url, dict(headers or {}), auth, egress=egress)
            result = await entry.run(entry.session.call_tool(tool, arguments or {}))
            return render_result(result)
        return self._submit(_go(), timeout)

    def open(self, transport: str, url: str, headers: Optional[Dict[str, str]] = None, *,
             auth: Optional[RemoteAuth] = None,
             connect_timeout: float = CONNECT_TIMEOUT_SECONDS, egress=None) -> "concurrent.futures.Future":
        """Start opening a session without waiting for it: a sign-in, whose session is ready
        only once the person finished signing in. The future completes when it is open (the
        result is not for the caller) or fails with the transport's error."""
        async def _go():
            await self._session(transport, url, dict(headers or {}), auth, connect_timeout, egress)
        return asyncio.run_coroutine_threadsafe(_go(), self._ensure_loop())

    def close(self, url: Optional[str] = None, account: Optional[str] = None) -> None:
        """Close the sessions of one URL, or all of them (a changed or removed server); with
        `account`, only that account's (it signed out)."""
        if self._loop is None or not self._loop.is_running():
            return

        async def _go():
            for key in [k for k in list(self._sessions)
                        if (url is None or k[1] == url) and (account is None or k[3] == account)]:
                await self._close_entry(key)
        try:
            asyncio.run_coroutine_threadsafe(_go(), self._loop).result(10)
        except BaseException:  # noqa: BLE001 - closing is best effort
            pass


_pool: Optional[RemotePool] = None
_pool_lock = threading.Lock()


def display_url(url: str) -> str:
    """A server's URL as it may be shown in a message: scheme, host, port and path, without a
    user name, password, query or fragment, where a token is often carried."""
    from urllib.parse import urlsplit, urlunsplit
    try:
        parts = urlsplit(str(url or ""))
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        netloc = f"{host}:{parts.port}" if parts.port else host
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except ValueError:
        return "(an unreadable URL)"


def address_origin(url: str) -> str:
    """Scheme, host and port of a server's address, for everybody to see: its path can hold a
    key as well. "" for an address no request can be made to, whose parts cannot be told
    apart, or whose host holds a character no host name has (`host;k=<key>`, `host <key>`): the
    parsers take all of that for the host. httpx makes the request, so its reading decides
    whether there is one: an address with a blank in front is a path to it, and to `urlsplit` it
    is not. NAMED BOUNDARY: `https://name:123/rest@host/x` is a valid address of the host `name`,
    so a mistyped user name can be shown as the host."""
    import ipaddress
    from urllib.parse import urlsplit

    import httpx
    try:
        parts = urlsplit(str(url or ""))
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return ""
        if ":" in parts.hostname:
            # A zone is a number here: named ones go with link-local addresses, never fetched.
            host, _, zone = parts.hostname.partition("%")
            ipaddress.IPv6Address(host)
            if zone and not zone.isdigit():
                return ""
        elif any(c.isspace() or (c.isascii() and not (c.isalnum() or c in "-._"))
                 for c in parts.hostname):
            return ""
        parts.port      # raises for one that is no number
        asked = httpx.URL(str(url))
        if asked.scheme not in ("http", "https") or not asked.host:
            return ""
    except (ValueError, httpx.InvalidURL):
        return ""
    return display_url(f"{parts.scheme}://{parts.netloc}")


def registered_egress(url: str):
    """The destination policy for a server an administrator registered: its own host may be
    on this machine or the LAN (a local MCP server is an ordinary setup), while a redirect
    elsewhere and any other host its sign-in discovers are judged by the instance policy.
    A URL the MODEL passes to mcp_call gets the instance policy alone (the pool's default)."""
    from urllib.parse import urlsplit

    from vaf.network.egress import EgressPolicy
    return EgressPolicy.from_config(trusted_host=urlsplit(str(url or "")).hostname or None)


def get_remote_pool() -> RemotePool:
    """The process-wide pool (created on first use)."""
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = RemotePool()
        return _pool


def bearer_headers(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if str(token or "").strip() else {}
