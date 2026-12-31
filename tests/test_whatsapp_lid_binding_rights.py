# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Who may bind a WhatsApp LID chat to a number, and which lanes read the binding.

THE DEFECT, measured on the code before this change (synthetic scopes and numbers, fake Node
processes, an in-memory config):

- `POST /api/whatsapp/lid-assign` checked neither the role nor ownership and wrote the ONE
  map every account's bridge reads. A non-admin bound a LID to the admin's own number; the
  admin's bridge, receiving from that LID, matched the admin's registered number (the owner
  lane, full tools) and saved the LID as the admin's endpoint for proactive sends.
- `whatsapp_send_jid(<admin's number>)` then answered the attacker's LID: every send to the
  admin went to the attacker.
- The sender loop preferred a LID by SUFFIX in both directions: ten bindings to +0 ... +9
  caught sends to three unrelated numbers.
- `GET /api/whatsapp/dashboard` guessed a binding (one allowed contact without messages, one
  LID chat with messages) and wrote it into that same shared map.
- `POST /api/whatsapp/whitelist/remove` authorised a non-admin by the FIRST entry carrying
  the number and then removed every entry with it, the admin's owner entry included.

THE RULE: an admin's binding goes into the shared map; anybody else's into their own map,
read only by their own lane (`contacts_store.whatsapp_lid_map`). Nothing is guessed, the send
path matches the exact number, and a non-admin removes only their own whitelist entries.
"""
import asyncio
import io
import json
import os
import random
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from vaf.api import whatsapp_bridge as wa
from vaf.api import whatsapp_routes as routes
from vaf.core import channel_message_store as store
from vaf.core import contacts_store
from vaf.core.config import Config
from vaf.core.platform import Platform

ADMIN_SCOPE = "ab12cd34-0000-4000-8000-0000000000aa"
SECOND_ADMIN_SCOPE = "ab12cd34-0000-4000-8000-0000000000bb"
ALICE_SCOPE = "ab12cd34-0000-4000-8000-000000000001"
BOB_SCOPE = "ab12cd34-0000-4000-8000-000000000002"

LOCAL_ADMIN = {"role": "admin", "user_scope_id": ADMIN_SCOPE, "username": "admin"}
SECOND_ADMIN = {"role": "admin", "user_scope_id": SECOND_ADMIN_SCOPE, "username": "carol"}
ALICE = {"role": "user", "user_scope_id": ALICE_SCOPE, "username": "alice"}
BOB = {"role": "user", "user_scope_id": BOB_SCOPE, "username": "bob"}
SCOPES = {"admin": ADMIN_SCOPE, "carol": SECOND_ADMIN_SCOPE, "alice": ALICE_SCOPE, "bob": BOB_SCOPE}

ADMIN_PHONE = "+4917000000001"
LID = "999999999999999@lid"


def _req(user):
    return SimpleNamespace(state=SimpleNamespace(user=user))


class _State(dict):
    """The config dict, with the security log recorder beside it (not inside: a save
    replaces the dict's values with copies)."""
    events: list


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    """An in-memory config the routes and the bridge read and write, scratch stores, and
    a recorder for the security log."""
    state = _State({
        "local_admin_scope_id": ADMIN_SCOPE,
        "local_admin_username": "admin",
        "channel_ingress_policy": None,
        "whatsapp_config": {
            "enabled": True, "inbound_to_agent": True,
            "whitelist": [{"phone_number": ADMIN_PHONE, "user_scope_id": ADMIN_SCOPE, "vaf_username": "admin"}],
        },
    })
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "app")
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: state.get(key, default)))
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: json.loads(json.dumps(state))))
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, c: state.update(json.loads(json.dumps(c)))))
    monkeypatch.setattr("vaf.core.config.scope_id_for_username", lambda name: SCOPES.get(str(name or "")))
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *a, **k: None)
    monkeypatch.setattr(wa, "_wa_pending", {})
    monkeypatch.setattr(wa, "_lid_mappings", {})
    monkeypatch.setattr(wa, "_processes", {})
    monkeypatch.setattr(wa, "_scope_by_user", {})
    events = []
    monkeypatch.setattr(routes, "log_security_event", lambda kind, **f: events.append((kind, f)))
    state.events = events
    return state


def _assign(user, lid=LID, phone=ADMIN_PHONE):
    return asyncio.run(routes.assign_lid_to_number(_req(user), routes.LidAssignRequest(lid_jid=lid, phone_number=phone)))


def _maps(state):
    wc = state["whatsapp_config"]
    return json.dumps({"shared": wc.get("lid_to_e164"), "by_scope": wc.get("lid_to_e164_by_scope")}, sort_keys=True)


def _inbound(monkeypatch, username, scope, from_jid):
    """One inbound message through the real bridge dispatch; returns what it decided."""
    seen = {"explicit": [], "saved": []}
    real = wa.evaluate_ingress

    def _evaluate(channel, policy, *, explicit_match, access):
        seen["explicit"].append(explicit_match)
        return real(channel, policy, explicit_match=explicit_match, access=access)

    monkeypatch.setattr(wa, "evaluate_ingress", _evaluate)
    monkeypatch.setattr(wa, "save_whatsapp_chat_jid", lambda *a: seen["saved"].append(a))
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user",
                        lambda u, s: ([ADMIN_PHONE], [ADMIN_PHONE]) if u == "admin" else ([], []))
    wa._dispatch_bridge_event(username, scope, "message",
                              {"from": from_jid, "senderJid": from_jid, "body": "hi", "chatType": "dm", "messageId": "m1"})
    rec = wa._wa_pending.get(f"{username}|{from_jid}")
    if rec and rec.get("timer") is not None:
        rec["timer"].cancel()
    return seen


# -- AC 1: a non-admin never writes the shared map ---------------------------------------------

def test_a_non_admins_binding_never_gives_a_stranger_the_admins_owner_lane(cfg, monkeypatch):
    """P1. MUTATION: the non-admin branch writes `lid_to_e164` (the old line back): the admin's
    bridge answers the LID as the admin and saves it as the admin's endpoint."""
    out = _assign(ALICE)
    assert out["status"] == "assigned" and "your account only" in out["message"]
    wc = cfg["whatsapp_config"]
    assert "lid_to_e164" not in wc
    assert wc["lid_to_e164_by_scope"] == {ALICE_SCOPE: {LID: ADMIN_PHONE}}

    seen = _inbound(monkeypatch, "admin", ADMIN_SCOPE, LID)
    assert True not in seen["explicit"], "the admin's bridge read the stranger as the owner"
    assert seen["saved"] == [], "the stranger's LID became the admin's endpoint"
    assert store.get_chat_messages("admin", ADMIN_PHONE, user_scope_id=ADMIN_SCOPE) == []
    assert contacts_store.whatsapp_send_jid(ADMIN_PHONE) == "4917000000001@s.whatsapp.net"
    # Recorded, with who made it and that it is theirs alone.
    assert cfg.events == [("channel_paired", {
        "channel": "whatsapp", "username": "alice", "path": LID,
        "detail": f"lid {LID} as {ADMIN_PHONE} (this account only)"})]


# -- AC 2: the own lane works, and only there -------------------------------------------------

def test_a_non_admins_binding_acts_on_their_own_lane_and_nowhere_else(cfg, monkeypatch):
    """MUTATION: `whatsapp_lid_map` overlays every scope's map, or ignores its scope argument."""
    contacts_store.create_contact("Dana", "alice", user_scope_id=ALICE_SCOPE, whatsapp_phone="+491700000077",
                                  allow_as_assistant_user=True)
    contacts_store.create_contact("Dana", "bob", user_scope_id=BOB_SCOPE, whatsapp_phone="+491700000077",
                                  allow_as_assistant_user=True)
    _assign(ALICE, phone="+491700000077")

    assert contacts_store.whatsapp_lid_map(ALICE_SCOPE) == {LID: "+491700000077"}
    assert contacts_store.whatsapp_lid_map(BOB_SCOPE) == {}
    assert contacts_store.whatsapp_lid_map(None) == {}
    assert wa._lid_map_e164(LID, ALICE_SCOPE) == "+491700000077"
    assert wa._lid_map_e164(LID, BOB_SCOPE) == ""
    assert wa._jid_to_chat_id("alice", LID, ALICE_SCOPE) == "+491700000077"
    assert wa._jid_to_chat_id("bob", LID, BOB_SCOPE) == ""
    assert contacts_store.find_contact_by_channel("whatsapp", LID, "alice", ALICE_SCOPE)["name"] == "Dana"
    assert contacts_store.find_contact_by_channel("whatsapp", LID, "bob", BOB_SCOPE) is None
    assert contacts_store.find_contact_by_channel("whatsapp", LID, "admin", ADMIN_SCOPE) is None

    # Her own bridge files the LID's message under the number; Bob's keeps it under the LID.
    _inbound(monkeypatch, "alice", ALICE_SCOPE, LID)
    _inbound(monkeypatch, "bob", BOB_SCOPE, LID)
    assert [m["body"] for m in store.get_chat_messages("alice", "+491700000077", user_scope_id=ALICE_SCOPE)] == ["hi"]
    assert store.get_chat_messages("bob", "+491700000077", user_scope_id=BOB_SCOPE) == []
    assert [m["body"] for m in store.get_chat_messages("bob", LID, user_scope_id=BOB_SCOPE)] == ["hi"]
    # The store's own LID lookup follows the lane too.
    assert len(store.get_chat_messages("alice", LID, user_scope_id=ALICE_SCOPE)) == 1


def _dashboard(monkeypatch, user):
    monkeypatch.setattr(wa, "get_whatsapp_chats", lambda *a, **k: [])
    monkeypatch.setattr(wa, "get_lid_mappings", lambda *a, **k: [])
    monkeypatch.setattr(wa, "get_contact_names", lambda *a, **k: {})
    monkeypatch.setattr(wa, "get_connection_status", lambda *a, **k: False)
    monkeypatch.setattr(wa, "is_bridge_running", lambda: False)
    return asyncio.run(routes.get_whatsapp_dashboard(_req(user)))


def test_the_dashboard_merges_a_chat_by_the_callers_own_binding_only(cfg, monkeypatch):
    for who in ("alice", "bob"):
        store.append_message(who, LID, "from the lid", direction="in", user_scope_id=SCOPES[who], ts=100.0)
    _assign(ALICE, phone="+491700000077")
    alice = {s["chat_id"]: s for s in _dashboard(monkeypatch, ALICE)["sessions"]}
    bob = {s["chat_id"]: s for s in _dashboard(monkeypatch, BOB)["sessions"]}
    assert "+491700000077" in alice and LID not in alice
    assert LID in bob and bob[LID]["needs_assign"] is True and "+491700000077" not in bob


# -- AC 3: an admin's binding is installation-wide, as before ---------------------------------

@pytest.mark.parametrize("admin", [LOCAL_ADMIN, SECOND_ADMIN], ids=["local_admin", "second_admin"])
def test_an_admins_binding_is_shared_as_before(cfg, monkeypatch, admin):
    """MUTATION: `caller_is_admin` replaced by `is_local_admin_lane` (the second admin goes red)."""
    out = _assign(admin)
    assert "every account" in out["message"]
    assert cfg["whatsapp_config"]["lid_to_e164"] == {LID: ADMIN_PHONE}
    assert "lid_to_e164_by_scope" not in cfg["whatsapp_config"]
    assert cfg.events[-1][1]["detail"] == f"lid {LID} as {ADMIN_PHONE}"
    # The positive control for AC 1: the probe sees the owner lane when the binding is shared.
    seen = _inbound(monkeypatch, "admin", ADMIN_SCOPE, LID)
    assert seen["explicit"] == [True] and seen["saved"] == [(ADMIN_SCOPE, "admin", LID)]
    assert contacts_store.whatsapp_lid_map(BOB_SCOPE) == {LID: ADMIN_PHONE}


# -- AC 4: validation -------------------------------------------------------------------------

@pytest.mark.parametrize("user, lid, phone", [
    (ALICE, "1234@lid:5", ADMIN_PHONE),
    (ALICE, "abc@lid", ADMIN_PHONE),
    (ALICE, "12345@s.whatsapp.net", ADMIN_PHONE),
    (ALICE, "1" * 25 + "@lid", ADMIN_PHONE),
    (LOCAL_ADMIN, "1" * 25 + "@lid", ADMIN_PHONE),
    (ALICE, LID, "+1"),
    (ALICE, LID, "+" + "4" * 16),
    (ALICE, LID, "+49 170 1234567 ext 9"),
    (LOCAL_ADMIN, LID, "+49 170 1234567 ext 9"),
    (ALICE, "4917000000001@lid", ADMIN_PHONE),
    (LOCAL_ADMIN, "4917000000001@lid", "0049 170 00000001"),
    ({"role": "user", "user_scope_id": "", "username": "dave"}, LID, ADMIN_PHONE),
], ids=["device-suffix", "letters", "phone-jid", "25-digits", "25-digits-admin", "too-short",
        "16-digits", "extension", "extension-admin", "fake-lid", "fake-lid-admin", "no-scope"])
def test_a_binding_that_is_not_a_lid_and_a_number_is_refused(cfg, user, lid, phone):
    """MUTATION: drop the LID pattern, the number check, the fake-LID check or the scope check."""
    before = _maps(cfg)
    with pytest.raises(HTTPException) as err:
        _assign(user, lid=lid, phone=phone)
    assert err.value.status_code == 400
    assert _maps(cfg) == before and cfg.events == []


def test_the_stored_number_is_the_canonical_form(cfg):
    _assign(LOCAL_ADMIN, phone="0049 170 00000001")
    assert cfg["whatsapp_config"]["lid_to_e164"] == {LID: "+4917000000001"}


def test_one_account_binds_at_most_a_thousand_lids(cfg):
    """MUTATION: `>` for `>=` in the cap (the 1001st is accepted)."""
    own = {f"{100000000000 + i}@lid": "+491700000077" for i in range(routes.LID_BINDINGS_PER_ACCOUNT)}
    cfg["whatsapp_config"]["lid_to_e164_by_scope"] = {ALICE_SCOPE: dict(own)}
    with pytest.raises(HTTPException) as err:
        _assign(ALICE, lid="777777777777777@lid")
    assert err.value.status_code == 409
    assert cfg["whatsapp_config"]["lid_to_e164_by_scope"][ALICE_SCOPE] == own
    first = next(iter(own))
    assert _assign(ALICE, lid=first, phone="+491700000078")["status"] == "assigned"
    assert cfg["whatsapp_config"]["lid_to_e164_by_scope"][ALICE_SCOPE][first] == "+491700000078"
    assert len(cfg["whatsapp_config"]["lid_to_e164_by_scope"][ALICE_SCOPE]) == routes.LID_BINDINGS_PER_ACCOUNT


# -- AC 5: a GET writes no binding ------------------------------------------------------------

@pytest.mark.parametrize("user", [ALICE, LOCAL_ADMIN], ids=["non_admin", "admin"])
def test_opening_the_dashboard_binds_nothing(cfg, monkeypatch, user):
    """P8: one allowed contact without messages and one LID chat with messages. MUTATION: the
    inference block restored."""
    who, scope = user["username"], user["user_scope_id"]
    cfg["whatsapp_config"]["whitelist"] = []
    contacts_store.create_contact("Owner", who, user_scope_id=scope, whatsapp_phone=ADMIN_PHONE,
                                  allow_as_assistant_user=True)
    store.append_message(who, LID, "guess me", direction="in", user_scope_id=scope, ts=100.0)
    before = _maps(cfg)
    _dashboard(monkeypatch, user)
    assert _maps(cfg) == before


# -- AC 6: the send path matches the exact number ---------------------------------------------

def _run_sender(monkeypatch, tmp_path, items):
    """Drive the real sender loop over `items` with a fake admin process; returns the commands."""
    import queue as _queue
    written = io.StringIO()
    monkeypatch.setattr(wa, "_processes", {"admin": SimpleNamespace(stdin=written, poll=lambda: None)})
    monkeypatch.setattr(wa, "_scope_by_user", {"admin": ADMIN_SCOPE})
    q = _queue.Queue()
    for it in items:
        q.put(it)
    q.put(None)
    monkeypatch.setattr(wa, "_outgoing_queue", q)
    wa._sender_loop()
    return [json.loads(line) for line in written.getvalue().splitlines()]


UNRELATED = ["491511112220", "4930123451", "33612345679"]


def _suffix_bait(cfg):
    """P2's map, as a binding made before the update would still sit in the shared map."""
    cfg["whatsapp_config"]["lid_to_e164"] = {f"7777777777777{i:02d}@lid": f"+{i}" for i in range(10)}


def test_text_sends_keep_their_number_whatever_a_map_entry_ends_with(cfg, monkeypatch, tmp_path):
    """MUTATION: the suffix matcher restored in the text branch."""
    _suffix_bait(cfg)
    cmds = _run_sender(monkeypatch, tmp_path, [("admin", f"{n}@s.whatsapp.net", "hi") for n in UNRELATED])
    assert [c["to"] for c in cmds] == [f"{n}@s.whatsapp.net" for n in UNRELATED]


def test_voice_sends_keep_their_number_whatever_a_map_entry_ends_with(cfg, monkeypatch, tmp_path):
    """MUTATION: the suffix matcher restored in the voice branch."""
    _suffix_bait(cfg)
    voice = tmp_path / "v.ogg"
    voice.write_bytes(b"OggS")
    cmds = _run_sender(monkeypatch, tmp_path, [("admin", f"{n}@s.whatsapp.net", "", str(voice)) for n in UNRELATED])
    assert [(c["cmd"], c["to"]) for c in cmds] == [("send_voice", f"{n}@s.whatsapp.net") for n in UNRELATED]


@pytest.mark.parametrize("length, commands", [(0, ["send_document"]), (1024, ["send_document"]),
                                              (1025, ["send", "send_document"]), (4500, ["send", "send", "send_document"])])
def test_the_text_of_a_document_is_sent_whole(cfg, monkeypatch, tmp_path, length, commands):
    """Under the file while WhatsApp shows it there, before it otherwise; the answer is the
    document's. MUTATION: the caption cut at the limit - red."""
    path = tmp_path / "offer.pdf"
    path.write_bytes(b"%PDF")
    text = ("word " * 1000)[:length]
    cmds = _run_sender(monkeypatch, tmp_path, [("admin", f"{UNRELATED[0]}@s.whatsapp.net", text, None, "r1", str(path))])
    assert [c["cmd"] for c in cmds] == commands
    sent = " ".join([c["text"] for c in cmds[:-1]] + [cmds[-1]["caption"]])
    assert sent.split() == text.split()
    assert [c.get("req_id") for c in cmds] == [None] * (len(cmds) - 1) + ["r1"]


def test_the_long_text_of_a_document_goes_where_a_text_goes(cfg, monkeypatch, tmp_path):
    """MUTATION: the text to the number although its LID is known - red."""
    cfg["whatsapp_config"]["lid_to_e164"] = {"111111111111111@lid": f"+{UNRELATED[0]}"}
    path = tmp_path / "offer.pdf"
    path.write_bytes(b"%PDF")
    jid = f"{UNRELATED[0]}@s.whatsapp.net"
    text, document = "word " * 300, ("admin", jid, "word " * 300, None, "r1", str(path))
    cmds = _run_sender(monkeypatch, tmp_path, [("admin", jid, text), document])
    assert [(c["cmd"], c["to"]) for c in cmds] == [
        ("send", "111111111111111@lid"), ("send", "111111111111111@lid"), ("send_document", jid)]


@pytest.mark.parametrize("kind", ["text", "voice"])
def test_a_lid_is_used_for_exactly_its_number(cfg, monkeypatch, tmp_path, kind):
    cfg["whatsapp_config"]["lid_to_e164"] = {
        "111111111111111@lid": "+4917000000001",      # the exact number
        "222222222222222@lid": "+491700000000",       # one digit shorter
        "333333333333333@lid": "+7000000002",         # a suffix of the next recipient
        "4917000000003@lid": "+4917000000003",        # a fake LID: the number itself
    }
    voice = tmp_path / "v.ogg"
    voice.write_bytes(b"OggS")
    extra = ("", str(voice)) if kind == "voice" else ("hi",)
    recipients = ["4917000000001", "4917000000000", "4917000000002", "4917000000003"]
    items = [("admin", f"{n}@s.whatsapp.net", *extra) for n in recipients]
    if kind == "text":
        items = [("admin", f"{n}@s.whatsapp.net", "hi") for n in recipients]
    cmds = _run_sender(monkeypatch, tmp_path, items)
    assert [c["to"] for c in cmds] == ["111111111111111@lid", "4917000000000@s.whatsapp.net",
                                      "4917000000002@s.whatsapp.net", "4917000000003@s.whatsapp.net"]


# -- AC 8: whitelist/remove -------------------------------------------------------------------

def _remove(user, phone):
    return asyncio.run(routes.remove_whitelist_entry(_req(user), routes.WhitelistAddRequest(phone_number=phone)))


ALICE_ENTRY = {"phone_number": ADMIN_PHONE, "user_scope_id": ALICE_SCOPE, "vaf_username": "alice"}
ADMIN_ENTRY = {"phone_number": ADMIN_PHONE, "user_scope_id": ADMIN_SCOPE, "vaf_username": "admin"}
BOB_ENTRY = {"phone_number": "+491700000088", "user_scope_id": BOB_SCOPE, "vaf_username": "bob"}


def test_a_non_admin_removes_only_their_own_entry_for_a_shared_number(cfg):
    """P4. MUTATION: the old first-match check restored (the admin's entry goes too)."""
    cfg["whatsapp_config"]["whitelist"] = [ALICE_ENTRY, ADMIN_ENTRY, BOB_ENTRY]
    assert _remove(ALICE, ADMIN_PHONE)["whitelist_count"] == 0
    assert cfg["whatsapp_config"]["whitelist"] == [ADMIN_ENTRY, BOB_ENTRY]


def test_a_non_admin_cannot_ask_whether_a_number_is_registered(cfg):
    """The same answer for another account's number and for one nobody registered, and nothing is
    written or recorded. MUTATION: a 403 for a number only others carry, or the count of the whole
    list instead of the caller's own - red."""
    cfg["whatsapp_config"]["whitelist"] = [ADMIN_ENTRY, BOB_ENTRY]
    assert _remove(ALICE, BOB_ENTRY["phone_number"]) == _remove(ALICE, "+491700000077")
    cfg["whatsapp_config"]["whitelist"] = [ADMIN_ENTRY]
    others = _remove(ALICE, BOB_ENTRY["phone_number"])
    cfg["whatsapp_config"]["whitelist"] = [ADMIN_ENTRY, BOB_ENTRY]
    assert _remove(ALICE, BOB_ENTRY["phone_number"]) == others
    assert cfg["whatsapp_config"]["whitelist"] == [ADMIN_ENTRY, BOB_ENTRY] and cfg.events == []


def test_an_admin_removes_every_entry_with_the_number(cfg):
    cfg["whatsapp_config"]["whitelist"] = [ALICE_ENTRY, ADMIN_ENTRY, BOB_ENTRY]
    assert _remove(LOCAL_ADMIN, ADMIN_PHONE)["whitelist_count"] == 1
    assert cfg["whatsapp_config"]["whitelist"] == [BOB_ENTRY]


def test_a_non_admin_without_a_scope_changes_no_entry(cfg):
    """`get_current_vaf_user` reads a scope-less account as the local admin; a write must not."""
    cfg["whatsapp_config"]["whitelist"] = [ADMIN_ENTRY]
    nobody = {"role": "user", "user_scope_id": "", "username": "dave"}
    for call in (lambda: _remove(nobody, ADMIN_PHONE),
                 lambda: asyncio.run(routes.add_whitelist_entry(
                     _req(nobody), routes.WhitelistAddRequest(phone_number="+491700000099")))):
        with pytest.raises(HTTPException) as err:
            call()
        assert err.value.status_code == 400
    assert cfg["whatsapp_config"]["whitelist"] == [ADMIN_ENTRY]


# -- fuzz -------------------------------------------------------------------------------------

FUZZ_DRAWS = int(os.environ.get("VAF_F422_FUZZ_DRAWS", "300"))


def _digits(rng, lo, hi):
    return "".join(rng.choice("0123456789") for _ in range(rng.randint(lo, hi)))


def _fuzz_value(rng, numbers):
    pick = rng.random()
    n = rng.choice(numbers)
    if pick < 0.35:
        return "+" + n
    if pick < 0.45:
        return "00" + n
    if pick < 0.55:
        return "0" + n[2:]
    if pick < 0.65:
        return n
    if pick < 0.75:
        return "+" + _digits(rng, 1, 4)
    if pick < 0.8:
        return "+" + n[rng.randint(1, max(1, len(n) - 1)):]
    if pick < 0.85:
        return int(n) if n else 0
    return rng.choice([None, ["+" + n], {"n": n}, True, "", " + " + n, "+" + _digits(rng, 16, 20)])


def _fuzz_key(rng, numbers):
    pick = rng.random()
    if pick < 0.75:
        return _digits(rng, 1, 24) + "@lid"
    if pick < 0.85:
        return rng.choice(numbers) + "@lid"                      # a fake LID
    return rng.choice(["abc@lid", "12a@lid", "@lid", "123@s.whatsapp.net", "", "123", "١٢٣@lid"])


def _reference_choice(merged, recipient):
    """The oracle, written from the rule: the last genuine LID in map order (the newest) whose
    value is a number with exactly the recipient's canonical digits, else the recipient itself."""
    from vaf.core.contacts_store import phone_digits_canonical
    if recipient.endswith("@lid"):
        return recipient
    want = phone_digits_canonical(recipient)
    if not want:
        return recipient
    for key, value in reversed(list(merged.items())):
        k = str(key).strip()
        user, _, server = k.partition("@")
        if server != "lid" or not user or not all(c in "0123456789" for c in user):
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            continue
        if phone_digits_canonical(str(value)) == want and user != want:
            return k
    return recipient


def test_fuzz_the_send_path_picks_only_an_exact_genuine_lid(cfg, monkeypatch):
    """Seeded: random maps (0 to 200 entries, junk keys, fake LIDs, every notation and some
    non-strings as values) and random recipients, against the reference above."""
    rng = random.Random(4220)
    monkeypatch.setattr(wa, "_scope_by_user", {"admin": ADMIN_SCOPE})
    mismatches = []
    for draw in range(FUZZ_DRAWS):
        numbers = [_digits(rng, 7, 15) for _ in range(rng.randint(1, 6))]
        shared = {_fuzz_key(rng, numbers): _fuzz_value(rng, numbers) for _ in range(rng.randint(0, 200))}
        own = {_fuzz_key(rng, numbers): _fuzz_value(rng, numbers) for _ in range(rng.randint(0, 20))}
        cfg["whatsapp_config"]["lid_to_e164"] = shared
        cfg["whatsapp_config"]["lid_to_e164_by_scope"] = {ADMIN_SCOPE: own, BOB_SCOPE: {"5@lid": "+" + numbers[0]}}
        n = rng.choice(numbers + [_digits(rng, 7, 15)])
        recipient = rng.choice([f"{n}@s.whatsapp.net", f"{n}:3@s.whatsapp.net", f"{n}@lid", f"{n}@g.us"])
        got = wa._preferred_lid_jid("admin", recipient, "text")
        want = _reference_choice({**{k: v for k, v in shared.items() if k not in own}, **own}, recipient)
        if got != want:
            mismatches.append((draw, recipient, got, want))
    assert mismatches == []


def test_fuzz_one_accounts_bindings_never_reach_another_lane(cfg):
    """Seeded: random per-scope maps over 1 to 5 scopes plus a shared map."""
    rng = random.Random(4221)
    for _ in range(FUZZ_DRAWS):
        scopes = [f"ab12cd34-0000-4000-8000-{i:012d}" for i in range(rng.randint(1, 5))]
        shared = {f"{_digits(rng, 3, 15)}@lid": f"+{_digits(rng, 7, 15)}" for _ in range(rng.randint(0, 30))}
        by_scope = {s: {f"{_digits(rng, 3, 15)}@lid": f"+{_digits(rng, 7, 15)}" for _ in range(rng.randint(0, 30))}
                    for s in scopes}
        cfg["whatsapp_config"]["lid_to_e164"] = shared
        cfg["whatsapp_config"]["lid_to_e164_by_scope"] = by_scope
        assert contacts_store.whatsapp_lid_map(None) == shared
        assert contacts_store.whatsapp_lid_map("") == shared
        for s in scopes + ["ab12cd34-0000-4000-8000-ffffffffffff"]:
            got = contacts_store.whatsapp_lid_map(s)
            assert got == {**shared, **by_scope.get(s, {})}
            own = by_scope.get(s, {})
            for other in scopes:
                if other == s:
                    continue
                for key, value in by_scope[other].items():
                    if key not in shared and key not in own:
                        assert key not in got, (s, other, key)
                    if value not in shared.values() and value not in own.values():
                        assert value not in got.values(), (s, other, value)


def test_odd_shapes_count_as_empty(cfg):
    for wc in ({"lid_to_e164": ["x"], "lid_to_e164_by_scope": {ALICE_SCOPE: ["y"]}},
               {"lid_to_e164": None, "lid_to_e164_by_scope": "z"},
               "not a dict"):
        cfg["whatsapp_config"] = wc
        assert contacts_store.whatsapp_lid_map(ALICE_SCOPE) == {}
        assert contacts_store.whatsapp_lid_map(None) == {}


def test_the_send_path_stays_fast_on_a_large_shared_map(cfg, monkeypatch):
    """Linear in the map; measured outside the suite at 10k and 100k entries."""
    monkeypatch.setattr(wa, "_scope_by_user", {"admin": ADMIN_SCOPE})
    cfg["whatsapp_config"]["lid_to_e164"] = {f"{100000000000 + i}@lid": f"+491700{i:07d}" for i in range(10000)}
    start = time.perf_counter()
    assert wa._preferred_lid_jid("admin", "4917000009999@s.whatsapp.net", "text") == "100000009999@lid"
    assert time.perf_counter() - start < 1.0


# -- the other readers of the lane ------------------------------------------------------------

def test_the_inbox_counts_an_own_binding_in_its_own_lane_only(cfg):
    """MUTATION: `inbox._messenger_rows` reads `whatsapp_lid_map(None)`."""
    from vaf.core import inbox
    for who in ("alice", "bob"):
        store.append_message(who, LID, "hi", direction="in", user_scope_id=SCOPES[who], ts=100.0)
    _assign(ALICE, phone="+491700000077")

    def mode(who):
        rows = inbox.list_conversations(who, SCOPES[who], channels=["whatsapp"], include_done=True)["rows"]
        return next(r["mode"] for r in rows if r["id"] == LID)

    assert mode("alice") != "needs_assign"
    assert mode("bob") == "needs_assign"


def test_contact_history_reads_the_callers_own_bindings_once(cfg):
    """MUTATION: drop the lane read from `contact_timeline` or `contact_activity_stats` (the
    LID-addressed message disappears for Alice), or the timeline's per-row dedupe (her
    number's message is listed twice: the LID key reads the number's rows too)."""
    dana = {who: contacts_store.create_contact("Dana", who, user_scope_id=SCOPES[who],
                                               whatsapp_phone="+491700000077") for who in ("alice", "bob")}
    for who in ("alice", "bob"):
        store.append_message(who, "+491700000077", "by number", direction="in", user_scope_id=SCOPES[who],
                             ts=100.0, message_id=f"n-{who}")
        store.append_message(who, LID, "to the lid", direction="out", user_scope_id=SCOPES[who], ts=200.0,
                             message_id=f"l-{who}")
    _assign(ALICE, phone="+491700000077")

    def bodies(who):
        items = contacts_store.contact_timeline(dana[who], who, SCOPES[who], kinds={"message"})["items"]
        return sorted(i["body"] for i in items)

    assert bodies("alice") == ["by number", "to the lid"]
    assert bodies("bob") == ["by number"]
    assert contacts_store.contact_activity_stats(dana["alice"], "alice", ALICE_SCOPE)["messages"] == 2
    assert contacts_store.contact_activity_stats(dana["bob"], "bob", BOB_SCOPE)["messages"] == 1


# -- what WhatsApp tells one account's bridge ---------------------------------------------------

CONTACT, CONTACT_LID, OTHER_LID = "+491700000055", "555000111222333@lid", "777000111222333@lid"


def _learned_by(username, scope, lid, number, mid="L1"):
    """`username`'s bridge gets a message from `lid`, and its Node knows the number."""
    wa._dispatch_bridge_event(username, scope, "message", {
        "from": lid, "senderJid": lid, "fromE164": number, "body": f"from {lid}", "chatType": "dm",
        "messageId": mid, "selfChat": False})
    for rec in list(wa._wa_pending.values()):
        if rec.get("timer") is not None:
            rec["timer"].cancel()


@pytest.fixture
def two_accounts(cfg, monkeypatch):
    """The admin's agent and Bob's: CONTACT is an allowed contact of both, and the admin's bridge
    knows CONTACT's real LID."""
    from vaf.core import contacts_store as cs
    monkeypatch.setattr(wa, "save_whatsapp_chat_jid", lambda *a: None)
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], [CONTACT]))
    cs.create_contact("Carol", "admin", user_scope_id=ADMIN_SCOPE, whatsapp_phone=CONTACT, assistant_access="allowed")
    cs.create_contact("Carol", "bob", user_scope_id=BOB_SCOPE, whatsapp_phone=CONTACT, assistant_access="allowed")
    _learned_by("admin", ADMIN_SCOPE, CONTACT_LID, CONTACT)
    return cfg


def test_a_pair_one_accounts_bridge_learned_acts_on_that_account_only(two_accounts, monkeypatch):
    """Bob's phone says OTHER_LID is CONTACT. Bob's agent goes by it; the admin's send target,
    the admin's chat with CONTACT and the admission of OTHER_LID there do not change.
    MUTATION: a non-admin's pair goes into the shared map - red on all three."""
    from vaf.core import channel_message_store as store, contacts_store as cs
    _learned_by("bob", BOB_SCOPE, OTHER_LID, CONTACT)
    shared = two_accounts["whatsapp_config"]["lid_to_e164"]
    assert shared == {CONTACT_LID: CONTACT}
    admin, bob = cs.whatsapp_lid_map(ADMIN_SCOPE), cs.whatsapp_lid_map(BOB_SCOPE)
    assert cs.whatsapp_send_jid(CONTACT, lid_map=admin) == CONTACT_LID
    assert cs.whatsapp_send_jid(CONTACT, lid_map=bob) == OTHER_LID
    store.append_message("admin", OTHER_LID, "not Carol", direction="in", message_id="X", user_scope_id=ADMIN_SCOPE)
    assert [r["body"] for r in store.get_chat_messages("admin", CONTACT, user_scope_id=ADMIN_SCOPE)] == [f"from {CONTACT_LID}"]
    # The admin's Node knows no number for it, so it is a stranger there and Carol at Bob's.
    assert _inbound(monkeypatch, "admin", ADMIN_SCOPE, OTHER_LID)["explicit"] == []
    assert cs.find_contact_by_channel("whatsapp", OTHER_LID, "admin", ADMIN_SCOPE) is None
    assert cs.find_contact_by_channel("whatsapp", OTHER_LID, "bob", BOB_SCOPE)["name"] == "Carol"
    # The tool dials what the sending account's own map says.
    from vaf.core import whatsapp_send
    from vaf.tools.send_whatsapp import SendWhatsAppTool
    dialled = []
    monkeypatch.setattr(whatsapp_send, "send_with_confirmation",
                        lambda user, jid, *a, **k: dialled.append((user, jid)) or "Message sent.")
    for user, scope in (("admin", ADMIN_SCOPE), ("bob", BOB_SCOPE)):
        SendWhatsAppTool().run(message="hi", to_phone=CONTACT, username=user, user_scope_id=scope)
    assert dialled == [("admin", CONTACT_LID), ("bob", OTHER_LID)]


def test_the_oldest_learned_pair_goes_at_the_limit_and_an_assignment_never(cfg, monkeypatch):
    """MUTATION: no limit; or drop the newest - red."""
    monkeypatch.setattr(contacts_store, "LEARNED_LIDS_PER_ACCOUNT", 3)
    _assign(ALICE, phone=CONTACT)
    lids = [f"55500011122200{i}@lid" for i in range(5)]
    for i, lid in enumerate(lids):
        assert contacts_store.learn_whatsapp_lid(lid, f"+49170000010{i}", ALICE_SCOPE)
    wc = cfg["whatsapp_config"]
    assert list(wc["lid_learned_by_scope"][ALICE_SCOPE]) == lids[2:]
    assert wc["lid_to_e164_by_scope"] == {ALICE_SCOPE: {LID: CONTACT}} and "lid_to_e164" not in wc
    # The assignment outranks what the bridge learns about the same LID.
    learned = [contacts_store.learn_whatsapp_lid(LID, "+491700000066", ALICE_SCOPE) for _ in range(2)]
    assert learned == [True, False], "the second message writes nothing, though the assignment says otherwise"
    assert contacts_store.whatsapp_lid_map(ALICE_SCOPE)[LID] == CONTACT


def test_what_an_admin_hears_now_wins_over_what_it_learned_before(cfg, monkeypatch):
    """Bob's own map holds pairs from before he was an admin, or from while his role could not be
    read. What WhatsApp tells him now goes to the shared map, and his sends use it. MUTATION:
    leave his own map alone; take out the LID and bind nothing; stop at a pair the shared map or
    his own already says - red."""
    cs, role = contacts_store, {"admin": False}
    monkeypatch.setattr("vaf.core.config.is_admin_account", lambda scope: scope == ADMIN_SCOPE or role["admin"])
    third, other = "888000111222333@lid", "+491700000077"
    for lid, number in ((OTHER_LID, ADMIN_PHONE), (third, CONTACT), (LID, other)):
        assert cs.learn_whatsapp_lid(lid, number, BOB_SCOPE)
    own = lambda: cfg["whatsapp_config"]["lid_learned_by_scope"][BOB_SCOPE]
    role["admin"] = True
    # OTHER_LID is somebody else now, and the number's newest LID is no longer `third`.
    assert cs.learn_whatsapp_lid(OTHER_LID, CONTACT, BOB_SCOPE)
    assert list(own().items()) == [(third, CONTACT), (LID, other), (OTHER_LID, CONTACT)]
    assert cfg["whatsapp_config"]["lid_to_e164"] == {OTHER_LID: CONTACT}
    assert cs.whatsapp_lid_map(BOB_SCOPE)[OTHER_LID] == CONTACT and cs.whatsapp_send_jid(CONTACT, BOB_SCOPE) == OTHER_LID
    assert cs.learn_whatsapp_lid(OTHER_LID, CONTACT, BOB_SCOPE) is False
    # The shared map already says it (another admin's WhatsApp), his own map still says otherwise.
    cfg["whatsapp_config"]["lid_learned_by_scope"][BOB_SCOPE] = {third: CONTACT, LID: other}
    assert cs.learn_whatsapp_lid(OTHER_LID, CONTACT, BOB_SCOPE) is True
    assert own() == {third: CONTACT, LID: other, OTHER_LID: CONTACT}
    assert cs.whatsapp_send_jid(CONTACT, BOB_SCOPE) == OTHER_LID
    # The same pair again: his own map knows it, the shared one does not yet.
    assert cs.learn_whatsapp_lid(LID, other, BOB_SCOPE) is True
    assert own() == {third: CONTACT, OTHER_LID: CONTACT} and cs.whatsapp_lid_map(ALICE_SCOPE)[LID] == other
    # His own assignment stays first.
    cfg["whatsapp_config"]["lid_to_e164_by_scope"] = {BOB_SCOPE: {third: CONTACT}}
    assert cs.learn_whatsapp_lid(OTHER_LID, CONTACT, BOB_SCOPE) is False
    assert cs.whatsapp_send_jid(CONTACT, BOB_SCOPE) == third


@pytest.fixture
def bob_turns_admin(cfg, monkeypatch):
    """A function that makes Bob an admin (or, with False, an ordinary account again)."""
    role = {"admin": False}
    monkeypatch.setattr("vaf.core.config.is_admin_account", lambda scope: scope == ADMIN_SCOPE or role["admin"])
    monkeypatch.setattr(routes, "caller_is_admin", lambda request: request.state.user["user_scope_id"] == ADMIN_SCOPE
                        or (request.state.user["user_scope_id"] == BOB_SCOPE and role["admin"]))
    return lambda now=True: role.update(admin=now)


@pytest.mark.parametrize("before", [1, 2], ids=["two_lids", "three_lids"])
def test_the_earlier_lids_stay_in_the_chat_when_an_account_becomes_an_admin(cfg, monkeypatch, bob_turns_admin, before):
    """Messages stand under the LID they came from. The chat keeps every one of them, a send goes
    to the newest, and the pairs of the ordinary account act on nobody else. MUTATIONS: `and v !=
    number` back in `kept`; no pair bound behind them; the older ones moved to the shared map; the
    order not compared; each red."""
    saves = []
    real = Config.save
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, c: (saves.append(1), real(c))[1]))
    old = [f"11100011122233{i}@lid" for i in range(before)]
    new = "999000111222333@lid"
    for lid in old:
        contacts_store.learn_whatsapp_lid(lid, CONTACT, BOB_SCOPE)
        store.append_message("bob", lid, f"from {lid}", direction="in", message_id=lid, user_scope_id=BOB_SCOPE)
    bob_turns_admin()

    def holds(newest):
        assert set(contacts_store.whatsapp_chat_keys(CONTACT, BOB_SCOPE)) == {CONTACT, *old, new}
        assert contacts_store.whatsapp_send_jid(CONTACT, BOB_SCOPE) == newest
        assert contacts_store.whatsapp_send_jid(CONTACT, ALICE_SCOPE) == newest
        assert {r["body"] for r in store.get_chat_messages("bob", CONTACT, user_scope_id=BOB_SCOPE)} == {
            f"from {lid}" for lid in old}
        saves.clear()
        assert contacts_store.learn_whatsapp_lid(newest, CONTACT, BOB_SCOPE) is False and saves == []

    assert contacts_store.learn_whatsapp_lid(new, CONTACT, BOB_SCOPE) is True and saves.pop() == 1
    assert cfg["whatsapp_config"]["lid_to_e164"] == {new: CONTACT}
    holds(new)
    # WhatsApp names an older one again, then the new one: each is the newest at once.
    for lid in (old[0], new, old[0]):
        assert contacts_store.learn_whatsapp_lid(lid, CONTACT, BOB_SCOPE) is True
        holds(lid)
    assert set(cfg["whatsapp_config"]["lid_to_e164"]) == {old[0], new}, "only what an admin heard"


def test_an_admins_assignment_acts_on_its_own_lane_too(cfg, bob_turns_admin):
    """What Bob's phone said and what he assigned before he became an admin outranks the shared
    map on his lane: an assignment he makes now went to every account but his own. MUTATION: write
    the shared map only; go through what he heard but not through what he assigned - red."""
    first, second, other = "111000111222330@lid", "111000111222331@lid", "+491700000077"
    contacts_store.learn_whatsapp_lid(first, CONTACT, BOB_SCOPE)
    contacts_store.learn_whatsapp_lid(LID, CONTACT, BOB_SCOPE)
    _assign(BOB, lid=second, phone=CONTACT)
    bob_turns_admin()
    _assign(BOB, lid=LID, phone=other)
    assert contacts_store.whatsapp_lid_map(BOB_SCOPE)[LID] == contacts_store.whatsapp_lid_map(ALICE_SCOPE)[LID] == other
    _assign(BOB, lid=OTHER_LID, phone=CONTACT)
    assert contacts_store.whatsapp_send_jid(CONTACT, BOB_SCOPE) == OTHER_LID
    assert set(contacts_store.whatsapp_chat_keys(CONTACT, BOB_SCOPE)) == {CONTACT, first, second, OTHER_LID}
    assert contacts_store.whatsapp_chat_keys(CONTACT, ALICE_SCOPE) == [CONTACT, OTHER_LID]


def test_a_pair_assigned_before_becoming_an_admin_is_heard_as_an_admin(cfg, bob_turns_admin):
    """His own assignment already says it, so on his lane nothing is new; the other accounts have
    not got it. MUTATION: stop at a pair that is the newest on the own lane - red."""
    _assign(BOB, lid=CONTACT_LID, phone=CONTACT)
    bob_turns_admin()
    assert contacts_store.learn_whatsapp_lid(CONTACT_LID, CONTACT, BOB_SCOPE) is True
    assert cfg["whatsapp_config"]["lid_to_e164"] == {CONTACT_LID: CONTACT}
    assert contacts_store.whatsapp_send_jid(CONTACT, ALICE_SCOPE) == CONTACT_LID
    assert contacts_store.learn_whatsapp_lid(CONTACT_LID, CONTACT, BOB_SCOPE) is False


def test_an_assignment_that_changes_only_the_admins_own_lane_is_recorded(cfg, bob_turns_admin):
    """The shared map says the pair already, his own from before says another number: whose messages
    he reads there changes, so it is in the security log. The same again records nothing.
    MUTATION: compare the shared map only - red."""
    _assign(BOB, lid=OTHER_LID, phone=CONTACT)
    _assign(LOCAL_ADMIN, lid=OTHER_LID, phone=ADMIN_PHONE)
    bob_turns_admin()
    cfg.events.clear()
    for _ in range(2):
        _assign(BOB, lid=OTHER_LID, phone=ADMIN_PHONE)
        assert contacts_store.whatsapp_lid_map(BOB_SCOPE)[OTHER_LID] == ADMIN_PHONE
    assert cfg.events == [("channel_paired", {
        "channel": "whatsapp", "username": "bob", "path": OTHER_LID,
        "detail": f"lid {OTHER_LID} as {ADMIN_PHONE} (was {CONTACT})"})]


def _lid_sequences(cfg, bob_turns_admin, draws, seed=9070):
    """Random sequences of what Bob hears, what he assigns and what his role is. The oracle is two
    ordered maps, his assignments before everything else he was told. No LID of a number is lost
    to him, the send picks the newest, and Alice sees only what he said as an admin."""
    rng = random.Random(seed)
    lids = [f"55500011122200{i}@lid" for i in range(6)]
    numbers = [f"+49170000010{i}" for i in range(3)]
    for draw in range(draws):
        cfg["whatsapp_config"] = {}
        admin, heard, assigned, shared = False, {}, {}, {}
        bob_turns_admin(False)
        for step in range(rng.randint(3, 25)):
            lid, number, what = rng.choice(lids), rng.choice(numbers), rng.random()
            if what < 0.2:
                admin = not admin
                bob_turns_admin(admin)
                continue
            if what < 0.75:
                contacts_store.learn_whatsapp_lid(lid, number, BOB_SCOPE)
                told = [heard]
            else:
                _assign(BOB, lid=lid, phone=number)
                told = [heard, assigned] if admin else [assigned]
                if admin:
                    assigned.pop(lid, None)
                    if number not in assigned.values():
                        told = [heard]
            for pairs in told + ([shared] if admin else []):
                pairs.pop(lid, None)
                pairs[lid] = number
            where = (seed, draw, step)
            merged = {**heard, **assigned}
            assert contacts_store.whatsapp_lid_map(BOB_SCOPE) == merged, where
            assert contacts_store.whatsapp_lid_map(ALICE_SCOPE) == shared, where
            for n in numbers:
                newest = [k for k, v in assigned.items() if v == n] or [
                    k for k, v in heard.items() if v == n and k not in assigned]
                want = newest[-1] if newest else f"{n[1:]}@s.whatsapp.net"
                assert contacts_store.whatsapp_send_jid(n, BOB_SCOPE) == want, where
            if admin or what < 0.75:
                assert contacts_store.learn_whatsapp_lid(lid, number, BOB_SCOPE) is False, where


def test_fuzz_no_lid_is_lost_and_the_newest_one_receives(cfg, bob_turns_admin):
    _lid_sequences(cfg, bob_turns_admin, 200)


def test_a_pair_that_is_known_writes_nothing(cfg, monkeypatch):
    """One message from a LID after the other: the config is written once, and a pair that is known
    does not take the lock every other writer needs. MUTATION: no check for the newest before the
    write; or only behind the lock - red."""
    saves = []
    real = Config.save
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, c: (saves.append(1), real(c))[1]))
    for scope in (ADMIN_SCOPE, ALICE_SCOPE):
        saves.clear()
        learn = lambda lid: contacts_store.learn_whatsapp_lid(lid, CONTACT if scope == ALICE_SCOPE else ADMIN_PHONE, scope)
        assert [learn(CONTACT_LID), learn(CONTACT_LID), learn(OTHER_LID), learn(CONTACT_LID)] == [True, False, True, True]
        assert len(saves) == 3
        locks = []
        real_lock = Config._locked
        with monkeypatch.context() as m:
            m.setattr(Config, "_locked", classmethod(lambda cls: (locks.append(1), real_lock())[1]))
            assert learn(CONTACT_LID) is False and locks == []
    # Nor does a pair the shared map already says, for an account that is not an admin.
    assert contacts_store.learn_whatsapp_lid(OTHER_LID, ADMIN_PHONE, BOB_SCOPE) is True
    assert contacts_store.learn_whatsapp_lid(CONTACT_LID, ADMIN_PHONE, ALICE_SCOPE) is True
    cfg["whatsapp_config"].pop("lid_learned_by_scope")
    assert contacts_store.learn_whatsapp_lid(CONTACT_LID, ADMIN_PHONE, BOB_SCOPE) is False
    assert "lid_learned_by_scope" not in cfg["whatsapp_config"]
    assert contacts_store.learn_whatsapp_lid("491700000055@lid", CONTACT, ALICE_SCOPE) is False
    assert contacts_store.learn_whatsapp_lid(OTHER_LID, "+491700000099", None) is False


def test_the_newest_lid_is_still_the_newest_after_a_restart(monkeypatch, tmp_path):
    """Through the real config file: the order of a map is what a send picks from. MUTATION:
    `sort_keys=True` in Config.save - red."""
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "_filelock", None)
    monkeypatch.setattr("vaf.core.config.is_admin_account", lambda scope: scope == ADMIN_SCOPE)
    for scope, number in ((ADMIN_SCOPE, CONTACT), (BOB_SCOPE, "+491700000056")):
        for lid in ("111000111222333@lid", "222000111222333@lid", "111000111222333@lid"):
            assert contacts_store.learn_whatsapp_lid(lid, number, scope)
        on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["whatsapp_config"]
        stored = on_disk["lid_to_e164"] if scope == ADMIN_SCOPE else on_disk["lid_learned_by_scope"][scope]
        assert list(stored) == ["222000111222333@lid", "111000111222333@lid"]
        assert contacts_store.whatsapp_send_jid(number, scope) == "111000111222333@lid"
