# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The link from a VAF process to the VAF server on this machine.

A sub-agent child, ``vaf workflow`` and the terminal have no browser of their own. What a
browser should see of their work (a live view, a sub-agent's status line, the Workflow Runtime
and document panels, the wake that tells the server a sub-agent's result is ready, a created
file to record on its chat) travels to the server over loopback HTTP:
``/api/subagent/stream`` for the live views, the panels and the wake, ``/api/workflow/update``
for files and their records. Everything but the wake is an event on the port, which VAF's web
listener posts; nothing else in VAF calls this module for a browser.

This module owns that link: the address (``internal_api_base``), a synchronous ``post``
(``send`` when the caller needs the failure), a fire-and-forget ``relay``, and the one reading
of a relayed event's address (``address``) that both ends share. Whether the caller is such
a child is ``vaf.core.processes.in_subagent_process``, read per call by the caller; it is not
redefined here.

Named boundary: the parent end is the web server's two endpoints, which deliver straight to
the browsers and publish nothing on the server's own event port. Measured: no listener in
the server process other than VAF's web listener, and an application built on VAF has no
such endpoint at all. A relayed event therefore reaches the server's browsers, not the
server's listeners.

Stdlib-only at import; ``requests`` and the config are imported when a call needs them, so
the engine (``vaf.core.subagent_ipc``) reaches the server without the web stack.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

__all__ = ["FILE_RECORD", "address", "internal_api_base", "post", "relay", "send"]

_log = logging.getLogger("vaf.core.parent_relay")

# The internal message type of a created file relayed for recording: a sub-agent child
# never writes its parent's session file, the server records it. Never sent to a browser.
FILE_RECORD = "file_record"

# Fire-and-forget workers for ``relay``. Callers run inside a browser-use asyncio loop and
# inside an SSE parse loop, so a synchronous POST would stall the agent and not merely the
# view; a daemon thread of its own per call would drop the terminal frame at the child's
# exit, while a pool's queued tasks finish at a normal interpreter exit.
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="subagent-bridge")


def internal_api_base() -> str:
    """Base URL for SUBPROCESS -> backend HTTP calls (single source, Rule 2).

    With local_network_tls_enabled the public port 8001 speaks HTTPS; plain-HTTP
    requests there die silently. The backend keeps a plain-HTTP INTERNAL port
    (8005) for exactly this. Several senders hardcoded http://127.0.0.1:8001 and
    lost every event in TLS setups - live incident: the @workflow subprocess's
    workflow_start/update/done never reached the UI, so the SubAgent window
    showed instead of the Workflow Runtime panel.

    VAF's server (the tray) binds these two at fixed ports, 8001 and 8005 with TLS on;
    ``local_network_port`` is not read here, and the tray does not read it for them either.
    """
    try:
        from vaf.core.config import Config
        tls_on = Config.get("local_network_tls_enabled", False)
    except Exception:
        tls_on = False
    return "http://127.0.0.1:8005" if tls_on else "http://127.0.0.1:8001"


def address(payload: dict) -> tuple:
    """``(session, room)`` of a relayed event: its ``sessionId`` and ``roomId``, each
    stripped, ``""`` for one that is absent or blank. The one reading the sender (VAF's web
    listener) and the server's endpoint share, so a blank stamp is no address at either end:
    never relayed as one, and never taken for one there."""
    def _clean(value):
        return value.strip() if isinstance(value, str) else ""
    return _clean(payload.get("sessionId")), _clean(payload.get("roomId"))


def send(path: str, payload: dict, *, timeout: float, base: str = None) -> None:
    """POST ``payload`` as JSON to ``path`` on the local server (``base``, else
    ``internal_api_base()``), on this thread, and raise what ``requests`` raises: for a
    caller that remembers a refused connect (the web interface's push fallback). Never
    through a proxy from the environment (``trust_env`` off, the loopback rule of the CLI's
    own calls): the call does not leave the machine, and with ``HTTP_PROXY`` set and no
    loopback exception every screenshot, live view and file record would go to that proxy.
    Reads no answer."""
    import requests
    with requests.Session() as session:
        session.trust_env = False
        session.post(f"{base or internal_api_base()}{path}", json=payload, timeout=timeout)


def post(path: str, payload: dict, *, timeout: float) -> None:
    """``send`` that never raises: a server that is down, refuses the payload or answers
    with an error costs this one event, and the sender goes on. That is what every other
    caller needs - a live view, a status line, a wake with a poll behind it."""
    try:
        send(path, payload, timeout=timeout)
    except Exception:
        _log.debug("post to %s failed", path, exc_info=True)


def relay(payload: dict, *, path: str = "/api/subagent/stream", timeout: float = 1.5) -> None:
    """``post`` on one of two shared worker threads (named ``subagent-bridge``), without
    waiting. Never raises, also not after the interpreter began to shut down."""
    try:
        _POOL.submit(post, path, payload, timeout=timeout)
    except Exception:
        _log.debug("relay to %s not queued", path, exc_info=True)
