# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What the machine owner has under an earlier scope is found under the present one
(vaf/auth/owner_data.py), in every store vaf/core/data_stores.py says an account has entries in.

`FOUND` fills a store through its own functions, as the owner of that moment, and reads it through
its own functions as the owner of this one. `_an_account_came` is the change an older version made:
the account's scope and name in the settings, and nothing else.

The scratch home, the keyring and the routes are the ones of tests/test_account_end.py; Docker and
the memory database are stand-ins.
"""
import json
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from test_account_data import house  # noqa: F401
from test_account_end import _edit_config, world  # noqa: F401
from vaf.auth import owner_data
from vaf.core import containers, data_stores
from vaf.core import email_accounts as _bound_before_a_test_replaces_its_names  # noqa: F401
from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID as PLACEHOLDER
from vaf.core.config import Config, get_local_admin_scope_id, get_local_admin_username
from vaf.core.platform import Platform

PHONE = "49170000001"


@pytest.fixture
def owner(house, monkeypatch):                                                  # noqa: F811
    """A machine whose owner works without an account, and an ordinary account beside them."""
    import gc
    gc.freeze()                                         # `_close_databases` looks at this test's only
    yield from _the_owner(house, monkeypatch)
    gc.unfreeze()


def _close_databases():
    """A store closes its file when it is collected, and only then the write-ahead log goes in."""
    import gc
    gc.collect()


def _the_owner(house, monkeypatch):
    monkeypatch.setenv("HOME", str(house.home))
    monkeypatch.setenv("USERPROFILE", str(house.home))
    assert Path.home() == house.home
    _edit_config(lambda c: [c.pop(k, None) for k in
                            ("local_admin_scope_id", "local_admin_username", "local_admin_former")])
    assert (_me(), get_local_admin_username()) == (PLACEHOLDER, "admin")
    house.asked = []
    monkeypatch.setattr(owner_data, "_in_background", lambda work: work())
    monkeypatch.setattr(owner_data, "_claim_memories", lambda old, new: house.asked.append((old, new)))

    def refuse(*a, **k):
        raise AssertionError("something went out")
    from vaf.core import messaging_connections as mc
    for name in ("send_to_main_messenger", "send_to_channel"):
        monkeypatch.setattr(mc, name, refuse, raising=False)
    import smtplib
    monkeypatch.setattr(smtplib.SMTP, "connect", refuse)
    yield house


def _me():
    return get_local_admin_scope_id()


def _an_account_came(w, name="dana"):
    _edit_config(lambda c: c.update(local_admin_username=name, local_admin_scope_id=w.scope(name)))


# ── one entry in every store, and what its own functions find ───────────────────────

def _automation(w, text):
    from vaf.core.automation import AutomationManager, AutomationTask
    AutomationManager(user_scope_id=_me()).create(
        AutomationTask(name=text, prompt=text, user_scope_id=_me(), frequency="daily", time="23:59"))


def _automation_found(w):
    from vaf.core.automation import AutomationManager
    from vaf.core.revocation import account_stands
    return [t.name for t in AutomationManager(user_scope_id=_me()).list()
            if t.enabled and account_stands(t.user_scope_id)]


def _reminder(w, text, days=2):
    from vaf.core.reminders import create_reminder
    due = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M")
    assert create_reminder(_me(), get_local_admin_username(), text, due)["ok"]


def _reminder_found(w):
    from vaf.core.reminders import list_reminders
    return [r["message"] for r in list_reminders(_me()) if r["user_scope_id"] == _me()]


def _event(w, text):
    from vaf.core.calendar_store import CalendarStore
    CalendarStore(_me()).add_event(title=text, start_ts=time.time() + 9000)


def _event_found(w):
    from vaf.core.calendar_store import CalendarStore
    now = time.time()
    return [e["title"] for e in CalendarStore(_me()).list_events(now, now + 99999)]


def _mail(w, text):
    from vaf.mail.store import MailStore
    store = MailStore(_me())
    pk = store.upsert_account("me@example.com", "imap", "me@example.com")
    store.open_case(pk, text)
    store.record_sent_id(pk, f"<{text}@example.com>")


def _mail_found(w):
    from vaf.mail.store import MailStore
    store = MailStore(_me())
    pk = store.account_pk("me@example.com")
    return [] if pk is None else [c["case_id"] for c in store.list_cases(pk)
                                  if store.is_sent_id(pk, f"<{c['case_id']}@example.com>")]


def _contact(w, text):
    from vaf.core.contacts_store import create_contact
    create_contact(text, get_local_admin_username(), user_scope_id=_me(), whatsapp_phone="+49170555")


def _contact_found(w):
    from vaf.core.contacts_store import list_contacts
    return [c["name"] for c in list_contacts(get_local_admin_username(), _me())]


def _request(w, text):
    from vaf.core.thinking_requests import add_request
    add_request(_me(), text, run_seq=1)


def _request_found(w):
    from vaf.core.thinking_requests import list_requests
    return [r["question"] for r in list_requests(_me())]


def _suggestion(w, text):
    from vaf.core.thinking_suggestions import add_suggestion
    add_suggestion(_me(), "proactive_help", text)


def _suggestion_found(w):
    from vaf.core.thinking_suggestions import list_suggestions
    return [s["suggestion"] for s in list_suggestions(_me())]


def _bundle(w, text):
    from vaf.core import handoff_bundle
    handoff_bundle.create(_me(), history=[], question=text)


def _bundle_found(w):
    from vaf.core import handoff_bundle
    return [b["question"] for b in handoff_bundle.list_bundles(_me())]


def _plan(w, text):
    from vaf.core.automation_planner import add_note
    add_note(_me(), text)


def _plan_found(w):
    from vaf.core.automation_planner import list_notes
    return [n["content"] for n in list_notes(_me())]


def _run_log(w):
    from vaf.core.thinking_mode import _key
    return w.vaf / "thinking_mode_logs" / _key(_me())


def _run(w, text):
    _run_log(w).mkdir(parents=True, exist_ok=True)
    (_run_log(w) / f"{text}.json").write_text("{}", "utf-8")


def _run_found(w):
    return [p.stem for p in _run_log(w).glob("*.json")]


def _thought(w, text):
    from vaf.core.thinking_mode import _key
    from vaf.core.thinking_notes import add_note
    add_note(_key(_me()), text)


def _thought_found(w):
    from vaf.core.thinking_mode import _key
    from vaf.core.thinking_notes import get_notes
    return [n["note"] for n in get_notes(_key(_me()))]


def _workspace(w, text):
    from vaf.core.thinking_workspace import create_task
    create_task(_me(), text, "automation")


def _workspace_found(w):
    from vaf.core.thinking_workspace import list_tasks
    return [t["title"] for t in list_tasks(_me())]


def _notice(w, text):
    from vaf.core.user_notifications import append_notification
    append_notification(_me(), kind="automation", title=text)


def _notice_found(w):
    from vaf.core.user_notifications import get_notifications
    return [n["title"] for n in get_notifications(_me())]


def _device(w, text):
    from vaf.core.app_link import devices
    devices.add_device(user_scope_id=_me(), username=get_local_admin_username(),
                       spki_sha256=uuid.uuid4().hex * 2, cert_serial="1", model=text,
                       platform="android", app_version="1")


def _device_found(w):
    from vaf.core.app_link import devices
    return [d["model"] for d in devices.for_scope(_me())]


def _browser(w, text):
    from vaf.core.browser_interactive import browser_storage_state_path
    Path(browser_storage_state_path(_me(), text)).write_text("{}", "utf-8")


def _browser_found(w):
    from vaf.core.browser_interactive import browser_storage_state_path
    return [p.stem for p in Path(browser_storage_state_path(_me())).parent.glob("*.json")]


def _voice(w, text):
    import numpy as np
    from vaf.core import speaker_id
    speaker_id._save_profile(_me(), text, np.ones(4), 9, 3)


def _voice_found(w):
    from vaf.core import speaker_id
    profile = speaker_id.load_profile(_me())
    return [profile["meta"]["display_name"]] if profile else []


def _skill(w, text):
    from vaf.core import skills_registry
    skills_registry.register_skill(text, "admin", shared_with=[_me()], owner_scope_id=_me())


def _skill_found(w):
    from vaf.core import skills_registry
    manifest = skills_registry.load_manifest()["skills"]
    return [s for s in skills_registry.get_visible_skill_ids_for_user(_me())
            if manifest.get(s, {}).get("owner_scope_id") == _me()]


def _tool(w, text):
    from vaf.core import custom_tools_registry
    custom_tools_registry.register_tool(text, f"{text}.py", "admin", shared_with=[_me()])


def _tool_found(w):
    from vaf.core import custom_tools_registry
    return custom_tools_registry.get_visible_tool_names_for_user(_me())


def _room(w, text):
    from vaf.core.a2a.room import Room
    room = Room.create(owner_scope=_me(), topic=text)
    (room.workspace_dir(create=True) / f"{text}.md").write_text(text, "utf-8")


def _room_found(w):
    from vaf.core.a2a.room import Room, list_rooms
    rooms = [Room.open(r) for r in list_rooms()]
    return [r.manifest["topic"] for r in rooms if r.manifest["owner_scope"] == _me()
            and (r.workspace_dir() / f"{r.manifest['topic']}.md").is_file()]


def _environment(w, text):
    mark, env = containers.scope_hash(_me()), uuid.uuid4().hex[:8]
    w.docker.containers[f"vaf-env-{mark}-{env}"] = {"owner": mark, "id": env}
    folder = w.vaf / "environments"
    folder.mkdir(exist_ok=True)
    (folder / f"{env}.json").write_text(json.dumps({"id": env, "owner": mark, "name": text}), "utf-8")


def _environment_found(w):
    from vaf.core.environments import get_environment_manager
    manager = get_environment_manager()
    return [manager.get(_me(), e.id).name for e in manager.list(_me())]


def _sign_in(w, text):
    from vaf.core import mcp_oauth, mcp_secrets
    mcp_secrets.set_oauth_record(text, mcp_oauth.account_key(_me()), {"tokens": text})


def _sign_in_found(w):
    from vaf.core import data_keyring, mcp_oauth, mcp_secrets
    names = {n.split(".oauth.")[0] for n in data_keyring.data_secret_names("") if ".oauth." in n}
    out = [mcp_secrets.oauth_record(n.split(".")[-1], mcp_oauth.account_key(_me())) for n in names]
    return [r["tokens"] for r in out if r]


def _address(w, text):
    from vaf.core import messaging_connections as mc
    data = mc._load_endpoints()
    data["by_scope"][_me()] = text
    data["whatsapp_by_scope"][_me()] = text
    mc._save_endpoints(data)


def _address_found(w):
    from vaf.core import messaging_connections as mc
    data = mc._load_endpoints()
    return [data["by_scope"][_me()]] if _me() in data["by_scope"] and _me() in data["whatsapp_by_scope"] else []


def _telegram_pairing(w, text):
    from vaf.core import messaging_connections as mc
    number = str(sum(text.encode()))
    _edit_config(lambda c: c.update(telegram_config={"enabled": True, "whitelist": [
        *(c.get("telegram_config") or {}).get("whitelist", []),
        {"telegram_user_id": number, "user_scope_id": _me(), "vaf_username": get_local_admin_username(),
         "label": text}]}))
    assert number in mc.telegram_paired_ids(_me(), get_local_admin_username())


def _telegram_pairing_found(w):
    from vaf.core import messaging_connections as mc
    paired = mc.telegram_paired_ids(_me(), get_local_admin_username())
    return [e["label"] for e in Config.load()["telegram_config"]["whitelist"]
            if e["telegram_user_id"] in paired]


def _whatsapp_number(w, text):
    _edit_config(lambda c: c.update(whatsapp_config={"whitelist": [
        *(c.get("whatsapp_config") or {}).get("whitelist", []),
        {"phone_number": "+4917" + str(sum(text.encode())), "user_scope_id": _me(),
         "vaf_username": get_local_admin_username(), "label": text}]}))


def _whatsapp_number_found(w):
    from vaf.core import messaging_connections as mc
    return [e["label"] for e in mc.whatsapp_owner_entries()
            if mc.entry_belongs_to(e, get_local_admin_username(), _me())]


def _auto_speak(w, text):
    _edit_config(lambda c: Config.set_own_auto_speak(c, _me(), True))


def _auto_speak_found(w):
    return ["tea"] if Config.own_auto_speak(Config.load(), _me()) else []


def _switch(w, text):
    _edit_config(lambda c: Config.set_own_channel_switch(c, _me(), "telegram", True))


def _switch_found(w):
    return ["tea"] if Config.load()["connection_enabled_by_scope"].get(_me()) else []


def _lid(w, text):
    _edit_config(lambda c: c.update(whatsapp_config={
        **(c.get("whatsapp_config") or {}), "lid_to_e164_by_scope": {_me(): {"7": text}}}))


def _lid_found(w):
    return list(Config.load()["whatsapp_config"]["lid_to_e164_by_scope"].get(_me(), {}).values())


def _mail_list(w, text):
    from vaf.core import email_accounts as ea
    old = ea.get_email_config(get_local_admin_username(), _me()).get("accounts") or []
    ea.save_email_config({"accounts": [*old, {"account_id": f"{text}@example.com", "email": text}]},
                         get_local_admin_username(), _me())


def _mail_list_found(w):
    from vaf.core import email_accounts as ea
    return [a["email"] for a in ea.get_email_config(get_local_admin_username(), _me())["accounts"]]


def _trusted(w, text):
    from vaf.core import trust
    trust.set_tool_policy(text, "allow", _me())


def _trusted_found(w):
    from vaf.core import trust
    return [t for t in ("tea", "milk") if trust.get_tool_policy(t, _me()) == "allow"]


def _secret(w, text):
    from vaf.core import user_secrets
    user_secrets.set_secret(text.upper() + "_KEY", "x", user_scope_id=_me())


def _secret_found(w):
    from vaf.core import user_secrets
    return [n.split("_")[0].lower() for n in user_secrets.names(user_scope_id=_me())]


def _chat(w, text):
    from vaf.core.session import Session, SessionManager
    chat = Session(id=f"cedar-{text}", name=text)
    chat.metadata["user_scope_id"] = _me()
    chat.add_message("user", text)
    SessionManager().save(chat)


def _chat_found(w):
    from vaf.core.session import SessionManager
    return [c["name"] for c in SessionManager().list_owned(user_scope_id=_me())]


def _ledger(w, text):
    from vaf.core.learn_ledger import LearnLedger
    LearnLedger(doc_tag=text, source_path=f"/books/{text}.pdf", content_sha256="", user_scope_id=_me(),
                session_id="", total_pages=9, batch_pages=3, total_batches=3).save()


def _ledger_found(w):
    from vaf.core.learn_ledger import LearnLedger
    return [t for t in LearnLedger.tags_of(_me()) if LearnLedger.load(t, _me())]


def _spent(w, text):
    from vaf.core.cost import _ledger_path
    path = _ledger_path(_me())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"label": text}), "utf-8")


def _spent_found(w):
    from vaf.core.cost import _ledger_path
    path = _ledger_path(_me())
    return [json.loads(path.read_text("utf-8"))["label"]] if path.exists() else []


def _tag(w, text):
    from vaf.memory import tag_links
    tag_links.add_link(text, "work", _me())


def _tag_found(w):
    from vaf.memory import tag_links
    return [a for a, b in tag_links.list_links(_me())]


def _by_name(name):
    import test_first_admin_keeps_data as kept
    fill, found = kept.STORES[name]
    return (lambda w, text: fill()), (lambda w: found())


FOUND = {k: v for k, v in {
    name[1:]: (fill, globals().get(name + "_found")) for name, fill in list(globals().items())
    if name.startswith("_") and callable(fill)}.items() if v[1]}
FOUND.update({n: _by_name(n) for n in ("profile", "persona", "soul", "front_office", "history",
                                        "telegram", "discord", "held", "github")})




def _start(**kw):
    """The claim as the web start calls it."""
    return owner_data.claim_owner_data(**{"move_login": True, **kw})


def _files(w):
    _close_databases()
    return {str(p): p.read_bytes() for p in sorted(w.home.rglob("*"))
            if p.is_file() and not p.name.endswith((".lock", ".db-wal", ".db-shm"))}


@pytest.mark.parametrize("store", FOUND)
def test_what_was_there_is_found_after_one_start(owner, store):
    """And the next start changes no file. MUTATION: take the store out of `CLAIMS`; give its
    entry a reason in place of the function."""
    fill, found = FOUND[store]
    fill(owner, "tea")
    assert found(owner) == ["tea"], "PRECONDITION"
    _an_account_came(owner)
    _start()
    assert found(owner) == ["tea"]
    before = _files(owner)
    _start()
    assert _files(owner) == before, "a second start changed something"
    assert found(owner) == ["tea"]


def test_every_store_of_an_account_has_its_answer():
    """A store that says an account has entries in it says here what the owner's earlier ones need.
    MUTATION: add a row to `STORES`, or take one out of `CLAIMS`."""
    rows = {(s.root, s.pattern): s.account for s in data_stores.STORES}
    rows.update({("external", name): account for name, _what, account in data_stores.EXTERNAL})
    need = {key for key, account in rows.items() if account in ("scope", "name", "rows", "chats", "access")}
    assert need - set(owner_data.CLAIMS) == set(), "a new store: say in owner_data.CLAIMS what it needs"
    assert set(owner_data.CLAIMS) - need == set(), "no such store any more"
    assert all(callable(c) or len(c) > 10 for c in owner_data.CLAIMS.values())


# The stores that hold one thing, where the present owner's stays. The others hold both.
ONE_THING = {"voice", "address", "auto_speak", "switch", "lid", "spent"}


@pytest.mark.parametrize("store", [s for s in FOUND if s not in (
    "profile", "persona", "soul", "front_office", "history", "telegram", "discord", "held", "github",
    "auto_speak", "switch")])
def test_with_something_on_both_sides_nothing_is_lost(owner, store):
    """MUTATION: let the earlier entry win; write the earlier list over the present one."""
    fill, found = FOUND[store]
    fill(owner, "tea")
    _an_account_came(owner)
    fill(owner, "milk")
    assert "milk" in found(owner), "PRECONDITION"
    _start()
    _start()
    assert sorted(found(owner)) == (["milk"] if store in ONE_THING else ["milk", "tea"])


class Stopped(BaseException):
    """The process ends here; no `except Exception` sees it."""


def _steps(monkeypatch, stop_at, error, after):
    """Count what changes the disk, and end at the `stop_at`-th."""
    import os
    import sqlite3
    seen = []

    def wrap(real):
        def step(*a, **k):
            if str(a[0]).endswith(".lock"):             # the system lets go of a lock by itself
                return real(*a, **k)
            seen.append((real.__name__, a[:1]))
            due = len(seen) == stop_at
            if due and not after:
                raise error("stopped")
            out = real(*a, **k)
            if due:
                raise error("stopped")
            return out
        return step
    for name in ("replace", "unlink", "rename", "rmdir"):
        monkeypatch.setattr(os, name, wrap(getattr(os, name)))
    for name in ("unlink", "rename", "replace", "rmdir"):
        monkeypatch.setattr(Path, name, wrap(getattr(Path, name)))

    real_connect = sqlite3.connect

    class Conn(sqlite3.Connection):
        def execute(self, sql, *a):
            if sql.lstrip()[:6].upper() in ("INSERT", "UPDATE", "DELETE"):
                return wrap(super().execute)(sql, *a)
            return super().execute(sql, *a)

        def backup(self, *a, **k):
            return wrap(super().backup)(*a, **k)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real_connect(*a, **{"factory": Conn, **k}))
    return seen


SCOPED = ("automation", "reminder", "event", "mail", "request", "suggestion", "bundle", "device",
          "browser", "voice", "skill", "tool", "room", "sign_in", "address", "telegram_pairing",
          "whatsapp_number", "lid", "ledger", "chat")


@pytest.mark.parametrize("how", ["before", "after", "disk full"])
@pytest.mark.parametrize("store", SCOPED)
def test_a_stop_at_any_step_and_the_next_start_finishes(owner, monkeypatch, store, how):
    """Nothing is missing and nothing is there twice. MUTATION: remove the source before the target
    is written; give an entry that is repeated a new id."""
    import shutil
    fill, found = FOUND[store]
    fill(owner, "tea")
    _an_account_came(owner)
    fill(owner, "milk")
    kept = owner.home.parent / "kept"
    shutil.copytree(owner.home, kept)
    _start()
    whole = sorted(found(owner))
    assert "milk" in whole

    n = 0
    while True:
        n += 1
        shutil.rmtree(owner.home, ignore_errors=True)
        assert not owner.home.exists()
        shutil.copytree(kept, owner.home)
        _forget_what_was_read()
        with monkeypatch.context() as m:
            seen = _steps(m, n, OSError if how == "disk full" else Stopped, after=how == "after")
            try:
                _start()                                # an `OSError` never comes out
            except Stopped:
                pass
        reached = len(seen) >= n
        _forget_what_was_read()
        assert "milk" in found(owner), (n, "the present entry was lost in between")
        _start()
        assert sorted(found(owner)) == whole, n
        before = _files(owner)
        _start()
        assert _files(owner) == before, n
        if not reached:
            break
    assert n > 1, "no step was seen"


def test_a_voice_cut_off_between_its_files_comes_whole(owner, monkeypatch):
    """MUTATION: move the file that makes it a profile first."""
    import os
    _voice(owner, "tea")
    folder = owner.home / ".vaf" / "speaker_profiles"
    scope = _me()
    files = {"enroll_centroid.npy", "adaptive.npy"}
    for name in files:
        (folder / scope / name).write_bytes(b"x")
    _an_account_came(owner)
    with monkeypatch.context() as m:
        real, moved = os.replace, []

        def once(a, b):
            if "speaker_profiles" in str(a):
                if moved:
                    raise Stopped("stopped")
                moved.append(a)
            return real(a, b)
        m.setattr(os, "replace", once)
        with pytest.raises(Stopped):
            _start()
    _start()
    assert _voice_found(owner) == ["tea"]
    assert files <= {p.name for p in (folder / _me()).iterdir()}


def test_a_reminder_shown_before_the_start_finished_is_not_taken_over_again(owner, monkeypatch):
    """The start was cut off after the owner's file was written, and the reminder was shown since.
    MUTATION: take every reminder of the earlier file."""
    from vaf.core import reminders
    _reminder(owner, "tea")
    earlier = owner.home / ".vaf" / "reminders" / f"{_me()}.json"
    kept = earlier.read_bytes()
    _an_account_came(owner)
    _start()
    items = reminders._load(_me())
    items[0]["status"] = "fired"
    reminders._save(_me(), items)
    assert not earlier.exists()
    earlier.write_bytes(kept)
    _start()
    assert [r["status"] for r in reminders._load(_me())] == ["fired"] and not earlier.exists()


def test_lists_of_both_scopes_come_together_in_the_settings(owner):
    """An account both have stays as the owner has it now. MUTATION: keep the present list only;
    add the account a second time."""
    earlier = {"accounts": [{"account_id": "tea", "label": "old"}, {"account_id": "milk"}]}
    _an_account_came(owner)
    own = {"accounts": [{"account_id": "tea", "label": "new"}]}
    _edit_config(lambda c: c.update(email_config_by_scope={PLACEHOLDER: earlier, _me(): own}))
    _start()
    assert Config.load()["email_config_by_scope"] == {
        _me(): {"accounts": [{"account_id": "tea", "label": "new"}, {"account_id": "milk"}]}}


def test_an_encrypted_file_stays_encrypted(owner):
    """MUTATION: write the owner's new file as it would be without the earlier one."""
    from vaf.core import data_files
    _suggestion, found = FOUND["suggestion"]
    _suggestion(owner, "tea")
    folder = owner.home / ".vaf" / "thinking_suggestions"
    earlier = folder / _me() / "suggestions.json"
    data_files.write_bytes_atomic(earlier, earlier.read_bytes(), encrypt=True)
    assert data_files.is_encrypted(earlier.read_bytes())
    _an_account_came(owner)
    _start()
    assert not earlier.exists()
    assert data_files.is_encrypted((folder / _me() / "suggestions.json").read_bytes())


def _forget_what_was_read():
    """A new process: the database handles of the one that ended are gone."""
    from vaf.core import session
    _close_databases()
    session._read_id_and_owner.cache_clear()


def _fill_all(w):
    for name in SCOPED:
        FOUND[name][0](w, "tea")


@pytest.mark.parametrize("why", ["the accounts do not answer", "an account has the scope",
                                 "a deleted account had the scope", "the settings cannot be read",
                                 "the scope was an account's for good"])
def test_in_doubt_nothing_is_touched(owner, monkeypatch, why):
    """MUTATION: ask `former_owner_scopes` in place of `claimable_owner_scopes`; go on without the
    stored settings."""
    from vaf.core import account_end, tool_dispatch
    from vaf.core.environments import get_environment_manager
    from vaf.core.messaging_connections import whatsapp_session_id
    from vaf.mail.inbound import email_session_id, session_for
    _fill_all(owner)
    _environment(owner, "tea")
    chats = [f"whatsapp_admin_{PHONE}", email_session_id("admin", "a@example.com", _me())]
    for sid in chats:
        _chat_under(sid, _me())
    _an_account_came(owner)
    if why == "the accounts do not answer":
        monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    elif why == "an account has the scope":
        real = tool_dispatch._account_directory_resolver
        monkeypatch.setattr(tool_dispatch, "_account_directory_resolver",
                            lambda: [*real(), {**real()[0], "username": "carl", "user_scope_id": PLACEHOLDER}])
    elif why == "a deleted account had the scope":
        monkeypatch.setattr(account_end, "ended_scopes", lambda: {PLACEHOLDER})
    elif why == "the settings cannot be read":
        Config.CONFIG_FILE.write_bytes(b'{"local_admin_sc')
    else:
        _edit_config(lambda c: c.update(local_admin_former={"placeholder_taken": True, "admin_done": True,
                                                            "earliest_done": True}))
    before = _files(owner)
    _start()
    after = _files(owner)
    if why not in ("an account has the scope", "a deleted account had the scope"):
        assert after == before
    else:
        # The names are asked for on their own.
        def rest(files):
            return {k: v for k, v in files.items()
                    if Path(k).name != "config.json" and "users" not in Path(k).parts}
        assert rest(after) == rest(before)
    assert owner.asked == []
    if why != "the settings cannot be read":            # then the owner is not known either
        assert whatsapp_session_id("dana", PHONE) != chats[0]
        assert session_for("dana", "a@example.com", _me()) != chats[1]
        assert get_environment_manager().list(_me()) == []
        env = json.loads(next((owner.vaf / "environments").glob("*.json")).read_text("utf-8"))["id"]
        assert get_environment_manager()._recorded_leftover(_me(), env, False) is None


UNREADABLE = {"automation": ".vaf/automations/{s}/*.json", "reminder": ".vaf/reminders/{s}.json",
              "event": "data/scopes/{s}/calendar.db", "mail": "data/scopes/{s}/mail.db",
              "request": ".vaf/thinking_requests/{s}/requests.json",
              "suggestion": ".vaf/thinking_suggestions/{s}/suggestions.json",
              "device": ".vaf/app_link/devices.json", "skill": ".vaf/skills/manifest.json",
              "tool": "data/custom_tools/manifest.json", "address": "data/messaging_endpoints.json",
              "ledger": ".vaf/subagent_queue/learn_ledgers/*.json"}


@pytest.mark.parametrize("whose", ["the earlier one", "the present one"])
@pytest.mark.parametrize("store", UNREADABLE)
def test_a_store_that_cannot_be_read_stays_and_the_others_come(owner, store, whose):
    """MUTATION: take an unreadable list for an empty one."""
    fill, found = FOUND[store]
    fill(owner, "tea")
    other = "bundle"
    FOUND[other][0](owner, "tea")
    _an_account_came(owner)
    fill(owner, "milk")
    scope = PLACEHOLDER if whose == "the earlier one" else _me()
    files = sorted(owner.home.glob(UNREADABLE[store].format(s=scope)))
    assert files, "PRECONDITION"
    _close_databases()
    for path in files:
        path.write_bytes(b'{"cut o')
        for end in ("-wal", "-shm"):
            Path(f"{path}{end}").unlink(missing_ok=True)
    earlier = {p: p.read_bytes() for p in owner.home.glob(UNREADABLE[store].format(s=PLACEHOLDER))}
    _start()
    assert all(p.read_bytes() == b'{"cut o' for p in files)
    if store != "automation" or whose == "the earlier one":
        assert {p: p.read_bytes() for p in earlier} == earlier
    assert FOUND[other][1](owner) == ["tea"]


@pytest.mark.parametrize("name", ["admin", "Local Admin"])
def test_an_account_of_that_name_keeps_everything(owner, name):
    """Also when it is deleted later, and a second administrator gets nothing either.
    MUTATION: do not ask for the other accounts' names; do not write down that it was looked at."""
    _an_account_came(owner)
    owner.add(name, role="admin")
    mine = []
    for root in (owner.app, owner.data):
        folder = root / "users" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "soul.md").write_text("mine", "utf-8")
        mine.append(folder / "soul.md")
    from vaf.core.automation_planner import add_note
    add_note(owner.scope(name), "mine")
    before = _files(owner)
    _start()
    assert all(p.read_text("utf-8") == "mine" for p in mine)
    after = _files(owner)
    assert {k for k in before if before[k] != after.get(k)} <= {str(Config.CONFIG_FILE)}
    from vaf.core import tool_dispatch
    real = tool_dispatch._account_directory_resolver
    tool_dispatch._account_directory_resolver = lambda: [r for r in real() if r["username"] != name]
    try:
        _start()
    finally:
        tool_dispatch._account_directory_resolver = real
    assert all(p.read_text("utf-8") == "mine" for p in mine)


def test_another_account_finds_nothing_of_it(owner):
    """MUTATION: look for the earlier scopes for whoever asks."""
    _fill_all(owner)
    _environment(owner, "tea")
    _an_account_came(owner)
    _start()
    bob = owner.scope("bob")
    from vaf.core import environments, reminders
    from vaf.core.automation import AutomationManager
    assert environments.get_environment_manager().list(bob) == []
    env = environments.get_environment_manager().list(_me())[0].id
    with pytest.raises(environments.EnvironmentRefused):
        environments.get_environment_manager().get(bob, env)
    assert reminders.list_reminders(bob) == [] and AutomationManager(user_scope_id=bob).list() == []


# ── nothing goes out ─────────────────────────────────────────────────────────────────

def _notices():
    from vaf.core.user_notifications import get_notifications
    return [(n["title"], n["summary"]) for n in get_notifications(_me())]


def test_an_overdue_reminder_is_shown_and_not_sent(owner):
    """Also within the hours in which a late one is still sent. MUTATION: move the file as it is."""
    from vaf.core import reminders
    _reminder(owner, "tea")
    _reminder(owner, "milk")
    items = reminders._load(_me())
    items[0]["fire_at"] = (datetime.now() - timedelta(minutes=5)).isoformat()
    reminders._save(_me(), items)
    _an_account_came(owner)
    _start()
    assert reminders.fire_due_reminders() == 0
    assert [r["message"] for r in reminders.list_reminders(_me())] == ["milk"]
    assert _notices() == [("Reminder missed", "tea")]
    assert {r["username"] for r in reminders._load(_me())} == {"dana"}


def test_a_waiting_mail_is_not_sent(owner):
    """Whether the present store has a mail account or not. MUTATION: copy the queue as it is."""
    from vaf.mail.store import MailStore
    _mail(owner, "tea")
    old = MailStore(_me())
    pk = old.account_pk("me@example.com")
    ops = [old.enqueue_op(pk, "send", {"raw_b64": "x", "message_id": "<1@example.com>"}),
           old.enqueue_op(pk, "send", {"raw_b64": "x"}, state="held"),
           old.enqueue_op(pk, "flags", {"add": ["seen"]})]
    sending = old.enqueue_op(pk, "send", {"raw_b64": "x"})
    assert old.claim_op(sending)
    _an_account_came(owner)
    _start()
    store = MailStore(_me())
    assert store.pending_ops() == []
    states = [store.get_op(n)["state"] for n in [*ops, sending]]
    assert states == ["failed", "held", "cancelled", "failed"]
    assert json.loads(json.dumps(store.get_op(ops[0])["payload"]))["raw_b64"] == "x", "the words are kept"


def _ops(store, *states):
    rows = store._conn().execute("SELECT id FROM ops ORDER BY id").fetchall()
    return [op for op in (store.get_op(r["id"]) for r in rows) if not states or op["state"] in states]


def _a_mail(store, account, uid, mid, folder="INBOX", date="Mon, 20 Nov 2023 10:00:00 +0000", extra="",
            received=None):
    from test_mail_inbound import _raw
    from vaf.mail.parser import parse_message
    from vaf.mail.verification import auth_policy_for_account
    place = store.upsert_folder(account, folder, special_use="\\Inbox" if folder == "INBOX" else None)
    raw = _raw(mid, date=date, extra=extra)
    policy = auth_policy_for_account({"account_id": "me@example.com", "email": "me@example.com",
                                      "trusted_authserv_id": "mx.google.com"})
    return store.ingest_message(account, place, uid, parse_message(raw), raw=raw, auth_policy=policy,
                                internaldate_ts=received)


def test_unsent_mails_come_into_a_mail_store_in_use(owner):
    """A draft goes on waiting, a mail that waited is one that failed, and the rest of the queue
    stays behind with the earlier file. A start that was cut off adds nothing twice. MUTATION: copy
    the queue as it is; do not look for what came already; keep the numbers of the earlier file."""
    from vaf.mail import store as mail_store
    _mail(owner, "tea")
    old = mail_store.MailStore(_me())
    pk = old.account_pk("me@example.com")
    for uid in (1, 2, 3):
        asked = _a_mail(old, pk, uid, f"<q{uid}@example.org>")
    old.enqueue_op(pk, "send", {"raw_b64": "x", "body": "waiting", "message_id": "<w@example.com>",
                                "reply_to_pk": asked, "thread_id": 77})
    old.enqueue_op(pk, "send", {"raw_b64": "x", "body": "draft", "message_id": "<d@example.com>",
                                "reply_to_pk": 1}, state="held")
    old.record_sent_id(pk, "<d@example.com>", op_id=2)
    old.enqueue_op(pk, "flags", {"add": ["seen"], "message_pk": asked})
    place = old.db_path.parent
    _an_account_came(owner)
    _mail(owner, "milk")
    store = mail_store.MailStore(_me())
    mine = store.account_pk("me@example.com")
    here = _a_mail(store, mine, 9, "<q3@example.org>")
    thread = store.get_message(here)["thread_id"]
    with pytest.MonkeyPatch.context() as cut:
        cut.setattr("vaf.core.secure_store.set_aside", lambda *a: (_ for _ in ()).throw(OSError("full")))
        _start()
    once = _ops(store)
    _start()
    assert _ops(store) == once and len(once) == 2, "nothing twice"
    waiting, draft = once
    assert store.pending_ops() == [] and [waiting["state"], draft["state"]] == ["failed", "held"]
    assert waiting["payload"]["body"] == "waiting" and waiting["payload"]["raw_b64"] == "x"
    assert waiting["payload"]["last_error"] == mail_store.NOT_SENT_BEFORE
    assert (waiting["payload"]["reply_to_pk"], waiting["payload"]["thread_id"]) == (here, thread)
    assert (draft["payload"]["reply_to_pk"], draft["payload"]["thread_id"]) == (None, None)
    assert store.sent_id(mine, "<d@example.com>")["op_id"] == draft["id"]
    assert sorted(c["case_id"] for c in store.list_cases()) == ["milk", "tea"]
    kept = [p.name for p in place.glob("mail.db*")]
    assert len(kept) == 1 and kept[0].startswith("mail.db.before-account-") and _notices() == []


def test_unsent_mails_of_an_account_that_is_gone_are_named_once(owner):
    """MUTATION: name nothing; name the cancelled ones; tell it at every start."""
    from vaf.mail.store import MailStore
    old = MailStore(_me())
    pk = old.upsert_account("old@example.com", "imap", "old@example.com")
    old.enqueue_op(pk, "send", {"raw_b64": "x", "to": "lena@example.org", "subject": "Tea\non Monday"})
    old.enqueue_op(pk, "send", {"raw_b64": "x", "to": "bob@example.org", "subject": ""}, state="held")
    old.cancel_op(old.enqueue_op(pk, "send", {"raw_b64": "x", "to": "no@example.org"}))
    old.enqueue_op(pk, "flags", {"add": ["seen"]})
    _an_account_came(owner)
    _mail(owner, "milk")
    _start()
    _start()
    (title, text), = _notices()
    assert title == "Unsent emails stayed behind"
    assert text.splitlines()[1:] == ["- lena@example.org: Tea on Monday", "- bob@example.org"]
    assert _ops(MailStore(_me())) == []


def test_a_long_list_of_mails_ends_with_a_number():
    """MUTATION: list them all; count from the wrong end."""
    mails = [(f"p{n}@example.org", "hello") for n in range(13)]
    lines = owner_data._named(["Look:", "and {count} more"], mails).splitlines()
    assert lines[0] == "Look:" and lines[1] == "- p0@example.org: hello" and lines[10].startswith("- p9@")
    assert lines[11:] == ["and 3 more"]
    assert owner_data._named(["Look:", "and {count} more"], mails[:10]).count("\n") == 10


@pytest.mark.parametrize("both", [True, False], ids=["a store in use", "no store yet"])
@pytest.mark.parametrize("mode", ["send", "draft"])
def test_mail_from_before_is_not_answered_because_the_cases_came(owner, mode, both):
    """Neither what is in the store, also with a date still to come, nor what a later sync still
    brings; a reply from now on is, also one that comes with the first sync and one whose sender's
    clock is slow. MUTATION: leave the cursor where it was; do not ask for the moment of the claim;
    ask the mail's own date for it; begin behind what the first sync brings."""
    from vaf.core import email_accounts
    from vaf.mail import inbound
    from vaf.mail.store import MailStore
    account = {"account_id": "me@example.com", "email": "me@example.com", "provider": "imap",
               "enabled": True, "trusted_authserv_id": "mx.google.com"}
    _edit_config(lambda c: c.update(channel_ingress_policy={"email": {"reply_mode": mode}}))

    def reply(store, uid, date, received=None):
        return _a_mail(store, store.account_pk("me@example.com"), uid, f"<r{uid}@example.org>", date=date,
                       extra="In-Reply-To: <tea-sent@example.com>\n", received=received)

    def judged():
        queue = []
        out = inbound.process_account(_me(), "me@example.com", enqueue=lambda *a: queue.append(a))
        return out.get("answer", 0) + out.get("draft", 0), len(queue)

    def lately(**ago):
        from email.utils import format_datetime
        from datetime import timezone
        return format_datetime(datetime.now(timezone.utc) + timedelta(**ago))

    _mail(owner, "tea")
    old = MailStore(_me())
    pk = old.account_pk("me@example.com")
    old.open_case(pk, "VAF-1", correspondent="lena@example.org")
    old.record_sent_id(pk, "<tea-sent@example.com>", case_id="VAF-1", sent_by="front_office")
    old.set_account_state(pk, inbound_cursor=0)
    if not both:
        reply(old, 1, lately(days=-3))
        reply(old, 11, lately(days=1))
    _an_account_came(owner)
    email_accounts.save_email_config({"accounts": [account]}, "dana", _me())
    if both:
        store = MailStore(_me())
        store.upsert_account("me@example.com", "imap", "me@example.com")
        assert judged() == (0, 0), "PRECONDITION: a closed channel without a case"
        reply(store, 1, lately(days=-3))
        reply(store, 11, lately(days=1))
    _start()
    store = MailStore(_me())
    if mode == "send":
        assert judged() == (0, 0)
    reply(store, 2, lately(hours=-5))                   # the next sync, and the one after it
    assert judged() == (0, 0)
    reply(store, 3, lately(hours=-4))
    assert judged() == (0, 0)
    reply(store, 5, lately(days=1), received=time.time() - 9000)
    assert judged() == (0, 0), "the server had it before, whatever its sender says"
    reply(store, 4, lately(minutes=1))
    assert judged() == (1, 1), "the case came along, and mail from now on is answered"
    reply(store, 6, lately(hours=-2), received=time.time() + 60)
    assert judged() == (1, 1), "the sender's clock is slow"


@pytest.mark.parametrize("both", [True, False], ids=["a store in use", "no store yet"])
def test_new_mail_of_the_first_sync_is_answered(owner, both):
    """MUTATION: forget the cursor, so the lane begins behind what that sync brings."""
    from vaf.mail.store import MailStore
    _mail(owner, "tea")
    _a_mail(MailStore(_me()), 1, 1, "<r1@example.org>")
    _an_account_came(owner)
    if both:
        _a_mail(MailStore(_me()), MailStore(_me()).upsert_account("me@example.com", "imap", "me@example.com"),
                1, "<r1@example.org>")
    _start()
    store = MailStore(_me())
    pk = store.account_pk("me@example.com")
    assert store.account_state(pk)["inbound_cursor"] == store.max_message_pk(pk) == 1


def test_a_mailbox_change_that_waited_is_undone(owner):
    """The mail shows what the provider has, and a moved one is fetched again, also one whose move had
    failed. A move that does not say which mail it was changes nothing and stops nothing. MUTATION:
    cancel the operations only; leave the failed move out; let the incomplete one raise."""
    from vaf.mail.store import MailStore
    _mail(owner, "tea")
    old = MailStore(_me())
    pk = old.account_pk("me@example.com")
    first, kept, moved, read = (_a_mail(old, pk, uid, f"<{uid}@example.org>") for uid in (4, 5, 6, 7))
    spam = _a_mail(old, pk, 3, "<3@example.org>", folder="Spam")
    old.set_folder_state(old.get_folder(pk, "Spam")["id"], uidvalidity=1, last_seen_uid=3)
    inbox = old.get_folder(pk, "INBOX")
    old.set_folder_state(inbox["id"], uidvalidity=1, last_seen_uid=7)
    archive = old.upsert_folder(pk, "Archive")
    old.set_local_flags(read, add=["\\Seen"])
    old.enqueue_op(pk, "flags", {"folder": "INBOX", "message_pk": read, "uid": 7, "add": ["\\Seen"]})
    old.move_message_local(moved, archive)
    old.enqueue_op(pk, "move", {"folder": "INBOX", "dest": "Archive", "uid": 6})
    old.move_message_local(spam, old.upsert_folder(pk, "Trash"))
    failed = old.enqueue_op(pk, "move", {"folder": "Spam", "dest": "Trash", "uid": 3})
    old._conn().execute("UPDATE ops SET state='failed' WHERE id=?", (failed,))
    old._conn().commit()
    for broken in ({}, {"uid": None, "folder": "INBOX", "dest": "Archive"}, {"uid": "?"}):
        old.enqueue_op(pk, "move", broken)
    _an_account_came(owner)
    _start()
    store = MailStore(_me())
    assert store.get_message(read)["flags"] == [] and store.get_message(moved) is None
    assert store.get_message(kept)["uid"] == 5 and store.get_message(first)["uid"] == 4
    assert store.get_message(spam) is None and store.get_folder(pk, "Spam")["last_seen_uid"] == 2
    assert store.pending_ops() == []
    assert store.get_folder(pk, "INBOX")["last_seen_uid"] == 5
    assert store._conn().execute("SELECT COUNT(*) FROM messages_fts").fetchone()[0] == 3
    assert store.list_threads() and all(t["message_count"] for t in store.list_threads())


@pytest.mark.parametrize("what", ["mail", "event"])
def test_what_another_program_writes_during_the_claim_is_not_lost(owner, monkeypatch, what):
    """MUTATION: do not look whether the earlier file changed before it goes."""
    from vaf.core.calendar_store import CalendarStore
    from vaf.mail.store import MailStore
    cls, step = (MailStore, "_add_from") if what == "mail" else (CalendarStore, "_add_rows")
    real, late = getattr(cls, step), []
    FOUND[what][0](owner, "tea")

    def beside(self, *a):
        answer = real(self, *a)
        if not late:
            late.append(other := cls(PLACEHOLDER))
            if what == "mail":
                other.open_case(1, "late")
                other.record_sent_id(1, "<late@example.com>")
            else:
                other.add_event(title="late", start_ts=time.time() + 9000)
            other.close()
        return answer
    monkeypatch.setattr(cls, step, beside)
    _an_account_came(owner)
    FOUND[what][0](owner, "milk")
    _start()
    _start()
    assert late and sorted(FOUND[what][1](owner)) == ["late", "milk", "tea"]


@pytest.mark.parametrize("store", ["request", "suggestion", "reminder"])
def test_an_entry_made_during_the_claim_is_not_lost(owner, monkeypatch, store):
    """It waits until the list is written. MUTATION: let the writers go without the lock."""
    import threading
    from vaf.core import data_files
    fill, found = FOUND[store]
    fill(owner, "tea")
    _an_account_came(owner)
    fill(owner, "milk")
    real, writers = data_files.merge_entries, []

    def slowly(own, other):
        writers.append(threading.Thread(target=fill, args=(owner, "late")))
        writers[-1].start()
        writers[-1].join(1)
        return real(own, other)
    monkeypatch.setattr(data_files, "merge_entries", slowly)
    _start()
    for t in writers:
        t.join(30)
    assert writers and sorted(found(owner)) == ["late", "milk", "tea"]


def test_two_entries_with_one_id_are_both_kept(owner):
    """MUTATION: let the present one win by its id alone."""
    from vaf.core import thinking_requests
    _request(owner, "tea")
    first = thinking_requests._load(thinking_requests._path(_me()))[0]["id"]
    _an_account_came(owner)
    _request(owner, "milk")
    path = thinking_requests._path(_me())
    thinking_requests._save(path, [{**thinking_requests._load(path)[0], "id": first}])
    _start()
    _start()
    assert sorted(_request_found(owner)) == ["milk", "tea"]


def test_a_calendar_change_that_waited_is_not_sent(owner):
    """MUTATION: insert the rows as they are."""
    from vaf.core.calendar_store import CalendarStore
    now = time.time()
    old = CalendarStore(_me())
    old.add_event(title="new", start_ts=now + 9000, account_id="g", reminder_minutes=None)
    changed = old.add_event(title="changed", start_ts=now + 9000, account_id="g", external_id="e1")
    old.update_event(changed["id"], title="changed")
    gone = old.add_event(title="gone", start_ts=now + 9000, account_id="g", external_id="e2")
    old.delete_event(gone["id"])
    old.add_event(title="due", start_ts=now + 60, reminder_minutes=30)
    old.set_settings(push_target="g", default_reminder_minutes=7)
    assert len(old.pending_pushes()) == 3, "PRECONDITION"
    _an_account_came(owner)
    CalendarStore(_me()).set_settings(push_target="h")
    _start()
    store = CalendarStore(_me())
    found = {e["title"]: e for e in store.list_events(now, now + 99999)}
    for title in ("changed", "new"):
        assert found[title]["sync_state"] == "push_failed" and found[title]["last_error"]
        assert found[title]["account_id"] == "g"
    assert store.pending_pushes() == [] and store.due_reminders(now + 1) == []
    assert sorted(e["title"] for e in store.list_events(now, now + 99999)) == ["changed", "due", "new"]
    assert store.settings() == {"push_target": "h", "default_reminder_minutes": 7}
    store.update_event(found["new"]["id"], location="here")
    assert [e["title"] for e in store.pending_pushes("g")] == ["new"], "an edit sends it"


def _from_the_provider(store, **kw):
    """What a sync brings: the event as the provider has had it all along."""
    day = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT10:00:00Z")
    return store.upsert_external("g", {"id": "e1", "summary": "theirs", "start": day,
                                       "updated": time.time() - 5000, **kw}, source="google")


@pytest.mark.parametrize("both", [True, False], ids=["in both", "in the earlier one"])
def test_a_calendar_edit_that_waited_outlives_the_next_sync(owner, both):
    """And the event is there once, goes out with the next edit only, and gives way to a newer one
    of the provider. MUTATION: store it as synced; leave out the provider's id when comparing; let
    the present row win whole."""
    from vaf.core.calendar_store import CalendarStore
    old = CalendarStore(_me())
    _from_the_provider(old)
    old.update_event(old.find_external("g", "e1")["id"], title="mine", reminder_minutes=5)
    _an_account_came(owner)
    store = CalendarStore(_me())
    if both:
        _from_the_provider(store)
    _start()
    assert _from_the_provider(store) == "kept_local"
    (event,) = store.list_events(time.time(), time.time() + 3 * 86400)
    assert (event["title"], event["reminder_minutes"]) == ("mine", 5)
    assert store.pending_pushes() == []
    store.update_event(event["id"], location="here")
    assert [e["title"] for e in store.pending_pushes()] == ["mine"]
    assert _from_the_provider(store, updated=time.time() + 60, summary="newer") == "updated"


@pytest.mark.parametrize("edit, shown", [("moved", True), ("moved, its own reminder shown", True),
                                         ("moved into the past", False), ("title", False)])
def test_an_edit_that_moved_an_event_arms_its_reminder_again(owner, edit, shown):
    """MUTATION: take the new time over and keep the old mark; clear the mark after every edit; do
    not ask whether the new time has passed; take the mark of a reminder that was set for another
    moment."""
    from vaf.core.calendar_store import CalendarStore
    later, past = time.time() + 5 * 86400, time.time() - 5 * 86400
    old = CalendarStore(_me())
    _from_the_provider(old)
    old.update_event(old.find_external("g", "e1")["id"], reminder_minutes=5, **{
        "moved": {"start_ts": later}, "moved, its own reminder shown": {"start_ts": later},
        "moved into the past": {"start_ts": past}, "title": {"title": "mine"}}[edit])
    if edit == "moved, its own reminder shown":
        old._conn().execute("UPDATE events SET reminder_fired_at=1")
        old._conn().commit()
    _an_account_came(owner)
    store = CalendarStore(_me())
    _from_the_provider(store)
    here = store.find_external("g", "e1")["id"]
    store.update_event(here, reminder_minutes=30)
    store._conn().execute("UPDATE events SET sync_state='synced', reminder_fired_at=1 WHERE id=?", (here,))
    store._conn().commit()
    _start()
    event = store.get_event(here)
    assert event["reminder_minutes"] == 30
    assert (event["title"] == "mine") == (edit == "title")
    assert bool(store.due_reminders(event["start_ts"] - 60)) == shown


def test_an_event_of_the_provider_in_both_is_there_once(owner):
    """With the reminder and the contacts only VAF knows. MUTATION: as above."""
    from vaf.core.calendar_store import CalendarStore
    old = CalendarStore(_me())
    _from_the_provider(old)
    mine = old.find_external("g", "e1")["id"]
    old.update_event(mine, reminder_minutes=5, contact_ids=["c1"])
    old.mark_pushed(mine, external_id="e1", external_updated=time.time(), etag=None, link=None)
    _an_account_came(owner)
    store = CalendarStore(_me())
    _from_the_provider(store, summary="present")
    _start()
    (event,) = store.list_events(time.time(), time.time() + 3 * 86400)
    assert (event["title"], event["sync_state"]) == ("present", "synced")
    assert (event["reminder_minutes"], event["contact_ids"]) == (5, ["c1"])


# ── automations ──────────────────────────────────────────────────────────────────────

def _job(name, **kw):
    from vaf.core.automation import AutomationManager, AutomationTask
    kw = {"prompt": name, "frequency": "daily", "time": "23:59", **kw}
    return AutomationManager(user_scope_id=_me()).create(AutomationTask(name=name, user_scope_id=_me(), **kw))


def _jobs():
    from vaf.core.automation import AutomationManager
    return {t.name: t.enabled for t in AutomationManager(user_scope_id=_me()).list()}


def test_automations_run_again_and_one_notice_names_them(owner):
    """Those that stay off first, each part in the order of its names. MUTATION: switch none off; ask
    for the time from now on; a notice for each; leave the names as the folder gives them."""
    yesterday = (datetime.now() - timedelta(days=1)).isoformat()
    _job("tea")
    _job("once past", frequency="once", time="10:00", created_at=yesterday)
    _job("once run", frequency="once", consumed_at=yesterday)
    _job("once unreadable", frequency="once", created_at="?")
    _job("off", enabled=False)
    _job("again", prompt="the same", time="07:00")
    _job("Apples")
    _job("zebra")
    _an_account_came(owner)
    _job("mine", prompt="the same", time="07:00")
    _start()
    assert _jobs() == {"tea": True, "Apples": True, "zebra": True, "once past": False, "once run": False, "once unreadable": False,
                       "off": False, "again": False, "mine": True}
    notices = _notices()
    _start()
    assert notices == _notices() and len(notices) == 1
    title, text = notices[0]
    assert title == "Your earlier automations are back"
    off, runs = text.split("\nThese are running again:\n")
    assert runs == "- Apples\n- tea\n- zebra" and off.startswith("These stay switched off")
    assert off.split("\n- ")[1:] == ["again", "once past", "once run", "once unreadable"]


@pytest.mark.parametrize("lang, title", [("de", "Deine früheren Automatisierungen sind wieder da"),
                                         ("ja", "以前の自動化が戻りました")])
def test_the_notice_is_in_the_language_from_before(owner, lang, title):
    """It comes with the name, and the terminal start gets the same words. Nothing runs again here,
    so it is no success. MUTATION: tell it before the names have moved."""
    from vaf.auth.user_workspace import get_user_workspace
    from vaf.core.user_notifications import get_notifications
    get_user_workspace("admin").save_user_identity({"preferred_language": lang})
    _job("once run", frequency="once", consumed_at=datetime.now().isoformat())
    _an_account_came(owner)
    said = []
    _start(say=said.append)
    _start(say=said.append)
    (notice,) = get_notifications(_me())
    assert (notice["title"], notice["status"]) == (title, "skipped")
    assert notice["summary"].endswith("\n- once run") and len(notice["summary"].splitlines()) == 2
    assert said == [f"{title}\n{notice['summary']}"]


def test_the_notices_exist_in_every_language_of_the_ui():
    """MUTATION: leave a language out; leave the number out."""
    from vaf.core.vocab import available_languages, phrasings
    langs = sorted(p.stem for p in (Path(__file__).parents[1] / "web" / "messages").glob("*.json"))
    for name, forms in (("automations_back", 3), ("mail_left_behind", 3)):
        assert available_languages(name) == langs
        assert all(len(phrasings(name, lang)) == forms for lang in langs)
    assert all("{count}" in phrasings("mail_left_behind", lang)[2] for lang in langs)


def test_the_same_schedule_in_another_spelling_is_the_same_work(owner):
    """MUTATION: compare the records as they are stored."""
    from vaf.core import automation
    for name, day in (("same", "15"), ("another", "16")):
        _job(name, prompt="report", frequency="monthly", time="07:00", day=15)
        path = next(p for p in automation._task_files(Platform.vaf_dir() / "automations" / _me())
                    if json.loads(p.read_text("utf-8"))["name"] == name)
        path.write_text(json.dumps({**json.loads(path.read_text("utf-8")), "day": day}), "utf-8")
    _an_account_came(owner)
    _job("mine", prompt="report", frequency="monthly", time="07:00", day=15)
    _start()
    assert _jobs() == {"same": False, "another": True, "mine": True}


def test_the_running_scheduler_hears_of_them(owner, monkeypatch):
    """MUTATION: do not tell the scheduler."""
    from vaf.core import automation
    heard = []
    _job("tea")
    _an_account_came(owner)
    monkeypatch.setattr(automation, "refresh_scheduler_from_disk", lambda **kw: heard.append(1))
    _start()
    _start()
    assert heard == [1]


def test_a_one_time_automation_still_to_come_comes(owner):
    """MUTATION: switch every one-time automation off."""
    soon = datetime.now() + timedelta(hours=2)
    _job("soon", frequency="once", time=soon.strftime("%H:%M"))
    _an_account_came(owner)
    _start()
    assert _jobs() == {"soon": True}


def test_an_automation_keeps_its_run_log_its_trash_and_its_id(owner):
    """And one whose id the owner gave to another job gets a new one. MUTATION: leave the log; leave
    the trash; write over the present task."""
    from vaf.core import automation
    from vaf.core.automation import AutomationManager
    old = AutomationManager(user_scope_id=_me())
    tea, thrown = _job("tea", id="ab120001"), _job("thrown")
    _job("earlier", id="ab120002")
    automation.append_run_log(old._path_for_task(tea), status="success", started_at="x", duration_seconds=1)
    old.reload_tasks()
    assert old.move_to_trash(thrown.id)
    _an_account_came(owner)
    _job("present", id="ab120002")
    _start()
    now = AutomationManager(user_scope_id=_me())
    by_name = {t.name: t for t in now.list()}
    assert set(by_name) == {"tea", "earlier", "present"}
    assert by_name["tea"].id == "ab120001" and by_name["present"].id == "ab120002" != by_name["earlier"].id
    assert len(automation.load_run_log(now._path_for_task(by_name["tea"]))) == 1
    assert [t.name for t in now.list_trash()] == ["thrown"]
    assert {t.user_scope_id for t in now.list()} == {_me()}


def test_an_automation_that_got_a_new_id_is_there_once_after_a_cut_off_start(owner):
    """MUTATION: make the new id by chance."""
    from vaf.core.automation import AutomationManager
    path = AutomationManager(user_scope_id=_me())._path_for_task(_job("earlier", id="ab120002"))
    kept = path.read_bytes()
    _an_account_came(owner)
    _job("present", id="ab120002")
    _start()
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(kept)                              # the start ended before the file went
    _start()
    assert sorted(t.name for t in AutomationManager(user_scope_id=_me()).list()) == ["earlier", "present"]
    assert not path.exists()


def test_a_task_the_terminal_threw_away_comes_back_from_the_root_trash(owner):
    """MUTATION: look in the earlier folder only."""
    from vaf.core.automation import AutomationManager
    import os
    thrown = _job("thrown")
    root = Platform.vaf_dir() / "automations" / "trash"
    root.mkdir(parents=True, exist_ok=True)
    os.replace(AutomationManager(user_scope_id=_me())._path_for_task(thrown), root / f"{thrown.id}.json")
    _an_account_came(owner)
    _start()
    assert [t.name for t in AutomationManager(user_scope_id=_me()).list_trash()] == ["thrown"]


def test_a_room_watch_begins_without_its_old_read_position(owner):
    """What was said in the room meanwhile starts nothing. MUTATION: keep the cursor."""
    from vaf.core.automation import AutomationManager
    task = _job("watch", frequency="on_event", trigger={"kind": "room_message", "room_id": "r1"})
    path = AutomationManager(user_scope_id=_me())._path_for_task(task)
    record = json.loads(path.read_text("utf-8"))
    record["trigger"]["cursor"] = 7
    path.write_text(json.dumps(record), "utf-8")
    _an_account_came(owner)
    _start()
    (watch,) = AutomationManager(user_scope_id=_me()).list()
    assert watch.trigger == {"kind": "room_message", "room_id": "r1"}


def test_a_number_paired_again_is_there_once(owner):
    """MUTATION: keep both entries."""
    _telegram_pairing(owner, "tea")
    _an_account_came(owner)
    _telegram_pairing(owner, "tea")
    _start()
    (entry,) = Config.load()["telegram_config"]["whitelist"]
    assert (entry["user_scope_id"], entry["vaf_username"]) == (_me(), "dana")


# ── the chats with contacts ──────────────────────────────────────────────────────────

def _chat_under(sid, scope, text="hello"):
    from vaf.core.session import Session, SessionManager
    chat = Session(id=sid, name=sid)
    chat.metadata["user_scope_id"] = scope
    chat.add_message("user", text)
    SessionManager().save(chat)


@pytest.mark.parametrize("earlier", ["admin", "Local Admin", "eve"])
def test_a_contacts_chat_goes_on_after_the_name_changed(owner, earlier):
    """MUTATION: make the id from the present name only; do not keep a finished name."""
    from vaf.core.messaging_connections import whatsapp_session_id
    if earlier == "eve":
        _edit_config(lambda c: c.update(local_admin_former={"names": ["eve"]}))
    sid = f"whatsapp_{earlier}_{PHONE}"
    _chat_under(sid, _me())
    _an_account_came(owner)
    _start()
    assert whatsapp_session_id("dana", f"+{PHONE}") == sid
    assert whatsapp_session_id("dana", "+49170000002") == "whatsapp_dana_49170000002"
    assert whatsapp_session_id("bob", f"+{PHONE}") == f"whatsapp_bob_{PHONE}"
    _chat_under(f"whatsapp_dana_{PHONE}", _me())
    assert whatsapp_session_id("dana", f"+{PHONE}") == f"whatsapp_dana_{PHONE}"


def test_a_contacts_chat_of_another_account_is_never_the_answer(owner):
    """Nor one that cannot be read. MUTATION: take whatever chat has the id."""
    from vaf.core.messaging_connections import whatsapp_session_id
    from vaf.core.session import default_sessions_dir
    _chat_under(f"whatsapp_admin_{PHONE}", owner.scope("bob"))
    _an_account_came(owner)
    assert whatsapp_session_id("dana", PHONE) == f"whatsapp_dana_{PHONE}"
    (default_sessions_dir() / f"whatsapp_admin_{PHONE}.json").write_bytes(b"{cut")
    assert whatsapp_session_id("dana", PHONE) == f"whatsapp_dana_{PHONE}"


def test_a_name_in_other_capitals_goes_on_in_the_same_chat(owner, monkeypatch):
    """Where the disk ignores case, one file answers to both spellings. MUTATION: answer with the
    spelling that was asked for."""
    from vaf.core import session
    from vaf.core.messaging_connections import whatsapp_session_id
    _chat_under(f"whatsapp_admin_{PHONE}", _me())
    owner.add("Admin", role="admin")
    _an_account_came(owner, "Admin")
    _start()
    real = session.existing_session_files

    def ignores_case(folder, sid, **kw):
        found = {p.stem.lower(): p.stem for p in Path(folder).glob("*.json")}
        return real(folder, found.get(sid.lower(), sid), **kw)
    monkeypatch.setattr(session, "existing_session_files", ignores_case)
    sid = whatsapp_session_id("Admin", PHONE)
    assert session.SessionManager().load(sid, restore_state=False, repoint=False).messages[0].content == "hello"


@pytest.mark.parametrize("form", ["with its hex", "from before"])
def test_a_mail_chat_goes_on_after_name_and_scope_changed(owner, form):
    """MUTATION: ask under the present name only; under the present scope only."""
    from vaf.mail.inbound import email_session_id, session_for
    address = "a.b@example.com"
    sid = email_session_id("admin", address, _me()) if form == "with its hex" else "email_admin_a_b_example_com"
    _chat_under(sid, _me(), f"Mail from Bob <{address}>, subject: hi")
    _an_account_came(owner)
    _start()
    assert session_for("dana", address, _me()) == sid
    assert session_for("bob", address, owner.scope("bob")) != sid


def test_a_number_without_a_name_is_the_present_owners(owner):
    """MUTATION: put "admin" in."""
    from vaf.api.whatsapp_routes import _entry_username
    _an_account_came(owner)
    assert _entry_username({"phone_number": "1"}) == "dana"
    assert _entry_username({"user_scope_id": _me()}) == "dana"
    assert _entry_username({"user_scope_id": owner.scope("bob")}) == "bob"
    assert _entry_username({"vaf_username": "carl"}) == "carl"


def test_an_entry_nobody_can_place_does_not_cost_the_page(owner, monkeypatch):
    """MUTATION: let the error through."""
    from vaf.api.whatsapp_routes import _entry_username
    from vaf.core import account_names, config

    def undecided(*a, **k):
        raise account_names.AccountFolderUndecided("two folders")
    monkeypatch.setattr(config, "resolve_caller_username", undecided)
    assert _entry_username({"phone_number": "1"}) == ""


# ── what both sides have, and what nobody may have ────────────────────────────────────

def test_other_peoples_voices_come_along(owner):
    """MUTATION: move the owner's own only."""
    folder = owner.vaf / "speaker_profiles"
    for scope, who in ((PLACEHOLDER, "carla"), ("new", "carla"), (PLACEHOLDER, "emil")):
        place = folder / scope / "others" / who
        place.mkdir(parents=True, exist_ok=True)
        (place / "profile.json").write_text(json.dumps(scope == "new"), "utf-8")
    _an_account_came(owner)
    (folder / "new").rename(folder / _me())
    _start()
    there = {p.parent.name: json.loads(p.read_text("utf-8"))
             for p in (folder / _me() / "others").glob("*/profile.json")}
    assert there == {"carla": True, "emil": False}


@pytest.mark.parametrize("lane", ["", "cli:"])
def test_a_shared_room_keeps_its_owner_and_its_members(owner, lane):
    """MUTATION: change the owner only; compare the owner without taking the lane off."""
    from vaf.core.a2a.room import Room, owner_tenant
    from vaf.core.a2a.store import iter_room_stores
    Room.create(owner_scope=_me(), topic="tea")
    (store,) = iter_room_stores()
    assert owner_tenant(lane + PLACEHOLDER) == PLACEHOLDER, "PRECONDITION"
    store.update_manifest(owner_scope=lane + PLACEHOLDER, tenants=[PLACEHOLDER, owner.scope("bob")])
    _an_account_came(owner)
    _start()
    (store,) = iter_room_stores()
    record = store.manifest()
    assert record["owner_scope"] == _me() and sorted(record["tenants"]) == sorted([_me(), owner.scope("bob")])


def test_a_book_begun_again_keeps_the_new_reading(owner):
    """MUTATION: put the earlier one over it."""
    from vaf.core.learn_ledger import LearnLedger
    _ledger(owner, "tea")
    earlier = LearnLedger.path_for("tea", PLACEHOLDER)
    _an_account_came(owner)
    _ledger(owner, "tea")
    mine = LearnLedger.path_for("tea", _me())
    mine.write_text(json.dumps({**json.loads(mine.read_text("utf-8")), "total_pages": 77}), "utf-8")
    _start()
    assert json.loads(mine.read_text("utf-8"))["total_pages"] == 77 and earlier.exists()


@pytest.mark.parametrize("trouble", ["another sign-in", "the key ring cannot be read",
                                     "the present one cannot be read"])
def test_a_sign_in_is_never_lost(owner, monkeypatch, trouble):
    """MUTATION: clear the earlier record without looking; read it through `oauth_record`."""
    from vaf.core import data_keyring, mcp_oauth, mcp_secrets
    _sign_in(owner, "tea")
    earlier, count = mcp_oauth.account_key(_me()), []
    _an_account_came(owner)
    mine = mcp_oauth.account_key(_me())
    real = data_keyring.peek_data_secret
    again = trouble != "the key ring cannot be read"
    if again:
        mcp_secrets.set_oauth_record("tea", mine, {"tokens": "milk"})
    if trouble != "another sign-in":
        def refuses(name):
            if again and not name.endswith(mine):
                return real(name)
            count.append(name)
            raise RuntimeError("cannot be opened")
        monkeypatch.setattr(data_keyring, "peek_data_secret", refuses)
    _start()
    monkeypatch.setattr(data_keyring, "peek_data_secret", real)
    assert mcp_secrets.oauth_record("tea", earlier) == {"tokens": "tea"}
    assert bool(count) == (trouble != "another sign-in")
    if again:
        assert mcp_secrets.oauth_record("tea", mine) == {"tokens": "milk"}
    else:
        _start()
        assert _sign_in_found(owner) == ["tea"]


def test_an_environment_without_its_container_is_the_owners(owner):
    """MUTATION: ask for the present scope only."""
    from vaf.core.environments import get_environment_manager
    _environment(owner, "tea")
    (env,) = (c["id"] for c in owner.docker.containers.values())
    path = owner.vaf / "environments" / f"{env}.json"
    path.write_text(json.dumps({**json.loads(path.read_text("utf-8")), "kind": "project"}), "utf-8")
    _an_account_came(owner)
    manager = get_environment_manager()
    assert manager._recorded_leftover(_me(), env, False).id == env
    assert manager._recorded_leftover(owner.scope("bob"), env, False) is None


@pytest.mark.parametrize("entry", ["cut off", "through", "unreadable"])
def test_the_name_of_an_account_whose_deletion_was_cut_off_is_taken(owner, entry):
    """MUTATION: do not ask the list of deleted accounts; take an unreadable one for an empty one."""
    from vaf.core import account_end
    kept = owner.app / "users" / "admin" / "soul.md"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("hers", "utf-8")
    _an_account_came(owner)
    account_end._put({**account_end._new_entry("77777777-0000-0000-0000-000000000000", "admin"),
                      "name_freed": entry == "through"})
    if entry == "unreadable":
        account_end._record_path().write_bytes(b"{cut")
    _start()
    assert kept.exists() == (entry != "through")


def test_a_finished_name_is_given_to_nobody(owner):
    """The owner's contacts go on in chats that carry it. MUTATION: reserve the unfinished ones only."""
    from vaf.core.account_names import AccountNameRefused, check_account_name
    _an_account_came(owner)
    _edit_config(lambda c: c.update(local_admin_former={"names": [], "names_done": ["eve"]}))
    with pytest.raises(AccountNameRefused):
        check_account_name("Eve", [("dana", _me())])
    assert check_account_name("frida", [("dana", _me())]) == "frida"


def test_a_name_another_account_has_by_now_ends_with_that_account(owner):
    """It is not one of the owner's any more: deleting the account for good takes its folder.
    MUTATION: write every name that is off the list down as the owner's."""
    from vaf.core.config import former_owner_names
    owner.add("eve")
    hers = owner.app / "users" / "eve" / "soul.md"
    hers.parent.mkdir(parents=True, exist_ok=True)
    hers.write_text("hers", "utf-8")
    _an_account_came(owner)
    _edit_config(lambda c: c.update(local_admin_former={"names": ["eve", "frank"]}))
    _start()
    assert hers.exists() and "eve" not in former_owner_names() and "frank" in former_owner_names()
    owner.delete("eve")
    assert not hers.exists()


@pytest.mark.parametrize("recorded", [True, False])
def test_a_whatsapp_login_comes_only_from_a_name_that_was_written_down(owner, recorded):
    """The profile comes either way. MUTATION: move the login of a name that was only looked for."""
    from vaf.core.whatsapp_auth import get_whatsapp_auth_dir
    folder = get_whatsapp_auth_dir("admin")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "creds.json").write_text("{}", "utf-8")
    FOUND["soul"][0](owner, "tea")
    _an_account_came(owner)
    if recorded:
        _edit_config(lambda c: c.update(local_admin_former={"names": ["admin"]}))
    _start()
    _start()
    assert (folder / "creds.json").exists() is not recorded
    assert (get_whatsapp_auth_dir("dana") / "creds.json").exists() is recorded
    assert (owner.app / "users" / "dana" / "soul.md").exists()
    assert json.loads(Config.CONFIG_FILE.read_text("utf-8"))["local_admin_former"]["admin_done"]


# ── the memories ─────────────────────────────────────────────────────────────────────

def test_the_memories_are_asked_for_with_the_claimed_scopes_only(owner):
    """MUTATION: ask without a scope to claim."""
    _an_account_came(owner)
    _start()
    assert owner.asked == [((PLACEHOLDER,), _me())]


def test_memories_and_chunks_change_in_one_transaction(house, monkeypatch):     # noqa: F811
    """A cached profile that cannot be removed now stops the move, or it would stay as it was.
    MUTATION: leave out the chunks; commit in between; leave out the old scope; remove the cached
    profile after the transaction."""
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from sqlalchemy.dialects import postgresql
    from vaf.memory import database, rag
    seen = []

    class Db:
        async def execute(self, statement):
            done = statement.compile(dialect=postgresql.dialect())
            seen.append((str(done), done.params))
            return SimpleNamespace(rowcount=2)

    @asynccontextmanager
    async def owner_db():
        seen.append("begin")
        yield Db()
        seen.append("commit")
    monkeypatch.setattr(database, "get_owner_db", owner_db)
    cache = Config.APP_DIR / "user_profile_cache" / f"{house.scope('dana')}.txt"
    cache.parent.mkdir(exist_ok=True)
    cache.write_text("old", "utf-8")
    with monkeypatch.context() as held:
        held.setattr(Path, "unlink", lambda *a, **k: (_ for _ in ()).throw(PermissionError("in use")))
        with pytest.raises(PermissionError):
            asyncio.run(rag.reown_memories([PLACEHOLDER], house.scope("dana")))
    assert "commit" not in seen and cache.exists()
    seen.clear()
    assert asyncio.run(rag.reown_memories([PLACEHOLDER, "not-a-uuid"], house.scope("dana"))) == 2
    begin, memories, chunks, commit = seen
    assert (begin, commit) == ("begin", "commit")
    for (sql, params), table in ((memories, "memories"), (chunks, "chunks")):
        assert sql.startswith(f"UPDATE {table} SET user_scope_id") and "WHERE" in sql
        values = [v for v in params.values()]
        assert uuid.UUID(house.scope("dana")) in values and [uuid.UUID(PLACEHOLDER)] in values
    assert "updated_at=memories.updated_at" in memories[0]
    assert not cache.exists()
    seen.clear()
    assert asyncio.run(rag.reown_memories(["not-a-uuid"], house.scope("dana"))) == 0 and seen == []


def test_a_database_that_does_not_answer_is_asked_again(house, monkeypatch, caplog):     # noqa: F811
    """MUTATION: let the error out."""
    from vaf.memory import rag
    asked = []

    async def down(former, scope):
        asked.append(former)
        raise ConnectionRefusedError("no")
    monkeypatch.setattr(rag, "reown_memories", down)
    for _ in range(2):
        owner_data._claim_memories((PLACEHOLDER,), house.scope("dana"))
    assert len(asked) == 2 and "keep their owner" in caplog.text


# ── two starts, many entries, chance ─────────────────────────────────────────────────

def test_two_starts_at_once(owner, monkeypatch):
    """MUTATION: do without the lock."""
    import threading
    from vaf.auth import owner_data
    real, inside, most = owner_data.CLAIMS[("vaf", "reminders")], [], []

    def slowly(old, new):
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.3)
        real(old, new)
        inside.pop()
    monkeypatch.setitem(owner_data.CLAIMS, ("vaf", "reminders"), slowly)
    for name in SCOPED:
        FOUND[name][0](owner, "tea")
    _an_account_came(owner)
    gate, raised = threading.Barrier(2), []

    def start():
        try:
            gate.wait()
            _start()
        except BaseException as e:  # noqa: BLE001 - a thread keeps its error to itself
            raised.append(e)
    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert raised == [] and not any(t.is_alive() for t in threads)
    assert {name: FOUND[name][1](owner) for name in SCOPED} == {name: ["tea"] for name in SCOPED}
    assert len([n for n in _notices() if "automations" in n[0]]) == 1
    assert set(most) == {1}, "both were in the stores together"


def test_two_starts_tell_one_notice_once(owner, monkeypatch):
    """Both see that there is one, and one of them gets it. MUTATION: ask first and take it then."""
    from collections import deque

    class Raced(deque):
        def __bool__(self):
            return True

        def __len__(self):
            return 1
    notice = ("mail_left_behind", False, lambda forms: forms[0])
    monkeypatch.setattr(owner_data, "_notices", Raced([notice]))
    said = []
    owner_data._tell(_me(), said.append)
    owner_data._tell(_me(), said.append)
    assert len(said) == 1


WRITERS = {
    "request added": ("thinking_requests", lambda m, i, s: m.add_request(s, "late?", 1)),
    "request status": ("thinking_requests", lambda m, i, s: m.update_request_status(s, i, "done")),
    "request reply": ("thinking_requests", lambda m, i, s: m.record_reply(s, i, "yes")),
    "request asked again": ("thinking_requests", lambda m, i, s: m.reopen_for_reconfirm(s, i)),
    "request chat": ("thinking_requests", lambda m, i, s: m.set_request_session(s, i, "chat")),
    "request follow-up": ("thinking_requests", lambda m, i, s: m.bump_followup(s, i)),
    "suggestion added": ("thinking_suggestions", lambda m, i, s: m.add_suggestion(s, "late", "late")),
    "suggestion changed": ("thinking_suggestions", lambda m, i, s: m.mark_action_taken(s, i)),
    "reminder added": ("reminders", lambda m, i, s: m.create_reminder(
        s, "dana", "late", (datetime.now() + timedelta(days=3)).isoformat())),
    "reminder cancelled": ("reminders", lambda m, i, s: m.cancel_reminder(s, i)),
    "reminder claimed": ("reminders", lambda m, i, s: m._claim_due(s, datetime.now())),
    "reminder outcome": ("reminders", lambda m, i, s: m._record_outcome(s, i, "sent")),
}


@pytest.mark.parametrize("machine", [True, False], ids=["with the machine's lock", "without it"])
@pytest.mark.parametrize("writer", WRITERS)
def test_every_writer_of_a_list_waits_for_the_one_before(owner, monkeypatch, writer, machine):
    """So none writes over what the claim, or another writer, puts there. Where the machine's lock
    cannot be had, the threads of this process still take turns. MUTATION: take the lock from any
    one writer; do without the lock of the process."""
    import contextlib
    import importlib
    import threading
    from vaf.core import secure_store
    store, write = WRITERS[writer]
    module = importlib.import_module(f"vaf.core.{store}")
    fill, entries = {"thinking_requests": (_request, "list_requests"), "reminders": (_reminder, "list_reminders"),
                     "thinking_suggestions": (_suggestion, "list_suggestions")}[store]
    fill(owner, "tea")
    entry = getattr(module, entries)(_me())[0]["id"]
    if not machine:
        monkeypatch.setattr(secure_store, "machine_lock", lambda *a, **k: contextlib.nullcontext(False))
    began, done, wrong = threading.Event(), threading.Event(), []

    def late():
        began.set()
        try:
            write(module, entry, _me())
        except Exception as e:  # noqa: BLE001 - a thread keeps its error to itself
            wrong.append(e)
        done.set()
    with secure_store.store_lock(store):
        thread = threading.Thread(target=late)
        thread.start()
        assert began.wait(10) and not done.wait(0.3), "it did not wait"
    assert done.wait(30) and wrong == []
    thread.join(30)


def test_a_writer_may_call_another_writer_of_its_store(monkeypatch):
    """MUTATION: a lock its own thread cannot take twice."""
    import contextlib
    import threading
    from vaf.core import secure_store
    monkeypatch.setattr(secure_store, "machine_lock", lambda *a, **k: contextlib.nullcontext(True))
    through = threading.Event()

    def nested():
        with secure_store.store_lock("nested"), secure_store.store_lock("nested"):
            through.set()
    threading.Thread(target=nested, daemon=True).start()
    assert through.wait(5)


def test_many_entries_are_merged_in_a_time_that_grows_with_them():
    """MUTATION: compare each entry with the whole list."""
    from command_cost import best_cpu_time, cpu_clock_step
    from vaf.core.data_files import merge_entries

    def merge(count):
        sides = [[{"id": f"{side}{n}", "text": "x" * 200, "n": n} for n in range(count)] for side in "ab"]
        return lambda: merge_entries(*sides)
    assert len(merge(2000)()) == 4000
    short = max(best_cpu_time(merge(1000)), 4 * cpu_clock_step())
    long = best_cpu_time(merge(8000), bound=24 * short)
    assert long <= 24 * short, f"{short:.4f} s became {long:.4f} s"


def _draw(rng):
    """Two lists with equal, clashing, missing and odd ids, and broken entries."""
    def entry():
        kind = rng.randrange(8)
        if kind == 0:
            return rng.choice([None, 7, "text", ["a"], {}])
        out = {"text": rng.choice("abcdef") * rng.randrange(1, 4)}
        if kind > 1:
            out["id"] = rng.choice([f"i{rng.randrange(6)}"] * 5 + [None, 3])
        return out
    own, other = [], []
    for side in (own, other):
        for _ in range(rng.randrange(7)):
            e = entry()
            if e not in side and not (isinstance(e, dict) and isinstance(e.get("id"), str)
                                      and e["id"] in [x.get("id") for x in side if isinstance(x, dict)]):
                side.append(e)
    other += [e for e in own if rng.random() < .3 and e not in other and not (
        isinstance(e, dict) and isinstance(e.get("id"), str)
        and e["id"] in [x.get("id") for x in other if isinstance(x, dict)])]
    return own, other


def merge_mismatches(draws, seed):
    """Merged, stopped before the source went, and merged again."""
    import random
    from vaf.core.data_files import merge_entries
    rng, bad = random.Random(seed), []

    def content(e):
        return json.dumps({k: v for k, v in e.items() if k != "id"} if isinstance(e, dict)
                          and isinstance(e.get("id"), str) else e, sort_keys=True)
    for n in range(draws):
        own, other = _draw(rng)
        merged = merge_entries(own, other)
        ids = [e["id"] for e in merged if isinstance(e, dict) and isinstance(e.get("id"), str)]
        want = sorted([content(e) for e in own] + [content(e) for e in other if e not in own])
        if (merged[:len(own)] != own or len(ids) != len(set(ids))
                or sorted(map(content, merged)) != want
                or merge_entries(merged, other) != merged):
            bad.append((n, own, other, merged))
    return bad


def test_merging_by_chance_loses_and_doubles_nothing():
    """MUTATION: compare by id only; leave a clash under its id; make a new id by chance."""
    assert merge_mismatches(300, 20270101) == []
