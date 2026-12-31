# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What an exception of a hand-sent HTTP request (``requests``) says about the connection.

`requests` files very different things under one ConnectionError: a refused connect, a
connection that broke off, a certificate that was refused, a proxy that said no, and a read
that stayed silent for its whole timeout. A caller that retries on the class alone waits for
a certificate to get better, and one that reports on it alone calls every one of them
"offline". ``connection_failure`` tells them apart by the exception's causes.

Users: the coder's model requests (vaf/tools/coder.py) and the parts of a long Telegram text
(vaf/core/telegram_send.py). ``never_connected`` also answers the web interface's push and the
terminal's heartbeat, ``error_chain`` ``vaf users``, which asks only for a refused connect.

Named boundary: not on the public facade. The SDK lanes retry through
``BaseAIProvider._with_retry`` (vaf/core/api_backend.py), whose errors are the SDKs' own
classes, and an embedder reaches a model through Agent, on top of those lanes; the coder is
the one place that sends a chat request by hand and retries it.
"""
from __future__ import annotations

import ssl
from typing import List

# The kinds. Only LOST is worth another try after a wait.
LOST = "lost"            # refused, reset, broken off, no route, no name, no connect in time
SILENT = "silent"        # connected, then nothing for the whole read timeout
TLS = "tls"              # the certificate or the TLS settings were refused
PROXY = "proxy"          # the configured proxy did not pass the request on
ADDRESS = "address"      # the address is malformed or not allowed


def error_chain(error: object) -> List[BaseException]:
    """``error`` and every exception inside it, each once: its cause, its context, the
    ``reason`` urllib3 keeps and the exceptions among its arguments. Only exceptions are
    followed: the ``reason`` of an ssl.SSLError or a UnicodeError is a text."""
    found: List[BaseException] = []
    seen, stack = set(), [error]
    while stack:
        e = stack.pop()
        if not isinstance(e, BaseException) or id(e) in seen:
            continue
        seen.add(id(e))
        found.append(e)
        stack += [e.__cause__, e.__context__, getattr(e, "reason", None), *e.args]
    return found


def never_connected(error: BaseException) -> bool:
    """The connect itself failed (refused, unreachable, no such name, connect timeout), not the
    request after it. A server that accepted and then reset or closed is listening: requests
    raises the same ConnectionError for it, but with a ProtocolError inside instead of urllib3's
    NewConnectionError. So is one whose TLS handshake failed (`TLS`)."""
    from requests.exceptions import ConnectTimeout
    from urllib3.exceptions import NewConnectionError
    return isinstance(error, ConnectTimeout) or any(
        isinstance(e, (ConnectionRefusedError, NewConnectionError)) for e in error_chain(error))


def connection_failure(error: BaseException) -> str:
    """The kind of connection failure ``error`` is, or "" when it is none.

    A name that does not resolve is LOST, not ADDRESS: a machine without a network gives the
    same answer (on macOS and Windows with the same error code), and a wrong host name costs
    only the bounded wait. A TLS connection cut off in the middle (an EOF) is LOST as well;
    every other TLS error is TLS."""
    from requests import exceptions as rq
    from urllib3.exceptions import ReadTimeoutError

    if isinstance(error, rq.InvalidJSONError):
        return ""
    # InvalidURL, MissingSchema, InvalidSchema, and the destination guard's EgressRefused.
    if isinstance(error, rq.RequestException) and isinstance(error, ValueError):
        return ADDRESS
    if not isinstance(error, (rq.ConnectionError, rq.Timeout, rq.ChunkedEncodingError,
                              ConnectionError)):
        return ""
    if isinstance(error, rq.ProxyError):
        return PROXY
    chain = error_chain(error)
    if isinstance(error, rq.Timeout) and not isinstance(error, rq.ConnectTimeout):
        return SILENT
    # A read that times out in the middle of a stream is a ConnectionError in requests.
    if any(isinstance(e, ReadTimeoutError) for e in chain):
        return SILENT
    if any(isinstance(e, (rq.SSLError, ssl.SSLError)) for e in chain):
        cut_off = any(isinstance(e, (ssl.SSLEOFError, ssl.SSLZeroReturnError))
                      or (isinstance(e, ssl.SSLError) and "UNEXPECTED_EOF" in str(e))
                      for e in chain)
        return LOST if cut_off else TLS
    return LOST
