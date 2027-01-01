# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Whoever loads the settings, changes them and saves them holds `Config._locked()` all the while.

A writer that takes the lock only inside `Config.save` loses whatever another one stored between its
load and its save. The same holds one level up for the connection lists (GitHub, cloud, mail): two
changes to one account's list are only both kept when each reads the list under the lock. What takes
long (a network call, the key store) runs before or after, never inside.

Two halves. The guard reads every file under `vaf/`; the races run a real second writer right after
each read, so a list read before the lock is as red as one saved without it.

MUTATIONS: take the lock off any one writer, or move its read in front of it - the static test names it,
and its row below is red; save the list a sync or a connection test began with - the "meanwhile" tests
are red.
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
READERS = {"_get_github_config", "_get_cloud_config", "get_email_config", "_get_email_config"}


# -- every writer ---------------------------------------------------------------------------------

def _called(node, names=None) -> str:
    """"Config.save" for a call of the settings, whatever this file calls the class, and the bare name
    of a list's reader or saver, also when it is called through its module or imported under another name."""
    fn = node.func
    if isinstance(fn, ast.Attribute):
        owner = fn.value.id if isinstance(fn.value, ast.Name) else ""
        return fn.attr if fn.attr in SAVERS | READERS else f"{(names or {}).get(owner, owner)}.{fn.attr}"
    return (names or {}).get(fn.id, fn.id) if isinstance(fn, ast.Name) else ""


def _is_lock(node, names) -> bool:
    return isinstance(node, (ast.With, ast.AsyncWith)) and any(
        isinstance(i.context_expr, ast.Call) and _called(i.context_expr, names) == "Config._locked"
        for i in node.items)


def _runs_here(node):
    """What runs when `node` does: without the bodies of functions and lambdas that are only made there."""
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            yield from _runs_here(child)


def unlocked_saves(source: str):
    """(function, line) of every save of the settings or of a connection list that no
    `with Config._locked():` around it covers, or that saves under a lock in which nothing was read
    before: what it saves was read earlier, and another writer came between.

    What it cannot see: a list read in front of the lock while something else is read inside it; a
    whole block taken with `Config.get` and put back with `Config.set` or `Config.update`; a saver or
    the class under a name given by an assignment; a read or a save inside a helper that is not named
    above. A lambda handed to somebody else is left out on purpose: the undo of a sign-in asks the
    account store between its read and its save."""
    found = []
    tree = ast.parse(source)
    names = {a.asname: a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
             for a in n.names if a.asname}

    def read_before(lock, line) -> bool:
        return any(isinstance(n, ast.Call) and n.lineno <= line
                   and (_called(n, names) in READERS or _called(n, names) in ("Config.load", "Config.get"))
                   for n in _runs_here(lock))

    def walk(node, fn, lock):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn, lock = node.name, None
        elif isinstance(node, ast.Lambda):
            return
        elif _is_lock(node, names):
            lock = lock or node
        elif isinstance(node, ast.Call) and (_called(node, names) == "Config.save" or _called(node, names) in SAVERS):
            if lock is None or not read_before(lock, node.lineno):
                found.append((fn, node.lineno))
        for child in ast.iter_child_nodes(node):
            walk(child, fn, lock)

    walk(tree, "", None)
    return found


def test_every_save_of_the_settings_lies_inside_the_lock():
    found = {}
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "Config" in source or any(name in source for name in SAVERS):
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
            if _is_lock(node, {}) and any(isinstance(n, ast.Await) for n in ast.walk(node)):
                found.append((path.relative_to(ROOT).as_posix(), node.lineno))
    assert found == []


def test_the_check_sees_a_save_without_the_lock():
    bad = "def f():\n    c = Config.load()\n    Config.save(c)\n"
    good = "def f():\n    with Config._locked():\n        c = Config.load()\n        Config.save(c)\n"
    inner = "def f():\n    with Config._locked():\n        def g():\n            Config.save({})\n"
    assert unlocked_saves(bad) == [("f", 3)] and unlocked_saves(good) == []
    assert unlocked_saves(inner) == [("g", 4)]


@pytest.mark.parametrize("line, bad", [
    ("    c = Config.load()\n    with Config._locked():\n        Config.save(c)\n", True),
    ("    ec = get_email_config()\n    with Config._locked():\n        save_email_config(ec)\n", True),
    ("    with Config._locked():\n        mail.save_email_config(mail.get_email_config())\n", False),
    ("    mail.save_email_config(mail.get_email_config())\n", True),
    ("    from vaf.core.config import Config as C\n    c = C.load()\n    C.save(c)\n", True),
    ("    from vaf.core.config import Config as C\n    with C._locked():\n        C.save(C.load())\n", False),
    ("    from a import get_email_config as read, save_email_config as store\n    with Config._locked():\n"
     "        store(read())\n", False),
    ("    from a import get_email_config as read, save_email_config as store\n    store(read())\n", True),
    ("    ec = get_email_config()\n    with Config._locked():\n        later = lambda: get_email_config()\n"
     "        save_email_config(ec)\n", True),
    ("    ec = get_email_config()\n    with Config._locked():\n        def later():\n            get_email_config()\n"
     "        save_email_config(ec)\n", True)])
def test_the_check_sees_the_read_and_other_names(line, bad):
    """MUTATION: look at the save alone, or at the plain names alone; count a read that is only
    written down inside the lock - red."""
    assert bool(unlocked_saves("def f():\n" + line)) is bad


# -- at runtime -----------------------------------------------------------------------------------

@pytest.fixture
def settings(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(Config, "_filelock", None)
    return tmp_path


class _Others:
    """Another writer right after every read of the one under test, `work(1)`, `work(2)`... each. With
    the lock held since the read it has to wait; a read before the lock, or none at all, lets it
    finish, and what it stored is about to be overwritten."""

    def __init__(self, monkeypatch, work, owner=Config, read="load"):
        self.threads, self.mine, self.work = [], threading.get_ident(), work
        real = getattr(owner, read)
        # `Config.load` is asked as a class method, a list's reader as a function of its module.
        monkeypatch.setattr(owner, read, self._after(real) if owner is not Config
                            else staticmethod(self._after(real)))

    def _after(self, real):
        def read(*args, **kwargs):
            got = real(*args, **kwargs)
            if threading.get_ident() == self.mine and len(self.threads) < 4:
                other = threading.Thread(target=self.work, args=(len(self.threads) + 1,))
                self.threads.append(other)
                other.start()
                other.join(0.3)
            return got
        return read

    def done(self) -> int:
        self.mine = None                    # what the test itself reads from here on starts nobody
        for other in self.threads:
            other.join(15)
        assert self.threads, "the writer under test read nothing"
        return len(self.threads)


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
    others = _Others(monkeypatch, lambda n: Config.set(f"other_{n}", n))
    write(None)
    wrote = {f"other_{n}" for n in range(1, others.done() + 1)}
    after = Config.load()
    assert wrote <= set(after), "what another writer stored is gone"
    changed = {k for k in {**after, **before} if after.get(k) != before.get(k)} - wrote
    assert len(changed) == 1, changed


def _ids(config, key):
    return sorted(a["account_id"] for a in config[key]["alice"]["accounts"])


def test_two_github_accounts_connected_at_once_are_both_kept(monkeypatch, settings):
    from vaf.api import github_routes as routes
    monkeypatch.setattr(routes, "validate_pat_and_get_login", lambda token: token)
    monkeypatch.setattr(routes, "set_github_oauth_tokens", lambda *a, **k: None)

    def connect(name):
        asyncio.run(routes.connect_with_token(routes.ConnectTokenBody(token=name), USER))
    others = _Others(monkeypatch, lambda n: connect(f"other-{n}"), routes, "_get_github_config")
    connect("first")
    there = ["first", *(f"other-{n}" for n in range(1, others.done() + 1))]
    assert _ids(Config.load(), "github_config_by_user") == there


def _entry(account_id):
    return {"account_id": account_id, "email": account_id, "provider": "imap"}


def _list_writers():
    """(what, module and name of the reader, the writer under test, what another one does, who is there
    afterwards without the others). "a" stands in the list before."""
    from vaf.api import cloud_routes, email_routes, github_routes
    from vaf.core import email_accounts
    me = ("alice",)
    scope = {"user_scope_id": USER["user_scope_id"]}

    def github_add(n):
        with Config._locked():
            gc = github_routes._get_github_config("alice")
            github_routes._save_github_config({"accounts": [*gc["accounts"], _entry(f"other-{n}")]}, "alice")

    def cloud_add(n):
        with Config._locked():
            cc = cloud_routes._get_cloud_config("alice")
            cloud_routes._save_cloud_config({"accounts": [*cc["accounts"], _entry(f"other-{n}")]}, "alice")

    def mail_add(n):
        email_accounts.add_account(_entry(f"other-{n}"), *me, **scope)
    github, cloud, core, mail = ((github_routes, "_get_github_config"), (cloud_routes, "_get_cloud_config"),
                                 (email_accounts, "get_email_config"), (email_routes, "_get_email_config"))
    return {
        "github permissions": (github, lambda: asyncio.run(github_routes.update_permissions(
            "a", github_routes.PermissionUpdateBody(allow_write=True), USER)), github_add, ["a"]),
        "github disconnect": (github, lambda: asyncio.run(
            github_routes.disconnect_account(None, "a", USER)), github_add, []),
        "cloud label": (cloud, lambda: asyncio.run(cloud_routes.patch_account(
            None, "a", cloud_routes.AccountPatchBody(label="Work"), USER)), cloud_add, ["a"]),
        "cloud disconnect": (cloud, lambda: asyncio.run(
            cloud_routes.disconnect_account(None, "a", USER)), cloud_add, []),
        "mail sender rule": (core, lambda: email_accounts.upsert_sender_rule("x@example.com", "work", *me, **scope),
                             mail_add, ["a"]),
        "mail add": (core, lambda: email_accounts.add_account(_entry("b"), *me, **scope), mail_add, ["a", "b"]),
        "mail change": (core, lambda: email_accounts.patch_account("a", {"label": "Work"}, *me, **scope),
                        mail_add, ["a"]),
        "mail remove": (core, lambda: email_accounts.remove_account("a", *me, **scope), mail_add, []),
        "mail add in Settings": (mail, lambda: asyncio.run(email_routes.add_account(
            None, email_routes.AddImapAccountRequest(email="b@example.com", password="x"), USER)),
            mail_add, ["a", "b@example.com"]),
        "mail label in Settings": (mail, lambda: asyncio.run(email_routes.patch_account(
            None, "a", email_routes.PatchAccountBody(label="Work"), USER)), mail_add, ["a"]),
    }


@pytest.mark.parametrize("what", [
    "github permissions", "github disconnect", "cloud label", "cloud disconnect", "mail sender rule", "mail add",
    "mail change", "mail remove", "mail add in Settings", "mail label in Settings"])
def test_an_account_added_right_after_a_writer_read_the_list_is_kept(monkeypatch, settings, what):
    """MUTATION: the read of any of them in front of its lock - its row is red."""
    from vaf.api import cloud_routes, email_routes, github_routes
    from vaf.core import email_accounts
    for module, name, value in ((github_routes, "delete_github_credentials", None),
                                (cloud_routes, "delete_cloud_credentials", None),
                                (email_routes, "set_email_imap_password", None),
                                (email_routes, "_test_imap_login", (False, "no", None))):
        monkeypatch.setattr(module, name, lambda *a, value=value, **k: value)
    github_routes._save_github_config({"accounts": [_entry("a")]}, "alice")
    cloud_routes._save_cloud_config({"accounts": [_entry("a")]}, "alice")
    email_accounts.add_account(_entry("a"), "alice", user_scope_id=USER["user_scope_id"])
    (module, name), write, add, stays = _list_writers()[what]
    others = _Others(monkeypatch, add, module, name)
    write()
    there = sorted([*stays, *(f"other-{n}" for n in range(1, others.done() + 1))])
    if what.startswith("mail"):
        ec = Config.load()["email_config_by_scope"][USER["user_scope_id"]]
        assert sorted(a["account_id"] for a in ec["accounts"]) == there
        assert what != "mail sender rule" or ec["sender_category_rules"] == [
            {"pattern": "x@example.com", "category": "work"}]
    else:
        assert _ids(Config.load(), what.split()[0] + "_config_by_user") == there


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


def test_new_server_data_is_not_verified_before_it_was_tested(monkeypatch, mail):
    """Whoever reads the list during the test, or after one that was cut off, must not see the time of
    the old server. MUTATION: clear it with the answer of the test only - red."""
    monkeypatch.setattr(mail, "_test_imap_login", lambda *a: (True, None, None))
    _add(mail)
    seen = []
    monkeypatch.setattr(mail, "_test_imap_login",
                        lambda *a: seen.append(_entries()[0]) or (True, None, None))
    assert _add(mail, host="imap2.example.com")["last_verified_at"]
    assert [(e["imap_host"], e["last_verified_at"]) for e in seen] == [("imap2.example.com", None)]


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
