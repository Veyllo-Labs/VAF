# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The shipped wa-bridge.js under Baileys 7, run by a real Node.js.

The script is copied beside a stand-in for the library (tests/fixtures/wa_bridge/fake_baileys.js)
that replays Baileys 7 events and records what the bridge does; what it writes to stdout then
goes through the real `_dispatch_bridge_event`. No WhatsApp account, no network. One group uses
the real installed package on a synthetic login that Baileys 6.7.24 wrote, with messages
encrypted for it in advance.

Needs Node.js 20, and the real package for that group (`npm ci` in vaf/whatsapp_node); without
them the tests skip, unless VAF_REQUIRE_BRIDGE_NODE is set, as in the CI job that installs both.
"""
import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from vaf.api import whatsapp_bridge as wa
from vaf.core import channel_message_store as store
from vaf.core import contacts_store, node_runtime
from vaf.core.config import Config
from vaf.core.platform import Platform

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "vaf" / "whatsapp_node" / "wa-bridge.js"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "wa_bridge"
REAL = ROOT / "vaf" / "whatsapp_node" / "node_modules" / "@whiskeysockets" / "baileys"
SCOPE = "11111111-2222-3333-4444-555555555555"

OWN_JID, OWN_NUMBER, OWN_LID = "491700000099:7@s.whatsapp.net", "+491700000099", "999888777666555@lid"
NUMBER, NUMBER_JID, LID = "+491700000001", "491700000001@s.whatsapp.net", "123456789012345@lid"
STRANGER_LID = "555444333222111@lid"
USER = {"id": OWN_JID, "lid": "999888777666555:7@lid"}


def _need(there, what: str):
    if there:
        return there
    if os.environ.get("VAF_REQUIRE_BRIDGE_NODE"):
        pytest.fail(f"VAF_REQUIRE_BRIDGE_NODE is set, and {what} is missing")
    pytest.skip(f"needs {what}")


@pytest.fixture(scope="module")
def node():
    return _need(node_runtime.find("node", min_major=wa.BRIDGE_NODE_MAJOR), "Node.js 20 or newer")


def _package(tmp_path: Path, scenario: dict, version: str = "7.3.1") -> Path:
    """The bridge beside the stand-in library; its folder."""
    folder = tmp_path / "bridge"
    lib = folder / "node_modules" / "@whiskeysockets" / "baileys"
    lib.mkdir(parents=True)
    shutil.copy(BRIDGE, folder / "wa-bridge.js")
    (folder / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (lib / "package.json").write_text(json.dumps(
        {"name": "@whiskeysockets/baileys", "version": version, "type": "module", "main": "index.js"}), encoding="utf-8")
    shutil.copy(FIXTURES / "fake_baileys.js", lib / "index.js")
    (lib / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")
    return folder


def _run(node, tmp_path, steps=(), *, ask=(), auth=None, version="7.3.1", refuses=False, log=None, **scenario) -> list:
    """Every line the bridge wrote while the steps were replayed and until it answered each
    command of ``ask`` ({command: answer's type}); the process is ended after that. A bridge that
    ends before that is a failure, unless it ``refuses``: then it has to end on its own, with 1.
    What it wrote to stderr goes into the list ``log``."""
    folder = _package(tmp_path, {"user": USER, "steps": list(steps), **scenario}, version)
    auth = auth or tmp_path / "login"
    proc = subprocess.Popen([node, str(folder / "wa-bridge.js"), "--auth-dir", str(auth)], cwd=str(folder),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8")
    watchdog = threading.Timer(60, proc.kill)
    watchdog.start()
    # Drained, or a full pipe would stop the bridge.
    errors = []
    reader = threading.Thread(target=lambda: errors.extend(proc.stderr), daemon=True)
    reader.start()
    lines, wanted = [], ["the end of the steps"]
    ended = None
    try:
        for raw in proc.stdout:
            line = json.loads(raw)
            lines.append(line)
            if line.get("failed"):
                pytest.fail(line["failed"])
            if line.get("done"):
                wanted = [answer for _, answer in ask]
                for command, _ in ask:
                    proc.stdin.write(json.dumps(command) + "\n")
                proc.stdin.flush()
            elif line.get("type") in wanted:
                wanted.remove(line["type"])
            if not wanted:
                break
        else:
            ended = proc.wait(10)
    finally:
        watchdog.cancel()
        proc.kill()
        proc.wait(10)
        reader.join(10)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass
    if log is not None:
        log.extend(errors)
    if refuses:
        assert ended == 1, "the bridge went on"
    else:
        assert not wanted, f"the bridge ended early ({ended}): {''.join(errors)[-1500:]}"
    return lines


def _of(lines, kind) -> list:
    return [line for line in lines if line["type"] == kind]


def _message(jid, text="hello", mid="M1", **key) -> dict:
    return {"emit": "messages.upsert", "data": {"messages": [{
        "key": {"remoteJid": jid, "id": mid, "fromMe": False, **key},
        "message": {"conversation": text}, "messageTimestamp": 1_800_000_000, "pushName": "Bob"}]}}


@pytest.fixture
def python_side(monkeypatch, tmp_path):
    """Alice's account with one allowed contact (NUMBER) and Inbound off. Returns the dispatcher:
    lines in, [(accepted, reason)] out, one per message that is judged."""
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    cfg = {"whatsapp_config": {"enabled": True}, "local_admin_scope_id": SCOPE, "local_admin_username": "alice"}
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: cfg.get(key, default)))
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: {k: (dict(v) if isinstance(v, dict) else v) for k, v in cfg.items()}))
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, c: cfg.update(c)))
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *a, **k: None)
    monkeypatch.setattr(wa, "_wa_flush", lambda key: None)
    monkeypatch.setattr("vaf.core.security_events.log_security_event", lambda kind, **f: None)
    monkeypatch.setattr("vaf.core.agent_events.announce_change", lambda scope, signal: None)
    store._reset_announce_state()
    contacts_store.create_contact("Bob", "alice", user_scope_id=SCOPE, whatsapp_phone=NUMBER, assistant_access="allowed")
    verdicts = []
    real = wa.evaluate_ingress
    monkeypatch.setattr(wa, "evaluate_ingress", lambda *a, **k: verdicts.append(real(*a, **k)) or verdicts[-1])

    def dispatch(lines):
        verdicts.clear()
        for line in lines:
            wa._dispatch_bridge_event("alice", SCOPE, line["type"], line)
        return list(verdicts)
    dispatch.config = cfg
    return dispatch


def test_it_connects_and_sends(node, tmp_path):
    lines = _run(node, tmp_path, [{"emit": "connection.update", "data": {"connection": "open"}}],
                 ask=[({"cmd": "send", "to": NUMBER_JID, "text": "hi", "req_id": "r1"}, "send_result")])
    assert _of(lines, "connected") == [{"type": "connected", "selfJid": OWN_JID}]
    assert {"type": "fake", "sent": NUMBER_JID, "text": "hi"} in lines
    assert _of(lines, "send_result") == [{"type": "send_result", "req_id": "r1", "success": True, "message_id": "3EB0FAKE"}]


@pytest.mark.parametrize("command", ["send_document", "send_voice"])
def test_a_file_that_is_gone_is_named_without_its_folder(node, tmp_path, command):
    """The agent reads this answer. MUTATION: put `obj.path` into either answer - red; read the
    document outside the ``try`` again - red (no answer at all)."""
    lines = _run(node, tmp_path, [{"emit": "connection.update", "data": {"connection": "open"}}],
                 ask=[({"cmd": command, "to": NUMBER_JID, "path": str(tmp_path / "gone.pdf"), "req_id": "r1"},
                       "send_result")])
    [result] = _of(lines, "send_result")
    assert result["success"] is False and result["error"]
    assert "gone.pdf" not in result["error"] and tmp_path.name not in result["error"]


def test_a_document_whatsapp_never_answered_for_is_unconfirmed(node, tmp_path):
    """MUTATION: leave `unconfirmed` out of the answer, or never set it - red."""
    path = tmp_path / "offer.pdf"
    path.write_bytes(b"%PDF")
    lines = _run(node, tmp_path, [{"emit": "connection.update", "data": {"connection": "open"}}], silent=True,
                 ask=[({"cmd": "send_document", "to": NUMBER_JID, "path": str(path), "req_id": "r1"}, "send_result")])
    [result] = _of(lines, "send_result")
    assert (result["success"], result["unconfirmed"]) == (False, True)


# -- the library's version ----------------------------------------------------------------------

@pytest.mark.parametrize("version", ["6.7.24", "8.0.0", ""])
def test_another_major_ends_before_the_login_is_touched(node, tmp_path, version):
    """MUTATION: drop the version check in `main` - the folder is made, red."""
    lines = _run(node, tmp_path, version=version, refuses=True)
    assert [line["type"] for line in lines] == ["error"]
    assert (version or "unknown version") in lines[0]["message"] and "needs version 7" in lines[0]["message"]
    assert not (tmp_path / "login").exists()


def test_the_script_and_the_lockfile_name_the_same_major():
    """MUTATION: BAILEYS_MAJOR = 8 - red."""
    major = re.search(r"^const BAILEYS_MAJOR = (\d+);", BRIDGE.read_text(encoding="utf-8"), re.M)[1]
    assert wa._locked_baileys_version(BRIDGE.parent).split(".")[0] == major


# -- whose LID it is ----------------------------------------------------------------------------

_SOURCES = {
    "the message names the number": [_message(LID, remoteJidAlt=NUMBER_JID)],
    "an earlier message from the number names the LID": [
        _message(NUMBER_JID, "first", "M0", remoteJidAlt=LID), _message(LID)],
    "lid-mapping.update": [{"emit": "lid-mapping.update", "data": {"lid": LID, "pn": "491700000001:0@s.whatsapp.net"}},
                           _message(LID)],
    "the history's pairs": [{"sync": {"lidPnMappings": [{"lid": LID, "pn": NUMBER_JID}], "chats": [{"id": LID}]}},
                            _message(LID)],
    "a contact under its LID": [{"emit": "contacts.upsert", "data": [{"id": LID, "phoneNumber": NUMBER_JID, "name": "Bob"}]},
                                _message(LID)],
    "a contact under its number": [{"emit": "contacts.upsert", "data": [
        {"id": NUMBER_JID, "lid": LID, "phoneNumber": NUMBER_JID, "name": "Bob"}]},
                                   _message(LID)],
    "a contact in the history": [{"sync": {"contacts": [{"id": LID, "phoneNumber": NUMBER_JID}]}},
                                 _message(LID)],
    "a hosted LID": [_message("123456789012345@hosted.lid", remoteJidAlt="491700000001@hosted")],
}


@pytest.mark.parametrize("source", _SOURCES)
def test_a_known_contact_is_recognized_behind_a_lid(node, tmp_path, python_side, source):
    """Each way Baileys 7 tells a LID's number, then the message from the LID. MUTATION: read
    `senderPn`, ask for an array in `lid-mapping.update`, never ask the library's store, or read `jid`
    of a contact - the case of that source is red."""
    lines = _run(node, tmp_path, _SOURCES[source])
    last = _of(lines, "message")[-1]
    assert last["fromE164"] == NUMBER and last["selfChat"] is False
    assert python_side(lines)[-1] == (True, "contact_allowed")
    rows = store.get_chat_messages("alice", NUMBER, user_scope_id=SCOPE)
    assert {r["chat_id"] for r in rows} == {NUMBER}


@pytest.mark.parametrize("lid", [LID, "123456789012345@hosted.lid"])
def test_an_assignment_in_vaf_is_enough(node, tmp_path, python_side, lid):
    """Neither the message nor the library knows the number; the account's LID map does."""
    python_side.config["whatsapp_config"]["lid_to_e164"] = {LID: NUMBER}
    lines = _run(node, tmp_path, [_message(lid)])
    assert "fromE164" not in _of(lines, "message")[0]
    assert python_side(lines) == [(True, "contact_allowed")]


def test_baileys_own_store_answers_what_no_event_told(node, tmp_path):
    lines = _run(node, tmp_path, [_message(LID)], lidStore={LID: "491700000001:0@s.whatsapp.net"},
                 ask=[({"cmd": "getLidMappings"}, "lid_mappings")])
    assert _of(lines, "message")[0]["fromE164"] == NUMBER
    assert _of(lines, "lid_mappings")[0]["mappings"] == [{"lid": LID, "e164": NUMBER}]


def test_the_newest_answer_of_the_server_wins_and_the_older_sources_do_not_undo_it(node, tmp_path):
    """MUTATION: `replace` ignored (either way) - red."""
    other = "491700000002@s.whatsapp.net"
    lines = _run(node, tmp_path, [
        {"sync": {"lidPnMappings": [{"lid": LID, "pn": NUMBER_JID}], "chats": [{"id": LID}]}},
        _message(LID, mid="A"),
        _message(LID, mid="B", remoteJidAlt=other),
        {"emit": "contacts.upsert", "data": [{"id": LID, "phoneNumber": NUMBER_JID}]},
        {"sync": {"lidPnMappings": [{"lid": LID, "pn": NUMBER_JID}], "chats": [{"id": LID}]}},
        _message(LID, mid="C"),
        {"emit": "lid-mapping.update", "data": {"lid": LID, "pn": NUMBER_JID}},
        _message(LID, mid="D"),
    ])
    assert [m["fromE164"] for m in _of(lines, "message")] == [NUMBER, "+491700000002", "+491700000002", NUMBER]


# -- who stays a stranger -----------------------------------------------------------------------

_STRANGERS = {
    "an unresolved LID": [_message(STRANGER_LID)],
    "an unresolved hosted LID": [_message("491700000001@hosted.lid")],
    "a LID whose number is its own digits": [_message("491700000001@lid", remoteJidAlt=NUMBER_JID)],
    "a LID with a bot's address": [_message(STRANGER_LID, remoteJidAlt="491700000001@bot")],
    "a LID with a group's address": [_message(STRANGER_LID, remoteJidAlt="491700000001@g.us")],
    "a LID with our own number": [_message(STRANGER_LID, remoteJidAlt=OWN_JID)],
    "our own message in the LID's chat": [
        _message(STRANGER_LID, "mine", "O1", fromMe=True, remoteJidAlt=NUMBER_JID), _message(STRANGER_LID)],
}


@pytest.mark.parametrize("who", _STRANGERS)
def test_a_stranger_gets_no_number(node, tmp_path, python_side, who):
    """MUTATION: a denylist of servers instead of `PHONE_SERVERS`, no check for equal digits, no
    own-number rule, or learning from our own messages - its case is red."""
    lines = _run(node, tmp_path, _STRANGERS[who])
    message, = _of(lines, "message")
    assert "fromE164" not in message and message["selfChat"] is False
    assert python_side(lines) == [], "refused before the policy is asked"
    assert {r["chat_id"] for r in store.chat_overview("alice", user_scope_id=SCOPE, channel="whatsapp")} == \
        {contacts_store.whatsapp_lid_key(message["from"])}


def test_a_bot_is_nobody(node, tmp_path):
    """Messages from Meta AI reach the bridge since Baileys 7. MUTATION: no `isBotChat` in the
    live handler, or in the history - red."""
    bot = "867051314767696@bot"
    lines = _run(node, tmp_path, [_message(bot), _message(bot, fromMe=True, mid="O"), {
        "sync": {"messages": [{
            "key": {"remoteJid": bot, "id": "H"}, "message": {"conversation": "x"}, "messageTimestamp": 1}]}}])
    assert not [line for line in lines if line["type"] in ("message", "owner_sent", "history_messages")]


# -- the two readers of a JID agree ----------------------------------------------------------

_SERVERS = ["s.whatsapp.net", "c.us", "hosted", "lid", "hosted.lid", "bot", "g.us", "broadcast", "newsletter",
            "S.WhatsApp.Net", "C.US", "LID", "Hosted.Lid", "s.whatsapp.net.example", "xs.whatsapp.net", "status", "", "@c.us"]
_ODD = ["", " ", "\t", "\n", "\x1c", "\x85", "\ufeff", "\u00a0", "+", "-", ".", "_1", "a", "\u0664", "\uff11", "\u00b2", ":", "@"]


def _random_jid(rng) -> str:
    digits = "".join(rng.choices("0123456789", k=rng.choice([0, 1, 6, 7, 8, 12, 13, 15, 16, 20])))
    user = digits + rng.choice(["", "", "", ":0", ":7", ":63", ":", ":x", ":7:8"])
    jid = user + rng.choice(["@", "@", "@", "@", "@", ""]) + rng.choice(_SERVERS)
    if rng.random() < 0.3:
        at = rng.randint(0, len(jid))
        jid = jid[:at] + rng.choice(_ODD) + jid[at:]
    return jid


def _digits_before(jid: str) -> str:
    """How a phone JID was read before the two shared a rule; right for every real one."""
    part = jid.split("@")[0].split(":")[0]
    return part if part.isdigit() and 7 <= len(part) <= 15 else ""


def jid_mismatches(node, tmp_path, seed: int, draws: int) -> list:
    """Every drawn JID the two sides read differently, or that is a number and should not be."""
    rng = random.Random(seed)
    jids = [_random_jid(rng) for _ in range(draws)]
    rows = [{"key": {"remoteJid": jid, "id": str(n)}, "message": {"conversation": "x"}, "messageTimestamp": 1}
            for n, jid in enumerate(jids)]
    lines = _run(node, tmp_path, [{"sync": {"messages": rows}}])
    # The key the script files a message under: the number, else the JID as it came.
    keys = {int(m["message_id"]): m["chat_id"] for line in _of(lines, "history_messages") for m in line["messages"]}
    assert len(keys) > draws // 2
    wrong = []
    for n, jid in enumerate(jids):
        there = keys.get(n, jid)
        script = there[1:] if there != jid else ""
        here = contacts_store.whatsapp_jid_digits(jid)
        real = re.fullmatch(r"[0-9]{7,15}(:[0-9]+)?@(s\.whatsapp\.net|c\.us|hosted)", jid)
        if script != here or (here and not re.fullmatch(r"[0-9]{7,15}", here)) or \
                (real and here != _digits_before(jid)) or \
                (here and jid.partition("@")[2].lower() not in ("s.whatsapp.net", "c.us", "hosted")):
            wrong.append((jid, script, here))
    return wrong


def test_the_script_and_python_read_every_jid_the_same(node, tmp_path):
    """MUTATION: a denylist on either side, `isdigit()` without ASCII, or trimming on one side
    only - red."""
    assert jid_mismatches(node, tmp_path, 901, 2000) == []


@pytest.mark.parametrize("jid", ["\x1c491700000001@s.whatsapp.net", "\ufeff491700000001@s.whatsapp.net",
                                 "491700000001 @s.whatsapp.net", "491700000001@s.whatsapp.net "])
def test_white_space_makes_no_number(jid):
    """What counts as white space differs between the two languages (U+001C is trimmed by
    Python alone, U+FEFF by JavaScript alone), so neither side trims."""
    assert contacts_store.whatsapp_jid_digits(jid) == "" and contacts_store.whatsapp_lid_key(
        jid.replace("s.whatsapp.net", "lid")) == ""
    assert contacts_store.phone_digits_canonical(jid) == "" and wa._jid_to_e164(jid) == ""


def lid_map_mismatches(node, tmp_path, seed: int, events: int) -> tuple:
    """(the script's LID map after random events, the one a plain model of the rule has)."""
    rng = random.Random(seed)
    lids = [OWN_LID, LID, STRANGER_LID, "123456789012345:3@lid", "123456789012345@hosted.lid", "491700000001@lid"]
    numbers = [OWN_JID, NUMBER_JID, "491700000001:4@s.whatsapp.net", "491700000002@hosted", "491700000003@bot", "4917@c.us"]
    any_jid = lids + numbers
    model, steps = {}, []

    def learn(lid, pn, replace):
        key, digits = contacts_store.whatsapp_lid_key(lid), contacts_store.whatsapp_jid_digits(pn)
        if not key or not digits or key == f"{digits}@lid" or (f"+{digits}" == OWN_NUMBER and key != OWN_LID):
            return
        number = f"+{digits}"
        if replace or key not in model:
            if model.get(key) != number or [k for k, n in model.items() if n == number][-1] != key:
                model.pop(key, None)
                model[key] = number
    for _ in range(events):
        a, b = rng.choice(any_jid), rng.choice(any_jid + [None])
        kind = rng.choice(["update", "history", "contact", "message", "mine"])
        if kind == "update":
            steps.append({"emit": "lid-mapping.update", "data": {"lid": a, "pn": b}})
            learn(a, b, True)
        elif kind == "history":
            # A chat of the sync and the pair the library stored for it.
            if b is None or not contacts_store.whatsapp_lid_key(a):
                continue
            steps.append({"sync": {"lidPnMappings": [{"lid": a, "pn": b}], "messages": [
                {"key": {"remoteJid": a, "id": "H"}, "message": {"conversation": "x"}, "messageTimestamp": 1}]}})
            learn(a, OWN_JID if contacts_store.whatsapp_lid_key(a) == OWN_LID else b, False)
        elif kind == "contact":
            steps.append({"emit": "contacts.upsert", "data": [{"id": a, "phoneNumber": b}]})
            learn(*((a, b) if contacts_store.whatsapp_lid_key(a) else (b, a)), False)
        else:
            step = _message(a, "", remoteJidAlt=b, fromMe=kind == "mine")
            steps.append(step)
            if kind == "message":
                learn(*((a, b) if contacts_store.whatsapp_lid_key(a) else (b, a)), True)
    lines = _run(node, tmp_path, steps, ask=[({"cmd": "getLidMappings"}, "lid_mappings")])
    return [(m["lid"], m["e164"]) for m in _of(lines, "lid_mappings")[0]["mappings"]], list(model.items())


@pytest.mark.parametrize("seed", range(4))
def test_no_order_of_events_teaches_a_wrong_pair(node, tmp_path, seed):
    """MUTATION: any of the refusals out of `learnLid`, or `replace` ignored - red."""
    script, model = lid_map_mismatches(node, tmp_path, seed, 60)
    assert script == model
    assert [lid for lid, number in script if number == OWN_NUMBER and lid != OWN_LID] == []


# -- our own number -----------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["library store", "history", "update", "cache file"])
def test_a_contact_wrongly_paired_with_our_own_number_is_not_dropped(node, tmp_path, where):
    """A pair of a contact's LID and our own number would turn every message of theirs into a
    note to self. MUTATION: `isOwnNumber` always false - red for each source."""
    steps, extra = [_message(LID)], {}
    login = tmp_path / "login"
    login.mkdir()
    (login / "creds.json").write_text(json.dumps({"me": USER}), encoding="utf-8")
    if where == "library store":
        extra["lidStore"] = {LID: OWN_JID}
    elif where == "history":
        steps.insert(0, {"sync": {"lidPnMappings": [{"lid": LID, "pn": OWN_JID}], "chats": [{"id": LID}]}})
    elif where == "update":
        steps.insert(0, {"emit": "lid-mapping.update", "data": {"lid": LID, "pn": OWN_JID}})
    else:
        (login / "contacts-cache.json").write_text(json.dumps({"lids": {LID: OWN_NUMBER}}), encoding="utf-8")
    lines = _run(node, tmp_path, steps, auth=login, ask=[({"cmd": "getLidMappings"}, "lid_mappings")], **extra)
    message, = _of(lines, "message")
    assert message["selfChat"] is False and "fromE164" not in message
    assert _of(lines, "lid_mappings")[0]["mappings"] == []


def test_our_own_lid_is_still_the_note_to_self(node, tmp_path):
    """MUTATION: no `isOwnLid` answer in `resolveLidToE164` - it reads as a stranger, red."""
    lines = _run(node, tmp_path, [_message(OWN_LID), _message(OWN_LID, "note", "O1", fromMe=True)])
    message, = _of(lines, "message")
    assert message["selfChat"] is True and message["fromE164"] == OWN_NUMBER
    assert _of(lines, "owner_sent") == []


# -- one history --------------------------------------------------------------------------------

def test_the_history_is_filed_under_the_number(node, tmp_path, python_side):
    """The pairs of the same sync count, though the event does not carry them. MUTATION: do not
    ask the library's store before the messages go out, or key by the raw JID - red."""
    def row(jid, mid, me=False):
        return {"key": {"remoteJid": jid, "id": mid, "fromMe": me}, "message": {"conversation": mid}, "messageTimestamp": 100}
    lines = _run(node, tmp_path, [{"sync": {
        "messages": [row(LID, "H1"), row(NUMBER_JID, "H2"), row("123456789012345:3@lid", "H3", True), row(STRANGER_LID, "H4")],
        "chats": [{"id": LID}], "lidPnMappings": [{"lid": LID, "pn": NUMBER_JID}]}}])
    assert [m["chat_id"] for m in _of(lines, "history_messages")[0]["messages"]] == [NUMBER, NUMBER, NUMBER, STRANGER_LID]
    python_side(lines)
    for key in (NUMBER, LID):
        python_side.config["whatsapp_config"]["lid_to_e164"] = {LID: NUMBER}
        assert {r["body"] for r in store.get_chat_messages("alice", key, user_scope_id=SCOPE)} == {"H1", "H2", "H3"}


def _phone_history(source) -> dict:
    """A decoded history sync of the phone with one LID chat, whose number only ``source`` tells."""
    def row(mid, me=False, **more):
        return {"message": {"key": {"remoteJid": LID, "id": mid, "fromMe": me}, "message": {"conversation": mid},
                            "messageTimestamp": 100, **more}}
    chat = {"id": LID, "messages": [row("H1"), row("H2", True)]}
    sync = {"syncType": 2, "conversations": [chat]}
    if source == "the list of pairs":
        sync["phoneNumberToLidMappings"] = [{"lidJid": LID, "pnJid": NUMBER_JID}]
    elif source == "the chat":
        chat["pnJid"] = NUMBER_JID
    elif source == "a receipt":
        chat["messages"][1] = row("H2", True, userReceipt=[{"userJid": NUMBER_JID}])
    return sync


@pytest.mark.parametrize("source", ["the list of pairs", "the chat", "a receipt", "nothing"])
def test_the_history_as_the_real_package_reads_and_sends_it(node, tmp_path, python_side, real_package, source):
    """What the phone sent goes through the real `processHistoryMessage` and the real event
    buffer, which passes on fewer fields than it was given. MUTATION: do not ask the library's
    store in the history handler - the first and the third source are red."""
    lines = _run(node, tmp_path, [{"sync": _phone_history(source)}, _message(LID, mid="live")], buffer=real_package)
    event, = [line for line in lines if line.get("event") == "messaging-history.set"]
    stand_in = re.search(r"^const HISTORY = (\[.+\]);", (FIXTURES / "fake_baileys.js").read_text(encoding="utf-8"), re.M)[1]
    assert sorted(event["fields"]) == sorted(json.loads(stand_in)), "the stand-in offers what the real one does"
    key = LID if source == "nothing" else NUMBER
    assert {(m["chat_id"], m["jid"]) for m in _of(lines, "history_messages")[0]["messages"]} == {(key, LID)}
    assert _of(lines, "message")[0].get("fromE164") == (None if source == "nothing" else NUMBER)
    python_side(lines)
    rows = {r["body"]: r["sender_jid"] for r in store.get_chat_messages("alice", key, user_scope_id=SCOPE)}
    assert rows == {"H1": LID, "H2": store.OWNER_SENDER, "hello": LID}, "the address survives the filing"


def test_the_historys_pairs_reach_the_real_store(node, tmp_path, real_package):
    """The library's own mapping, under the installed package. MUTATION: do not ask it - red."""
    lines = _run(node, tmp_path, [{"sync": {"lidPnMappings": [{"lid": LID, "pn": NUMBER_JID}], "messages": [
        {"key": {"remoteJid": LID, "id": "H1"}, "message": {"conversation": "H1"}, "messageTimestamp": 100}]}}],
        auth=_login(tmp_path), real=real_package)
    assert [m["chat_id"] for m in _of(lines, "history_messages")[0]["messages"]] == [NUMBER]


@pytest.mark.parametrize("source", [s for s in _SOURCES if s != "the history's pairs" and s != "a contact in the history"])
def test_the_real_event_buffer_carries_every_other_source(node, tmp_path, real_package, source):
    """The same steps as above, sent by the real package's event code."""
    lines = _run(node, tmp_path, _SOURCES[source], buffer=real_package)
    assert _of(lines, "message")[-1]["fromE164"] == NUMBER


def test_a_chat_named_under_its_number_keeps_the_name_under_its_lid(node, tmp_path):
    """MUTATION: no second look at the names once the store told the numbers - red."""
    lines = _run(node, tmp_path, [
        {"emit": "contacts.upsert", "data": [{"id": NUMBER_JID, "phoneNumber": NUMBER_JID, "name": "Bob"}]},
        {"sync": {"lidPnMappings": [{"lid": LID, "pn": NUMBER_JID}], "chats": [{"id": LID}]}},
    ], ask=[({"cmd": "getChats"}, "chats")])
    assert [(c["jid"], c["name"]) for c in _of(lines, "chats")[-1]["chats"]] == [(LID, "Bob")]


def test_a_confirmed_lid_is_still_the_newest_after_a_restart(node, tmp_path):
    """The server confirms the older of two LIDs of one number: the order is saved as well.
    MUTATION: `learnLid` reports and saves a changed number only; it does not save, which a
    message without a name shows - red."""
    login = _login(tmp_path)
    confirmed = _message(LID, remoteJidAlt=NUMBER_JID)
    del confirmed["data"]["messages"][0]["pushName"]
    _run(node, tmp_path, [
        {"emit": "lid-mapping.update", "data": {"lid": LID, "pn": NUMBER_JID}},
        {"emit": "lid-mapping.update", "data": {"lid": STRANGER_LID, "pn": NUMBER_JID}},
        {"wait": 2500},
        confirmed,
        {"wait": 2500}], auth=login)
    saved = json.loads((login / "contacts-cache.json").read_text(encoding="utf-8"))["lids"]
    assert list(saved.items()) == [(STRANGER_LID, NUMBER), (LID, NUMBER)]


def test_the_log_gets_the_line_and_never_what_was_synced(node, tmp_path):
    """Baileys logs the synced object beside some lines. MUTATION: the object as JSON again, or
    any field - red."""
    log = []
    secret = {"syncAction": {"value": {"noteEditAction": {"note": "my note"}}}, "name": "Carol Example",
              "version": "2.my note", "err": {"message": "my note"}}
    _run(node, tmp_path, [
        {"log": ["debug", secret, "unprocessable update of app state sync"]},
        {"log": ["warn", {"name": "critical_unblock_low", "version": 7, "attempts": 2, "err": secret}, "app-state page failed"]},
        {"log": ["info", "Doing app state sync"]},
        {"log": ["info", secret]},
        {"log": ["debug", {"syncAction": secret}, "nothing of interest"]}], log=log)
    said = [line.split("baileys.", 1)[1].strip() for line in log if "baileys." in line]
    assert said == ["debug: unprocessable update of app state sync",
                    "warn: app-state page failed name=critical_unblock_low version=7 attempts=2",
                    "info: Doing app state sync"]
    assert "my note" not in "".join(log) and "Carol" not in "".join(log)


def test_a_close_without_a_code_names_its_reason(node, tmp_path):
    """An error of the library's own has no status code, and its text is then all there is to go
    by; a number in it stays out. MUTATION: no such line, or the text as it is - red."""
    log = []
    lines = _run(node, tmp_path, [{"closed": "no answer for 491700000001"}], log=log)
    assert [line["statusCode"] for line in _of(lines, "connection_closed")] == [None]
    assert "closed without a status code: no answer for #" in "".join(log)
    assert "491700000001" not in "".join(log)


def test_a_reply_from_the_phone_names_the_contact_of_a_lid_chat(node, tmp_path):
    lines = _run(node, tmp_path, [_message(LID, remoteJidAlt=NUMBER_JID),
                                  _message(LID, "from my phone", "O1", fromMe=True, remoteJidAlt=OWN_JID),
                                  _message(LID, mid="M2")])
    assert _of(lines, "owner_sent")[0]["fromE164"] == NUMBER
    assert [m["fromE164"] for m in _of(lines, "message")] == [NUMBER, NUMBER]


def test_the_whole_history_is_asked_for(node, tmp_path):
    """MUTATION: drop `shouldSyncHistoryMessage` - the library's default leaves FULL (2) out."""
    said, = [line for line in _run(node, tmp_path, [{"config": True}]) if "history" in line]
    assert said["history"] == [True] * 5 and said["full"] is True
    assert said["methods"] == ["get", "listIds", "set"], "every other method of the key store passes through"


# -- the key files ------------------------------------------------------------------------------

def _login(tmp_path, **files) -> Path:
    login = tmp_path / "login"
    login.mkdir()
    for name, value in files.items():
        (login / f"{name.replace('__', '-')}.json").write_text(json.dumps(value), encoding="utf-8")
    return login


def test_a_lid_session_is_found_under_its_older_name_until_it_is_written(node, tmp_path):
    """MUTATION: no fallback in `get` - red; the older row not removed on `set` - the deleted
    session comes back, red."""
    login = _login(tmp_path)
    (login / "session-123456789012345.3.json").write_text('"older"', encoding="utf-8")
    (login / "session-555444333222111.0.json").write_text('"older"', encoding="utf-8")
    ids = ["123456789012345_1.3", "555444333222111_1.0", "491700000001.0", "1_1.0"]
    lines = _run(node, tmp_path, [
        {"get": ["session", ids]},
        {"set": {"session": {"123456789012345_1.3": "newer", "555444333222111_1.0": None}, "pre-key": {"7": "k"}}},
        {"get": ["session", ids]},
    ], auth=login)
    before, after = [line["got"] for line in lines if "got" in line]
    assert before == {"123456789012345_1.3": "older", "555444333222111_1.0": "older"}
    assert after == {"123456789012345_1.3": "newer"}
    assert sorted(p.name for p in login.glob("*-*.json")) == ["pre-key-7.json", "session-123456789012345_1.3.json"]


def test_no_message_secret_is_stored(node, tmp_path):
    """MUTATION: pass `message-secret` through - red."""
    login = _login(tmp_path)
    _run(node, tmp_path, [{"set": {"message-secret": {"A": "s"}}},
                          {"set": {"message-secret": {"B": "s"}, "tctoken": {"C": "t"}}}], auth=login)
    assert sorted(p.name for p in login.glob("*-*.json")) == ["tctoken-C.json"]


# -- the real package on a login of Baileys 6 ----------------------------------------------------

@pytest.fixture
def old_login(tmp_path):
    """({folder: path}, messages, the agent's JID) of the synthetic Baileys 6.7.24 login."""
    data = json.loads((FIXTURES / "login_6x.json").read_text(encoding="utf-8"))
    folders = {}
    for name, files in data["folders"].items():
        folders[name] = tmp_path / name
        folders[name].mkdir()
        for file, content in files.items():
            (folders[name] / file).write_text(json.dumps(content), encoding="utf-8")
    return folders, data["messages"], data["agent"]


@pytest.fixture
def real_package():
    _need((REAL / "lib" / "index.js").is_file(), "the installed bridge packages (npm ci in vaf/whatsapp_node)")
    return str(REAL / "lib" / "index.js")


def test_an_old_login_goes_on_under_the_real_package(node, tmp_path, old_login, real_package):
    """A chat under a number and a chat under a LID: each reads the next message and is
    answered, with nobody re-sending anything, and the older LID row is gone afterwards.
    MUTATION: no fallback in `get('session')` - the LID chat cannot be read, red."""
    folders, messages, agent = old_login
    steps = []
    for m in messages:
        steps += [{"decrypt": m}, {"encrypt": {"jid": m["jid"], "text": "answer to " + m["peer"],
                                               "peer": str(folders[m["peer"]]), "sender": agent}}]
    said = [line for line in _run(node, tmp_path, steps, auth=folders["agent"], real=real_package) if line["type"] == "fake"]
    assert [m["jid"].split("@")[1] for m in messages] == ["s.whatsapp.net", "lid"]
    expected = []
    for m in messages:
        expected += [{"type": "fake", "from": m["jid"], "text": m["text"]},
                     {"type": "fake", "to": m["jid"], "read": "answer to " + m["peer"]}]
    assert said == [*expected, {"type": "fake", "done": True}]
    sessions = sorted(p.name for p in folders["agent"].glob("session-*.json"))
    assert sessions == ["session-123456789012345_1.0.json", "session-491700000001.0.json"]


def test_what_baileys_7_writes_says_no_time(node, tmp_path, old_login, real_package):
    """What `carryOverKeys` tells the two majors apart by: `used` is a time in milliseconds in a
    row of Baileys 6 and none after one message under the installed package."""
    folders, messages, _ = old_login
    path = folders["agent"] / "session-491700000001.0.json"
    used = lambda: [s["indexInfo"]["used"] for s in json.loads(path.read_text(encoding="utf-8"))["_sessions"].values()]
    before = used()
    _run(node, tmp_path, [{"decrypt": messages[0]}], auth=folders["agent"], real=real_package)
    assert min(before) > 1e12 and max(used()) < 1e6


@pytest.mark.parametrize("newer", ["number", "number under Baileys 7", "LID"])
def test_the_session_a_chat_used_last_goes_on_under_the_lid(node, tmp_path, old_login, real_package, newer):
    """Baileys 6 left a session under the number and one under the LID of the same contact, and
    the contact writes from the LID now, with the session used last. MUTATION: offer the older
    LID row whatever the number's says - the newer number is red (BadMac); never offer it
    beside a number's - the newer LID is red; compare what Baileys 7 wrote as a time - red."""
    folders, messages, _ = old_login
    agent, (by_number, by_lid) = folders["agent"], messages
    mine, other = (by_number, by_lid) if newer != "LID" else (by_lid, by_number)
    row = {m["jid"]: json.loads((agent / f"session-{m['jid'].split('@')[0]}.0.json").read_text(encoding="utf-8")) for m in messages}
    for path in agent.glob("session-*.json"):
        path.unlink()
    for m, name, used in ((mine, "555444333222111" if newer == "LID" else "491700000001", 1 if "7" in newer else 1_798_000_002_000),
                          (other, "491700000001" if newer == "LID" else "555444333222111", 1_798_000_001_000)):
        for session in row[m["jid"]]["_sessions"].values():
            session["indexInfo"]["used"] = used
        (agent / f"session-{name}.0.json").write_text(json.dumps(row[m["jid"]]), encoding="utf-8")
    lines = _run(node, tmp_path, [{"pair": {"lid": STRANGER_LID, "pn": NUMBER_JID}}, {"decrypt": {**mine, "jid": STRANGER_LID}}],
                 auth=agent, real=real_package)
    assert {"type": "fake", "from": STRANGER_LID, "text": mine["text"]} in lines
    assert (agent / "session-555444333222111_1.0.json").is_file() and not (agent / "session-555444333222111.0.json").exists()


def test_the_real_socket_reads_the_first_answer(node, tmp_path, real_package):
    """The library's own socket and compiled core under the bridge's settings, against a server on
    this machine: its empty handshake is read and refused as one (400). MUTATION: a logger without
    `level` - the core fails on the first frame and the connection closes without a code, red."""
    log = []
    lines = _run(node, tmp_path, socket=real_package, log=log)
    assert [line["statusCode"] for line in _of(lines, "connection_closed")] == [400], "".join(log)
    assert "closed without a status code" not in "".join(log)


@pytest.mark.parametrize("name, command, kind, expected", [
    ("offer.pdf", {"cmd": "send_document", "caption": "Here is the offer"}, "documentMessage",
     {"caption": "Here is the offer", "fileName": "offer.pdf"}),
    ("offer.pdf", {"cmd": "send_document", "caption": ""}, "documentMessage", {"caption": None}),
    ("reply.ogg", {"cmd": "send_voice"}, "audioMessage", {"ptt": True, "mimetype": "audio/ogg; codecs=opus"}),
    ("reply.wav", {"cmd": "send_voice"}, "audioMessage", {"ptt": None, "mimetype": "audio/mpeg"}),
])
def test_what_goes_with_a_file_is_in_the_message(node, tmp_path, real_package, name, command, kind, expected):
    """The message the real package builds. MUTATION: `caption` or the voice mark as a send
    option - neither is in the message, red; the voice mark on every audio file - red."""
    path = tmp_path / name
    path.write_bytes(b"OggS" + bytes(60))
    lines = _run(node, tmp_path, [{"emit": "connection.update", "data": {"connection": "open"}}], built=real_package,
                 ask=[({"to": NUMBER_JID, "path": str(path), "req_id": "r1", **command}, "send_result")])
    assert _of(lines, "send_result")[0]["success"], lines
    [message] = [line["message"][kind] for line in lines if "sent" in line]
    # An empty field is left out, "" or false, depending on the library's version.
    assert {key: message.get(key) or None for key in expected} == expected


def test_the_stand_in_offers_what_the_real_package_offers(node, real_package):
    """The names the bridge imports exist in the installed package. MUTATION: import a name
    7.x does not have - red."""
    names = re.search(r"^import \{([^}]+)\} from \"@whiskeysockets/baileys\";", BRIDGE.read_text(encoding="utf-8"), re.M)[1]
    names = [n.strip() for n in names.split(",")]
    code = ("const p = await import(require('url').pathToFileURL(process.argv[1]));"
            "console.log(JSON.stringify(process.argv.slice(2).filter((n) => p[n] === undefined)))")
    out = subprocess.run([node, "-e", f"(async () => {{ {code} }})()", real_package, *names],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert json.loads(out.stdout) == [], out.stderr
