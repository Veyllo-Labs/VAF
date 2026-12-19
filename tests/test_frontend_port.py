# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The web interface's local port has ONE reader: ``vaf.network.binding.frontend_port``.

The backend serves the web interface itself (vaf/harness/ui_bundle.py), so the port this
machine's window and browser open it on is the backend's plain local port: the internal
channel (8005) while TLS is on, whose 8001 then speaks HTTPS, else 8001. It used to be the
port a Next.js server process recorded in ``~/.vaf/web_port`` (3000, or the next free one),
with a ``VAF_WEB_UI_PORT`` override; both are gone with that process. ws-config, the OAuth
returns of GitHub, the cloud, mail and MCP, the tray and the CLI hints read this one answer,
which is the rule ``parent_relay.internal_api_base`` already had for the same listener.
"""
import re
from pathlib import Path

import pytest

from vaf.core.config import Config
from vaf.network import binding

REPO = Path(__file__).resolve().parents[1]


def _config(monkeypatch, **values):
    real = Config.get.__func__

    def fake(cls, key, default=None):
        if key in values:
            return values[key]
        return real(cls, key, default)

    monkeypatch.setattr(Config, "get", classmethod(fake))


@pytest.mark.parametrize("tls,port", [(False, 8001), (True, 8005)])
def test_the_port_is_the_backends_plain_local_one(monkeypatch, tls, port):
    """MUTATIONS: answer 3000; ignore TLS - red."""
    _config(monkeypatch, local_network_tls_enabled=tls, local_network_port_frontend=3000)
    assert binding.frontend_port() == port


def test_one_rule_with_the_subprocess_lane(monkeypatch):
    """A subprocess reaches the same listener (parent_relay.internal_api_base); the two rules
    cannot drift because one is read through the other."""
    from urllib.parse import urlsplit

    from vaf.core.parent_relay import internal_api_base
    for tls in (False, True):
        _config(monkeypatch, local_network_tls_enabled=tls)
        assert binding.frontend_port() == urlsplit(internal_api_base()).port


@pytest.mark.parametrize("network,tls,expected", [
    (False, False, "http://localhost:8001"),
    (False, True, "http://localhost:8005"),
    (True, False, "http://localhost:8001"),
])
def test_the_oauth_return_address_is_the_backends(monkeypatch, network, tls, expected):
    from vaf.network import oauth_redirect
    _config(monkeypatch, local_network_enabled=network, local_network_tls_enabled=tls)
    assert oauth_redirect.frontend_base_url() == expected


def test_network_and_tls_return_through_the_proxy(monkeypatch):
    from vaf.network import oauth_redirect
    _config(monkeypatch, local_network_enabled=True, local_network_tls_enabled=True,
            local_network_https_port=8443)
    assert oauth_redirect.frontend_base_url().startswith("https://localhost")


def test_no_port_record_and_no_override_are_read():
    """The record and the override belonged to the frontend's server process. MUTATION: read
    VAF_WEB_UI_PORT or ~/.vaf/web_port again anywhere in vaf/ - red."""
    readers = []
    for path in (REPO / "vaf").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"VAF_WEB_UI_PORT|[\"']web_port[\"']\)|frontend_port_file|recorded_frontend_port",
                     text):
            readers.append(path.relative_to(REPO).as_posix())
    assert readers == []
    assert not hasattr(binding, "frontend_port_file")
    assert not hasattr(binding, "recorded_frontend_port")


@pytest.mark.parametrize("tls", [False, True])
def test_ws_config_names_the_same_port(monkeypatch, tls):
    """ws-config is the other reader of the rule: the window's socket goes where its page is.
    MUTATION: answer local_network_port or a literal 8005 again - red."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import vaf.api.network_routes as nr
    _config(monkeypatch, local_network_tls_enabled=tls, local_network_port=8001)
    monkeypatch.setattr(binding, "frontend_port", lambda: 4321)
    app = FastAPI()
    app.include_router(nr.router)
    assert TestClient(app).get("/api/network/ws-config").json() == {"useWss": False, "port": 4321}
