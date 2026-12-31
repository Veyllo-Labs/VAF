# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Several threads that open one new store at the same moment lose nothing.

Measured before: each connection ran `PRAGMA journal_mode=WAL`, and on a database not yet switched
SQLite answered "database is locked" at once, whatever the connection's timeout. The WhatsApp sender
loop swallows such an error, so the message of that call was missing from the chat.
"""
import sqlite3
import threading

import pytest

from vaf.core import channel_message_store, email_sync_store
from vaf.core.platform import Platform
from vaf.core.sqlite_wal import use_wal

SCOPE = "ab12cd34-0000-4000-8000-000000000001"
THREADS, ROUNDS = 8, 40


def _at_once(call):
    """The errors of THREADS simultaneous calls."""
    errors, gate = [], threading.Barrier(THREADS)

    def run(n):
        gate.wait()
        try:
            call(n)
        except Exception as e:  # noqa: BLE001 - every error is the finding
            errors.append(repr(e))
    threads = [threading.Thread(target=run, args=(n,)) for n in range(THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    return errors


def _mode(path):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("store", ["messages", "mail"])
def test_threads_that_open_a_new_store_lose_nothing(tmp_path, monkeypatch, store):
    """MUTATION: run the pragma without the except in `use_wal` -> "database is locked", red.
    MUTATION: run the pragma in the store itself again -> red."""
    for i in range(ROUNDS):
        base = tmp_path / str(i)
        base.mkdir()
        monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda base=base: base))
        if store == "messages":
            assert _at_once(lambda n: channel_message_store.append_message(
                "bob", "+491700000042", f"message {n}", user_scope_id=SCOPE)) == [], i
            rows = channel_message_store.get_chat_messages("bob", "+491700000042", user_scope_id=SCOPE)
            assert len(rows) == THREADS, i
            path = channel_message_store._db_path("bob", SCOPE)
        else:
            assert _at_once(lambda n: email_sync_store.init_store("bob", SCOPE)) == [], i
            path = email_sync_store._db_path("bob", SCOPE)
        assert _mode(path) == "wal", i


def test_only_the_lost_race_is_no_error(tmp_path):
    """MUTATION: swallow every OperationalError -> red."""
    class Broken:
        def execute(self, sql):
            raise sqlite3.OperationalError("disk I/O error")
    with pytest.raises(sqlite3.OperationalError, match="disk"):
        use_wal(Broken())
