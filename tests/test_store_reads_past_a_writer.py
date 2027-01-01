# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A store file that cannot be read now is neither missing nor empty.

THE DEFECT, measured behind tests/windows_file_semantics.py. Windows refuses to open a file in
the last moment of its replace. The readers of the stores took that for an answer: `Config.load`
gave the defaults, and the next save of one setting wrote all of them over the provider, the
model and the sign-in secret; an appended notification dropped every earlier one; the clean-up
of the handoff bundles deleted the bundle; the paired devices, the reminders and the trust
grants read as none. A chat raised, so it was never replaced by an empty one (only a missing
file creates a chat), but it was missing from the list and its load failed.

THE RULE. Every reader of a file VAF replaces goes through `secure_store.read_past_a_writer`:
on Windows a refusal is waited out, 75 ms at most, because a reader may stand on the event
loop. A file that stays refused raises. Whoever reads a store to change and write it lets that
error through and writes nothing; who only reads may answer without it.

MUTATIONS, each turns the named test red:
- `read_past_a_writer` without the wait -> every case of test_a_store_is_read_past_a_writer;
- `_load(..., to_write=True)` without the argument, for one store
  -> that store's case of test_a_store_that_stays_unreadable_is_not_written_over;
- `Config.load` answers DEFAULTS after a refused read -> test_the_settings_of_a_running_process;
- leave `_last_known` alone in `_write_config_file`, or ignore `_writes` in a read
  -> test_the_last_known_settings_include_what_this_process_wrote;
- drop `_waited_in_vain` -> test_a_process_without_settings_waits_for_them_once;
- answer plain DEFAULTS for a refused file, or do not ask for UNREAD_KEY in `save`
  -> test_settings_loaded_from_an_unreadable_file_are_never_saved;
- drop `_stays_refused` -> test_a_reader_waits_a_short_time_and_once;
- a plain read back in a store module -> test_no_store_file_is_read_past_the_helper.
"""
import ast
import asyncio
import copy
import errno
import io
import json
import re
import threading
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import windows_file_semantics
from fake_clock import only_on_thread
from vaf.core import data_files, secure_store
from vaf.core.config import Config
from vaf.core.ftp import FtpError
from vaf.core.platform import Platform

SCOPE = "ab12cd34-0000-4000-8000-000000000001"
REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """The store folders of this test, plaintext at rest, and the retry of Windows."""
    root = tmp_path / "home"
    for name in ("app", "data", "config"):
        (root / name).mkdir(parents=True)
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: root / "app"))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: root / "data"))
    monkeypatch.setattr(Platform, "config_dir", staticmethod(lambda: root / "config"))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: root))
    monkeypatch.setattr(Config, "APP_DIR", root / "app")
    monkeypatch.setattr(Config, "CONFIG_FILE", root / "app" / "config.json")
    monkeypatch.setattr(Config, "_filelock", None)
    monkeypatch.setattr(Config, "_observers", [])
    monkeypatch.setattr(Config, "_last_known", ("", ""))
    monkeypatch.setattr(Config, "_waited_in_vain", "")
    monkeypatch.setattr(secure_store, "_stays_refused", set())
    Config.CONFIG_FILE.write_text(json.dumps({
        "provider": "openai", "api_model_openai": "gpt-x", "file_encryption_enabled": False,
        "local_network_jwt_secret": "synthetic", "config_format_version": 99}), encoding="utf-8")
    windows_file_semantics.retry_like_windows(monkeypatch)
    return root


# ── the stores: seeded with one entry, read, changed ─────────────────────────────────

def _chats(home):
    from vaf.core.session import Session, SessionManager
    mgr = SessionManager(storage_dir=str(home / "chats"))
    mgr.save(Session(id="web_green123456", name="My chat"), sync_state=False)
    return mgr, home / "chats" / "web_green123456.json"


def chat(home):
    mgr, path = _chats(home)
    return path, lambda: mgr.load("web_green123456").name, "My chat", None


def chat_list(home):
    mgr, path = _chats(home)
    return path, lambda: [row["name"] for row in mgr.list()], ["My chat"], None


def settings(home):
    return Config.CONFIG_FILE, lambda: Config.get("api_model_openai"), "gpt-x", \
        lambda: Config.set("speech_language", "de-DE")


def room(home):
    from vaf.core.a2a.store import RoomStore
    store = RoomStore("room-x", base=home / "rooms")
    store.manifest_path.parent.mkdir(parents=True)
    data_files.write_json_atomic(store.manifest_path, {"title": "t"})
    return store.manifest_path, lambda: store.manifest()["title"], "t", \
        lambda: store.update_manifest(title="new")


def bundles(home):
    from vaf.core import handoff_bundle
    made = handoff_bundle.create(SCOPE, history=[], summary="s")
    path = handoff_bundle._dir(SCOPE) / f"{made['id']}.json"
    return path, lambda: handoff_bundle._read(path)["summary"], "s", \
        lambda: handoff_bundle.cleanup(SCOPE)


def devices(home):
    from vaf.core.app_link import devices
    devices._save({**devices._empty(), "devices": [{"device_id": "d", "user_scope_id": SCOPE}]})
    return devices._path(), lambda: [d["device_id"] for d in devices.all_devices()], ["d"], \
        lambda: devices.chat_key(SCOPE)


def spooled_file(home):
    from vaf.core.app_link import devices, spool
    record = spool.stage("0c0c0c0c-0000-4000-8000-000000000001", "a.txt", b"content")
    devices._save({**devices._empty(), "spool": {"0c0c0c0c-0000-4000-8000-000000000001": {**record, "scope": SCOPE}}})
    path = spool._blob("0c0c0c0c-0000-4000-8000-000000000001")
    return path, lambda: spool.read("0c0c0c0c-0000-4000-8000-000000000001"), b"content", lambda: spool.read("0c0c0c0c-0000-4000-8000-000000000001")


def notifications(home):
    from vaf.core import user_notifications as un
    un.append_notification(SCOPE, "thinking", "first")
    return un._file_path(SCOPE), lambda: [n["title"] for n in un.get_notifications(SCOPE)], \
        ["first"], lambda: un.append_notification(SCOPE, "thinking", "second")


def reminders(home):
    from vaf.core import reminders
    at = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
    assert reminders.create_reminder(SCOPE, "alice", "water the plants", at)["ok"]
    return reminders._path(SCOPE), \
        lambda: [r["message"] for r in reminders.list_reminders(SCOPE)], ["water the plants"], \
        lambda: reminders.create_reminder(SCOPE, "alice", "another", at)


def ftp_servers(home):
    from vaf.core import ftp
    ftp._save(SCOPE, {"web.example": {"trust": "pinned", "fingerprint": "SHA256:x"}})
    return ftp.account_dir(SCOPE) / ftp.SERVERS_FILE, \
        lambda: [s["name"] for s in ftp.servers(SCOPE)], ["web.example"], \
        lambda: ftp._remember(SimpleNamespace(name="other.example"), SCOPE, "authority", "")


def briefing(home):
    from vaf.core import front_office_profile as profile
    profile.save_front_office_profile("alice", briefing="open from nine")
    return profile.profile_path("alice"), lambda: profile.front_office_briefing("alice"), \
        "open from nine", \
        lambda: profile.save_front_office_profile("alice", use_general_memory=True)


def grants(home):
    from vaf.core import trust
    trust.set_tool_policy("read_file", "allow", SCOPE)
    return trust._trust_file(SCOPE), lambda: trust.get_tool_policy("read_file", SCOPE), "allow", \
        lambda: trust.set_tool_policy("write_file", "allow", SCOPE)


def custom_tools(home):
    from vaf.core import custom_tools_registry as registry
    registry.register_tool("mine", "mine.py", "alice")
    return registry._manifest_path(), lambda: list(registry.load_manifest()["tools"]), ["mine"], \
        lambda: registry.register_tool("other", "other.py", "alice")


def skills(home):
    from vaf.core import skills_registry as registry
    registry.register_skill("mine", created_by="alice")
    return registry._manifest_path(), lambda: list(registry.load_manifest()["skills"]), ["mine"], \
        lambda: registry.register_skill("other", created_by="alice")


def mcp_servers(home):
    from vaf.core import mcp_registry as registry
    registry.save_mcp_manifest({"servers": {"mine": {"command": "x"}, "other": {"command": "y"}}})
    return registry.get_mcp_manifest_path(), \
        lambda: sorted(registry.load_mcp_manifest()["servers"]), ["mine", "other"], \
        lambda: registry.upsert_server("new", command="python")


def spend(home):
    from vaf.core import cost
    cost.record_spend(SCOPE, cost.CostEstimate(1.5, True, model="m"))
    return cost._ledger_path(SCOPE), lambda: cost.spent_today(SCOPE), 1.5, \
        lambda: cost.record_spend(SCOPE, cost.CostEstimate(0.5, True, model="m"))


def credentials(home):
    store = secure_store.SecureBlobStore("probe", home / "data" / "probe.enc")
    store.update(lambda blob: blob.__setitem__("mail", "one"))
    return store.enc_path, lambda: store.load(), {"mail": "one"}, \
        lambda: store.update(lambda blob: blob.__setitem__("cloud", "two"))


def github_tokens(home):
    from vaf.github import credential_github as github
    github._save_fallback_data({"one": "token"})
    return github._get_fallback_path(), github._load_fallback_data, {"one": "token"}, \
        lambda: github.set_github_oauth_tokens("two", "token")


def certificate_authority(home):
    from vaf.network import ssl_utils
    folder = home / "ssl"
    folder.mkdir()
    made = ssl_utils._load_or_create_ca(folder)[1].serial_number
    return folder / "ca.pem", lambda: ssl_utils._load_or_create_ca(folder)[1].serial_number, made, \
        lambda: ssl_utils._load_or_create_ca(folder)


def suggestions(home):
    from vaf.cli.autosuggest import SmartAutoSuggest
    path = home / "autosuggest.json"
    data_files.write_json_atomic(path, {"good": {"morning": 1}})

    def learn():
        fresh = SmartAutoSuggest(path)
        fresh.learn("something else")
        fresh.flush()
    return path, lambda: list(SmartAutoSuggest(path).learned_phrases), ["good"], learn


def retrain_queue(home):
    from vaf.whare_wananga import retrain
    assert retrain.enqueue("read_file")
    return retrain._queue_path(), lambda: list(retrain._load_queue()), ["read_file"], \
        lambda: retrain.enqueue("write_file")


def run_log(home):
    from vaf.core import automation
    task = home / "tasks" / "t1.json"
    task.parent.mkdir()
    task.write_bytes(b"{}")

    def run(status):
        automation.append_run_log(task, status=status, started_at="2026-01-01T00:00:00",
                                  duration_seconds=1.0)
    run("success")
    return automation._run_log_path(task), \
        lambda: [r["status"] for r in automation.load_run_log(task)], ["success"], \
        lambda: run("error")


def mail_sign_ins(home):
    from vaf.core import oauth_pkce
    oauth_pkce._STATE_FILE = None
    oauth_pkce._save_states({"one": {"provider": "gmail", "created_at": time.time()}})
    return oauth_pkce._state_path(), lambda: list(oauth_pkce._load_states()), ["one"], \
        lambda: oauth_pkce.get_authorization_url("gmail", "http://127.0.0.1/cb")


def cloud_sign_ins(home):
    from vaf.cloud import oauth_cloud
    oauth_cloud._save_states({"one": {"provider": "google_drive", "created_at": time.time()}})
    return oauth_cloud._state_path(), lambda: list(oauth_cloud._load_states()), ["one"], \
        lambda: oauth_cloud.get_authorization_url("google_drive", "http://127.0.0.1/cb")


def learned_document(home):
    from vaf.core.learn_ledger import LearnLedger

    def new(checksum):
        return LearnLedger(doc_tag="doc", user_scope_id=SCOPE, content_sha256=checksum,
                           source_path="a.pdf", session_id="", total_pages=1, batch_pages=1,
                           total_batches=1)
    new("x").save()

    def go_on():
        ledger = LearnLedger.load("doc", SCOPE, to_write=True) or new("y")
        ledger.source_path = "b.pdf"
        ledger.save()
    return LearnLedger.path_for("doc", SCOPE), \
        lambda: LearnLedger.load("doc", SCOPE).content_sha256, "x", go_on


def tool_knowledge(home):
    from vaf.whare_wananga import store
    store.save({**store.new_record("read_file"), "status": "confirmed"})

    def train():
        rec = store.load("read_file", to_write=True) or store.new_record("read_file")
        rec["uses"] += 1        # the time of a save alone is no change, see the frozen clock below
        store.save(rec)
    return store._path("read_file"), lambda: store.load("read_file")["status"], "confirmed", train


def device_authority(home):
    from vaf.core.app_link import pki
    made = pki.device_ca()[1].serial_number
    return pki._ssl_dir() / pki.DEVICE_CA_CERT, lambda: pki.device_ca()[1].serial_number, made, \
        pki.device_ca


def summarized_chats(home):
    from vaf.memory import rag
    rag._save_compaction_state({"web_green123456": 30})

    def summarized():
        state = rag._load_compaction_state()
        rag._save_compaction_state({**state, "web_ab12cd34": 15})
    return home / "app" / "compaction_state.json", rag._load_compaction_state, \
        {"web_green123456": 30}, summarized


STORES = [chat, chat_list, settings, room, bundles, devices, spooled_file, notifications,
          reminders, ftp_servers, briefing, grants, custom_tools, skills, mcp_servers, spend,
          credentials, github_tokens, certificate_authority, suggestions, retrain_queue, run_log, mail_sign_ins,
          cloud_sign_ins, learned_document, tool_knowledge, device_authority,
          summarized_chats]


@pytest.mark.parametrize("store", STORES, ids=lambda s: s.__name__)
def test_a_store_is_read_past_a_writer(home, monkeypatch, store):
    """In the last moment of a replace the reader gets what is in the file."""
    path, read, expected, _change = store(home)
    content = path.read_bytes()
    seam, writer = windows_file_semantics.write_until_the_first_retry(
        monkeypatch, home, path, lambda: secure_store._atomic_write_bytes(path, content))

    assert read() == expected
    writer.join(10)
    assert seam.refusals >= 1, "the reader never met the writer"


@pytest.mark.parametrize("error", [windows_file_semantics.ACCESS_DENIED,
                                   (errno.EMFILE, "Too many open files")], ids=["refused", "emfile"])
@pytest.mark.parametrize("store", [s for s in STORES if s not in (chat, chat_list)],
                         ids=lambda s: s.__name__)
def test_a_store_that_stays_unreadable_is_not_written_over(home, monkeypatch, store, error):
    """Refused for good, then changed: the file keeps what it held, whatever the lane answers.
    Readable again, the same change works. A process out of file handles says as little about
    the file as a refusal does. MUTATION: `except PermissionError` in one store - red."""
    # Windows' clock moves in steps of about 15 ms, so both saves can carry the same time.
    from vaf.whare_wananga import store as tool_records
    monkeypatch.setattr(tool_records, "_now_iso", lambda: "2026-01-01T00:00:00+00:00")
    path, read, expected, change = store(home)
    before = path.read_bytes()
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, path, error=error)
    try:
        change()
    except (OSError, RuntimeError, FtpError):       # as a refused write of these lanes does
        pass
    refused.clear()
    assert path.exists() and path.read_bytes() == before
    change()
    after = read()
    if store in (bundles, spooled_file, certificate_authority, device_authority):
        assert path.read_bytes() == before and after == expected    # these lanes write nothing
        return
    assert path.read_bytes() != before, "the change was not written once the file read again"
    if isinstance(expected, list):
        assert set(expected) <= set(after)
    elif isinstance(expected, dict):
        assert expected.items() <= after.items()
    else:
        assert after == {spend: 2.0, room: "new"}.get(store, expected)


@pytest.mark.parametrize("store", [s for s in STORES if s not in (
    chat, chat_list, room, bundles, spooled_file, certificate_authority, device_authority)],
    ids=lambda s: s.__name__)
def test_a_file_that_goes_while_it_is_opened_is_a_missing_one(home, monkeypatch, store):
    """Seen a moment ago, gone when it is opened: a missing file is an empty store, for a change
    as for a read, and no error. MUTATION: treat it as a refusal in one store - red."""
    path, _read, _expected, change = store(home)
    before = path.read_bytes()
    gone = windows_file_semantics.refuse_reads(
        monkeypatch, path, error=(errno.ENOENT, "No such file or directory"))
    change()
    gone.clear()
    assert path.read_bytes() != before, "the change was not written"


@pytest.mark.parametrize("code", [errno.EACCES, errno.EMFILE, errno.EIO])
def test_settings_that_could_not_be_read_say_so(home, monkeypatch, code):
    """Whatever kept the file from being read, in a process that never read it. A missing file
    is a new installation and carries no mark. MUTATION: mark a refusal only - red."""
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(
        monkeypatch, Config.CONFIG_FILE, error=(code, "not now"))
    assert Config.UNREAD_KEY in Config.load()
    refused.clear()
    assert Config.UNREAD_KEY not in Config.load()
    windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE,
                                        error=(errno.ENOENT, "No such file or directory"))
    assert Config.UNREAD_KEY not in Config.load()


def test_a_chat_that_stays_unreadable_is_not_replaced_by_an_empty_one(home, monkeypatch):
    """Only a missing file makes a new chat."""
    mgr, path = _chats(home)
    before = path.read_bytes()
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    windows_file_semantics.refuse_reads(monkeypatch, path)
    with pytest.raises(PermissionError):
        mgr.append_background_message("web_green123456", "hello", create=True, user_scope_id=SCOPE)
    monkeypatch.undo()
    assert path.read_bytes() == before


# ── the settings ─────────────────────────────────────────────────────────────────────

def test_the_settings_of_a_running_process(home, monkeypatch):
    """Refused for longer than a reader waits, the settings are the ones read last, not the
    defaults, so no lane falls back to the local model for a moment."""
    assert Config.get("provider") == "openai"
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    assert (Config.get("provider"), Config.get("api_model_openai")) == ("openai", "gpt-x")


def _merged_into_good_settings(loaded):
    """What a save of the web page writes: the settings it was sent, all of them sent back."""
    page = json.loads(json.dumps(Config.config_for_user(loaded, SCOPE, "admin")))
    return Config.merge_preserving_nonempty_sensitive(Config.load(), page)


@pytest.mark.parametrize("before_the_save", [
    lambda loaded: loaded,
    lambda loaded: {**loaded, "speech_language": "de-DE"},
    dict,
    copy.deepcopy,
    lambda loaded: Config.merge_preserving_nonempty_sensitive(loaded, {"n_ctx": 65536}),
    _merged_into_good_settings,
], ids=["as loaded", "spread", "dict", "deepcopy", "merged", "back from the page"])
def test_settings_loaded_from_an_unreadable_file_are_never_saved(home, monkeypatch, before_the_save):
    """A process that never read the file has only the defaults to answer with. Whatever is
    read, by anyone, before they are saved, and however the caller copies them: they are not
    written over the settings. Settings loaded afterwards are saved."""
    before = Config.CONFIG_FILE.read_bytes()
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    loaded = Config.load()
    assert loaded["provider"] == Config.DEFAULTS["provider"]
    refused.clear()

    assert Config.get("provider") == "openai"           # a read that works, in between
    with pytest.raises(PermissionError, match="Load them again.* read access"):
        Config.save(before_the_save(loaded))
    assert Config.CONFIG_FILE.read_bytes() == before

    Config.set("speech_language", "de-DE")
    Config.save({**Config.load(), "n_ctx": 65536})
    stored = json.loads(Config.CONFIG_FILE.read_bytes())
    assert (stored["provider"], stored["speech_language"], stored["n_ctx"]) == ("openai", "de-DE", 65536)
    assert Config.UNREAD_KEY not in stored


@pytest.mark.parametrize("role", ["admin", "user"])
def test_a_page_that_shows_defaults_cannot_save_them(home, monkeypatch, role):
    """Sent to a page while the file could not be read, sent back after it can. A non-admin's
    save drops the keys it does not know, so the mark is looked for before that. MUTATION: do
    not ask for UNREAD_KEY in `require_save_body` - red."""
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    page = json.loads(json.dumps(Config.config_for_user(Config.load(), SCOPE, role)))
    refused.clear()
    with pytest.raises(ValueError, match="Load them again"):
        Config.require_save_body(page)


def test_the_key_probe_asks_the_bytes_it_opens(home, monkeypatch):
    """Encrypted when its head was read, plain text when it was read whole: that says nothing
    about the key. MUTATION: take the answer from the head alone - red."""
    from vaf.core import data_stores
    monkeypatch.setattr(data_files, "_key", lambda: b"k" * 32)
    monkeypatch.setattr(data_stores, "sealed_trees", lambda: {"chats": (home, ("other*.json",))})
    (home / "other.json").write_bytes(b"{}")
    monkeypatch.setattr(data_files, "_head", lambda _p: data_files.FILE_MAGIC)
    assert data_files.key_opens_other_files(home / "asked.json") is False


def test_a_setting_is_saved_at_the_first_try_after_the_refusal(home, monkeypatch):
    """`Config.set` reads the settings itself, so defaults answered earlier are none of its
    business. MUTATION: refuse a set because of an earlier load - red."""
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    Config.load()
    refused.clear()
    Config.set("speech_language", "de-DE")
    stored = json.loads(Config.CONFIG_FILE.read_bytes())
    assert (stored["provider"], stored["speech_language"]) == ("openai", "de-DE")


def test_a_broken_settings_file_can_be_replaced_after_a_refusal(home, monkeypatch):
    """Refused first, then readable and not JSON: a save repairs it, as without the refusal.
    MUTATION: keep a refusal in mind until a read parses - red."""
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    Config.load()
    refused.clear()
    Config.CONFIG_FILE.write_text("{cut off", encoding="utf-8")
    Config.save({**Config.load(), "provider": "anthropic"})
    assert json.loads(Config.CONFIG_FILE.read_bytes())["provider"] == "anthropic"


def test_a_migration_is_not_written_from_what_was_known_last(home, monkeypatch):
    """The file is refused for the load and readable for the write: the migrated settings come
    from the file, with what another process saved meanwhile. MUTATION: migrate `data` - red."""
    from vaf.core import migrations
    monkeypatch.setattr(migrations, "CONFIG_FORMAT_VERSION", 100)
    monkeypatch.setattr(migrations, "CONFIG_MIGRATIONS", [(100, lambda c: {**c, "migrated": True})])
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    old = json.loads(Config.CONFIG_FILE.read_bytes())
    Config._last_known = (str(Config.CONFIG_FILE), json.dumps(old))
    Config.CONFIG_FILE.write_text(json.dumps({**old, "speech_language": "de-DE"}), encoding="utf-8")
    refused = windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    real = Config._read_config_file

    def once_refused(*, last_good):
        data = real(last_good=last_good)
        refused.clear()
        return data

    monkeypatch.setattr(Config, "_read_config_file", once_refused)
    Config.load()
    stored = json.loads(Config.CONFIG_FILE.read_bytes())
    assert (stored["speech_language"], stored["migrated"]) == ("de-DE", True)


def test_a_process_without_settings_waits_for_them_once(home, monkeypatch):
    """Half a second for a file it knows nothing of, and not again for every question the web
    server asks. Read once, the file is waited for again."""
    waited = []
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(waited.append))
    refused = windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    costs = []
    for _ in range(5):
        del waited[:]
        Config.get("provider")
        costs.append(round(sum(waited), 3))
    assert costs == [0.575, 0, 0, 0, 0]
    refused.clear()
    assert Config.get("provider") == "openai" and Config._waited_in_vain == ""


def test_the_last_known_settings_include_what_this_process_wrote(home, monkeypatch):
    """A switch just turned off must not come back for the length of a refusal, neither from
    the read before it nor from one that began before the write and ended after it."""
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    Config.set("speech_tts_enabled", True)
    assert Config.get("speech_tts_enabled") is True
    began, go_on = threading.Event(), threading.Event()
    real = json.loads

    def slow(text, *a, **k):
        if threading.current_thread() is reader:
            began.set()
            go_on.wait(10)
        return real(text, *a, **k)

    reader = threading.Thread(target=lambda: Config._read_config_file(last_good=True), daemon=True)
    monkeypatch.setattr("vaf.core.config.json", SimpleNamespace(
        loads=slow, dumps=json.dumps, load=json.load, JSONDecodeError=json.JSONDecodeError))
    reader.start()
    assert began.wait(10)
    Config.save({**Config.load(), "speech_tts_enabled": False})
    known = real(Config._last_known[1])["speech_tts_enabled"]
    go_on.set()
    reader.join(10)
    windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    assert known is False and Config.get("speech_tts_enabled") is False


def test_the_processes_of_a_sandbox_are_not_forgotten(home, monkeypatch):
    """Written from an empty answer, the commands of a sandbox would run on with nobody to list,
    stop or count them. MUTATION: drop `to_write` at one of the changes, or its `raise` - red."""
    from vaf.core import environments
    manager = environments.EnvironmentManager()
    monkeypatch.setattr(manager, "_state_dir", lambda: home)
    manager._write_procs("env-ab12cd34", {"p": {"label": "server"}})
    path = home / "env-ab12cd34.procs.json"
    assert path.exists() and manager._read_procs("env-ab12cd34") == {"p": {"label": "server"}}
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    windows_file_semantics.refuse_reads(monkeypatch, path)
    assert manager._read_procs("env-ab12cd34") == {}
    with pytest.raises(PermissionError):
        manager._read_procs("env-ab12cd34", to_write=True)

    source = (REPO / "vaf" / "core" / "environments.py").read_text(encoding="utf-8")
    for block in ast.walk(ast.parse(source)):
        if isinstance(block, ast.With) and "_write_procs" in ast.unparse(block):
            assert "_read_procs(env.id)" not in ast.unparse(block), block.lineno


def test_a_source_is_not_replaced_beside_an_unreadable_manifest(home, monkeypatch):
    """The entry follows the file, so a manifest that cannot be read refuses the edit before
    the file changes: the caller's error and the code that runs agree. MUTATION: read the
    manifest without `to_write` before the file is written, in either registry - red."""
    from vaf.core import custom_tools_registry as tools, skills_registry
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    source = tools.save_tool_file("mine.py", "old = 1")
    tools.register_tool("mine", "mine.py", "alice")
    skill = skills_registry.save_skill_md("mine", "old")
    skills_registry.register_skill("mine", created_by="alice")
    windows_file_semantics.refuse_reads(
        monkeypatch, tools._manifest_path(), skills_registry._manifest_path())
    for edit in (lambda: tools.save_tool_file("mine.py", "new = 1"),
                 lambda: tools.update_tool_source("mine", "new = 1", "alice"),
                 lambda: skills_registry.save_skill_md("mine", "new")):
        with pytest.raises(PermissionError):
            edit()
    assert (source.read_text(encoding="utf-8"), skill.read_text(encoding="utf-8")) == ("old = 1", "old")


def test_an_import_does_not_remove_the_skill_it_cannot_register(home, monkeypatch):
    """The manifest is asked while the installed skill is whole. MUTATION: ask for it after the
    folder is gone - red."""
    from vaf.core import skills_registry, threat_db
    from vaf.skills import scanner
    installed = skills_registry.save_skill_md("mine", "old")
    skills_registry.register_skill("mine", created_by="alice")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("mine/SKILL.md", "---\nname: Mine\ndescription: new.\n---\nnew\n")
    bundle = home / "mine.zip"
    bundle.write_bytes(packed.getvalue())
    monkeypatch.setattr(threat_db, "check_skill_folder", lambda _f: None)
    monkeypatch.setattr(scanner, "scan_skill_folder", lambda _f: {"level": "clean", "findings": []})
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    windows_file_semantics.refuse_reads(monkeypatch, skills_registry._manifest_path())
    with pytest.raises(PermissionError):
        skills_registry.import_skill_zip(bundle, created_by="alice")
    assert installed.read_text(encoding="utf-8") == "old"


def test_an_edit_that_happened_is_not_reported_as_refused(home, monkeypatch):
    """The new code is in place, then the manifest is refused: the edit stands and only its
    date is missing. MUTATION: let that error through - red."""
    from vaf.core import custom_tools_registry as tools
    source = tools.save_tool_file("mine.py", "old = 1")
    tools.register_tool("mine", "mine.py", "alice")
    before = tools._manifest_path().read_bytes()
    real, asked = tools.load_manifest, []

    def load(**kwargs):
        asked.append(kwargs)
        if len(asked) == 2:
            raise PermissionError("in use")
        return real(**kwargs)

    monkeypatch.setattr(tools, "load_manifest", load)
    code = ("from vaf.tools.base import BaseTool\n\n\nclass Mine(BaseTool):\n    name = 'mine'\n"
            "    description = 'd'\n    parameters = {}\n\n    def run(self, **kwargs):\n"
            "        return 'new'\n")
    tools.update_tool_source("mine", code, "alice")
    assert len(asked) == 2 and source.read_text(encoding="utf-8") == code
    assert tools._manifest_path().read_bytes() == before


def test_an_approved_call_runs_beside_unreadable_grants(home, monkeypatch):
    """"Allow always" with the real trust file in use: the call runs, the file keeps what it
    held and the next call asks again. MUTATION: let the error through the gate - red."""
    from vaf.core.tool_dispatch import resolve_confirmation_gate
    path = grants(home)[0]
    before = path.read_bytes()
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)
    asked = []

    def gate():
        return resolve_confirmation_gate(
            "write_file", reason="r", args={}, trust_dir=home, interactive=True, session_id="c",
            user_scope_id=SCOPE, decide=lambda *_a: asked.append(1) or "allow_always")

    assert gate() is None and gate() is None and len(asked) == 2
    refused.clear()
    assert path.read_bytes() == before
    assert gate() is None and gate() is None and len(asked) == 3


def test_a_chat_grant_is_revoked_beside_unreadable_stored_ones(home, monkeypatch):
    """It lives in this process alone. The stored ones stay and the caller hears the error.
    MUTATION: leave before the chat grants - red."""
    from vaf.core import trust
    path = grants(home)[0]
    before = path.read_bytes()
    monkeypatch.setattr(trust, "_chat_grants", {})
    trust.grant_tool_for_chat("write_file", SCOPE, "web_green123456")
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)
    with pytest.raises(PermissionError):
        trust.revoke_standing_grants(SCOPE, everything=True)
    refused.clear()
    monkeypatch.setattr("vaf.core.trust._inherited_chat_grants", lambda _k: frozenset())
    assert trust.chat_grants(SCOPE, "web_green123456") == frozenset()
    assert path.read_bytes() == before


def test_a_bundle_that_never_opens_goes_with_its_age(home, monkeypatch):
    """Kept while it may open again, gone when every bundle would have expired. MUTATION: keep
    it for good, or delete it at once - red."""
    import os

    from vaf.core import handoff_bundle
    path, _read, _expected, cleanup = bundles(home)
    broken = path.with_name("broken.json")
    broken.write_bytes(data_files.FILE_MAGIC + b"cut off")
    monkeypatch.setattr(data_files, "_key", lambda: b"k" * 32)
    assert cleanup() == 0 and broken.exists()
    old = time.time() - (handoff_bundle._RETENTION_DAYS + 1) * 86400
    os.utime(broken, (old, old))
    assert cleanup() == 1 and not broken.exists() and path.exists()


def _refused_at_first(monkeypatch, *targets):
    """The first read of the targets is refused for good, every later one works."""
    real, left = secure_store.read_past_a_writer, {Path(t) for t in targets}

    def read(path, *args):
        if Path(path) in left:
            left.discard(Path(path))
            raise PermissionError(13, "Access is denied")
        return real(path, *args)

    monkeypatch.setattr(secure_store, "read_past_a_writer", read)


def test_an_edit_does_not_unshare_a_skill(home, monkeypatch):
    """The entry read before the file is written is refused, the one read after it is not.
    MUTATION: read `prior` with `get_skill_manifest_entry` in `update_skill` - red."""
    from vaf.core import skills_registry
    from vaf.tools.update_skill import UpdateSkillTool
    source = skills_registry.save_skill_md("mine", "old")
    skills_registry.register_skill("mine", created_by="alice", shared_with=["*"],
                                   owner_scope_id=SCOPE)
    before = skills_registry._manifest_path().read_bytes()
    monkeypatch.setattr(skills_registry, "can_user_edit_skill", lambda *_a: True)
    _refused_at_first(monkeypatch, skills_registry._manifest_path())
    with pytest.raises(PermissionError):
        UpdateSkillTool().run(skill_id="mine", name="Mine", description="d", body="Do it.",
                              user_scope_id=SCOPE, username="alice")
    assert skills_registry._manifest_path().read_bytes() == before
    assert source.read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("lane", [mail_sign_ins, cloud_sign_ins], ids=["mail", "cloud"])
def test_the_end_of_a_sign_in_ends_no_other(home, monkeypatch, lane):
    """The callback takes its own state out and writes the rest back. MUTATION: load without
    `to_write` in `exchange_code_for_tokens` - red."""
    from vaf.cloud import oauth_cloud
    from vaf.core import oauth_pkce
    path = lane(home)[0]
    before = path.read_bytes()
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    windows_file_semantics.refuse_reads(monkeypatch, path)
    module, provider = ((oauth_pkce, "gmail") if lane is mail_sign_ins
                        else (oauth_cloud, "google_drive"))
    with pytest.raises(PermissionError):
        module.exchange_code_for_tokens(provider, "code", "two", "http://127.0.0.1/cb")
    monkeypatch.undo()
    assert path.read_bytes() == before


def test_a_training_does_not_start_over_beside_an_unreadable_record(home, monkeypatch):
    """What a tool taught at run time cannot be learned again. MUTATION: load without `to_write`
    in `train_tool` - red."""
    from vaf.whare_wananga import runner
    path = tool_knowledge(home)[0]
    before = path.read_bytes()

    def asked(*_a, **_k):
        raise RuntimeError("the training began")

    tool = SimpleNamespace(name="read_file", description="", parameters={}, query_llm=asked,
                           side_effect_class="none")
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    windows_file_semantics.refuse_reads(monkeypatch, path)
    with pytest.raises(PermissionError):
        runner.train_tool(SimpleNamespace(tools={"read_file": tool}), "read_file")
    monkeypatch.undo()
    assert path.read_bytes() == before


def test_a_refused_save_is_answered_on_both_lanes(home, monkeypatch):
    """The web page and any other interface hear that nothing was saved, and why, and the socket
    stays open for the next save. MUTATION: call `Config.save` without the handler, on either
    lane - red."""
    import jwt
    from fastapi import HTTPException
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    from server_app import shared_app
    from vaf.api import config_routes
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    user = {"user_scope_id": SCOPE, "username": "alice", "role": "admin"}
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "7", **user}, "s" * 32, algorithm="HS256")
    real, refuse = Config.save, [True]

    def save(config):
        if refuse:
            raise PermissionError("config.json could not be read")
        return real(config)

    monkeypatch.setattr(Config, "save", save)
    request = SimpleNamespace(state=SimpleNamespace(user=user))
    with pytest.raises(HTTPException) as answer:
        asyncio.run(config_routes.patch_config({"speech_language": "de-DE"}, request, user))
    assert (answer.value.status_code, answer.value.detail) == (
        503, "Settings not saved: config.json could not be read")

    def saved(ws):
        frames = []

        def pump():
            while not frames:
                frame = ws.receive_json()
                if frame.get("type") == "config_saved":
                    frames.append(frame)

        ws.send_text(json.dumps({"type": "save_config", "config": {"speech_language": "de-DE"}}))
        reader = threading.Thread(target=pump, daemon=True)     # a socket that ended answers nothing
        reader.start()
        reader.join(10)
        assert frames, "no config_saved"
        return frames[0]

    with TestClient(shared_app(), client=("127.0.0.1", 40000)).websocket_connect(
            f"/ws?token={token}") as ws:
        frame = saved(ws)
        assert (frame["status"], frame["error"], frame["requires_refresh"]) == (
            "error", "Settings not saved: config.json could not be read", False)
        refuse.clear()
        assert saved(ws)["status"] == "success"


def test_the_page_says_that_the_settings_were_not_saved():
    """And puts the stored ones back in place of the change it already shows. MUTATION: drop the
    alert or the `get_config` from page.tsx's `config_saved` - red."""
    page = (REPO / "web" / "app" / "page.tsx").read_text(encoding="utf-8")
    start = page.index("data.type === 'config_saved'")
    handler = page[start:page.index("data.type === 'models_list'", start)]
    assert "type: 'get_config'" in handler[:handler.index("data.status === 'error'")]
    assert "alert(tMain('settingsSaveFailed'))" in handler


def test_a_refused_word_list_is_joined_by_the_timer(home, monkeypatch):
    """Refused at the load, a credential forgotten, readable again, then the debounced write on
    its own thread: it ends, the file holds what it held and what was learned, without the
    credential. MUTATIONS: take `_write_lock` again in the join; strike nothing from what the
    file held - red."""
    from vaf.cli.autosuggest import SmartAutoSuggest
    path = suggestions(home)[0]
    path.write_text(json.dumps({"good": {"morning": 1}, "password": {"hunter22": 1}}),
                    encoding="utf-8")
    monkeypatch.setattr(SmartAutoSuggest, "SAVE_DEBOUNCE_SECONDS", 0.2)
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)
    session = SmartAutoSuggest(path)
    session.forget(["hunter22"])
    session.learn("something else")
    timer = session._save_timer
    refused.clear()
    timer.join(20)
    assert not timer.is_alive(), "the write waits for itself"
    stored = json.loads(path.read_bytes())
    assert (stored.get("good"), stored.get("something")) == ({"morning": 1}, {"else": 1})
    assert "hunter22" not in json.dumps(stored) and session._seen
    assert not session._write_lock.locked()


def test_the_word_list_is_not_read_under_its_lock(home, monkeypatch):
    """Typing takes that lock, and a file may answer late. MUTATION: read in `_join_file` with
    `_save_lock` held - red."""
    from vaf.cli.autosuggest import SmartAutoSuggest
    path = suggestions(home)[0]
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)
    session = SmartAutoSuggest(path)
    refused.clear()
    real, free = data_files.read_bytes, []

    def read(*args, **kwargs):
        def ask():
            if session._save_lock.acquire(timeout=5):
                session._save_lock.release()
                free.append(True)
        asking = threading.Thread(target=ask)
        asking.start()
        asking.join(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(data_files, "read_bytes", read)
    session.flush()
    assert free == [True] and session._seen


def test_a_forget_reaches_the_file_at_once(home, monkeypatch):
    """The list was not read yet and nothing of it is in memory, so nothing is dropped there:
    the file is written all the same, without waiting for the next learned word. MUTATION:
    write only when something was dropped from memory - red."""
    from vaf.cli.autosuggest import SmartAutoSuggest
    path = suggestions(home)[0]
    path.write_text(json.dumps({"good": {"morning": 1}, "password": {"hunter22": 1}}),
                    encoding="utf-8")
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)
    session = SmartAutoSuggest(path)
    refused.clear()
    session.forget(["hunter22"])
    assert session._save_timer is None
    assert json.loads(path.read_bytes()) == {"good": {"morning": 1}, "password": {}}


def test_two_writers_join_the_word_list_once(home, monkeypatch):
    """The timer and a flush at the same moment, with a word learned while the file could not be
    read. MUTATIONS: let both read and join at once (no `_write_lock`); keep what was written as
    unsaved - red, the counts double or the file is read twice."""
    from vaf.cli.autosuggest import SmartAutoSuggest
    path = suggestions(home)[0]
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)
    session = SmartAutoSuggest(path)
    session.learn("good morning")
    session._save_timer.cancel()
    monkeypatch.setattr(secure_store, "_get_filelock_cls", lambda: None)    # threads of one process
    refused.clear()
    reads, real = [], session._stored_phrases

    def read():
        reads.append(True)
        found = real()
        time.sleep(0.2)
        return found

    monkeypatch.setattr(session, "_stored_phrases", read)
    writers = [threading.Thread(target=session.flush, daemon=True) for _ in range(2)]
    for w in writers:
        w.start()
    for w in writers:
        w.join(20)
    assert json.loads(path.read_bytes()) == {"good": {"morning": 2}} and len(reads) == 1


def test_learned_words_are_added_once_the_file_reads_again(home, monkeypatch):
    """Both what was stored and what this session learned, without what was forgotten while the
    file could not be read. MUTATIONS: never write again after a refused load; do not keep what
    was forgotten - red."""
    from vaf.cli.autosuggest import SmartAutoSuggest
    path = suggestions(home)[0]
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    before = json.loads(path.read_bytes())
    path.write_text(json.dumps({**before, "password": {"hunter22": 1}}), encoding="utf-8")
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)
    session = SmartAutoSuggest(path)
    session.learn("something else")
    session.forget(["hunter22"])
    session.flush()
    refused.clear()
    session.flush()
    stored = json.loads(path.read_bytes())
    assert (stored["good"], stored["something"]) == ({"morning": 1}, {"else": 1})
    assert "hunter22" not in path.read_text(encoding="utf-8")


def test_an_unreadable_authority_says_which_file_and_what_to_do(home, monkeypatch, caplog):
    """On every system, for the log and the settings. MUTATION: raise the bare error - red."""
    from vaf.network import ssl_utils
    path, _read, _made, _change = certificate_authority(home)
    monkeypatch.setattr(secure_store, "_on_windows", lambda: False)
    windows_file_semantics.refuse_reads(monkeypatch, path)
    with pytest.raises(PermissionError) as refused:
        ssl_utils._load_or_create_ca(path.parent)
    text = str(refused.value)
    assert str(path) in text and "read access" in text and "restart VAF" in text
    assert text in caplog.text


# ── how long a reader waits ──────────────────────────────────────────────────────────

def test_a_reader_waits_a_short_time_and_once(home, monkeypatch):
    """75 ms at most, for the event loop; a file that was still refused is tried once from then
    on, so a folder of unreadable files does not cost its wait on every listing; and once it
    reads again it is waited for again. On POSIX a refusal is final at once."""
    path = home / "x.json"
    path.write_bytes(b"{}")
    waited = []
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(waited.append))
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)

    def refusal_costs():
        del waited[:]
        with pytest.raises(PermissionError):
            data_files.read_bytes(path)
        return round(sum(waited), 3)

    assert refusal_costs() == 0.075 and refusal_costs() == 0
    refused.clear()
    assert data_files.read_bytes(path) == b"{}"
    refused.add(windows_file_semantics.WindowsFileSemantics._key(path))
    assert refusal_costs() == 0.075

    monkeypatch.setattr(secure_store, "_on_windows", lambda: False)
    monkeypatch.setattr(secure_store, "_stays_refused", set())
    assert refusal_costs() == 0 and secure_store._stays_refused == set()


def test_an_empty_queue_is_not_called_unreadable(home, monkeypatch):
    """The end of an account looks twice at a queue file that reads as empty, and the second look
    can meet a writer too. MUTATION: `file.read_bytes()` in `_say_unreadable` - red."""
    from vaf.core.subagent_ipc import SubAgentIPC
    path = home / "data" / "pending.json"
    secure_store._atomic_write_bytes(path, b"[]")
    seam, writer = windows_file_semantics.write_until_the_first_retry(
        monkeypatch, home, path, lambda: secure_store._atomic_write_bytes(path, b"[]"))
    SubAgentIPC._say_unreadable(path)
    writer.join(10)
    assert seam.refusals >= 1, "the reader never met the writer"


def test_a_missing_file_is_answered_without_a_wait(home, monkeypatch):
    waited = []
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(waited.append))
    assert data_files.read_bytes(home / "none.json") == b"" and waited == []


# ── every reader ─────────────────────────────────────────────────────────────────────

_WRITERS = {"write_json_atomic", "write_bytes_atomic", "write_text_atomic", "_atomic_write_bytes",
            "atomic_write_bytes", "_write_config_file"}
# A module that replaces files may still read some past the helper: file -> (functions, why).
_READS_PAST_IT = {
    # The helper's own openers, handed to it.
    "vaf/core/automation.py": ("read _get_last_run_time", "handed to the helper; a time that is "
                               "written in place and missing is a run never made"),
    "vaf/core/config.py": ("read", "the first try of every Config.get, then handed to the helper"),
    "vaf/core/data_files.py": ("read", "handed to the helper"),
    "vaf/core/custom_tools_registry.py": ("get_tool_source", "handed to the helper"),
    "vaf/core/skills_registry.py": ("get_skill_md_source", "handed to the helper"),
    "vaf/core/backup.py": ("read produce file_sha256 verify_backup decrypt _restore_postgres "
                           "_restore_volume _old_machine_key _staged_project_environments",
                           "handed to the helper; the rest reads a backup or its staging folder"),
    # A wait and an error handling of their own.
    "vaf/core/subagent_ipc.py": ("_read_json", "retries every error itself and logs the last"),
    "vaf/core/main_persistence.py": ("_set_aside", "compares a file before it moves it aside; an "
                                     "error moves nothing"),
    "vaf/core/instance.py": ("read_record _socket_owner", "compares the record before it removes "
                             "it, an error removes nothing; /proc"),
    # Not files VAF replaces while others read them.
    "vaf/api/whatsapp_bridge.py": ("_dequeue_external_send_request _installed_baileys_version "
                                   "_lock_digest _locked_baileys_version get_avatar", "a request it has claimed, the "
                                   "node packages, a cached picture"),
    "vaf/core/a2a/session.py": ("session_pid _acquire_lock _release_lock mirror_frames",
                                "the lock is created exclusively, the inbox is appended to"),
    "vaf/core/backend.py": ("load_llama_pin _cleanup_orphan_server _running_vision_state "
                            "_start_server_locked _llama_pid", "shipped with VAF, or written in "
                            "place: pid file, server state, log"),
    "vaf/core/browser_interactive.py": ("_tar_stream_to_container _sweep_container_downloads",
                                        "staged for one transfer"),
    "vaf/core/browser_jar.py": ("_linux_start_ticks", "/proc"),
    "vaf/core/recovery_kit.py": ("renew_recovery_kit", "the note, written once per key"),
    "vaf/core/secure_store.py": ("ensure_pre_migration_backup", "an error keeps the old keys"),
    "vaf/core/service_stack.py": ("_retire_repo_env_file _dockerfile_bases",
                                  "an old file it retires, and one shipped with VAF"),
    "vaf/core/ssh.py": ("askpass_helper public_key known_hosts", "written once, or by ssh"),
    "vaf/core/thinking_workspace.py": ("read_workspace_file", "written in place by the agent"),
    "vaf/core/verified_download.py": ("file_sha256", "a finished download"),
    "vaf/core/vllm_server.py": ("installed_version recipe_current weights_complete from_dir "
                                "_read_pid _read_log_tail", "packages, model files, pid, log"),
    "vaf/network/ssl_utils.py": ("register_tls_listener _is_cert_valid "
                                 "_cert_has_required_ip_sans _check_pair _leaf_of ca_fingerprint "
                                 "_app_link_leaf_usable served_chain reload_certificate "
                                 "local_authority certificate_state",
                                 "replaced when a certificate is issued, under one lock; at worst "
                                 "a leaf is issued again, and the authority itself is read "
                                 "through the helper"),
    "vaf/tools/browser_agent.py": ("_fold_session_tmp_back _run_browser", "this run's own files"),
    "vaf/tray.py": ("<module> start_uvicorn _run_icon_and_window", "the null device, a page "
                    "shipped with VAF"),
}


def _name(call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _replaces_files(tree) -> bool:
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        if _name(n) in _WRITERS:
            return True
        if _name(n) == "replace" and isinstance(n.func, ast.Attribute) and (
                getattr(n.func.value, "id", "") in ("os", "_os")
                or (len(n.args) == 1 and not n.keywords)):
            return True
    return False


def _plain_reads(node, inside="<module>"):
    for child in ast.iter_child_nodes(node):
        here = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else inside
        if isinstance(child, ast.Call):
            mode = child.args[1] if len(child.args) > 1 else None
            method = isinstance(child.func, ast.Attribute)
            if (method and _name(child) in ("read_text", "read_bytes")
                    and getattr(child.func.value, "id", "") != "data_files") or (
                    not method and _name(child) == "open" and (mode is None or (
                        isinstance(mode, ast.Constant) and str(mode.value).startswith("r")))):
                yield here
        yield from _plain_reads(child, here)


def test_no_store_file_is_read_past_the_helper():
    """A module that replaces files whole reads them through `read_past_a_writer` (or
    `data_files`, which does). Named boundary: a module that reads a file another module
    replaces is not seen."""
    found = {}
    for path in sorted((REPO / "vaf").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if _replaces_files(tree):
            functions = set(_plain_reads(tree))
            if functions:
                found[path.relative_to(REPO).as_posix()] = functions
    allowed = {file: set(re.split(r"\s+", names)) for file, (names, _why) in _READS_PAST_IT.items()}
    new = {f: sorted(names - allowed.get(f, set())) for f, names in found.items()
           if names - allowed.get(f, set())}
    assert new == {}, ("read with secure_store.read_past_a_writer, or name the function in "
                       "_READS_PAST_IT with its reason")
    dead = {f: sorted(names - found.get(f, set())) for f, names in allowed.items()
            if names - found.get(f, set())}
    assert dead == {}, "entries that match nothing any more"
