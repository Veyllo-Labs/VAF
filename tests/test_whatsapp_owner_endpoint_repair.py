# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A stored WhatsApp chat of an account is one of that account's own registered numbers.

THE DEFECT, measured with synthetic scopes and numbers: the endpoint store took wrong values,
and `get_whatsapp_chat_jid` returned them as stored:
(a) `whatsapp_by_scope[<a non-admin's scope>]` holding the admin's registered number (also as
    a LID the shared map binds to it), returned for that account;
(b) `whatsapp_by_username["admin"]` holding a non-admin's number, returned to the scoped admin
    read while the admin had no scope key, and to the lane without a scope ALWAYS, scope key
    or not;
(c) any key holding a contact's chat, which the bridge of older versions stored for every
    sender it accepted. It was preferred over the account's own registered number: with
    Inbound open a note was queued to the contact, with Inbound closed the reply rule refused
    it and the own number was never tried.

THE RULE: the reader returns a stored JID only while its number is one the account itself
registered. It drops every other value from the keys it consults (both, on every read),
records it once as `owner_endpoint_reset`, and falls back to the account's own registered
number. A name key another account holds is never read, cleared or written.
"""
import json
import os
import random
from types import SimpleNamespace

import pytest

from vaf.core import messaging_connections as mc
from vaf.core.config import Config
from vaf.core.platform import Platform

from whatsapp_node_double import AnsweringNode, SendingQueue

ADM = "ab12cd34-0000-4000-8000-0000000000aa"      # the local admin, named "admin"
ALI = "ab12cd34-0000-4000-8000-000000000001"      # Alice, an ordinary account
BOB = "ab12cd34-0000-4000-8000-000000000002"      # Bob, an ordinary account
B_ADMIN = "ab12cd34-0000-4000-8000-000000000003"  # an ordinary account that registered as "admin"
ADMIN_PHONE, ALICE_PHONE, BOB_PHONE = "+4917000000010", "+4917000000011", "+4917000000012"
ADMIN_JID, ALICE_JID, BOB_JID = (p[1:] + "@s.whatsapp.net" for p in (ADMIN_PHONE, ALICE_PHONE, BOB_PHONE))
CAROL_PHONE = "+4917000000013"                    # filed under "alice" without a scope
CAROL_JID = CAROL_PHONE[1:] + "@s.whatsapp.net"
STRANGER_JID = "4917000000099@s.whatsapp.net"    # registered by nobody
ADMIN_LID = "100000000000010@lid"
ADMIN_SELF_CHAT = "4917000000555@s.whatsapp.net"   # registered by nobody
UNMAPPED_LID = "100000000000077@lid"
GROUP_JID = "120363000000000001@g.us"


def _deliveries(monkeypatch, wa, accounts):
    """One answering Node per account of {name: scope}, the sender loop run on every put, and
    WhatsApp as everybody's main messenger. Returns ({name: node}, queue)."""
    nodes, sending = {name: AnsweringNode() for name in accounts}, SendingQueue()
    monkeypatch.setattr(wa, "_processes", {name: SimpleNamespace(stdin=node, poll=lambda: None)
                                           for name, node in nodes.items()})
    monkeypatch.setattr(wa, "_scope_by_user", dict(accounts))
    monkeypatch.setattr(wa, "_bridge_thread", SimpleNamespace(is_alive=lambda: True))
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *a, **k: None)
    monkeypatch.setattr(wa, "_outgoing_queue", sending)
    monkeypatch.setattr(mc, "get_messaging_connections",
                        lambda username=None, user_scope_id=None: {"main_messenger": "whatsapp"})
    return nodes, sending


def _entry(phone, scope, name):
    out = {"phone_number": phone, "vaf_username": name}
    if scope is not None:
        out["user_scope_id"] = scope
    return out


ADMIN_ENTRY = _entry(ADMIN_PHONE, ADM, "admin")
ALICE_ENTRY = _entry(ALICE_PHONE, ALI, "alice")
BOB_ENTRY = _entry(BOB_PHONE, BOB, "bob")


@pytest.fixture
def world(monkeypatch, tmp_path):
    state = {"local_admin_scope_id": ADM, "local_admin_username": "admin",
             "whatsapp_config": {"enabled": True, "whitelist": [dict(ADMIN_ENTRY), dict(ALICE_ENTRY)]}}
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "app")
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: state.get(key, default)))
    store = tmp_path / "data" / "messaging_endpoints.json"
    monkeypatch.setattr(mc, "_ENDPOINTS_FILE", store)
    events = []
    import vaf.core.security_events as sec
    monkeypatch.setattr(sec, "log_security_event", lambda kind, **f: events.append((kind, f)))
    monkeypatch.setattr("vaf.core.tool_dispatch._account_directory_resolver", lambda: [
        {"username": name, "user_scope_id": scope, "active": True}
        for name, scope in (("alice", ALI), ("bob", BOB))])

    def whitelist(*entries):
        state["whatsapp_config"]["whitelist"] = [dict(e) for e in entries]

    def stored(by_scope=None, by_name=None):
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps({"by_scope": {}, "by_username": {},
                                     "whatsapp_by_scope": dict(by_scope or {}),
                                     "whatsapp_by_username": dict(by_name or {})}, indent=2), encoding="utf-8")

    def on_disk():
        return json.loads(store.read_text(encoding="utf-8")) if store.exists() else {}

    def resets():
        return [f for kind, f in events if kind == "owner_endpoint_reset"]

    return SimpleNamespace(state=state, whitelist=whitelist, stored=stored, on_disk=on_disk,
                           store=store, resets=resets, events=events)


# -- AC1 kind (a) ---------------------------------------------------------------------------

@pytest.mark.parametrize("admin_entry", [
    ADMIN_ENTRY, _entry(ADMIN_PHONE, None, ""), _entry(ADMIN_PHONE, None, "admin"),
    _entry(ADMIN_PHONE, None, "Dana"),
], ids=["scoped", "scopeless-nameless", "scopeless-admin", "scopeless-local-admin-name"])
def test_kind_a_resets_to_the_own_number(world, admin_entry):
    """MUTATION: return the stored scope value without the foreign check -> red. MUTATION:
    read a scopeless entry under the admin's name as nobody's -> the scopeless rows go red."""
    world.state["local_admin_username"] = "Dana"
    world.whitelist(admin_entry, ALICE_ENTRY)
    world.stored(by_scope={ALI: ADMIN_JID})

    assert mc.get_whatsapp_chat_jid(ALI, "alice") == ALICE_JID
    assert world.on_disk()["whatsapp_by_scope"][ALI] == ALICE_JID
    assert world.resets() == [{"channel": "whatsapp", "username": "alice", "path": ADMIN_JID,
                               "detail": f"registered number of account {admin_entry['vaf_username']}; "
                                         "reset to the registered number"
                               if admin_entry["vaf_username"] else
                               "registered number of another account; reset to the registered number"}]


def test_kind_a_without_own_number_returns_none(world):
    """MUTATION: skip the delete -> the file still holds the admin's JID -> red."""
    world.whitelist(ADMIN_ENTRY)
    world.stored(by_scope={ALI: ADMIN_JID})

    assert mc.get_whatsapp_chat_jid(ALI, "alice") is None
    assert ALI not in world.on_disk()["whatsapp_by_scope"]
    assert "alice" not in world.on_disk()["whatsapp_by_username"]
    [event] = world.resets()
    assert event["path"] == ADMIN_JID and event["detail"].endswith("no registered number")


# -- AC2 kind (a) through a LID -------------------------------------------------------------

@pytest.mark.parametrize("where, stored", [
    ("shared", ADMIN_LID), ("own", ADMIN_LID), ("shared", ADMIN_LID.replace("@lid", ":3@lid")),
], ids=["shared-map", "own-map", "device-suffix"])
def test_kind_a_through_a_lid(world, where, stored):
    """The LID's number comes from the lane's own view: the shared map plus the lane's own
    bindings, and a stored `<lid>:<device>@lid` is the LID without its device.
    MUTATION: read the number with `phone_digits_canonical(jid)` only -> red.
    MUTATION: read the shared map only (`whatsapp_lid_map(None)`) -> the own-map row is kept -> red.
    MUTATION: no second lookup without the device -> the device-suffix row is kept -> red."""
    if where == "shared":
        world.state["whatsapp_config"]["lid_to_e164"] = {ADMIN_LID: ADMIN_PHONE}
    else:
        world.state["whatsapp_config"]["lid_to_e164_by_scope"] = {ALI: {ADMIN_LID: ADMIN_PHONE}}
    world.stored(by_scope={ALI: stored})

    assert mc.get_whatsapp_chat_jid(ALI, "alice") == ALICE_JID
    assert [r["path"] for r in world.resets()] == [stored]
    assert mc.get_whatsapp_chat_jid(ALI, "alice") == ALICE_JID
    assert len(world.resets()) == 1


# -- AC3 kind (b) on both lanes -------------------------------------------------------------

@pytest.mark.parametrize("admin_scope_key", [False, True], ids=["no-admin-scope-key", "admin-scope-key"])
@pytest.mark.parametrize("first", [(ADM, "admin"), (None, None)], ids=["scoped-admin", "scopeless"])
def test_kind_b_on_the_scoped_and_the_scopeless_lane(world, admin_scope_key, first):
    """The scopeless lane is the local admin's under the admin's own scope and name
    (`messenger_lane_identity`), so both lanes read the same two keys.
    MUTATION: decide "own" with `_entry_is_mine` (the admin owns every entry) -> red.
    MUTATION: stop at the first kept value -> the foreign name key is left, and the second
    read reports it again -> red. MUTATION: report the fallback as the outcome although
    another stored chat was kept -> red."""
    world.stored(by_scope={ADM: ADMIN_JID} if admin_scope_key else {}, by_name={"admin": ALICE_JID})

    got = mc.get_whatsapp_chat_jid(*first)
    assert got != ALICE_JID
    if admin_scope_key or first == (ADM, "admin"):
        assert got == ADMIN_JID
    assert world.on_disk()["whatsapp_by_username"].get("admin") != ALICE_JID
    kept = admin_scope_key
    outcome = "kept its other saved chat" if kept else "reset to the registered number"
    assert world.resets() == [{"channel": "whatsapp", "username": "admin", "path": ALICE_JID,
                               "detail": f"registered number of account alice; {outcome}"}]
    for lane in [(ADM, "admin"), (None, None)]:
        assert mc.get_whatsapp_chat_jid(*lane) != ALICE_JID
    assert len(world.resets()) == 1, "reported again"


# -- AC4 the admin's own endpoint -----------------------------------------------------------

def _device_suffix(w):
    w.stored(by_scope={ADM: "4917000000010:7@s.whatsapp.net"})
    return (ADM, "admin"), "4917000000010:7@s.whatsapp.net"


def _formatted_whitelist(w):
    w.whitelist(_entry("0049 170 00000010", ADM, "admin"), _entry("+49 170 00000011", ALI, "alice"))
    w.stored(by_scope={ADM: ADMIN_JID}, by_name={"admin": ADMIN_JID})
    return (None, None), ADMIN_JID


def _own_lid(w):
    w.state["whatsapp_config"]["lid_to_e164"] = {ADMIN_LID: "+" + ADMIN_JID.split("@")[0]}
    w.stored(by_scope={ADM: ADMIN_LID})
    return (ADM, "admin"), ADMIN_LID


def _scopeless_admin_entry(name):
    def shape(w):
        w.state["local_admin_username"] = "Dana"
        # Alice registered the same number too: only the admin's own entry keeps it the admin's.
        w.whitelist(_entry(ADMIN_PHONE, None, name), ALICE_ENTRY, _entry(ADMIN_PHONE, ALI, "alice"))
        w.stored(by_scope={ADM: ADMIN_JID}, by_name={"admin": ADMIN_JID})
        return (ADM, "admin"), ADMIN_JID
    return shape


def _shared_number(w):
    w.whitelist(ADMIN_ENTRY, _entry(ADMIN_PHONE, ALI, "alice"))
    w.stored(by_scope={ADM: ADMIN_JID, ALI: ADMIN_JID})
    return (ADM, "admin"), ADMIN_JID


@pytest.mark.parametrize("shape", [
    _device_suffix, _formatted_whitelist, _own_lid, _scopeless_admin_entry(""),
    _scopeless_admin_entry("admin"), _scopeless_admin_entry("dana"), _shared_number,
], ids=["device", "formatted", "lid", "scopeless-nameless", "scopeless-admin", "scopeless-local-name",
        "shared-number"])
def test_the_admins_own_endpoint_is_never_dropped(world, shape):
    """MUTATION: read a scopeless admin entry as nobody's -> the scopeless rows go red.
    MUTATION: leave out the `- own` subtraction -> the shared-number and scopeless rows go red."""
    lane, expected = shape(world)
    before = world.store.read_bytes()
    assert mc.get_whatsapp_chat_jid(*lane) == expected
    assert world.store.read_bytes() == before
    assert world.resets() == []
    if shape is _shared_number:
        assert mc.get_whatsapp_chat_jid(ALI, "alice") == ADMIN_JID, "her registration of it is hers"
        assert world.store.read_bytes() == before and world.resets() == []


# -- AC5 what the account did not register ---------------------------------------------------

@pytest.mark.parametrize("value, what", [
    (STRANGER_JID, "not a registered number of this account"),
    (UNMAPPED_LID, "not a registered number of this account"),
    (GROUP_JID, "not a registered number of this account"),
    (ADMIN_SELF_CHAT, "contact Casey"),
], ids=["unregistered", "unmapped-lid", "group", "contact"])
def test_unregistered_and_unattributed_values_are_dropped(world, monkeypatch, value, what):
    """MUTATION: return any stored number that is not foreign -> every row goes red."""
    monkeypatch.setattr("vaf.core.contacts_store.find_contact_by_channel",
                        lambda channel, endpoint, *a: {"name": "Casey"}
                        if endpoint == "+" + ADMIN_SELF_CHAT.split("@")[0] else None)
    world.stored(by_scope={ALI: value, ADM: value})
    for lane, own in (((ALI, "alice"), ALICE_JID), ((ADM, "admin"), ADMIN_JID)):
        assert mc.get_whatsapp_chat_jid(*lane) == own
        assert mc.get_whatsapp_chat_jid(*lane) == own
        assert world.on_disk()["whatsapp_by_scope"][lane[0]] == own
    assert world.resets() == [
        {"channel": "whatsapp", "username": name, "path": value,
         "detail": f"{what}; reset to the registered number"} for name in ("alice", "admin")]


@pytest.mark.parametrize("name", ["alice", None, "admin"], ids=["named", "nameless", "admins-name"])
def test_a_number_filed_under_the_name_only_is_that_accounts(world, name):
    """An entry without a scope belongs to its name (`entry_belongs_to`), the reading the
    bridge answers it by: Alice's lane keeps that chat whatever name the caller passed, or each
    message of hers would be reset by the next read; to the admin it is not an own number.
    MUTATION: count only the entries of the lane's scope -> every row goes red. MUTATION: no
    lookup of the lane's name -> the nameless and the admin's-name rows go red."""
    world.whitelist(ADMIN_ENTRY, ALICE_ENTRY, _entry(CAROL_PHONE, None, "alice"))
    world.stored(by_scope={ALI: CAROL_JID, ADM: CAROL_JID})
    assert mc.get_whatsapp_chat_jid(ALI, name) == CAROL_JID
    assert world.resets() == []
    assert mc.get_whatsapp_chat_jid(ADM, "admin") == ADMIN_JID
    assert [r["path"] for r in world.resets()] == [CAROL_JID]


@pytest.mark.parametrize("server", ["@lid", "@hosted.lid", ":3@hosted.lid"])
def test_an_own_mapped_lid_is_kept(world, server):
    """The chat of an owner who writes from an @lid address, bound in the lane's own map, in
    every spelling WhatsApp gives it. MUTATION: drop every stored `@lid` -> red. MUTATION: read
    only `@lid` as a LID -> the hosted rows go red, one reset for each message."""
    world.state["whatsapp_config"]["lid_to_e164_by_scope"] = {ALI: {ADMIN_LID: ALICE_PHONE}}
    chat = ADMIN_LID.replace("@lid", server)
    world.stored(by_scope={ALI: chat})
    before = world.store.read_bytes()
    assert mc.get_whatsapp_chat_jid(ALI, "alice") == chat
    assert world.store.read_bytes() == before and world.resets() == []


@pytest.mark.parametrize("registered", [True, False], ids=["registered", "unregistered"])
@pytest.mark.parametrize("inbound_open", [True, False], ids=["inbound-open", "inbound-closed"])
def test_a_note_never_goes_to_a_stored_contact(world, monkeypatch, inbound_open, registered):
    """The four states of a store that holds a contact's chat, through the delivery and the real
    sender loop. MUTATION: return any stored number that is not foreign -> with Inbound open the
    note is queued to the contact, with Inbound closed it reaches nobody -> all rows red."""
    from vaf.api import whatsapp_bridge as wa
    from vaf.core.channel_ingress_policy import set_front_office
    world.state["channel_ingress_policy"] = set_front_office(None, inbound_open, "whatsapp")
    world.whitelist(ADMIN_ENTRY, *([ALICE_ENTRY] if registered else []))
    world.stored(by_scope={ALI: STRANGER_JID}, by_name={"alice": STRANGER_JID})
    hers, sending = _deliveries(monkeypatch, wa, {"alice": ALI})
    result = mc.send_to_main_messenger(ALI, "alice", "alice's private note")
    assert result == ((True, "whatsapp") if registered else (False, None))
    assert [(c["to"], c["text"]) for c in hers["alice"].asked()] \
        == ([(ALICE_JID, "alice's private note")] if registered else [])
    assert [q[1] for q in sending.taken] == ([ALICE_JID] if registered else [])
    assert len(world.resets()) == 1
    mc.send_to_main_messenger(ALI, "alice", "again")
    assert len(world.resets()) == 1, "reported again"


# -- AC6 only the consulted keys ------------------------------------------------------------

def test_other_accounts_keys_are_untouched(world):
    """MUTATION: delete by number across every key of the block -> Bob's keys go -> red."""
    world.whitelist(ADMIN_ENTRY, ALICE_ENTRY, BOB_ENTRY)
    world.stored(by_scope={ALI: ADMIN_JID, BOB: ADMIN_JID},
                 by_name={"alice": ADMIN_JID, "bob": ADMIN_JID, "admin": ALICE_JID})
    assert mc.get_whatsapp_chat_jid(ALI, "alice") == ALICE_JID
    disk = world.on_disk()
    assert disk["whatsapp_by_scope"] == {ALI: ALICE_JID, BOB: ADMIN_JID}
    assert disk["whatsapp_by_username"] == {"alice": ALICE_JID, "bob": ADMIN_JID, "admin": ALICE_JID}
    assert [r["path"] for r in world.resets()] == [ADMIN_JID]


@pytest.mark.parametrize("admin_value", [ADMIN_JID, ADMIN_SELF_CHAT], ids=["admin-number", "self-chat"])
@pytest.mark.parametrize("alice_registered", [True, False], ids=["alice-registered", "alice-unregistered"])
def test_another_accounts_name_key_is_not_read(world, admin_value, alice_registered):
    """A background lane of Alice that passes the local admin's name (`thinking_mode` reads
    `_current_username or` the admin's name) must not read the admin's key at all: neither the
    admin's number nor the admin's unregistered self-chat, and it neither clears nor overwrites
    that key. MUTATION: consult the name key whoever holds it (only refusing to clear it) ->
    the self-chat rows return the admin's chat -> red. MUTATION: treat every consulted name key
    as the lane's own -> the admin's key is deleted and reported -> red. MUTATION: save the
    fallback under the given name -> the admin's key holds Alice's number -> red."""
    if not alice_registered:
        world.whitelist(ADMIN_ENTRY, BOB_ENTRY)
    world.stored(by_name={"admin": admin_value})
    expected = ALICE_JID if alice_registered else None
    assert mc.get_whatsapp_chat_jid(ALI, "admin") == expected
    disk = world.on_disk()
    assert disk["whatsapp_by_username"] == {"admin": admin_value}
    assert disk["whatsapp_by_scope"] == ({ALI: ALICE_JID} if alice_registered else {})
    assert world.resets() == []
    # The admin's own read of that key: her number stays, a chat nobody registered is dropped.
    assert mc.get_whatsapp_chat_jid(None, None) == ADMIN_JID
    assert [r["path"] for r in world.resets()] == ([] if admin_value == ADMIN_JID else [admin_value])


def test_an_ordinary_account_named_admin(world):
    """The local admin is "dana"; account B registered as "admin". B's read clears the local
    admin's number from the "admin" key it owns. The admin's scopeless lane is read under the
    admin's own scope and name (`messenger_lane_identity`): it gets Dana's own number, saved
    under her scope and her name, never touches B's key and reports nothing in a loop.
    MUTATION: read the scopeless lane by the literal "admin" again -> B's key is consulted or
    no number comes back -> red. MUTATION: save the fallback under "admin" -> red."""
    world.state["local_admin_username"] = "dana"
    world.whitelist(_entry(ADMIN_PHONE, ADM, "dana"), _entry(BOB_PHONE, B_ADMIN, "admin"))
    world.stored(by_name={"admin": ADMIN_JID})
    assert mc.get_whatsapp_chat_jid(B_ADMIN, "admin") == BOB_JID
    assert [(r["username"], r["path"]) for r in world.resets()] == [("admin", ADMIN_JID)]
    assert world.on_disk()["whatsapp_by_username"] == {"admin": BOB_JID}
    # The scopeless lane is the local admin's; the "admin" key is B's, so it is left alone.
    assert mc.get_whatsapp_chat_jid(None, None) == ADMIN_JID
    disk = world.on_disk()
    assert disk["whatsapp_by_username"] == {"admin": BOB_JID, "dana": ADMIN_JID}
    assert disk["whatsapp_by_scope"] == {B_ADMIN: BOB_JID, ADM: ADMIN_JID}
    world.stored()
    assert mc.get_whatsapp_chat_jid(None, None) == ADMIN_JID
    assert world.on_disk()["whatsapp_by_username"] == {"dana": ADMIN_JID}, "saved under B's name"
    assert len(world.resets()) == 1


B_OWN_LID = "100000000000014@lid"


@pytest.mark.parametrize("dana_registered", [True, False], ids=["dana-registered", "dana-unregistered"])
def test_the_discord_lane_never_takes_an_ordinary_admin_accounts_lid(world, dana_registered):
    """The Discord bridge's identity is `(None, "admin")`, the local admin's lane. With the
    local admin named "dana" and an ordinary account named "admin" whose own chat is a LID
    bound only in its own map, that lane got the account's LID. It reads the admin's own scope
    and name now: Dana's number when she registered one, else nothing, and never B's LID.
    MUTATION: consult the name key whoever holds it -> the LID is returned -> red."""
    world.state["local_admin_username"] = "dana"
    world.state["whatsapp_config"]["lid_to_e164_by_scope"] = {B_ADMIN: {B_OWN_LID: BOB_PHONE}}
    entries = [_entry(BOB_PHONE, B_ADMIN, "admin")]
    if dana_registered:
        entries.insert(0, _entry(ADMIN_PHONE, ADM, "dana"))
    world.whitelist(*entries)
    world.stored(by_scope={B_ADMIN: B_OWN_LID}, by_name={"admin": B_OWN_LID})
    before = world.store.read_bytes()
    assert mc.get_whatsapp_chat_jid(None, "admin") == (ADMIN_JID if dana_registered else None)
    if not dana_registered:
        assert world.store.read_bytes() == before
    disk = world.on_disk()
    assert disk["whatsapp_by_username"]["admin"] == B_OWN_LID and disk["whatsapp_by_scope"][B_ADMIN] == B_OWN_LID
    assert world.resets() == []
    assert mc.get_whatsapp_chat_jid(B_ADMIN, "admin") == B_OWN_LID, "B keeps its own chat"


def test_a_scopeless_caller_naming_another_account_reads_nothing(world):
    """A lane without a scope that names anybody but the local admin cannot be told an
    account (`messenger_lane_identity`): it gets nothing and the store is not touched.
    MUTATION: read such a caller by its name again -> Alice's stored chat is returned -> red."""
    world.stored(by_name={"alice": ALICE_JID})
    before = world.store.read_bytes()
    assert mc.get_whatsapp_chat_jid(None, "alice") is None
    assert world.store.read_bytes() == before and world.resets() == []


# -- AC7 idempotent -------------------------------------------------------------------------

def test_second_read_is_silent(world):
    """MUTATION: delete by number across every key of the block -> the second read differs
    (the fallback refills only the keys it consults) -> red."""
    world.whitelist(ADMIN_ENTRY, ALICE_ENTRY, BOB_ENTRY)
    world.stored(by_scope={ALI: ADMIN_JID, BOB: ALICE_JID}, by_name={"admin": BOB_JID, "alice": BOB_JID})
    assert mc.get_whatsapp_chat_jid(ALI, "alice") == ALICE_JID
    assert mc.get_whatsapp_chat_jid(None, None) == ADMIN_JID
    assert len(world.resets()) == 3
    after = world.store.read_bytes()
    assert mc.get_whatsapp_chat_jid(ALI, "alice") == ALICE_JID
    assert mc.get_whatsapp_chat_jid(None, None) == ADMIN_JID
    assert world.store.read_bytes() == after
    assert len(world.resets()) == 3


# -- AC9 the delivery -----------------------------------------------------------------------

def test_nameless_delivery_after_repair_reaches_her_own_number(world, monkeypatch):
    """MUTATION: return the stored scope value unchecked, or drop it without saving -> her
    notification is queued to the admin's number -> red."""
    from vaf.api import whatsapp_bridge as wa
    world.whitelist(ADMIN_ENTRY)
    world.stored(by_scope={ALI: ADMIN_JID})
    nodes, sending = _deliveries(monkeypatch, wa, {"admin": ADM, "alice": ALI})

    assert mc.send_to_main_messenger(ALI, None, "alice's private reminder") == (False, None)
    assert sending.taken == []
    world.whitelist(ADMIN_ENTRY, ALICE_ENTRY)
    assert mc.send_to_main_messenger(ALI, None, "alice's private reminder") == (True, "whatsapp")
    assert [(q[0], q[1], q[8]) for q in sending.taken] == [("alice", ALICE_JID, ALI)]
    assert [c["to"] for c in nodes["alice"].asked()] == [ALICE_JID] and nodes["admin"].asked() == []
    assert [r["path"] for r in world.resets()] == [ADMIN_JID]


# -- Fuzz -----------------------------------------------------------------------------------

PEOPLE = {"admin": (ADM, "4917000000101"), "alice": (ALI, "4917000000102"), "bob": (BOB, "4917000000103"),
          "b": (B_ADMIN, "4917000000105")}
UNREG_DIGITS = "4917000000199"
CAROL_DIGITS = "4917000000104"   # filed under "alice" without a scope: Alice's second number
LIDS = ["200000000000001@lid", "200000000000002@lid"]
# Every caller shape; one naming B only where B exists. The admin's own name ("dana" in half
# the draws) is reached through `(None, None)`, `(None, "admin")` and `(ADM, "admin")`.
CALLERS = [(ADM, "admin"), (ALI, "alice"), (BOB, "bob"), (None, None), (ALI, None), (ADM, None),
           (ALI, "admin"), (None, "alice"), (None, "admin"), (None, "dana"), (B_ADMIN, "admin")]


def _lane_of(caller, admin_name):
    """The lane a caller is read as, spelled out independently of the code under test: no
    scope or the admin's, with an admin name, is the local admin's own scope and name; no
    scope with any other name is refused (None); every other caller stands as given."""
    scope, name = caller
    alias = (name or "").strip().casefold() in {"", "admin", admin_name.casefold()}
    if scope in (None, ADM) and alias:
        return ADM, admin_name
    if scope is None:
        return None
    return caller


def _person_of_scope(scope):
    return next(person for person, (s, _) in PEOPLE.items() if s == scope)


def _name_key(person, admin_name):
    """The `whatsapp_by_username` key a person's chat is stored under."""
    return {"admin": admin_name, "b": "admin"}.get(person, person)


def _render_phone(rng, digits):
    return rng.choice([f"+{digits}", f"00{digits}", f"+{digits[:2]} {digits[2:5]} {digits[5:]}", digits])


def _render_jid(rng, digits):
    return rng.choice([f"{digits}@s.whatsapp.net", f"{digits}:3@s.whatsapp.net", f"+{digits}", digits])


def _draw(rng):
    """One world: the admin's name, the people (B, an ordinary account named "admin", only
    while the admin is "dana"), the whitelist, the LID map, the store with every value's
    label, and the callers. Every label is the person a value was rendered from."""
    admin_name = rng.choice(["admin", "dana"])
    people = [p for p in PEOPLE if p != "b" or (admin_name != "admin" and rng.random() < 0.5)]
    registered = {p for p in people if rng.random() < 0.8}
    whitelist = []
    # Declared order, never the set's: string hashes differ between processes, and the draws
    # must replay from the seed.
    for person in (p for p in people if p in registered):
        scope, digits = PEOPLE[person]
        if person == "admin":
            # Filed under "", "admin" or the admin's name, with or without the admin's scope.
            filed = rng.choice(["", "admin", admin_name])
            whitelist.append(_entry(_render_phone(rng, digits), rng.choice([None, scope]), filed))
        else:
            whitelist.append(_entry(_render_phone(rng, digits), scope, _name_key(person, admin_name)))
    if rng.random() < 0.3:
        whitelist.append(_entry(_render_phone(rng, CAROL_DIGITS), None, "alice"))
    rng.shuffle(whitelist)
    lid_map, lid_label = {}, {}
    for lid in LIDS:
        if rng.random() < 0.5:
            target = rng.choice(people + ["stranger"])
            lid_map[lid] = "+" + (PEOPLE[target][1] if target in PEOPLE else UNREG_DIGITS)
            lid_label[lid] = target
        else:
            lid_label[lid] = "stranger"

    def value():
        kind = rng.randrange(6)
        if kind == 0:
            return None, None
        if kind <= 2:
            person = rng.choice(people)
            return _render_jid(rng, PEOPLE[person][1]), person
        if kind == 3:
            return rng.choice([(_render_jid(rng, UNREG_DIGITS), "stranger"),
                               (_render_jid(rng, CAROL_DIGITS), "carol")])
        if kind == 4:
            lid = rng.choice(LIDS)
            return lid, lid_label[lid]
        return GROUP_JID, "stranger"

    keys = [("whatsapp_by_scope", PEOPLE[p][0]) for p in people] \
        + [("whatsapp_by_username", _name_key(p, admin_name)) for p in people]
    if admin_name != "admin" and "b" not in people:
        keys.append(("whatsapp_by_username", "admin"))   # an older version's key, nobody's now
    by_scope, by_name, labels = {}, {}, {}
    for block, key in keys:
        jid, label = value()
        if jid is not None:
            (by_scope if block == "whatsapp_by_scope" else by_name)[key] = jid
            labels[(block, key)] = label
    callers = [c for c in CALLERS if c[0] != B_ADMIN or "b" in people]
    return (admin_name, whitelist, lid_map, lid_label, by_scope, by_name, labels, rng.choice(callers),
            registered, callers)


def _consulted(lane):
    if lane is None:
        return []
    scope, name = lane
    uname = (name or "").strip()
    return [("whatsapp_by_scope", scope)] + ([("whatsapp_by_username", uname)] if uname else [])


def _run_fuzz(world, seed, draws):
    rng = random.Random(seed)
    violations = []
    for i in range(draws):
        (admin_name, whitelist, lid_map, lid_label, by_scope, by_name, labels, caller, registered,
         callers) = _draw(rng)
        world.state["local_admin_username"] = admin_name
        world.whitelist(*whitelist)
        world.state["whatsapp_config"]["lid_to_e164"] = lid_map
        lane = _lane_of(caller, admin_name)
        lane_person = _person_of_scope(lane[0]) if lane else None
        # The name key a lane owns: its person's. B's name "admin" is an admin name, which an
        # ordinary account owns only through an entry of its own filed under it.
        own_name = _name_key(lane_person, admin_name) if lane_person else None
        if lane_person == "b" and "b" not in registered:
            own_name = None
        # Whose numbers the lane registered: its person's, and for Alice the one filed under
        # her name without a scope. The admin's entry without a scope counts under each of the
        # names it is drawn with, "admin" included while the admin is "dana"
        # (`_whatsapp_registered_entries`); that the bridge does not answer it as the owner
        # there is a boundary of the bridge, and no lane finds it as a fallback.
        own_labels = {lane_person} & registered
        if lane_person == "alice" and any(e["vaf_username"] == "alice" and "user_scope_id" not in e
                                          for e in whitelist):
            own_labels.add("carol")
        world.stored(by_scope, by_name)
        before = world.on_disk()
        raw_before = world.store.read_bytes()
        world.events.clear()   # a long run would otherwise count them all again on every read
        got = mc.get_whatsapp_chat_jid(*caller)
        after = world.on_disk()
        events = world.resets()
        problems = []
        if lane is None:
            # A refused caller reads nothing and touches nothing.
            if got is not None or events or world.store.read_bytes() != raw_before:
                problems.append(f"refused caller got {got!r}, {len(events)} events, store changed")
            violations.extend([(i, caller, problems)] if problems else [])
            continue
        consulted = _consulted(lane)
        owned = [(b, k) for b, k in consulted if b == "whatsapp_by_scope" or k == own_name]
        held = [(b, k) for b, k in owned if (b, k) in labels]
        kept = [before[b][k] for b, k in held if labels[(b, k)] in own_labels]
        # 1. The whole answer: the first stored chat that is a registered number of the lane,
        #    else the number of its own scoped entry (or a LID bound to it), else nothing.
        scoped = any(e.get("user_scope_id") == lane[0] for e in whitelist)
        expected = kept[:1] or ([lid for lid, person in lid_label.items() if person == lane_person]
                                or [f"{PEOPLE[lane_person][1]}@s.whatsapp.net"] if scoped else [None])
        if got not in expected:
            problems.append(f"returned {got!r}, not {expected!r}")
        # 2. A key the lane does not own is never changed; in one it owns, its own number is
        #    never dropped and everything else always is.
        for block, key in consulted:
            changed = after[block].get(key) != before[block].get(key)
            label = labels.get((block, key))
            if (block, key) not in owned or label in own_labels:
                if changed:
                    problems.append(f"changed {block}[{key}] holding {label}")
            elif label is not None and not changed:
                problems.append(f"kept {block}[{key}] ({label})")
        # 3. One event for each value dropped, and none for anything else.
        gone = {before[b][k] for b, k in held if labels[(b, k)] not in own_labels}
        if sorted(e["path"] for e in events) != sorted(gone):
            problems.append(f"reported {[e['path'] for e in events]}, dropped {gone}")
        # 4. Keys the read does not consult are byte-identical.
        for block in ("whatsapp_by_scope", "whatsapp_by_username"):
            for key in set(before[block]) | set(after[block]):
                if (block, key) not in consulted and before[block].get(key) != after[block].get(key):
                    problems.append(f"touched {block}[{key}]")
        # 5. A second read is silent.
        settled = world.store.read_bytes()
        n = len(world.resets())
        mc.get_whatsapp_chat_jid(*caller)
        if len(world.resets()) != n or world.store.read_bytes() != settled:
            problems.append("second read not silent")
        # 6. Stable across lanes: after one pass reading every caller once, a second full pass
        #    emits nothing and changes nothing. Two lanes that reset each other's key violate it.
        for c in callers:
            mc.get_whatsapp_chat_jid(*c)
        settled = world.store.read_bytes()
        n = len(world.resets())
        for c in callers:
            mc.get_whatsapp_chat_jid(*c)
        if len(world.resets()) != n or world.store.read_bytes() != settled:
            problems.append(f"second pass over all callers: {len(world.resets()) - n} events")
        if problems:
            violations.append((i, caller, problems))
    return violations


def test_fuzz_a_returned_chat_is_a_registered_number_of_the_lane(world):
    """Seeded fuzz with an oracle from the generator's labels, not from the canonicaliser.
    The world varies the admin's name ("admin" or "dana"), an ordinary account B named
    "admin" with or without a whitelist entry, and how the admin's own entry is filed.
    MUTATION: read the scopeless lane by its literal name again -> the answer and the
    stability pass go red. MUTATION: return any stored number that is not foreign -> red.
    MUTATION: let the fallback take an entry by its name -> red. `VAF_FUZZ_DRAWS` raises the draw count outside
    the suite."""
    draws = int(os.environ.get("VAF_FUZZ_DRAWS") or 2000)
    violations = _run_fuzz(world, 4311, draws)
    assert violations == [], violations[:5]


@pytest.mark.parametrize("inbound_open", [True, False], ids=["inbound-open", "inbound-closed"])
def test_the_local_admins_note_leaves_through_her_own_process(world, monkeypatch, inbound_open):
    """The Discord lane's identity `(None, "admin")` with the local admin named "dana" and an
    ordinary account named "admin", both WhatsApp processes running. The lane is the local
    admin's under her own scope and name (`messenger_lane_identity`), so the note goes from her
    own process to her own registered number, whatever Inbound says, and the other account's
    process writes nothing. The conversion is layered (`send_to_main_messenger`, the reader,
    both bridge entries and the sender loop each apply it), so dropping one alone stays green
    here; tests/test_whatsapp_scopeless_lane.py pins each layer. MUTATION: drop every
    conversion -> the note goes through the other account's process -> red."""
    from vaf.api import whatsapp_bridge as wa
    from vaf.core.channel_ingress_policy import set_front_office
    world.state["local_admin_username"] = "dana"
    world.state["channel_ingress_policy"] = set_front_office(None, inbound_open, "whatsapp")
    world.whitelist(_entry(ADMIN_PHONE, ADM, "dana"), _entry(BOB_PHONE, B_ADMIN, "admin"))
    nodes, _ = _deliveries(monkeypatch, wa, {"admin": B_ADMIN, "dana": ADM})
    result = mc.send_to_main_messenger(None, "admin", "dana's private note")
    assert nodes["admin"].asked() == [], "sent through the ordinary admin account's process"
    assert [(c["to"], c["text"]) for c in nodes["dana"].asked()] == [(ADMIN_JID, "dana's private note")]
    assert result == (True, "whatsapp")
