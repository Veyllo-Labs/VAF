# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A settings save is one function, `Config.apply_settings_save`, whichever lane it comes in on.

THE DEFECT, measured on `PATCH /api/config` and the WebSocket `save_config`: each lane carried
the steps by hand and ran them without the configuration lock, so a write that landed between a
save's load and its write was gone; and only one of them kept the keys server mode holds.

What must hold on both lanes: another write during a save survives it; nothing slow happens
under the lock (the key ring, an observer); a save that is refused, by the key ring or by the
disk, changes no setting and loses no login; and neither lane runs a step of its own.
Synthetic identities and a scratch config only.
"""
import errno
import inspect
import threading

import pytest
from fastapi import HTTPException

from test_messenger_subkeys_route_owned import (LOCAL_ADMIN, NON_ADMIN, TENANT_SCOPE, _patch,
                                                _save, _ws_save, stored)  # noqa: F401 - a fixture
from test_whatsapp_lid_binding_rights import SECOND_ADMIN_SCOPE
from vaf.core import channel_secrets as cs
from vaf.core import data_keyring as dk
from vaf.core.config import Config
from vaf.core.security_events import log_security_event as REAL_SECURITY_LOG   # the fixture silences it

LANES = pytest.mark.parametrize("lane", ["patch", "ws"])
TOKEN = "123456789:" + "A" * 35


def _refused(lane, monkeypatch, body) -> str:
    """A save that must be refused; what the lane says."""
    if lane == "ws":
        frame = _ws_save(monkeypatch, LOCAL_ADMIN, body, expect="error")
        assert frame["code"] == "failed" and frame["requires_refresh"] is False
        return frame["error"]
    with pytest.raises((HTTPException, RuntimeError)) as err:
        _patch(body, LOCAL_ADMIN)
    if isinstance(err.value, HTTPException):
        assert err.value.status_code == 503
        return err.value.detail
    return str(err.value)


@LANES
def test_a_write_during_a_save_is_not_lost(stored, monkeypatch, lane):
    """A second thread writes between the save's load and its write. MUTATION: no
    `Config._locked()` in `apply_settings_save` - red."""
    from filelock import FileLock, Timeout

    from vaf.core import config as config_mod
    waiting_or_done, threads = threading.Event(), []

    def writer():
        probe = FileLock(str(Config.CONFIG_FILE) + ".lock")
        try:
            probe.acquire(timeout=0)
        except Timeout:
            waiting_or_done.set()       # the save holds the lock: this write waits its turn
            Config.set("speech_language", "de-DE")
            return
        probe.release()
        Config.set("speech_language", "de-DE")
        waiting_or_done.set()

    real = config_mod.pair_subagent_provider

    def between(before, body):
        if not threads:
            threads.append(threading.Thread(target=writer, daemon=True))
            threads[0].start()
            assert waiting_or_done.wait(10)
        return real(before, body)

    monkeypatch.setattr(config_mod, "pair_subagent_provider", between)
    _save(lane, monkeypatch, LOCAL_ADMIN, {"default_language": "de"})
    threads[0].join(20)
    raw = stored.raw()
    assert (raw["default_language"], raw["speech_language"]) == ("de", "de-DE")


def test_both_lanes_are_one_save():
    """MUTATION: copy one of the steps back into a lane - red."""
    from vaf.api import config_routes
    from vaf.harness import web_server
    source = inspect.getsource(web_server)
    ws = source[source.index('elif type == "save_config":'):]
    for lane in (inspect.getsource(config_routes.patch_config), ws[:ws.index("elif type ==", 10)]):
        assert lane.count("Config.apply_settings_save(") == 1
        for step in ("Config.load(", "Config.save(", "absorb_config_keys", "without_route_owned_keys",
                     "split_connection_toggles", "pair_subagent_provider", "server_mode",
                     "merge_preserving_nonempty_sensitive"):
            assert step not in lane, step


@LANES
def test_server_mode_keeps_its_network(stored, monkeypatch, lane):
    """MUTATION: drop the server mode step - red. The socket cases store the network as off,
    because the door of an open network admits no test client; the rule is the same."""
    on = lane == "patch"
    locked = {"server_mode": True, "local_network_enabled": on, "local_network_tls_enabled": on}
    stored.write({**stored.raw(), **locked})
    _save(lane, monkeypatch, LOCAL_ADMIN, {**{k: not v for k, v in locked.items()}, "default_language": "de"})
    raw = stored.raw()
    assert {k: raw[k] for k in locked} == locked
    assert raw["default_language"] == "de"


@LANES
def test_a_non_admins_save_keeps_to_their_own(stored, monkeypatch, lane):
    """Their switch and their own choice are saved; a key and a bot token they send go nowhere.
    MUTATION: `is_admin=True` handed to `absorb_config_keys` - red."""
    from vaf.core.api_keys import configured_providers
    _save(lane, monkeypatch, NON_ADMIN, {
        "tts_auto_speak": True, "api_key_openai": "sk-synthetic", "server_mode": True,
        "telegram_config": {"enabled": True, "bot_token": TOKEN}})
    raw = stored.raw()
    assert Config.own_auto_speak(raw, TENANT_SCOPE) is True and raw["connection_enabled_by_scope"] == {TENANT_SCOPE: {"telegram": True}}
    assert "bot_token" not in raw["telegram_config"] and not raw.get("server_mode")
    assert cs.channel_secret("telegram") == "" and "openai" not in configured_providers()


@LANES
def test_the_key_ring_and_the_observers_are_reached_without_the_lock(stored, monkeypatch, lane):
    """MUTATIONS: absorb the credentials, or look for a login, inside the lock; call the
    observers from `Config.save` whatever the thread holds - each red."""
    held, seen = lambda: getattr(Config._held, "depth", 0), []
    for name in ("peek_data_secret", "set_data_secret"):
        def spy(*a, _real=getattr(dk, name), _name=name):
            seen.append((_name, held()))
            return _real(*a)
        monkeypatch.setattr(dk, name, spy)
    told = []
    monkeypatch.setattr(Config, "_observers", [lambda key, new, old: told.append((key, new, held()))])
    stored.write({**stored.raw(), "discord_config": None, "provider": "local"})
    _save(lane, monkeypatch, LOCAL_ADMIN, {"provider": "openai", "discord_config": {
        "enabled": True, "verified": True, "admin_user_id": "42", "bot_token": TOKEN}})
    assert {name for name, _ in seen} == {"peek_data_secret", "set_data_secret"}
    assert [depth for _, depth in seen] == [0] * len(seen), seen
    assert told == [("provider", "openai", 0)]
    assert stored.raw()["discord_config"]["admin_user_id"] == "42"


def test_an_observer_hears_of_a_write_once_the_whole_span_ended(stored, monkeypatch):
    """Also when the span ends in an error after its save: the file has changed. MUTATION: tell
    them before the release, or only when nothing was raised - red."""
    from filelock import FileLock
    free = []

    def observer(key, new, _old):
        # Another thread, as an observer's own work is: this one would share the held lock.
        def ask():
            probe = FileLock(str(Config.CONFIG_FILE) + ".lock")
            probe.acquire(timeout=0)
            probe.release()
            free.append((key, new))
        thread = threading.Thread(target=ask)
        thread.start()
        thread.join()

    monkeypatch.setattr(Config, "_observers", [observer])
    with pytest.raises(KeyError):
        with Config._locked():
            Config.set("provider", "openai")
            assert free == []
            raise KeyError("after the save")
    assert free == [("provider", "openai")]
    Config.set("provider", "anthropic")
    assert free[1:] == [("provider", "anthropic")]


@LANES
def test_a_full_disk_loses_neither_the_settings_nor_the_login(stored, monkeypatch, lane):
    """MUTATION: no `except OSError` in a lane - red."""
    before = stored.raw()
    real = Config._write_config_file.__func__

    def full(cls, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    body = {"default_language": "de", "discord_config": {
        "enabled": True, "verified": True, "admin_user_id": "42", "bot_token": TOKEN}}
    monkeypatch.setattr(Config, "_write_config_file", classmethod(full))
    assert _refused(lane, monkeypatch, body).startswith("Settings not saved: ")
    assert stored.raw() == before
    monkeypatch.setattr(Config, "_write_config_file", classmethod(real))
    assert cs.channel_secret("discord") == TOKEN
    # The browser never gets a token back, so the page's next save sends an empty one.
    body["discord_config"]["bot_token"] = ""
    _save(lane, monkeypatch, LOCAL_ADMIN, body)
    assert stored.raw()["discord_config"]["admin_user_id"] == "42" and cs.channel_secret("discord") == TOKEN


@LANES
def test_a_refused_key_ring_changes_no_setting(stored, monkeypatch, lane):
    """MUTATION: swallow what `absorb_config_keys` raises - red."""
    held = {**stored.raw()}
    held["telegram_config"] = {**held["telegram_config"], "bot_token": TOKEN}
    stored.write(held)
    before = stored.raw()

    def boom(name, value):
        raise RuntimeError("ring unavailable")

    monkeypatch.setattr(dk, "set_data_secret", boom)
    assert _refused(lane, monkeypatch, {"default_language": "de", "telegram_config": {
        "enabled": True, "verified": True, "bot_token": ""}}) == "ring unavailable"
    assert stored.raw() == before


def test_a_save_does_not_start_from_what_this_process_knew_last(stored, monkeypatch):
    """config.json is refused for a moment while another process has changed it: `load` answers
    what this process read last, and a save built on that would undo the other write. MUTATION:
    drop `_refuse_if_unreadable` before the load - red."""
    old = stored.raw()
    stored.write({**old, "speech_language": "de-DE"})
    real, refused = Config._read_config_file, [True]

    def read(*, last_good):
        if not refused:
            return real(last_good=last_good)
        if not last_good:
            raise PermissionError("being replaced")
        refused.clear()
        return dict(old)

    monkeypatch.setattr(Config, "_read_config_file", read)
    with pytest.raises(PermissionError):
        Config.apply_settings_save({"default_language": "de"}, user_scope_id=None, is_admin=True)
    refused.clear()
    Config.apply_settings_save({"default_language": "de"}, user_scope_id=None, is_admin=True)
    raw = stored.raw()
    assert (raw["speech_language"], raw["default_language"]) == ("de-DE", "de")


@LANES
def test_the_speech_default_a_first_veyllo_key_brings_is_kept(stored, monkeypatch, lane):
    """Storing the key writes `speech_stt_provider`; the save that brought the key put back what it
    had loaded before. MUTATION: load the config before `absorb_config_keys` - red."""
    _save(lane, monkeypatch, LOCAL_ADMIN, {"api_key_veyllo": "vk-synthetic"})
    raw = stored.raw()
    assert raw["speech_stt_provider"] == "veyllo" and not raw.get("api_key_veyllo")


@LANES
@pytest.mark.parametrize("chosen, saved", [
    ({}, "veyllo"),
    ({"speech_stt_provider": None}, "veyllo"),
    ({"speech_stt_provider": "openai"}, "openai"),
    ({"speech_stt_provider": "", "speech_stt_engine": "local"}, ""),
], ids=["nothing", "null", "a_provider", "the_local_engine"])
def test_a_whole_page_with_a_first_veyllo_key_keeps_the_default_or_the_choice(
        stored, monkeypatch, lane, chosen, saved):
    """The settings page sends every value it shows, so its save carries the empty
    `speech_stt_provider` from before the key. MUTATIONS: no second look after the merge; the
    default put over a choice - red."""
    page = Config.config_for_user(Config.load(), LOCAL_ADMIN["user_scope_id"], "admin", username="admin")
    assert page["speech_stt_provider"] == "" and "speech_stt_engine" in page
    _save(lane, monkeypatch, LOCAL_ADMIN, {**page, **chosen, "api_key_veyllo": "vk-synthetic"})
    assert stored.raw()["speech_stt_provider"] == saved
    # Taken back later, it stays so when the key is typed again: only the first key sets it.
    _save(lane, monkeypatch, LOCAL_ADMIN, {**page, "api_key_veyllo": "vk-synthetic-2"})
    assert stored.raw()["speech_stt_provider"] == ""


def test_a_speech_provider_another_window_picked_is_not_read_as_the_default(stored, monkeypatch):
    """A save without a Veyllo key says what it always said. MUTATION: ask only whether the stored
    value changed during the save - red."""
    real = Config._blocks_with_a_login.__func__
    monkeypatch.setattr(Config, "_blocks_with_a_login", classmethod(
        lambda cls, body: (Config.set("speech_stt_provider", "veyllo"), real(cls, body))[1]))
    _patch({"speech_stt_provider": "", "default_language": "de"}, LOCAL_ADMIN)
    assert stored.raw()["speech_stt_provider"] == ""


@pytest.mark.parametrize("user, body", [
    (LOCAL_ADMIN, {"api_key_veyllo": "vk-synthetic-2"}),
    (NON_ADMIN, {"api_key_veyllo": "vk-synthetic-2", "speech_stt_provider": ""}),
], ids=["only_a_key", "not_an_admin"])
def test_a_speech_provider_stored_meanwhile_stays(stored, monkeypatch, user, body):
    """With the local engine stored, another window picks Veyllo between this save's first look and
    its lock. The save says nothing about it, or has no say. MUTATION: decide the default again
    without the field in the body - red (for the account too when the admin question goes with it:
    its speech settings leave the body before)."""
    _patch({"api_key_veyllo": "vk-synthetic"}, LOCAL_ADMIN)
    stored.write({**stored.raw(), "speech_stt_engine": "local", "speech_stt_provider": ""})
    real = Config._blocks_with_a_login.__func__
    monkeypatch.setattr(Config, "_blocks_with_a_login", classmethod(
        lambda cls, b: (Config.set("speech_stt_provider", "veyllo"), real(cls, b))[1]))
    _patch({**body, "tts_auto_speak": True}, user)
    raw = stored.raw()
    assert (raw["speech_stt_provider"], Config.own_auto_speak(raw, user["user_scope_id"])) == ("veyllo", True)


@LANES
def test_a_security_log_that_cannot_be_written_does_not_refuse_the_save(stored, monkeypatch, lane):
    """The settings are stored by then: the lane says so, and the running agents hear of it.
    MUTATION: let the error out of `log_security_event` - red."""
    from vaf.core import security_events, task_queue
    asked, told = [], []

    def full():
        asked.append(1)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(security_events, "log_security_event", REAL_SECURITY_LOG)
    monkeypatch.setattr(security_events, "get_app_log_dir", full)
    monkeypatch.setattr(security_events, "_last_emit", {})
    monkeypatch.setattr(task_queue, "enqueue_system_command", lambda command, **k: told.append(command))
    block = stored.raw()["discord_config"]
    _save(lane, monkeypatch, LOCAL_ADMIN, {"discord_config": {**block, "admin_user_id": "4343"}})
    assert asked and stored.raw()["discord_config"]["admin_user_id"] == "4343"
    assert told == (["RELOAD_CONFIG"] if lane == "ws" else [])


@LANES
def test_a_save_does_not_switch_server_mode_on(stored, monkeypatch, lane):
    """Not for an admin either: it is set up in a terminal. MUTATION: `server_mode` out of
    `ROUTE_OWNED_KEYS` - red."""
    _save(lane, monkeypatch, LOCAL_ADMIN, {"server_mode": True, "default_language": "de"})
    raw = stored.raw()
    assert not raw.get("server_mode") and raw["default_language"] == "de"


@LANES
def test_a_changed_discord_admin_is_recorded_on_both_lanes(stored, monkeypatch, lane):
    """Who may talk to the agent on Discord is in the security log whichever way it was saved, with
    the account that saved it, and once. MUTATION: no `note_discord_admin_change` in the save - red."""
    from vaf.core import security_events
    events = []
    monkeypatch.setattr(security_events, "log_security_event", lambda kind, **f: events.append(
        (kind, f.get("channel"), f.get("username"), f.get("path"))))
    block = stored.raw()["discord_config"]
    old = str(block["admin_user_id"])
    for _ in range(2):      # the same save again changes nothing and records nothing
        _save(lane, monkeypatch, LOCAL_ADMIN, {"discord_config": {**block, "admin_user_id": "4242"}})
    who = LOCAL_ADMIN["username"]
    assert [e for e in events if e[0].startswith("channel_")] == [
        ("channel_unpaired", "discord", who, old), ("channel_paired", "discord", who, "4242")]


@pytest.mark.parametrize("user, is_admin, body", [
    (NON_ADMIN, False, {"telegram_config": {"enabled": True}, "whatsapp_config": {"enabled": True}}),
    ({"user_scope_id": SECOND_ADMIN_SCOPE}, True, {"whatsapp_config": {"enabled": True, "reply_window_hours": 5}}),
], ids=["an_account", "a_second_admin"])
def test_what_a_save_hands_back_as_before_is_the_state_before(stored, user, is_admin, body):
    """The lanes compare the two. MUTATION: `split_connection_toggles(before, ...)` - red."""
    loaded = Config.load()
    before, merged = Config.apply_settings_save(body, user_scope_id=user["user_scope_id"], is_admin=is_admin)
    assert before == loaded
    mine = merged["connection_enabled_by_scope"][user["user_scope_id"]]
    assert mine["whatsapp"] is True and stored.raw()["connection_enabled_by_scope"][user["user_scope_id"]] == mine
