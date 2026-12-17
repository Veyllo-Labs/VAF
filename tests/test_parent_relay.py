# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The link from a VAF process to the VAF server on this machine (`vaf.core.parent_relay`).

One address, a synchronous `post` and a fire-and-forget `relay`, in the core and without the
web stack, so the engine (the result wake, the live views of a sub-agent child, a created
file's record) reaches the server without importing the web module.
"""
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from vaf.core import parent_relay

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def tls(monkeypatch):
    from vaf.core.config import Config
    state = {"on": False}
    real_get = Config.get
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: state["on"] if k == "local_network_tls_enabled"
        else real_get(k, d)))
    return state


def test_the_address_follows_tls(tls):
    """With TLS the public port speaks HTTPS; the internal one stays plain HTTP.
    MUTATION: hardcode 8001 - red."""
    tls["on"] = True
    assert parent_relay.internal_api_base() == "http://127.0.0.1:8005"
    tls["on"] = False
    assert parent_relay.internal_api_base() == "http://127.0.0.1:8001"


def test_an_unreadable_config_means_the_public_port(monkeypatch):
    from vaf.core.config import Config

    def broken(*a, **k):
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(Config, "get", classmethod(broken))
    assert parent_relay.internal_api_base() == "http://127.0.0.1:8001"


def test_post_sends_json_to_the_path(tls, monkeypatch):
    import requests
    sent = []
    monkeypatch.setattr(requests.Session, "post", lambda self, url, json=None, timeout=None: sent.append(
        (url, json, timeout)))
    parent_relay.post("/api/subagent/stream", {"type": "x", "n": 1}, timeout=0.4)
    assert sent == [("http://127.0.0.1:8001/api/subagent/stream", {"type": "x", "n": 1}, 0.4)]


def test_post_and_relay_never_raise(monkeypatch):
    """A refused port, a raising `requests`, and a submit after the interpreter began to
    shut down cost one event and nothing else.
    MUTATION: drop the try in post, or the try in relay - red."""
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(requests.Session, "post", boom)
    assert parent_relay.post("/api/subagent/stream", {"type": "x"}, timeout=0.1) is None

    class _Closed:
        def submit(self, *a, **k):
            raise RuntimeError("cannot schedule new futures after interpreter shutdown")

    monkeypatch.setattr(parent_relay, "_POOL", _Closed())
    assert parent_relay.relay({"type": "x"}) is None


def test_post_to_a_refused_port_returns(monkeypatch):
    """A real refused connect on loopback: no server, no exception."""
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setattr(parent_relay, "internal_api_base", lambda: f"http://127.0.0.1:{port}")
    assert parent_relay.post("/api/subagent/stream", {"type": "x"}, timeout=0.5) is None


def test_relay_runs_off_thread(monkeypatch):
    """The relay returns before the POST runs, and the POST runs on a `subagent-bridge`
    worker with the path, payload and timeout it was given (default: the stream endpoint,
    1.5 s). MUTATION: call post inline in relay - red."""
    started, release = threading.Event(), threading.Event()
    seen = []

    def slow_post(path, payload, *, timeout):
        seen.append((threading.current_thread().name, path, payload, timeout))
        started.set()
        release.wait(5)

    monkeypatch.setattr(parent_relay, "post", slow_post)
    parent_relay.relay({"type": "x"})
    assert started.wait(5), "the relay never ran"
    assert not release.is_set(), "relay waited for the POST"
    release.set()
    started.clear()
    parent_relay.relay({"type": "y"}, path="/api/workflow/update", timeout=1.0)
    assert started.wait(5)
    names = [s[0] for s in seen]
    assert all(n.startswith("subagent-bridge") for n in names), names
    assert threading.current_thread().name not in names
    assert [s[1:] for s in seen] == [("/api/subagent/stream", {"type": "x"}, 1.5),
                                     ("/api/workflow/update", {"type": "y"}, 1.0)]


def test_imports_no_web_stack():
    """In a fresh interpreter: the relay loads neither the web module nor fastapi nor
    requests at import. MUTATION: import web_interface in the module - red."""
    code = ("import sys\n"
            "import vaf.core.parent_relay as r\n"
            "assert callable(r.relay) and r.FILE_RECORD == 'file_record'\n"
            "bad = [m for m in ('vaf.harness.web_interface', 'fastapi', 'requests')\n"
            "       if m in sys.modules]\n"
            "print(','.join(bad))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=60, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", f"importing the relay loaded: {out.stdout.strip()}"


def _loopback_server():
    """A plain HTTP server on a free loopback port that records the request line's target
    (a proxy sees the absolute URL there)."""
    import http.server
    seen = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


def test_post_never_goes_through_an_environment_proxy(monkeypatch):
    """With HTTP_PROXY set and no loopback exception, the post still goes straight to the
    local server: a screenshot or a file record with its raw path never reaches a proxy.
    MUTATION: drop `session.trust_env = False` (or post with plain requests.post) - red."""
    server, seen = _loopback_server()
    proxy, proxied = _loopback_server()
    try:
        monkeypatch.setattr(parent_relay, "internal_api_base",
                            lambda: f"http://127.0.0.1:{server.server_port}")
        for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.server_port}")
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        parent_relay.post("/api/workflow/update", {"type": "file_record", "filePath": "/x"},
                          timeout=5)
        assert seen == ["/api/workflow/update"]
        assert proxied == [], f"the relay went through the proxy: {proxied}"
    finally:
        server.shutdown()
        proxy.shutdown()
