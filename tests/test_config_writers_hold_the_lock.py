# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Whoever loads the settings, changes them and saves them holds `Config._locked()` all the while.

A writer that takes the lock only inside `Config.save` loses whatever another one stored between its
load and its save. The same holds one level up for the connection lists (GitHub, cloud, mail): two
changes to one account's list are only both kept when each reads the list under the lock. What takes
long (a network call, the key store) runs before or after, never inside.

MUTATIONS: take the lock off any one writer - the static test names it, and its row below is red; save
the list a sync or a connection test began with - the "meanwhile" tests are red.
"""
import ast
import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core.config import Config

ROOT = Path(__file__).resolve().parents[1]
USER = {"username": "alice", "user_scope_id": "ab12cd34-0000-4000-8000-000000000001", "role": "user",
        "user_id": "1"}
SAVERS = {"_save_github_config", "_save_cloud_config", "save_email_config", "_save_email_config"}


# -- every writer ---------------------------------------------------------------------------------

def _called(node) -> str:
    fn = node.func
    if isinstance(fn, ast.Attribute):
        owner = fn.value.id if isinstance(fn.value, ast.Name) else ""
        return f"{owner}.{fn.attr}"
    return fn.id if isinstance(fn, ast.Name) else ""


def unlocked_saves(source: str):
    """(function, line) of every save of the settings or of a connection list that no
    `with Config._locked():` around it covers. A lambda handed to somebody else is not looked at:
    the undo of a sign-in asks the account store between its read and its save."""
    found = []

    def walk(node, fn, locked):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn, locked = node.name, False
        elif isinstance(node, ast.Lambda):
            return
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            locked = locked or any(isinstance(i.context_expr, ast.Call)
                                   and _called(i.context_expr) == "Config._locked" for i in node.items)
        elif isinstance(node, ast.Call) and not locked:
            if _called(node) == "Config.save" or _called(node) in SAVERS:
                found.append((fn, node.lineno))
        for child in ast.iter_child_nodes(node):
            walk(child, fn, locked)

    walk(ast.parse(source), "", False)
    return found


def test_every_save_of_the_settings_lies_inside_the_lock():
    found = {}
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "Config.save(" in source or any(name in source for name in SAVERS):
            hits = unlocked_saves(source)
            if hits:
                found[path.relative_to(ROOT).as_posix()] = hits
    assert found == {}, f"loads and saves without Config._locked(): {found}"


def test_nobody_waits_for_something_else_while_holding_the_lock():
    """Every other writer waits as long, and a second task of the same thread is let in."""
    found = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "Config._locked()" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.With) and any(
                    isinstance(i.context_expr, ast.Call) and _called(i.context_expr) == "Config._locked"
                    for i in node.items) and any(isinstance(n, ast.Await) for n in ast.walk(node))):
                found.append((path.relative_to(ROOT).as_posix(), node.lineno))
    assert found == []


def test_the_check_sees_a_save_without_the_lock():
    bad = "def f():\n    c = Config.load()\n    Config.save(c)\n"
    good = "def f():\n    with Config._locked():\n        c = Config.load()\n        Config.save(c)\n"
    inner = "def f():\n    with Config._locked():\n        def g():\n            Config.save({})\n"
    assert unlocked_saves(bad) == [("f", 3)] and unlocked_saves(good) == []
    assert unlocked_saves(inner) == [("g", 4)]


# -- at runtime -----------------------------------------------------------------------------------

@pytest.fixture
def settings(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(Config, "_filelock", None)
    return tmp_path


def _in_between(monkeypatch, work):
    """Let another thread do `work` at the moment the writer under test saves. With the lock held
    since the load it has to wait; without it, it is done by now and about to be overwritten."""
    other = threading.Thread(target=work)
    real = Config.save.__func__

    def save(cls, config):
        if threading.current_thread() is not other and other.ident is None:
            other.start()
            other.join(0.5)
        return real(cls, config)
    monkeypatch.setattr(Config, "save", classmethod(save))
    return other


def _first_settings():
    Config.set("github_oauth_client_secret", "x")
    Config.set("api_key_openai", "b64:x")


def _github(_):
    from vaf.api import github_routes
    github_routes._save_github_config({"accounts": [{"account_id": "octo"}]}, "alice")


def _cloud(_):
    from vaf.api import cloud_routes
    cloud_routes._save_cloud_config({"accounts": [{"account_id": "c1"}]}, "alice")


def _secret(_):
    from vaf.api import config_routes
    asyncio.run(config_routes.delete_config_secret("github_oauth_client_secret", {}))


def _estate(_):
    from vaf.core import api_keys
    api_keys.clear_estate_entry("openai")


def _mail(_):
    from vaf.core import email_accounts
    email_accounts.save_email_config({"accounts": [{"account_id": "a@example.com"}]}, "alice",
                                     user_scope_id=USER["user_scope_id"])


@pytest.mark.parametrize("write", [_github, _cloud, _secret, _estate, _mail],
                         ids=lambda f: f.__name__)
def test_a_settings_save_in_between_is_not_lost(monkeypatch, settings, write):
    _first_settings()
    before = Config.load()
    other = _in_between(monkeypatch, lambda: Config.set("default_language", "fr"))
    write(None)
    assert other.ident is not None, "the writer never saved"
    other.join(15)
    after = Config.load()
    assert after["default_language"] == "fr"
    changed = {k for k in after if after[k] != before.get(k)} - {"default_language"}
    assert len(changed) == 1, changed


def _ids(config, key):
    return sorted(a["account_id"] for a in config[key]["alice"]["accounts"])


def test_two_github_accounts_connected_at_once_are_both_kept(monkeypatch, settings):
    from vaf.api import github_routes as routes
    monkeypatch.setattr(routes, "validate_pat_and_get_login", lambda token: token)
    monkeypatch.setattr(routes, "set_github_oauth_tokens", lambda *a, **k: None)

    def connect(name):
        asyncio.run(routes.connect_with_token(routes.ConnectTokenBody(token=name), USER))
    other = _in_between(monkeypatch, lambda: connect("second"))
    connect("first")
    other.join(15)
    assert _ids(Config.load(), "github_config_by_user") == ["first", "second"]


def test_disconnecting_one_github_account_keeps_the_one_connected_meanwhile(monkeypatch, settings):
    """The key store is asked between the two, outside the lock."""
    from vaf.api import github_routes as routes
    routes._save_github_config({"accounts": [{"account_id": "old"}]}, "alice")

    def forget(*a, **k):
        assert not getattr(Config._held, "depth", 0), "the key store is asked inside the lock"
        routes._save_github_config({"accounts": [{"account_id": "old"}, {"account_id": "new"}]}, "alice")
    monkeypatch.setattr(routes, "delete_github_credentials", forget)
    asyncio.run(routes.disconnect_account(None, "old", USER))
    assert _ids(Config.load(), "github_config_by_user") == ["new"]


@pytest.fixture
def cloud(monkeypatch, settings):
    from vaf.api import cloud_routes as routes
    routes._save_cloud_config({"accounts": [{"account_id": "c1", "provider": "google_drive"}]}, "alice")
    monkeypatch.setattr(routes, "delete_cloud_credentials", lambda *a, **k: None)
    monkeypatch.setattr(routes, "get_cloud_credentials", lambda *a, **k: {"type": "oauth"})
    monkeypatch.setattr(routes, "create_cloud_provider",
                        lambda *a, **k: SimpleNamespace(authenticate=lambda: True))
    monkeypatch.setattr(routes, "SyncManifest", lambda **k: None)
    monkeypatch.setattr(routes, "_local_sync_dir", lambda *a: settings)
    return routes


def _sync(cloud, monkeypatch, meanwhile):
    result = SimpleNamespace(errors=0, uploaded=0, downloaded=0, deleted_local=0, deleted_remote=0,
                             conflicts=0, skipped=0)

    def full_sync():
        meanwhile()
        return result
    monkeypatch.setattr(cloud, "SyncEngine", lambda **k: SimpleNamespace(full_sync=full_sync))
    return asyncio.run(cloud.trigger_sync(None, "c1", USER))


def test_a_cloud_account_disconnected_while_it_syncs_stays_away(monkeypatch, cloud):
    out = _sync(cloud, monkeypatch, lambda: asyncio.run(cloud.disconnect_account(None, "c1", USER)))
    assert out["ok"] and _ids(Config.load(), "cloud_config_by_user") == []


def test_a_sync_writes_its_time_and_nothing_else(monkeypatch, cloud):
    _sync(cloud, monkeypatch, lambda: asyncio.run(
        cloud.patch_account(None, "c1", cloud.AccountPatchBody(label="Work"), USER)))
    (entry,) = Config.load()["cloud_config_by_user"]["alice"]["accounts"]
    assert entry["label"] == "Work" and entry["last_synced_at"]


def test_the_background_sync_keeps_a_label_given_meanwhile(monkeypatch, cloud):
    from vaf.cloud import sync_worker
    other = threading.Thread(target=lambda: asyncio.run(
        cloud.patch_account(None, "c1", cloud.AccountPatchBody(label="Work"), USER)))
    real = Config.set.__func__

    def set_(cls, key, value):
        if other.ident is None:
            other.start()
            other.join(0.5)
        return real(cls, key, value)
    monkeypatch.setattr(Config, "set", classmethod(set_))
    sync_worker._update_last_synced("alice", "c1")
    other.join(15)
    (entry,) = Config.load()["cloud_config_by_user"]["alice"]["accounts"]
    assert entry["label"] == "Work" and entry["last_synced_at"]


@pytest.fixture
def mail(monkeypatch, settings):
    from vaf.api import email_routes as routes
    monkeypatch.setattr(routes, "set_email_imap_password", lambda *a, **k: None)
    monkeypatch.setattr(routes, "get_email_credentials", lambda *a, **k: {"password": "x"})
    return routes


def _add(mail, address="a@example.com", host="imap.example.com"):
    return asyncio.run(mail.add_account(None, mail.AddImapAccountRequest(
        email=address, password="x", imap_host=host, smtp_host="smtp.example.com"), USER))


def _entries():
    return Config.load()["email_config_by_scope"][USER["user_scope_id"]]["accounts"]


def test_adding_a_mail_account_again_updates_it_and_keeps_its_label(monkeypatch, mail):
    monkeypatch.setattr(mail, "_test_imap_login", lambda *a: (True, None, None))
    assert _add(mail)["last_verified_at"]
    asyncio.run(mail.patch_account(None, "a@example.com", mail.PatchAccountBody(label="Work"), USER))
    monkeypatch.setattr(mail, "_test_imap_login", lambda *a: (False, "no", None))
    assert _add(mail, host="imap2.example.com")["last_verified_at"] is None
    (entry,) = _entries()
    assert (entry["label"], entry["imap_host"], entry["last_verified_at"]) == ("Work", "imap2.example.com", None)


@pytest.mark.parametrize("door", ["add", "verify"])
def test_what_changed_during_a_connection_test_stays(monkeypatch, mail, door):
    from vaf.core import email_accounts
    monkeypatch.setattr(mail, "_test_imap_login", lambda *a: (True, None, None))
    _add(mail, "b@example.com")

    def test_login(*_a):
        email_accounts.remove_account("b@example.com", "alice", user_scope_id=USER["user_scope_id"])
        return True, None, None
    monkeypatch.setattr(mail, "_test_imap_login", test_login)
    if door == "add":
        _add(mail)
        (entry,) = _entries()
        assert entry["account_id"] == "a@example.com" and entry["last_verified_at"]
    else:
        assert asyncio.run(mail.verify_account(None, "b@example.com", USER))["ok"]
        assert _entries() == []


def test_the_terminals_settings_store_the_one_key_they_change():
    """The agent's copy of the settings is as old as the agent. Saving all of it took back every
    change made elsewhere since."""
    source = (ROOT / "vaf" / "cli" / "cmd" / "settings.py").read_text(encoding="utf-8")
    assert "Config.save(" not in source and 'Config.set("persist_server", new_state)' in source
