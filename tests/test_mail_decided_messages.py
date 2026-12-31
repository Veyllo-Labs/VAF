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
import threading
import time
from types import SimpleNamespace

import pytest

import vaf.mail.crypto as mail_crypto
from vaf.mail import case_token, sender, supervisor, writeback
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
    Nor is it counted. MUTATION: drop ``expect_state`` from the attempts cap or the unknown kind in
    `OpExecutor.process`, or count either without asking `mark_op` - red; drop the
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
    real, reclaimed = store.reclaim_stale_ops, []

    def reclaim(*args):
        monkeypatch.setattr(store, "_conn", _Finishing)
        try:
            reclaimed.append(real(*args))
        finally:
            monkeypatch.setattr(store, "_conn", lambda: conn)
    monkeypatch.setattr(store, "reclaim_stale_ops", reclaim)
    monkeypatch.setattr(sender, "send", lambda _msg: pytest.fail("nothing is left to send"))
    stats = OpExecutor(store, apk, NullImapClient(), _ACCOUNT, _SCOPE).process(write_enabled=True)
    assert [store.get_op(op)["state"] for op in (worn, strange, sent, flags)] == [
        "cancelled", "cancelled", "done", "done"]
    assert (stats["done"], stats["failed"], reclaimed) == (0, 0, [0])
    conn.execute("UPDATE ops SET state='sending', updated_at='2020-01-01T00:00:00+00:00' WHERE id=?", (flags,))
    conn.commit()
    assert real(apk) == 1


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



class _Compaction:
    """A real ``VACUUM`` of the store by another connection, held in the middle until `release`."""

    def __init__(self, path):
        self.path, self.step, self.held, self.open = path, threading.Semaphore(0), threading.Event(), False
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()
        while not self._locks():
            assert self.held.wait(20)
            self.held.clear()       # the handler runs before VACUUM takes the store too
            self.step.release()

    def _run(self):
        conn = sqlite3.connect(self.path, timeout=20)
        conn.set_progress_handler(self._pause, 50)
        conn.execute("VACUUM")
        conn.close()

    def _pause(self):
        if not self.open:
            self.held.set()
            self.step.acquire(timeout=20)
        return 0

    def _locks(self):
        probe = sqlite3.connect(self.path, timeout=0)
        try:
            probe.execute("BEGIN IMMEDIATE")
            return False
        except sqlite3.OperationalError:
            return True
        finally:
            probe.close()

    def release(self):
        self.open = True
        self.step.release()
        self.worker.join(20)


@pytest.fixture()
def held(roomy, monkeypatch):
    """One queued mail, and `begin`: a compaction that holds the store well past the wait of an
    ordinary write (20 ms here) and ends by itself."""
    out = SimpleNamespace(op=_queue(roomy), holds=[], handed=[], answer=OK)
    roomy.store._conn().execute("PRAGMA busy_timeout=20")

    def begin():
        if not out.holds:
            out.holds.append(_Compaction(roomy.store.db_path))
            threading.Timer(0.3, out.holds[0].release).start()
    out.begin = begin
    monkeypatch.setattr(sender, "send", lambda msg: out.handed.append(msg) or out.during() or out.answer)
    out.during = lambda: None
    out.run = lambda: OpExecutor(roomy.store, roomy.store.account_pk("bob@example.com"), NullImapClient(),
                                 _ACCOUNT, _SCOPE).process(write_enabled=False, now_ts=int(time.time()) + 60)
    yield out
    for hold in out.holds:
        hold.release()


@pytest.mark.parametrize("since", ["the transport", "the last write"])
@pytest.mark.parametrize("became", ["sent", "unanswered"])
def test_what_became_of_a_send_is_recorded_after_a_compaction(roomy, held, monkeypatch, since, became):
    """It was claimed right before the compaction took the store. One the server never answered
    keeps that, so nobody is offered to send it again. MUTATION: write without `_recorded` in any
    place of `_op_send` or of `process` - red."""
    store = roomy.store
    if became == "unanswered":
        held.answer = sender.SendResult(False, "ambiguous", handed_off=True, error="gone")
    if since == "the transport":
        held.during = held.begin
    else:
        mark = store.mark_op
        monkeypatch.setattr(store, "mark_op", lambda *a, **k: held.begin() or mark(*a, **k))
    held.run()
    state, delivery, error = ("failed", "ambiguous", "gone") if became == "unanswered" else ("done", "sent", "")
    assert len(held.handed) == len(held.holds) == 1
    assert roomy.send_outcome(held.op) == {"state": state, "delivery": delivery, "error": error,
                                           "message_id": held.handed[0].message_id}
    assert ("raw_b64" in store.get_op(held.op)["payload"]) is (state == "failed")
    assert store._conn().execute("PRAGMA busy_timeout").fetchone()[0] == 20


@pytest.mark.parametrize("retried", [False, True], ids=["parked", "parked and retried"])
def test_a_mail_that_left_is_done_whatever_was_decided_meanwhile(roomy, held, retried):
    """A delivery longer than the lease is parked as interrupted, and the person may ask for
    another try before it ends. It is not sent again. MUTATION: take ``failed`` or ``pending`` out
    of the states of ``done`` in `process` - red; keep the error - red."""
    store, account = roomy.store, roomy.store.account_pk("bob@example.com")

    def during():
        assert store.reclaim_stale_ops(account, lease_seconds=-5) == 1
        assert not retried or store.mark_op(held.op, "pending", expect_state="failed")
    held.during = during
    held.run()
    held.run()
    assert len(held.handed) == 1
    outcome = roomy.send_outcome(held.op)
    assert (outcome["state"], outcome["delivery"], outcome["error"]) == ("done", "sent", "")


def test_a_late_failure_does_not_touch_another_try(roomy, held):
    """Parked, retried and claimed by a second worker, while the first still waited for a refusal:
    re-armed by that, it would leave twice. MUTATION: write the outcome without ``attempts`` in
    `process` - red; let `mark_op` ignore it - red."""
    store, account = roomy.store, roomy.store.account_pk("bob@example.com")
    held.answer = sender.SendResult(False, "transient", error="busy")

    def during():
        store.reclaim_stale_ops(account, lease_seconds=-5)
        store.mark_op(held.op, "pending", expect_state="failed")
        assert store.claim_op(held.op)
    held.during = during
    held.run()
    row = store.get_op(held.op)
    assert (row["state"], row["attempts"]) == ("sending", 2)


def test_a_try_knows_its_number(roomy, held, monkeypatch):
    """Tried by another worker since it was listed: left for the next run, so the outcome is never
    written under a wrong number. MUTATION: claim without ``attempts`` in `process` - red; let
    `claim_op` ignore it - red."""
    store = roomy.store
    listed = store.pending_ops(now_ts=int(time.time()) + 60)
    assert store.claim_op(held.op) and store.mark_op(held.op, "pending", expect_state="sending")
    with monkeypatch.context() as patch:
        patch.setattr(store, "pending_ops", lambda *_a, **_k: listed)
        held.run()
    assert held.handed == [] and store.get_op(held.op)["state"] == "pending"
    held.answer = sender.SendResult(False, "transient", error="busy")
    held.run()
    assert len(held.handed) == 1 and store.get_op(held.op)["state"] == "pending"


def test_all_writes_of_one_send_share_the_wait(roomy, held, monkeypatch):
    """And the next send has its own; afterwards the usual wait is back, after an error too.
    MUTATION: start the wait anew for each write - red; never start it anew - red; do not put the
    usual one back - red."""
    store, clock, waits = roomy.store, [1000.0], []
    monkeypatch.setattr(writeback, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    _queue(roomy)

    def usual():
        return store._conn().execute("PRAGMA busy_timeout").fetchone()[0]

    def slow(write):
        def timed(*args, **kwargs):
            waits.append(usual())
            clock[0] += 450
            if write.__name__ == "mark_op" and len(waits) == 4:
                raise sqlite3.OperationalError("database is locked")
            return write(*args, **kwargs)
        return timed
    monkeypatch.setattr(store, "mark_sent_delivery", slow(store.mark_sent_delivery))
    monkeypatch.setattr(store, "mark_op", slow(store.mark_op))
    held.run()
    assert len(held.handed) == 2 and waits == [600_000, 150_000, 600_000, 150_000]
    assert usual() == 20


def test_a_transaction_left_open_does_not_refuse_the_outcome(svc):
    """SQLite refuses a write in one that has read an older state at once, without waiting.
    MUTATION: remove the ``rollback`` in `_recorded` - red."""
    op, conn = _queue(svc), svc.store._conn()
    conn.execute("BEGIN")
    conn.execute("SELECT * FROM ops").fetchall()
    other = MailStore(_SCOPE, base_dir=svc.store.db_path.parents[2])
    other.upsert_account("else@example.com", "imap", "else@example.com")
    executor = OpExecutor(svc.store, 1, NullImapClient(), _ACCOUNT, _SCOPE)
    assert executor._recorded(lambda: svc.store.mark_op(op, "failed"))
    other.close()


def test_a_bounce_stays_the_last_word(svc):
    """MUTATION: let ``sent`` replace it in `mark_sent_delivery` - red."""
    op, account = _queue(svc), svc.store.account_pk("bob@example.com")
    mail = svc.store.get_op(op)["payload"]["message_id"]
    assert svc.store.mark_sent_delivery(account, mail, "bounced")
    svc.store.mark_sent_delivery(account, mail, "sent")
    assert svc.send_outcome(op)["delivery"] == "bounced"


def test_an_op_without_its_message_is_never_sent(svc, monkeypatch):
    """An older VAF on the same store may re-arm a decided op. MUTATION: hand the sender an empty
    message in `_op_send` - red."""
    op = _queue(svc)
    assert svc.cancel_send(op)
    for _retry in range(2):
        svc.store._conn().execute("UPDATE ops SET state='pending' WHERE id=?", (op,))
        svc.store._conn().commit()
        assert _drain(svc, monkeypatch, OK) == []
        row = svc.store.get_op(op)
        assert (row["state"], row["payload"]["last_error"]) == (
            "failed", "this mail was already sent or discarded; nothing was sent now")


def _log_size(store):
    return store.db_path.with_name("mail.db-wal").stat().st_size


def test_the_log_is_emptied_once_a_day(roomy, monkeypatch):
    """What was removed is gone from it, also while a flag waits for good: where writes to the
    server are off, no run takes it. MUTATION: leave the checkpoint out - red; ask for no marker -
    red; ask for ops of every kind - red."""
    store = roomy.store
    store.enqueue_op(store.account_pk("bob@example.com"), "flags", {"folder": "INBOX", "uid": 1})
    assert _log_size(store) > 0
    assert store.maybe_empty_log() is True and _log_size(store) == 0
    assert _queue(roomy, hold=True)
    assert store.maybe_empty_log() is False and _log_size(store) > 0


@pytest.mark.parametrize("state", ["pending", "sending"])
def test_the_log_stays_while_a_mail_is_leaving(svc, state):
    """MUTATION: take either state out of `maybe_empty_log` - red."""
    op = _queue(svc, undo=30)
    assert state == "pending" or svc.store.claim_op(op)
    assert svc.store.maybe_empty_log() is False and _log_size(svc.store) > 0
    assert not svc.store._ran_lately("log_last_run")


def test_a_log_somebody_still_reads_is_emptied_at_the_next_sweep(svc):
    """MUTATION: keep the marker of an attempt that was held off - red."""
    reader = sqlite3.connect(svc.store.db_path)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM ops").fetchall()
    svc.store._conn().execute("PRAGMA busy_timeout=20")
    _queue(svc, hold=True)
    assert svc.store.maybe_empty_log() is False
    reader.close()
    assert svc.store.maybe_empty_log() is True and _log_size(svc.store) == 0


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
    `_tidy_store` - red; let its error out - red; leave `maybe_empty_log` out - red."""
    asked = []

    def compact(store):
        asked.append(store.user_scope_id)
        raise RuntimeError("damaged")
    monkeypatch.setattr(MailStore, "maybe_compact", compact)
    sweep()
    assert asked == [_SCOPE, _OTHER]
    monkeypatch.setattr(MailStore, "maybe_compact", lambda _store: False)
    monkeypatch.setattr(MailStore, "maybe_empty_log", lambda store: asked.append(store.user_scope_id))
    sweep()
    assert asked == [_SCOPE, _OTHER] * 2
    assert not (tmp_path / "scopes" / _NO_MAIL).exists()
