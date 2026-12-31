# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Switching a SQLite store to WAL while other threads open it.

Named boundary: `calendar_store` and `vaf/mail/store.py` run the pragma themselves. Creating their
schema is not safe for parallel first openers either ("table schema_meta already exists"), so this
alone does not settle a parallel first opening there."""
import sqlite3


def use_wal(conn: sqlite3.Connection) -> None:
    """Switch this connection's database to write-ahead logging, which SQLite records in the file.

    SQLite does not wait its busy timeout for this switch when another connection makes it at the
    same moment: it answers "database is locked" at once. Measured with four threads opening a new
    store: 8 errors in 60 rounds for the message store and 16 for the mail cache, and what that call
    was to store was lost. The error is no failure of this connection: it reads and
    writes in either mode and follows the switch the other one made, and a switch nobody finished
    is made by the next connection."""
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError as e:
        if "locked" not in str(e):
            raise
