# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A sign-in at a provider does not come back for an account that is gone.

The state of a started sign-in is valid for minutes, longer than an account may exist, and on a
local callback it is the only proof there is. The credentials it brings are stored under the
account's name and scope, where the end of the account has just removed them.

THE RULE: every callback asks whether the state's account stands before it exchanges the code,
with the network switched on or off, and again when it has stored what it brought: the exchange
takes a while. No network and no real store.
"""
import asyncio
import inspect

import pytest
from fastapi import HTTPException
from starlette.datastructures import Headers

from vaf.api import cloud_routes, email_routes, github_routes, mcp_routes, oauth_session_binding
from vaf.core import mcp_oauth, revocation, tool_dispatch
from vaf.core.config import Config

SCOPE = "ab12cd34-0000-4000-8000-000000000001"


class _Request:
    base_url = "http://127.0.0.1:8001/"
    headers = Headers({})
    client = type("C", (), {"host": "127.0.0.1"})()
    state = type("S", (), {"user": None})()


class _Exchanged(Exception):
    """The callback got as far as asking the provider for tokens."""


def _exchange(*_a, **_k):
    raise _Exchanged


@pytest.fixture
def callbacks(monkeypatch):
    for module, fakes in (
            (email_routes, {"get_state_provider": lambda s: "gmail", "get_state_user": lambda s: ("alice", SCOPE)}),
            (github_routes, {"get_state_redirect_base": lambda s: None, "get_state_user": lambda s: ("alice", SCOPE)}),
            (cloud_routes, {"get_state_provider": lambda s: "dropbox", "get_state_redirect_base": lambda s: None,
                            "get_state_username": lambda s: "alice", "get_state_user_scope_id": lambda s: SCOPE})):
        for name, fake in fakes.items():
            monkeypatch.setattr(module, name, fake)
        monkeypatch.setattr(module, "exchange_code_for_tokens", _exchange)
    monkeypatch.setattr(mcp_oauth, "pending_owner", lambda s: {"username": "alice", "user_scope_id": SCOPE})
    monkeypatch.setattr(mcp_oauth, "finish_sign_in", _exchange)
    monkeypatch.setattr(revocation, "_revoked", set())
    return {"mail": email_routes, "github": github_routes, "cloud": cloud_routes, "tool server": mcp_routes}


def _call(module):
    return asyncio.run(module.oauth_callback(_Request(), code="c", state="s", error=""))


@pytest.mark.parametrize("network", [False, True])
@pytest.mark.parametrize("which", ["mail", "github", "cloud", "tool server"])
def test_a_callback_for_a_deleted_account_is_refused(callbacks, monkeypatch, which, network):
    """MUTATION: do not ask in `enforce_callback_actor_binding`, or ask after its early returns -
    red; take the call out of one callback - its cases red."""
    real = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda k, d=None: network if k == "local_network_enabled" else real(k, d)))
    rows = [{"username": "alice", "user_scope_id": SCOPE, "active": True, "role": "user"}]
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: rows)
    with pytest.raises(_Exchanged):
        _call(callbacks[which])                               # the account stands
    rows[:] = [{"username": "bob", "user_scope_id": SCOPE[:-1] + "2", "active": True, "role": "user"}]
    with pytest.raises(HTTPException) as refused:
        _call(callbacks[which])
    assert refused.value.status_code == 403 and refused.value.detail == oauth_session_binding.ACCOUNT_GONE


@pytest.mark.parametrize("ends", [True, False])
@pytest.mark.parametrize("which", ["mail", "github", "cloud", "tool server"])
def test_an_account_that_ends_during_the_exchange_keeps_nothing(callbacks, monkeypatch, tmp_path, which, ends):
    """The end cleans up before the tokens come. Neither they nor the entry in the list of
    connections stay; other connections do. MUTATION: do not ask again - red; ask before the entry
    is written, or remove only one of the two - red; remove it for an account that stands - red."""
    from vaf.cloud import credential_cloud
    from vaf.core import credential_store
    from vaf.core.platform import Platform
    from vaf.github import credential_github
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    for module in (credential_store, credential_cloud):
        monkeypatch.setattr(module, "_store_singleton", None)
        monkeypatch.setattr(module, "keyring_available", lambda: False)
    monkeypatch.setattr(credential_github, "_keyring_available", lambda: False)
    other = {"account_id": "other@example.com"}
    lists = {"mail": ("email_config_by_scope", SCOPE), "github": ("github_config_by_user", "alice"),
             "cloud": ("cloud_config_by_user", "alice")}
    if which in lists:
        key, who = lists[which]
        Config.save({**Config.load(), "local_admin_username": "olga", key: {who: {"accounts": [other]}}})
    rows = [{"username": "alice", "user_scope_id": SCOPE, "active": True, "role": "user"}]
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: rows)
    here, signed_out = "alice@example.com", []
    store = {
        "mail": lambda: credential_store.set_email_oauth_tokens(
            here, "gmail", "t", "r", None, username="alice", user_scope_id=SCOPE),
        "github": lambda: credential_github.set_github_oauth_tokens(
            here, "t", username="alice", user_scope_id=SCOPE),
        "cloud": lambda: credential_cloud.set_cloud_oauth_tokens(
            here, "dropbox", "t", "r", None, "alice", user_scope_id=SCOPE),
        "tool server": lambda: None}
    stored = {
        "mail": lambda: credential_store._store().load(), "cloud": lambda: credential_cloud._store().load(),
        "github": credential_github._load_fallback_data, "tool server": lambda: {}}

    def exchange(*_a, **_k):
        store[which]()
        assert which == "tool server" or len(stored[which]()) == 1
        if ends:
            rows[0] = {**rows[0], "username": "bob", "user_scope_id": SCOPE[:-1] + "2"}
        return {"account_id": here, "username": "alice", "user_scope_id": SCOPE, "ok": True, "server": "s"}
    monkeypatch.setattr(callbacks[which], "exchange_code_for_tokens", exchange, raising=False)
    monkeypatch.setattr(mcp_oauth, "finish_sign_in", exchange)
    monkeypatch.setattr(mcp_oauth, "sign_out", lambda server, *, user_scope_id: signed_out.append(
        (server, user_scope_id)))
    monkeypatch.setattr(mcp_routes, "_load_tools_if_missing", lambda server: None)
    if ends:
        with pytest.raises(HTTPException) as refused:
            _call(callbacks[which])
        assert refused.value.status_code == 403 and refused.value.detail == oauth_session_binding.ACCOUNT_GONE
    else:
        _call(callbacks[which])
    if which == "tool server":
        assert signed_out == ([("s", SCOPE)] if ends else [])
        return
    assert len(stored[which]()) == (0 if ends else 1)
    listed = [a["account_id"] for a in Config.get(key)[who]["accounts"]]
    assert listed == ["other@example.com"] + ([] if ends else [here])


@pytest.mark.parametrize("which, key", [("github", "github_config_by_user"), ("cloud", "cloud_config_by_user")])
@pytest.mark.parametrize("name_stands", [True, False])
def test_the_entry_of_a_new_account_of_the_name_stays(callbacks, monkeypatch, tmp_path, which, key, name_stands):
    """These lists are kept by name. The name was given again during the exchange, and the new account
    connected the same account there: its entry stays as it was. MUTATION: always remove the entry -
    red; never remove it - red; leave what the callback wrote - red."""
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    module = callbacks[which]
    theirs = {"account_id": "a@example.com", "login": "theirs", "allow_write": False, "sync_enabled": False}
    Config.save({**Config.load(), "local_admin_username": "olga", key: {"alice": {"accounts": [theirs]}}})
    rows = [{"username": "alice", "user_scope_id": SCOPE, "active": True, "role": "user"}]
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: rows)

    def exchange(*_a, **_k):
        rows[0] = {**rows[0], "username": "Alice" if name_stands else "bob", "user_scope_id": SCOPE[:-1] + "2"}
        return {"account_id": "a@example.com", "allow_write": True}
    gone = []
    monkeypatch.setattr(module, "exchange_code_for_tokens", exchange)
    monkeypatch.setattr(module, f"delete_{which}_credentials", lambda *a, **k: gone.append(k["user_scope_id"]))
    with pytest.raises(HTTPException):
        _call(module)
    assert gone == [SCOPE]
    assert Config.get(key)["alice"]["accounts"] == ([theirs] if name_stands else [])


@pytest.mark.parametrize("found", [True, False])
@pytest.mark.parametrize("which, key", [("github", "github_config_by_user"), ("cloud", "cloud_config_by_user")])
def test_a_later_sign_in_of_the_new_account_stays(callbacks, monkeypatch, tmp_path, which, key, found):
    """The new account of the name signs in at the same place with the same answer after the late
    callback stored its entry and before it takes it back. MUTATION: go by the connection's id - red;
    leave the scope out of the entry - red."""
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    module, new = callbacks[which], SCOPE[:-1] + "2"
    Config.save({**Config.load(), "local_admin_username": "olga", key: {"alice": {"accounts": [
        {"account_id": "a@example.com", "enabled": False}] if found else []}}})
    rows = [{"username": "alice", "user_scope_id": SCOPE, "active": True, "role": "user"}]
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: rows)
    stored, real = [], module.undo_if_account_gone

    async def later(scope, forget):
        rows[0] = {**rows[0], "user_scope_id": new}
        config = Config.load()
        entry = config[key]["alice"]["accounts"][0]
        assert entry["user_scope_id"] == SCOPE
        entry["user_scope_id"] = new
        Config.save(config)
        stored.append(entry)
        await real(scope, forget)
    monkeypatch.setattr(module, "exchange_code_for_tokens",
                        lambda *_a, **_k: {"account_id": "a@example.com", "allow_write": True})
    monkeypatch.setattr(module, f"delete_{which}_credentials", lambda *a, **k: None)
    monkeypatch.setattr(module, "undo_if_account_gone", later)
    with pytest.raises(HTTPException):
        _call(module)
    assert Config.get(key)["alice"]["accounts"] == stored


def test_every_callback_route_asks():
    """A fifth provider's callback needs its case above. MUTATION: add such a route - red."""
    from pathlib import Path
    folder = Path(inspect.getfile(oauth_session_binding)).parent
    files = {p.stem for p in folder.glob("*.py")
             if '/oauth/callback")' in p.read_text(encoding="utf-8")}
    assert files == {"email_routes", "github_routes", "cloud_routes", "mcp_routes"}
