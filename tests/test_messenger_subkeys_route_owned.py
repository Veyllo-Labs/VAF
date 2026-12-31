# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The pairings and the runtime lists inside the messenger blocks change only through their
routes and bridges, never through a settings save.

THE DEFECT, measured on both save lanes (PATCH /api/config and the real WebSocket
`save_config`), for the local admin and for a second admin: the Settings page sends its copy
of each whole messenger block, and the merge replaces a block whole. A page loaded before a
route removed a Telegram owner pairing, a relay contact, a WhatsApp number or a LID mapping,
or before the Veyllo relay was switched off, wrote the old value back on its next save: all
ten route-written sub-keys of the run came back. After a Telegram disconnect, a stale page's
save brought the block back with both whitelists.

THE RULE: `Config.ROUTE_OWNED_SUBKEYS` names those sub-keys, and the one strip both lanes run
(`Config.without_route_owned_keys(..., stored=...)`) puts each back to its stored value, or
leaves it out when the store does not hold it. The settings-owned fields of the same blocks
still save. Synthetic identities and a scratch config only.
"""
import copy
import inspect
import json
import os
import random
import threading
import time
from types import SimpleNamespace

import pytest

from vaf.core.config import Config

LOCAL_ADMIN_SCOPE = "ab12cd34-0000-4000-8000-0000000000aa"
SECOND_ADMIN_SCOPE = "ab12cd34-0000-4000-8000-0000000000bb"
TENANT_SCOPE = "ab12cd34-0000-4000-8000-000000000001"

LOCAL_ADMIN = {"role": "admin", "user_scope_id": LOCAL_ADMIN_SCOPE, "username": "admin"}
SECOND_ADMIN = {"role": "admin", "user_scope_id": SECOND_ADMIN_SCOPE, "username": "bob"}
NON_ADMIN = {"role": "user", "user_scope_id": TENANT_SCOPE, "username": "alice"}

# The table, written out here so the test does not follow a change of the constant.
GUARDED = {
    "telegram_config": ("whitelist", "relay_whitelist", "bot_username", "chat_activity"),
    "whatsapp_config": ("whitelist", "lid_to_e164", "lid_to_e164_by_scope", "lid_learned_by_scope", "owner_control_by_scope", "chat_activity"),
    "discord_config": ("chat_activity",),
    "veyllo_app_config": ("relay_enabled", "relay_instance_id"),
}
PAIRS = [(block, sub) for block, subs in GUARDED.items() for sub in subs]

TG_OWNER = {"telegram_user_id": 123456789, "telegram_username": "alice_tg",
            "user_scope_id": LOCAL_ADMIN_SCOPE, "vaf_username": "admin"}
TG_REMOVED = {"telegram_user_id": 987654321, "telegram_username": "mallory_tg",
              "user_scope_id": TENANT_SCOPE, "vaf_username": "alice"}
WA_OWNER = {"phone_number": "+49123456789", "user_scope_id": LOCAL_ADMIN_SCOPE,
            "vaf_username": "admin"}
WA_REMOVED = {"phone_number": "+49987654321", "user_scope_id": TENANT_SCOPE,
              "vaf_username": "alice"}

# What the routes and the bridges hold after the page below was loaded.
STORED = {
    "local_admin_scope_id": LOCAL_ADMIN_SCOPE,
    "default_language": "en", "tts_auto_speak": False,
    "telegram_config": {
        "enabled": False, "verified": False, "bot_username": "vaf_new_bot",
        "whitelist": [TG_OWNER],
        "relay_whitelist": [{"telegram_user_id": 222222222, "label": "Carol"}],
        "chat_activity": [{"ts": "2026-11-02T10:00:00", "chat_id": "123456789", "text": "new"}],
    },
    "whatsapp_config": {
        "enabled": False, "inbound_to_agent": True, "reply_window_hours": 72,
        "chat_sync_interval_sec": 600,
        "whitelist": [WA_OWNER],
        "lid_to_e164": {"111111111@lid": "+49123456789"},
        "lid_to_e164_by_scope": {TENANT_SCOPE: {"333333333@lid": "+49987654321"}},
        "lid_learned_by_scope": {TENANT_SCOPE: {"666666666@lid": "+49987654321"}},
        "owner_control_by_scope": {TENANT_SCOPE: {"+49123456789": 1800000000}},
        "chat_activity": [{"ts": "2026-11-02T10:00:00", "chat_id": "+49123456789"}],
    },
    "discord_config": {
        "enabled": False, "verified": True, "admin_user_id": "555555555",
        "chat_activity": [{"ts": "2026-11-02T10:00:00", "channel_id": "777"}],
    },
    "veyllo_app_config": {
        "enabled": True, "relay_enabled": False, "relay_api_base": "https://veyllo.app",
        "relay_instance_id": "", "device_idle_days": 90,
    },
}

# The page as loaded before: every guarded sub-key holds its old value, and the
# settings-owned fields carry the changes this save is for.
PAGE = {
    "default_language": "de", "tts_auto_speak": True,
    "telegram_config": {
        "enabled": True, "verified": True, "bot_username": "vaf_old_bot",
        "whitelist": [TG_OWNER, TG_REMOVED],
        "relay_whitelist": [{"telegram_user_id": 222222222, "label": "Carol"},
                            {"telegram_user_id": 333333333, "label": "Dave"}],
        "chat_activity": [{"ts": "2026-11-01T09:00:00", "chat_id": "123456789", "text": "old"}],
    },
    "whatsapp_config": {
        "enabled": True, "inbound_to_agent": False, "reply_window_hours": 24,
        "chat_sync_interval_sec": 600,
        "whitelist": [WA_OWNER, WA_REMOVED],
        "lid_to_e164": {"111111111@lid": "+49123456789", "222222222@lid": "+49987654321"},
        "lid_to_e164_by_scope": {TENANT_SCOPE: {"333333333@lid": "+49987654321", "444444444@lid": "+49123456789"},
                                 LOCAL_ADMIN_SCOPE: {"555555555@lid": "+49123456789"}},
        "lid_learned_by_scope": {TENANT_SCOPE: {"777777777@lid": "+49123456789"}},
        "owner_control_by_scope": {TENANT_SCOPE: {"+49123456789": 1700000000}},
        "chat_activity": [{"ts": "2026-11-01T09:00:00", "chat_id": "+49123456789"}],
    },
    "discord_config": {
        "enabled": True, "verified": True, "admin_user_id": "666666666",
        "chat_activity": [{"ts": "2026-11-01T09:00:00", "channel_id": "777"}],
    },
    "veyllo_app_config": {
        "enabled": True, "relay_enabled": True, "relay_api_base": "https://relay.example.org",
        "relay_instance_id": "inst-old", "device_idle_days": 30,
    },
}


def test_the_fixture_differs_in_every_guarded_pair():
    """Otherwise a case below could pass without the strip doing anything."""
    for block, sub in PAIRS:
        assert PAGE[block][sub] != STORED[block][sub], (block, sub)


@pytest.fixture
def stored(tmp_path, monkeypatch):
    """A synthetic config file Config reads and writes; returns a reader of the raw file."""
    from vaf.core import migrations, security_events

    path = tmp_path / "config.json"
    monkeypatch.setattr(Config, "CONFIG_FILE", path)
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "_filelock", None)
    # The Discord admin change of the save is recorded as a security event; not here.
    monkeypatch.setattr(security_events, "log_security_event", lambda *a, **k: None)

    def write(cfg: dict):
        path.write_text(json.dumps({"config_format_version": migrations.CONFIG_FORMAT_VERSION,
                                    **cfg}), encoding="utf-8")

    def raw() -> dict:
        return json.loads(path.read_text(encoding="utf-8"))

    write(copy.deepcopy(STORED))
    return SimpleNamespace(write=write, raw=raw, path=path)


def _patch(body: dict, user: dict) -> dict:
    import asyncio

    from vaf.api import config_routes
    request = SimpleNamespace(state=SimpleNamespace(user=user))
    return asyncio.run(config_routes.patch_config(copy.deepcopy(body), request, user))


def _ws_save(monkeypatch, user: dict, body, expect: str = "success") -> dict:
    """One `save_config` over a real `/ws` connection with a signed token; the answer."""
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    from server_app import shared_app
    app = shared_app()

    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "7", "user_scope_id": user["user_scope_id"],
                        "username": user["username"], "role": user["role"]},
                       "s" * 32, algorithm="HS256")
    box = {}
    with TestClient(app, client=("127.0.0.1", 40000)).websocket_connect(f"/ws?token={token}") as ws:
        ws.send_text(json.dumps({"type": "save_config", "config": body}))

        def pump():
            try:
                for _ in range(100):
                    msg = ws.receive_json()
                    if msg.get("type") == "config_saved":
                        box["msg"] = msg
                        return
            except Exception as e:  # noqa: BLE001 - reported by the assert below
                box["error"] = e

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        reader.join(20)
    assert "msg" in box, f"no config_saved ({box.get('error')!r})"
    assert box["msg"].get("status") == expect, box["msg"]
    return box["msg"]


def _save(lane: str, monkeypatch, user: dict, body: dict) -> None:
    if lane == "patch":
        _patch(body, user)
    else:
        _ws_save(monkeypatch, user, body)


def _canon(value) -> str:
    """Equal values of equal types (``true`` is not ``1`` here)."""
    return json.dumps(value, sort_keys=True)


def test_the_table_holds_the_measured_sub_keys():
    """MUTATION: drop `owner_control_by_scope` from the table."""
    table = Config.ROUTE_OWNED_SUBKEYS
    assert {(b, s) for b, subs in table.items() for s in subs} == set(PAIRS)
    for block, subs in table.items():
        for sub, lane in subs.items():
            assert isinstance(lane, str) and lane.strip(), (block, sub)


def test_the_strip_needs_the_stored_config():
    """A forgotten `stored` must fail loudly: empty would wipe the sub-keys, skipping would
    keep the defect. MUTATION: default `stored=None`."""
    with pytest.raises(TypeError):
        Config.without_route_owned_keys({"theme": "dark"})


def test_a_save_strips_against_the_config_it_loaded():
    """By source, before the switches are split off. MUTATION: `stored={}`, or the call moved
    behind `split_connection_toggles`. That both lanes run this one function is pinned by
    tests/test_settings_save_one_lane.py."""
    src = inspect.getsource(Config.apply_settings_save)
    src = src[src.index("before = cls.load()"):src.index("cls.split_connection_toggles(")]
    assert "body = cls.without_route_owned_keys(body, stored=before, checked=True)" in src


@pytest.mark.parametrize("lane", ["patch", "ws"])
@pytest.mark.parametrize("user", [LOCAL_ADMIN, SECOND_ADMIN, NON_ADMIN],
                         ids=["local_admin", "second_admin", "non_admin"])
def test_a_stale_page_does_not_bring_back_a_route_written_sub_key(stored, monkeypatch, lane,
                                                                  user):
    """MUTATIONS: the nested loop out of the strip (every admin case red); the save
    passing `stored={}` (red, the sub-keys are wiped); one pair out of the table (red, naming it); the strip
    dropping or restoring the whole block (the settings-owned fields below go red)."""
    _save(lane, monkeypatch, user, PAGE)
    raw = stored.raw()
    for block, sub in PAIRS:
        assert _canon(raw[block].get(sub)) == _canon(STORED[block][sub]), (block, sub)
    # The save itself landed: the choice every account has of its own.
    assert Config.own_auto_speak(raw, user["user_scope_id"]) is True

    if user is NON_ADMIN:
        # Unchanged: a non-admin's save never carried a messenger block. Only their own
        # switches are recorded.
        for block in GUARDED:
            assert _canon(raw[block]) == _canon(STORED[block]), block
        assert set(raw["connection_enabled_by_scope"]) == {TENANT_SCOPE}
        assert raw["connection_enabled_by_scope"][TENANT_SCOPE]["telegram"] is True
        return

    # The settings-owned fields of the same blocks still save.
    tg, wa, dc, va = (raw["telegram_config"], raw["whatsapp_config"], raw["discord_config"],
                      raw["veyllo_app_config"])
    assert tg["verified"] is True and tg["enabled"] is True
    assert wa["inbound_to_agent"] is False and wa["reply_window_hours"] == 24
    assert dc["admin_user_id"] == "666666666" and dc["enabled"] is True
    assert va["relay_api_base"] == "https://relay.example.org"
    assert va["device_idle_days"] == 30
    if user is LOCAL_ADMIN:
        assert wa["enabled"] is True
    else:
        # A second admin's WhatsApp switch is their own (split_connection_toggles).
        assert wa["enabled"] is False
        assert raw["connection_enabled_by_scope"][SECOND_ADMIN_SCOPE]["whatsapp"] is True


@pytest.mark.parametrize("lane", ["patch", "ws"])
def test_a_dashboard_mirror_entry_does_not_replace_the_stored_entry(stored, monkeypatch, lane):
    """The dashboards mirror a route write into the page with a reduced entry (no
    `user_scope_id`); the next Save used to store it over the route's. MUTATION: the nested
    loop out of the strip."""
    body = copy.deepcopy(PAGE)
    body["whatsapp_config"]["whitelist"] = [{"phone_number": "+49123456789",
                                             "vaf_username": None}]
    body["telegram_config"]["whitelist"] = [{"telegram_user_id": 123456789,
                                             "telegram_username": "alice_tg"}]
    _save(lane, monkeypatch, LOCAL_ADMIN, body)
    raw = stored.raw()
    assert raw["whatsapp_config"]["whitelist"] == [WA_OWNER]
    assert raw["telegram_config"]["whitelist"] == [TG_OWNER]
    assert raw["whatsapp_config"]["whitelist"][0]["user_scope_id"] == LOCAL_ADMIN_SCOPE


@pytest.mark.parametrize("lane", ["patch", "ws"])
@pytest.mark.parametrize("case", ["telegram_set_up_anew", "relay_never_claimed",
                                  "whatsapp_never_set_up"])
def test_a_sub_key_the_store_does_not_hold_is_not_created(stored, monkeypatch, lane, case):
    """A block that is set up anew or never was gets none of its runtime lists from a save.
    MUTATION: keep the sent value when the held block lacks the sub-key."""
    from vaf.core import channel_secrets
    cfg = copy.deepcopy(STORED)
    if case == "telegram_set_up_anew":
        cfg["telegram_config"] = None
        channel_secrets.set_channel_secret("telegram", "bot_token", BOT_TOKEN)
        block = "telegram_config"
    elif case == "relay_never_claimed":
        del cfg["veyllo_app_config"]["relay_instance_id"]
        block = "veyllo_app_config"
    else:
        del cfg["whatsapp_config"]
        block = "whatsapp_config"
    stored.write(cfg)
    _save(lane, monkeypatch, LOCAL_ADMIN, PAGE)
    raw = stored.raw()
    saved = raw[block]
    assert isinstance(saved, dict), saved
    held = cfg.get(block) if isinstance(cfg.get(block), dict) else {}
    for sub in GUARDED[block]:
        if sub in held:
            assert _canon(saved[sub]) == _canon(held[sub]), sub
        else:
            assert sub not in saved, sub
    assert raw["default_language"] == "de"


BOT_TOKEN = "123456789:" + "A" * 35
BOTS = pytest.mark.parametrize("block", ["telegram_config", "discord_config"])


def _disconnect(channel: str, monkeypatch):
    import asyncio
    import importlib

    from vaf.api import config_routes
    monkeypatch.setattr(importlib.import_module(f"vaf.api.{channel}_bridge"), "stop_bridge", lambda: None)
    asyncio.run(config_routes.disconnect_channel(channel, {"role": "admin"}))


@pytest.mark.parametrize("lane", ["patch", "ws"])
def test_a_stale_page_does_not_bring_back_a_disconnected_bot(stored, monkeypatch, lane):
    """Both bots are connected, disconnected, and then a page loaded before saves its copy. The
    browser gets no token, so its blocks carry an empty one. MUTATIONS: the step out of
    `apply_settings_save`; a login looked for in config.json only - red."""
    from vaf.core import channel_secrets, security_events
    for channel in ("telegram", "discord"):
        channel_secrets.set_channel_secret(channel, "bot_token", BOT_TOKEN)
        _disconnect(channel, monkeypatch)
    events = []
    monkeypatch.setattr(security_events, "log_security_event", lambda kind, **f: events.append((kind, f)))
    body = copy.deepcopy(PAGE)
    for block in ("telegram_config", "discord_config"):
        body[block]["bot_token"] = ""
    _save(lane, monkeypatch, LOCAL_ADMIN, body)
    raw = stored.raw()
    assert (raw["telegram_config"], raw["discord_config"]) == (None, None)
    assert [e for e in events if e[0].startswith("channel_")] == []
    assert raw["default_language"] == "de" and raw["whatsapp_config"]["reply_window_hours"] == 24


@pytest.mark.parametrize("lane", ["patch", "ws"])
@BOTS
def test_a_new_setup_with_its_token_is_stored(stored, monkeypatch, lane, block):
    """Never set up, or disconnected and now typed again (a page that still holds the typed token
    is a new connection too). MUTATION: drop a block whenever nothing is stored for it - red."""
    from vaf.core import channel_secrets
    stored.write({**stored.raw(), block: None})
    _save(lane, monkeypatch, LOCAL_ADMIN, {block: {**PAGE[block], "bot_token": BOT_TOKEN}})
    saved = stored.raw()[block]
    assert saved["enabled"] is True and saved["verified"] is True and "bot_token" not in saved
    assert channel_secrets.channel_secret(block[: -len("_config")]) == BOT_TOKEN


def test_a_block_is_kept_when_the_key_ring_cannot_say(stored, monkeypatch):
    """A ring that cannot be read is no proof that the bot was disconnected, and a dropped block
    would be lost without a word. MUTATION: `has_channel_secret`, which answers no - red."""
    from vaf.core import data_keyring
    stored.write({**stored.raw(), "discord_config": None})

    def unreadable(name):
        raise RuntimeError("the ring cannot be opened")

    monkeypatch.setattr(data_keyring, "peek_data_secret", unreadable)
    _patch({"discord_config": {"enabled": True, "admin_user_id": "42"}}, LOCAL_ADMIN)
    assert stored.raw()["discord_config"]["admin_user_id"] == "42"


def test_the_veyllo_app_is_saved_without_a_relay(stored):
    """Its credential is the relay's, and the app works on the own network without one.
    MUTATION: ask for a login on every channel that has a credential field - red."""
    stored.write({**stored.raw(), "veyllo_app_config": None})
    _patch({"veyllo_app_config": {"enabled": False, "device_idle_days": 30}}, LOCAL_ADMIN)
    assert stored.raw()["veyllo_app_config"]["device_idle_days"] == 30


@BOTS
def test_a_disconnect_that_lands_during_a_save_wins(stored, monkeypatch, block):
    """The save saw the bot connected; the disconnect is done before the save takes the lock.
    MUTATION: note every block with a login, not only one for which nothing is stored - red."""
    from vaf.core import channel_secrets
    channel = block[: -len("_config")]
    channel_secrets.set_channel_secret(channel, "bot_token", BOT_TOKEN)
    _then(monkeypatch, lambda: _disconnect(channel, monkeypatch))
    _patch({block: PAGE[block]}, LOCAL_ADMIN)
    assert stored.raw()[block] is None


def _then(monkeypatch, step):
    """Run `step` after the save asked for the login and before it takes the lock: another
    request, so a thread of its own (this one runs the save's event loop). What goes wrong in it
    is raised here: pytest only warns about an exception in a thread."""
    real = Config._blocks_with_a_login.__func__

    failed = []

    def guarded():
        try:
            step()
        except BaseException as e:  # noqa: BLE001 - `pytest.fail` is no Exception; raised below
            failed.append(e)

    def asked(cls, body):
        found = real(cls, body)
        other = threading.Thread(target=guarded, daemon=True)
        other.start()
        other.join(20)
        if failed:
            raise failed[0]
        assert not other.is_alive(), "the other request did not finish"
        return found

    monkeypatch.setattr(Config, "_blocks_with_a_login", classmethod(asked))


def test_a_failure_of_the_other_request_fails_the_test(stored, monkeypatch):
    """MUTATION: start the thread on `step` itself - red."""
    _then(monkeypatch, lambda: pytest.fail("the other request failed"))
    with pytest.raises(pytest.fail.Exception, match="the other request failed"):
        _patch({"default_language": "de"}, LOCAL_ADMIN)


@pytest.mark.parametrize("lane", ["patch", "ws"])
@BOTS
def test_a_disconnect_during_the_first_setup_leaves_no_bot_without_a_login(stored, monkeypatch, lane, block):
    """Nothing is stored for the bot, the save brings its token, and a disconnect lands between the
    two: it removes the token and finds no block, so the block of this save must go again.
    MUTATION: `_without_blocks_that_lost_their_login` out of the save - red."""
    from vaf.core import channel_secrets
    channel = block[: -len("_config")]
    stored.write({**stored.raw(), block: None})
    _then(monkeypatch, lambda: _disconnect(channel, monkeypatch))
    _save(lane, monkeypatch, LOCAL_ADMIN, {block: {**PAGE[block], "bot_token": BOT_TOKEN}, "default_language": "de"})
    raw = stored.raw()
    assert channel_secrets.channel_secret(channel) == ""
    assert raw[block] is None and raw["default_language"] == "de"


@pytest.mark.parametrize("answers, kept", [([True, False, True], True), ([True, False, False], False)],
                         ids=["set_up_again", "gone"])
def test_a_login_stored_again_meanwhile_keeps_the_block(stored, monkeypatch, answers, kept):
    """A second setup between the two questions stores its token first. MUTATION: do not ask again
    under the lock - red."""
    from vaf.core import channel_secrets
    stored.write({**stored.raw(), "discord_config": None})
    left = list(answers)
    monkeypatch.setattr(channel_secrets, "may_hold_channel_secret", lambda channel: left.pop(0))
    _patch({"discord_config": {"enabled": True, "admin_user_id": "42"}}, LOCAL_ADMIN)
    assert isinstance(stored.raw()["discord_config"], dict) is kept and left == []


def test_a_block_that_cannot_be_taken_back_does_not_refuse_the_save(stored, monkeypatch):
    """The settings are written by then. MUTATION: let the error through - red."""
    from vaf.core import channel_secrets
    stored.write({**stored.raw(), "discord_config": None})
    answers = [True, False, False]
    monkeypatch.setattr(channel_secrets, "may_hold_channel_secret", lambda channel: answers.pop(0))
    real, saves = Config.save.__func__, []

    def full(cls, config):
        saves.append(1)
        if len(saves) > 1:
            raise OSError(28, "No space left on device")
        return real(cls, config)

    monkeypatch.setattr(Config, "save", classmethod(full))
    _patch({"discord_config": {"enabled": True, "admin_user_id": "42"}, "default_language": "de"}, LOCAL_ADMIN)
    assert len(saves) == 2 and stored.raw()["default_language"] == "de"


def test_the_strip_keeps_its_invariants():
    """MUTATIONS: change `payload[block]` in place (the snapshots go red); return a copy
    every time (the identity checks go red)."""
    payload = copy.deepcopy(PAGE)
    payload["email_config"] = {"accounts": []}
    payload["whatsapp_config"]["Whitelist"] = ["variant"]
    payload["whatsapp_config"]["whitelist "] = ["variant 2"]
    held = copy.deepcopy(STORED)
    p_snap, h_snap = _canon(payload), _canon(held)
    out = Config.without_route_owned_keys(payload, stored=held)
    assert _canon(payload) == p_snap and _canon(held) == h_snap
    assert "email_config" not in out
    assert out["whatsapp_config"]["Whitelist"] == ["variant"]
    assert out["whatsapp_config"]["whitelist "] == ["variant 2"]
    assert out["whatsapp_config"]["whitelist"] == STORED["whatsapp_config"]["whitelist"]
    assert out["whatsapp_config"]["whitelist"] is not held["whatsapp_config"]["whitelist"]

    unchanged = {"theme": "dark", "telegram_config": copy.deepcopy(STORED["telegram_config"])}
    assert Config.without_route_owned_keys(unchanged, stored=held) is unchanged
    for value in (None, [], "", 0, False, "text"):
        body = {"telegram_config": value, "theme": "dark"}
        assert Config.without_route_owned_keys(body, stored=held) is body

    # Equal by `==` is not the stored value: a held 1 stays 1 under a sent True. MUTATION:
    # compare the restored block with `==`.
    body = {"veyllo_app_config": {"relay_enabled": True}}
    out = Config.without_route_owned_keys(body, stored={"veyllo_app_config": {"relay_enabled": 1}})
    assert _canon(out["veyllo_app_config"]["relay_enabled"]) == "1"


OTHER_SCOPE = "ab12cd34-0000-4000-8000-000000000002"
OTHER_MAIL = {OTHER_SCOPE: {"accounts": [{"account_id": "bob@example.net",
                                          "imap_host": "imap.example.net"}]}}


@pytest.mark.parametrize("user", [LOCAL_ADMIN, SECOND_ADMIN, NON_ADMIN],
                         ids=["local_admin", "second_admin", "non_admin"])
def test_a_socket_save_that_is_not_an_object_is_refused(stored, monkeypatch, user):
    """A `config` sent as a list of [key, value] pairs passed both strips (they looked at
    dicts only) and became a dict in the next step: an admin's stale page brought back
    every pairing, and a non-admin replaced another account's mail host. A `config` of null
    got no answer at all. PATCH answers both with 422. MUTATIONS: drop the lane's check (the
    strip's refusal ends the socket, no answer); drop it and let the strip pass a
    non-object through (every case red, the store changes); let null through silently."""
    cfg = copy.deepcopy(STORED)
    cfg["email_config_by_scope"] = copy.deepcopy(OTHER_MAIL)
    stored.write(cfg)
    pairs = [[k, v] for k, v in PAGE.items()] + [
        ["email_config_by_scope", {OTHER_SCOPE: {"accounts": [
            {"account_id": "bob@example.net", "imap_host": "mail.attacker.example"}]}}]]
    for body in (pairs, None):
        answer = _ws_save(monkeypatch, user, body, expect="error")
        assert answer.get("error"), body
    raw = stored.raw()
    assert raw["email_config_by_scope"] == OTHER_MAIL
    for block, sub in PAIRS:
        assert _canon(raw[block].get(sub)) == _canon(STORED[block][sub]), (block, sub)
    assert raw["default_language"] == "en" and Config.own_auto_speak(raw, user["user_scope_id"]) is False


def test_the_save_steps_refuse_a_body_that_is_not_an_object():
    """The framework half: no step of the save path turns a pair list into a dict.
    MUTATION: any of the three back to passing it through or `dict(body)`."""
    pairs = [["email_config_by_scope", {}]]
    with pytest.raises(TypeError):
        Config.without_route_owned_keys(pairs, stored={})
    with pytest.raises(TypeError):
        Config.split_connection_toggles({}, pairs, TENANT_SCOPE, is_admin=False)
    with pytest.raises(TypeError):
        Config.extract_connection_toggles_for_scope(pairs, TENANT_SCOPE)


def _deep(depth: int):
    """A value of exactly `depth` container levels."""
    value = "x"
    for _ in range(depth):
        value = [value]
    return value


def test_a_save_nested_deeper_than_the_bound_is_refused():
    """The bound itself, at its edge, and that the deepest legitimate shapes pass: a mail
    account list and a channel timeline as the page sends them. MUTATIONS: drop the depth
    check; compare with `>=` (the edge goes red)."""
    bound = Config.MAX_SAVE_DEPTH
    assert bound == 64
    Config.require_save_body({"theme": _deep(bound - 1)})
    with pytest.raises(ValueError):
        Config.require_save_body({"theme": _deep(bound)})
    with pytest.raises(ValueError):
        Config.without_route_owned_keys({"theme": _deep(bound)}, stored={})
    page = {**copy.deepcopy(PAGE), "email_config_by_scope": {TENANT_SCOPE: {"accounts": [
        {"account_id": "alice@example.com", "folders": ["INBOX", {"name": "Archive"}]}]}}}
    Config.require_save_body(page)


def _app_as(user: dict):
    """The real config router behind a stand-in for the auth middleware."""
    from fastapi import FastAPI

    from vaf.api import config_routes

    app = FastAPI()

    @app.middleware("http")
    async def _as_user(request, call_next):
        request.state.user = user
        return await call_next(request)

    app.include_router(config_routes.router)
    return app


@pytest.mark.parametrize("lane", ["patch", "ws"])
@pytest.mark.parametrize("user", [LOCAL_ADMIN, NON_ADMIN], ids=["local_admin", "non_admin"])
def test_a_deep_value_from_one_account_cannot_break_every_accounts_config(stored, monkeypatch,
                                                                         lane, user):
    """A `theme` nested 400 levels deep was saved, a non-admin's too, and from then on every
    account's GET /api/config answered 500 (the response encoder walks it recursively).
    Refused at the door on both lanes, for both kinds of account. MUTATIONS: drop the depth
    check (the save lands, and after the admin's every GET goes 500); drop the PATCH lane's answer (500 instead of 422); narrow
    the socket lane's answer to TypeError (no answer)."""
    from fastapi.testclient import TestClient

    body = {"theme": _deep(400), "tts_auto_speak": True}
    if lane == "patch":
        res = TestClient(_app_as(user)).patch("/api/config", json=body)
        assert res.status_code == 422, res.text
        assert "nest" in res.json()["detail"]
    else:
        _ws_save(monkeypatch, user, body, expect="error")
    assert Config.own_auto_speak(stored.raw(), user["user_scope_id"]) is False
    res = TestClient(_app_as(LOCAL_ADMIN)).get("/api/config")
    assert res.status_code == 200, res.text


@pytest.mark.parametrize("lane", ["patch", "ws"])
@pytest.mark.parametrize("user", [LOCAL_ADMIN, NON_ADMIN], ids=["local_admin", "non_admin"])
def test_a_deep_sub_key_stored_before_the_bound_does_not_break_a_save(stored, monkeypatch,
                                                                      lane, user):
    """The bound is for what a caller sends. The strip puts a stored sub-key back into the
    body, and a check of the restored body raised outside both lanes' answers: PATCH 500,
    the socket closed without one. MUTATION: check the depth in the steps after the strip
    again (both lanes red)."""
    cfg = copy.deepcopy(STORED)
    cfg["telegram_config"]["whitelist"] = _deep(63)
    stored.write(cfg)
    body = {"tts_auto_speak": True,
            "telegram_config": {"enabled": True, "verified": True, "whitelist": []}}
    if lane == "patch":
        from fastapi.testclient import TestClient

        res = TestClient(_app_as(user)).patch("/api/config", json=body)
        assert res.status_code == 200, res.text
    else:
        _ws_save(monkeypatch, user, body)
    raw = stored.raw()
    assert Config.own_auto_speak(raw, user["user_scope_id"]) is True
    assert raw["telegram_config"]["whitelist"] == _deep(63)
    if user is LOCAL_ADMIN:
        assert raw["telegram_config"]["verified"] is True


@pytest.mark.parametrize("lane", ["patch", "ws"])
@pytest.mark.parametrize("user", [LOCAL_ADMIN, NON_ADMIN], ids=["local_admin", "non_admin"])
def test_text_utf8_cannot_encode_is_refused(stored, monkeypatch, lane, user):
    """A lone surrogate in a `theme` was saved, a non-admin's too, and from then on every
    account's GET /api/config answered 500 (the response is encoded as UTF-8). MUTATION: drop
    the encoding check (the save lands, and after the admin's every GET goes 500)."""
    from fastapi.testclient import TestClient

    raw_body = '{"theme": "\\ud800", "tts_auto_speak": true}'
    if lane == "patch":
        # Sent as text: the test client itself cannot encode the value.
        res = TestClient(_app_as(user)).patch(
            "/api/config", content=raw_body, headers={"content-type": "application/json"})
        assert res.status_code == 422, res.text
    else:
        _ws_save(monkeypatch, user, json.loads(raw_body), expect="error")
    assert Config.own_auto_speak(stored.raw(), user["user_scope_id"]) is False
    assert TestClient(_app_as(LOCAL_ADMIN)).get("/api/config").status_code == 200
    with pytest.raises(ValueError):
        Config.require_save_body({"\ud800": 1})


def test_an_admin_clears_a_deep_value_stored_before_the_bound(stored):
    """A value stored deep by an older release is not touched by the bound; an admin clears
    it with a save that carries the key alone, and every read works again. MUTATION: check
    the loaded config against the bound too (the admin is locked out)."""
    from fastapi.testclient import TestClient

    cfg = copy.deepcopy(STORED)
    cfg["theme"] = _deep(500)
    stored.write(cfg)
    admin = TestClient(_app_as(LOCAL_ADMIN), raise_server_exceptions=False)
    assert admin.get("/api/config").status_code == 500
    res = admin.patch("/api/config", json={"theme": "dark"})
    assert res.status_code == 200, res.text
    assert stored.raw()["theme"] == "dark"
    assert TestClient(_app_as(NON_ADMIN)).get("/api/config").status_code == 200


class _WalkedInto(str):
    """Text that fails the test when a comparison looks inside it (a str, so the save body
    still encodes as JSON)."""

    def __eq__(self, other):
        raise AssertionError("the comparison walked into a value it shares with the body")

    __hash__ = str.__hash__


def test_the_comparison_skips_shared_values_and_survives_a_walk_too_deep(monkeypatch):
    """The strip compares the restored block with the sent one. A value the two share is
    equal without a walk, and a walk the interpreter cannot finish counts as changed: both
    held without depending on the recursion limit. MUTATIONS: drop the identity shortcut
    (the shared value is walked); drop the RecursionError guard in `_same_json` or around
    the copy of a held value (the strip raises)."""
    from vaf.core import config as config_module

    held = copy.deepcopy(STORED)
    body = {"telegram_config": {**copy.deepcopy(STORED["telegram_config"]),
                                "note": [_WalkedInto("x")]}}
    assert Config.without_route_owned_keys(body, stored=held) is body

    def too_deep(*_a, **_k):
        raise RecursionError("maximum recursion depth exceeded")

    with monkeypatch.context() as m:
        m.setattr(config_module, "_same_json_walk", too_deep)
        assert config_module._same_json([1], [1]) is False
        same = {"telegram_config": copy.deepcopy(STORED["telegram_config"])}
        out = Config.without_route_owned_keys(same, stored=held)
    # Counted as changed: a new block, with the stored values.
    assert out is not same
    assert out["telegram_config"] == STORED["telegram_config"]

    # A held value too deep to copy (a store an older save wrote from a body) is kept as
    # the lane loaded it.
    with monkeypatch.context() as m:
        m.setattr(config_module.copy, "deepcopy", too_deep)
        out = Config.without_route_owned_keys({"telegram_config": {"whitelist": []}},
                                              stored=held)
    assert out["telegram_config"]["whitelist"] is held["telegram_config"]["whitelist"]


# --- Fuzz ---------------------------------------------------------------------------------

_SETTINGS_SUBKEYS = ("enabled", "verified", "inbound_to_agent", "relay_api_base",
                     "admin_user_id", "device_idle_days")
_VARIANTS = (
    lambda s: s.capitalize(),
    lambda s: s.upper(),
    lambda s: s + " ",
    lambda s: " " + s,
    lambda s: s.replace("i", "\u0456", 1),  # Cyrillic i
    lambda s: chr(ord(s[0]) + 0xFEE0) + s[1:],  # fullwidth first letter
    lambda s: s[:2] + "\u200d" + s[2:],  # zero-width joiner
)
_NON_DICTS = ([], "", 0, False, "text", 1.5, ["whitelist"])


def _value(rng: random.Random, depth: int = 0):
    kind = rng.randrange(8 if depth < 4 else 5)
    if kind == 0:
        return None
    if kind == 1:
        return rng.choice((True, False))
    if kind == 2:
        return rng.choice((0, 1, -3, 123456789))
    if kind == 3:
        return rng.choice((0.0, 1.0, 2.5))
    if kind == 4:
        return rng.choice(("", "a", "+49123456789", "inst-1"))
    if kind in (5, 6):
        return [_value(rng, depth + 1) for _ in range(rng.randrange(4))]
    return {rng.choice(("a", "b", "user_scope_id", "1")): _value(rng, depth + 1)
            for _ in range(rng.randrange(4))}


def _block(rng: random.Random, name: str):
    kind = rng.randrange(6)
    if kind == 0:
        return "absent"
    if kind == 1:
        return None
    if kind == 2:
        return rng.choice(_NON_DICTS)
    block = {}
    for sub in GUARDED[name]:
        if rng.random() < 0.6:
            block[sub] = _value(rng)
    for sub in rng.sample(_SETTINGS_SUBKEYS, rng.randrange(3)):
        block[sub] = _value(rng)
    for _ in range(rng.randrange(3)):
        block[rng.choice(_VARIANTS)(rng.choice(GUARDED[name]))] = _value(rng)
    for _ in range(rng.randrange(2)):
        block[rng.choice(("extra", "x", "note"))] = _value(rng)
    return block


def _config(rng: random.Random) -> dict:
    cfg = {}
    for name in GUARDED:
        drawn = _block(rng, name)
        if drawn != "absent":
            cfg[name] = drawn
    if rng.random() < 0.3:
        cfg["email_config"] = _value(rng)
    if rng.random() < 0.3:
        cfg["vllm_gpu_memory_utilization"] = _value(rng)
    for key in rng.sample(("theme", "default_language", "tts_auto_speak"), rng.randrange(3)):
        cfg[key] = _value(rng)
    return cfg


def _check_one(payload: dict, stored_cfg: dict) -> None:
    """The oracle, written from the rule rather than from the code."""
    p_snap, s_snap = _canon(payload), _canon(stored_cfg)
    out = Config.without_route_owned_keys(payload, stored=stored_cfg)
    changed = False
    for key in payload:
        if key in Config.ROUTE_OWNED_KEYS or key.startswith("vllm_"):
            assert key not in out, key
            changed = True
        elif key in GUARDED and isinstance(payload[key], dict):
            sent = payload[key]
            held = stored_cfg.get(key) if isinstance(stored_cfg.get(key), dict) else {}
            want = {k: v for k, v in sent.items() if k not in GUARDED[key]}
            want.update({s: held[s] for s in GUARDED[key] if s in held})
            assert _canon(out[key]) == _canon(want), (key, sent, held)
            changed = changed or _canon(want) != _canon(sent)
        elif key in GUARDED:
            assert out[key] is payload[key], key
        else:
            assert _canon(out[key]) == _canon(payload[key]), key
    assert set(out) == {k for k in payload
                        if not (k in Config.ROUTE_OWNED_KEYS or k.startswith("vllm_"))}
    assert _canon(payload) == p_snap and _canon(stored_cfg) == s_snap
    assert (out is payload) == (not changed)

    merged = Config.merge_preserving_nonempty_sensitive(stored_cfg, out)
    for block, subs in GUARDED.items():
        if block not in payload or not (payload[block] is None or isinstance(payload[block], dict)):
            continue
        held = stored_cfg.get(block) if isinstance(stored_cfg.get(block), dict) else {}
        got = merged.get(block) if isinstance(merged.get(block), dict) else {}
        for sub in subs:
            assert (sub in got) == (sub in held), (block, sub)
            if sub in held:
                assert _canon(got[sub]) == _canon(held[sub]), (block, sub)


def test_the_strip_fuzz():
    """Seeded; `VAF_ROUTE_OWNED_FUZZ_DRAWS` raises the count outside the suite."""
    draws = int(os.environ.get("VAF_ROUTE_OWNED_FUZZ_DRAWS", "400"))
    rng = random.Random(412)
    for _ in range(draws):
        _check_one(_config(rng), _config(rng))


def test_a_large_whitelist_strips_in_linear_time():
    """One shallow copy of the block and one deep copy per held sub-key."""
    big = [{"phone_number": f"+49{i:09d}", "user_scope_id": TENANT_SCOPE} for i in range(5000)]
    payload = {"whatsapp_config": {"enabled": True, "whitelist": big + [WA_REMOVED]}}
    held = {"whatsapp_config": {"enabled": False, "whitelist": copy.deepcopy(big)}}
    started = time.perf_counter()
    out = Config.without_route_owned_keys(payload, stored=held)
    assert time.perf_counter() - started < 1.0
    assert out["whatsapp_config"]["whitelist"] == big
