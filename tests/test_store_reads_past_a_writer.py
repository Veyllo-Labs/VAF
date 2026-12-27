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
- drop `_unread_file` -> test_settings_loaded_from_an_unreadable_file_are_not_saved;
- drop `_stays_refused` -> test_a_reader_waits_a_short_time_and_once;
- a plain read back in a store module -> test_no_store_file_is_read_past_the_helper.
"""
import ast
import json
import re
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
    monkeypatch.setattr(Config, "_last_read", ("", ""))
    monkeypatch.setattr(Config, "_unread_file", "")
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
        lambda: devices.drop_tombstone("m")


def spooled_file(home):
    from vaf.core.app_link import devices, spool
    source = home / "a.txt"
    source.write_bytes(b"content")
    record = spool.stage("0c0c0c0c-0000-4000-8000-000000000001", source)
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


STORES = [chat, chat_list, settings, room, bundles, devices, spooled_file, notifications,
          reminders, ftp_servers, briefing, grants, custom_tools, skills, mcp_servers, spend,
          credentials, github_tokens, certificate_authority, suggestions, retrain_queue]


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


@pytest.mark.parametrize("store", [s for s in STORES if s not in (chat, chat_list)],
                         ids=lambda s: s.__name__)
def test_a_store_that_stays_unreadable_is_not_written_over(home, monkeypatch, store):
    """Refused for good, then changed: the file keeps what it held, whatever the lane answers.
    Readable again, the same change works."""
    path, read, expected, change = store(home)
    before = path.read_bytes()
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, path)
    try:
        change()
    except (OSError, RuntimeError, FtpError):       # as a refused write of these lanes does
        pass
    refused.clear()
    assert path.exists() and path.read_bytes() == before
    change()
    after = read()
    if isinstance(expected, list):
        assert set(expected) <= set(after)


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


def test_settings_loaded_from_an_unreadable_file_are_not_saved(home, monkeypatch):
    """A process that never read the file has only the defaults to answer with. Saved after the
    file reads again they would replace every setting: that one save is refused, the next
    load and save work."""
    before = Config.CONFIG_FILE.read_bytes()
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    refused = windows_file_semantics.refuse_reads(monkeypatch, Config.CONFIG_FILE)
    loaded = Config.load()
    refused.clear()
    loaded["speech_language"] = "de-DE"
    with pytest.raises(PermissionError):
        Config.save(loaded)
    assert Config.CONFIG_FILE.read_bytes() == before
    loaded = Config.load()
    loaded["speech_language"] = "de-DE"
    Config.save(loaded)
    stored = json.loads(Config.CONFIG_FILE.read_bytes())
    assert (stored["provider"], stored["speech_language"]) == ("openai", "de-DE")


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
                                   "_lock_digest get_avatar", "a request it has claimed, the "
                                   "node packages, a cached picture"),
    "vaf/core/a2a/session.py": ("session_pid _acquire_lock _release_lock mirror_frames",
                                "the lock is created exclusively, the inbox is appended to"),
    "vaf/core/app_link/spool.py": ("stage", "the person's file"),
    "vaf/core/backend.py": ("load_llama_pin _cleanup_orphan_server _running_vision_state "
                            "_start_server_locked _llama_pid", "shipped with VAF, or written in "
                            "place: pid file, server state, log"),
    "vaf/core/browser_interactive.py": ("_tar_stream_to_container _sweep_container_downloads",
                                        "staged for one transfer"),
    "vaf/core/browser_jar.py": ("_linux_start_ticks", "/proc"),
    "vaf/core/file_revision.py": ("revision_of", "the person's document"),
    "vaf/core/ftp.py": ("upload", "the person's file"),
    "vaf/core/learn_ledger.py": ("file_sha256", "the person's document"),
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
    "vaf/tools/ssh.py": ("run", "the person's file"),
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
