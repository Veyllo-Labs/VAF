# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""WhatsApp as the agent's own number.

The linked account is the AGENT: its own chat is dropped, no whitelist entry is needed to
run it, and no user ever runs on another user's credentials. Who may write in is decided
per message (the registered main-user number, the owner's decision about the person, an
open channel); who may be replied to is decided by the same question through the same
function. Every test here fails when the old model comes back: the admin-creds fallback,
the self-chat note, the bare @lid pass, the whitelist-gated process list, and the 72 hour
reply window that answered a stranger on a channel the owner had closed.
"""
import json
import os
import random
import shutil
import string
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.api import whatsapp_bridge as wa
from vaf.core import whatsapp_send
from vaf.core import channel_message_store as store
from vaf.core import node_runtime
from vaf.core import whatsapp_auth
from vaf.core.config import Config
from vaf.core.platform import Platform

SCOPE = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    """Scratch data dir (message store), scratch APP_DIR (creds), controlled Config."""
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "app")
    overrides = {"whatsapp_config": {"enabled": True, "inbound_to_agent": True}, "channel_ingress_policy": None}
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: overrides.get(key, default)))
    # Config writes (chat_activity, lid map) must not touch any real file.
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *a, **k: None)
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: {"whatsapp_config": dict(overrides["whatsapp_config"])}))
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, cfg: overrides.__setitem__("whatsapp_config", cfg.get("whatsapp_config") or {})))
    monkeypatch.setattr(wa, "_wa_pending", {})
    monkeypatch.setattr(wa, "_lid_mappings", {})
    # A process the tests register under "alice" acts for Alice's scope (`_process_for`).
    monkeypatch.setattr(wa, "_scope_by_user", {"alice": SCOPE})
    return overrides


def _creds(username: str, phone_digits: str) -> Path:
    d = Config.APP_DIR / "users" / username / "whatsapp"
    d.mkdir(parents=True, exist_ok=True)
    (d / "creds.json").write_text(json.dumps({"me": {"id": f"{phone_digits}:7@s.whatsapp.net", "name": "Agent"}}), encoding="utf-8")
    return d


def _dispatch(username, from_jid, body="hello", **extra):
    obj = {"from": from_jid, "senderJid": from_jid, "body": body, "chatType": "dm", "messageId": "m1"}
    obj.update(extra)
    wa._dispatch_bridge_event(username, SCOPE, "message", obj)
    rec = wa._wa_pending.get(f"{username}|{from_jid}")
    if rec and rec.get("timer") is not None:
        rec["timer"].cancel()
    return rec


# ── the linked account is the agent ───────────────────────────────────────────

def test_linked_phone_is_read_from_creds_me_id(isolated):
    _creds("alice", "491700000001")
    assert whatsapp_auth.get_linked_phone("alice") == "+491700000001"
    assert whatsapp_auth.get_linked_phone("nobody") is None
    assert whatsapp_auth.linked_usernames() == ["alice"]


def test_auth_dir_never_falls_back_to_another_users_credentials(isolated):
    _creds("admin", "491700000001")
    bob_dir = whatsapp_auth.get_whatsapp_auth_dir("bob")
    assert bob_dir == Config.APP_DIR / "users" / "bob" / "whatsapp"
    assert not whatsapp_auth.whatsapp_auth_exists("bob")


def test_users_to_run_are_the_linked_enabled_accounts_not_the_whitelist(isolated, monkeypatch):
    _creds("alice", "491700000001")
    _creds("carol", "491700000003")
    Path(Config.APP_DIR / "users" / "bob").mkdir(parents=True)          # account without a link
    scopes = {"alice": "scope-alice", "carol": "scope-carol"}
    monkeypatch.setattr("vaf.core.config.account_for_username", lambda name: (scopes[name], name) if name in scopes else None)
    monkeypatch.setattr(wa, "channel_enabled_for_scope", lambda channel, scope: scope != "scope-carol")
    isolated["whatsapp_config"]["whitelist"] = [{"phone_number": "+491700000099", "vaf_username": "bob"}]

    users = wa._get_users_to_run()

    assert users == [("scope-alice", "alice", Config.APP_DIR / "users" / "alice" / "whatsapp")]
    # bob is whitelisted but not linked: no process (and no borrowed credentials); carol is
    # linked but switched off.


def test_a_reply_without_a_live_process_is_refused_not_queued(isolated, monkeypatch):
    """MUTATION: remove the process check -> it is queued for a process that is not there."""
    import queue
    from types import SimpleNamespace
    monkeypatch.setattr(wa, "_is_reply_allowed", lambda *a, **k: True)
    monkeypatch.setattr(wa, "_outgoing_queue", queue.Queue())
    exited = SimpleNamespace(poll=lambda: 1)
    for processes in ({}, {"alice": exited}):
        monkeypatch.setattr(wa, "_processes", processes)
        monkeypatch.setattr(wa, "_scope_by_user", dict.fromkeys(processes, SCOPE))
        assert wa._enqueue_reply("alice", "491700000009@s.whatsapp.net", "hi", user_scope_id=SCOPE) is False
        assert wa._outgoing_queue.empty()
    monkeypatch.setattr(wa, "_processes", {"alice": SimpleNamespace(poll=lambda: None)})
    assert wa._enqueue_reply("alice", "491700000009@s.whatsapp.net", "hi", user_scope_id=SCOPE) is True
    assert wa._outgoing_queue.get_nowait()[2] == "hi"


def test_the_owners_first_message_from_a_lid_is_where_they_are_reached(isolated, monkeypatch):
    """The bridge learns the LID's number before it stores the chat, so the reader knows the chat
    as the owner's. MUTATION: store the chat before the LID is learned -> at that moment the LID
    has no number -> red."""
    from vaf.core.contacts_store import whatsapp_lid_map
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: (["+491700000009"], ["+491700000009"]))
    known = []
    monkeypatch.setattr(wa, "save_whatsapp_chat_jid",
                        lambda scope, name, jid: known.append((jid, whatsapp_lid_map(scope).get(jid))))
    _dispatch("alice", "100000000000042@lid", fromE164="+491700000009")
    assert known == [("100000000000042@lid", "+491700000009")]


def test_self_chat_is_dropped_before_store_and_queue(isolated, monkeypatch):
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: (["+491700000009"], ["+491700000009"]))
    voice = Platform.data_dir() / "v.ogg"
    voice.parent.mkdir(parents=True, exist_ok=True)
    voice.write_bytes(b"OggS")
    rec = _dispatch("alice", "491700000001@s.whatsapp.net", body="<voice>", selfChat=True, voice_path=str(voice))
    assert rec is None
    assert store.last_message_ts("alice", "+491700000001", user_scope_id=SCOPE) is None
    assert not voice.exists()                                            # the temp file is cleaned up


def test_connected_event_removes_the_agents_own_number_from_the_whitelist(isolated, monkeypatch):
    isolated["whatsapp_config"]["whitelist"] = [
        {"phone_number": "+491700000001", "vaf_username": "alice", "user_scope_id": SCOPE},   # the linked number
        {"phone_number": "+491700000009", "vaf_username": "alice", "user_scope_id": SCOPE},   # the real owner number
    ]
    notes = []
    monkeypatch.setattr("vaf.core.user_notifications.append_notification", lambda *a, **k: notes.append(k))
    wa._dispatch_bridge_event("alice", SCOPE, "connected", {"selfJid": "491700000001:7@s.whatsapp.net"})
    assert wa._self_phone["alice"] == "+491700000001"
    assert [e["phone_number"] for e in isolated["whatsapp_config"]["whitelist"]] == ["+491700000009"]
    assert notes and "own number" in notes[0]["title"]


# ── who may write in ──────────────────────────────────────────────────────────

def test_owner_number_gets_the_full_chat(isolated, monkeypatch):
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: (["+491700000009"], ["+491700000009"]))
    saved = []
    monkeypatch.setattr(wa, "save_whatsapp_chat_jid", lambda scope, user, jid: saved.append(jid))
    rec = _dispatch("alice", "491700000009@s.whatsapp.net")
    assert rec is not None and rec["session_id"] == "whatsapp_alice_491700000009"
    assert rec["metadata"]["ingress_reason"] == "explicit_pair"
    assert "from_contact" not in rec["metadata"] and "chat_label" not in rec["metadata"]
    assert saved == ["491700000009@s.whatsapp.net"]                    # the owner endpoint


def test_an_allowed_contact_lands_in_front_office_on_a_closed_channel(isolated, monkeypatch):
    """The permission the owner gave about the PERSON needs no switch, and it does not make
    them the owner. MUTATION: require the open channel for the allowed branch of
    evaluate_ingress and no task is queued."""
    from vaf.core import contacts_store
    contacts_store.create_contact("Bob", "alice", user_scope_id=SCOPE, whatsapp_phone="+491700000005",
                                  assistant_access="allowed")
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], ["+491700000005"]))
    saved = []
    monkeypatch.setattr(wa, "save_whatsapp_chat_jid", lambda scope, user, jid: saved.append(jid))
    rec = _dispatch("alice", "491700000005@s.whatsapp.net", pushName="Bob")
    assert rec is not None and rec["metadata"]["from_contact"] is True
    assert rec["metadata"]["ingress_reason"] == "contact_allowed"
    assert rec["metadata"]["chat_label"] == "Bob", "the namespace label is the name the bridge knew"
    assert saved == []


def test_a_denied_contact_is_refused_even_on_an_open_channel(isolated, monkeypatch):
    """The veto the owner took by hand outranks the switch, and the message is still stored
    for the inbox. MUTATION: read the record with bool() instead of contact_access and the
    denial turns into a pass, because "denied" is a truthy string."""
    from vaf.core import contacts_store
    from vaf.core.channel_ingress_policy import set_front_office
    contacts_store.create_contact("Mara", "alice", user_scope_id=SCOPE, whatsapp_phone="+491700000007",
                                  assistant_access="denied")
    isolated["channel_ingress_policy"] = set_front_office(None, True, "whatsapp")
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    assert _dispatch("alice", "491700000007@s.whatsapp.net", body="hello?") is None
    assert store.last_message_ts("alice", "+491700000007", direction="in", user_scope_id=SCOPE) is not None


def test_a_stranger_on_an_open_channel_is_answered_and_enrolled(isolated, monkeypatch):
    """The open channel is what answers a person nobody decided about, whether or not the
    agent wrote first. MUTATION: drop the enrolment after a front_office_open reason and the
    record assertion goes red."""
    from vaf.core import contacts_store
    from vaf.core.channel_ingress_policy import set_front_office
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    isolated["channel_ingress_policy"] = set_front_office(None, True, "whatsapp")
    store.append_message("alice", "+491700000042", "Hi, do you have a table tonight?", direction="out", user_scope_id=SCOPE)
    rec = _dispatch("alice", "491700000042@s.whatsapp.net", body="Yes, 8pm works", pushName="Table")
    assert rec is not None and rec["metadata"]["from_contact"] is True
    assert rec["metadata"]["ingress_reason"] == "front_office_open"
    assert store.last_message_ts("alice", "+491700000042", direction="in", user_scope_id=SCOPE) is not None
    book = contacts_store.find_contact_by_channel("whatsapp", "+491700000042", "alice", SCOPE)
    assert book is not None and contacts_store.contact_access(book) is None, \
        "the record exists so the owner can decide; the channel is what answered"


def test_a_closed_channel_does_not_answer_the_person_the_agent_wrote_to(isolated, monkeypatch):
    """The live incident, end to end through the bridge: Inbound on "paired only", the owner
    has the agent send one message, and the answer comes back. It is STORED for the inbox and
    it is not handed to the agent, because the owner never opened that channel.

    MUTATION: accept `conversation_match` without the open-channel test in evaluate_ingress.
    """
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    store.append_message("alice", "+491700000042", "Gute Nacht!", direction="out", user_scope_id=SCOPE)
    assert _dispatch("alice", "491700000042@s.whatsapp.net", body="Danke, dir auch") is None
    assert store.last_message_ts("alice", "+491700000042", direction="in", user_scope_id=SCOPE) is not None


def test_reply_after_the_window_is_rejected(isolated, monkeypatch):
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    store.append_message("alice", "+491700000042", "old", direction="out", user_scope_id=SCOPE, ts=time.time() - 73 * 3600)
    assert _dispatch("alice", "491700000042@s.whatsapp.net") is None


def test_the_window_setting_no_longer_admits_anybody(isolated, monkeypatch):
    """`whatsapp_config.reply_window_hours` is a display value now (the WhatsApp window shows
    how long an owner-started conversation stays convenient to answer). Whatever it says, a
    stranger is not admitted by it. MUTATION: hand a conversation match back to
    evaluate_ingress and the open-channel case turns into "open_conversation" plus an answer
    on the closed one."""
    from vaf.core.channel_ingress_policy import set_front_office
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    for hours in (0, 72):
        isolated["whatsapp_config"]["reply_window_hours"] = hours
        store.append_message("alice", "+491700000043", "just now", direction="out", user_scope_id=SCOPE)
        assert _dispatch("alice", "491700000043@s.whatsapp.net") is None, hours
    isolated["channel_ingress_policy"] = set_front_office(None, True, "whatsapp")
    assert _dispatch("alice", "491700000043@s.whatsapp.net")["metadata"]["ingress_reason"] == "front_office_open"


def test_an_inbound_alone_does_not_open_the_window(isolated, monkeypatch):
    # Only the agent's own outbound message opens the door; a stray accepted inbound
    # from some earlier rule does not keep a stranger in.
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    store.append_message("alice", "+491700000042", "hello?", direction="in", user_scope_id=SCOPE)
    assert _dispatch("alice", "491700000042@s.whatsapp.net") is None


def test_a_synced_contact_is_undecided_and_not_an_opt_out(isolated, monkeypatch):
    """The chat-list sync creates a record for every named chat and decides nothing
    (contacts_store.sync_channel_contacts), so that is the state of nearly every number the
    agent is asked to write to. Reading it as "switched off" would silence 161 people the
    owner never touched; reading it as a grant would answer them on a closed channel. It is
    the third state, and only the switch decides for it.
    MUTATION: make `contact_access` return ACCESS_DENIED for a record whose bool is False and
    the open-channel case goes red."""
    from vaf.core import contacts_store
    from vaf.core.channel_ingress_policy import set_front_office
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    contacts_store.sync_channel_contacts(
        "whatsapp", [{"endpoint": "+491700000042", "display_name": "Carol", "last_seen_ts": 1.0}], "alice", user_scope_id=SCOPE)
    rec = contacts_store.find_contact_by_channel("whatsapp", "+491700000042", "alice", SCOPE)
    assert rec is not None and contacts_store.contact_access(rec) is None, "the sync decides nothing"
    assert _dispatch("alice", "491700000042@s.whatsapp.net", body="Hi?", pushName="Carol") is None, \
        "a closed channel answers nobody the owner has not allowed"
    isolated["channel_ingress_policy"] = set_front_office(None, True, "whatsapp")
    task = _dispatch("alice", "491700000042@s.whatsapp.net", body="Yes, 8pm works", pushName="Carol")
    assert task is not None and task["metadata"]["ingress_reason"] == "front_office_open"
    assert task["metadata"]["from_contact"] is True


# ── who may be replied to ─────────────────────────────────────────────────────

def test_the_reply_lane_asks_the_same_question_as_the_inbound_side(isolated, monkeypatch):
    """One function, both directions: the agent must not be free to answer somebody who is no
    longer free to write. MUTATION: let _is_reply_allowed fall back to the phone list of
    allowed_phones instead of the book and the denied assertion goes red."""
    from vaf.core import contacts_store
    from vaf.core.channel_ingress_policy import set_front_office
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: (["+491700000009"], ["+491700000009"]))
    monkeypatch.setattr("vaf.core.config.scope_id_for_username", lambda name: SCOPE)
    contacts_store.create_contact("Bob", "alice", user_scope_id=SCOPE, whatsapp_phone="+491700000005",
                                  assistant_access="allowed")
    contacts_store.create_contact("Mara", "alice", user_scope_id=SCOPE, whatsapp_phone="+491700000007",
                                  assistant_access="denied")
    assert wa._is_reply_allowed("alice", "491700000009@s.whatsapp.net", SCOPE)       # the owner
    assert wa._is_reply_allowed("alice", "491700000005@s.whatsapp.net", SCOPE)       # allowed
    assert not wa._is_reply_allowed("alice", "491700000007@s.whatsapp.net", SCOPE)   # denied
    assert not wa._is_reply_allowed("alice", "491700000042@s.whatsapp.net", SCOPE)   # undecided, channel shut
    store.append_message("alice", "+491700000042", "hi", direction="out", user_scope_id=SCOPE)
    assert not wa._is_reply_allowed("alice", "491700000042@s.whatsapp.net", SCOPE), \
        "writing to somebody does not make them answerable: the window is gone"
    isolated["channel_ingress_policy"] = set_front_office(None, True, "whatsapp")
    assert wa._is_reply_allowed("alice", "491700000042@s.whatsapp.net", SCOPE)       # undecided, channel open
    assert not wa._is_reply_allowed("alice", "491700000007@s.whatsapp.net", SCOPE), "a denial holds on an open channel"


def test_reply_lane_never_passes_an_unresolved_lid(isolated, monkeypatch):
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: (["+491700000009"], ["+491700000009"]))
    assert not wa._is_reply_allowed("alice", "123456789012345@lid", SCOPE)
    # A resolved LID is judged by the number it stands for.
    isolated["whatsapp_config"]["lid_to_e164"] = {"123456789012345@lid": "+491700000009"}
    assert wa._is_reply_allowed("alice", "123456789012345@lid", SCOPE)


# ── the store query behind the window ────────────────────────────────────────

def test_last_message_ts_filters_by_direction(isolated):
    store.append_message("alice", "+491700000042", "a", direction="in", user_scope_id=SCOPE, ts=100.0)
    store.append_message("alice", "+491700000042", "b", direction="out", user_scope_id=SCOPE, ts=200.0)
    store.append_message("alice", "+491700000042", "c", direction="in", user_scope_id=SCOPE, ts=300.0)
    assert store.last_message_ts("alice", "+491700000042", user_scope_id=SCOPE) == 300.0
    assert store.last_message_ts("alice", "+491700000042", direction="out", user_scope_id=SCOPE) == 200.0
    assert store.last_message_ts("alice", "+491700000042", direction="in", user_scope_id=SCOPE) == 300.0
    assert store.last_message_ts("alice", "+491700000099", user_scope_id=SCOPE) is None
    assert store.last_message_ts("alice", "+491700000042", user_scope_id=SCOPE, channel="telegram") is None


# ── the framework surface the harness reads ──────────────────────────────────

def test_messaging_connections_distinguish_outbound_from_owner_reachable(isolated, monkeypatch):
    monkeypatch.setattr("vaf.core.whatsapp_auth.whatsapp_auth_exists", lambda u: u == "admin")
    from vaf.core.messaging_connections import get_messaging_connections
    conn = get_messaging_connections(username="admin", user_scope_id=None)
    assert "whatsapp" in conn["outbound"] and "whatsapp" not in conn["available"]
    isolated["whatsapp_config"]["whitelist"] = [{"phone_number": "+491700000009", "vaf_username": "admin"}]
    conn = get_messaging_connections(username="admin", user_scope_id=None)
    assert "whatsapp" in conn["outbound"] and "whatsapp" in conn["available"]


def test_agent_injects_the_send_tool_for_outbound_channels():
    import vaf.core.agent as agent_mod
    src = Path(agent_mod.__file__).read_text(encoding="utf-8")
    assert 'conn.get("outbound")' in src, "agent.py no longer offers send_whatsapp to an outbound-only agent"


def test_security_finding_is_about_the_link_not_the_whitelist(isolated):
    from vaf.core.security_misconfig import collect_security_findings
    cfg = {"whatsapp_config": {"enabled": True, "whitelist": []}}
    codes = {f["code"] for f in collect_security_findings(cfg)}
    assert "whatsapp_enabled_without_link" in codes
    assert "whatsapp_enabled_without_pairing" not in codes          # outbound-only is a complete setup
    _creds("admin", "491700000001")
    codes = {f["code"] for f in collect_security_findings(cfg)}
    assert "whatsapp_enabled_without_link" not in codes


# ── the bridge installs its own Node dependencies ────────────────────────────
#
# The whole lockfile is compared, not Baileys alone: a patched package further down the tree
# (follow-redirects, music-metadata) is the usual security bump, and the Baileys-only check let
# it pass every installed bridge by. A failed `npm ci` empties the node_modules it runs in
# (measured on a scratch copy, offline with an empty cache: 74 entries, then 0), so the install
# runs in a fresh .deps-staging-* and replaces the tree only once it is complete.

_LOCK = {
    "node_modules/@whiskeysockets/baileys": {"version": "7.3.1"},
    "node_modules/follow-redirects": {"version": "1.16.2"},
    "node_modules/protobufjs": {"version": "7.5.4"},
    "node_modules/protobufjs/node_modules/long": {"version": "5.3.2"},
    "node_modules/@img/sharp-win32-x64": {"version": "0.34.5", "optional": True, "os": ["win32"], "cpu": ["x64"]},
}
_IN_SYNC = {k: v["version"] for k, v in _LOCK.items() if not v.get("optional")}
_BEHIND = {**_IN_SYNC, "node_modules/follow-redirects": "1.16.0"}
_NPM_CI = ["/usr/bin/npm", "ci", "--omit=dev", "--no-audit", "--no-fund"]


def _write_packages(root: Path, packages: dict) -> None:
    for key, version in packages.items():
        pkg = root / key
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")


def _disk(node_dir: Path, key: str) -> str:
    try:
        return json.loads((node_dir / key / "package.json").read_text(encoding="utf-8"))["version"]
    except OSError:
        return ""


def _leftovers(node_dir: Path) -> list:
    return sorted(p.name for p in node_dir.iterdir() if p.name.startswith(".deps-"))


def _bridge_tree(tmp_path: Path, installed, lock: dict = _LOCK) -> Path:
    node_dir = tmp_path / "whatsapp_node"
    node_dir.mkdir()
    (node_dir / "wa-bridge.js").write_text("// bridge\n", encoding="utf-8")
    (node_dir / "package.json").write_text('{"name": "x"}', encoding="utf-8")
    (node_dir / "package-lock.json").write_text(json.dumps(
        {"lockfileVersion": 3, "packages": {"": {"name": "x"}, **lock}}), encoding="utf-8")
    if installed:
        _write_packages(node_dir, installed)
    return node_dir


def _names(text: str, path: Path) -> bool:
    """``path`` as text, or as an OSError renders it: repr() doubles the backslashes."""
    return str(path) in text or repr(str(path))[1:-1] in text


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    """A scratch bridge folder with a backslash in its path, as every one on Windows, no
    bridge Node running, no failure remembered, the [deps] log lines captured instead of written."""
    monkeypatch.setattr(wa, "_failed_reinstall_lock", "")
    monkeypatch.setattr(wa, "_bridge_thread", None)
    monkeypatch.setattr(wa, "_spawned_nodes", [])
    monkeypatch.setattr(wa, "_deps_notes", set())
    logged = []
    monkeypatch.setattr(wa, "_log_deps", lambda line, always=False: logged.append(line))

    def make(installed, lock=_LOCK):
        home = tmp_path / "bridge\\home"
        home.mkdir(parents=True, exist_ok=True)
        node_dir = _bridge_tree(home, installed, lock)
        monkeypatch.setattr(wa, "_wa_bridge_path", lambda: node_dir / "wa-bridge.js")
        return node_dir

    return SimpleNamespace(make=make, logged=logged)


def _npm(monkeypatch, *, rc: int = 0, writes: dict | None = None, code: str = "ENOTFOUND"):
    """A fake npm that installs the lockfile into its cwd's node_modules, or, failing, empties it
    the way the measured `npm ci` does. Returns the (cmd, cwd) of every call."""
    monkeypatch.setattr(node_runtime, "find", lambda name, **k: "/usr/bin/npm" if name == "npm" else None)
    calls = []

    def run(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        calls.append((cmd, cwd))
        if rc == 0:
            _write_packages(cwd, _IN_SYNC if writes is None else writes)
        else:
            shutil.rmtree(cwd / "node_modules", ignore_errors=True)
        return SimpleNamespace(returncode=rc, stdout="",
                               stderr="" if rc == 0 else f"npm error code {code}\nnpm error registry\n")

    monkeypatch.setattr(wa.subprocess, "run", run)
    return calls


def _staged(node_dir: Path, cwd: Path) -> bool:
    """npm ran in a fresh staging folder next to node_modules."""
    return cwd.parent == node_dir and cwd.name.startswith(".deps-staging-")


def _no_npm(monkeypatch):
    monkeypatch.setattr(wa.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("npm must not run")))


def test_bridge_deps_in_sync_runs_no_npm(bridge, monkeypatch):
    """Every required entry matches, one os-gated optional build is absent, one nested entry
    matches. MUTATION: drop the optional/os allowance, or report drift always - npm runs, red."""
    node_dir = bridge.make(_IN_SYNC)
    _no_npm(monkeypatch)
    ok, msg = wa.ensure_bridge_deps()
    assert (ok, msg) == (True, "WhatsApp bridge dependencies present (Baileys 7.3.1)")
    assert _leftovers(node_dir) == []


def test_bridge_deps_reinstall_when_a_transitive_package_is_behind(bridge, monkeypatch):
    """The live case: Baileys matches, follow-redirects is behind the lock.
    MUTATION: restore the Baileys-only check - npm never runs, follow-redirects stays 1.16.0, red."""
    node_dir = bridge.make(_BEHIND)
    calls = _npm(monkeypatch)
    ok, msg = wa.ensure_bridge_deps()
    assert (ok, msg) == (True, "WhatsApp bridge dependencies installed (Baileys 7.3.1)")
    assert [c[0] for c in calls] == [_NPM_CI]                     # the lockfile, never rewritten
    assert _staged(node_dir, calls[0][1])
    assert _disk(node_dir, "node_modules/follow-redirects") == "1.16.2"
    assert _leftovers(node_dir) == []
    assert any("follow-redirects 1.16.0 -> 1.16.2" in line for line in bridge.logged)


@pytest.mark.parametrize("installed", [None, {**_IN_SYNC, "node_modules/@whiskeysockets/baileys": "7.3.0"}],
                         ids=["missing", "baileys-behind"])
def test_bridge_deps_are_installed_from_the_lockfile_when_missing_or_behind(bridge, monkeypatch, installed):
    node_dir = bridge.make(installed)
    calls = _npm(monkeypatch)
    ok, msg = wa.ensure_bridge_deps()
    assert ok and "7.3.1" in msg
    assert [c[0] for c in calls] == [_NPM_CI] and _staged(node_dir, calls[0][1])
    assert _disk(node_dir, "node_modules/@whiskeysockets/baileys") == "7.3.1"
    assert _leftovers(node_dir) == []


def test_bridge_deps_never_resolve_anew_and_report_a_failure_honestly(bridge, monkeypatch):
    """MUTATION: `npm install` as a second try - red."""
    node_dir = bridge.make(None)
    calls = _npm(monkeypatch, rc=1)
    ok, msg = wa.ensure_bridge_deps()
    assert not ok and "ENOTFOUND" in msg and "`npm ci --omit=dev`" in msg and "npm install" not in msg
    assert [c[0] for c in calls] == [_NPM_CI]
    assert _leftovers(node_dir) == []


def test_a_bridge_package_with_another_checksum_is_named(bridge, monkeypatch):
    """MUTATION: only npm's code for it - red."""
    node_dir = bridge.make(_BEHIND)
    calls = _npm(monkeypatch, rc=1, code="EINTEGRITY")
    ok, msg = wa.ensure_bridge_deps()
    assert ok and "did not match the checksum" in msg and "stay in use" in msg
    assert len(calls) == 1 and _disk(node_dir, "node_modules/follow-redirects") == "1.16.0"


@pytest.mark.parametrize("why, code, params", [
    ("ENOTFOUND", "packages_failed", {
        "reason": "npm exited with code 1 (ENOTFOUND); its output is in the WhatsApp log"}),
    ("EINTEGRITY", "packages_checksum", {}),
    ("no npm", "npm_missing", {"needed": wa.BRIDGE_NODE_MAJOR}),
    ("read-only", "packages_read_only", {}),
    ("still running", "packages_wait_for_end", {}),
    ("no files", "bridge_files_missing", {}),
])
def test_every_reason_for_missing_packages_has_its_code(bridge, monkeypatch, why, code, params):
    """Nothing usable is installed, so each of these is what the setup window shows. The values
    name no folder of this machine. MUTATION: put one of the answers into an f-string; hand the
    whole text over as the reason - red."""
    behind = {**_IN_SYNC, "node_modules/@whiskeysockets/baileys": "6.7.0"}
    node_dir = bridge.make(behind if why == "still running" else None)
    _npm(monkeypatch, rc=1, code=why)
    if why == "no npm":
        monkeypatch.setattr(node_runtime, "find", lambda name, **k: None)
    elif why == "read-only":
        monkeypatch.setattr(wa.os, "access", lambda *a: False)
    elif why == "still running":
        monkeypatch.setattr(wa, "_bridge_node_running", lambda: True)
    elif why == "no files":
        (node_dir / "package.json").unlink()
    ok, msg = wa.ensure_bridge_deps()
    assert (ok, msg.code) == (False, code), msg
    assert msg.params == params
    assert not _names(str(msg.params), node_dir)


def test_failed_reinstall_keeps_the_installed_tree(bridge, monkeypatch):
    """npm fails and empties the node_modules it ran in.
    MUTATION: run npm with cwd=node_dir (in place) - the fake empties it, Baileys gone, red."""
    node_dir = bridge.make(_BEHIND)
    _npm(monkeypatch, rc=1)
    ok, msg = wa.ensure_bridge_deps()
    assert ok
    assert "follow-redirects 1.16.0 -> 1.16.2" in msg and "ENOTFOUND" in msg and "stay in use" in msg
    assert msg.isascii()
    assert {k: _disk(node_dir, k) for k in _BEHIND} == _BEHIND
    assert _leftovers(node_dir) == []


def test_failed_reinstall_is_not_retried_for_the_same_lock(bridge, monkeypatch):
    """The reconnect worker restarts the bridge every few minutes while it is disconnected.
    MUTATION: drop the memo - the second call runs npm again, red."""
    node_dir = bridge.make(_BEHIND)
    calls = _npm(monkeypatch, rc=1)
    wa.ensure_bridge_deps()
    assert len(calls) == 1
    ok, msg = wa.ensure_bridge_deps()
    assert ok and "already failed" in msg and msg.isascii()
    assert len(calls) == 1
    # A changed lockfile is a new attempt.
    (node_dir / "package-lock.json").write_text(json.dumps(
        {"lockfileVersion": 3, "packages": {"": {"name": "x"}, **_LOCK}}, indent=2), encoding="utf-8")
    wa.ensure_bridge_deps()
    assert len(calls) == 2


@pytest.mark.parametrize("which", ["aside", "into-place"])
def test_swap_failure_keeps_the_old_tree(bridge, monkeypatch, which):
    """Windows refuses a rename while antivirus or a running Node holds a file (PermissionError).
    MUTATION: skip putting .deps-previous back when the second rename fails - node_modules is
    missing, red. The message gives the system's reason, not the OS text, which quotes both
    paths and goes to the log. MUTATION: return str(e) as the reason - red in both cases;
    drop the full text - red."""
    node_dir = bridge.make(_BEHIND)
    _npm(monkeypatch)
    real_replace = os.replace

    def replace(src, dst):
        src = Path(src)
        if (which == "aside" and src == node_dir / "node_modules") or \
                (which == "into-place" and src.parent.name.startswith(".deps-staging")):
            raise PermissionError(13, "Access is denied", str(src))
        return real_replace(src, dst)

    monkeypatch.setattr(wa.os, "replace", replace)
    ok, msg = wa.ensure_bridge_deps()
    assert ok and f"could not replace node_modules: {os.strerror(13)}." in msg and msg.isascii()
    assert ".deps-staging" not in msg and not _names(msg, node_dir / "node_modules")
    assert any(line.startswith("FAILED could not replace node_modules: ") and _names(line, node_dir)
               for line in bridge.logged)
    assert {k: _disk(node_dir, k) for k in _BEHIND} == _BEHIND
    assert _leftovers(node_dir) == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_staging_is_owner_only_and_keeps_the_npmrc_mode(bridge, monkeypatch):
    """A project .npmrc can carry a registry token (_authToken). Under umask 022 a plain
    mkdir and copyfile would leave it 0644 in a 0755 folder for the whole npm run.
    MUTATION: mkdir the staging folder and copyfile into it - 0755 and 0644, red."""
    node_dir = bridge.make(_BEHIND)
    npmrc = node_dir / ".npmrc"
    npmrc.write_text("//registry.example/:_authToken=t0k3n\n", encoding="utf-8")
    npmrc.chmod(0o600)
    calls = _npm(monkeypatch)
    real_run, seen = wa.subprocess.run, {}

    def run(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        seen["dir"], seen["npmrc"] = cwd.stat().st_mode & 0o777, (cwd / ".npmrc").stat().st_mode & 0o777
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(wa.subprocess, "run", run)
    old_umask = os.umask(0o022)
    try:
        ok, _ = wa.ensure_bridge_deps()
    finally:
        os.umask(old_umask)
    assert ok and len(calls) == 1
    assert seen == {"dir": 0o700, "npmrc": 0o600}


def test_a_staging_leftover_that_cannot_be_removed_does_not_block_the_install(bridge, monkeypatch):
    """A Windows scanner holding a file keeps rmtree(ignore_errors=True) from removing an old
    staging folder. MUTATION: stage into one fixed name - FileExistsError, the install never
    runs, red."""
    node_dir = bridge.make(_BEHIND)
    (node_dir / ".deps-staging").mkdir()
    real_remove = wa._remove_tree
    monkeypatch.setattr(wa, "_remove_tree", lambda p: None if p.name.startswith(".deps-staging") else real_remove(p))
    calls = _npm(monkeypatch)
    ok, msg = wa.ensure_bridge_deps()
    assert (ok, msg) == (True, "WhatsApp bridge dependencies installed (Baileys 7.3.1)")
    assert len(calls) == 1 and _staged(node_dir, calls[0][1])
    assert _disk(node_dir, "node_modules/follow-redirects") == "1.16.2"


def test_a_staging_folder_that_cannot_be_made_is_named_honestly(bridge, monkeypatch):
    """mkdtemp failing (disk full, permissions) creates no folder, so the message names the
    place it tried, not a staging path that never existed. A real mkdtemp error carries the
    random name it tried as its filename. str(err) is compared, not the raw path: str(OSError)
    renders the filename with repr(), which doubles a Windows path's backslashes. MUTATION:
    name the fixed legacy path - red; format the error with {e} - the filename shows, red;
    log the reason alone (describe_error) - red."""
    node_dir = bridge.make(_BEHIND)
    monkeypatch.setattr(node_runtime, "find", lambda name, **k: "/usr/bin/npm" if name == "npm" else None)
    _no_npm(monkeypatch)
    tried = str(node_dir / ".deps-staging-ab12cd34")
    err = OSError(28, "No space left on device", tried)
    monkeypatch.setattr(wa.tempfile, "mkdtemp", lambda **k: (_ for _ in ()).throw(err))
    ok, msg = wa.ensure_bridge_deps()
    assert ok and f"could not prepare a staging folder in {node_dir}: {os.strerror(28)}." in msg
    assert ".deps-staging" not in msg and "ab12cd34" not in msg
    assert any(str(err) in line for line in bridge.logged), "the full error stays in whatsapp_qr.log"
    assert _disk(node_dir, "node_modules/follow-redirects") == "1.16.0"


def test_npm_output_is_not_quoted_back(bridge, monkeypatch, caplog):
    """npm's output names its working folder (the .deps-staging-* folder), its own install
    path and the debug log in the service account's npm cache, and the message reaches every
    signed-in account through the QR flow. Only npm's error code goes back; the output goes to
    the server log and whatsapp_qr.log. MUTATION: return the stderr tail as before - red."""
    node_dir = bridge.make(_BEHIND)
    monkeypatch.setattr(node_runtime, "find", lambda name, **k: "/usr/bin/npm" if name == "npm" else None)
    cache_log = "/home/user/.npm/_logs/2026-01-02T03_04_05_678Z-debug-0.log"

    def run(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr=(
            "npm error code ECONNREFUSED\n"
            f"npm error path {kwargs['cwd']}{os.sep}node_modules\n"
            "npm error     at ClientRequest (/usr/lib/node_modules/npm/lib/index.js:130:14)\n"
            f"npm error A complete log of this run can be found in: {cache_log}\n"))

    monkeypatch.setattr(wa.subprocess, "run", run)
    with caplog.at_level("ERROR", logger="vaf.api.whatsapp_bridge"):
        ok, msg = wa.ensure_bridge_deps()
    assert ok and ("reinstall failed: npm exited with code 1 (ECONNREFUSED); its output is in the "
                   "WhatsApp log.") in msg
    for leak in (".deps-staging", "_logs", "/home/user", "/usr/lib/node_modules"):
        assert leak not in msg, leak
    assert any(cache_log in line and ".deps-staging-" in line for line in bridge.logged)
    assert cache_log in caplog.text


@pytest.mark.parametrize("output, shown", [
    ("npm error code EAI_AGAIN\nnpm error syscall getaddrinfo\n", " (EAI_AGAIN)"),
    ("npm ERR! code ERR_SOCKET_TIMEOUT\r\nnpm ERR! network\r\n", " (ERR_SOCKET_TIMEOUT)"),
    ("npm error code E/home/user/x\n", ""),
    ("npm error code EACCES /home/user/.npm\n", ""),
    ("npm error code EACCES: /home/user/.npm\n", ""),
    ("npm error errno -13 code EACCES\n", ""),
    ("npm error code 1\nnpm error path /home/user/x\nnpm error code EVIL_X\n", ""),
    ("npm error code E/home/user/x\nnpm error code EVIL_X\n", ""),
    ("npm error code 1\r\nnpm ERR! code EINTEGRITY\r\n", ""),
    ("gyp code EVIL_X\nnpm error code ENOTFOUND\nnpm error code EVIL_X\n", " (ENOTFOUND)"),
])
def test_only_a_bare_npm_error_code_reaches_the_message(output, shown):
    """The first code line is npm's own and is read strictly: letters, digits and "_" after "E",
    nothing else on the line. A failed script's output follows it and can hold such lines too.
    MUTATION: capture (\\S+) - the path-shaped codes show, red; drop "_" from the class -
    EAI_AGAIN and ERR_SOCKET_TIMEOUT are lost, red; search the whole output - EVIL_X, red."""
    msg = wa._npm_failure(1, output)
    assert msg == f"npm exited with code 1{shown}; its output is in the WhatsApp log"
    assert "/home" not in msg


def test_only_the_first_code_line_counts_on_drawn_output():
    """Oracle: every line in turn, the first that starts like a code line decides. `VAF_FUZZ_DRAWS`
    raises the draw count, `VAF_FUZZ_SEED` changes the seed. MUTATION: search the whole output,
    or take the last code line - red."""
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
    rng = random.Random(int(os.environ.get("VAF_FUZZ_SEED", "550")))
    codes = ["ENOTFOUND", "EINTEGRITY", "EVIL_X", "1", "E", "E/home/user/x", "EACCES /home/user", "E" + "A" * 31,
             "EACCES\t ", "eacces", ""]
    for n in range(draws):
        lines = []
        for _ in range(rng.randrange(7)):
            kind = rng.randrange(4)
            head = rng.choice(["npm error code ", "npm ERR! code "])
            lines.append([head, head, " " + head, "npm error path /home/user/"][kind] + rng.choice(codes))
        end = rng.choice(["\n", "\r\n"])
        msg = wa._npm_failure(1, end.join(lines) + rng.choice(["", end]))
        own = ""
        for line in lines:
            if line[:15] in ("npm error code ", "npm ERR! code ") or line[:14] == "npm ERR! code ":
                own = line.split(" code ", 1)[1].rstrip(" \t")
                break
        bare = len(own) in range(2, 32) and own[0] == "E" and all(c in string.ascii_uppercase + string.digits + "_"
                                                                 for c in own)
        assert ("EINTEGRITY" in msg) == (own == "EINTEGRITY"), (n, lines, msg)
        if own != "EINTEGRITY":
            assert msg.startswith(f"npm exited with code 1{f' ({own})' if bare else ''};"), (n, lines, msg)
        assert "/home" not in msg, (n, lines, msg)


def test_a_failed_install_leaves_its_detail_with_debug_logging_off(tmp_path, monkeypatch):
    """The message names the WhatsApp log, so the detail is there whatever the switch says;
    the other [deps] notes stay behind it. MUTATION: drop `always=True` from the FAILED line - no
    file, red; set it for every note - red."""
    node_dir = _bridge_tree(tmp_path, _BEHIND)
    monkeypatch.setattr(wa, "_wa_bridge_path", lambda: node_dir / "wa-bridge.js")
    for name, value in (("_failed_reinstall_lock", ""), ("_bridge_thread", None), ("_spawned_nodes", []),
                        ("_deps_notes", set())):
        monkeypatch.setattr(wa, name, value)
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr("vaf.core.log_helper.is_debug_logging_enabled", lambda: False)
    _npm(monkeypatch, rc=1)
    ok, msg = wa.ensure_bridge_deps()
    assert ok and "its output is in the WhatsApp log" in msg
    (log,) = (tmp_path / "logs").glob("whatsapp_qr_*.log")
    text = log.read_text(encoding="utf-8")
    assert "[deps] FAILED npm error code ENOTFOUND\nnpm error registry" in text
    assert text.count("[deps]") == 1


def test_npm_output_that_is_not_utf8_still_returns_a_message(bridge, monkeypatch):
    """npm echoes registry text, and a Windows host decodes in its own code page: strict
    decoding raised UnicodeDecodeError out of ensure_bridge_deps, ended the QR worker and left
    the staging folder. MUTATION: drop encoding/errors from the run kwargs - red."""
    node_dir = bridge.make(_BEHIND)
    monkeypatch.setattr(node_runtime, "find", lambda name, **k: "/usr/bin/npm" if name == "npm" else None)
    real_run = wa.subprocess.run

    def run(cmd, **kwargs):
        script = "import sys; sys.stderr.buffer.write(b'npm error code E404\\n\\xff\\xfe body\\n'); sys.exit(1)"
        return real_run([sys.executable, "-c", script], **kwargs)

    monkeypatch.setattr(wa.subprocess, "run", run)
    ok, msg = wa.ensure_bridge_deps()
    assert ok and "reinstall failed: npm exited with code 1 (E404)" in msg
    assert _leftovers(node_dir) == []


def test_missing_npm_binary_says_to_install_node(bridge, monkeypatch):
    """npm found once and gone at the run (or a dangling link): the reason is the missing
    program, not "No such file or directory". MUTATION: drop the FileNotFoundError branch -
    the generic OSError text, red."""
    bridge.make(_BEHIND)
    monkeypatch.setattr(node_runtime, "find", lambda name, **k: "/opt/node-x/bin/npm" if name == "npm" else None)

    def run(cmd, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "/opt/node-x/bin/npm")

    monkeypatch.setattr(wa.subprocess, "run", run)
    ok, msg = wa.ensure_bridge_deps()
    assert ok and "reinstall failed: npm was not found; install Node.js 20 or newer with npm." in msg
    assert "/opt/node-x" not in msg
    assert any("/opt/node-x/bin/npm" in line for line in bridge.logged)


def test_npm_that_finishes_without_baileys_says_so(bridge, monkeypatch):
    """A zero exit without Baileys in the tree is no npm error to quote. MUTATION: treat it as
    a failed exit - "exited with code 0", red."""
    bridge.make({})
    _npm(monkeypatch, writes={})
    ok, msg = wa.ensure_bridge_deps()
    assert not ok and "install failed: npm finished, but Baileys is not among the installed packages." in msg
    # Without a network an install by hand fails as well, so that is not the first advice.
    assert msg.index("Check the network connection, then start WhatsApp again.") < msg.index("`npm ci --omit=dev`")


def test_npm_that_cannot_be_started_is_told_by_its_reason(bridge, monkeypatch):
    """An OSError from starting npm quotes the binary's path. MUTATION: str(e) - red."""
    node_dir = bridge.make(_BEHIND)
    monkeypatch.setattr(node_runtime, "find", lambda name, **k: "/opt/node-x/bin/npm" if name == "npm" else None)

    def run(cmd, **kwargs):
        raise PermissionError(13, "Permission denied", "/opt/node-x/bin/npm")

    monkeypatch.setattr(wa.subprocess, "run", run)
    ok, msg = wa.ensure_bridge_deps()
    assert ok and f"reinstall failed: npm could not be run: {os.strerror(13)}." in msg
    assert "/opt/node-x" not in msg
    assert any("/opt/node-x/bin/npm" in line for line in bridge.logged)
    assert _disk(node_dir, "node_modules/follow-redirects") == "1.16.0"


def test_npm_that_times_out_names_the_seconds(bridge, monkeypatch):
    """TimeoutExpired's text is the command line, npm's path in it. MUTATION: str(e) - red."""
    bridge.make(_BEHIND)
    monkeypatch.setattr(node_runtime, "find", lambda name, **k: "/opt/node-x/bin/npm" if name == "npm" else None)

    def run(cmd, **kwargs):
        raise wa.subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(wa.subprocess, "run", run)
    ok, msg = wa.ensure_bridge_deps(timeout=600.0)
    assert ok and "reinstall failed: npm did not finish within 600 seconds." in msg
    assert "/opt/node-x" not in msg
    assert any("/opt/node-x/bin/npm" in line for line in bridge.logged)


def test_a_kept_tree_is_logged_once_per_lockfile(bridge, monkeypatch):
    """A deferred or held reinstall leaves a trace in whatsapp_qr.log, but the reconnect
    worker's restarts do not repeat it. MUTATION: no log line - red; a line per call - red."""
    node_dir = bridge.make(_BEHIND)
    monkeypatch.setattr(wa, "_bridge_thread", SimpleNamespace(is_alive=lambda: True))
    _no_npm(monkeypatch)
    wa.ensure_bridge_deps()
    wa.ensure_bridge_deps()
    assert sum("next bridge start" in line for line in bridge.logged) == 1
    (node_dir / "package-lock.json").write_text(json.dumps(
        {"lockfileVersion": 3, "packages": {"": {"name": "x"}, **_LOCK}}, indent=2), encoding="utf-8")
    wa.ensure_bridge_deps()
    assert sum("next bridge start" in line for line in bridge.logged) == 2


def test_interrupted_swap_is_recovered_without_npm(bridge, monkeypatch):
    """A process killed between the two renames leaves node_modules in .deps-previous.
    MUTATION: drop the recovery - the tree reads as missing and npm runs, red."""
    node_dir = bridge.make(_IN_SYNC)
    os.replace(node_dir / "node_modules", node_dir / ".deps-previous")
    (node_dir / ".deps-staging" / "node_modules").mkdir(parents=True)
    (node_dir / ".deps-staging-k3j9x1" / "node_modules").mkdir(parents=True)
    _no_npm(monkeypatch)
    ok, msg = wa.ensure_bridge_deps()
    assert (ok, msg) == (True, "WhatsApp bridge dependencies present (Baileys 7.3.1)")
    assert _leftovers(node_dir) == []
    assert {k: _disk(node_dir, k) for k in _IN_SYNC} == _IN_SYNC


@pytest.mark.parametrize("running", ["bridge-thread", "qr-node"])
def test_running_bridge_defers_the_reinstall(bridge, monkeypatch, running):
    """The QR login calls the funnel while the bridge, or another account's QR Node, runs from
    the tree; it is not swapped under them. MUTATION: drop the check - npm runs, red."""
    node_dir = bridge.make(_BEHIND)
    if running == "bridge-thread":
        monkeypatch.setattr(wa, "_bridge_thread", SimpleNamespace(is_alive=lambda: True))
    else:
        monkeypatch.setattr(wa, "_spawned_nodes", [SimpleNamespace(poll=lambda: None)])
    _no_npm(monkeypatch)
    ok, msg = wa.ensure_bridge_deps()
    assert ok and "next bridge start" in msg and "follow-redirects 1.16.0 -> 1.16.2" in msg and msg.isascii()
    assert _disk(node_dir, "node_modules/follow-redirects") == "1.16.0"


def test_a_node_that_has_exited_does_not_defer_the_reinstall(bridge, monkeypatch):
    """MUTATION: count every Node ever spawned - a finished QR link defers forever, red."""
    node_dir = bridge.make(_BEHIND)
    monkeypatch.setattr(wa, "_spawned_nodes", [SimpleNamespace(poll=lambda: 0)])
    calls = _npm(monkeypatch)
    ok, _ = wa.ensure_bridge_deps()
    assert ok and len(calls) == 1 and wa._spawned_nodes == []
    assert _disk(node_dir, "node_modules/follow-redirects") == "1.16.2"


def test_a_drift_npm_cannot_close_is_logged(bridge, monkeypatch, caplog):
    """A persistent false drift would cost an install at every start; the recheck says so."""
    bridge.make(_BEHIND)
    _npm(monkeypatch, writes={**_IN_SYNC, "node_modules/follow-redirects": "1.16.1"})
    with caplog.at_level("WARNING", logger=wa.logger.name):
        ok, _ = wa.ensure_bridge_deps()
    assert ok
    assert any("still differ" in r.getMessage() and "1.16.1 -> 1.16.2" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("case", ["no-tree", "usable-tree", "usable-not-writable"])
def test_bridge_deps_without_npm_say_so(bridge, monkeypatch, case):
    """MUTATION: answer False whenever npm is missing - a working bridge goes down, red."""
    node_dir = bridge.make(None if case == "no-tree" else _BEHIND)
    if case == "usable-not-writable":
        _npm(monkeypatch)
        monkeypatch.setattr(wa.os, "access", lambda *a, **k: False)
    else:
        monkeypatch.setattr(node_runtime, "find", lambda name, **k: None)
    ok, msg = wa.ensure_bridge_deps()
    assert msg.isascii()
    if case == "no-tree":
        assert not ok and "npm not found" in msg
        return
    assert ok and "follow-redirects 1.16.0 -> 1.16.2" in msg
    reason, remedy = (("npm not found", "install a current Node.js") if case == "usable-tree"
                      else ("not writable", "npm ci --omit=dev"))
    assert reason in msg and remedy in msg
    assert _disk(node_dir, "node_modules/follow-redirects") == "1.16.0"


_OTHER_MAJOR = {**_IN_SYNC, "node_modules/@whiskeysockets/baileys": "6.7.24"}


@pytest.mark.parametrize("case", ["running", "no-npm", "not-writable", "install-fails"])
def test_a_tree_of_another_major_is_never_kept(bridge, monkeypatch, case):
    """The script speaks the lockfile's Baileys and stores a login in its form, so in every case
    that keeps a tree of the same major the call fails here and says why. MUTATION: drop the
    major comparison - every row is red."""
    node_dir = bridge.make(_OTHER_MAJOR)
    calls = _npm(monkeypatch, rc=1)
    if case == "running":
        monkeypatch.setattr(wa, "_bridge_thread", SimpleNamespace(is_alive=lambda: True))
    elif case == "no-npm":
        monkeypatch.setattr(node_runtime, "find", lambda name, **k: None)
    elif case == "not-writable":
        monkeypatch.setattr(wa.os, "access", lambda *a, **k: False)
    ok, msg = wa.ensure_bridge_deps()
    assert not ok and msg.startswith("WhatsApp stays off: Baileys 6.7.24 is installed, and this VAF needs Baileys 7.3.1. ")
    assert msg.isascii() and {"running": "restart VAF", "no-npm": "npm not found", "not-writable": "is not writable",
                              "install-fails": "ENOTFOUND"}[case] in msg
    assert any("6.7.24 is installed" in line for line in bridge.logged)
    assert len(calls) == (1 if case == "install-fails" else 0)
    assert _disk(node_dir, "node_modules/@whiskeysockets/baileys") == "6.7.24"
    if case == "install-fails":
        # No working bridge is spared by waiting: the next start tries again, and says the same.
        assert wa.ensure_bridge_deps() == (False, msg) and len(calls) == 2


def test_a_tree_of_another_major_is_replaced(bridge, monkeypatch):
    node_dir = bridge.make(_OTHER_MAJOR)
    calls = _npm(monkeypatch)
    assert wa.ensure_bridge_deps() == (True, "WhatsApp bridge dependencies installed (Baileys 7.3.1)")
    assert len(calls) == 1 and _disk(node_dir, "node_modules/@whiskeysockets/baileys") == "7.3.1"


@pytest.mark.parametrize("lock", ["{", "{}", '{"packages": {"node_modules/@whiskeysockets/baileys": null}}'])
def test_a_lockfile_that_names_no_baileys_judges_no_tree(bridge, monkeypatch, lock):
    """The script itself still refuses another major (tests/test_whatsapp_bridge_node.py).
    MUTATION: an unknown wanted version counts as another major - red."""
    node_dir = bridge.make(_OTHER_MAJOR)
    _npm(monkeypatch, rc=1)
    (node_dir / "package-lock.json").write_text(lock, encoding="utf-8")
    ok, msg = wa.ensure_bridge_deps()
    assert ok and "stays off" not in msg


def test_drift_summary_names_three_and_counts_the_rest():
    d = node_runtime.NpmDrift
    out = wa._drift_summary([d("node_modules/a", "1.0.0", "1.1.0"), d("node_modules/b", "", "2.0.0"),
                             d("node_modules/c/node_modules/e", "3.0.0", ""), d("node_modules/f", "1", "2")])
    assert out == ("4 packages differ from the lockfile: a 1.0.0 -> 1.1.0, b missing -> 2.0.0, "
                   "c/node_modules/e 3.0.0 not in the lockfile, and 1 more")
    assert wa._drift_summary([d("node_modules/a", "1", "2")]) == "1 package differs from the lockfile: a 1 -> 2"


@pytest.mark.parametrize("drift,level", [([node_runtime.NpmDrift("node_modules/a", "1", "2")], "warning"), ([], "info")])
def test_update_warns_when_the_bridge_is_still_behind(tmp_path, monkeypatch, drift, level):
    """The funnel keeps a working tree when the reinstall fails and answers ok; `vaf update`
    must not report that as done. MUTATION: always UI.info on ok - red."""
    from vaf.cli.cmd import update as upd
    shown = []
    monkeypatch.setattr(wa, "ensure_bridge_deps", lambda: (True, "the message"))
    monkeypatch.setattr(wa, "bridge_deps_drift", lambda: drift)
    monkeypatch.setattr(upd.UI, "warning", lambda m, *a, **k: shown.append(("warning", m)))
    monkeypatch.setattr(upd.UI, "info", lambda m, *a, **k: shown.append(("info", m)))
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))
    upd._install_bridge_deps()
    # The notes of a kept tree are debug-gated in the bridge; the log the last line names has
    # the reason all the same. MUTATION: no write of its own in the update - red.
    (log,) = (tmp_path / "logs").glob("whatsapp_qr_*.log") if drift else (None,)
    assert shown == [(level, "the message")] + ([("info", f"Details: {log}")] if drift else [])
    assert not drift or "[deps] vaf update: the message" in log.read_text(encoding="utf-8")


def test_conversation_pane_reads_the_message_store_not_the_agent_session(isolated):
    """A chat that came in through the history sync has messages in the store and no
    agent session at all; the pane must show the store, oldest first, both directions."""
    import asyncio
    from vaf.api import whatsapp_routes as routes
    store.append_message("alice", "+491700000042", "hello there", direction="in", user_scope_id=SCOPE, ts=100.0)
    store.append_message("alice", "+491700000042", "hi, how can I help?", direction="out", user_scope_id=SCOPE, ts=200.0)
    request = SimpleNamespace(state=SimpleNamespace(user={"user_scope_id": SCOPE, "username": "alice"}))
    out = asyncio.run(routes.get_whatsapp_chat_messages(request, chat_id="+491700000042"))
    assert [(m["role"], m["content"]) for m in out["messages"]] == [("user", "hello there"), ("assistant", "hi, how can I help?")]
    assert out["session_id"] == "whatsapp_alice_491700000042"
    assert "user_turn_count" not in out and "compaction_interval" not in out
    assert asyncio.run(routes.get_whatsapp_chat_messages(request, chat_id="+491700000099"))["messages"] == []


def test_learning_counter_travels_only_for_the_owners_answered_chat(isolated):
    """The pane's counter travels for the owner's own registered number while inbound
    messages reach the agent. A contact chat the agent answers learns into its own
    namespace, whose visible surface is the chat node on the Memory page, not this
    counter; a read-only chat learns nowhere."""
    import asyncio
    from vaf.api import whatsapp_routes as routes
    isolated["whatsapp_config"]["whitelist"] = [{"phone_number": "+491700000001", "vaf_username": "alice", "user_scope_id": SCOPE}]
    request = SimpleNamespace(state=SimpleNamespace(user={"user_scope_id": SCOPE, "username": "alice"}))
    owner = asyncio.run(routes.get_whatsapp_chat_messages(request, chat_id="+491700000001"))
    assert owner["user_turn_count"] == 0 and owner["compaction_interval"] == 15 and owner["last_compaction_at_turn"] == 0
    stranger = asyncio.run(routes.get_whatsapp_chat_messages(request, chat_id="+491700000042"))
    assert "compaction_interval" not in stranger
    isolated["whatsapp_config"]["inbound_to_agent"] = False
    silent = asyncio.run(routes.get_whatsapp_chat_messages(request, chat_id="+491700000001"))
    assert "compaction_interval" not in silent


def test_oldest_message_is_the_cursor_for_an_on_demand_history_fetch(isolated):
    store.append_message("alice", "+491700000042", "newest", direction="in", user_scope_id=SCOPE, ts=300.0, message_id="C")
    store.append_message("alice", "+491700000042", "oldest real", direction="out", user_scope_id=SCOPE, ts=100.0, message_id="A")
    store.append_message("alice", "+491700000042", "no id, even older", direction="in", user_scope_id=SCOPE, ts=50.0)  # fallback key
    row = store.oldest_message("alice", "+491700000042", user_scope_id=SCOPE)
    assert (row["message_id"], row["direction"], row["ts"]) == ("A", "out", 100.0)   # the id-less row is skipped
    assert store.oldest_message("alice", "+491700000099", user_scope_id=SCOPE) is None


@pytest.mark.parametrize("oldest_under", ["the LID", "the number", "the LID alone"])
def test_the_cursor_is_found_under_every_address_of_the_chat(isolated, monkeypatch, oldest_under):
    """A person's rows sit under the number and under the LID. The request names the chat the
    oldest one was sent in. MUTATION: look under the asked key alone - red; ask in the number's
    chat for the LID's message - red."""
    import io
    lid, number = "123456789012345@lid", "+491700000042"
    isolated["whatsapp_config"]["lid_to_e164"] = {lid: number}
    lid_ts = 200.0 if oldest_under == "the number" else 100.0
    store.append_message("alice", lid, "a", direction="in", user_scope_id=SCOPE, ts=lid_ts, message_id="L")
    if oldest_under != "the LID alone":
        store.append_message("alice", number, "b", direction="in", user_scope_id=SCOPE, ts=150.0, message_id="N")
    written = io.StringIO()
    monkeypatch.setattr(wa, "_processes", {"alice": SimpleNamespace(stdin=written, poll=lambda: None)})
    wa.fetch_older_messages("alice", "491700000042@s.whatsapp.net", number, SCOPE, wait_timeout=0.05)
    cmd = json.loads(written.getvalue())
    assert (cmd["oldestId"], cmd["jid"]) == (("N", "491700000042@s.whatsapp.net") if oldest_under == "the number"
                                             else ("L", lid))


@pytest.mark.parametrize("sent_under, direction, asked", [
    ("123456789012345@lid", "in", "123456789012345@lid"),
    ("123456789012345:3@hosted.lid", "in", "123456789012345@lid"),
    ("491700000042@s.whatsapp.net", "in", "491700000042@s.whatsapp.net"),
    ("", "in", "newest"), ("owner", "out", "newest"), ("123456789012345@lid", "out", "newest")])
def test_the_phone_is_asked_under_the_address_the_message_was_sent_under(isolated, monkeypatch, sent_under, direction, asked):
    """All rows sit under the number; an inbound one says which address it came from. Both
    requests that name a message by its id: older messages, and the names pass. MUTATION: always
    the address a send goes to - red; believe an outbound row's label - red."""
    import io
    number = "+491700000042"
    isolated["whatsapp_config"]["lid_to_e164"] = {"999456789012345@lid": number}
    newest = "999456789012345@lid"
    store.append_message("alice", number, "a", direction=direction, sender_jid=sent_under,
                         user_scope_id=SCOPE, ts=100.0, message_id="A")
    written = io.StringIO()
    monkeypatch.setattr(wa, "_processes", {"alice": SimpleNamespace(stdin=written, poll=lambda: None)})
    monkeypatch.setattr(wa, "NAMES_PASS_INTERVAL", 0)
    wa.fetch_older_messages("alice", newest, number, SCOPE, wait_timeout=0.05)
    assert wa._fetch_names_per_chat("alice", SCOPE) == 1
    commands = [json.loads(line) for line in written.getvalue().splitlines()]
    assert [(c["oldestId"], c["jid"]) for c in commands] == [("A", newest if asked == "newest" else asked)] * 2


def test_fetch_older_messages_asks_the_node_and_waits_for_the_store_to_grow(isolated, monkeypatch):
    """The command carries the oldest stored key; success is measured on the store, because the
    phone answers through the ordinary history batch, not through the command's result."""
    import io
    store.append_message("alice", "+491700000042", "oldest", direction="out", user_scope_id=SCOPE, ts=100.0, message_id="A")
    written = io.StringIO()
    fake_proc = SimpleNamespace(stdin=written, poll=lambda: None)
    monkeypatch.setattr(wa, "_processes", {"alice": fake_proc})

    def on_write(orig_write):
        def _w(s):
            r = orig_write(s)
            cmd = json.loads(s)
            # The Node acknowledges, then the phone's batch lands in the store.
            wa._dispatch_bridge_event("alice", SCOPE, "fetch_history_result", {"req_id": cmd["req_id"], "success": True})
            store.append_message("alice", "+491700000042", "older one", direction="in", user_scope_id=SCOPE, ts=10.0, message_id="Z")
            return r
        return _w
    written.write = on_write(written.write)

    out = wa.fetch_older_messages("alice", "491700000042@s.whatsapp.net", "+491700000042", SCOPE, count=50, wait_timeout=3.0)
    assert out["ok"] and out["stored_before"] == 1 and out["stored_after"] == 2
    cmd = json.loads(written.getvalue().strip().splitlines()[-1])
    assert cmd["cmd"] == "fetchHistory" and cmd["jid"] == "491700000042@s.whatsapp.net"
    assert (cmd["oldestId"], cmd["oldestFromMe"], cmd["oldestTs"], cmd["count"]) == ("A", True, 100.0, 50)


def test_fetch_older_messages_reports_a_refusal_instead_of_waiting(isolated, monkeypatch):
    import io
    store.append_message("alice", "+491700000042", "oldest", direction="out", user_scope_id=SCOPE, ts=100.0, message_id="A")  # the cursor
    written = io.StringIO()
    fake_proc = SimpleNamespace(stdin=written, poll=lambda: None)
    monkeypatch.setattr(wa, "_processes", {"alice": fake_proc})
    orig = written.write
    def _w(s):
        r = orig(s)
        wa._dispatch_bridge_event("alice", SCOPE, "fetch_history_result", {"req_id": json.loads(s)["req_id"], "success": False, "error": "WhatsApp not connected"})
        return r
    written.write = _w
    out = wa.fetch_older_messages("alice", "491700000042@s.whatsapp.net", "+491700000042", SCOPE, wait_timeout=3.0)
    assert not out["ok"] and "not connected" in out["error"]


def test_inbound_message_stores_the_name_whatsapp_shows(isolated, monkeypatch):
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: (["+491700000009"], ["+491700000009"]))
    monkeypatch.setattr(wa, "save_whatsapp_chat_jid", lambda *a: None)
    _dispatch("alice", "491700000009@s.whatsapp.net", body="hi", pushName="Alice Example")
    rows = store.list_chats_from_store("alice", user_scope_id=SCOPE)
    assert rows and rows[0]["chat_id"] == "+491700000009" and rows[0]["chat_name"] == "Alice Example"


def test_avatar_is_fetched_once_and_cached_in_both_directions(isolated, monkeypatch):
    import base64, io
    written = io.StringIO()
    fake_proc = SimpleNamespace(stdin=written, poll=lambda: None)
    monkeypatch.setattr(wa, "_processes", {"alice": fake_proc})
    answers = {"491700000009@s.whatsapp.net": {"success": True, "found": True, "mime": "image/jpeg", "b64": base64.b64encode(b"JPEGDATA").decode()},
               "491700000005@s.whatsapp.net": {"success": True, "found": False}}
    asked = []
    orig = written.write
    def _w(s):
        r = orig(s)
        cmd = json.loads(s)
        asked.append(cmd["jid"])
        wa._dispatch_bridge_event("alice", SCOPE, "avatar", {"req_id": cmd["req_id"], **answers[cmd["jid"]]})
        return r
    written.write = _w
    assert wa.get_avatar("alice", "491700000009@s.whatsapp.net", wait_timeout=2.0, user_scope_id=SCOPE) == (b"JPEGDATA", "image/jpeg")
    assert wa.get_avatar("alice", "491700000009@s.whatsapp.net", wait_timeout=2.0, user_scope_id=SCOPE) == (b"JPEGDATA", "image/jpeg")   # disk cache
    assert wa.get_avatar("alice", "491700000005@s.whatsapp.net", wait_timeout=2.0, user_scope_id=SCOPE) is None
    assert wa.get_avatar("alice", "491700000005@s.whatsapp.net", wait_timeout=2.0, user_scope_id=SCOPE) is None                          # negative cache
    assert asked == ["491700000009@s.whatsapp.net", "491700000005@s.whatsapp.net"]
    cache = wa.avatar_cache_dir("alice")
    assert (cache / "491700000009.jpg").is_file() and (cache / "491700000005.none").is_file()
    assert cache.parent == Config.APP_DIR / "users" / "alice"                        # per user, beside the credentials


# ── the contact book learns from the channel ─────────────────────────────────

def test_channel_sync_creates_named_people_and_links_known_numbers_without_touching_trust(isolated):
    from vaf.core import contacts_store as cs
    bob = cs.create_contact("Bob Builder", "alice", user_scope_id=SCOPE, whatsapp_phone="0170 1234567", allow_as_assistant_user=True)
    numbered = cs.create_contact("+49 171 7654321", "alice", user_scope_id=SCOPE, whatsapp_phone="+491717654321")
    result = cs.sync_channel_contacts("whatsapp", [
        {"endpoint": "+491701234567", "display_name": "Bobby (WA)", "last_seen_ts": 1000.0},   # known: Bob keeps his name
        {"endpoint": "+491717654321", "display_name": "Carla Client", "last_seen_ts": 2000.0},  # known by number only: gets the name
        {"endpoint": "+491700000042", "display_name": "Dana New", "last_seen_ts": 3000.0},      # unknown: created
        {"endpoint": "+491700000043", "display_name": "", "last_seen_ts": 4000.0},              # number only: not a contact
        {"endpoint": "+491700000044", "display_name": "+49 170 0000044"},                       # a number posing as a name
    ], "alice", user_scope_id=SCOPE)
    assert result == {"created": 1, "linked": 2, "skipped": 2}
    all_contacts = {c["name"]: c for c in cs.list_contacts("alice", user_scope_id=SCOPE)}
    assert set(all_contacts) == {"Bob Builder", "Carla Client", "Dana New"}
    assert all_contacts["Bob Builder"]["allow_as_assistant_user"] is True            # trust untouched
    assert all_contacts["Bob Builder"]["links"]["whatsapp"]["display_name"] == "Bobby (WA)"
    assert all_contacts["Carla Client"]["id"] == numbered["id"]                       # renamed in place, not duplicated
    assert all_contacts["Dana New"]["allow_as_assistant_user"] is False              # created without trust
    assert all_contacts["Dana New"]["channels"] == [{"type": "whatsapp", "value": "+491700000042"}]
    assert cs.find_contact_by_phone("+491700000042", "alice", user_scope_id=SCOPE)["id"] == all_contacts["Dana New"]["id"]
    # A second round with nothing new writes nothing and creates nothing.
    again = cs.sync_channel_contacts("whatsapp", [{"endpoint": "+491700000042", "display_name": "Dana New", "last_seen_ts": 3000.0}], "alice", user_scope_id=SCOPE)
    assert again == {"created": 0, "linked": 0, "skipped": 0}
    assert len(cs.list_contacts("alice", user_scope_id=SCOPE)) == 3


def test_chat_list_feeds_the_contact_book_but_groups_newsletters_and_bare_numbers_do_not(isolated, monkeypatch):
    from vaf.core import contacts_store as cs
    monkeypatch.setattr(wa, "_contact_sync_last", {})
    chats = [
        {"jid": "491700000042@s.whatsapp.net", "name": "Dana New", "phone": "+491700000042", "is_group": False, "last_ts": 5},
        {"jid": "491700000043@s.whatsapp.net", "name": "+491700000043", "phone": "+491700000043", "is_group": False, "last_ts": 5},
        {"jid": "120363000000000000@g.us", "name": "Family group", "phone": "120363000000000000@g.us", "is_group": True, "last_ts": 5},
        {"jid": "120363000000000001@newsletter", "name": "Daily news", "phone": "120363000000000001@newsletter", "is_group": False, "last_ts": 5},
        {"jid": "225790843207825@lid", "name": "Someone", "phone": "225790843207825@lid", "is_group": False, "last_ts": 5},
    ]
    wa._dispatch_bridge_event("alice", SCOPE, "chats", {"chats": chats})
    names = sorted(c["name"] for c in cs.list_contacts("alice", user_scope_id=SCOPE))
    assert names == ["Dana New"]
    # Throttled: the same list a second later does not even hit the store.
    calls = []
    monkeypatch.setattr(cs, "sync_channel_contacts", lambda *a, **k: calls.append(1) or {"created": 0, "linked": 0, "skipped": 0})
    wa._dispatch_bridge_event("alice", SCOPE, "chats", {"chats": chats})
    assert calls == []


def test_avatar_lookups_skip_newsletters_and_remember_whatsapps_refusals(isolated, monkeypatch):
    import io
    written = io.StringIO()
    fake_proc = SimpleNamespace(stdin=written, poll=lambda: None)
    monkeypatch.setattr(wa, "_processes", {"alice": fake_proc})
    asked = []
    orig = written.write
    def _w(s):
        r = orig(s)
        cmd = json.loads(s)
        asked.append(cmd["jid"])
        wa._dispatch_bridge_event("alice", SCOPE, "avatar", {"req_id": cmd["req_id"], "success": False, "error": "item-not-found"})
        return r
    written.write = _w
    # Newsletters, groups and the status broadcast are never asked: each such query would
    # hold the one-at-a-time lock for the whole timeout (live: minutes of queue).
    for jid in ("120363000000000001@newsletter", "120363000000000000@g.us", "status@broadcast"):
        assert wa.get_avatar("alice", jid, wait_timeout=1.0, user_scope_id=SCOPE) is None
    assert asked == []
    # WhatsApp's own refusal (item-not-found / not-authorized) is a "no picture", cached
    # like an empty answer, not a transport error to retry on every render.
    assert wa.get_avatar("alice", "491700000009@s.whatsapp.net", wait_timeout=1.0, user_scope_id=SCOPE) is None
    assert wa.get_avatar("alice", "491700000009@s.whatsapp.net", wait_timeout=1.0, user_scope_id=SCOPE) is None
    assert asked == ["491700000009@s.whatsapp.net"]
    assert (wa.avatar_cache_dir("alice") / "491700000009.none").is_file()


def test_resync_contacts_asks_the_node_and_clears_the_sync_throttle(isolated, monkeypatch):
    import io
    written = io.StringIO()
    fake_proc = SimpleNamespace(stdin=written, poll=lambda: None)
    monkeypatch.setattr(wa, "_processes", {"alice": fake_proc})
    monkeypatch.setattr(wa, "_contact_sync_last", {"alice": time.time()})
    orig = written.write
    def _w(s):
        r = orig(s)
        cmd = json.loads(s)
        assert cmd["cmd"] == "resyncContacts"
        wa._dispatch_bridge_event("alice", SCOPE, "resync_contacts_result", {"req_id": cmd["req_id"], "success": True, "names": 12})
        return r
    written.write = _w
    assert wa.resync_contacts("alice", wait_timeout=2.0, user_scope_id=SCOPE) == (True, "")
    assert "alice" not in wa._contact_sync_last


def test_named_numbers_from_the_node_name_the_chats_and_fill_the_contact_book(isolated, monkeypatch):
    from vaf.core import contacts_store as cs
    monkeypatch.setattr(wa, "_contact_names", {})
    wa._dispatch_bridge_event("alice", SCOPE, "contacts", {"contacts": [
        {"jid": "491700000042@s.whatsapp.net", "e164": "+491700000042", "name": "Dana New", "source": "addressbook"},
        {"jid": "491700000043@s.whatsapp.net", "e164": "+491700000043", "name": "", "source": "push"},
    ]})
    assert wa._contact_names["alice"]["491700000042"]["name"] == "Dana New"
    assert "491700000043" not in wa._contact_names["alice"]
    assert [c["name"] for c in cs.list_contacts("alice", user_scope_id=SCOPE)] == ["Dana New"]
    # Without a running bridge the getter answers from the last event.
    monkeypatch.setattr(wa, "is_bridge_running", lambda: False)
    assert wa.get_contact_names("alice", user_scope_id=SCOPE)["491700000042"]["source"] == "addressbook"
    # ...and only to the scope whose process wrote them: a name can pass to a new account.
    assert wa.get_contact_names("alice", user_scope_id="ab12cd34-0000-4000-8000-0000000000b9") == {}


def test_status_updates_and_newsletters_are_not_rejected_senders(isolated, monkeypatch):
    """They are not people who could be paired, so they never reach the ingress decision:
    no REJECT line, no activity row, no stored message."""
    import vaf.core.channel_ingress_policy as policy_mod
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    policy_mod._log_last.clear()
    lines = []
    monkeypatch.setattr("vaf.core.log_helper.log_channel_inbound", lambda ch, msg, always=False: lines.append((ch, msg, always)))
    monkeypatch.setattr("vaf.core.security_events.log_security_event",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("a refused sender is not a security event")))
    for jid in ("status@broadcast", "120363195908196684@newsletter", "123@broadcast"):
        assert _dispatch("alice", jid, body="post") is None
    assert [l for l in lines if "REJECT" in l[1]] == []
    assert store.list_chats_from_store("alice", user_scope_id=SCOPE) == []
    # A real stranger is still rejected and recorded, in the channel's own lane, with the
    # line that survives debug logging being off.
    assert _dispatch("alice", "491700000099@s.whatsapp.net", body="hi") is None
    rejects = [l for l in lines if l[1].startswith("REJECT ") and "reason=not_paired" in l[1]]
    assert len(rejects) == 1 and rejects[0][0] == "whatsapp" and rejects[0][2] is True
    assert "from=491700000099@s.whatsapp.net" in rejects[0][1]
    # The line names the decision the book held about them, so a refusal can be told apart
    # from a veto when somebody asks why a message was not answered.
    assert "access=undecided" in rejects[0][1]
    # A LID no number is known for gets ONE line too, with the hint on it, not a second one.
    assert _dispatch("alice", "12345678901234@lid", body="hi") is None
    lid_lines = [l for l in lines if "12345678901234@lid" in l[1] and "REJECT" in l[1]]
    assert len(lid_lines) == 1 and "unresolved @lid" in lid_lines[0][1] and lid_lines[0][2] is True


def test_whitelist_add_refuses_the_agents_own_number(isolated, monkeypatch):
    import asyncio
    from fastapi import HTTPException
    from vaf.api import whatsapp_routes as routes
    _creds("alice", "491700000001")
    request = SimpleNamespace(state=SimpleNamespace(user={"user_scope_id": SCOPE, "username": "alice"}))
    monkeypatch.setattr(routes, "caller_is_admin", lambda req: False)
    body = routes.WhitelistAddRequest(phone_number="+491700000001")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(routes.add_whitelist_entry(request, body))
    assert exc.value.status_code == 400 and "agent's own" in exc.value.detail
    # The number the user chats from is accepted.
    out = asyncio.run(routes.add_whitelist_entry(request, routes.WhitelistAddRequest(phone_number="+491700000009")))
    assert out["status"] in ("added", "updated")


def test_dashboard_marks_a_number_the_contact_book_already_knows(isolated, monkeypatch):
    """A chat whose number is in the contact book (Front Office flag or not) carries the
    contact id, so the dashboard offers "add as contact" only to a number the book does
    not know yet; the WhatsApp sync creates records without the flag, and those must
    not look new."""
    import asyncio
    from vaf.api import whatsapp_routes as routes
    from vaf.core import contacts_store as cs
    _creds("alice", "491700000001")
    cs.create_contact("Dana New", "alice", user_scope_id=SCOPE, whatsapp_phone="+491700000042")
    monkeypatch.setattr(routes, "caller_is_admin", lambda req: False)
    monkeypatch.setattr(wa, "get_whatsapp_chats", lambda *a, **k: [
        {"jid": "491700000042@s.whatsapp.net", "phone": "+491700000042", "name": "Dana", "last_ts": 10},
        {"jid": "491700000077@s.whatsapp.net", "phone": "+491700000077", "name": "Stranger", "last_ts": 9},
    ])
    monkeypatch.setattr(wa, "is_bridge_running", lambda: False)
    monkeypatch.setattr(wa, "get_connection_status", lambda *a, **k: False)
    monkeypatch.setattr(wa, "get_lid_mappings", lambda *a, **k: [])
    request = SimpleNamespace(state=SimpleNamespace(user={"user_scope_id": SCOPE, "username": "alice"}))
    out = asyncio.run(routes.get_whatsapp_dashboard(request))
    by_id = {s["chat_id"]: s for s in out["sessions"]}
    known, unknown = by_id["+491700000042"], by_id["+491700000077"]
    assert known["contact_id"] and known["contact_name"] == "Dana New" and known["type"] == "unknown"
    assert unknown["contact_id"] is None and unknown["contact_name"] is None


# ── a rejected sender's message is the owner's mail ───────────────────────────

def test_a_rejected_senders_message_is_kept_for_the_owner_but_not_answered(isolated, monkeypatch):
    """The ingress policy decides whether the AGENT reacts, not whether the OWNER may read
    the mail of their own number. Live incident: two contacts wrote, neither had "Can
    reach your assistant", and the dashboard showed nothing at all, because the reject
    path returned before the store. Now the message is stored like any other inbound (the
    dashboard lists the chat as read-only), nothing is queued, and no reply window opens."""
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    activity = []
    monkeypatch.setattr(wa, "_append_chat_activity", lambda chat_id, scope, direction="in": activity.append((chat_id, scope, direction)))
    assert _dispatch("alice", "491700000042@s.whatsapp.net", body="hello?", pushName="Dana") is None
    rows = store.get_chat_messages("alice", "+491700000042", user_scope_id=SCOPE)
    assert [(r["body"], r["direction"], r["message_id"]) for r in rows] == [("hello?", "in", "m1")]
    listed = store.list_chats_from_store("alice", user_scope_id=SCOPE)
    assert listed and listed[0]["chat_id"] == "+491700000042" and listed[0]["chat_name"] == "Dana"
    assert activity == [("+491700000042", SCOPE, "in")]                       # under the phone, with the scope
    assert wa._is_reply_allowed("alice", "491700000042@s.whatsapp.net", SCOPE) is False
    # a resolved @lid lands under the phone number too, never under the bare LID
    assert _dispatch("alice", "173642054922259@lid", body="second", fromE164="+491700000042", messageId="m2") is None
    assert [r["body"] for r in store.get_chat_messages("alice", "+491700000042", user_scope_id=SCOPE)] == ["second", "hello?"]
    # and the tenant boundary holds: another scope sees none of it
    assert store.get_chat_messages("bob", "+491700000042", user_scope_id="66666666-7777-8888-9999-000000000000") == []


def test_the_reply_window_is_not_a_door_on_any_lane(isolated, monkeypatch):
    """The bridge's own copy of the window rule is gone with the door it served: whether the
    agent may answer is `evaluate_ingress`, on both lanes, and the window's timestamp is the
    WhatsApp window's display value (vaf/core/inbox.reply_window_until, one implementation).
    MUTATION: give _is_reply_allowed a window fallback and every assertion here goes red."""
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    monkeypatch.setattr("vaf.core.config.scope_id_for_username", lambda name: SCOPE)
    assert not hasattr(wa, "conversation_open_until") and not hasattr(wa, "_conversation_is_open")
    now = time.time()
    # The agent wrote an hour ago and the person answered: no lane opens for them.
    store.append_message("alice", "+491700000043", "hello", direction="out", user_scope_id=SCOPE, ts=now - 3600)
    store.append_message("alice", "+491700000043", "yes", direction="in", user_scope_id=SCOPE, ts=now - 60)
    assert wa._is_reply_allowed("alice", "491700000043@s.whatsapp.net", SCOPE) is False
    assert _dispatch("alice", "491700000043@s.whatsapp.net", body="and you?") is None
    # The store's own query that the display value is built on is untouched: an inbound
    # inside the window is found, a later one does not shadow it.
    assert store.last_message_ts("alice", "+491700000043", direction="in", user_scope_id=SCOPE,
                                 until_ts=now) == pytest.approx(now - 60)


def test_fetch_older_messages_on_an_empty_chat_says_so_instead_of_asking(isolated, monkeypatch):
    """Baileys pages backwards from a stored key; with nothing stored there is none, and a
    request with an empty key only ever came back with nothing. The window turns
    no_cursor into its own note instead of "nothing older arrived"."""
    import io
    written = io.StringIO()
    monkeypatch.setattr(wa, "_processes", {"alice": SimpleNamespace(stdin=written, poll=lambda: None)})
    out = wa.fetch_older_messages("alice", "491700000042@s.whatsapp.net", "+491700000042", SCOPE, wait_timeout=1.0)
    assert out["ok"] is True and out["no_cursor"] is True and out["stored_before"] == 0
    assert written.getvalue() == ""                                                       # nothing was asked of the Node


def test_a_message_the_person_sent_from_the_dashboard_is_not_the_agent_writing(isolated, monkeypatch):
    """An outbound row the PERSON sent (the compose box under the chat, stored under
    OWNER_SENDER) leaves the number without the agent writing anything: the contact's answer
    stays a read-only message, and the store's own "the agent wrote" query says so. MUTATION:
    drop the exclude_sender argument and the first assertion goes red."""
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    monkeypatch.setattr("vaf.core.config.scope_id_for_username", lambda name: SCOPE)
    now = time.time()
    store.append_message("alice", "+491700000050", "hi, it's me", direction="out",
                         sender_jid=store.OWNER_SENDER, user_scope_id=SCOPE, ts=now - 60)
    assert store.last_message_ts("alice", "+491700000050", direction="out", user_scope_id=SCOPE,
                                 exclude_sender=store.OWNER_SENDER) is None
    store.append_message("alice", "+491700000050", "hello back", direction="in", user_scope_id=SCOPE, ts=now - 30)
    assert wa._is_reply_allowed("alice", "491700000050@s.whatsapp.net", SCOPE) is False
    # the agent's own message counts as the agent's, and the row is visible to the pane either way
    store.append_message("alice", "+491700000050", "agent here", direction="out", user_scope_id=SCOPE, ts=now - 10)
    assert store.last_message_ts("alice", "+491700000050", direction="out", user_scope_id=SCOPE,
                                 exclude_sender=store.OWNER_SENDER) == pytest.approx(now - 10)
    assert len(store.get_chat_messages("alice", "+491700000050", user_scope_id=SCOPE)) == 3


def test_the_owner_origin_travels_through_both_send_paths(isolated, monkeypatch, tmp_path):
    """The sender loop stores the outbound row, so the origin has to reach it: as the
    eighth queue element in-process, as the `origin` field over the file IPC. The send
    carries the account's scope, as the dashboard route always does: a send without one
    that names an ordinary account is refused at the entry."""
    import queue as _queue
    q = _queue.Queue()
    monkeypatch.setattr(wa, "_outgoing_queue", q)
    monkeypatch.setattr(wa, "_processes", {"alice": SimpleNamespace(poll=lambda: None)})
    monkeypatch.setattr(wa, "_scope_by_user", {"alice": SCOPE})
    monkeypatch.setattr(wa, "_bridge_thread", SimpleNamespace(is_alive=lambda: True))
    monkeypatch.setattr(wa, "_pending_sends", {})
    out = whatsapp_send.send_with_confirmation("alice", "491700000051@s.whatsapp.net", "hi",
                                               timeout=0.05, allow_contact_send=True, origin="owner",
                                               user_scope_id=SCOPE)
    item = q.get_nowait()
    assert len(item) == 9 and item[7] == "owner" and item[2] == "hi"
    assert out == whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN)   # no sender loop runs here
    # the external path: the request file carries origin, and the dequeue hands it back
    monkeypatch.setattr(wa, "_outgoing_queue", None)
    monkeypatch.setattr(wa, "_processes", {})
    whatsapp_send.write_json_atomic(whatsapp_send.ipc_state_path(), {"running": True, "usernames": ["alice"], "updated_at": time.time()})
    monkeypatch.setattr(whatsapp_send, "wait_for_external_send_result", lambda *a, **k: "Message sent via WhatsApp.")
    assert whatsapp_send.send_with_confirmation("alice", "491700000051@s.whatsapp.net", "hi",
                                                allow_contact_send=True, origin="owner",
                                                user_scope_id=SCOPE).startswith("Message sent")
    dequeued = wa._dequeue_external_send_request()
    assert dequeued is not None and dequeued[7] == "owner" and dequeued[0] == "alice"
    # an agent send carries no origin on either path
    whatsapp_send.send_with_confirmation("alice", "491700000051@s.whatsapp.net", "hi", allow_contact_send=True,
                                         user_scope_id=SCOPE)
    assert wa._dequeue_external_send_request()[7] is None


def test_forwarding_off_enrols_nobody_through_a_door_that_answers_nobody(isolated, monkeypatch):
    """`inbound_to_agent` off stops every sender before the agent, so an open Inbound answers
    nobody on WhatsApp. The enrolment read the policy FLAG, not the door, and wrote a contact
    record plus a security event saying the open Front Office had admitted a person the agent
    would never answer, while the row beside it said they were not answered.

    The message is still stored and still logged as accepted: that is what happened, and the
    owner reads it in the inbox.

    MEASURED BOUNDARY, so the next reader is not surprised: a record still appears in the book
    either way, because an older lane links every inbound sender to one (`source` "whatsapp").
    What the door decides is the Front Office ENROLMENT on top of it, which stamps `source`
    "front_office" and writes the event; that is what must not happen where nobody is answered.

    MUTATION: drop the `front_office_open` condition on the enrolment and the two assertions
    about the first dispatch go red.
    """
    from vaf.core import contacts_store
    from vaf.core.channel_ingress_policy import set_front_office
    events = []
    import vaf.core.security_events as sec
    monkeypatch.setattr(sec, "log_security_event", lambda kind, **f: events.append((kind, f)))
    monkeypatch.setattr(wa, "_get_allowed_phones_for_user", lambda u, s: ([], []))
    isolated["channel_ingress_policy"] = set_front_office(None, True, "whatsapp")
    isolated["whatsapp_config"] = {"enabled": True, "inbound_to_agent": False}

    assert _dispatch("alice", "491700000042@s.whatsapp.net", body="Hallo?", pushName="Mara") is None, \
        "forwarding off hands nothing to the agent"
    assert store.last_message_ts("alice", "+491700000042", direction="in", user_scope_id=SCOPE) is not None, \
        "the message is still stored for the owner"
    linked = contacts_store.find_contact_by_channel("whatsapp", "+491700000042", "alice", SCOPE)
    assert linked is not None and linked.get("source") != "front_office", \
        "the linking lane records the sender; the closed door enrols nobody"
    assert [k for k, _ in events if k == "contact_access_changed"] == []

    # With forwarding back on, a sender the door answers IS enrolled: the gate is the door,
    # not a new rule.
    isolated["whatsapp_config"] = {"enabled": True, "inbound_to_agent": True}
    assert _dispatch("alice", "491700000050@s.whatsapp.net", body="Hallo?", pushName="Nora") is not None
    book = contacts_store.find_contact_by_channel("whatsapp", "+491700000050", "alice", SCOPE)
    assert book is not None and book.get("source") == "front_office"
    assert contacts_store.contact_access(book) is None
    assert [k for k, _ in events if k == "contact_access_changed"] == ["contact_access_changed"]
