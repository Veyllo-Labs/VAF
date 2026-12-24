# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What an account sees of the MCP servers an administrator registered.

A command, an address and a reason can hold a token, so the list with them is the
administrator's (`servers_for_display(admin=True)`); every other account gets the names and the
state. Asked through the real /ws endpoint, as both.
"""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.mcp_registry as reg
from test_chat_creation_names_its_owner import (  # noqa: F401 - the fixtures `store` and `web`
    ADMIN, ALICE, _connect, _drain, store, web)

SECRET = "MARK3Rsk7Qz"
SERVERS = {
    "local": {"command": f"npx -y some-server@1.0.0 --token {SECRET}", "env": {f"{SECRET}_NAME": ""}},
    "remote": {"transport": "http", "url": f"https://alice:{SECRET}@mcp.example.com:8443/s/{SECRET}/mcp;k={SECRET}?key={SECRET}#{SECRET}",
               "auth": "oauth", "oauth_client_id": SECRET, "permission_level": "read"},
    "off": {"command": SECRET, "enabled": False},
}
STATUS = {"local": {"connected": False, "tool_count": 0, "error": f"why {SECRET}"},
          "remote": {"connected": True, "tool_count": 3, "error": None}}


@pytest.fixture
def servers(tmp_path, monkeypatch):
    path = tmp_path / "mcp_servers.json"
    path.write_text(json.dumps({"servers": SERVERS}), encoding="utf-8")
    monkeypatch.setattr(reg, "get_mcp_manifest_path", lambda: path)


def _ask(web, monkeypatch, scope, name):  # noqa: F811
    monkeypatch.setattr(web.server.manager, "agent_instance",
                        SimpleNamespace(_mcp_server_status=STATUS, tools={}), raising=False)
    with _connect(scope, name) as ws:
        _drain(ws)
        ws.send_json({"type": "get_mcp_servers"})
        for _ in range(50):
            frame = ws.receive_json()
            if frame.get("type") == "mcp_servers":
                return {row["name"]: row for row in frame["servers"]}
    raise AssertionError("no answer")


def test_a_regular_account_gets_names_and_state(servers, web, monkeypatch):  # noqa: F811
    """What the page shows it is the number of servers and how many are connected. MUTATIONS:
    answer every account alike; add `command`, `url`, `env` or `error` to its fields - red."""
    rows = _ask(web, monkeypatch, ALICE, "alice")
    assert SECRET not in json.dumps(rows)
    assert rows["remote"] == {
        "name": "remote", "enabled": True, "connected": True, "tool_count": 3,
        "sign_in_required": False, "auth": "oauth", "permission_level": "read"}
    assert [(n, r["enabled"], r["connected"]) for n, r in rows.items()] == [
        ("local", True, False), ("remote", True, True), ("off", False, False)]


def test_an_administrator_gets_what_the_editor_needs(servers, web, monkeypatch):  # noqa: F811
    """MUTATION: give everybody the short list - red."""
    rows = _ask(web, monkeypatch, ADMIN, "owner")
    assert rows["local"]["command"] == SERVERS["local"]["command"]
    assert rows["local"]["error"] == f"why {SECRET}"
    assert rows["local"]["env"] == {f"{SECRET}_NAME": ""}
    assert rows["remote"]["url"] == SERVERS["remote"]["url"] and rows["remote"]["oauth_client_id"] == SECRET


def test_the_short_list_is_the_default(servers):
    """A caller that says nothing about the account gets nothing it could leak. MUTATION:
    `admin=True` by default - red."""
    assert SECRET not in json.dumps(reg.servers_for_display(STATUS))


def test_the_sign_in_list_names_scheme_host_and_port_of_an_address(servers):
    """Every account sees the servers it can sign in to. MUTATIONS: hand out the address as it
    is registered; with its path (`display_url`) - red."""
    from vaf.core.mcp_oauth import sign_in_status
    rows = sign_in_status(ALICE)
    assert [row["url"] for row in rows] == ["https://mcp.example.com:8443"]
    assert SECRET not in json.dumps(rows)


UNREADABLE = [f"http://h.example:{SECRET}/x", f"u:{SECRET}@host/x", f"{SECRET}/x", f"http://[{SECRET}/x",
              f"http://127.0.0.1:9999999/{SECRET}", f"http://127.0.0.1:9/{SECRET}\x01", f"ftp://h/{SECRET}",
              f"//h/{SECRET}", "",
              # All of it is the host, for urllib and for httpx.
              *(f"http://127.0.0.1{sign}{SECRET}/x" for sign in (";k=", ",", " ", "%2F", "=", "&", "|", "\u2003")),
              f"http://[fe80::1%25{SECRET}]/x", f"http://[::1%{SECRET}]/x", f"https:/h/{SECRET}"]


@pytest.mark.parametrize("url", UNREADABLE)
def test_an_address_that_cannot_be_read_is_not_repeated(tmp_path, monkeypatch, url):
    """Not in the sign-in list, not when the sign-in is started, not in a tool's answer.
    MUTATION: treat every address as readable - red."""
    from vaf.core.mcp_oauth import sign_in_status, start_sign_in
    cfg = {"transport": "http", "url": url, "auth": "oauth"}
    path = tmp_path / "mcp_servers.json"
    path.write_text(json.dumps({"servers": {"svc": cfg}}), encoding="utf-8")
    monkeypatch.setattr(reg, "get_mcp_manifest_path", lambda: path)
    assert [row["url"] for row in sign_in_status(ALICE)] == [""]
    with pytest.raises(ValueError, match="the MCP server 'svc' cannot be reached: its address cannot be read"):
        start_sign_in("svc", user_scope_id=ALICE, username="alice", redirect_uri="http://localhost/x")
    said = reg.call_registered_tool("svc", {"transport": "http", "url": url}, "echo", {})
    assert said.startswith("Error: MCP server 'svc': its address cannot be read.") and SECRET not in said


@pytest.mark.parametrize("url, shown", [
    ("https://mcp.example.com/s/k", "https://mcp.example.com"),
    ("http://my_box-1.lan:8080/x", "http://my_box-1.lan:8080"), ("http://[::1]:99/x", "http://[::1]:99"),
    ("http://[::1%1]:99/x", "http://[::1%1]:99"),       # a numbered zone, which can be reached
    ("https://m\u00fcller.example/x", "https://m\u00fcller.example"),
    ("https://\u0e17\u0e35\u0e48.example/x", "https://\u0e17\u0e35\u0e48.example")])
def test_an_ordinary_host_is_shown(url, shown):
    """MUTATION: letters and digits alone, which leaves the Thai vowel signs out - red."""
    from vaf.core.mcp_remote import address_origin
    assert address_origin(url) == shown


@pytest.mark.parametrize("url", [
    f" https://mcp.example.com/s/{SECRET}/mcp?token={SECRET}", f" https://alice:{SECRET}@mcp.example.com/x",
    f"\n https://mcp.example.com{SECRET}/x"])
def test_blanks_around_an_address(tmp_path, monkeypatch, url):
    """The request library reads one as a path, and its refusal quotes the text. MEASURED BEFORE:
    the model of a regular account got the whole address with its key. A stored address is read
    without its blanks, so such a server works; one that comes another way is not repeated.
    MUTATIONS: ask `urlsplit` alone whether there is a host; load the text as it is stored - red."""
    from vaf.core.mcp_oauth import sign_in_status
    from vaf.core.mcp_remote import address_origin
    cfg = {"transport": "http", "url": url, "auth": "none"}
    said = reg.call_registered_tool("svc", cfg, "echo", {}, user_scope_id=ALICE)
    assert said.startswith("Error: MCP server 'svc': its address cannot be read.") and SECRET not in said
    assert address_origin(url) == ""
    path = tmp_path / "mcp_servers.json"
    path.write_text(json.dumps({"servers": {"svc": {**cfg, "url": url + " ", "auth": "oauth"},
                                            "odd": "text", "none": {"url": None}}}), encoding="utf-8")
    monkeypatch.setattr(reg, "get_mcp_manifest_path", lambda: path)
    assert reg.load_mcp_manifest()["servers"]["svc"]["url"] == url.strip()
    [row] = sign_in_status(ALICE)
    assert row["url"].startswith("https://mcp.example.com")


def test_a_failed_call_names_the_server_and_not_its_address():
    """The answer goes to the model, for every account that may call the tool. MUTATION: name
    the address without its query, as for a URL the model chose - red."""
    for url in (f"http://127.0.0.1:9/s/{SECRET}/mcp", f"http://a:{SECRET}@127.0.0.1:9/mcp;k={SECRET}?k={SECRET}"):
        said = reg.call_registered_tool("svc", {"transport": "http", "url": url}, "echo", {})
        assert said.startswith("Error: MCP server 'svc': the server could not be reached"), said
        assert SECRET not in said


def test_a_count_that_was_not_sent_is_not_shown():
    """The short row carries no number of signed-in accounts. MUTATION: show 0 for it - red."""
    card = (Path(__file__).resolve().parents[1] / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    assert "srv.auth === 'oauth' && srv.accounts_signed_in !== undefined && (" in card
    assert "accounts_signed_in ?? 0" not in card


def test_only_an_administrators_branch_sends_the_full_list():
    """Every use of the payload in web_server.py says whose it is. MUTATION: send the full list
    after a save without the role check around it - red."""
    source = (Path(__file__).resolve().parents[1] / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    calls = re.findall(r"_mcp_servers_payload\((.*?)\)\}", source)
    assert calls == ["agent, admin=_ml_admin", "agent, admin=_ms_admin", "agent, admin=_md_admin"]
    assert source.count("servers_for_display(") == 1
