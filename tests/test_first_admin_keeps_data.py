# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The first administrator account keeps everything that was there before it.

Measured before, one entry per store and the real `create_first_admin`: the automation left the
list and stopped running, and the reminders, the calendar, the planner, the suggestions, the
paired devices, the profile, the soul, the front office, the WhatsApp login and the messenger
history were empty for their owner. All of it was still on the disk, under the scope and the name
VAF works with while no account exists.
"""
import inspect
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from auth_harness import Harness
from vaf.auth import account_seal, user_admin
from vaf.auth.user_workspace import UserWorkspace
from vaf.core import channel_message_store as messages
from vaf.auth import owner_claim
from vaf.core import session as session_module
from vaf.core import tool_dispatch, whatsapp_auth
from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID as PLACEHOLDER
from vaf.core.config import (Config, former_owner_scopes, get_local_admin_scope_id,
                             get_local_admin_username, local_admin_former)
from vaf.core.platform import Platform

REAL = "ab12cd34-0000-4000-8000-0000000000a1"
PHONE = "49170000001"


@pytest.fixture
def h(monkeypatch, tmp_path):
    app, data = tmp_path / "app", tmp_path / "data"
    for folder in (app, data):
        folder.mkdir()
    monkeypatch.setattr(Config, "APP_DIR", app)
    monkeypatch.setattr(Config, "CONFIG_FILE", app / "config.json")
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: data))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: app))
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "Documents"))
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: tmp_path / "sessions")
    harness = Harness(monkeypatch)
    established = []
    monkeypatch.setattr(account_seal, "admin_established", lambda: bool(established))
    monkeypatch.setattr(account_seal, "mark_admin_established", lambda: established.append(1))
    from vaf.auth.permissions import list_accounts
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", list_accounts)
    harness.established = established
    return harness


def _create(h, name="dana", **kwargs):
    kwargs.setdefault("allow_established", True)
    return h.run_db(lambda db: user_admin.create_first_admin(
        db, username=name, password="a-long-test-word-1", **kwargs))


def _start():
    """The claim as the web start calls it."""
    return owner_claim.claim_names(move_login=True)


def _lose_the_accounts(h):
    from sqlalchemy import delete
    from vaf.auth.models import LocalUser, UserSession

    async def _delete(db):
        await db.execute(delete(UserSession))
        await db.execute(delete(LocalUser))
    h.run_db(_delete)


def _delete_account(h, name):
    from sqlalchemy import delete
    from vaf.auth.models import LocalUser

    async def _delete(db):
        await db.execute(delete(LocalUser).where(LocalUser.username == name))
    h.run_db(_delete)


def _deactivate(h, name):
    from sqlalchemy import select
    from vaf.auth.models import LocalUser

    async def _off(db):
        row = (await db.execute(select(LocalUser).where(LocalUser.username == name))).scalar_one()
        row.is_active = False
    h.run_db(_off)


def _link(name, me=PHONE):
    folder = whatsapp_auth.get_whatsapp_auth_dir(name)
    folder.mkdir(parents=True)
    (folder / "creds.json").write_text(json.dumps({"me": {"id": me}}), encoding="utf-8")
    return folder


# ── kept by scope ───────────────────────────────────────────────────────────────────

def _automation():
    from vaf.core.automation import AutomationManager, AutomationTask
    AutomationManager(user_scope_id=get_local_admin_scope_id()).create(
        AutomationTask(name="tea", prompt="tea", user_scope_id=get_local_admin_scope_id()))


def _automation_found():
    from vaf.core.automation import AutomationManager
    from vaf.core.revocation import account_stands
    scope = get_local_admin_scope_id()
    return [t.name for t in AutomationManager(user_scope_id=scope).list()
            if account_stands(t.user_scope_id)]


def _reminder():
    from vaf.core.reminders import create_reminder
    due = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
    assert create_reminder(get_local_admin_scope_id(), get_local_admin_username(), "tea", due)["ok"]


def _reminder_found():
    from vaf.core.reminders import list_reminders
    return [r["message"] for r in list_reminders(get_local_admin_scope_id())]


def _event():
    from vaf.core.calendar_store import CalendarStore
    CalendarStore(get_local_admin_scope_id()).add_event(title="tea", start_ts=time.time() + 9000)


def _event_found():
    from vaf.core.calendar_store import CalendarStore
    now = time.time()
    return [e["title"] for e in CalendarStore(get_local_admin_scope_id()).list_events(now, now + 99999)]


def _note():
    from vaf.core.automation_planner import add_note
    add_note(get_local_admin_scope_id(), "tea")


def _note_found():
    from vaf.core.automation_planner import list_notes
    return [n["content"] for n in list_notes(get_local_admin_scope_id())]


def _suggestion():
    from vaf.core.thinking_suggestions import add_suggestion
    add_suggestion(get_local_admin_scope_id(), "proactive_help", "tea")


def _suggestion_found():
    from vaf.core.thinking_suggestions import list_suggestions
    return [s["suggestion"] for s in list_suggestions(get_local_admin_scope_id())]


def _device():
    from vaf.core.app_link import devices
    devices.add_device(user_scope_id=get_local_admin_scope_id(), username=get_local_admin_username(),
                       spki_sha256="ab" * 32, cert_serial="1", model="tea", platform="android",
                       app_version="1")


def _device_found():
    from vaf.core.app_link import devices
    return [d["model"] for d in devices.for_scope(get_local_admin_scope_id())]


def _chat():
    from vaf.core.session import Session, SessionManager
    chat = Session(id="teal000001", name="tea")
    chat.metadata["user_scope_id"] = get_local_admin_scope_id()
    chat.add_message("user", "tea")
    SessionManager().save(chat)


def _chat_found():
    from vaf.core.session import SessionManager
    return [c["name"] for c in SessionManager().list_owned(user_scope_id=get_local_admin_scope_id())
            if c["id"] == "teal000001"]


# ── kept by name ────────────────────────────────────────────────────────────────────

def _profile():
    workspace = UserWorkspace(get_local_admin_username())
    workspace.ensure_exists()
    workspace.save_user_identity({**workspace.get_user_identity(), "city": "tea"})


def _profile_found():
    profile = UserWorkspace(get_local_admin_username()).get_user_identity()
    return [profile["city"]] if profile["city"] and profile["name"] == get_local_admin_username() else []


def _persona():
    workspace = UserWorkspace(get_local_admin_username())
    workspace.ensure_exists()
    workspace.save_identity({**workspace.get_identity(), "name": "tea"})


def _persona_found():
    name = UserWorkspace(get_local_admin_username()).get_identity()["name"]
    return [name] if name == "tea" else []


def _soul():
    workspace = UserWorkspace(get_local_admin_username())
    workspace.ensure_exists()
    workspace.save_soul("tea")


def _soul_found():
    soul = UserWorkspace(get_local_admin_username()).get_soul()
    return [soul] if soul == "tea" else []


def _front_office():
    from vaf.core.front_office_profile import profile_path
    path = profile_path(get_local_admin_username())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"briefing": "tea"}), encoding="utf-8")


def _front_office_found():
    from vaf.core.front_office_profile import load_front_office_profile
    return [b for b in [load_front_office_profile(get_local_admin_username())["briefing"]] if b]


def _history():
    messages.append_message(get_local_admin_username(), PHONE, "tea", "in", message_id="m1",
                            user_scope_id=get_local_admin_scope_id())


def _history_found():
    return [m["body"] for m in messages.get_chat_messages(
        get_local_admin_username(), PHONE, user_scope_id=get_local_admin_scope_id())]


def _telegram():
    """What the find tools read: the index they rebuild from the chat before they look."""
    from vaf.core.session import Session, SessionManager
    chat = Session(id="telegram_7", name="tea")
    chat.metadata.update(user_scope_id=get_local_admin_scope_id(), username=get_local_admin_username())
    chat.add_message("user", "tea")
    SessionManager().save(chat)


def _telegram_found():
    from vaf.core import channel_history
    channel_history._sync_mtime_cache.clear()
    channel_history.sync_channel_history("telegram")
    return [m["body"] for m in messages.search_messages(
        get_local_admin_username(), "tea", user_scope_id=get_local_admin_scope_id(), channel="telegram")]


def _discord():
    from vaf.api.discord_bridge import _store_discord_message
    _store_discord_message("9", "tea", "in", message_id="d1")
    messages.mark_seen("admin", "discord", "9", None)


def _discord_found():
    """As the inbox reads them."""
    from vaf.core.contacts_store import message_channel_username
    name = message_channel_username("discord", get_local_admin_username())
    assert messages.chat_marks(name, None)
    return [m["body"] for m in messages.get_chat_messages(name, "9", channel="discord")]


def _held():
    messages.park_held_send(get_local_admin_username(), "whatsapp", "send_whatsapp", "{}",
                            preview="tea", chat_id=PHONE, user_scope_id=get_local_admin_scope_id())


def _held_found():
    return [r["preview"] for r in messages.held_sends(get_local_admin_username(), get_local_admin_scope_id())]


def _github():
    from vaf.github.activity import log_github_activity
    log_github_activity(get_local_admin_username(), "list_repos", "tea")


def _github_found():
    from vaf.github.activity import get_github_activity
    return [e["details"] for e in get_github_activity(get_local_admin_username())]


def _owner_number():
    Config.set("whatsapp_config", {"whitelist": [
        {"phone_number": "+" + PHONE, "user_scope_id": get_local_admin_scope_id(),
         "vaf_username": get_local_admin_username()},
        {"phone_number": "+49170000002", "user_scope_id": REAL, "vaf_username": "admin"}]})


def _owner_number_found():
    first, other = Config.load()["whatsapp_config"]["whitelist"]
    assert other["vaf_username"] == "admin", "another account's entry was renamed"
    return ["tea"] if first["vaf_username"] == get_local_admin_username() else []


STORES = {f.__name__[1:]: (f, g) for f, g in [
    (_automation, _automation_found), (_reminder, _reminder_found), (_event, _event_found),
    (_note, _note_found), (_suggestion, _suggestion_found), (_device, _device_found),
    (_chat, _chat_found),
    (_profile, _profile_found), (_persona, _persona_found), (_soul, _soul_found),
    (_front_office, _front_office_found), (_history, _history_found),
    (_telegram, _telegram_found), (_discord, _discord_found), (_held, _held_found),
    (_github, _github_found), (_owner_number, _owner_number_found)]}


@pytest.mark.parametrize("name", ["dana", "Dana Miller", "Admin"])
@pytest.mark.parametrize("store", STORES)
def test_what_was_there_before_the_account_is_there_after_it(h, store, name):
    """MUTATION: create the account without the scope (the first seven); drop one step of
    `_claim`."""
    fill, found = STORES[store]
    fill()
    assert found() == ["tea"], "precondition"

    user = _create(h, name)

    assert str(user.user_scope_id) == get_local_admin_scope_id() == PLACEHOLDER
    assert get_local_admin_username() == name
    assert found() == ["tea"]
    assert local_admin_former(Config.load()) == {"names": [], "names_done": [], "scopes": [],
                                                 "placeholder_taken": True, "earliest_done": False,
                                                 "admin_done": True}
    before = _files()
    assert _start() == [] and _files() == before, "a second run changed something"


@pytest.mark.parametrize("before,name", [("admin", "Admin"), ("dana", "Dana")])
@pytest.mark.parametrize("store", STORES)
def test_a_name_that_differs_in_case_only(h, store, before, name):
    """Windows and macOS open one folder for both spellings; here the second is a link to the first.
    MUTATION: leave the profile's name when the folder is the same one."""
    Config.set("local_admin_username", before)
    users = Config.APP_DIR / "users"
    (users / before).mkdir(parents=True)
    if not (users / name).exists():
        if os.name == "nt":
            pytest.skip("this folder tells upper and lower case apart, and a link needs a privilege")
        (users / name).symlink_to(users / before, target_is_directory=True)
    fill, found = STORES[store]
    fill()
    assert found() == ["tea"], "precondition"
    _create(h, name)
    assert found() == ["tea"] and _start() == []


def _files():
    return {str(p): p.read_bytes() for root in (Config.APP_DIR, Platform.data_dir())
            for p in root.rglob("*") if p.is_file() and p.suffix not in (".lock", ".db-wal", ".db-shm")}


def test_a_fresh_installation_gets_its_defaults(h):
    user = _create(h, agent_name="Nova")
    workspace = UserWorkspace("dana")
    assert workspace.get_identity()["name"] == "Nova"
    assert workspace.get_user_identity()["name"] == "dana" and workspace.soul_file.is_file()
    assert str(user.user_scope_id) == PLACEHOLDER


def test_a_name_from_the_setup_changes_the_name_only(h):
    """The person's agent gets the name typed in the set-up and stays the same agent.
    MUTATION: run the claim after `_prepare_user_home`."""
    workspace = UserWorkspace("admin")
    workspace.ensure_exists()
    workspace.save_identity({"name": "tea", "emoji": "T", "theme": "calm", "avatar_url": None})
    _create(h, agent_name="Nova")
    assert UserWorkspace("dana").get_identity() == {"name": "Nova", "emoji": "T", "theme": "calm",
                                                    "avatar_url": None}


# ── who gets the scope ──────────────────────────────────────────────────────────────

def _is_new(user, *others):
    assert str(user.user_scope_id) not in (PLACEHOLDER, *others)
    assert get_local_admin_scope_id() == str(user.user_scope_id)


def test_an_account_that_has_the_scope_keeps_it_alone(h):
    """MUTATION: drop the row check: the second account cannot be created, or gets the first
    one's scope."""
    h.add_user("bob", "x" * 14)

    async def _give(db):
        from sqlalchemy import select
        from vaf.auth.models import LocalUser
        (await db.execute(select(LocalUser))).scalar_one().user_scope_id = uuid.UUID(PLACEHOLDER)
    h.run_db(_give)
    Config.set("local_admin_scope_id", REAL)

    _is_new(_create(h), REAL)

    assert former_owner_scopes() == (REAL,), "the placeholder is bob's"


def test_a_recorded_scope_is_not_given_again(h):
    """MUTATION: take over whatever scope the settings name."""
    Config.set("local_admin_scope_id", REAL)
    _is_new(_create(h), REAL)
    assert local_admin_former(Config.load())["scopes"] == [REAL]
    assert former_owner_scopes() == (PLACEHOLDER, REAL)


def test_a_token_of_the_lost_accounts_is_refused(h):
    """The database is gone, the settings are there, `vaf setup` sets the owner up again.
    MUTATION: take the scope over although `placeholder_taken` is set."""
    import asyncio

    from vaf.auth.crypto import create_access_token
    from vaf.auth.middleware import token_account_stands
    from vaf.auth.permissions import invalidate_permissions_cache
    old = _create(h)
    claims = {"sub": str(old.id), "username": "dana", "role": "admin", "user_scope_id": str(old.user_scope_id)}
    token = create_access_token(str(old.id), "dana", "admin", str(old.user_scope_id), is_2fa_verified=True)
    _lose_the_accounts(h)

    new = _create(h)
    invalidate_permissions_cache()

    _is_new(new)
    assert not asyncio.run(token_account_stands(claims, token))
    assert former_owner_scopes() == (PLACEHOLDER,), "the same owner's earlier scope"


def test_every_doubt_gives_a_new_scope(h, monkeypatch):
    """MUTATION: drop the question to the keyring; treat accounts that cannot be read as none."""
    h.established.append(1)                              # an admin before, the settings are gone
    _is_new(_create(h))
    assert former_owner_scopes() == ()


def test_accounts_that_cannot_be_read_give_a_new_scope(h):
    class Broken:
        async def execute(self, *_a, **_k):
            raise RuntimeError("no answer")

        async def rollback(self):
            pass

    import asyncio
    scope, former, names = asyncio.run(user_admin._first_admin_identity(Broken(), "dana"))
    assert str(scope) != PLACEHOLDER and names == set()
    assert former == {"names": [], "names_done": [], "scopes": [], "placeholder_taken": True,
                      "earliest_done": True, "admin_done": True}


def test_unreadable_settings_give_a_new_scope(h):
    Config.CONFIG_FILE.write_text('{"local_admin_scope_id": "ab', encoding="utf-8")

    async def _ask(db):
        return await user_admin._first_admin_identity(db, "dana")
    scope, former, _names = h.run_db(_ask)
    assert str(scope) != PLACEHOLDER and former["placeholder_taken"]


def test_the_next_owner_gets_nothing_of_the_first(h):
    """The first owner's account is switched off and another person sets themselves up.
    MUTATION: `former_owner_scopes` ignores `placeholder_taken`; drop the look for an account
    that still has the owner's scope."""
    from vaf.core.session import SessionManager
    for fill in (_chat, _note, _profile, _history):
        fill()
    first = str(_create(h, "dana").user_scope_id)
    Config.set("local_admin_former", {"names": ["old dana"], "scopes": [REAL], "placeholder_taken": True})
    _deactivate(h, "dana")
    before = _files()

    second = _create(h, "erin")
    _start()
    manager = SessionManager()
    assert manager.claim_unscoped(get_local_admin_scope_id()) == 0

    _is_new(second, first)
    assert former_owner_scopes() == () and local_admin_former(Config.load())["names"] == []
    assert _chat_found() == [] and _note_found() == [] and _history_found() == []
    assert _profile_found() == []
    assert UserWorkspace("dana").get_user_identity()["city"] == "tea"
    after = _files()
    assert [p for p in before if after.get(p) != before[p] and not p.endswith("config.json")] == []


# ── a stop in the middle ────────────────────────────────────────────────────────────

def _everything():
    for fill, _found in STORES.values():
        fill()
    _link("admin")


def _all_found():
    return [name for name, (_fill, found) in STORES.items() if found() != ["tea"]] == [] \
        and whatsapp_auth.whatsapp_auth_exists("dana") and not whatsapp_auth.whatsapp_auth_exists("admin")


def test_a_stop_right_after_the_settings(h, monkeypatch):
    """MUTATION: write `local_admin_former` in a second save."""
    _everything()
    real = Config.save

    def _save(config, *a, **k):
        real(config, *a, **k)
        if config.get("local_admin_username") == "dana":
            raise KeyboardInterrupt
    monkeypatch.setattr(Config, "save", staticmethod(_save))
    with pytest.raises(KeyboardInterrupt):
        _create(h)
    monkeypatch.setattr(Config, "save", real)

    assert _start() == []
    assert _all_found()


@pytest.mark.parametrize("step", ["_front_office", "_github_activity", "_user_folders", "_whatsapp",
                                  "_write_down", "rename_owner", "replace"])
def test_a_step_that_fails_is_done_by_the_next_start(h, monkeypatch, step):
    """The account is made all the same, its defaults stand in the new folder, and the next start
    replaces them. MUTATION: take the name off the list although a step failed; never replace a
    default."""
    _everything()

    def _fail(*_a, **_k):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        if step == "replace":
            real, calls = owner_claim.os.replace, []

            def _second(*a):
                if "users" in str(a[0]):
                    calls.append(a)
                    if len(calls) % 2 == 0:
                        _fail()
                return real(*a)
            m.setattr(owner_claim.os, "replace", _second)
        else:
            m.setattr(messages if step == "rename_owner" else owner_claim, step, _fail)
        _create(h)
        _start()

    assert _start() == []
    assert _all_found()


def test_discord_rows_from_a_store_of_their_own_come_along(h):
    """An owner called "dana" had Discord's rows in `users/admin/`, apart from the earlier ones.
    MUTATION: do not read that store."""
    from vaf.api.discord_bridge import _store_discord_message
    _discord()
    aside = Platform.data_dir() / "users" / "admin"
    aside.mkdir(parents=True)
    os.replace(Platform.data_dir() / "channel_messages.db", aside / "channel_messages.db")
    _create(h)
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    _store_discord_message("9", "milk", "in", message_id="d2")

    assert _start() == []
    assert sorted(_discord_found()) == ["milk", "tea"]
    assert _start() == [] and len(_discord_found()) == 2


# ── Discord, which calls the owner "admin" ──────────────────────────────────────────

def _separate_discord_store(h, *, name="dana"):
    """An installation whose owner got their name under an earlier version: no former name is
    recorded, and Discord's rows, a waiting send with its file and a decided one lie apart."""
    _discord()
    scope = get_local_admin_scope_id()
    messages.park_held_send("admin", "discord", "send_discord", "{}", preview="milk", file_name="a.txt",
                            file_data=b"the file", session_id="discord_9")
    gone = messages.park_held_send("admin", "discord", "send_discord", "{}", preview="old")
    messages.settle_held_send(gone, "admin", "discarded", replaced_by="call:1")
    aside = Platform.data_dir() / "users" / "admin"
    aside.mkdir(parents=True)
    for what in ("channel_messages.db", "held_files"):
        os.replace(Platform.data_dir() / what, aside / what)
    h.add_user(name, "x" * 14, role="admin")
    Config.set("local_admin_username", name)
    Config.set("local_admin_scope_id", str(h.user(name).user_scope_id))
    assert scope != get_local_admin_scope_id()
    messages.mark_seen("admin", "discord", "9", None, ts=5)
    messages.park_held_send(name, "whatsapp", "send_whatsapp", "{}", preview="mine",
                            user_scope_id=get_local_admin_scope_id())
    return aside


def _waiting(name="dana"):
    scope = get_local_admin_scope_id()
    return {r["preview"]: messages.held_file(r, name, scope) for r in messages.held_sends(name, scope)}


@pytest.mark.parametrize("name", ["dana", "Dana B."])
def test_the_separate_discord_store_is_collected_without_a_former_name(h, name):
    """MUTATION: collect it for a listed name only; leave the files; keep the number of a send
    although the owner's store has it; leave the rows in the old store."""
    aside = _separate_discord_store(h, name=name)
    copies = [p.name for p in (aside / "held_files").iterdir()]
    # A name that is no folder name everywhere cannot take the other files over.
    assert _start() == ([] if name == "dana" else ["admin"])
    assert _discord_found() == ["tea"] and _waiting(name) == {"mine": None, "milk": b"the file"}
    assert [p.name for p in (Platform.data_dir() / "held_files").iterdir()] == copies
    assert not list((aside / "held_files").glob("*"))
    rows = {r["preview"]: r for r in messages.held_sends(name, get_local_admin_scope_id(), state="")}
    assert rows["old"]["replaced_by"] == f"call:{rows['milk']['id']}" != "call:1"
    assert messages.chat_marks("admin", None)[("discord", "9")]["seen_ts"] > 5
    import sqlite3
    with sqlite3.connect(aside / "channel_messages.db") as old:
        assert [old.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("channel_messages", "chat_marks", "held_sends")] == [0, 0, 0]
    old.close()
    assert local_admin_former(Config.load())["admin_done"] is (name == "dana")


@pytest.mark.parametrize("stop", ["after the files", "after the rows"])
def test_a_stop_while_the_store_is_collected(h, monkeypatch, stop):
    """And the send is dropped before the next start. MUTATION: move the files instead of copying
    them; put every row in again."""
    _separate_discord_store(h)

    class Stopped(BaseException):
        pass
    real = messages._get_conn

    class Conn:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def __enter__(self):
            return self.conn.__enter__()

        def __exit__(self, *a):
            return self.conn.__exit__(*a)

        def execute(self, sql, *a):
            if sql.startswith("INSERT INTO main." if stop == "after the files" else "DELETE FROM aside."):
                raise Stopped()
            return self.conn.execute(sql, *a)
    with monkeypatch.context() as m:
        m.setattr(messages, "_get_conn", lambda *a: Conn(real(*a)))
        with pytest.raises(Stopped):
            _start()
    scope = get_local_admin_scope_id()
    if stop == "after the rows":
        row = next(r for r in messages.held_sends("admin", scope) if r["preview"] == "milk")
        assert messages.held_file(row, "dana", scope) == b"the file"
        messages.settle_held_send(row["id"], "admin", "discarded", scope)
    else:
        # A sweep in between takes the copies no row names.
        messages.reclaim_stranded_held_sends("dana", scope, now=time.time() + 3600)
    for _ in range(2):
        assert _start() == []
        assert _discord_found() == ["tea"]
        assert _waiting() == ({"mine": None} if stop == "after the rows" else {"mine": None, "milk": b"the file"})


def test_a_store_that_could_not_be_collected_stays_where_it_is(h, monkeypatch):
    """The file step runs all the same and must not take the store out of the next start's sight.
    MUTATION: move the database, or the kept files, with the folder."""
    from vaf.core import secure_store
    aside = _separate_discord_store(h)
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    (aside / "notes.txt").write_bytes(b"mine")
    before = {p: p.read_bytes() for p in aside.rglob("*.bin")}
    asked = []

    def _fail(*a, **k):
        asked.append(a)
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(secure_store, "atomic_write_bytes", _fail)
        assert _start() == ["admin"]
    assert asked and len(before) == 1
    assert {p: p.read_bytes() for p in aside.rglob("*.bin")} == before
    assert local_admin_former(Config.load())["names"] == ["admin"]
    assert (aside.parent / "dana" / "notes.txt").read_bytes() == b"mine"
    for _ in range(2):
        assert _start() == []
        assert _discord_found() == ["tea"] and _waiting() == {"mine": None, "milk": b"the file"}


def test_sends_parked_at_the_same_moment_all_come(h, monkeypatch):
    """Two in the old store, and one of the owner's own. MUTATION: compare the time and the tool only;
    compare with the rows of this run too."""
    _separate_discord_store(h)
    scope = get_local_admin_scope_id()
    mine = Platform.data_dir() / "channel_messages.db"
    aside = Platform.data_dir() / "users" / "admin" / "channel_messages.db"
    import sqlite3
    for path, sends in ((aside, [("+1", "{}", "a"), ("+2", "{}", "b"), ("+2", '{"n": 1}', "c"), ("+2", "{}", "d")]),
                        (mine, [("+3", "{}", "e")])):
        conn = sqlite3.connect(path)
        with conn:
            conn.executemany("INSERT INTO held_sends (username, channel, tool, recipient, args, preview, "
                             "created_ts) VALUES (?, 'discord', 'send_discord', ?, ?, ?, 7.0)",
                             [("admin" if path == aside else "dana", *send) for send in sends])
        conn.close()
    assert _start() == []
    assert set(_waiting()) == {"mine", "milk", "a", "b", "c", "d", "e"}
    assert scope == get_local_admin_scope_id()


def test_a_send_changed_after_a_stop_does_not_come_twice(h, monkeypatch):
    """Its rows arrived, the old ones could not be deleted, and the person changed the words since.
    MUTATION: compare the arguments although they were changed."""
    import shutil
    aside = _separate_discord_store(h)
    kept = aside.parent / "kept"
    shutil.copytree(aside, kept)
    assert _start() == []
    scope = get_local_admin_scope_id()
    row = next(r for r in messages.held_sends("dana", scope) if r["preview"] == "milk")
    assert messages.revise_held_send(row["id"], "dana", '{"message": "tea"}', "tea", scope)
    shutil.rmtree(aside)
    os.replace(kept, aside)
    former = Config.get("local_admin_former")
    Config.set("local_admin_former", {**former, "admin_done": False})
    assert _start() == []
    assert _waiting() == {"mine": None, "tea": b"the file"}


def test_the_store_of_an_account_called_admin_stays(h):
    """Byte for byte, and also when the account is deleted later.
    MUTATION: do not ask for the accounts' names; do not write down that it was looked at."""
    aside = _separate_discord_store(h)
    h.add_user("admin", "x" * 14)
    before = {p: p.read_bytes() for p in aside.rglob("*") if p.is_file()}
    _start()
    _delete_account(h, "admin")
    _start()
    assert {p: p.read_bytes() for p in aside.rglob("*") if p.is_file()} == before
    assert _waiting() == {"mine": None}


def _discord_task(**meta):
    return SimpleNamespace(session_id="discord_9", source="discord", input_text="hi", task_class="interactive",
                           metadata={"user_scope_id": None, "username": "admin", "discord_author_id": "9", **meta})


def _what_a_discord_turn_reads():
    from vaf.core import headless_runner as runner
    from vaf.core.front_office_profile import front_office_briefing
    from vaf.core.session import SessionManager
    from vaf.core.user_time import resolve_user_timezone
    from vaf.core.vocab import resolve_user_language
    who = runner._task_turn_binding(_discord_task(), SessionManager()).identity
    # The turn that reports a finished helper has the chat only.
    assert runner._session_owner_identity({"username": "admin"}).username == who.username
    assert who.scope is None
    workspace = UserWorkspace(who.username)
    profile = workspace.get_user_identity()
    return {"briefing": "Never quote a price." in front_office_briefing(who.username),
            "name": profile["name"], "messenger": profile["main_messenger"],
            "language": resolve_user_language(None, who.username),
            "zone": str(resolve_user_timezone(who.username)),
            "greets a new person": workspace.is_default_user_identity(profile)}


@pytest.mark.parametrize("name", ["dana", "Dana Miller"])
def test_a_discord_turn_knows_the_owner_before_and_after_the_account(h, name):
    """MUTATION: bind the task's name as it stands; do it for tasks only."""
    from vaf.core.front_office_profile import save_front_office_profile
    save_front_office_profile("admin", briefing="Never quote a price.")
    workspace = UserWorkspace("admin")
    workspace.ensure_exists()
    workspace.save_user_identity({**workspace.get_user_identity(), "name": "Sam", "preferred_language": "de",
                                  "timezone": "Asia/Tokyo", "main_messenger": "telegram"})
    before = _what_a_discord_turn_reads()
    assert before == {"briefing": True, "name": "Sam", "messenger": "telegram", "language": "de",
                      "zone": "Asia/Tokyo", "greets a new person": False}
    _create(h, name)
    assert _what_a_discord_turn_reads() == before


def test_only_the_owners_lane_gets_the_owners_name(h):
    """MUTATION: rename every task that says "admin"; name a task that names nobody."""
    from vaf.core import headless_runner as runner
    from vaf.core.session import SessionManager
    _create(h)
    for scope, name, want in ((REAL, "admin", "admin"), (REAL, "erin", "erin"), (None, "erin", "erin"),
                              (None, None, None), (PLACEHOLDER, "admin", "dana")):
        task = _discord_task(user_scope_id=scope, username=name)
        assert runner._task_turn_binding(task, SessionManager()).identity.username == want


def test_the_discord_tools_read_and_write_where_the_bridge_does(h, monkeypatch):
    """MUTATION: search, or store, under the caller's name."""
    from vaf.core import discord_history, discord_send, messaging_connections
    from vaf.tools import send_discord
    from vaf.tools.find_discord_messages import FindDiscordMessagesTool
    _create(h)
    _discord()
    monkeypatch.setattr(discord_history, "sync_discord_history", lambda: None)
    who = {"username": "dana", "user_scope_id": get_local_admin_scope_id()}
    assert "No Discord messages" not in FindDiscordMessagesTool().run(query="tea", **who)
    monkeypatch.setattr(messaging_connections, "get_discord_user_id", lambda *a: "9")
    monkeypatch.setattr(send_discord, "channel_secret", lambda *a: "token")
    monkeypatch.setattr(discord_send, "send_discord_dm", lambda *a, **k: True)
    send_discord.SendDiscordTool().run(message="milk", **who)
    assert sorted(_discord_found()) == ["milk", "tea"]


@pytest.mark.parametrize("scope,name,finds", [
    (None, "dana", True), (None, "admin", True), ("owner", "dana", True),
    (None, "bob", False), (REAL, "bob", False), (REAL, "admin", False)])
def test_only_the_owner_finds_the_discord_messages(h, monkeypatch, scope, name, finds):
    """MUTATION: ask for the scope only; ask for nothing."""
    from vaf.core import discord_history
    from vaf.tools.find_discord_messages import FindDiscordMessagesTool
    _create(h)
    _discord()
    monkeypatch.setattr(discord_history, "sync_discord_history", lambda: None)
    found = FindDiscordMessagesTool().run(
        query="tea", username=name, user_scope_id=get_local_admin_scope_id() if scope == "owner" else scope)
    assert ("Found 1 " in found) is finds
    assert finds or "belongs to the machine's admin" in found


def test_a_contact_reads_the_general_memory_as_the_owner_set_it(h):
    """On Discord, whose tasks say "admin". MUTATION: read the profile of the task's name; answer
    yes for every turn."""
    from vaf.core import headless_runner as runner
    from vaf.core.front_office_profile import save_front_office_profile
    from vaf.core.session import SessionManager
    _create(h)

    def _reads(**meta):
        task = _discord_task(**meta)
        return runner._reads_general_memory(task, runner._task_turn_binding(task, SessionManager()))
    assert _reads() and not _reads(from_contact=True)
    save_front_office_profile("dana", use_general_memory=True)
    assert _reads(from_contact=True)
    save_front_office_profile("admin", use_general_memory=True)
    save_front_office_profile("dana", use_general_memory=False)
    assert not _reads(from_contact=True)


@pytest.mark.parametrize("folder", ["", "users/admin"])
def test_a_history_file_of_an_older_version_gets_the_name(h, folder):
    """`whatsapp_messages.db`, which no start has opened since. MUTATION: ask for the present file
    only, in the owner's store or in the one under the former name."""
    messages.append_message(username="admin", chat_id=PHONE, body="tea", direction="in", message_id="m1",
                            channel="whatsapp")
    messages.park_held_send("admin", "whatsapp", "send_whatsapp", "{}", preview="milk", chat_id=PHONE)
    old = Platform.data_dir() / folder / "whatsapp_messages.db"
    old.parent.mkdir(parents=True, exist_ok=True)
    os.replace(Platform.data_dir() / "channel_messages.db", old)
    _create(h)
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    for _ in range(2):
        assert _start() == []
        assert [m["body"] for m in messages.get_chat_messages(
            "dana", PHONE, user_scope_id=get_local_admin_scope_id(), channel="whatsapp")] == ["tea"]
        assert [r["preview"] for r in messages.held_sends("dana", get_local_admin_scope_id())] == ["milk"]


def test_a_discord_chat_with_the_owners_scope_is_indexed_where_the_inbox_reads(h):
    """MUTATION: take the owner's name for every channel in `_session_identity`."""
    from vaf.core import channel_history
    from vaf.core.session import Session, SessionManager
    _create(h)
    chat = Session(id="discord_9", name="tea")
    chat.metadata.update(user_scope_id=get_local_admin_scope_id(), username="admin")
    chat.add_message("user", "tea")
    SessionManager().save(chat)
    channel_history._sync_mtime_cache.clear()
    channel_history.sync_channel_history("discord")
    assert [m["body"] for m in messages.get_chat_messages("admin", "9", channel="discord")] == ["tea"]


def test_two_starts_take_turns(h, monkeypatch):
    """MUTATION: claim the names without `machine_lock`."""
    from filelock import FileLock

    from vaf.core import secure_store
    _create(h)
    old = UserWorkspace("admin")
    old.ensure_exists()
    old.save_soul("tea")
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    real = secure_store.machine_lock
    monkeypatch.setattr(secure_store, "machine_lock", lambda p: real(p, timeout=0.1))
    with FileLock(str(Config.APP_DIR / "owner_claim.lock")):
        assert _start() == ["admin"] and _soul_found() == []
    assert _start() == [] and _soul_found() == ["tea"]


def test_the_start_waits_for_the_accounts(h, monkeypatch):
    """MUTATION: treat a directory that does not answer as one without accounts."""
    _profile()
    Config.set("local_admin_username", "dana")
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    assert _start() == ["admin"] and _profile_found() == []


def test_a_name_another_account_has_stays_theirs(h):
    """Also at the start, when the account came later. MUTATION: drop the comparison."""
    h.add_user("bob", "x" * 14)
    Config.set("local_admin_username", "bob")            # an owner called like the account
    _create(h)
    assert local_admin_former(Config.load())["names"] == []

    Config.set("local_admin_former", {"names": ["Bob", "bob"], "placeholder_taken": True})
    folder = Config.APP_DIR / "users" / "bob"
    folder.mkdir(parents=True)
    (folder / "soul.md").write_text("bob's", encoding="utf-8")
    assert _start() == []
    assert (folder / "soul.md").read_text(encoding="utf-8") == "bob's"


def test_a_persona_with_an_emoji_of_ones_own_stays(h):
    """MUTATION: leave the emoji out of `is_default_file`."""
    _persona()
    _create(h)
    workspace = UserWorkspace("dana")
    workspace.save_identity({"name": "Nobel123Red", "emoji": "\N{CAT FACE}", "theme": "technical", "avatar_url": None})
    old = UserWorkspace("admin")
    old.ensure_exists()
    old.save_identity({"name": "old"})
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    _start()
    assert workspace.get_identity()["name"] == "Nobel123Red"


def test_the_owners_own_file_stays(h):
    """Both names have a file: the present one's stays, the old one is left where it is.
    MUTATION: replace whatever is there."""
    _soul()
    _create(h)
    UserWorkspace("dana").save_soul("mine")
    old = UserWorkspace("admin")
    old.ensure_exists()
    old.save_soul("old")
    (old.base_dir / "logs" / "a.log").write_text("a", encoding="utf-8")
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    assert _start() == []
    assert UserWorkspace("dana").get_soul() == "mine" and old.soul_file.read_text() == "old"
    assert (UserWorkspace("dana").logs_dir / "a.log").is_file()


def _earliest(**profile):
    folder = Config.APP_DIR / "users" / "Local Admin"
    folder.mkdir(parents=True)
    (folder / "user_identity.json").write_text(
        json.dumps({"name": "Local Admin", "city": "tea", **profile}), encoding="utf-8")
    return folder / "user_identity.json"


def test_the_name_from_before_admin(h):
    """"Local Admin" was never written down. MUTATION: ask for the recorded names only."""
    _create(h)
    _earliest()
    assert _start() == []
    assert _profile_found() == ["tea"]


def test_the_name_from_before_admin_is_not_forgotten_when_a_step_fails(h, monkeypatch):
    """Its folder is how it is found, and moving that is one of the steps.
    MUTATION: do not write the name down before the first step."""
    _create(h)
    _earliest()
    messages.append_message(username="Local Admin", chat_id="7", body="tea", direction="in", message_id="m1",
                            channel="telegram", user_scope_id=get_local_admin_scope_id())
    with monkeypatch.context() as m:
        m.setattr(messages, "rename_owner", lambda *a: 1 / 0)
        assert _start() == ["Local Admin"]
    assert _profile_found() == ["tea"] and not (Config.APP_DIR / "users" / "Local Admin").exists()
    assert _start() == []
    assert [m["body"] for m in messages.get_chat_messages("dana", "7", user_scope_id=get_local_admin_scope_id(),
                                                          channel="telegram")] == ["tea"]


def test_the_name_from_before_admin_without_any_account(h, caplog):
    """The person never made an account. MUTATION: ask the directory only, which names nobody;
    and never read a name out of settings that were never saved."""
    _earliest()
    assert _start() == []
    assert _profile_found() == ["tea"] and "could be read" not in caplog.text


def test_accounts_that_do_not_answer_are_not_no_accounts(h, monkeypatch, caplog):
    """MUTATION: answer `_no_account_yet` without the keyring, or without the settings."""
    old = _earliest()
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    h.established.append(1)
    _start()
    assert old.is_file() and "could be read" in caplog.text
    h.established.clear()
    for key, value in (("local_admin_former", {"placeholder_taken": True}), ("local_admin_scope_id", REAL)):
        Config.set(key, value)
        _start()
        assert old.is_file()
        Config.set("local_admin_former", None)


def test_an_account_called_like_the_owner_before_keeps_its_files(h):
    """The account was made by an earlier version and is deleted later: its folder is not the
    owner's. MUTATION: do not write `earliest_done` down; look for the folder although it is set."""
    _create(h)
    old = _earliest()
    h.add_user("Local Admin", "x" * 14)
    before = old.read_bytes()
    _start()
    assert old.read_bytes() == before
    _delete_account(h, "Local Admin")
    _start()
    assert old.read_bytes() == before and _profile_found() == []


@pytest.mark.parametrize("name", ["Local Admin", " local admin ", "LOCAL ADMIN"])
def test_nobody_gets_the_name_from_before_admin(h, name):
    """MUTATION: drop the comparison in `create_local_user`; compare the exact text."""
    with pytest.raises(user_admin.UserAdminError) as first:
        _create(h, name)
    _create(h)
    with pytest.raises(user_admin.UserAdminError) as later:
        h.run_db(lambda db: user_admin.create_local_user(db, username=name, password="a-long-test-word-1"))
    assert first.value.code == later.value.code == "username_reserved"


def test_the_briefing_of_an_account_with_the_same_folder_stays(h):
    """The briefing's folder is the name without spaces. MUTATION: move it without a look at the
    other accounts' folders; let `_move_tree` take it."""
    from vaf.core.front_office_profile import load_front_office_profile, profile_path
    _create(h)
    h.add_user("LocalAdmin", "x" * 14)
    h.add_user("ad min", "x" * 14)
    _earliest()
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    for name in ("LocalAdmin", "ad min"):
        profile_path(name).parent.mkdir(parents=True, exist_ok=True)
        profile_path(name).write_text(json.dumps({"briefing": name}), encoding="utf-8")
    assert _start() == [] and _profile_found() == ["tea"]
    for name in ("LocalAdmin", "ad min"):
        assert load_front_office_profile(name)["briefing"] == name
    assert _front_office_found() == []


@pytest.mark.parametrize("name", ["Dana B.", "Who?", "a:b", "jose\u0301"])
def test_a_name_that_is_no_folder_name_stays_on_the_list(h, name, caplog):
    """An owner's name from before names were checked. MUTATION: return nothing for it in
    `_user_folders` or in `_whatsapp`."""
    _soul()
    _link("admin")
    h.add_user(name, "x" * 14, role="admin")
    Config.set("local_admin_username", name)
    Config.set("local_admin_scope_id", str(h.user(name).user_scope_id))
    Config.set("local_admin_former", {"names": ["admin"], "placeholder_taken": True})
    assert _start() == ["admin"] == local_admin_former(Config.load())["names"]
    assert "the files" in caplog.text and "the WhatsApp login" in caplog.text
    assert UserWorkspace("admin").get_soul() == "tea" and whatsapp_auth.whatsapp_auth_exists("admin")


def test_a_former_name_that_is_no_folder_name_stays_on_the_list(h, caplog):
    """MUTATION: skip a source that is no folder name without a word."""
    (Config.APP_DIR / "users" / "Dana B.").mkdir(parents=True)
    Config.set("local_admin_username", "Dana B.")
    Config.set("local_admin_scope_id", REAL)
    _create(h)
    assert _start() == ["Dana B."] and "the files" in caplog.text


# ── the paired phone ────────────────────────────────────────────────────────────────

class _Phone:
    """A connected Veyllo App: what VAF sends it."""
    transport, relay_cid = "direct", None

    def __init__(self, row):
        self.device, self.sent = row, []

    def send_json(self, message):
        self.sent.append(message)
        return True

    def close(self, *_a, **_k):
        self.sent.append("closed")


def test_a_phone_paired_before_the_account_loses_no_message(h, monkeypatch):
    """One message waits until the phone connects again, one comes over the connection it had
    before the account. Measured before: the first was dropped, the second stood under "admin" and its turn
    ran as "admin".
    MUTATION: hand out the name in the device list (`devices._public`); answer from the row the
    phone connected with (`bridge.on_message`)."""
    from vaf.core import task_queue
    from vaf.core.app_link import bridge, devices
    turns = []
    monkeypatch.setattr(task_queue.TaskQueue, "add", lambda self, **k: turns.append(k))
    _device()
    scope = get_local_admin_scope_id()
    phone = _Phone(devices.for_scope(scope)[0])
    assert bridge.deliver(scope, get_local_admin_username(), "waiting")

    _create(h)
    again = _Phone(devices.for_scope(scope)[0])
    bridge.replay(again)
    assert [m["text"] for m in again.sent] == ["waiting"]
    bridge.on_message(phone, {"t": "msg", "id": str(uuid.uuid4()), "text": "from the phone",
                              "chat": devices.chat_session_id(scope)}, [])

    assert phone.sent[-1]["t"] == "ack"
    assert [t["metadata"]["username"] for t in turns] == ["dana"]
    assert {m["body"] for m in messages.get_chat_messages(
        "dana", devices.chat_key(scope), user_scope_id=scope, channel="veyllo_app")} \
        == {"waiting", "from the phone"}


def test_another_accounts_phone_keeps_its_name(h):
    from vaf.core.app_link import devices
    devices.add_device(user_scope_id=REAL, username="erin", spki_sha256="cd" * 32, cert_serial="2",
                       model="m", platform="ios", app_version="1")
    assert devices.for_scope(REAL)[0]["username"] == "erin"


# ── the agent's name ────────────────────────────────────────────────────────────────

def test_the_browser_setup_offers_the_name_the_agent_has(h):
    """A suggestion nobody touched is sent as the answer. The dice asks for a new one, and another
    device learns the name with the code only.
    MUTATION: offer a made-up name first; answer it to a page that did not ask; tell a browser without the code."""
    ask = "/api/auth/needs-setup"
    present = ask + "?present_name=true"
    made_up = h.client(None).get(present).json()["agent_name_suggestion"]
    assert made_up.startswith("Nobel") and not (Config.APP_DIR / "users" / "admin").exists()
    _persona()
    assert h.client(None).get(present).json()["agent_name_suggestion"] == "tea"
    assert h.client(None).get(ask).json()["agent_name_suggestion"].startswith("Nobel")
    stranger = h.client("192.168.1.50")
    assert stranger.get(present).json()["agent_name_suggestion"].startswith("Nobel")
    code = user_admin.first_run_setup_code()
    assert "agent_name_suggestion" not in stranger.post("/api/auth/setup-code", json={"code": "x"}).json()
    assert stranger.post("/api/auth/setup-code", json={"code": code}).json() == {
        "ok": True, "agent_name_suggestion": "tea"}


def test_the_terminal_setup_offers_the_name_the_agent_has(h):
    from vaf.cli.cmd.setup import _ask_agent_name
    _persona()
    assert _ask_agent_name("", interactive=False) == "tea"


def test_two_marks_for_one_chat_keep_the_later_times(h):
    """MUTATION: the old name's mark wins; a message both have is there twice."""
    def _message(name, body):
        messages.append_message(name, PHONE, body, "in", ts=5.0, message_id="m1", user_scope_id=PLACEHOLDER)
    _message("admin", "old")
    _message("dana", "new")
    messages.append_message("admin", PHONE, "only old", "in", ts=6.0, message_id="m2", user_scope_id=PLACEHOLDER)
    messages._upsert_mark("admin", "whatsapp", PHONE, PLACEHOLDER, seen_ts=9.0, done_ts=1.0)
    messages._upsert_mark("dana", "whatsapp", PHONE, PLACEHOLDER, seen_ts=3.0, done_ts=4.0)
    for _ in range(2):
        messages.rename_owner("admin", "dana")
        assert {m["body"] for m in messages.get_chat_messages("dana", PHONE, user_scope_id=PLACEHOLDER)} \
            == {"new", "only old"}
        mark = list(messages.chat_marks("dana", PLACEHOLDER).values())
        assert [(m["seen_ts"], m["done_ts"], m["owner_asked_ts"]) for m in mark] == [(9.0, 4.0, None)]
        assert messages.get_chat_messages("admin", PHONE, user_scope_id=PLACEHOLDER) == []


# ── the WhatsApp login ──────────────────────────────────────────────────────────────

def test_the_browser_setup_stops_the_bridge_moves_the_login_and_starts_it(h, monkeypatch):
    """MUTATION: move in `create_first_admin`; move before the stop; no start afterwards."""
    from vaf.api import whatsapp_bridge as wa
    login = _link("admin")
    steps = []

    class Thread:
        alive = True

        def is_alive(self):
            return self.alive

        def join(self, timeout=None):
            steps.append(("ended", login.is_dir()))
            self.alive = False
    monkeypatch.setattr(wa, "_bridge_thread", Thread())
    monkeypatch.setattr(wa, "stop_bridge", lambda: steps.append(("stop", login.is_dir())))
    monkeypatch.setattr(wa, "start_bridge", lambda: steps.append(("start", login.is_dir())) or True)

    r = h.client(None).post("/api/auth/bootstrap", json={"username": "dana", "password": "a-long-test-word-1"})

    assert r.status_code == 200, r.text
    assert steps == [("stop", True), ("ended", True), ("start", False)]
    assert whatsapp_auth.whatsapp_auth_exists("dana")
    assert local_admin_former(Config.load())["names"] == []


def test_no_step_of_the_move_asks_for_the_lock_it_runs_under(h, monkeypatch):
    """`run_while_stopped` holds a lock that cannot be taken twice: a step that asked for it would
    never end. MUTATION: ask `login_in_use` in `_whatsapp`."""
    from vaf.api import whatsapp_bridge as wa
    _everything()
    login = whatsapp_auth.get_whatsapp_auth_dir("admin")
    _create(h)
    begun = login.parent.parent / "dana" / "whatsapp"
    begun.mkdir(parents=True, exist_ok=True)
    (begun / "half.json").write_bytes(b"{}")
    real, twice = wa._spawned_nodes_lock, []

    class Lock:
        def __enter__(self):
            if real.locked():
                twice.append(1)
                raise RuntimeError("taken twice")
            real.acquire()

        def __exit__(self, *a):
            real.release()
    monkeypatch.setattr(wa, "_spawned_nodes_lock", Lock())
    left = []
    assert wa.run_while_stopped(lambda: left.append(owner_claim.claim_names(move_login=True)), [login])
    assert left == [[]] and not twice
    assert whatsapp_auth.whatsapp_auth_exists("dana") and _all_found()


@pytest.mark.parametrize("why", ["bridge", "link"])
def test_a_login_in_use_waits_for_the_next_start(h, monkeypatch, why):
    """A bridge that does not end, or a QR link that runs on the folder. The account is made.
    MUTATION: go on when the bridge did not end; do not ask `login_in_use`."""
    from vaf.api import whatsapp_bridge as wa
    _link("admin")
    monkeypatch.setattr(wa, "start_bridge", lambda: pytest.fail("a second bridge"))
    if why == "bridge":
        monkeypatch.setattr(wa, "_stop_and_wait", lambda: False)
    else:
        monkeypatch.setattr(wa, "_login_taken", lambda login: "/admin/" in Path(login[0]).as_posix())
    r = h.client(None).post("/api/auth/bootstrap", json={"username": "dana", "password": "a-long-test-word-1"})
    assert r.status_code == 200, r.text
    assert whatsapp_auth.whatsapp_auth_exists("admin") and local_admin_former(Config.load())["names"] == ["admin"]
    assert _start() == [] and whatsapp_auth.whatsapp_auth_exists("dana")


def test_every_former_name_is_asked_before_a_login_moves(h, monkeypatch):
    """The owner was called "admin" and "bob" before, and a QR link runs for bob only.
    MUTATION: ask for the first login only."""
    from vaf.api import auth_routes
    from vaf.api import whatsapp_bridge as wa
    _link("admin", "1")
    _link("bob", "2")
    _create(h)
    Config.set("local_admin_former", {"names": ["admin", "bob"], "placeholder_taken": True})
    monkeypatch.setattr(wa, "_login_taken", lambda login: "/bob/" in Path(login[0]).as_posix())
    auth_routes._bring_whatsapp_along()
    assert whatsapp_auth.whatsapp_auth_exists("admin") and whatsapp_auth.whatsapp_auth_exists("bob")
    assert local_admin_former(Config.load())["names"] == ["admin", "bob"]


def test_no_link_starts_while_a_login_moves(h, monkeypatch, tmp_path):
    """MUTATION: call `work` outside `_spawned_nodes_lock`."""
    from vaf.api import whatsapp_bridge as wa
    login, order = _link("admin"), []
    monkeypatch.setattr(wa.subprocess, "Popen", lambda *a, **k: order.append("a link starts") or SimpleNamespace(
        poll=lambda: 0))
    link = threading.Thread(target=lambda: wa.spawn_node_bridge("node", tmp_path / "wa.js", login), daemon=True)

    def _work():
        link.start()
        link.join(0.5)
        order.append("moved")
    assert wa.run_while_stopped(_work, [login])
    link.join(10)
    assert order == ["moved", "a link starts"]


@pytest.mark.parametrize("when", ["while the login moves", "while the bridge starts"])
def test_a_stop_during_the_move_stays(h, monkeypatch, when):
    """MUTATION: start whatever happened meanwhile; do not look again after the start."""
    from vaf.api import whatsapp_bridge as wa
    runs = [True]
    # What a stop leaves set is the module's, and later tests would find the bridge stopping.
    monkeypatch.setattr(wa, "_bridge_stop", threading.Event())
    monkeypatch.setattr(wa, "_whole_stops", 0)
    monkeypatch.setattr(wa, "_outgoing_queue", None)
    monkeypatch.setattr(wa, "is_bridge_running", lambda: runs[0])
    monkeypatch.setattr(wa, "_stop_and_wait", lambda: runs.__setitem__(0, False) or True)
    monkeypatch.setattr(wa, "_write_bridge_state", lambda on: runs.__setitem__(0, on))

    def _start_bridge():
        if when == "while the bridge starts":
            wa.stop_bridge()
        runs[0] = True
        return True
    monkeypatch.setattr(wa, "start_bridge", _start_bridge)
    work = wa.stop_bridge if when == "while the login moves" else (lambda: None)
    assert wa.run_while_stopped(work, []) and runs == [False]
    assert wa.run_while_stopped(lambda: None, []) and runs == [False], "it did not run before"


def test_the_terminal_leaves_the_login_alone(h):
    """`vaf setup` and the terminal app may run beside a service. MUTATION: move it always."""
    _link("admin")
    (Config.APP_DIR / "users" / "admin" / "whatsapp.before-7").mkdir()
    _create(h)
    assert owner_claim.claim_names() == ["admin"]
    assert whatsapp_auth.whatsapp_auth_exists("admin")
    assert _start() == [] and not (Config.APP_DIR / "users" / "admin").exists()
    assert (Config.APP_DIR / "users" / "dana" / "whatsapp.before-7").is_dir()


def test_a_login_linked_anew_stays(h):
    """MUTATION: replace the present name's login."""
    _link("admin", "1")
    _create(h)
    _link("dana", "2")
    _start()
    assert whatsapp_auth._linked_id(whatsapp_auth.get_whatsapp_auth_dir("dana")) == "2"
    assert whatsapp_auth._linked_id(whatsapp_auth.get_whatsapp_auth_dir("admin")) == "1"


# ── who calls it ────────────────────────────────────────────────────────────────────

def test_the_web_start_moves_everything_before_the_bridges(h, monkeypatch):
    """The terminal app's start is pinned in tests/test_tui_boot_bridge.py.
    MUTATION: drop the call from `_run_one_time_repairs`."""
    import asyncio

    import vaf.core.at_rest_migration as at_rest
    import vaf.harness.web_interface as web_interface
    import vaf.harness.web_server as ws
    import vaf.memory.reembed as reembed
    _everything()
    Config.set("local_admin_username", "dana")
    Config.set("local_admin_former", {"names": ["admin"]})
    h.add_user("bob", "x" * 14)
    monkeypatch.setattr(ws, "_legacy_claim_done", False)
    monkeypatch.setattr(at_rest, "run_once", lambda: None)
    monkeypatch.setattr(reembed, "ensure_embedding_model_current", lambda: None)
    monkeypatch.setattr(web_interface, "start_maintenance_broadcast", lambda: None)
    asyncio.run(ws._run_one_time_repairs())
    assert _all_found()
    source = inspect.getsource(ws._lifespan)
    assert source.index("_run_one_time_repairs()") < source.index("_start_process_services()")


def test_a_database_that_boots_later_is_asked_again(h, monkeypatch):
    """The database starts beside the server, often after it. MUTATION: do not claim again when
    `_init_auth_db`'s second lane got through."""
    import asyncio

    import vaf.auth.database as database
    import vaf.harness.web_server as ws
    from vaf.api import whatsapp_bridge as wa
    from vaf.auth.permissions import list_accounts
    from vaf.core.session import SessionManager
    _everything()
    h.add_user("dana", "x" * 14, role="admin")
    scope = h.user("dana").user_scope_id
    Config.set("local_admin_username", "dana")
    Config.set("local_admin_scope_id", str(scope))
    Config.set("local_admin_former", {"names": ["admin"]})
    up = []
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: list_accounts() if up else [])
    monkeypatch.setattr(ws, "session_mgr", SessionManager())
    monkeypatch.setattr(ws, "_auth_db_init_task", None)
    monkeypatch.setattr(wa, "_stop_and_wait", lambda: True)

    async def _refused():
        raise ConnectionRefusedError

    async def _later():
        await asyncio.sleep(0)
        up.append(1)
        return True
    monkeypatch.setattr(database, "init_auth_db", _refused)
    monkeypatch.setattr(database, "init_auth_db_with_retry", _later)

    async def _boot():
        await ws._claim_for_the_owner(move_login=True)
        assert _chat_found() == [] and _profile_found() == []
        await ws._init_auth_db(spawn_retry=True)
        await ws._auth_db_init_task
    asyncio.run(_boot())
    assert _chat_found() == ["tea"] and _profile_found() == ["tea"]
    assert whatsapp_auth.whatsapp_auth_exists("dana")


def test_the_planner_asks_who_the_owner_was(h, monkeypatch):
    """The planner merges the owner's earlier folders into the present one and asks
    `claimable_owner_scopes` which those are: with the placeholder constant alone it hands a
    former owner's notes to the next one. MUTATION: put the constant back into its `_locate`."""
    from vaf.core import automation_planner, tool_dispatch
    monkeypatch.setattr(tool_dispatch, "resolve_account_directory", lambda: [{"user_scope_id": REAL}])
    automation_planner.add_note(PLACEHOLDER, "the first owner's")
    Config.set("local_admin_scope_id", REAL)
    Config.set("local_admin_former", {"placeholder_taken": True})
    assert automation_planner.list_notes(REAL) == []
    Config.set("local_admin_former", None)
    assert [n["content"] for n in automation_planner.list_notes(REAL)] == ["the first owner's"]
