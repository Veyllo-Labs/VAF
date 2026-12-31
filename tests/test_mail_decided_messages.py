# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A mail that was sent, discarded or undone gives its message bytes back.

The outbox keeps the built message (`raw_b64`, attachments included) in the row of the op, for
as long as it can still be sent. The state that ends that takes the bytes along, in one step,
and leaves what the chat card shows. Stores live in ``tmp_path``, the sender is a fake.
"""
import asyncio
import base64
import os
import sqlite3
import time
from types import SimpleNamespace

import pytest

import vaf.mail.crypto as mail_crypto
from vaf.mail import case_token, sender, supervisor
from vaf.mail import store as mail_store
from vaf.mail.imap_client import NullImapClient
from vaf.mail.parser import ParsedMessage
from vaf.mail.service import MailService
from vaf.mail.store import MailStore
from vaf.mail.writeback import MAX_ATTEMPTS, OpExecutor

_SCOPE = "12345678-1234-1234-1234-123456789abc"
_ACCOUNT = {"provider": "imap", "account_id": "bob@example.com", "email": "bob@example.com"}
_PDF = b"%PDF-1.4 unit test body\x00\xff" * 40


@pytest.fixture(autouse=True)
def _pinned(monkeypatch):
    monkeypatch.setattr(mail_crypto, "_cached_key", os.urandom(32))
    monkeypatch.setattr(case_token, "_root_secret", lambda: "unit-test-root-secret-of-thirty-two-bytes")


def _service(base_dir, scope=_SCOPE):
    service = MailService.__new__(MailService)
    service.user_scope_id = scope
    service.store = MailStore(scope, base_dir=base_dir)
    service.store.upsert_account("bob@example.com", "imap", "bob@example.com")
    return service


@pytest.fixture()
def svc(tmp_path):
    service = _service(tmp_path)
    yield service
    service.store.close()


def _queue(svc, hold=False, undo=0):
    return svc.queue_send("bob@example.com", "Anna Berg <anna@example.com>", "Angebot", "Hallo Anna",
                          cc="cc@example.com", bcc="bcc@example.com", undo_seconds=undo, hold=hold,
                          attachments=[{"filename": "offer.pdf", "content_type": "application/pdf",
                                        "payload": _PDF}],
                          attachment_meta=[{"filename": "offer.pdf"}], chat_session_id="chat-a")["op_id"]


def _drain(svc, monkeypatch, *results):
    """One outbox run per result; what the sender was handed each time."""
    handed, left = [], list(results)
    monkeypatch.setattr(sender, "send", lambda msg: handed.append(msg.raw_bytes) or left.pop(0))
    for _ in results:
        OpExecutor(svc.store, svc.store.account_pk("bob@example.com"), NullImapClient(), _ACCOUNT,
                   _SCOPE).process(write_enabled=False, now_ts=int(time.time()) + 60)
    return handed


OK = sender.SendResult(True, "ok", handed_off=True)
REFUSED = sender.SendResult(False, "permanent", error="refused")


def _delivered(svc, monkeypatch):
    op = _queue(svc)
    assert base64.b64encode(_PDF)[:40] in _drain(svc, monkeypatch, OK)[0].replace(b"\n", b"")
    return op


def _discarded(svc, _monkeypatch):
    op = _queue(svc, hold=True)
    assert svc.discard_draft(op)
    return op


def _replaced(svc, _monkeypatch):
    op = _queue(svc, hold=True)
    assert svc.discard_draft(op, replaced_by="mail:99")
    return op


def _undone(svc, _monkeypatch):
    op = _queue(svc, undo=30)
    assert svc.cancel_send(op)
    return op


def _dropped_after_a_failure(svc, monkeypatch):
    op = _queue(svc)
    _drain(svc, monkeypatch, REFUSED)
    assert svc.store.mark_op(op, "cancelled", expect_state="failed")     # DELETE /api/mail/ops/{id}
    return op


WAYS = {"sent": _delivered, "discarded": _discarded, "replaced": _replaced, "undone": _undone,
        "dropped": _dropped_after_a_failure}


@pytest.mark.parametrize("way", WAYS)
def test_a_decided_mail_keeps_what_the_card_shows_and_not_its_message(svc, monkeypatch, way):
    """MUTATION: leave ``json_remove`` out of any one of the four statements - red for its way;
    remove `$.body` or `$.attachments` as well - red."""
    before = svc.get_chat_draft(_queue(svc, hold=True))
    op = WAYS[way](svc, monkeypatch)
    assert "raw_b64" not in svc.store.get_op(op)["payload"]
    after = svc.get_chat_draft(op)
    assert after["state"] == {"undone": "discarded", "dropped": "discarded"}.get(way, way)
    assert after["replaced_by"] == ("mail:99" if way == "replaced" else "")
    for card in (before, after):
        for field in ("op_id", "state", "decided_at", "created_at", "replaced_by"):
            card.pop(field)
    assert after == before
    assert (after["body"], after["attachments"]) == ("Hallo Anna", ["offer.pdf"])


def test_a_mail_that_can_still_be_sent_keeps_its_bytes(svc, monkeypatch):
    """A failed one is sent again with the identical bytes. MUTATION: put ``failed`` into
    `_FINAL_STATES` - red."""
    op = _queue(svc, hold=True)
    held = svc.store.get_op(op)["payload"]["raw_b64"]

    def state():
        row = svc.store.get_op(op)
        assert row["payload"]["raw_b64"] == held
        return row["state"]
    assert svc.approve_draft(op) and state() == "pending"
    assert svc.store.claim_op(op) and state() == "sending"
    assert svc.store.mark_op(op, "failed", error="no", expect_state="sending") and state() == "failed"
    assert svc.store.mark_op(op, "pending", expect_state="failed")
    first = _drain(svc, monkeypatch, REFUSED)
    assert state() == "failed"
    assert svc.store.mark_op(op, "pending", expect_state="failed")       # the retry route
    assert first == _drain(svc, monkeypatch, OK) == [base64.b64decode(held)]
    assert svc.store.get_op(op)["state"] == "done"


class _Failing(sqlite3.Connection):
    """A connection whose nth commit from `arm` on fails, as at a crash."""
    left = 0

    def commit(self):
        if _Failing.left:
            _Failing.left -= 1
            if not _Failing.left:
                raise sqlite3.OperationalError("disk I/O error")
        super().commit()


@pytest.mark.parametrize("nth", [1, 2, 3])
@pytest.mark.parametrize("final", ["mark_op", "discard_op", "replaced", "cancel_op"])
def test_a_crash_leaves_the_old_state_with_the_bytes_or_the_new_one_without(tmp_path, monkeypatch, final, nth):
    """Whichever commit of the change does not happen. MUTATION: remove the bytes in an UPDATE
    with its own commit, before or after the one of the state - red."""
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "factory": _Failing}))
    svc = _service(tmp_path)
    op = _queue(svc, hold=final in ("discard_op", "replaced"))
    if final == "mark_op":
        assert svc.store.claim_op(op)
    old = svc.store.get_op(op)["state"]
    change = {"mark_op": lambda: svc.store.mark_op(op, "done"),
              "discard_op": lambda: svc.store.discard_op(op),
              "replaced": lambda: svc.store.discard_op(op, replaced_by="mail:99"),
              "cancel_op": lambda: svc.store.cancel_op(op)}[final]
    _Failing.left = nth
    try:
        change()
    except sqlite3.OperationalError:
        pass
    finally:
        _Failing.left = 0
        svc.store.close()
    after = MailStore(_SCOPE, base_dir=tmp_path)
    row = after.get_op(op)
    after.close()
    assert ("raw_b64" in row["payload"]) is (row["state"] == old)
    if nth == 1:
        assert row["state"] == old


def test_nothing_leaves_a_final_state(svc, monkeypatch):
    """An undo or a delivery between the outbox reading an op and writing its state wins: the row
    has no message any more, and one parked as failed would offer an empty one for sending.
    MUTATION: drop ``expect_state`` from the attempts cap or the unknown kind in
    `OpExecutor.process` - red; drop the
    state from either UPDATE of `reclaim_stale_ops` - red."""
    store, apk = svc.store, svc.store.account_pk("bob@example.com")
    worn, sent = _queue(svc), _queue(svc)
    flags, strange = store.enqueue_op(apk, "flags", {}), store.enqueue_op(apk, "strange", {})
    conn = store._conn()
    conn.execute("UPDATE ops SET attempts=? WHERE id=?", (MAX_ATTEMPTS, worn))
    conn.execute("UPDATE ops SET state='sending', updated_at='2020-01-01T00:00:00+00:00' WHERE id IN (?,?)",
                 (sent, flags))
    conn.commit()
    listed = store.pending_ops(apk, now_ts=int(time.time()) + 60)
    monkeypatch.setattr(store, "pending_ops", lambda *_a, **_k: (
        svc.cancel_send(worn) and store.cancel_op(strange) and listed))

    class _Finishing:
        """The other worker finishes right after the stale ones were read."""

        def execute(self, sql, args=()):
            rows = conn.execute(sql, args)
            if sql.startswith("SELECT id, kind FROM ops"):
                rows = [dict(r) for r in rows.fetchall()]
                for op in (sent, flags):
                    conn.execute("UPDATE ops SET state='done', payload='{}' WHERE id=?", (op,))
                conn.commit()
                return type("Rows", (), {"fetchall": lambda _self: rows})()
            return rows

        def __getattr__(self, name):
            return getattr(conn, name)
    real = store.reclaim_stale_ops

    def reclaim(*args):
        monkeypatch.setattr(store, "_conn", _Finishing)
        try:
            return real(*args)
        finally:
            monkeypatch.setattr(store, "_conn", lambda: conn)
    monkeypatch.setattr(store, "reclaim_stale_ops", reclaim)
    monkeypatch.setattr(sender, "send", lambda _msg: pytest.fail("nothing is left to send"))
    stats = OpExecutor(store, apk, NullImapClient(), _ACCOUNT, _SCOPE).process(write_enabled=True)
    assert [store.get_op(op)["state"] for op in (worn, strange, sent, flags)] == [
        "cancelled", "cancelled", "done", "done"]
    assert stats["done"] == 0


def test_every_connection_overwrites_what_it_deletes(tmp_path, monkeypatch):
    """The statement is asserted, not its effect: many SQLite builds do it by default. MUTATION:
    remove the pragma - red."""
    said, connect = [], sqlite3.connect

    class Recording(sqlite3.Connection):
        def execute(self, sql, *args):
            said.append(sql)
            return super().execute(sql, *args)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "factory": Recording}))
    MailStore(_SCOPE, base_dir=tmp_path).close()
    assert "PRAGMA secure_delete=ON" in said


# ── the file gets smaller ────────────────────────────────────────────────────

MIB = 1024 * 1024


@pytest.fixture()
def roomy(svc, monkeypatch):
    """A store whose file is mostly unused space: a large mail that was discarded, next to one
    that still waits."""
    monkeypatch.setattr(mail_store, "COMPACT_MIN_FREE", MIB)
    svc.waiting = _queue(svc, hold=True)
    large = svc.queue_send("bob@example.com", "anna@example.com", "Bilder", "x", undo_seconds=0, hold=True,
                           attachments=[{"filename": "a.bin", "content_type": "application/octet-stream",
                                         "payload": os.urandom(2 * MIB)}])["op_id"]
    account = svc.store.account_pk("bob@example.com")
    folder = svc.store.upsert_folder(account, "INBOX", special_use="\\Inbox")
    svc.found = svc.store.ingest_message(
        account, folder, 1, ParsedMessage(message_id="<a@example.com>", subject="Zimtschnecken",
                                          from_addr="anna@example.com", to_addrs="bob@example.com",
                                          date_ts=1_700_000_000, body_text="hello"), server_flags=[])
    assert svc.discard_draft(large)
    return svc


def _size(store):
    store._conn().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    return store.db_path.stat().st_size


def test_unused_space_goes_back_to_the_disk(roomy):
    """And everything else stays, the search included. MUTATION: remove the ``VACUUM`` - red."""
    store = roomy.store
    before, waiting = _size(store), store.get_op(roomy.waiting)
    assert before > 2 * MIB
    assert store.maybe_compact() is True
    assert store.db_path.stat().st_size < MIB
    assert store.get_op(roomy.waiting) == waiting
    assert [m["id"] for m in store.search("Zimtschnecken")] == [roomy.found]
    assert store._conn().execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def _little_unused(svc, monkeypatch):
    monkeypatch.setattr(mail_store, "COMPACT_MIN_FREE", 8 * MIB)


def _a_mail_is_leaving(svc, _monkeypatch):
    assert svc.store.claim_op(_queue(svc))


def _full_disk(svc, monkeypatch):
    monkeypatch.setattr(mail_store.shutil, "disk_usage", lambda _path: SimpleNamespace(free=100))


def _done_today(svc, _monkeypatch):
    svc.store._mark_run("compact_last_run")


@pytest.mark.parametrize("why", [_little_unused, _a_mail_is_leaving, _full_disk, _done_today])
def test_the_file_is_left_alone(roomy, monkeypatch, why):
    """MUTATION: remove any one of the four conditions in `maybe_compact` - red."""
    why(roomy, monkeypatch)
    before = _size(roomy.store)
    assert roomy.store.maybe_compact() is False
    assert _size(roomy.store) == before
    if why is not _done_today:
        assert not roomy.store._ran_lately("compact_last_run"), "a day is used up by an attempt alone"


def test_a_failed_attempt_is_not_repeated_the_same_day(roomy, monkeypatch):
    """MUTATION: let the error out, or write the marker after the ``VACUUM`` - red."""
    conn, asked = roomy.store._conn(), []

    class Full:
        def execute(self, sql, *args):
            if sql == "VACUUM":
                asked.append(sql)
                raise sqlite3.OperationalError("database or disk is full")
            return conn.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(conn, name)
    monkeypatch.setattr(roomy.store, "_conn", Full)
    assert roomy.store.maybe_compact() is False and roomy.store.maybe_compact() is False
    assert asked == ["VACUUM"]
    conn.execute("UPDATE schema_meta SET value='2020-01-01T00:00:00+00:00' WHERE key='compact_last_run'")
    conn.commit()
    monkeypatch.setattr(roomy.store, "_conn", lambda: conn)
    assert roomy.store.maybe_compact() is True


# ── when it runs ─────────────────────────────────────────────────────────────

_OTHER, _NO_MAIL = "22222222-1234-1234-1234-123456789abc", "33333333-1234-1234-1234-123456789abc"


@pytest.fixture()
def sweep(tmp_path, monkeypatch):
    """One sweep's end over two accounts of one scope, one of another, and one without a store."""
    monkeypatch.setattr("vaf.core.platform.Platform.data_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(supervisor, "_drain_sends", lambda *_a: {"ok": True})
    monkeypatch.setattr(supervisor.MailSyncSupervisor, "_ensure_idle_watchers", lambda _self, _wanted: None)
    accounts = [(_SCOPE, "bob", {"account_id": "bob@example.com"}),
                (_SCOPE, "bob", {"account_id": "second@example.com", "auto_sync_enabled": False}),
                (_OTHER, None, {"account_id": "alice@example.com", "auto_sync_enabled": False}),
                (_NO_MAIL, None, {"account_id": "new@example.com"})]
    for scope in (_SCOPE, _OTHER):
        _service(tmp_path, scope).store.close()

    async def run():
        await supervisor.MailSyncSupervisor().after_sweep(accounts, accounts[:1], [{"ok": True}])
    return lambda: asyncio.run(run())


def test_every_scope_with_a_store_is_tidied_once_after_a_sweep(sweep, tmp_path, monkeypatch):
    """A damaged one does not stop the next, and none is created. MUTATION: walk ``wanted`` in
    `after_sweep` - red; walk the accounts, not the scopes - red; drop `MailStore.exists` in
    `_tidy_store` - red; let its error out - red."""
    asked = []

    def compact(store):
        asked.append(store.user_scope_id)
        raise RuntimeError("damaged")
    monkeypatch.setattr(MailStore, "maybe_compact", compact)
    sweep()
    assert asked == [_SCOPE, _OTHER]
    assert not (tmp_path / "scopes" / _NO_MAIL).exists()
