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
import time
import uuid
from datetime import datetime, timedelta

import pytest

from auth_harness import Harness
from vaf.auth import account_seal, user_admin
from vaf.auth.user_workspace import UserWorkspace
from vaf.core import channel_message_store as messages
from vaf.core import owner_claim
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
    (_front_office, _front_office_found), (_history, _history_found), (_held, _held_found),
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
    assert local_admin_former(Config.load()) == {"names": [], "scopes": [], "placeholder_taken": True}
    before = _files()
    assert _start() == [] and _files() == before, "a second run changed something"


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
    assert former == {"names": [], "scopes": [], "placeholder_taken": True}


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


def test_the_start_waits_for_the_accounts(h, monkeypatch):
    """MUTATION: treat a directory that does not answer as one without accounts."""
    _profile()
    Config.set("local_admin_username", "dana")
    Config.set("local_admin_former", {"names": ["admin"]})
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


def test_the_name_from_before_admin(h):
    """"Local Admin" was never written down. MUTATION: ask for the recorded names only."""
    _create(h)
    (Config.APP_DIR / "users" / "Local Admin").mkdir()
    (Config.APP_DIR / "users" / "Local Admin" / "user_identity.json").write_text(
        json.dumps({"name": "Local Admin", "city": "tea"}), encoding="utf-8")
    assert _start() == []
    assert _profile_found() == ["tea"]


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
        monkeypatch.setattr(wa, "login_in_use", lambda path: path.parent.name == "admin")
    r = h.client(None).post("/api/auth/bootstrap", json={"username": "dana", "password": "a-long-test-word-1"})
    assert r.status_code == 200, r.text
    assert whatsapp_auth.whatsapp_auth_exists("admin") and local_admin_former(Config.load())["names"] == ["admin"]
    assert _start() == [] and whatsapp_auth.whatsapp_auth_exists("dana")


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


def test_the_planner_asks_who_the_owner_was(h):
    """A planner that merges the owner's earlier folders into the present one must ask
    `former_owner_scopes`: with the placeholder constant alone it hands a former owner's notes to
    the next one. MUTATION: put the constant back into its `_locate`."""
    from vaf.core import automation_planner
    if not hasattr(automation_planner, "_locate"):
        pytest.skip("this planner looks into one folder only and merges nothing")
    automation_planner.add_note(PLACEHOLDER, "the first owner's")
    Config.set("local_admin_scope_id", REAL)
    Config.set("local_admin_former", {"placeholder_taken": True})
    assert automation_planner.list_notes(REAL) == []
    Config.set("local_admin_former", None)
    assert [n["content"] for n in automation_planner.list_notes(REAL)] == ["the first owner's"]
