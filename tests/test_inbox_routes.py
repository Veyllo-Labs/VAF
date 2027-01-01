# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The inbox routes (vaf/api/inbox_routes.py): the Posteingang reads the rows vaf/core/inbox.py
builds, the footer badge reads the counts, a mark round-trips, one history shape serves every
lane, and a GET never asks a bridge.

MUTATION: let the list route call get_whatsapp_chats and the first test goes red; drop the
scope from the identity and the other-scope test goes red; accept a seen for a room that is
not the person's and the refusal test goes red; drop the mail-seen signal and its test goes red.
"""
import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import vaf.api.inbox_routes as ir
from vaf.core import channel_message_store as store
from vaf.core.platform import Platform

SCOPE = "11111111-2222-3333-4444-555555555555"
OTHER = "66666666-7777-8888-9999-000000000000"
NOW = time.time() - 3600.0   # an hour ago: the marks stamp real time and must land after the seed

CONFIG = {
    "whatsapp_config": {"whitelist": [], "reply_window_hours": 72},
    "telegram_config": {"bot_token": "t", "verified": True, "whitelist": [], "relay_whitelist": []},
    "discord_config": {"verified": True, "admin_user_id": "42"},
}


def _request(scope=SCOPE, username="alice"):
    return SimpleNamespace(state=SimpleNamespace(user={"username": username, "user_scope_id": scope}))


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    import vaf.core.config as cfg_mod
    monkeypatch.setattr(cfg_mod.Config, "get", classmethod(lambda cls, key, default=None: CONFIG.get(key, default)))
    import vaf.core.contacts_store as contacts
    monkeypatch.setattr(contacts, "front_office_endpoints",
                        lambda username=None, user_scope_id=None, channel="whatsapp": set())
    monkeypatch.setattr(contacts, "is_local_admin_caller", lambda username, user_scope_id: False)
    monkeypatch.setattr(contacts, "get_contact_name_by_phone", lambda phone, username=None, user_scope_id=None: None)
    signals = []
    monkeypatch.setattr("vaf.core.agent_events.announce_change",
                        lambda scope, signal: signals.append(scope) if signal == "inbox_changed" else None)
    store._reset_announce_state()   # cancels the timers an earlier test left behind; the dicts stay the module's own
    import vaf.core.session as session_mod
    monkeypatch.setattr(session_mod, "_room_rows", lambda scope: [])
    import vaf.core.whatsapp_auth as wa_auth
    monkeypatch.setattr(wa_auth, "whatsapp_auth_exists", lambda username: username == "alice")
    import vaf.api.whatsapp_bridge as wa
    monkeypatch.setattr(wa, "has_process_for_user", lambda username, scope=None: scope == SCOPE)
    monkeypatch.setattr(wa, "get_whatsapp_chats", lambda *a, **k: pytest.fail("a GET asked the bridge"))
    import vaf.api.telegram_bridge as tg
    monkeypatch.setattr(tg, "is_bridge_running", lambda: False)
    return signals


def _msg(chat, body, direction="in", ts=NOW, sender=None, channel="whatsapp", message_id=None):
    store.append_message("alice", chat, body, direction=direction, ts=ts, sender_jid=sender, channel=channel,
                         user_scope_id=SCOPE, message_id=message_id)


def _list(request=None, **kw):
    return asyncio.run(ir.list_inbox(request or _request(), **kw))


def test_the_list_carries_rows_counts_and_status_without_asking_a_bridge(world):
    _msg("+491700000042", "hallo", ts=NOW - 10, message_id="a1")
    _msg("7", "hi", ts=NOW - 5, channel="telegram", message_id="a2")
    out = _list()
    assert [r["key"] for r in out["rows"]] == ["telegram:7", "whatsapp:+491700000042"]
    assert out["counts"]["waits"] == 2 and out["counts"]["unread"] == 2
    assert out["status"]["whatsapp"] == {"linked": True, "running": True}
    assert out["status"]["telegram"] == {"configured": False, "running": False}, "not on the bot"
    assert out["status"]["discord"] == {"configured": False, "running": False}, "not the local admin"
    assert out["status"]["mail"] == {"accounts": 0, "last_sync_at": None}
    only = _list(channel="whatsapp", view="waits")
    assert [r["key"] for r in only["rows"]] == ["whatsapp:+491700000042"] and only["channels"] == ["whatsapp"]
    assert [r["key"] for r in _list(channel="telegram,whatsapp", limit=1)["rows"]] == ["telegram:7"]
    with pytest.raises(HTTPException) as e:
        _list(channel="fax")
    assert e.value.status_code == 400


def _telegram(monkeypatch, *, whitelist=(), relay=(), switch=True, bot_on=True, running=True):
    monkeypatch.setitem(CONFIG, "telegram_config", {
        "enabled": bot_on, "bot_token": "t", "verified": True,
        "whitelist": [{"user_scope_id": s, "telegram_user_id": "7"} for s in whitelist],
        "relay_whitelist": [{"user_scope_id": s, "telegram_user_id": "8"} for s in relay]})
    monkeypatch.setitem(CONFIG, "connection_enabled_by_scope", {SCOPE: {"telegram": switch}})
    monkeypatch.setattr("vaf.api.telegram_bridge.is_bridge_running", lambda: running)


def test_an_account_hears_about_its_own_whatsapp_and_not_about_anybody_elses(world, monkeypatch):
    """Somebody's bridge runs all the while. MUTATION: ask is_bridge_running instead of the
    account's own process - red."""
    monkeypatch.setattr("vaf.api.whatsapp_bridge.is_bridge_running", lambda: True)
    assert _list()["status"]["whatsapp"] == {"linked": True, "running": True}
    assert _list(_request(OTHER, "bob"))["status"]["whatsapp"] == {"linked": False, "running": False}


@pytest.mark.parametrize("setup, expected", [
    ({}, (False, False)),
    ({"whitelist": [OTHER]}, (False, False)),
    ({"whitelist": [None]}, (False, False)),
    ({"whitelist": [SCOPE]}, (True, True)),
    ({"relay": [SCOPE]}, (True, True)),
    ({"whitelist": [SCOPE], "switch": False}, (True, False)),
    ({"whitelist": [SCOPE], "running": False}, (True, False)),
])
def test_an_account_hears_about_the_shared_telegram_bot_once_it_is_on_it(world, monkeypatch, setup, expected):
    """MUTATION: drop the own entry or the own switch from the answer - its rows are red."""
    _telegram(monkeypatch, **setup)
    status = _list()["status"]["telegram"]
    assert (status["configured"], status["running"]) == expected


def test_an_administrator_still_sees_the_state_of_the_bot(world, monkeypatch):
    """MUTATION: treat everybody as an ordinary account - red."""
    _telegram(monkeypatch)
    admin = SimpleNamespace(state=SimpleNamespace(
        user={"username": "carol", "user_scope_id": OTHER, "role": "admin"}))
    assert _list(admin)["status"]["telegram"] == {"configured": True, "running": True}
    assert _list(SimpleNamespace(state=SimpleNamespace(user=None)))["status"]["telegram"]["running"]


def test_the_summary_counts_waits_and_unread_for_the_badge(world):
    _msg("+491700000042", "hallo", ts=NOW - 10, message_id="b1")
    _msg("+491700000042", "answer", direction="out", ts=NOW - 5, sender="agent", message_id="b2")
    _msg("+491700000050", "moin", ts=NOW - 3, message_id="b3")
    out = asyncio.run(ir.inbox_summary(_request()))
    assert (out["waits"], out["unread"], out["all"], out["agent"]) == (1, 2, 2, 1)
    assert out["waits_per_channel"] == {"whatsapp": 1, "telegram": 0, "discord": 0, "mail": 0, "room": 0}
    assert out["per_channel"]["whatsapp"] == 2 and out["stored_per_channel"]["whatsapp"] == 2
    # The rail's toggles reach the summary: with done rows shown, the person's own reply counts too.
    _msg("+491700000060", "bye", direction="out", ts=NOW - 2, sender=store.OWNER_SENDER, message_id="b4")
    assert asyncio.run(ir.inbox_summary(_request()))["all"] == 2
    assert asyncio.run(ir.inbox_summary(_request(), done=True))["all"] == 3


def test_the_bulk_toggle_reaches_the_list_the_summary_and_the_bulk_read(world, monkeypatch):
    seen = []
    import vaf.core.inbox as inbox_mod
    real = inbox_mod.list_conversations
    monkeypatch.setattr(inbox_mod, "list_conversations", lambda *a, **kw: seen.append(kw.get("include_bulk")) or real(*a, **kw))
    _list(bulk=True); _list()
    asyncio.run(ir.inbox_summary(_request(), bulk=True)); asyncio.run(ir.inbox_summary(_request()))
    assert seen == [True, False, True, False]
    marks = []
    monkeypatch.setattr(inbox_mod, "mark_all_seen", lambda *a, **kw: marks.append(kw.get("include_bulk")) or {})
    asyncio.run(ir.inbox_marks_all(_request(), {"bulk": True})); asyncio.run(ir.inbox_marks_all(_request(), {}))
    asyncio.run(ir.inbox_marks_all(_request(), {"bulk": "false"}))
    assert marks == [True, False, False]


def test_the_veyllo_app_is_no_channel_of_the_routes(world):
    """The Veyllo App's chat is not an inbox conversation (its conversation is the Veyllo App
    room): the list, the marks and "mark all as read" refuse the name with a 400 that names
    the lanes, and the summary has no count for it.
    MUTATION: `MESSENGERS = CHAT_CHANNELS` in vaf/core/inbox.py - red."""
    _msg("a1b2c3d4e5f6", "Spiel Musik", ts=NOW - 20, message_id="c1", channel="veyllo_app")
    _msg("a1b2c3d4e5f6", "Gern", direction="out", ts=NOW - 10, message_id="ask-1", channel="veyllo_app")
    with pytest.raises(HTTPException) as e:
        _list(channel="veyllo_app")
    assert e.value.status_code == 400
    assert e.value.detail == "unknown channel: veyllo_app (one of: all, whatsapp, telegram, discord, mail, room)"
    with pytest.raises(HTTPException) as e:
        asyncio.run(ir.inbox_marks(_request(), {"channel": "veyllo_app", "id": "a1b2c3d4e5f6", "seen": True}))
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        asyncio.run(ir.inbox_marks_all(_request(), {"channels": ["veyllo_app"]}))
    assert e.value.status_code == 400 and "whatsapp" in e.value.detail
    out = asyncio.run(ir.inbox_summary(_request()))
    assert (out["all"], out["unread"], out["waits"], out["agent"]) == (0, 0, 0, 0), "the person's own app line is nobody's unread"
    assert "veyllo_app" not in out["per_channel"] and "veyllo_app" not in out["waits_per_channel"]
    assert _list()["rows"] == []


def test_marks_all_reads_the_selection_and_refuses_an_unknown_channel(world):
    _msg("+491700000042", "wann?", ts=NOW - 20, message_id="a1")
    _msg("7", "und du?", ts=NOW - 10, message_id="a2", channel="telegram")
    out = asyncio.run(ir.inbox_marks_all(_request(), {"channels": ["whatsapp"]}))
    assert out["ok"] is True and out["moved"]["whatsapp"] == 1 and "telegram" not in out["moved"]
    rows = {r["key"]: r for r in _list()["rows"]}
    assert rows["whatsapp:+491700000042"]["unread"] == 0 and rows["telegram:7"]["unread"] == 1
    out = asyncio.run(ir.inbox_marks_all(_request(), {}))
    assert out["moved"]["telegram"] == 1 and _list()["counts"]["unread"] == 0 and _list()["counts"]["waits"] == 0
    with pytest.raises(HTTPException) as e:
        asyncio.run(ir.inbox_marks_all(_request(), {"channels": ["fax"]}))
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        asyncio.run(ir.inbox_marks_all(_request(), {"channels": 7}))
    with pytest.raises(HTTPException) as e:
        asyncio.run(ir.inbox_marks_all(_request(), {"channels": []}))
    assert e.value.detail == "no channel"
    assert asyncio.run(ir.inbox_marks_all(_request(), {"channels": "telegram", "groups": "false"}))["moved"] == {"telegram": 0}, "the string false reads as false"
    assert set(asyncio.run(ir.inbox_marks_all(_request(), {"channels": ["all"]}))["moved"]) >= {"whatsapp", "telegram"}, "all inside a list is the string form"


def test_marks_round_trip_seen_lifts_unread_done_hides_and_an_unknown_rooms_seen_is_refused(world):
    _msg("+491700000042", "hallo", ts=NOW - 10, message_id="c1")
    asyncio.run(ir.inbox_marks(_request(), {"channel": "whatsapp", "id": "+491700000042", "seen": True}))
    row = _list()["rows"][0]
    assert row["unread"] == 0 and row["waits"] is False, "opening a chat reads it, and a read chat no longer waits for you"
    out = asyncio.run(ir.inbox_marks(_request(), {"channel": "whatsapp", "id": "+491700000042", "done": True}))
    assert out["ok"] is True and out["done"] is True
    assert _list()["rows"] == []
    assert _list(done=True)["rows"][0]["done"] is True
    asyncio.run(ir.inbox_marks(_request(), {"channel": "whatsapp", "id": "+491700000042", "done": False}))
    assert _list()["rows"][0]["done"] is False and _list()["rows"][0]["waits"] is False, "reopened, and still read"
    with pytest.raises(HTTPException) as e:
        asyncio.run(ir.inbox_marks(_request(), {"channel": "room", "id": "r1", "seen": True}))
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        asyncio.run(ir.inbox_marks(_request(), {"channel": "whatsapp", "id": "+491700000042"}))
    assert e.value.status_code == 400


def test_the_mail_seen_mark_announces_the_change_itself(world, monkeypatch):
    import vaf.core.inbox as core_inbox
    calls = []
    monkeypatch.setattr(core_inbox, "mark_conversation",
                        lambda *a, **k: calls.append((a, k)) or {"channel": "mail", "id": "3", "seen": True})
    asyncio.run(ir.inbox_marks(_request(), {"channel": "mail", "id": "3", "seen": True}))
    assert world == [SCOPE] and calls[0][0] == ("alice", SCOPE, "mail", "3") and calls[0][1] == {"seen": True, "done": None}


def test_history_is_the_pane_shape_and_another_scope_sees_nothing(world):
    _msg("+491700000042", "hallo", ts=NOW - 10, message_id="d1")
    _msg("+491700000042", "hi back", direction="out", ts=NOW - 5, sender="agent", message_id="d2")
    out = asyncio.run(ir.inbox_history(_request(), channel="whatsapp", id="+491700000042"))
    assert [(m["role"], m["sender"], m["content"]) for m in out["messages"]] == \
        [("user", "them", "hallo"), ("assistant", "agent", "hi back")]
    assert set(out["messages"][0]) == {"role", "content", "timestamp", "content_type", "sender"}
    other = _request(scope=OTHER, username="bob")
    assert asyncio.run(ir.inbox_history(other, channel="whatsapp", id="+491700000042"))["messages"] == []
    assert _list(other)["rows"] == [] and _list(other)["status"]["whatsapp"]["linked"] is False
    with pytest.raises(HTTPException) as e:
        asyncio.run(ir.inbox_history(_request(), channel="mail", id="nope"))
    assert e.value.status_code == 400


def test_no_bridge_round_trip_and_the_server_wires_the_routes_and_the_signal():
    src = Path(ir.__file__).read_text(encoding="utf-8")
    assert "get_whatsapp_chats" not in src and "get_connection_status" not in src and "wait_timeout" not in src
    assert src.count("asyncio.to_thread(") >= 5, "every store read leaves the event loop"
    server = (Path(__file__).resolve().parent.parent / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    from vaf.harness.web_server import ROUTER_TABLE
    assert "vaf.api.inbox_routes" in [row.module for row in ROUTER_TABLE]
    assert ('_mail_sup.on_change(\n            lambda scope, _account_id, _stats: '
            'announce_change(scope, "inbox_changed"))') in server
