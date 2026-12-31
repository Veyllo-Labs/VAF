# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A deleted chat takes the drafts that still wait for the person along; an archived one keeps them.

The card in the chat is the only place in the web UI that shows a parked messenger call, so after
the delete nobody would decide on it while its kept file went on counting. Pinned here on the real
stores (the parked calls with their encrypted file copy, the mail outbox), on a scratch home: what
goes, and above all what stays. Nothing is ever sent. Every test names the mutation that turns it
red."""
import gzip
import json
import threading
import time

import pytest
from test_checked_file_is_opened import accounts  # noqa: F401
from timing import wait_until

from vaf.core import channel_message_store as store
from vaf.core import outbound_hold
from vaf.core.config import get_local_admin_scope_id, get_local_admin_username
from vaf.core.session import SessionManager

ALICE = "ab12cd34-0000-4000-8000-0000000000aa"
BOB = "cafe1234-0000-4000-8000-0000000000bb"
NAMES = {ALICE: "alice", BOB: "bob"}
CHAT, OTHER_CHAT = "green123456", "red654321"


@pytest.fixture(autouse=True)
def world(accounts, monkeypatch):  # noqa: F811
    store._reset_announce_state()
    monkeypatch.setattr("vaf.core.agent_events.announce_change", lambda *_a, **_k: None)
    monkeypatch.setattr("vaf.core.thinking_mode._resolve_username_for_scope", NAMES.get)


def _name(scope):
    return NAMES.get(scope) or get_local_admin_username()


def _chat(chat=CHAT, scope=ALICE):
    """A stored chat with one message; `scope` None leaves the owner out of the record."""
    manager = SessionManager()
    session = manager.new(name="A chat", user_scope_id=scope)
    session.id = chat
    session.add_message("user", "please write to Anna")
    manager.save(session)
    return manager


def _call(chat=CHAT, scope=ALICE):
    """A parked WhatsApp call with a file, and where the copy of the file lies."""
    before = set(_copies(scope))
    entry = store.park_held_send(
        _name(scope), "whatsapp", "send_whatsapp", json.dumps({"to_phone": "+491700000042"}),
        user_scope_id=scope, recipient="+491700000042", preview="here it is", session_id=chat,
        file_name="offer.pdf", file_data=b"%PDF offer")
    [copy] = set(_copies(scope)) - before
    return entry, copy


def _copies(scope):
    return list(store._held_files_dir(_name(scope), scope).glob("*"))


def _mail(chat=CHAT, scope=ALICE):
    from vaf.mail.service import MailService
    service = MailService(scope)
    try:
        service.store.upsert_account("me@example.com", "imap", "me@example.com")
        return service.queue_send("me@example.com", "Anna <anna@example.com>", "Offer", "Hello Anna",
                                  undo_seconds=0, sent_by="agent", hold=True,
                                  chat_session_id=chat)["op_id"]
    finally:
        service.store.close()


def _states(chat=CHAT, scope=ALICE):
    return {row["ref"]: row["state"] for row in outbound_hold.chat_drafts(_name(scope), scope, chat)}


@pytest.mark.parametrize("scope", [ALICE, None], ids=["an account", "no owner in the record"])
def test_deleting_a_chat_discards_what_waits_in_it(scope):
    """MUTATION: drop the call in `SessionManager.delete` - red; answer None for a record without
    an owner - red for that half."""
    manager = _chat(scope=scope)
    owner = scope or get_local_admin_scope_id()
    (call, copy), mail = _call(scope=owner), _mail(scope=owner)
    assert copy.is_file() and set(_states(scope=owner).values()) == {"held"}
    assert manager.delete(CHAT) is True
    assert _states(scope=owner) == {f"call:{call}": "discarded", f"mail:{mail}": "discarded"}
    assert not copy.exists()


def test_a_chat_that_was_archived_keeps_its_drafts_until_it_is_deleted_there():
    """MUTATION: discard in `SessionManager.archive` as well - red; leave the call out of
    `delete_archived` - red."""
    manager = _chat()
    (call, copy), mail = _call(), _mail()
    assert manager.archive(CHAT, user_scope_id=ALICE) is True
    assert _states() == {f"call:{call}": "held", f"mail:{mail}": "held"} and copy.is_file()
    assert manager.delete_archived(CHAT, user_scope_id=ALICE) is True
    assert set(_states().values()) == {"discarded"} and not copy.exists()


def test_a_stray_archived_record_of_another_account_changes_nothing():
    """Alice's archive folder also holds a record of Bob's under the same id. Only her own goes, and
    only her drafts with it. MUTATION: take the owner from the first record found in
    `delete_archived` - red."""
    manager = _chat()
    assert manager.archive(CHAT, user_scope_id=ALICE)
    [own] = manager.archive_dir(ALICE).glob(f"{CHAT}.json*")
    record = manager._read_session_file(own)
    own.unlink()
    with gzip.open(own.with_name(f"{CHAT}.json.gz"), "wt", encoding="utf-8") as f:
        json.dump(record, f)
    record["metadata"]["user_scope_id"] = BOB
    stray = own.with_name(f"{CHAT}.json")
    stray.write_text(json.dumps(record), encoding="utf-8")
    _call(), _call(scope=BOB)
    assert manager.delete_archived(CHAT, user_scope_id=ALICE) is True
    assert stray.is_file() and not own.with_name(f"{CHAT}.json.gz").exists()
    assert list(_states().values()) == ["discarded"] and list(_states(scope=BOB).values()) == ["held"]


@pytest.mark.parametrize("state,stays", [("held", True), ("sending", True), ("discarded", False), (None, False)])
def test_the_cleanup_keeps_a_thinking_chat_with_an_open_draft(state, stays):
    """MUTATION: drop the question in `_clean_old_thinking_sessions` - red; ask for `_ACTIONABLE`
    in `open_chat_drafts` - red (the one on its way)."""
    from vaf.core.garbage_collector import GarbageCollector
    manager = _chat()
    [path] = manager.storage_dir.glob(f"{CHAT}.json*")
    record = manager._read_session_file(path)
    record["metadata"]["source"] = "thinking"
    record["updated_at"] = "2020-01-01T00:00:00"
    path.write_text(json.dumps(record), encoding="utf-8")
    if state:
        entry = _call()[0]
        if state != "held":
            store.settle_held_send(entry, "alice", state, ALICE)
    GarbageCollector()._clean_old_thinking_sessions({})
    assert path.exists() is stays
    if state:
        assert list(_states().values()) == [state]


@pytest.mark.parametrize("which", ["calls", "mails"])
def test_a_store_the_cleanup_cannot_read_keeps_the_chat(monkeypatch, which):
    """It may hold a draft, and the next run asks again. MUTATION: drop ``strict`` at that store in
    `chat_drafts` - red; answer False for the error in `has_waiting_drafts` - red."""
    from vaf.core.garbage_collector import GarbageCollector
    from vaf.mail.service import MailService
    manager = _chat()
    [path] = manager.storage_dir.glob(f"{CHAT}.json*")
    record = manager._read_session_file(path)
    record["metadata"]["source"] = "thinking"
    record["updated_at"] = "2020-01-01T00:00:00"
    path.write_text(json.dumps(record), encoding="utf-8")
    _call() if which == "calls" else _mail()

    def locked(*_a, **_k):
        raise OSError("database is locked")
    with monkeypatch.context() as patch:
        patch.setattr(*((store, "held_sends") if which == "calls" else (MailService, "list_chat_drafts")), locked)
        GarbageCollector()._clean_old_thinking_sessions({})
    assert path.exists() and list(_states().values()) == ["held"]


def test_a_new_chat_with_the_same_id_keeps_its_own_drafts():
    """The step that discards runs in a thread, maybe after the chat was made anew. MUTATION:
    leave ``until`` out of `_discard_waiting_drafts` or of `discard_chat_drafts` - red; take the
    time when the step runs, not at the removal - red."""
    manager = _chat()
    old, later = {f"call:{_call()[0]}", f"mail:{_mail()}"}, []
    assert manager.delete(CHAT, later=later.append) is True
    removed = time.time()
    assert wait_until(lambda: time.time() > removed)      # the clock can stand still for 16 ms
    _chat()
    new = {f"call:{_call()[0]}", f"mail:{_mail()}"}
    later[0]()
    assert _states() == {**dict.fromkeys(old, "discarded"), **dict.fromkeys(new, "held")}


def test_the_drafts_of_other_chats_and_other_accounts_stay():
    """Bob has drafts under the very same chat id, and so has the machine owner. MUTATION: ask
    `pending` without the chat in `discard_chat_drafts` - red; discard with the machine owner's
    scope - red."""
    manager = _chat()
    owner = get_local_admin_scope_id()
    _call(), _mail()
    kept = [_call(chat=OTHER_CHAT)[1], _call(scope=BOB)[1], _call(scope=owner)[1]]
    _mail(chat=OTHER_CHAT), _mail(scope=BOB), _mail(scope=owner)
    assert manager.delete(CHAT) is True
    assert set(_states().values()) == {"discarded"}
    for states in (_states(chat=OTHER_CHAT), _states(scope=BOB), _states(scope=owner)):
        assert list(states.values()) == ["held", "held"]
    assert all(copy.is_file() for copy in kept)


def test_a_draft_on_its_way_is_left_alone(monkeypatch):
    """One call is being sent, one waits after a refusal, one may have left. MUTATION: go by
    `_OPEN` instead of `_ACTIONABLE` in `discard_chat_drafts` - red."""
    manager = _chat()
    ids = {state: _call()[0] for state in ("sending", "failed", "ambiguous")}
    for state, entry in ids.items():
        assert store.settle_held_send(entry, "alice", state, ALICE)
    asked = []
    real = outbound_hold.discard_draft
    monkeypatch.setattr(outbound_hold, "discard_draft",
                        lambda kind, entry, **who: asked.append(entry) or real(kind, entry, **who))
    assert manager.delete(CHAT) is True
    assert _states() == {f"call:{ids['sending']}": "sending", f"call:{ids['failed']}": "discarded",
                         f"call:{ids['ambiguous']}": "discarded"}
    assert ids["sending"] not in asked


def test_a_record_nobody_can_read_goes_and_its_drafts_stay():
    """The chat id alone does not say whose drafts they are. MUTATION: take the machine owner for
    an unreadable record in `_record_owner` - red; let the read error through - red."""
    manager = _chat()
    owner = get_local_admin_scope_id()
    _call(), _call(scope=owner)
    [record] = manager.storage_dir.glob(f"{CHAT}.json*")
    record.write_bytes(b"not a chat")
    assert manager.delete(CHAT) is True and not record.exists()
    assert set(_states().values()) | set(_states(scope=owner).values()) == {"held"}


def test_a_store_that_fails_does_not_keep_the_chat_or_the_next_draft(monkeypatch):
    """MUTATION: let the error of one draft through in `discard_chat_drafts` - red (the other
    draft stays); let the one of the whole step through in `_discard_waiting_drafts` - red."""
    manager = _chat()
    first, second = _call()[0], _call()[0]
    real = outbound_hold.discard_draft

    def locked(kind, entry, **who):
        if entry == second:
            raise OSError("database is locked")
        return real(kind, entry, **who)

    monkeypatch.setattr(outbound_hold, "discard_draft", locked)
    assert manager.delete(CHAT) is True
    assert _states() == {f"call:{first}": "discarded", f"call:{second}": "held"}

    def broken(*_a, **_k):
        raise OSError("disk full")

    manager = _chat(OTHER_CHAT)
    monkeypatch.setattr(outbound_hold, "chat_drafts", broken)
    assert manager.delete(OTHER_CHAT) is True
    assert not list(manager.storage_dir.glob(f"{OTHER_CHAT}.json*"))


def test_a_chat_that_does_not_exist_discards_nothing():
    """MUTATION: discard also when no record was removed - red."""
    manager = _chat(OTHER_CHAT)
    _call()
    assert manager.delete(CHAT) is False
    assert list(_states().values()) == ["held"]


def _ws(monkeypatch, scope, frames):
    """Send `delete_session` frames over one real connection of that account; the answers."""
    import jwt
    from server_app import shared_app
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    import vaf.harness.web_server as web_server

    async def stands(*_a, **_kw):
        return True

    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    monkeypatch.setattr(web_server, "token_account_stands", stands)
    monkeypatch.setattr(web_server, "session_mgr", SessionManager())
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "1", "user_scope_id": scope, "username": _name(scope),
                        "role": "user"}, "s" * 32, algorithm="HS256")
    box = {"replies": []}
    with TestClient(shared_app(), client=("127.0.0.1", 40004)).websocket_connect(
            f"/ws?token={token}") as ws:

        def pump():
            try:
                for frame in frames:
                    ws.send_text(json.dumps({"type": "delete_session", "id": CHAT, **frame}))
                    for _ in range(200):
                        msg = ws.receive_json()
                        if msg.get("type") in ("session_delete_result", "error"):
                            box["replies"].append(msg)
                            break
            except Exception as e:  # noqa: BLE001 - reported by the assert below
                box["error"] = e

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        reader.join(30)
    assert len(box["replies"]) == len(frames), f"missing replies ({box.get('error')!r})"
    return box["replies"]


def test_nothing_fits_between_the_question_and_the_removal(monkeypatch):
    """Unconfirmed, an empty chat goes at once. While the handler judges it another connection is
    ready to fill it, and gets its turn only when the record is gone; discarding the drafts then
    waits in a thread. MUTATION: remove the record in a thread again (`asyncio.to_thread` around
    `session_mgr.delete`) - red; discard on the event loop - red."""
    import asyncio

    import vaf.core.session as session_module
    import vaf.harness.web_server as web_server
    manager = SessionManager()
    chat = manager.new(name="Empty", user_scope_id=ALICE)
    chat.id = CHAT
    manager.save(chat)
    [record] = manager.storage_dir.glob(f"{CHAT}.json*")
    judge, discard = web_server._session_record_exists, session_module._discard_waiting_drafts
    remove = SessionManager.delete
    seen, threads = [], []

    def judged(sid):
        asyncio.get_running_loop().call_soon(lambda: seen.append(record.exists()))
        threads.append(threading.get_ident())
        return judge(sid)

    monkeypatch.setattr(web_server, "_session_record_exists", judged)
    # The thread, too: whether another one is done before the callback runs is chance.
    monkeypatch.setattr(SessionManager, "delete",
                        lambda *a, **k: threads.append(threading.get_ident()) or remove(*a, **k))
    monkeypatch.setattr(session_module, "_discard_waiting_drafts",
                        lambda *a: threads.append(threading.get_ident()) or discard(*a))
    [gone] = _ws(monkeypatch, ALICE, [{}])
    assert (gone["deleted"], gone["needsConfirm"]) == (True, False)
    assert seen == [False]
    judging, removing, discarding = threads
    assert judging == removing != discarding


def test_only_a_delete_that_happened_discards(monkeypatch):
    """Over the web UI's own message: another account and an unconfirmed delete are refused and
    change nothing, the confirmed one discards, and archiving does not. MUTATION: discard before
    the removal, in front of the handler's checks - red."""
    _chat()
    _call(), _mail()
    [refused] = _ws(monkeypatch, BOB, [{"confirmed": True}])
    assert refused["type"] == "error"
    assert set(_states().values()) == {"held"}
    asked, gone = _ws(monkeypatch, ALICE, [{}, {"confirmed": True}])
    assert (asked["deleted"], asked["needsConfirm"]) == (False, True)
    assert (gone["deleted"], gone["needsConfirm"]) == (True, False)
    assert set(_states().values()) == {"discarded"}

    _chat()
    call = _call()[0]
    [kept] = _ws(monkeypatch, ALICE, [{"confirmed": True, "archive": True}])
    assert kept["deleted"] is True and SessionManager().list_archived(user_scope_id=ALICE)
    assert _states()[f"call:{call}"] == "held"
