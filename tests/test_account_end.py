# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The end of an account (vaf/core/account_end.py).

An account name can be given again. What VAF stored under the name was found by the next account
of that name: the user's identity and the assistant's instructions, the front office briefing,
the older contact and message stores, connections and their tokens, chat addresses, and the
messenger chats, whose ids are built from the name.

THE RULE: a deletion ends the access and sets the rest aside; a folder a standing account opens
is never moved; nothing of the kept data is lost; a crash at any point leaves an account that
either stands with everything or cannot sign in, and the next start finishes it.

A scratch home (every root redirected), a dictionary for the keyring, the real admin routes over
an in-memory store (tests/auth_harness.py). No Docker, no network, no real store.
"""
import asyncio
import errno
import hashlib
import json
import os
import random
import re
import sys
import types
import unicodedata
from pathlib import Path

import pytest
import timing
from sqlalchemy import select
from sqlalchemy.orm import Session

from auth_harness import AsyncSessionShim, Harness
from vaf.auth import user_admin
from vaf.auth.models import LocalUser
from vaf.auth.user_admin import UserAdminError
from vaf.auth.user_workspace import UserWorkspace
from vaf.core import (account_end, credential_store, data_files, data_stores, front_office_profile,
                      messaging_connections, revocation, tool_dispatch, trust, user_secrets)
from vaf.core.account_names import SHARED_MARK, AccountNameRefused, reduced_name
from vaf.core.config import Config
from vaf.core.path_jail import portable_name_key
from vaf.core.platform import Platform
from vaf.core.verified_download import remove_tree_or_link
from vaf.github.credential_github import _keyring_available as github_probe

PASSWORD = "correct-horse-battery-9"
GOOGLE = "alice@example.com"
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="a link needs a privilege on Windows")


class Refused(Exception):
    """The route's refusal: its status and what the page reads."""

    def __init__(self, response):
        self.status, self.body = response.status_code, json.loads(response.body)
        super().__init__(self.body["detail"])


class Crash(BaseException):
    """The process is gone: no `except Exception` on the way sees it."""


class World:
    def __init__(self, h, home, keyring):
        self.h, self.home, self.keyring = h, home, keyring
        self.app, self.data, self.vaf = Config.APP_DIR, Platform.data_dir(), Platform.vaf_dir()
        self.app_users, self.data_users = self.app / "users", self.data / "users"

    def add(self, name, role="user"):
        self.h.add_user(name, PASSWORD, role=role, no_second_factor=True)
        return self.scope(name)

    def row(self, name):
        with Session(self.h.engine, expire_on_commit=False) as s:
            return next((u for u in s.execute(select(LocalUser)).scalars().all()
                         if u.username == name), None)

    def scope(self, name):
        return str(self.row(name).user_scope_id)

    def delete(self, name):
        from vaf.api import user_routes
        dana = self.row("dana")
        caller = {"user_id": str(dana.id), "username": "dana", "role": "admin",
                  "user_scope_id": str(dana.user_scope_id)}
        answer = asyncio.run(user_routes.delete_user(str(self.row(name).id), admin=caller))
        if not isinstance(answer, dict):
            raise Refused(answer)
        return answer

    def drop_row(self, name):
        """The account goes without VAF's deletion, as an account deleted before it did."""
        with Session(self.h.engine) as s:
            s.delete(s.execute(select(LocalUser).where(LocalUser.username == name)).scalar_one())
            s.commit()

    def create(self, name):
        async def go(db):
            return await user_admin.create_local_user(db, username=name, password=PASSWORD)
        self.h.run_db(go)
        return self.scope(name)


def _directory(engine):
    with Session(engine) as s:
        return [{"username": u.username, "user_scope_id": str(u.user_scope_id),
                 "active": u.is_active, "role": u.role}
                for u in s.execute(select(LocalUser)).scalars().all()]


@pytest.fixture
def world(monkeypatch, tmp_path):
    home = tmp_path / "home"
    for name, folder in (("vaf_dir", ".vaf"), ("data_dir", "data"), ("config_dir", "config"),
                         ("documents_dir", "Documents")):
        monkeypatch.setattr(Platform, name, staticmethod(lambda f=folder: home / f))
    (home / ".vaf").mkdir(parents=True)
    (home / "data").mkdir()
    monkeypatch.setattr(Config, "APP_DIR", home / ".vaf")
    monkeypatch.setattr(Config, "CONFIG_FILE", home / ".vaf" / "config.json")
    from vaf.core.migrations import CONFIG_FORMAT_VERSION
    Config.save({**Config.load(), "config_format_version": CONFIG_FORMAT_VERSION,
                 "local_admin_username": "olga",
                 "local_admin_scope_id": "ab12cd34-0000-4000-8000-0000000000aa"})
    for where, name in ((credential_store, "_store_singleton"),
                        (messaging_connections, "_ENDPOINTS_FILE")):
        monkeypatch.setattr(where, name, None)
    from vaf.cloud import credential_cloud
    from vaf.github import credential_github
    monkeypatch.setattr(credential_cloud, "_store_singleton", None)
    monkeypatch.setattr(user_secrets, "_store_singleton", None, raising=False)

    # In place of the whole package: it does not load on a Python without tarfile's filters.
    ring = {}
    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(
        get_keyring=lambda: None,
        get_password=lambda s, k: ring.get((s, k)),
        set_password=lambda s, k, v: ring.__setitem__((s, k), v),
        delete_password=lambda s, k: ring.pop((s, k))))
    for module in (credential_store, credential_cloud):
        monkeypatch.setattr(module, "keyring_available", lambda: True)
    monkeypatch.setattr(credential_github, "_keyring_available", lambda: True)

    from vaf.core import processes, task_queue
    monkeypatch.setattr(task_queue.TaskQueue, "sessions_for_scope", lambda self, key: set())
    monkeypatch.setattr(processes, "list_for_scope", lambda key: [])
    monkeypatch.setattr("vaf.core.agent_events.announce_change", lambda *_a, **_k: None)
    monkeypatch.setattr(revocation, "_revoked", set())
    from vaf.core import session
    monkeypatch.setattr(session, "default_sessions_dir", lambda: home / ".vaf" / "sessions")

    async def cheap(p):
        return f"hash:{p}"
    monkeypatch.setattr(user_admin, "hash_password_async", cheap)
    h = Harness(monkeypatch)
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: _directory(h.engine))
    w = World(h, home, ring)
    for path in (w.app, w.data, w.vaf, Platform.config_dir()):
        assert str(path).startswith(str(tmp_path)), "a root outside the scratch folder"
    w.add("dana", role="admin")
    w.add("bob")
    return w


def _edit_config(fn):
    config = Config.load()
    fn(config)
    Config.save(config)


def _save_chat(sid, scope, name, text):
    from vaf.core.main_persistence import SESSIONS_DIR, MainPersistenceManager, store_dir
    from vaf.core.session import SessionManager, default_sessions_dir
    folder = default_sessions_dir()
    manager = SessionManager(str(folder))
    data_files.write_json_atomic(folder / f"{sid}.json", {
        "id": sid, "name": "a chat", "created_at": "2026-12-01T10:00:00",
        "updated_at": "2026-12-01T10:00:00", "messages": [{"role": "user", "content": text}],
        "metadata": {"user_scope_id": scope, "username": name}})
    memory = store_dir() / SESSIONS_DIR / MainPersistenceManager._safe_session_dir(sid)
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "notes.md").write_text(text, encoding="utf-8")
    return manager


def _fill(w, name, scope, phone="4917000001"):
    """Everything an account has, written the way VAF writes it."""
    ws = UserWorkspace(name)
    ws.ensure_exists()
    ws.save_user_identity({"name": f"Real {name}", "preferred_language": "de"})
    ws.save_soul(f"soul of {name}")
    front_office_profile.save_front_office_profile(name, briefing=f"briefing of {name}")
    legacy = w.data_users / name.lower()
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / "contacts.json").write_text(json.dumps({"contacts": [{
        "id": "c1", "name": f"friend of {name}", "whatsapp_phone": "+49170555"}]}), encoding="utf-8")
    from vaf.github.activity import log_github_activity
    log_github_activity(name, "push", f"work of {name}")

    from vaf.cloud.credential_cloud import set_cloud_oauth_tokens
    from vaf.github.credential_github import _load_fallback_data, _save_fallback_data
    set_cloud_oauth_tokens(GOOGLE, "google_drive", f"legacy-{name}", "r", username=name)
    set_cloud_oauth_tokens("scoped@example.com", "google_drive", f"scoped-{name}", "r",
                           username=name, user_scope_id=scope)
    credential_store.set_email_imap_password("mail@example.com", f"pw-{name}", name)
    credential_store.set_email_imap_password("mail@example.com", f"pw-{name}", name, user_scope_id=scope)
    _save_fallback_data({**_load_fallback_data(), f"github:{scope}:{name}-gh": "t",
                         f"github:user:{name.lower()}:{name}-gh": "t"})
    w.keyring[("vaf-github", f"github:{scope}:{name}-gh")] = "t"
    user_secrets.set_secret("DEPLOY_KEY", f"secret-{name}", user_scope_id=scope)
    user_secrets.set_account_value("ssh", "key", "phrase", user_scope_id=scope)

    def lists(c):
        for key, row in (
                ("cloud_config_by_user", {"account_id": GOOGLE, "provider": "google_drive"}),
                ("github_config_by_user", {"account_id": f"{name}-gh", "login": f"{name}-gh"}),
                ("email_config_by_user", {"account_id": "mail@example.com", "email": "mail@example.com"})):
            c[key] = {**(c.get(key) or {}), name: {"accounts": [row]}}
        c["email_config_by_scope"] = {**(c.get("email_config_by_scope") or {}),
                                      scope: {"accounts": [{"account_id": "mail@example.com"}]}}
        c["connection_enabled_by_scope"] = {**(c.get("connection_enabled_by_scope") or {}),
                                            scope: {"telegram": True}}
        wa = dict(c.get("whatsapp_config") or {})
        for key in ("lid_to_e164_by_scope", "lid_learned_by_scope", "owner_control_by_scope"):
            wa[key] = {**(wa.get(key) or {}), scope: {"1": "2"}}
        entry = {"user_scope_id": scope, "vaf_username": name}
        wa["whitelist"] = (wa.get("whitelist") or []) + [
            {"phone_number": f"+{phone}", **entry}, {"phone_number": f"+{phone}9", "vaf_username": name}]
        wa["chat_activity"] = (wa.get("chat_activity") or []) + [{"chat_id": "1", "user_scope_id": scope}]
        c["whatsapp_config"] = wa
        tc = dict(c.get("telegram_config") or {})
        tc["whitelist"] = (tc.get("whitelist") or []) + [{"telegram_user_id": phone, **entry}]
        tc["relay_whitelist"] = (tc.get("relay_whitelist") or []) + [{"telegram_user_id": f"{phone}8", **entry}]
        tc["chat_activity"] = (tc.get("chat_activity") or []) + [{"chat_id": phone, "user_scope_id": scope}]
        c["telegram_config"] = tc
    _edit_config(lists)
    ends = messaging_connections._load_endpoints()
    ends["by_scope"][scope] = phone
    ends["by_username"][name] = phone
    ends["whatsapp_by_scope"][scope] = f"{phone}@s.whatsapp.net"
    ends["whatsapp_by_username"][name] = f"{phone}@s.whatsapp.net"
    messaging_connections._save_endpoints(ends)

    trust.set_tool_policy("host_bash", "allow", scope)
    for folder in (w.vaf / "ssh" / scope, w.vaf / "ftp" / scope, w.vaf / "browser_sessions" / scope):
        folder.mkdir(parents=True)
        (folder / "f.json").write_text("{}", encoding="utf-8")
    # What lies under the scope is kept.
    for rel in ("scopes/{}/contacts.json", "workspaces/{}/note.md", "spend/{}.json"):
        path = w.data / rel.format(scope)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{rel} of {name}", encoding="utf-8")
    (w.vaf / "reminders").mkdir(exist_ok=True)
    (w.vaf / "reminders" / f"{scope}.json").write_text("[]", encoding="utf-8")
    project = Platform.documents_dir() / "VAF_Projects" / scope[:8]
    project.mkdir(parents=True, exist_ok=True)
    (project / "work.txt").write_text(f"work of {name}", encoding="utf-8")
    for sid in (f"whatsapp_{name}_{phone}", f"telegram_{phone}",
                f"email_{re.sub('[^a-z0-9]+', '_', name.lower())}_x_example_com", f"cedar-{name}"):
        _save_chat(sid, scope, name, f"secret of {name} in {sid}")


def _hashes(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()
            and not p.name.endswith(".json.lock")}      # beside VAF's own records: no data, rewritten by who takes it


# ── what a new account of the name could read ─────────────────────────────────

def _cloud_token(w, name, scope):
    from vaf.cloud.credential_cloud import get_cloud_credentials
    creds = get_cloud_credentials(GOOGLE, "google_drive", username=name, user_scope_id=scope)
    return (creds or {}).get("access_token")


def _continues(w, sid, scope):
    from vaf.core.session import SessionManager, default_sessions_dir
    session = SessionManager(str(default_sessions_dir())).load_or_new(sid, user_scope_id=scope)
    return [m.content for m in session.messages] or None


def _memory(w, name, scope):
    from vaf.core.main_persistence import SESSIONS_DIR, MainPersistenceManager, store_dir
    path = store_dir() / SESSIONS_DIR / MainPersistenceManager._safe_session_dir(
        f"whatsapp_{name}_4917000001") / "notes.md"
    return path.read_text(encoding="utf-8") if path.exists() else None


def _contacts(w, name, scope):
    from vaf.core.contacts_store import list_contacts
    return list_contacts(name, scope) or None


READS = {
    "identity": lambda w, n, s: (UserWorkspace(n).get_user_identity().get("preferred_language")),
    "instructions": lambda w, n, s: f"soul of {n}" in UserWorkspace(n).get_soul() or None,
    "front office": lambda w, n, s: front_office_profile.front_office_briefing(n) or None,
    "contacts": _contacts,
    "cloud list": lambda w, n, s: (Config.get("cloud_config_by_user") or {}).get(n),
    "github list": lambda w, n, s: (Config.get("github_config_by_user") or {}).get(n),
    "mail list": lambda w, n, s: (Config.get("email_config_by_user") or {}).get(n),
    "cloud token": _cloud_token,
    "mail password": lambda w, n, s: credential_store.get_email_credentials(
        "mail@example.com", "imap", username=n),
    "github activity": lambda w, n, s: (w.data_users / n / "github_activity.json").exists() or None,
    "telegram address": lambda w, n, s: messaging_connections._load_endpoints()["by_username"].get(n),
    "whatsapp number": lambda w, n, s: [e for e in messaging_connections.whatsapp_owner_entries()
                                        if e.get("vaf_username") == n] or None,
    "whatsapp chat": lambda w, n, s: _continues(w, f"whatsapp_{n}_4917000001", s),
    "telegram chat": lambda w, n, s: _continues(w, "telegram_4917000001", s),
    "mail chat": lambda w, n, s: _continues(w, f"email_{n}_x_example_com", s),
    "chat memory": _memory,
}


@pytest.mark.parametrize("ended", ["deleted", "gone without a record"])
@pytest.mark.parametrize("kind", READS)
def test_a_new_account_of_the_name_reads_nothing(world, kind, ended):
    """Each kind was read by the next account of the name. An account that ended without a
    record is covered when the name is given again. MUTATION, deleted: no `_set_folders_aside`,
    no `_forget_config`, no `forget_identity`, no `forget_endpoints`, no `_set_chats_aside` in
    `_free_name` - each turns its kinds red; without a record: no `free_the_name` in
    `create_local_user` - red."""
    old = world.add("alice")
    _fill(world, "alice", old)
    assert READS[kind](world, "alice", old) is not None, "the case proves nothing"
    if ended == "deleted":
        world.delete("alice")
    else:
        # The cloud read above moves a legacy token to the scope; put it back.
        from vaf.cloud.credential_cloud import set_cloud_oauth_tokens
        set_cloud_oauth_tokens(GOOGLE, "google_drive", "legacy", "r", username="alice")
        world.drop_row("alice")
    new = world.create("alice")
    assert new != old
    assert READS[kind](world, "alice", new) is None


def test_a_folder_from_before_this_version_is_set_aside(world):
    """And listed, so an administrator can find it. MUTATION: no record for it - red."""
    _fill(world, "alice", world.add("alice"))
    world.drop_row("alice")
    world.create("alice")
    (entry,) = account_end.ended_accounts()
    assert entry["name"] == "alice" and entry["state"] == "kept" and entry["user_scope_id"] == ""
    kept = [world.app_users / f.split("/")[-1] if f.startswith("app/") else world.data_users / f.split("/")[-1]
            for f in entry["folders"]]
    assert len(kept) == 2 and all(re.search(r"^alice\.previous-\d{8}T\d{6}Z$", p.name) for p in kept)
    assert "soul of alice" in (next(p for p in kept if p.parent == world.app_users) / "soul.md").read_text("utf-8")


def test_an_unused_name_needs_no_record(world):
    world.create("erin")
    assert account_end.ended_accounts() == []


# ── folders of standing accounts ──────────────────────────────────────────────

def _put(root, name, text, file="soul.md"):
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / file).write_text(text, encoding="utf-8")


def test_a_twins_folder_stays(world):
    """Two accounts from before names were compared folded. The ended one's own folder is set
    aside where the disk tells the two names apart, and stays where it does not.
    MUTATION: no owner check - red."""
    world.add("Alice")
    _put(world.app_users, "Alice", "hers")
    world.add("alice")
    if not (world.app_users / "alice").exists():
        _put(world.app_users, "alice", "his")
    answer = world.delete("alice")
    assert (world.app_users / "Alice" / "soul.md").read_text("utf-8") == "hers"
    if (world.app_users / "alice").exists():        # one folder for both names
        assert any("another account uses this folder" == row["why"] for row in answer["left"])
        return
    (aside,) = [p for p in world.app_users.iterdir() if p.name.startswith("alice.ended-")]
    assert (aside / "soul.md").read_text("utf-8") == "his" and answer["left"] == []


def _old_briefing(world, folder, text):
    """A profile from before each name had its own: under the name without its signs."""
    (world.app_users / folder).mkdir(parents=True, exist_ok=True)
    (world.app_users / folder / "front_office.json").write_text(json.dumps({"briefing": text}), "utf-8")


def test_the_folder_of_a_reduced_name_stays(world):
    """"al.ice" has an old front office profile and old contacts in the folder "alice".
    MUTATION: ask neither `owner_of` nor `shares` - red."""
    world.add("alice")
    _put(world.app_users, "alice", "hers")
    world.add("al.ice")
    _old_briefing(world, "alice", "whose?")
    before = _hashes(world.app_users / "alice")
    assert "front_office.json" in before
    answer = world.delete("al.ice")
    assert _hashes(world.app_users / "alice") == before
    assert any(row["what"].startswith("front_office.json") for row in answer["left"])


def test_a_folder_that_is_only_a_reduced_form_is_not_taken_apart(world):
    """"al.ice" ends, "a.lice" stands, and both look one file up in "alice", which is neither's own
    folder. Nothing in it changes; it is marked, so that it becomes nobody's. MUTATION: treat the
    reduced form as the ended account's own folder - red."""
    world.add("al.ice")
    world.add("a.lice")
    _old_briefing(world, "alice", "whose?")
    _put(world.app_users, "alice", "somebody's")
    before = _hashes(world.app_users)
    world.delete("al.ice")
    after = _hashes(world.app_users)
    assert after.pop(f"alice/{SHARED_MARK}") and after == before


def test_the_file_goes_with_the_account_whose_name_is_the_folders(world):
    """The other way round: "alice" goes and "al.ice" stands. The file lies in her folder, so it
    goes with it. MUTATION: leave it behind in `_set_folders_aside` - red."""
    world.add("alice")
    _put(world.app_users, "alice", "hers")
    world.add("al.ice")
    _old_briefing(world, "alice", "whose?")
    world.delete("alice")
    assert not front_office_profile.front_office_briefing("al.ice")
    assert not (world.app_users / "alice").exists()
    (kept,) = world.app_users.glob("alice.ended-*")
    assert (kept / "soul.md").read_text("utf-8") == "hers"
    assert sorted(os.listdir(kept)) == ["front_office.json", "soul.md"]
    with pytest.raises(UserAdminError) as refused:
        world.create("alice")
    assert refused.value.code == "username_taken" and refused.value.http_status == 409


@pytest.mark.parametrize("stands", [True, False])
@pytest.mark.parametrize("theirs, new", [("alice", "al.ice"), ("al.ice", "alice"), ("al ice", "A.lice")])
def test_a_name_that_would_share_files_is_refused(world, theirs, new, stands):
    """Next to an account that stands and to one whose data is kept, the briefing and the contacts
    of the one would be the other's. Nothing is moved. MUTATION: compare with the standing
    accounts only, or with the recorded ones only - red."""
    world.add(theirs)
    front_office_profile.save_front_office_profile(theirs, briefing="theirs")
    if not stands:
        world.delete(theirs)
    before = _hashes(world.home)
    with pytest.raises(UserAdminError) as refused:
        world.create(new)
    assert refused.value.code == "username_taken" and refused.value.http_status == 409
    assert "dots, spaces" in refused.value.message
    after = _hashes(world.home)
    assert {k for k in before if after.get(k) != before[k]} == set()
    if not stands:
        world.create(theirs)
        assert not front_office_profile.front_office_briefing(theirs)


@pytest.mark.parametrize("name", ["ol.ga", "ad.min"])
def test_a_name_that_would_share_the_machine_owners_files_is_refused(world, name):
    """MUTATION: leave out the owner, or "admin" - red."""
    with pytest.raises(UserAdminError) as refused:
        world.create(name)
    assert refused.value.code == "username_taken"


def test_a_name_that_stands_without_a_scope_is_protected(world):
    """An entry of the standing accounts can have a name alone. MUTATION: count the empty scope as
    a live one - red; compare only names with a scope - red."""
    _put(world.app_users, "carl", "his")
    _save_chat("whatsapp_alice_1", "", "alice", "hers")
    accounts = [("carl", "")]
    for name in ("carl", "ca.rl"):
        with pytest.raises(AccountNameRefused) as refused:
            account_end.free_the_name(name, accounts)
        said = user_admin._name_refusal(refused.value)
        assert (said.code, "machine's owner" in said.message, "too close" in said.message) == (
            ("username_reserved", True, False) if name == "carl" else ("username_taken", False, True))
    alice = world.add("alice")
    end = account_end.begin_account_end(alice, "alice")
    world.drop_row("alice")
    assert end.finish(accounts)["left"] == []
    assert (world.app_users / "carl" / "soul.md").read_text("utf-8") == "his"
    from vaf.core.session import default_sessions_dir
    assert not list(default_sessions_dir().glob("*.json")), "the chat without an owner is hers"


def test_a_pair_from_before_keeps_working(world):
    """MUTATION: refuse the end of one of them - red."""
    world.add("alice")
    world.add("al.ice")
    front_office_profile.save_front_office_profile("alice", briefing="both")
    world.delete("al.ice")
    assert front_office_profile.front_office_briefing("alice") == "both"


@posix_only
def test_a_folder_another_account_is_linked_to_stays(world):
    """bob's folder is a link to alice's. MUTATION: no question to the file system - red."""
    world.add("alice")
    _put(world.app_users, "alice", "both")
    os.symlink(world.app_users / "alice", world.app_users / "bob")
    world.delete("alice")
    assert (world.app_users / "bob" / "soul.md").read_text("utf-8") == "both"


@posix_only
@pytest.mark.parametrize("way", ["into it", "through another link", "through a folder that is a link",
                                 "into a link"])
def test_a_folder_somebodys_link_leads_into_stays(world, tmp_path, way):
    """bob's folder is a link to one inside alice's. MUTATION: ask only whether both are the same
    folder - red; compare only the last step - red; follow the links of bob's own folder alone and
    not those on the way - red."""
    world.add("alice")
    users = world.app_users
    if way == "into a link":
        _put(tmp_path / "disk", "alice/sub", "his")
        users.mkdir(parents=True, exist_ok=True)
        os.symlink(tmp_path / "disk" / "alice", users / "alice")
    else:
        _put(users, "alice/sub", "his")
    target = "alice/sub"
    if way == "through another link":
        os.symlink(users / "alice" / "sub", tmp_path / "between")
        target = tmp_path / "between"
    elif way == "through a folder that is a link":
        os.symlink(".vaf/users/alice", world.home / "documents")
        target = "../../documents/sub/../sub"
    os.symlink(target, users / "bob")
    assert (users / "bob" / "soul.md").read_text("utf-8") == "his"
    assert "another account uses this folder" in {r["why"] for r in world.delete("alice")["left"]}
    assert (users / "bob" / "soul.md").read_text("utf-8") == "his"


@posix_only
def test_a_long_way_of_links_is_followed_to_its_end(tmp_path):
    """Windows opens a way of up to 63 links. MUTATION: stop after 40 - red."""
    entry = tmp_path / "alice"
    entry.mkdir()
    before = entry
    for n in range(account_end._MOST_LINKS):
        link = tmp_path / f"way{n}"
        os.symlink(before.name, link)
        before = link
    assert account_end._MOST_LINKS >= 63 and account_end._leads_through(before, entry)


@posix_only
def test_a_link_in_a_circle_holds_nothing(world):
    """It opens nothing. MUTATION: take it for one that leads through - red."""
    world.add("alice")
    _put(world.app_users, "alice", "hers")
    os.symlink("bob", world.app_users / "bob")
    world.delete("alice")
    assert not (world.app_users / "alice").exists()


@posix_only
def test_a_link_is_moved_itself(world, tmp_path):
    """alice's folder is a link, to bob's folder and to one outside. MUTATION: follow it - red."""
    outside = tmp_path / "outside"
    _put(world.app_users, "bob", "his")
    _put(outside, "x", "not VAF's")
    world.add("alice")
    os.symlink(world.app_users / "bob", world.app_users / "alice")
    world.data_users.mkdir(parents=True, exist_ok=True)
    os.symlink(outside / "x", world.data_users / "alice")
    world.delete("alice")
    assert (world.app_users / "bob" / "soul.md").read_text("utf-8") == "his"
    assert (outside / "x" / "soul.md").read_text("utf-8") == "not VAF's"
    assert not os.path.lexists(world.app_users / "alice")
    assert next(world.data_users.glob("alice.ended-*")).is_symlink()


@posix_only
def test_a_link_somebody_elses_link_leads_through_stays(world, tmp_path):
    """MUTATION: move every link - red."""
    _put(tmp_path / "disk", "f", "his")
    world.add("alice")
    world.app_users.mkdir(parents=True, exist_ok=True)
    os.symlink(tmp_path / "disk" / "f", world.app_users / "alice")
    os.symlink("alice", world.app_users / "bob")
    world.delete("alice")
    assert (world.app_users / "bob" / "soul.md").read_text("utf-8") == "his"


@posix_only
def test_a_file_that_stays_behind_somebodys_link_is_read_by_no_new_account(world):
    """carol's folder is a link to "frida", so it stays; a new "f.rida" would open the briefing in it.
    The account ended without a record, so nothing but the folder says so. MUTATION: no look at
    the reduced forms in `_still_there` - red."""
    world.add("carol")
    world.add("frida")
    front_office_profile.save_front_office_profile("frida", briefing="frida's briefing")
    os.symlink("frida", world.app_users / "carol")
    world.drop_row("frida")
    with pytest.raises(UserAdminError) as refused:
        world.create("f.rida")
    assert refused.value.code == "login_leftover"
    assert (world.app_users / "carol" / "front_office.json").exists()


def test_the_machine_owners_old_folder_stays(world):
    """"Local Admin" held the machine owner's data once and is still read; the name is refused
    before anything looks at the folder. MUTATION: drop the look at `_OWNER_LEGACY_FOLDER` in
    `account_names.refuse_a_name_in_use` - red."""
    _put(world.app_users, "Local Admin", "the owner's")
    with pytest.raises(UserAdminError) as refused:
        world.create("Local Admin")
    assert refused.value.code == "username_reserved"
    assert (world.app_users / "Local Admin" / "soul.md").exists()


@pytest.mark.parametrize("name, code", [("oldboss", "username_reserved"), ("old.boss", "username_taken")])
def test_what_lies_under_the_owners_former_name_stays(world, name, code):
    """A start brings it to the owner. The name itself and one that would share a file with it
    are refused. MUTATION: leave the former names out of `_standing` - red."""
    _edit_config(lambda c: c.update(local_admin_former={"names": ["oldboss"]}))
    for root in (world.app_users, world.data_users):
        _put(root, "oldboss", "the owner's")
    before = _hashes(world.home)
    with pytest.raises(UserAdminError) as refused:
        world.create(name)
    assert refused.value.code == code
    after = _hashes(world.home)
    assert not {k for k in before if after.get(k) != before[k]}


def test_an_ended_former_scope_of_the_owner_is_given_to_nobody(world, monkeypatch):
    """The scope counts while the accounts answer, and no longer once an account of it ended. A
    directory that does not answer and a record nobody can read hold it back. MUTATION: drop the
    look at the ended scopes; count them as the directory's answer; read a failed look as an empty
    record - red."""
    from vaf.core.config import claimable_owner_scopes
    owner, former = Config.get("local_admin_scope_id"), "ab12cd34-0000-4000-8000-0000000000ff"
    _edit_config(lambda c: c.update(local_admin_former={"scopes": [former], "placeholder_taken": True}))
    known = [{"username": "olga", "user_scope_id": owner, "active": True, "role": "admin"}]
    answer = {"rows": known}
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: answer["rows"])
    assert claimable_owner_scopes(owner) == (former,)
    answer["rows"] = []
    assert claimable_owner_scopes(owner) == ()
    # The owner's own end is recorded: that is still no answer about the accounts.
    account_end.begin_account_end(owner, "olga").leave()
    assert claimable_owner_scopes(owner) == ()
    answer["rows"] = known
    assert claimable_owner_scopes(owner) == (former,)
    record = world.data / "ended_accounts.json"
    kept = record.read_bytes()
    record.write_bytes(b"{")
    assert claimable_owner_scopes(owner) == ()
    record.write_bytes(kept)
    account_end.begin_account_end(former, "oldboss").leave()
    assert claimable_owner_scopes(owner) == ()


def test_the_machine_owners_account_ends_without_its_data(world):
    """The desktop without a sign-in works on it. MUTATION: treat it as an ordinary account -
    red."""
    with Session(world.h.engine) as s:
        user = LocalUser(username="olga", password_hash="x", role="admin")
        user.user_scope_id = __import__("uuid").UUID("ab12cd34-0000-4000-8000-0000000000aa")
        s.add(user)
        s.commit()
    _put(world.app_users, "olga", "the owner's")
    trust.set_tool_policy("host_bash", "allow", None)
    before = _hashes(world.home)
    answer = world.delete("olga")
    after = _hashes(world.home)
    changed = {k for k in before if after.get(k) != before[k]}
    assert answer["left"] == [] and not changed, changed
    assert account_end.ended_accounts()[0]["state"] == "kept"


def test_a_name_like_the_machine_owners_old_folder_ends(world):
    """"Local Admin" is a folder, not an account, so nobody shares a file with "LocalAdmin".
    MUTATION: give the old folder reduced forms - red."""
    world.add("LocalAdmin")
    front_office_profile.save_front_office_profile("LocalAdmin", briefing="an ended account's")
    assert world.delete("LocalAdmin")["left"] == []
    world.create("LocalAdmin")
    assert not front_office_profile.front_office_briefing("LocalAdmin")


@pytest.mark.parametrize("name", ["alice/", "./alice", "../users/alice", "alice/../alice"])
def test_a_name_that_opens_another_folder_is_refused_and_moves_nothing(world, name):
    """MUTATION: no look at what the name still opens (`_still_there`) - red."""
    world.add("alice")
    _put(world.app_users, "alice", "hers")
    with pytest.raises(UserAdminError) as refused:
        world.create(name)
    assert refused.value.code == "username_characters"
    with pytest.raises((AccountNameRefused, account_end.AccountEndError)):
        account_end.free_the_name(name, [])        # and when nobody of that name is known
    world.add(name)                      # one from before
    world.delete(name)
    assert (world.app_users / "alice" / "soul.md").read_text("utf-8") == "hers"


# ── registrations and logins ──────────────────────────────────────────────────

def test_registrations_and_logins_go(world):
    """Nothing of the ended account is left in the config, the stored addresses, the credential
    stores, the keyring or the folders of its keys; bob's are unchanged. MUTATION: remove the
    config lists before the credentials - the keyring half is red; any one remover less, the
    grants of a running chat among them - red."""
    bob, alice = world.scope("bob"), world.add("alice")
    _fill(world, "bob", bob, phone="4917000077")
    _fill(world, "alice", alice)
    from vaf.cloud import credential_cloud
    from vaf.github import credential_github
    # A keyring only answers for a key somebody knows: these are in no file.
    world.keyring[("vaf-email", f"email:gmail:{alice}:mail@example.com")] = "t"
    world.keyring[("vaf-cloud", f"cloud:google_drive:alice:{GOOGLE}")] = "t"
    for store in (credential_store._store(), credential_cloud._store()):
        store.update(lambda d: [d.pop(k) for k in list(d) if "google_drive:alice" in k])

    def state(needle_scope, needle_name):
        config = Config.load()
        named = {k: json.dumps(config.get(k), sort_keys=True) for k in (
            *account_end.CONFIG_BY_NAME, *account_end.CONFIG_BY_SCOPE, *account_end.CONFIG_ENTRY_LISTS)}
        mine = {}
        for source, text in {**named, "addresses": (world.data / "messaging_endpoints.json").read_text("utf-8")}.items():
            mine[source] = (text.count(needle_scope), text.count(f'"{needle_name}"'))
        keys = {k for s in (credential_store._store(), credential_cloud._store(), user_secrets._store())
                for k in s.load()} | set(credential_github._load_fallback_data()) \
            | {k for _s, k in world.keyring}
        return mine, {k for k in keys if needle_scope in k or f":{needle_name}:" in k}, \
            {p for p in (world.vaf / "ssh" / needle_scope, world.vaf / "ftp" / needle_scope,
                         world.vaf / "browser_sessions" / needle_scope,
                         Platform.config_dir() / "trust" / f"{needle_scope}.json") if p.exists()}

    before = state(bob, "bob")
    assert len(before[1]) >= 8 and len(before[2]) == 4
    # Until the chat ends; in no file.
    trust.grant_tool_for_chat("host_bash", alice, "cedar-alice")
    assert trust.has_chat_grant("host_bash", alice, "cedar-alice")
    assert world.delete("alice")["left"] == []
    assert not trust.has_chat_grant("host_bash", alice, "cedar-alice")
    entries, keys, folders = state(alice, "alice")
    assert not any(any(counts) for counts in entries.values()), entries
    assert keys == set() and folders == set()
    assert state(bob, "bob") == before


def test_a_shared_tool_no_longer_names_the_account(world):
    """MUTATION: no `_forget_shares` - red."""
    from vaf.core import custom_tools_registry, skills_registry
    alice, bob = world.add("alice"), world.scope("bob")
    tools = {"version": 1, "tools": {"t": {"shared_with": [alice, bob]}, "u": {"shared_with": ["*"]}}}
    skills = {"version": 1, "skills": {"s": {"shared_with": [alice]}}}
    custom_tools_registry._save_manifest(tools)
    skills_registry._manifest_path().parent.mkdir(parents=True, exist_ok=True)
    skills_registry._save_manifest(skills)
    world.delete("alice")
    assert custom_tools_registry.load_manifest()["tools"]["t"]["shared_with"] == [bob]
    assert custom_tools_registry.load_manifest()["tools"]["u"]["shared_with"] == ["*"]
    assert skills_registry.load_manifest()["skills"]["s"]["shared_with"] == []


def test_a_sign_in_at_a_tool_server_ends(world):
    """MUTATION: no `_forget_mcp_sign_ins` - red."""
    from vaf.core import mcp_secrets
    alice, bob = world.add("alice"), world.scope("bob")
    for scope in (alice, bob):
        mcp_secrets.set_oauth_record("calendar", scope, {"client": "x"})
    world.delete("alice")
    assert mcp_secrets.oauth_accounts("calendar") == [bob]


@pytest.mark.parametrize("name, its_list", [("email_credentials.enc", "email_config_by_user"),
                                            ("github_credentials.enc", "github_config_by_user")])
def test_a_credential_store_that_cannot_be_read_is_named_and_not_written_over(world, name, its_list):
    """And the list that names its accounts stays, so the next try finds them. MUTATION: read it
    with `load` - red; take the lists out anyway - red."""
    alice = world.add("alice")
    _fill(world, "alice", alice)
    broken = world.data / name
    broken.write_bytes(b"not decryptable, never written over")
    credential_store._store()._dek_cache = None
    answer = world.delete("alice")
    (row,) = answer["left"]
    assert row["what"] == "stored passwords and keys" and row["why"].startswith(f"{name}: ")
    assert len(row["why"]) > len(name) + 2, "a reason"
    assert broken.read_bytes() == b"not decryptable, never written over"
    assert row["file"] == name
    assert "alice" in Config.get(its_list)
    assert "alice" not in Config.get("cloud_config_by_user"), "that store was read"
    assert account_end.ended_accounts()[0]["state"] == "ending"
    with pytest.raises(UserAdminError) as refused:
        world.create("alice")
    assert refused.value.code == "passwords_unreadable" and refused.value.file == name
    assert refused.value.http_status == 500
    for said in (name, "from a backup", "move the file away", "entered again"):
        assert said in refused.value.message
    assert "another user name" not in refused.value.message, "no name helps"
    broken.unlink()
    assert account_end.resume_account_ends() == 0
    assert "alice" not in (Config.get(its_list) or {})


def _no_keyring(monkeypatch):
    from vaf.cloud import credential_cloud
    from vaf.github import credential_github
    for module, probe in ((credential_store, "keyring_available"), (credential_cloud, "keyring_available"),
                          (credential_github, "_keyring_available")):
        monkeypatch.setattr(module, probe, lambda: False)


def test_a_keyring_that_does_not_answer_keeps_the_lists(world, monkeypatch):
    """The key may be in it, and only the list names it. MUTATION: say nothing about it - red;
    take the lists out anyway - red."""
    alice = world.add("alice")
    _edit_config(lambda c: [c.__setitem__(k, {**(c.get(k) or {}), "alice": {"accounts": [{"account_id": i}]}})
                            for k, i in (("cloud_config_by_user", GOOGLE), ("github_config_by_user", "alice-gh"),
                                         ("email_config_by_user", "mail@example.com"))])
    world.keyring[("vaf-cloud", f"cloud:google_drive:{alice}:{GOOGLE}")] = "t"
    world.keyring[("vaf-github", f"github:{alice}:alice-gh")] = "t"
    world.keyring[("vaf-email", f"email:gmail:{alice}:mail@example.com")] = "t"
    with monkeypatch.context() as m:
        _no_keyring(m)
        (row,) = world.delete("alice")["left"]
        assert row["what"] == "stored passwords and keys" and "keyring" in row["why"]
        assert all("alice" in Config.get(k) for k in account_end.CONFIG_BY_NAME)
        assert account_end.resume_account_ends() == 1
    assert account_end.resume_account_ends() == 0
    assert not any(alice in key for _service, key in world.keyring)
    assert not any("alice" in (Config.get(k) or {}) for k in account_end.CONFIG_BY_NAME)


def _github_list(name="alice"):
    _edit_config(lambda c: c.__setitem__(
        "github_config_by_user", {name: {"accounts": [{"account_id": "alice-gh"}]}}))


def test_a_key_in_a_file_does_not_hide_one_in_the_keyring(world, monkeypatch):
    """The keyring held the older key; while it was out of reach, a newer one went into the file.
    On a machine that never had a keyring the same file ends the account. MUTATION: do not ask
    `keyring_was_used` - red; note nothing when a keyring answers - red; note it and go on
    anyway - red (the machine without one)."""
    from vaf.core import secure_store
    from vaf.github import credential_github as gh
    alice = world.add("alice")
    for probe, module in ((secure_store.keyring_available, secure_store), (github_probe, gh)):
        monkeypatch.setattr(module, "_KEYRING_AVAILABLE", None)
        assert not secure_store.keyring_was_used()
        assert probe()
        assert secure_store.keyring_was_used()
        secure_store._keyring_note_path().unlink()
    secure_store.note_keyring()
    gh.set_github_oauth_tokens("alice-gh", "old", username="alice", user_scope_id=alice)
    assert any(alice in key for _service, key in world.keyring)
    _github_list()
    with monkeypatch.context() as m:
        _no_keyring(m)
        gh.set_github_oauth_tokens("alice-gh", "new", username="alice", user_scope_id=alice)
        (row,) = world.delete("alice")["left"]
        assert "keyring" in row["why"] and row["entries"] == ["github_config_by_user > alice"]
        assert account_end.resume_account_ends() == 1
    assert account_end.resume_account_ends() == 0
    assert not any(alice in key for _service, key in world.keyring)
    assert not Config.get("github_config_by_user")

    secure_store._keyring_note_path().unlink()
    _no_keyring(monkeypatch)
    alice = world.add("alice")
    gh.set_github_oauth_tokens("alice-gh", "only", username="alice", user_scope_id=alice)
    _github_list()
    assert world.delete("alice")["left"] == []


def test_every_store_asks_its_own_keyring(world, monkeypatch):
    """GitHub's tokens have a probe of their own: the common one can say no while it says yes, and
    the other way round. MUTATION: ask `keyring_available` for all three - red."""
    from vaf.github import credential_github
    alice = world.add("alice")
    key = ("vaf-github", f"github:{alice}:alice-gh")
    with monkeypatch.context() as m:
        _no_keyring(m)
        m.setattr(credential_github, "_keyring_available", lambda: True)
        world.keyring[key] = "t"
        _github_list()
        assert world.delete("alice")["left"] == [] and key not in world.keyring
    alice = world.add("alice")
    world.keyring[("vaf-github", f"github:{alice}:alice-gh")] = "t"
    _github_list()
    monkeypatch.setattr(credential_github, "_keyring_available", lambda: False)
    (row,) = world.delete("alice")["left"]
    assert row["entries"] == ["github_config_by_user > alice"]


@pytest.mark.parametrize("ended", ["deleted", "gone without a record"])
def test_a_config_that_cannot_be_written_once(world, monkeypatch, ended):
    """No keyring, and the disk is full while the lists are taken out: their keys are gone from
    the file by then. MUTATION: take a listed connection without a key for one whose key is in the
    keyring - red."""
    _no_keyring(monkeypatch)
    alice = world.add("alice")
    _fill(world, "alice", alice)
    world.keyring.clear()
    broken, real = [1], account_end._forget_config

    def full(whose, needed):
        if broken:
            broken.clear()
            raise OSError(errno.ENOSPC, "No space left on device")
        real(whose, needed)
    monkeypatch.setattr(account_end, "_forget_config", full)
    if ended == "deleted":
        assert [r["what"] for r in world.delete("alice")["left"]] == ["the connections in the settings"]
        _new_process()
    else:
        world.drop_row("alice")
        with pytest.raises(UserAdminError):
            world.create("alice")
        _put(world.app_users, "alice", "of the one before")         # nothing under the name is freed yet
    assert account_end.resume_account_ends() == 0
    assert not any("alice" in (Config.get(k) or {}) for k in account_end.CONFIG_BY_NAME)
    world.create("alice")


def test_no_note_no_removal(world, monkeypatch):
    """The keys that are about to go cannot be written down: they stay, and so do the lists.
    MUTATION: remove first and write then - red."""
    _no_keyring(monkeypatch)
    alice = world.add("alice")
    _fill(world, "alice", alice)
    real = account_end._put

    def full(entry):
        if entry.get("keys"):
            raise account_end.AccountEndError("the list of deleted accounts cannot be written")
        real(entry)
    with monkeypatch.context() as m:
        m.setattr(account_end, "_put", full)
        assert world.delete("alice")["left"][0]["what"] == "stored passwords and keys"
    assert any(alice in key for key in credential_store._store().load())
    assert "alice" in Config.get("email_config_by_user")
    assert account_end.resume_account_ends() == 0
    assert not any(alice in key for key in credential_store._store().load())


def test_a_name_that_waits_for_the_keyring_says_so(world, monkeypatch):
    """Other folder permissions do not help there. MUTATION: answer `login_leftover` - red; do not
    name the entry - red."""
    _no_keyring(monkeypatch)
    _github_list()
    _edit_config(lambda c: c["github_config_by_user"].update(bob={"accounts": [{"account_id": "bob-gh"}]}))
    for _ in range(2):
        with pytest.raises(UserAdminError) as refused:
            world.create("alice")
        assert refused.value.code == "keyring_silent" and "keyring" in refused.value.message
        assert refused.value.entry == "github_config_by_user > alice"
        assert refused.value.entry in refused.value.message
        assert "belong to other accounts" in refused.value.message
        assert account_end.ended_accounts() == [], "a name that was only tried leaves no record"
    from vaf.api.user_routes import _refusal
    assert json.loads(_refusal(refused.value).body)["entry"] == refused.value.entry
    key, _, who = refused.value.entry.partition(" > ")
    _edit_config(lambda c: c[key].pop(who))                                  # the way out it names
    world.create("alice")
    assert list(Config.get(key)) == ["bob"], "one account's entry was named, not the shared list"


def test_a_machine_without_a_keyring_ends_an_account_completely(world, monkeypatch):
    """Every key is in an encrypted file there. MUTATION: call every end without a keyring
    unfinished - red."""
    _no_keyring(monkeypatch)
    alice = world.add("alice")
    _fill(world, "alice", alice)
    world.keyring.clear()
    from vaf.github.credential_github import _load_fallback_data, _save_fallback_data
    _save_fallback_data({**_load_fallback_data(), f"github:{alice}:alice-gh": "t"})
    assert world.delete("alice")["left"] == []
    assert not any("alice" in (Config.get(k) or {}) for k in account_end.CONFIG_BY_NAME)


def test_an_account_named_admin_leaves_the_machine_owners_entries(world):
    """An ordinary account from before the name was reserved, on a machine whose owner is called
    otherwise: an entry named "admin" without a scope is the owner's in every reader. MUTATION: go
    by the name although `is_local_admin_name` holds it - red."""
    from vaf.cloud import credential_cloud
    admin = world.add("admin")
    credential_cloud._store().update(lambda d: d.update({"cloud:dropbox:admin:i": "owner's"}))

    def lists(c):
        c["cloud_config_by_user"] = {"admin": {"accounts": [{"account_id": "i"}]}}
        c["whatsapp_config"] = {**(c.get("whatsapp_config") or {}), "whitelist": [
            {"phone_number": "+491", "vaf_username": "admin"},
            {"phone_number": "+492", "vaf_username": "admin", "user_scope_id": admin}]}
    _edit_config(lists)
    world.delete("admin")
    assert credential_cloud._store().load()["cloud:dropbox:admin:i"] == "owner's"
    assert "admin" in Config.get("cloud_config_by_user")
    assert [r["phone_number"] for r in Config.get("whatsapp_config")["whitelist"]] == ["+491"]


def test_credential_keys_are_matched_by_the_whole_identity():
    """MUTATION: compare with `in` or a bare prefix - red; ignore `keep` - red."""
    for key, scope, name, mine in (
            ("email:gmail:scope-1:a@b", "scope-1", "", True),
            ("email:gmail:scope-10:a@b", "scope-1", "", False),
            ("email:gmail:a@b", "scope-1", "al ice", False),
            ("cloud:nextcloud:al_ice:id", "s", "Al Ice", True),
            ("cloud:nextcloud:al_ice:id", "s", "", False),
            ("github:user:alice:id", "s", "alice", True),
            ("github:default:id", "s", "alice", False),
            ("github:alice:id", "s", "alice", False),
            ("secret:s:TOKEN", "s", "", True), ("secret:TOKEN", "s", "alice", False),
            ("unknown:s:x", "s", "", False)):
        got = any(p and key.startswith(p) for p in (
            credential_store._identity_prefix(scope, False, key),
            credential_store._identity_prefix(name, True, key)))
        assert got is mine, (key, scope, name)


def test_a_name_inside_another_name_keeps_its_credentials(world):
    from vaf.cloud import credential_cloud
    alice = world.add("alice")
    world.add("alice:2")
    credential_cloud.set_cloud_oauth_tokens("i@example.com", "dropbox", "t", "r", username="alice:2")
    world.delete("alice")
    assert credential_cloud.get_cloud_credentials("i@example.com", "dropbox", username="alice:2")
    assert alice


# ── what is kept ──────────────────────────────────────────────────────────────

def test_kept_data_is_complete(world):
    """Every scope file is byte-identical, every name file is in the folder set aside, every
    chat is unchanged and the owner's scope still finds it. MUTATION: remove one scope store -
    red; delete instead of `set_aside` - red."""
    alice = world.add("alice")
    _fill(world, "alice", alice)
    roots = [world.data / "scopes", world.data / "workspaces", world.data / "spend",
             world.vaf / "reminders", Platform.documents_dir()]
    kept = {r: _hashes(r) for r in roots}
    named = {r: _hashes(r / "alice") for r in (world.app_users, world.data_users)}
    from vaf.core.session import SessionManager, default_sessions_dir
    chats = sorted(p.read_bytes() for p in default_sessions_dir().glob("*.json"))
    assert len(chats) == 4 and all(kept.values()) and all(named.values())
    world.delete("alice")
    assert {r: _hashes(r) for r in roots} == kept
    for root, files in named.items():
        (folder,) = root.glob("alice.ended-*")
        assert _hashes(folder) == files
    assert sorted(p.read_bytes() for p in default_sessions_dir().rglob("*.json")) == chats
    manager = SessionManager(str(default_sessions_dir()))
    assert {d["id"] for _p, d in manager.iter_owned_sessions(alice)} == {
        "whatsapp_alice_4917000001", "telegram_4917000001", "email_alice_x_example_com", "cedar-alice"}


def test_an_archived_chat_of_the_same_id_stays(world):
    """Both under the name of their id, which the chat store holds a file to. MUTATION: replace the
    file that is there - red; number the file name - red."""
    from vaf.core.session import SessionManager, default_sessions_dir
    alice = world.add("alice")
    manager = _save_chat("whatsapp_alice_1", alice, "alice", "first")
    assert manager.archive("whatsapp_alice_1", alice)
    _save_chat("whatsapp_alice_1", alice, "alice", "second")
    world.delete("alice")
    files = list((default_sessions_dir() / "archive" / alice).rglob("*.json"))
    assert {p.name for p in files} == {"whatsapp_alice_1.json"}
    texts = {SessionManager(str(default_sessions_dir()))._read_session_file(p)["messages"][0]["content"]
             for p in files}
    assert texts == {"first", "second"}
    sealed = {p for g in data_stores.sealed_trees()["sessions"][1] for p in world.vaf.glob(g)}
    assert set(files) <= sealed, "the key probe looks at both"


def test_a_moved_chat_leaves_no_turn_count(world):
    """A new chat of the id would not be summarized until it passed the old count. MUTATION: leave
    the entry - red."""
    state = world.app / "compaction_state.json"
    _save_chat("whatsapp_alice_1", world.add("alice"), "alice", "x")
    state.write_text(json.dumps({"whatsapp_alice_1": 45, "whatsapp_bob_1": 30}), encoding="utf-8")
    world.delete("alice")
    assert json.loads(state.read_text("utf-8")) == {"whatsapp_bob_1": 30}


def test_a_turn_count_that_cannot_be_removed_stops_nothing(world, monkeypatch):
    """MUTATION: let the error through - red."""
    from vaf.core.session import default_sessions_dir
    from vaf.memory import rag

    def broken(_ids):
        raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr(rag, "forget_compaction_state", broken)
    alice = world.add("alice")
    _fill(world, "alice", alice)
    assert world.delete("alice")["left"] == []
    assert not list(default_sessions_dir().glob("whatsapp_alice*.json"))
    assert (default_sessions_dir() / "archive" / alice / "whatsapp_alice_4917000001.json").exists()
    assert not (world.app_users / "alice").exists()


def test_a_chat_the_machine_owner_was_given(world):
    """Every start of the server writes the machine owner into the chats without an owner. One with
    the ended account's name in it and in its id is still that account's; one sign alone is not
    enough, and a standing account whose name begins the same way changes nothing. MUTATION: leave everything the machine owner has - red; go by one of the two names -
    red; put it into the machine owner's archive - red; go by the beginning of a standing
    account's id - red."""
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core.session import SessionManager, default_sessions_dir
    base, owner = default_sessions_dir(), str(get_local_admin_scope_id())
    alice = world.add("alice")
    world.add("alice_b")
    for sid, name in (("whatsapp_alice_2", "alice"), ("whatsapp_alice_3", "olga"),
                      ("telegram_77", "alice"), ("whatsapp_alice_b_1", "alice_b")):
        _save_chat(sid, "", name, sid)
    assert SessionManager(str(base)).claim_unscoped(owner) == 4
    world.delete("alice")
    assert {p.stem for p in base.glob("*.json")} == {
        "whatsapp_alice_3", "telegram_77", "whatsapp_alice_b_1"}
    assert [p.relative_to(base).parts for p in (base / "archive").rglob("*.json")] == [
        ("archive", alice, "no-owner", "whatsapp_alice_2.json")]
    ended = world.scope("alice_b")
    world.add("alice")
    world.delete("alice_b")
    assert (base / "archive" / ended / "no-owner" / "whatsapp_alice_b_1.json").exists()


def test_a_chat_is_not_moved_while_it_is_rewritten(world):
    """A repair at the start reads a chat and writes it back; a move in between would leave it at
    both places. MUTATION: do not take the lock of the rewrites - red."""
    import threading
    from vaf.core.session import CHAT_REWRITE_LOCK, default_sessions_dir
    path = default_sessions_dir() / "whatsapp_alice_1.json"
    alice = world.add("alice")
    _save_chat(path.stem, alice, "alice", "hers")
    end = account_end.begin_account_end(alice, "alice")
    world.drop_row("alice")
    standing, moving, done = [("bob", world.scope("bob"))], [], []
    real = account_end._set_chats_aside
    account_end._set_chats_aside = lambda *a: moving.append(1) or real(*a)
    try:
        with CHAT_REWRITE_LOCK:
            thread = threading.Thread(target=lambda: done.append(end.finish(standing)))
            thread.start()
            assert timing.wait_until(lambda: moving)
            timing.settle(0.3)
            assert path.exists() and not done
        thread.join(20)
    finally:
        account_end._set_chats_aside = real
    assert done and not path.exists()


@pytest.mark.parametrize("ended", ["deleted", "gone without a record"])
def test_a_chat_that_names_no_owner(world, ended):
    """Older lanes saved a chat without a scope. The name written in it decides, then the name in
    its id; what may be the machine owner's or another account's stays. MUTATION: leave every one
    where it is - red; go by the id alone - red; ignore the standing accounts' ids - red; archive
    under the empty scope, or beside the chats that name their owner - red."""
    from vaf.core.session import default_sessions_dir
    alice = world.add("alice")
    world.add("alice_b")
    base = default_sessions_dir()
    for sid, name in (("telegram_77", "alice"), ("whatsapp_alice_1", ""), ("whatsapp_alice_2", "alice"),
                      ("whatsapp_alice_b_1", ""), ("whatsapp_alice_3", "bob"), ("whatsapp_alice_4", "olga"),
                      ("whatsapp_alice_5", "admin"), ("whatsapp_olga_1", ""), ("telegram_78", "")):
        _save_chat(sid, "", name, f"{sid} of {name}")
    if ended == "deleted":
        world.delete("alice")
    else:
        world.drop_row("alice")
        world.create("alice")
    assert {p.stem for p in base.glob("*.json")} == {
        "whatsapp_alice_b_1", "whatsapp_alice_3", "whatsapp_alice_4", "whatsapp_alice_5", "whatsapp_olga_1",
        "telegram_78"}
    archived = {p.relative_to(base / "archive").parts for p in (base / "archive").rglob("*.json")}
    folder = alice if ended == "deleted" else "ended"
    assert archived == {(folder, "no-owner", f"{sid}.json") for sid in (
        "telegram_77", "whatsapp_alice_1", "whatsapp_alice_2")}
    # The same id once more, from the next account of the name.
    if ended == "deleted":
        return
    _save_chat("whatsapp_alice_1", "", "alice", "later")
    world.drop_row("alice")
    world.create("alice")
    assert {p.parent.name for p in (base / "archive").rglob("whatsapp_alice_1.json")} == {
        "no-owner", "no-owner-2"}


def test_other_accounts_chats_stay(world):
    """bob's chat under a look-alike id, one that names the machine owner, and one that cannot be
    read. MUTATION: go by the id and not by the owner - red."""
    from vaf.core.session import default_sessions_dir
    alice = world.add("alice")
    _save_chat("whatsapp_alice_b_1", world.scope("bob"), "alice_b", "bob's")
    _save_chat("whatsapp_alice_2", "", "olga", "the owner's")
    (default_sessions_dir() / "whatsapp_alice_3.json").write_bytes(b"\x00broken")
    before = _hashes(default_sessions_dir())
    world.delete("alice")
    assert _hashes(default_sessions_dir()) == before
    assert alice


# ── the order ─────────────────────────────────────────────────────────────────

STEPS = {
    "the record": (account_end, "begin_account_end"),
    "the row": (AsyncSessionShim, "commit"),
    "the running work": (revocation, "revoke_account"),
    "the other parts": (account_end, "_run_steps"),
    "the access": (account_end, "_end_access"),
    "the credentials": (credential_store, "forget_identity"),
    "the config": (account_end, "_forget_config"),
    "the addresses": (messaging_connections, "forget_endpoints"),
    "the chats": (account_end, "_set_chats_aside"),
    "one chat": (account_end, "_free_chat_place"),
    "the first folder": (account_end, "_move_folder"),
    "every folder": (account_end, "_set_folders_aside"),
}


def _crash_after(monkeypatch, where, name):
    real = getattr(where, name)
    done = []

    if name == "commit":
        async def wrapped(*a, **k):
            await real(*a, **k)
            if not done:
                done.append(1)
                raise Crash
    else:
        def wrapped(*a, **k):
            out = real(*a, **k)
            if not done:
                done.append(1)
                raise Crash
            return out
    monkeypatch.setattr(where, name, wrapped)
    return done


def _new_process():
    """Whoever began an end before this has died."""
    account_end._begun.clear()


@pytest.mark.parametrize("keyring", ["a keyring", "no keyring"])
@pytest.mark.parametrize("then", ["start", "the name again"])
@pytest.mark.parametrize("step", STEPS)
def test_a_crash_after_each_step(world, monkeypatch, step, then, keyring):
    """The account stands with everything it has, or cannot sign in and the next start finishes
    its end; a new account of the name reads nothing in between. MUTATION: delete the row last -
    red; do not ask the directory in the resume - red ("the record"); do not look for a folder
    moved before the crash (`_adopt_moved`) - red; do not note which keys were in a file, or
    forget the note - red ("the credentials" without a keyring)."""
    if keyring == "no keyring":
        _no_keyring(monkeypatch)
    alice = world.add("alice")
    _fill(world, "alice", alice)
    if keyring == "no keyring":
        world.keyring.clear()
    before = _hashes(world.home)
    done = _crash_after(monkeypatch, *STEPS[step])
    with pytest.raises(Crash):
        world.delete("alice")
    assert done
    _new_process()
    if world.row("alice") is not None:
        assert step == "the record"
        assert account_end.resume_account_ends() == 0
        after = _hashes(world.home)
        assert {k: v for k, v in before.items() if after.get(k) != v} == {}
        assert account_end.ended_accounts() == []
        world.delete("alice")
    if then == "the name again":
        new = world.create("alice")
        for kind, read in READS.items():
            assert read(world, "alice", new) is None, kind
        UserWorkspace("alice").save_soul("soul of the new one")
        _edit_config(lambda c: c.__setitem__("cloud_config_by_user", {"alice": {"accounts": []}}))
    assert account_end.resume_account_ends() == 0
    (entry,) = account_end.ended_accounts()
    assert entry["state"] == "kept" and entry["left"] == [] and len(entry["folders"]) == 2
    assert not {"keys", "by"} & {k for e in account_end._load() for k in e}
    if then == "the name again":
        assert UserWorkspace("alice").get_soul() == "soul of the new one"
        assert "alice" in Config.get("cloud_config_by_user"), "the new account's own list"
    assert not (world.vaf / "ssh" / alice).exists()
    assert alice not in (world.app / "config.json").read_text("utf-8")
    moved = {p.name.split(".ended-")[0] for p in world.app_users.glob("*.ended-*")}
    assert moved == {"alice"}


def test_an_unreachable_account_store_moves_nothing_and_is_tried_again(world, monkeypatch):
    """An embedder's `finish()` without the accounts; the directory answers an outage with an
    empty list. MUTATION: take the empty list for "nobody else stands" - red."""
    alice = world.add("alice")
    _put(world.app_users, "alice", "hers")
    end = account_end.begin_account_end(alice, "alice")
    world.drop_row("alice")
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    report = end.finish()
    assert any(row["what"] == "what lies under the account's name" for row in report["left"])
    assert (world.app_users / "alice" / "soul.md").exists()
    assert account_end.resume_account_ends() == 1
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: _directory(world.h.engine))
    assert account_end.resume_account_ends() == 0
    assert not (world.app_users / "alice").exists()


def test_an_end_is_not_finished_while_the_account_stands(world):
    """A wrong call of an embedder changes nothing, whichever way it says who stands. MUTATION:
    revoke before the look - red."""
    alice = world.add("alice")
    _put(world.app_users, "alice", "hers")
    end = account_end.begin_account_end(alice, "alice")
    for accounts in (None, iter([("alice", alice)])):
        with pytest.raises(account_end.AccountEndError):
            end.finish(accounts)
        assert not revocation.is_revoked(alice)
    assert (world.app_users / "alice" / "soul.md").exists()
    end.withdraw()
    assert account_end.ended_accounts() == []


@pytest.mark.parametrize("directory", ["answers", "is silent too"])
def test_accounts_that_cannot_be_listed_after_the_deletion(world, monkeypatch, directory):
    """The row is gone, then the store fails. The access ends at once; without anybody who can say
    who stands, what lies under the name waits. MUTATION: list the accounts before the revocation,
    or give up when they cannot be listed - red."""
    alice = world.add("alice")
    _fill(world, "alice", alice)

    async def gone(db):
        raise RuntimeError("the connection was closed")
    monkeypatch.setattr(user_admin, "_names_and_scopes", gone)
    ended = []
    monkeypatch.setattr(revocation, "_listeners", type("L", (), {"tell": lambda self, k: ended.append(k)})())
    if directory != "answers":
        monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    answer = world.delete("alice")
    assert revocation.is_revoked(alice) and alice in ended
    assert not (world.vaf / "ssh" / alice).exists()
    assert (world.app_users / "alice").exists() is (directory != "answers")
    if directory != "answers":
        assert "what lies under the account's name" in {r["what"] for r in answer["left"]}
        monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: _directory(world.h.engine))
        assert account_end.resume_account_ends() == 0
        assert not (world.app_users / "alice").exists()


def test_the_revocation_does_not_wait_for_the_end(world, monkeypatch):
    """Another end holds the lock, or the record breaks: the account is revoked all the same.
    MUTATION: leave the revocation to `finish` - red."""
    alice = world.add("alice")

    def broken(self, accounts=None):
        raise account_end.AccountEndError("busy")
    monkeypatch.setattr(account_end.AccountEnd, "end_access", broken)
    answer = world.delete("alice")
    assert revocation.is_revoked(alice)
    assert answer["left"][0]["what"] == "the end of the account"


@pytest.mark.parametrize("scope", ["../sessions", "a/b", ".."])
def test_a_scope_that_is_no_folder_name_removes_nothing(world, scope):
    """An embedder names its scopes itself. MUTATION: no `safe_entry_name` in `_end_access` - red;
    take the tool grants before that look - red."""
    _save_chat("cedar-1", world.scope("bob"), "bob", "bob's")
    _put(world.vaf / "ssh" / "a", "b", "somebody's", file="key")
    # Where the grants of such a scope would be read and written.
    grants = Platform.config_dir() / "trust" / f"{scope}.json"
    grants.parent.mkdir(parents=True, exist_ok=True)
    grants.write_text(json.dumps({"tool_policies": {"host_bash": "allow"}}), encoding="utf-8")
    before = {root: _hashes(world.home / root) for root in (".vaf/sessions", ".vaf/ssh", "config")}
    end = account_end.begin_account_end(scope, "zed")
    report = end.finish([("bob", world.scope("bob"))])
    assert {root: _hashes(world.home / root) for root in before} == before
    assert "its folder cannot be told from another account's" in {r["why"] for r in report["left"]}


def test_the_machine_owners_other_scope_name_ends_nothing(world):
    """"default" is what the stores call the owner's scope, so its grants are the owner's.
    MUTATION: accept it - red."""
    for scope in ("default", "Default"):
        with pytest.raises(account_end.AccountEndError):
            account_end.begin_account_end(scope, "zed")
    assert account_end.ended_accounts() == []


def test_two_processes_do_not_end_accounts_at_the_same_time(world, monkeypatch):
    """The lock of another process holds a deletion and a creation back, and both say so.
    MUTATION: no file lock in `names_held` - red."""
    from vaf.core.secure_store import _get_filelock_cls
    cls = _get_filelock_cls()
    assert cls is not None
    monkeypatch.setattr(account_end, "_LOCK_SECONDS", 0.2)
    world.add("alice")
    world.add("carol")
    world.delete("carol")                           # the record exists
    with cls(str(world.data / "ended_accounts.json") + ".lock"):
        with pytest.raises(Refused) as refused:
            world.delete("alice")
        assert refused.value.body["code"] == "end_not_recorded" and "right now" in str(refused.value)
        with pytest.raises(UserAdminError):
            world.create("erin")
    assert world.row("alice") is not None and world.row("erin") is None
    world.create("erin")


def test_an_ended_scope_does_not_stand_while_the_accounts_cannot_be_read(world, monkeypatch):
    """An empty directory says nothing about anybody else. MUTATION: do not ask the record - red."""
    alice = world.add("alice")
    world.delete("alice")
    monkeypatch.setattr(revocation, "_revoked", set())            # the next start
    assert not revocation.account_stands(alice)
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    assert not revocation.account_stands(alice.upper())
    assert revocation.account_stands(world.scope("bob"))
    (world.data / "ended_accounts.json").write_bytes(b"broken")
    assert revocation.account_stands(world.scope("bob"))


# ── the record ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("how", ["disk full", "undecryptable", "empty", "another format"])
def test_no_record_no_deletion(world, monkeypatch, how):
    """Neither a deletion nor a creation. MUTATION: swallow the write error - red; read an
    unreadable record as empty - red."""
    alice = world.add("alice")
    _fill(world, "alice", alice)
    record = world.data / "ended_accounts.json"
    if how == "disk full":
        def full(*_a, **_k):
            raise OSError(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(data_files, "write_json_atomic", full)
    else:
        good = {"format": "somebody-elses-1", "accounts": []}
        record.write_bytes({"undecryptable": data_files.encrypt_bytes(b"{}")[:-3] + b"xyz", "empty": b"",
                            "another format": data_files.encrypt_bytes(json.dumps(good).encode())}[how])
    before = _hashes(world.home)
    with pytest.raises(Refused) as refused:
        world.delete("alice")
    body = refused.value.body
    assert refused.value.status == 500 and "not deleted" in body["detail"]
    assert str(world.home) not in body["detail"]
    code = "end_not_recorded" if how == "disk full" else "ended_accounts_unreadable"
    assert body["code"] == code and ("file" in body) is (how != "disk full")
    if "file" in body:
        assert body["file"] == "ended_accounts.json"
        for said in (body["file"], "from a backup", "move the file away", "no longer knows"):
            assert said in body["detail"]
    assert world.row("alice") is not None
    world.drop_row("alice")
    with pytest.raises(UserAdminError) as creation:
        world.create("alice")
    assert creation.value.code == ("login_leftover" if how == "disk full" else code)
    assert world.row("alice") is None
    after = _hashes(world.home)
    assert {k for k in before if after.get(k) != before[k]} == set()


def test_a_full_disk_in_the_middle_loses_nothing(world, monkeypatch):
    """The folder cannot be moved: it stays, is named, and the next start moves it. MUTATION: let
    the error stop the other steps - red."""
    alice = world.add("alice")
    _fill(world, "alice", alice)
    files = _hashes(world.app_users / "alice")
    from vaf.core import secure_store
    real, broken = secure_store.set_aside, [1]

    def full(path, why):
        if broken and Path(path).parent.name == "users":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, why)
    monkeypatch.setattr(secure_store, "set_aside", full)
    answer = world.delete("alice")
    assert _hashes(world.app_users / "alice") == files
    assert {row["what"] for row in answer["left"]} == {"the folder users/alice"}
    assert not (world.vaf / "ssh" / alice).exists()
    with pytest.raises(UserAdminError):
        world.create("alice")
    broken.clear()
    assert account_end.resume_account_ends() == 0
    assert _hashes(next(world.app_users.glob("alice.ended-*"))) == files


def test_a_name_without_a_record_that_is_freed_halfway(world, monkeypatch):
    """The first folder moves, the second cannot. The start goes on. MUTATION: call the entry kept -
    red; withdraw it - red."""
    _put(world.app_users, "alice", "old")
    _put(world.data_users, "alice", "old too")
    from vaf.core import secure_store
    real, broken = secure_store.set_aside, [1]

    def full(path, why):
        if broken and Path(path).parent == world.data_users:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, why)
    monkeypatch.setattr(secure_store, "set_aside", full)
    for _ in range(2):
        with pytest.raises(UserAdminError) as refused:
            world.create("alice")
        assert refused.value.code == "login_leftover"
        (entry,) = account_end.ended_accounts()
        assert entry["state"] == "ending" and len(entry["folders"]) == 1
        assert [row["what"] for row in entry["left"]] == ["the folder users/alice"]
    broken.clear()
    assert account_end.resume_account_ends() == 0
    (entry,) = account_end.ended_accounts()
    assert entry["state"] == "kept" and len(entry["folders"]) == 2 and entry["left"] == []
    world.create("alice")
    assert len(account_end.ended_accounts()) == 1


def test_the_name_again_finishes_one_that_was_freed_halfway(world, monkeypatch):
    """Without a start in between. MUTATION: leave the entry `ending` - red."""
    _put(world.app_users, "alice", "old")
    real, broken = account_end._move_folder, [1]

    def full(*a):
        if broken:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(*a)
    monkeypatch.setattr(account_end, "_move_folder", full)
    with pytest.raises(UserAdminError):
        world.create("alice")
    assert [e["state"] for e in account_end.ended_accounts()] == ["ending"]
    broken.clear()
    world.create("alice")
    assert [e["state"] for e in account_end.ended_accounts()] == ["kept"]


@pytest.mark.parametrize("who", ["this process", "another process", "a dead process"])
def test_a_deletion_that_is_still_running_keeps_its_record(world, who):
    """Between the record and the row another process starts and looks. If it took the record away
    and the deleting process died after the row was gone, nothing would finish the end. MUTATION:
    withdraw whenever the account stands - red; never withdraw - red ("a dead process"); do not
    look whether the process lives - red."""
    import subprocess
    from vaf.core.browser_jar import _process_started
    alice = world.add("alice")
    end = account_end.begin_account_end(alice, "alice")
    if who != "this process":
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            (entry,) = account_end._load()
            entry["by"] = {"pid": other.pid, "started": _process_started(other.pid)}
            account_end._save([entry])
            if who == "another process":
                assert account_end.resume_account_ends() == 1
        finally:
            other.kill()
            other.wait()
    if who == "a dead process":
        assert account_end.resume_account_ends() == 0 and account_end.ended_accounts() == []
        return
    if who == "this process":
        assert account_end.resume_account_ends() == 1
    (entry,) = account_end.ended_accounts()
    assert entry["state"] == "ending"
    world.drop_row("alice")
    assert end.finish()["left"] == [] and account_end.resume_account_ends() == 0
    assert end.id not in account_end._begun


def test_a_look_during_the_deletion_itself(world, monkeypatch):
    """The admin's route, stopped between the record and the commit: whoever looks for unfinished
    ends waits until the row is gone, and takes nothing back. MUTATION: give the lock on the names
    back before the row is removed - red."""
    import threading
    world.add("alice")
    rows = _directory(world.h.engine)             # one connection: the other side gets a list
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: list(rows))
    real, waited, left, looks = AsyncSessionShim.commit, [], [], []

    async def commit(self):
        if not looks:
            looks.append(threading.Thread(
                target=lambda: left.append(account_end.resume_account_ends())))
            looks[0].start()
            await asyncio.to_thread(looks[0].join, 0.5)
            waited.append(looks[0].is_alive())
        await real(self)
        rows[:] = _directory(world.h.engine)
    monkeypatch.setattr(AsyncSessionShim, "commit", commit)
    world.delete("alice")
    looks[0].join(20)
    assert waited == [True] and left == [0]
    assert [e["state"] for e in account_end.ended_accounts()] == ["kept"]


def test_a_new_account_and_its_name_are_one_step(world, monkeypatch):
    """While "alice" is being stored, another process frees a name or ends an account: it waits, and
    then knows alice. MUTATION: give the lock back after `free_the_name` - red; do not read the
    names again under it - red."""
    import threading
    waited, results = [], {}
    # The store of these tests is one connection, which two threads must not use at once: the
    # other side gets a list that is replaced when the commit is through.
    rows = _directory(world.h.engine)
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: list(rows))

    def other():
        try:
            account_end.free_the_name("al.ice", [(r["username"], r["user_scope_id"]) for r in rows])
            results["al.ice"] = "free"
        except AccountNameRefused:
            results["al.ice"] = "taken"
        except BaseException as e:                                        # noqa: BLE001
            results["al.ice"] = repr(e)
    real = AsyncSessionShim.commit

    async def commit(self):
        thread = threading.Thread(target=other)
        thread.start()
        await asyncio.to_thread(thread.join, 0.5)
        waited.append(thread.is_alive())
        await real(self)
        rows[:] = _directory(world.h.engine)
        threads.append(thread)
    threads = []
    monkeypatch.setattr(AsyncSessionShim, "commit", commit)
    world.create("alice")
    threads[0].join(20)
    assert waited == [True] and results == {"al.ice": "taken"}


def test_a_name_given_while_the_password_was_hashed(world, monkeypatch):
    """The account directory is silent, so only the creation's own look can tell. MUTATION: look at
    the names only before the hashing - red; hash inside the lock - red."""
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    async def slow(p):
        assert not account_end._holds, "nobody else waits for a hash"
        world.add("Alice")
        return "hash"
    monkeypatch.setattr(user_admin, "hash_password_async", slow)
    with pytest.raises(UserAdminError) as refused:
        world.create("alice")
    assert refused.value.code == "username_taken" and "capitals" in refused.value.message
    assert world.row("alice") is None


@pytest.mark.parametrize("when", ["waiting for the lock", "in a step", "in the database"])
def test_a_cancelled_creation_gives_the_lock_back(world, monkeypatch, when):
    """MUTATION: do not give it back after a cancelled wait - red; end the thread without giving it
    back - red."""
    import threading
    inside, go_on = threading.Event(), threading.Event()
    locks, real = [], account_end.names_held            # kept, so no garbage collection gives one back
    monkeypatch.setattr(account_end, "names_held", lambda: locks.append(real()) or locks[-1])

    def step(*_a):
        inside.set()
        go_on.wait(10)
    if when == "in a step":
        monkeypatch.setattr(account_end, "free_the_name", step)

    async def main():
        from vaf.auth import database
        async with database.get_auth_db() as db:
            if when == "in the database":
                async def hang():
                    inside.set()
                    await asyncio.sleep(30)
                monkeypatch.setattr(db, "commit", hang, raising=False)
            held = threading.Thread(target=lambda: _hold(inside, go_on))
            if when == "waiting for the lock":
                held.start()
                await asyncio.to_thread(inside.wait, 10)
            task = asyncio.create_task(user_admin.create_local_user(
                db, username="alice", password=PASSWORD))
            assert await asyncio.to_thread(inside.wait, 10)
            if when == "waiting for the lock":
                assert await timing.async_wait_until(lambda: len(locks) == 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            go_on.set()
    asyncio.run(main())
    monkeypatch.setattr(account_end, "_LOCK_SECONDS", 5)
    done = []

    def later():
        with account_end.names_held():
            done.append(1)
    thread = threading.Thread(target=later)
    thread.start()
    thread.join(10)
    assert done == [1]


def _hold(inside, go_on):
    with account_end.names_held():
        inside.set()
        go_on.wait(10)


def test_a_row_that_cannot_be_deleted_withdraws_the_record(world, monkeypatch):
    """MUTATION: no `withdraw` - red."""
    world.add("alice")
    _put(world.app_users, "alice", "hers")

    async def refuse(self):
        raise RuntimeError("the store is gone")
    monkeypatch.setattr(AsyncSessionShim, "commit", refuse)
    monkeypatch.setattr(AsyncSessionShim, "rollback", lambda self: asyncio.sleep(0), raising=False)
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        world.delete("alice")
    assert world.row("alice") is not None and (world.app_users / "alice" / "soul.md").exists()
    assert account_end.ended_accounts() == []


def test_a_failed_deletion_nobody_can_check_is_decided_later(world, monkeypatch):
    """The commit fails and so does the look at the accounts. The deletion is over, so the next look
    withdraws its record, in the same process too. MUTATION: keep it as running - red."""
    from fastapi import HTTPException
    world.add("alice")
    _put(world.app_users, "alice", "hers")

    async def refuse(*_a):
        raise RuntimeError("the store is gone")
    with monkeypatch.context() as m:
        m.setattr(AsyncSessionShim, "commit", refuse)
        m.setattr(AsyncSessionShim, "rollback", refuse, raising=False)
        with pytest.raises(HTTPException):
            world.delete("alice")
    assert [e["state"] for e in account_end.ended_accounts()] == ["ending"]
    assert account_end.resume_account_ends() == 0 and account_end.ended_accounts() == []
    assert (world.app_users / "alice" / "soul.md").exists()


def test_a_config_that_cannot_be_read_stops_the_deletion(world):
    """Its defaults would make the machine owner's account an ordinary one, and saving them would
    replace everybody's settings. MUTATION: no strict read - red."""
    world.add("alice")
    account_end.begin_account_end("scope-x", "x").withdraw()      # the store's key exists already
    (world.app / "config.json").write_text("{ broken", encoding="utf-8")
    with pytest.raises(Refused):
        world.delete("alice")
    assert world.row("alice") is not None
    assert (world.app / "config.json").read_text("utf-8") == "{ broken"


def test_the_name_of_a_kept_folder_is_no_account_name(world):
    """MUTATION: no check of the shape - red."""
    world.add("alice")
    _put(world.app_users, "alice", "hers")
    world.delete("alice")
    (kept,) = world.app_users.iterdir()
    for name in (kept.name, kept.name.upper(), "x.previous-20261231T101500Z-2"):
        with pytest.raises(UserAdminError) as refused:
            world.create(name)
        assert refused.value.code == "username_reserved" and refused.value.http_status == 409
    world.create("alice.ended")


# ── the route and the steps of other parts ────────────────────────────────────

def test_the_route_without_a_choice_keeps(world):
    """MUTATION: answer or do anything but keep - red."""
    alice = world.add("alice")
    _put(world.data / "scopes", alice, "kept")
    answer = world.delete("alice")
    assert answer["message"] == "User deleted successfully" and answer["data"] == "kept"
    assert answer["left"] == []
    assert answer["kept_id"] == account_end.ended_accounts()[0]["id"]
    assert (world.data / "scopes" / alice / "soul.md").read_text("utf-8") == "kept"
    (event,) = [f for k, f in world.h.events if k == "account_deleted"]
    assert event["username"] == "alice" and "data kept" in event["detail"] and "dana" in event["detail"]


def test_a_client_that_hangs_up_does_not_stop_it(world, monkeypatch):
    """MUTATION: await the work itself instead of a task of its own - red."""
    from vaf.api import user_routes
    alice = world.add("alice")
    _put(world.app_users, "alice", "hers")
    real = user_admin._names_and_scopes

    async def slow(db):                                    # between the row and everything after it
        await asyncio.sleep(0.2)
        return await real(db)
    monkeypatch.setattr(user_admin, "_names_and_scopes", slow)
    dana, target = world.row("dana"), str(world.row("alice").id)
    caller = {"user_id": str(dana.id), "role": "admin", "user_scope_id": str(dana.user_scope_id)}

    async def go():
        request = asyncio.create_task(user_routes.delete_user(target, admin=caller))
        while world.row("alice") is not None and not request.done():
            await asyncio.sleep(0.01)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        await asyncio.gather(*user_routes._deletions)
    asyncio.run(go())
    assert not (world.app_users / "alice").exists()
    assert revocation.is_revoked(alice)
    assert account_end.ended_accounts()[0]["state"] == "kept"


def test_a_step_of_the_application(world, monkeypatch):
    """What it returns is in the answer, a raise stops nobody, and the next start asks it again.
    MUTATION: swallow what a step returns - red; let it raise through - red."""
    import vaf
    monkeypatch.setattr(account_end, "_steps", {})
    calls, stuck = [], [1]

    def mine(scope, name, delete_data):
        calls.append((scope, name, delete_data))
        return ["still open"] if stuck else None

    def raising(scope, name, delete_data):
        if stuck:
            raise RuntimeError("no")
    vaf.add_account_end_step("the tickets", mine)
    vaf.add_account_end_step("the calendar", raising)
    alice = world.add("alice")
    _put(world.app_users, "alice", "hers")
    answer = world.delete("alice")
    assert calls == [(alice, "alice", False)]
    assert [(row["what"], row["why"]) for row in answer["left"]] == [
        ("the tickets", "still open"), ("the calendar", "no")]
    assert not (world.app_users / "alice").exists()
    stuck.clear()
    assert vaf.resume_account_ends() == 0 and len(calls) == 2


def test_the_server_finishes_it_at_the_start(world, monkeypatch):
    """The path the tray and `vaf run --web` take. MUTATION: no call in
    `_run_one_time_repairs` - red."""
    import inspect
    from vaf.harness import web_server
    alice = world.add("alice")
    _put(world.app_users, "alice", "hers")
    account_end.begin_account_end(alice, "alice")
    world.drop_row("alice")
    asyncio.run(web_server._resume_account_ends())
    assert not (world.app_users / "alice").exists()
    assert "_resume_account_ends()" in inspect.getsource(web_server._spawn_account_ends)
    assert "_spawn_account_ends()" in inspect.getsource(web_server._run_one_time_repairs)


def test_the_server_tries_again_after_an_error(world, monkeypatch):
    """The first look meets a busy lock. MUTATION: give up on an error - red."""
    import vaf
    from vaf.harness import web_server
    tries = []

    def busy():
        tries.append(1)
        if len(tries) < 3:
            raise account_end.AccountEndError("another account is being deleted right now")
        return 0
    monkeypatch.setitem(vars(vaf), "resume_account_ends", busy)

    async def no_wait(_seconds):
        return None
    monkeypatch.setattr(web_server.asyncio, "sleep", no_wait)
    asyncio.run(web_server._resume_account_ends())
    assert len(tries) == 3


def test_a_revocation_that_fails_does_not_stop_the_end(world, monkeypatch):
    """MUTATION: let the error of the first revocation through - red."""
    alice = world.add("alice")
    _fill(world, "alice", alice)
    real, calls = revocation.revoke_account, []

    def broken(scope):
        calls.append(scope)
        if len(calls) == 1:
            raise RuntimeError("a listener broke")
        return real(scope)
    monkeypatch.setattr(revocation, "revoke_account", broken)
    assert world.delete("alice")["left"] == []
    assert calls == [alice, alice] and not (world.app_users / "alice").exists()


def test_the_engine_asks_nothing_of_the_product():
    """MUTATION: import from vaf.api, vaf.auth or vaf.harness - red."""
    text = Path(account_end.__file__).read_text("utf-8")
    assert not re.search(r"^\s*(?:from|import)\s+vaf\.(?:api|auth|harness|tray|main)\b", text, re.M)


# ── nothing is forgotten ──────────────────────────────────────────────────────

def test_every_account_key_has_a_remover():
    """MUTATION: add a `..._by_scope` key to the defaults or to a channel's block - red."""
    keys = {k for k in Config.DEFAULTS if "_by_scope" in k or "_by_user" in k} \
        | {"github_config_by_user"}                       # written, but no default
    assert keys == set(account_end.CONFIG_BY_NAME) | set(account_end.CONFIG_BY_SCOPE)
    source = Path(sys.modules["vaf.core.config"].__file__).read_text("utf-8")
    nested = set(re.findall(r"[\"']([a-z0-9_]+_by_(?:scope|user))[\"']", source)) - keys
    assert nested - {"running_by_user", "spend_by_user"} == {
        k for block in account_end.CONFIG_NESTED_BY_SCOPE.values() for k in block}


def test_every_store_of_logins_is_ended():
    """A store marked `access` ends with the account whatever happens to its data. A new one needs
    a remover and its line here. MUTATION: mark another row `access` - red."""
    assert {(r.root, r.pattern) for r in data_stores.STORES if r.account == "access"} == {
        # the step of the WhatsApp bridge (tests/test_whatsapp_account_end.py)
        ("app", "users/*/whatsapp"), ("app", "users/*/whatsapp.previous-*"),
        ("app", "users/*/whatsapp.before-7*"), ("app", "users/*/whatsapp_avatars"),
        # _end_access
        ("vaf", "ssh"), ("vaf", "ftp"), ("vaf", "browser_sessions"), ("vaf", "app_link"),
        ("config", "trust"),
        # credential_store.forget_identity
        ("data", "*.enc")}


# ── fuzz and cost ─────────────────────────────────────────────────────────────

_BASES = ["alice", "Alice", "ALICE", "al.ice", "al ice", "al_ice", "josé", "jose\u0301", "JOSÉ", "straße",
          "strasse", "bob", "b.o.b", "olga2", "alice.", "a/b", "..", "../alice", "alice/", "zoë",
          "alice.ended-20261231T101500Z", "bob.previous-20261231T101500Z-2", "Local Admin", "...", "scope_1"]


def _fuzz_world(rng, tmp, monkeypatch):
    """2 to 6 accounts, some of whose folders exist, some of them deleted."""
    names = rng.sample(_BASES, rng.randint(2, 6))
    accounts = [(n, f"{i:08x}-0000-4000-8000-000000000000") for i, n in enumerate(names)]
    users = tmp / ".vaf" / "users"
    for name, _scope in accounts:
        for root, file, form in ((users, "soul.md", name), (tmp / "data" / "users", "db", name),
                                 (users, "front_office.json", reduced_name(name))):
            if rng.random() < 0.8 and form.strip(". ") and "/" not in form:
                (root / form).mkdir(parents=True, exist_ok=True)
                with open(root / form / file, "a", encoding="utf-8") as f:
                    f.write(f"<{name}>")
    for _ in range(rng.randint(0, 2)):
        a, b = rng.choice(names), rng.choice(names)
        link = users / a
        if sys.platform != "win32" and "/" not in a + b and a.strip(". ") and not os.path.lexists(link):
            users.mkdir(parents=True, exist_ok=True)
            if rng.random() < 0.4 and (users / b).is_dir() and b.strip(". "):
                (users / b / "sub").mkdir(exist_ok=True)
                (users / b / "sub" / "soul.md").write_text(f"<{a}, inside {b}>", encoding="utf-8")
                b = f"{b}/sub"
            os.symlink(b, link)
    return accounts


def _opens(tmp, name):
    """What the product opens for this account name, by content."""
    out = {}
    if name == "..":                    # opens the root itself, which the record is written to
        return out
    for root in (tmp / ".vaf" / "users", tmp / "data" / "users"):
        for form, only in ((name, None), (reduced_name(name), "front_office.json")):
            folder = root / form
            if folder.is_dir():
                for entry in os.listdir(folder):
                    if (only is None or entry == only) and (folder / entry).is_file():
                        out[(root.parent.name, form, entry)] = (folder / entry).read_text("utf-8")
    return out


def _fuzz_round(seed, base, monkeypatch):
    rng = random.Random(seed)
    tmp = base / f"r{seed}"
    (tmp / "data").mkdir(parents=True)
    (tmp / ".vaf").mkdir()
    for name, folder in (("vaf_dir", ".vaf"), ("data_dir", "data"), ("config_dir", "config")):
        monkeypatch.setattr(Platform, name, staticmethod(lambda f=folder: tmp / f))
    monkeypatch.setattr(Config, "APP_DIR", tmp / ".vaf")
    (tmp / "canary").write_text("outside", encoding="utf-8")
    accounts = _fuzz_world(rng, tmp, monkeypatch)
    ended = rng.sample(accounts, rng.randint(1, len(accounts) - 1))
    standing = [a for a in accounts if a not in ended]
    before = {name: _opens(tmp, name) for name, _s in standing}
    problems = []
    for name, scope in ended:
        alive = [a for a in accounts if a not in ended[:ended.index((name, scope)) + 1]]
        if rng.random() < 0.7:
            try:
                account_end.begin_account_end(scope, name).finish(alive)
            except account_end.AccountEndError as e:
                problems.append(f"end of {name!r}: {e}")
        # else it ended without a record
    # A file under a reduced name goes with the account whose name is the folder's.
    gone = {portable_name_key(n) for n, _s in ended}

    def lost(name):
        now = _opens(tmp, name)
        # Nothing came, nothing that is there says something else, and only what lay under the
        # name of an ended account may be missing.
        return set(now) - set(before[name]) or any(
            now[at] != text if at in now else
            at[1] == name or portable_name_key(at[1]) not in gone
            for at, text in before[name].items())
    for name, _scope in standing:
        if lost(name):
            problems.append(f"{name!r} stands and lost something")
    if (tmp / "canary").read_text("utf-8") != "outside" or sorted(os.listdir(tmp)) != [".vaf", "canary", "data"]:
        problems.append("something outside users/ was touched")
    taken = {portable_name_key(n) for n, _s in standing}
    shared = {portable_name_key(form) for n, _s in standing if (form := reduced_name(n))} | {"olga"}
    for name, _scope in ended:
        if portable_name_key(name) in taken:
            continue                                       # account creation refuses it first
        try:
            account_end.free_the_name(name, standing)
        except (AccountNameRefused, account_end.AccountEndError):
            continue                                       # refused: nobody reads anything
        if portable_name_key(reduced_name(name)) in shared:
            problems.append(f"{name!r} was freed and shares a file with a standing account")
        for (root, form, entry), text in _opens(tmp, name).items():
            problems.append(f"a new {name!r} reads {root}/users/{form}/{entry}: {text}")
        for other, _s in standing:
            if lost(other):
                problems.append(f"{other!r} lost something when {name!r} was freed")
    remove_tree_or_link(str(tmp))
    return problems


def _bare(monkeypatch):
    """Only the folders: the other steps are covered above and would cost the draws."""
    monkeypatch.setattr(account_end, "_end_access", lambda *_a: [])
    monkeypatch.setattr(account_end, "_steps", {})
    monkeypatch.setattr(credential_store, "forget_identity", lambda *_a, **_k: None)
    monkeypatch.setattr(account_end, "_forget_config", lambda *_a: None)
    monkeypatch.setattr(messaging_connections, "forget_endpoints", lambda *_a: None)
    monkeypatch.setattr(revocation, "revoke_account", lambda *_a: None)
    owner = account_end.Standing("olga", "ab12cd34-0000-4000-8000-0000000000aa")
    monkeypatch.setattr(account_end, "_machine_owner", lambda: owner)
    monkeypatch.setattr(front_office_profile, "get_local_admin_username", lambda: "olga")
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", None)


def test_fuzz_no_standing_folder_moves_and_no_name_reads_a_foreign_file(world, tmp_path, monkeypatch):
    """300 seeded worlds (a larger count runs outside the suite with VAF_FUZZ_DRAWS). MUTATION: no
    `owner_of` - red; no `shares` - red; no `refuse_a_name_in_use` - red."""
    _bare(monkeypatch)
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
    bad = {seed: p for seed in range(draws) if (p := _fuzz_round(seed, tmp_path / "fuzz", monkeypatch))}
    assert not bad, (len(bad), list(bad.items())[:5])


def test_the_cost_is_linear(world, monkeypatch):
    """2,000 folders and 200 accounts: the file system is asked about the few entries that could
    be the name's. MUTATION: ask `samefile` for every entry - red."""
    _bare(monkeypatch)
    for i in range(2000):
        (world.app_users / f"user{i}").mkdir(parents=True)
    accounts = [(f"user{i}", f"scope-{i}") for i in range(200)]
    asked = []
    real = os.path.samefile
    monkeypatch.setattr(os.path, "samefile", lambda a, b: asked.append(1) or real(a, b))
    end = account_end.begin_account_end("scope-1999", "user1999")
    end.finish(accounts)
    assert not (world.app_users / "user1999").exists()
    assert len(list(world.app_users.iterdir())) == 2000
    assert len(asked) <= 2 * (len(accounts) + 2)


def test_a_decomposed_name_is_one_name(world):
    composed, decomposed = "josé", unicodedata.normalize("NFD", "josé")
    world.add(decomposed)
    _put(world.app_users, decomposed, "written by him")
    world.drop_row(decomposed)
    world.create(composed)
    assert "written by him" not in UserWorkspace(composed).get_soul()
    assert len(list(world.app_users.glob("*.previous-*"))) == 1
