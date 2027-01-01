# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The three channel dashboards read the rows the inbox reads (vaf/api/whatsapp_routes.py,
telegram_routes.py, discord_routes.py): the count is the store's, the newest message and the
person's own state (unread, waits, done) come from `chat_overview` + `chat_state`, and the
WhatsApp reply window is computed from the same rows, so nothing asks a bridge or a session file.

MUTATION: bring back the session-size overwrite and the WhatsApp count test goes red; ask the
bridge and the no-bridge guard goes red; drop the Discord sessions
and the last test goes red.
"""
import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.api.discord_routes as dr
import vaf.api.telegram_routes as tr
import vaf.api.whatsapp_routes as routes
from vaf.api import whatsapp_bridge as wa
from vaf.core import channel_message_store as store
from vaf.core.config import Config
from vaf.core.platform import Platform

SCOPE = "11111111-2222-3333-4444-555555555555"
OTHER = "66666666-7777-8888-9999-000000000000"
NOW = time.time() - 3600.0
WINDOW_H = 72


def _request(scope=SCOPE, username="alice", role="user"):
    return SimpleNamespace(state=SimpleNamespace(user={"username": username, "user_scope_id": scope, "role": role}))


def _msg(chat, body, direction="in", ts=NOW, sender=None, channel="whatsapp", user="alice", scope=SCOPE, message_id=None):
    store.append_message(user, chat, body, direction=direction, ts=ts, sender_jid=sender, channel=channel,
                         user_scope_id=scope, message_id=message_id)


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "app")
    config = {
        "whatsapp_config": {"enabled": True, "inbound_to_agent": True, "reply_window_hours": WINDOW_H, "whitelist": []},
        "telegram_config": {"whitelist": [{"telegram_user_id": "7", "vaf_username": "alice", "user_scope_id": SCOPE}],
                            "relay_whitelist": [{"telegram_user_id": "11", "vaf_username": "alice", "user_scope_id": SCOPE}],
                            # A row as the bridge writes it, with the scope it was accepted for.
                            "chat_activity": [{"chat_id": "11", "user_scope_id": SCOPE, "ts": int(NOW) - 900}]},
        "discord_config": {"verified": True, "admin_user_id": "42", "admin_username": "adm", "enabled": True},
        "channel_ingress_policy": None,
    }
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: config.get(key, default)))
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: {"whatsapp_config": dict(config["whatsapp_config"])}))
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, cfg: None))
    monkeypatch.setattr("vaf.core.agent_events.announce_change", lambda scope, signal: None)
    store._reset_announce_state()   # cancels the timers an earlier test left behind; the dicts stay the module's own
    # WhatsApp: the bridge answers nothing; the rows must come from the store alone.
    monkeypatch.setattr(routes, "caller_is_admin", lambda req: False)
    monkeypatch.setattr(wa, "get_whatsapp_chats", lambda *a, **k: [])
    monkeypatch.setattr(wa, "is_bridge_running", lambda: False)
    monkeypatch.setattr(wa, "get_connection_status", lambda *a, **k: False)
    monkeypatch.setattr(wa, "get_lid_mappings", lambda *a, **k: [])
    monkeypatch.setattr(wa, "get_contact_names", lambda *a, **k: {})
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *a, **k: None)
    # Telegram: no getMe round trip, the caller is not the admin.
    monkeypatch.setattr(tr, "_get_bot_username", lambda: None)
    monkeypatch.setattr(tr, "caller_is_admin", lambda req: False)
    import vaf.api.discord_bridge as dc
    monkeypatch.setattr(dc, "is_bridge_running", lambda: False)
    return config


def test_whatsapp_rows_carry_the_stores_count_the_state_and_the_reply_window(world):
    _msg("+491700000042", "hallo", ts=NOW - 100, message_id="w1")
    _msg("+491700000042", "hi", direction="out", ts=NOW - 50, sender="agent", message_id="w2")
    _msg("+491700000042", "und wann?", ts=NOW - 10, message_id="w3")
    _msg("+491700000050", "moin", ts=NOW - 5, message_id="w4")
    _msg("+491700000060", "done?", ts=NOW - 30, message_id="w5")
    _msg("+491700000060", "yes", direction="out", ts=NOW - 20, sender=store.OWNER_SENDER, message_id="w6")
    _msg("+491700000070", "danke!", ts=NOW - 40, message_id="w7")
    out = asyncio.run(routes.get_whatsapp_dashboard(_request()))
    by_id = {s["chat_id"]: s for s in out["sessions"]}
    a, b, c = by_id["+491700000042"], by_id["+491700000050"], by_id["+491700000060"]
    assert a["message_count"] == 3 and a["unread"] == 2 and a["waits"] is True and a["waits_reason"] == "unanswered"
    assert by_id["+491700000070"]["waits"] is False and by_id["+491700000070"]["unread"] == 1, "a thank-you waits for nobody"
    # The mode is the lane's own answer (nobody allowed this number and Inbound is shut, so
    # read-only), and the window's timestamp rides along for the window's "still convenient to
    # answer" line. MUTATION: derive the type from the reply window again and this goes red.
    assert a["type"] == "unknown" and a["reply_window_until"] == pytest.approx(NOW - 10 + WINDOW_H * 3600)
    assert a["last_preview"] == "und wann?" and a["preview_from"] == "them" and a["answered_by_agent"] is False
    assert b["type"] == "unknown" and b["reply_window_until"] is None and b["unread"] == 1 and b["message_count"] == 1
    assert "answerable" not in a, "a field the UI never read and the window rule could only get wrong"
    assert c["done"] is True and c["waits"] is False and c["preview_from"] == "you", "the person's own reply closes it"
    assert [s["chat_id"] for s in out["sessions"]] == ["+491700000050", "+491700000042", "+491700000060", "+491700000070"]


def test_the_whatsapp_dashboard_fails_closed_when_the_book_cannot_be_read(world, monkeypatch):
    """Same rule as the inbox rows and the Discord window, through the same reader
    (`inbox.access_inputs`): an open channel plus an unreadable book must not paint a blocked
    person as a contact. MUTATION: hand-roll the two lookups in the route again without the
    `known` flag and the second assertion goes red."""
    from vaf.core.channel_ingress_policy import set_front_office
    world["channel_ingress_policy"] = set_front_office(None, True, "whatsapp")
    _msg("+491700000042", "hallo", ts=NOW - 100, message_id="w1")
    out = asyncio.run(routes.get_whatsapp_dashboard(_request()))
    assert {s["chat_id"]: s["type"] for s in out["sessions"]}["+491700000042"] == "contact"

    import vaf.core.contacts_store as cs_mod

    def _broken(*a, **k):
        raise RuntimeError("contacts.json unreadable")
    monkeypatch.setattr(cs_mod, "front_office_endpoints", _broken)
    monkeypatch.setattr(cs_mod, "denied_endpoints", _broken)
    out = asyncio.run(routes.get_whatsapp_dashboard(_request()))
    assert {s["chat_id"]: s["type"] for s in out["sessions"]}["+491700000042"] == "unknown"


def test_a_lid_row_merged_into_its_number_keeps_both_store_keys_and_the_newer_state():
    e164 = {"chat_id": "+491700000042", "last_ts": 100, "unread": 1, "waits": False, "done": True, "reply_window_until": None}
    lid = {"chat_id": "555@lid", "last_ts": 200, "unread": 2, "waits": True, "waits_reason": "unanswered", "done": False,
           "reply_window_until": 900.0, "last_preview": "later", "preview_from": "them"}
    routes._merge_chat_state(e164, lid)
    assert e164["unread"] == 3 and e164["waits"] is True and e164["done"] is False and e164["last_preview"] == "later"
    assert e164["reply_window_until"] == 900.0 and e164["store_chat_ids"] == ["+491700000042", "555@lid"]


def test_the_whatsapp_dashboard_reads_no_session_file_and_no_bridge_rule():
    src = (Path(routes.__file__)).read_text(encoding="utf-8")
    body = src.split("async def get_whatsapp_dashboard(", 1)[1].split("\n@router", 1)[0]
    assert "SessionManager" not in body and "list_chats_from_store" not in body
    assert "conversation_open_until" not in body and "conversation_open(" not in body, \
        "the bridge's copy of the window rule is gone; vaf/core/inbox has the only one"
    assert "asyncio.to_thread(chat_overview" in body and "chat_state(" in body and "reply_window_until(" in body
    # The mode ladder is the shared one too: hand-rolling it is what let a row claim "Front
    # Office" about a chat the bridge refuses. The behaviour itself is asserted above; what is
    # pinned here is that the route ASKS rather than deciding, which no row shape can show.
    assert "chat_mode(" in body


def test_telegram_sessions_come_from_the_store_and_the_activity_log_only_seeds(world):
    _msg("7", "hi", ts=NOW - 10, channel="telegram", message_id="t1")
    _msg("9", "yo", ts=NOW - 5, channel="telegram", message_id="t2")
    out = asyncio.run(tr.get_telegram_dashboard(_request()))
    by_id = {s["chat_id"]: s for s in out["sessions"]}
    seven, nine, eleven = by_id["7"], by_id["9"], by_id["11"]
    assert seven["type"] == "admin" and seven["message_count"] == 1 and seven["unread"] == 1 and seven["waits"] is True
    assert nine["type"] == "unknown" and nine["last_preview"] == "yo" and nine["preview_from"] == "them"
    assert eleven["type"] == "relay" and eleven["last_ts"] == int(NOW) - 900
    assert eleven["message_count"] == 0 and eleven["unread"] == 0, "a chat only the activity log knows has no stored count"
    assert [s["chat_id"] for s in out["sessions"]] == ["9", "7", "11"]


def test_discord_sessions_are_the_admin_stores_rows_and_nobody_elses(world):
    _msg("42", "ping", ts=NOW - 5, channel="discord", user="admin", scope=None, message_id="d1")
    out = asyncio.run(dr.get_discord_dashboard(_request(role="admin")))
    assert [(s["chat_id"], s["type"], s["unread"], s["waits"], s["message_count"]) for s in out["sessions"]] == \
        [("42", "admin", 1, True, 1)]
    assert asyncio.run(dr.get_discord_dashboard(_request(scope=OTHER, username="bob")))["sessions"] == []


def test_a_whatsapp_row_says_whether_the_agent_answers_that_person_and_why(world):
    """The window draws one switch per chat whose number is in the book, so the row carries the
    answer and its reason rather than the bare word on the record: the browser has the policy
    flag, and the flag is not the whole door.

    MUTATION: drop `assistant_reach` from the row and the reasons go red; read the raw flag
    instead of `front_office_doors` and the forwarding case does.
    """
    from vaf.core import contacts_store
    from vaf.core.channel_ingress_policy import set_front_office
    world["channel_ingress_policy"] = set_front_office(None, True, "whatsapp")
    contacts_store.create_contact("Carol", "alice", user_scope_id=SCOPE, whatsapp_phone="+491700000042")
    blocked = contacts_store.create_contact("Dave", "alice", user_scope_id=SCOPE, whatsapp_phone="+491700000050")
    contacts_store.update_contact(blocked["id"], "alice", user_scope_id=SCOPE, assistant_access="denied")
    _msg("+491700000042", "hallo", ts=NOW - 100, message_id="v1")
    _msg("+491700000050", "hallo", ts=NOW - 90, message_id="v2")

    rows = {s["chat_id"]: s for s in asyncio.run(routes.get_whatsapp_dashboard(_request()))["sessions"]}
    carol, dave = rows["+491700000042"], rows["+491700000050"]
    assert (carol["assistant_answers"], carol["assistant_reason"]) == (True, "front_office_open")
    assert (dave["assistant_answers"], dave["assistant_reason"]) == (False, "contact_denied")
    assert carol["contact_access"] is None and dave["contact_access"] == "denied"

    # A number blocked in an older contact file, without a decision of its own. MUTATION: no
    # `blocked=` in the row's `assistant_reach` - the switch promises an answer, red.
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(contacts_store, "blocked_before", lambda *_a: {
            "whatsapp": {contacts_store._endpoint_key("whatsapp", "+491700000042", SCOPE)}})
        rows = {s["chat_id"]: s for s in asyncio.run(routes.get_whatsapp_dashboard(_request()))["sessions"]}
    assert (rows["+491700000042"]["assistant_answers"], rows["+491700000042"]["assistant_reason"]) == \
        (False, "contact_denied")

    # Forwarding off stops every sender before the agent, so the open switch answers nobody
    # here and the row says so instead of showing a switch that promises an answer.
    world["whatsapp_config"] = dict(world["whatsapp_config"], inbound_to_agent=False)
    rows = {s["chat_id"]: s for s in asyncio.run(routes.get_whatsapp_dashboard(_request()))["sessions"]}
    assert rows["+491700000042"]["assistant_answers"] is False
    assert rows["+491700000042"]["assistant_reason"] == "not_paired"
