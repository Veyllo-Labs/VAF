# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Persistent, channel-generic store for messaging-channel messages (SQLite).

Stores incoming and outgoing messages across channels (WhatsApp/Telegram/Discord) so the agent can
search and read chat history. Each row carries a `channel` column; queries filter by it.
(Formerly `whatsapp_message_store`; renamed because it is channel-generic. A back-compat shim at
`vaf.core.whatsapp_message_store` re-exports this module for one release.)

Isolation: per user and per scope (UUID). When user_scope_id is passed, the DB path is
scopes/<user_scope_id>/channel_messages.db (or data_dir/channel_messages.db for the local-admin scope).
Otherwise per-username: data_dir/users/<username>/channel_messages.db or data_dir for the local admin.

Next to the messages sits `chat_marks`, the person's own state per chat: when they last
opened it (`seen_ts`), when they marked it done (`done_ts`), and when the agent asked them a
question about it (`owner_asked_ts`). It is keyed on (username, channel, chat_id) because the
messages' primary key predates the channel column. `chat_overview` is the one grouped read
every conversation list is built from (the inbox, the channel windows, the agent's tool), and
every writer announces `inbox_changed` so an open window refetches instead of polling.

`held_sends` is the calls waiting for the person (vaf/core/outbound_hold.py). The file of such a
call is kept beside the database, `held_files/<random>.bin`, written through the encrypted seam
(vaf/core/data_files.py), for as long as the call may still be sent (`_FILE_STATES`).
"""
import hashlib
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from vaf.core.config import get_local_admin_scope_id, get_local_admin_username
from vaf.core.platform import Platform
from vaf.core.sqlite_wal import use_wal
from vaf.core.whatsapp_auth import is_one_folder_name

logger = logging.getLogger("vaf.core.channel_message_store")

_DB_NAME = "channel_messages.db"
_OLD_DB_NAME = "whatsapp_messages.db"   # legacy file name, migrated on first init
_DEFAULT_RETENTION_DAYS = 90

_HELD_FILES = "held_files"
_HELD_FILE_NAME = re.compile(r"[0-9a-f]{32}\.bin")
#: The most the files of one account's waiting calls may take together.
HELD_FILES_LIMIT = 500 * 1024 * 1024
#: A copy is written before its row, so one without a row may be a call still being parked.
_HELD_FILE_GRACE_S = 300.0
#: The states a parked call can still be sent from, now or after this attempt.
_FILE_STATES = ("held", "sending", "failed")

__all__ = [
    "init_store", "append_message", "search_messages",
    "list_chats_from_store", "chat_overview", "get_chat_messages", "last_message_ts", "oldest_message",
    "delete_message", "mark_deleted", "replace_chat_rows", "rename_owner",
    "chat_marks", "mark_seen", "mark_channel_seen", "mark_done", "mark_owner_asked",
]

#: Writers announce `inbox_changed` at most this often per scope; a history sync appends
#: hundreds of rows in a burst, and the browser only needs to be told once that the list
#: changed, plus once more at the end of the burst.
_ANNOUNCE_MIN_INTERVAL_S = 2.0
_announce_lock = threading.Lock()
_announce_last: Dict[str, float] = {}
_announce_timers: Dict[str, threading.Timer] = {}


#: The `sender_jid` an outbound row carries when the PERSON sent it from the dashboard
#: (their own words, from their agent's number) rather than the agent. The reply window
#: reads outbound rows to answer "did the agent write to this number", and a row with this
#: label must not open it: nobody asked the agent to talk to that person.
OWNER_SENDER = "owner"


def _local_admin() -> str:
    return get_local_admin_username().lower()


def _is_local_admin(name: str) -> bool:
    """Whose rows a call without a scope means: the machine owner's for no name, the owner's name
    and the literal "admin", which the Discord lane writes whatever the owner is called."""
    return name.lower() in ("", "admin", _local_admin())


def _local_admin_scope_id() -> str:
    return get_local_admin_scope_id()


def _db_path(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> Path:
    data_dir = Platform.data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    if user_scope_id:
        scope_str = str(user_scope_id).strip()
        if scope_str == _local_admin_scope_id():
            return data_dir / _DB_NAME
        scope_dir = data_dir / "scopes" / scope_str
        scope_dir.mkdir(parents=True, exist_ok=True)
        return scope_dir / _DB_NAME
    u = (username or "").strip()
    if _is_local_admin(u):
        return data_dir / _DB_NAME
    user_dir = data_dir / "users" / u
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir / _DB_NAME


def _get_conn(username: Optional[str] = None, user_scope_id: Optional[str] = None):
    return _open(_db_path(username, user_scope_id))


def _open(path: Path):
    import sqlite3
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    use_wal(conn)
    return conn


def _migrate_legacy_db(new_path: Path) -> None:
    """One-time, non-destructive migration of the legacy whatsapp_messages.db into the new
    channel_messages.db, BEFORE the new file is first opened. WAL-checkpoint the old file, then
    copy it byte-for-byte (rows preserved by construction). The old file is left as a backup."""
    import sqlite3
    import shutil
    old_path = new_path.parent / _OLD_DB_NAME
    if new_path.exists() or not old_path.exists():
        return
    try:
        c = sqlite3.connect(str(old_path), timeout=30.0)
        try:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            c.close()
        shutil.copy2(str(old_path), str(new_path))
        logger.info("Migrated legacy %s -> %s", old_path.name, new_path.name)
    except Exception as e:
        logger.warning("Legacy message store migration failed (%s); starting fresh", e)


def init_store(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> None:
    """Create the channel_messages table if absent; migrate the legacy whatsapp_messages db/table."""
    _init_db(_db_path(username, user_scope_id))


def _init_db(path: Path) -> None:
    import sqlite3
    _migrate_legacy_db(path)
    conn = _open(path)
    try:
        # Rename the legacy table if the migrated/old db still uses the old name.
        try:
            conn.execute("ALTER TABLE whatsapp_messages RENAME TO channel_messages")
        except sqlite3.OperationalError:
            pass  # already renamed, or fresh install (no legacy table)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS channel_messages (
                username TEXT NOT NULL DEFAULT '',
                chat_id TEXT NOT NULL,
                chat_name TEXT,
                sender_jid TEXT,
                body TEXT NOT NULL DEFAULT '',
                direction TEXT NOT NULL DEFAULT 'in',
                ts REAL NOT NULL,
                message_id TEXT,
                content_type TEXT DEFAULT 'text',
                channel TEXT NOT NULL DEFAULT 'whatsapp',
                PRIMARY KEY (username, chat_id, message_id, direction)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ch_msg_chat ON channel_messages(username, chat_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ch_msg_ts ON channel_messages(ts)")
        # Older dbs (pre-channel-column) carried no `channel`; add it idempotently.
        try:
            conn.execute("ALTER TABLE channel_messages ADD COLUMN channel TEXT NOT NULL DEFAULT 'whatsapp'")
        except sqlite3.OperationalError:
            pass  # column already exists
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ch_msg_channel ON channel_messages(username, channel, chat_id)")
        # The person's own state per chat. Created once; on that first creation every chat
        # that already holds messages starts as READ up to its newest row: the day the
        # marker arrives counts as read, or every history row would light up and no click
        # could ever clear it (the rule the Logs seen marker follows).
        had_marks = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_marks'").fetchone() is not None
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_marks (
                username TEXT NOT NULL DEFAULT '',
                channel TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                seen_ts REAL,
                done_ts REAL,
                owner_asked_ts REAL,
                PRIMARY KEY (username, channel, chat_id)
            )
        """)
        if not had_marks:
            conn.execute("""
                INSERT OR IGNORE INTO chat_marks (username, channel, chat_id, seen_ts)
                SELECT username, channel, chat_id, MAX(ts) FROM channel_messages
                GROUP BY username, channel, chat_id
            """)
        # A send the agent prepared on the person's own chat turn, waiting for that person's
        # word. The parked CALL is stored (tool plus arguments), not a message row: an
        # outbound row in channel_messages would open the channel's reply window for a
        # message nobody has agreed to send yet (last_message_ts reads direction='out'
        # whatever its content_type). `state` mirrors the mail outbox's vocabulary so both
        # halves of an outbox listing read the same: held, sent, discarded.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS held_sends (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL DEFAULT '',
                channel TEXT NOT NULL,
                chat_id TEXT NOT NULL DEFAULT '',
                recipient TEXT NOT NULL DEFAULT '',
                tool TEXT NOT NULL,
                args TEXT NOT NULL,
                preview TEXT NOT NULL DEFAULT '',
                session_id TEXT NOT NULL DEFAULT '',
                created_ts REAL NOT NULL,
                decided_ts REAL,
                state TEXT NOT NULL DEFAULT 'held',
                error TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_held_sends_state "
                     "ON held_sends(username, state, created_ts)")
        # What happened to a draft besides its state: the person changed its words before
        # sending (`edited`), a newer draft to the same person took its place (`replaced_by`,
        # a draft ref such as `call:13`), and what the send answered (`result`, so a second
        # Send of a draft that left answers that instead of sending again). `file_ref` names
        # the kept copy of the call's file, `file_name` what the receiver sees, `file_sha256`
        # what was kept. Added idempotently for stores that predate them.
        for _col in ("edited INTEGER NOT NULL DEFAULT 0", "replaced_by TEXT NOT NULL DEFAULT ''",
                     "result TEXT NOT NULL DEFAULT ''", "file_ref TEXT NOT NULL DEFAULT ''",
                     "file_name TEXT NOT NULL DEFAULT ''", "file_sha256 TEXT NOT NULL DEFAULT ''"):
            try:
                conn.execute(f"ALTER TABLE held_sends ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass  # column already exists
        conn.commit()
    finally:
        conn.close()


def _reset_announce_state() -> None:
    """Cancel every pending trailing announcement and forget the throttle stamps. A test
    seam: a timer a test left behind would otherwise fire into the next test's patched
    signal sink (the interval is seconds, a test suite runs faster than that)."""
    with _announce_lock:
        timers = list(_announce_timers.values())
        _announce_timers.clear()
        _announce_last.clear()
    for t in timers:
        try:
            t.cancel()
        except Exception:
            pass


def _announce_changed(username: Optional[str], user_scope_id: Optional[str]) -> None:
    """Tell the person's browsers that a conversation list changed (`inbox_changed`).

    The scope is resolved the way `_db_path` resolves the file: an explicit scope, else the
    local admin when the rows live in the admin's file (Discord writes under `admin` with no
    scope), else nobody. Throttled per scope with a trailing edge: the first write of a burst
    announces at once, the rest collapse into one announcement when the interval ends, so the
    browser's refetch after the first frame cannot miss what the burst appended after it.
    Never raises: the store must not fail a write because no browser is listening."""
    try:
        scope = str(user_scope_id).strip() if user_scope_id else ""
        if not scope:
            if _is_local_admin((username or "").strip()):
                scope = _local_admin_scope_id() or ""
        if not scope:
            return
        now = time.monotonic()
        with _announce_lock:
            last = _announce_last.get(scope, 0.0)
            if now - last >= _ANNOUNCE_MIN_INTERVAL_S:
                _announce_last[scope] = now
                fire_now = True
            else:
                fire_now = False
                if scope not in _announce_timers:
                    delay = _ANNOUNCE_MIN_INTERVAL_S - (now - last)
                    timer = threading.Timer(max(0.01, delay), _announce_trailing, args=(scope,))
                    timer.daemon = True
                    _announce_timers[scope] = timer
                    timer.start()
        if fire_now:
            _emit_inbox_changed(scope)
    except Exception:
        pass


def _announce_trailing(scope: str) -> None:
    with _announce_lock:
        _announce_timers.pop(scope, None)
        _announce_last[scope] = time.monotonic()
    _emit_inbox_changed(scope)


def _emit_inbox_changed(scope: str) -> None:
    try:
        from vaf.core.agent_events import announce_change
        announce_change(scope, "inbox_changed")
    except Exception:
        pass


def _upsert_mark(username: Optional[str], channel: str, chat_id: str, user_scope_id: Optional[str],
                 **columns: Optional[float]) -> None:
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        u = (username or "").strip() or ""
        conn.execute(
            "INSERT OR IGNORE INTO chat_marks (username, channel, chat_id) VALUES (?, ?, ?)",
            (u, channel or "whatsapp", chat_id or ""),
        )
        sets = ", ".join(f"{col} = ?" for col in columns)
        conn.execute(
            f"UPDATE chat_marks SET {sets} WHERE username = ? AND channel = ? AND chat_id = ?",
            (*columns.values(), u, channel or "whatsapp", chat_id or ""),
        )
        conn.commit()
    finally:
        conn.close()
    _announce_changed(username, user_scope_id)


def mark_seen(username: str, channel: str, chat_id: str, user_scope_id: Optional[str] = None,
              ts: Optional[float] = None) -> float:
    """The person opened this chat: everything up to `ts` (default now) counts as read.
    Never moves backwards. Returns the marker written."""
    at = float(ts) if ts is not None else time.time()
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        row = conn.execute(
            "SELECT seen_ts FROM chat_marks WHERE username = ? AND channel = ? AND chat_id = ?",
            ((username or "").strip() or "", channel or "whatsapp", chat_id or ""),
        ).fetchone()
        if row and row["seen_ts"] is not None and float(row["seen_ts"]) >= at:
            return float(row["seen_ts"])
    finally:
        conn.close()
    _upsert_mark(username, channel, chat_id, user_scope_id, seen_ts=at)
    return at


def mark_channel_seen(username: str, channel: str, user_scope_id: Optional[str] = None,
                      ts: Optional[float] = None, *, exclude_like: Optional[str] = None) -> int:
    """"Mark all as read" for one channel: every chat that holds an inbound message after the
    person's marker, or the agent's question they have not opened the chat for (and nobody
    answered or closed it since), gets its marker moved to `ts` (default now). One
    transaction (a seed of the marks rows, then one channel-wide update), one announce, a
    marker never moves backwards, and no id list: the chats come from the messages table
    itself, so there is no cap and no parameter limit. `exclude_like` is a chat_id pattern to
    leave alone (the caller knows the channel's group shape). Returns how many chats were
    read, the same chats the listing shows as unread or waiting on the agent's question."""
    at = float(ts) if ts is not None else time.time()
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    u = (username or "").strip() or ""
    ch = channel or "whatsapp"
    excl = " AND {col} NOT LIKE ?" if exclude_like else ""
    excl_param: List[Any] = [exclude_like] if exclude_like else []
    live = "COALESCE(m.content_type, 'text') != 'deleted'"
    try:
        conn.execute(
            "INSERT OR IGNORE INTO chat_marks (username, channel, chat_id) "
            "SELECT DISTINCT m.username, m.channel, m.chat_id FROM channel_messages m "
            f"WHERE m.username = ? AND m.channel = ?{excl.format(col='m.chat_id')}",
            (u, ch, *excl_param),
        )
        cur = conn.execute(
            f"""
            UPDATE chat_marks SET seen_ts = ?
            WHERE username = ? AND channel = ? AND (seen_ts IS NULL OR seen_ts < ?){excl.format(col='chat_id')}
              AND (EXISTS (SELECT 1 FROM channel_messages m
                           WHERE m.username = chat_marks.username AND m.channel = chat_marks.channel
                             AND m.chat_id = chat_marks.chat_id AND m.direction = 'in' AND {live}
                             AND m.ts > COALESCE(chat_marks.seen_ts, 0))
                   OR (chat_marks.owner_asked_ts IS NOT NULL
                       AND chat_marks.owner_asked_ts > COALESCE(chat_marks.seen_ts, 0)
                       AND chat_marks.owner_asked_ts > COALESCE(chat_marks.done_ts, 0)
                       AND chat_marks.owner_asked_ts > COALESCE((SELECT MAX(o.ts) FROM channel_messages o
                             WHERE o.username = chat_marks.username AND o.channel = chat_marks.channel
                               AND o.chat_id = chat_marks.chat_id AND o.direction = 'out'
                               AND COALESCE(o.content_type, 'text') != 'deleted'), 0)
                       -- and the chat is not done: a live row exists, the newest one is not
                       -- the person's own reply, and no done mark covers it (chat_state's rule)
                       AND EXISTS (SELECT 1 FROM channel_messages l WHERE l.username = chat_marks.username
                                   AND l.channel = chat_marks.channel AND l.chat_id = chat_marks.chat_id
                                   AND COALESCE(l.content_type, 'text') != 'deleted')
                       AND COALESCE(chat_marks.done_ts, 0) < (SELECT MAX(l.ts) FROM channel_messages l
                                   WHERE l.username = chat_marks.username AND l.channel = chat_marks.channel
                                   AND l.chat_id = chat_marks.chat_id AND COALESCE(l.content_type, 'text') != 'deleted')
                       AND NOT (SELECT l.direction = 'out' AND COALESCE(l.sender_jid, '') = ? FROM channel_messages l
                                WHERE l.username = chat_marks.username AND l.channel = chat_marks.channel
                                AND l.chat_id = chat_marks.chat_id AND COALESCE(l.content_type, 'text') != 'deleted'
                                ORDER BY l.ts DESC, l.rowid DESC LIMIT 1)))
            """,
            (at, u, ch, at, *excl_param, OWNER_SENDER),
        )
        moved = int(cur.rowcount or 0)
        conn.commit()
    finally:
        conn.close()
    if moved:
        _announce_changed(username, user_scope_id)
    return moved


def mark_done(username: str, channel: str, chat_id: str, user_scope_id: Optional[str] = None,
              done: bool = True, ts: Optional[float] = None) -> None:
    """Mark a chat done (nothing waits until something newer arrives) or take that back."""
    _upsert_mark(username, channel, chat_id, user_scope_id,
                 done_ts=(float(ts) if ts is not None else time.time()) if done else None)


def mark_owner_asked(username: str, channel: str, chat_id: str, user_scope_id: Optional[str] = None,
                     ts: Optional[float] = None) -> None:
    """The agent asked the person a question about this chat (the Front Office back-channel):
    the chat waits for the person until they open it or answer, or the agent writes to the
    contact again."""
    _upsert_mark(username, channel, chat_id, user_scope_id,
                 owner_asked_ts=float(ts) if ts is not None else time.time())


def chat_marks(username: str, user_scope_id: Optional[str] = None,
               channel: Optional[str] = None) -> Dict[Tuple[str, str], Dict[str, Optional[float]]]:
    """Every mark of this identity, keyed by (channel, chat_id). A missing store answers {}."""
    if not store_exists(username, user_scope_id):
        return {}
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        clauses, params = ["username = ?"], [(username or "").strip() or ""]
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        cur = conn.execute(
            f"SELECT channel, chat_id, seen_ts, done_ts, owner_asked_ts FROM chat_marks WHERE {' AND '.join(clauses)}",
            tuple(params),
        )
        out: Dict[Tuple[str, str], Dict[str, Optional[float]]] = {}
        for row in cur.fetchall():
            d = dict(row)
            out[(d["channel"], d["chat_id"])] = {
                "seen_ts": d.get("seen_ts"), "done_ts": d.get("done_ts"), "owner_asked_ts": d.get("owner_asked_ts"),
            }
        return out
    finally:
        conn.close()


def _held_files_dir(username: Optional[str], user_scope_id: Optional[str]) -> Path:
    return _db_path(username, user_scope_id).parent / _HELD_FILES


def _held_file_path(ref: Any, username: Optional[str],
                    user_scope_id: Optional[str]) -> Optional[Path]:
    """Where the copy a row names lies, or None for a name that is not one `park_held_send`
    gives: a row never leads out of the account's own folder."""
    if not _HELD_FILE_NAME.fullmatch(str(ref or "")):
        return None
    return _held_files_dir(username, user_scope_id) / str(ref)


class HeldFilesFull(Exception):
    """The files of the account's waiting calls would take more than `HELD_FILES_LIMIT`."""


def _kept_refs(conn: Any) -> set:
    """The copies named by a call that may still be sent. Rows of every name in this database
    count: they share the folder."""
    return {row[0] for row in conn.execute(
        "SELECT file_ref FROM held_sends WHERE file_ref != '' "
        f"AND state IN ({','.join('?' for _ in _FILE_STATES)})", _FILE_STATES)}


def _size_of(path: Optional[Path]) -> int:
    try:
        return path.stat().st_size if path else 0
    except OSError:                                  # gone: it takes no room
        return 0


def held_file(row: Dict[str, Any], username: str,
              user_scope_id: Optional[str] = None) -> Optional[bytes]:
    """The bytes kept with a parked call (`held_send`), or None: none were kept, or they are
    gone, unreadable or not the ones that were kept."""
    path = _held_file_path(row.get("file_ref"), username, user_scope_id)
    if path is None:
        return None
    from vaf.core import data_files
    try:
        data = data_files.read_bytes(path)
    except Exception as e:
        logger.warning("The file kept with a waiting send could not be read: %s", e)
        return None
    return data if hashlib.sha256(data).hexdigest() == row.get("file_sha256") else None


def _remove_held_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as e:                             # the next sweep takes it
        logger.warning("A file kept with a send was not removed: %s", e)


def _sweep_held_files(username: str, user_scope_id: Optional[str], now: float) -> None:
    """Remove the copies no call that may still be sent names, and the temporary files of a
    write that was cut off (`secure_store.atomic_write_bytes`)."""
    folder = _held_files_dir(username, user_scope_id)
    copies = [*folder.glob("*.bin"), *folder.glob(".tmp-*.part")]
    if not copies:
        return
    conn = _get_conn(username, user_scope_id)
    try:
        kept = _kept_refs(conn)
    finally:
        conn.close()
    for path in copies:
        try:
            if path.name not in kept and path.stat().st_mtime < now - _HELD_FILE_GRACE_S:
                _remove_held_file(path)
        except OSError:                              # gone since it was listed
            continue


def forget_held_files(user_scope_id: str) -> None:
    """Remove every file kept with this account's waiting calls, for an account that is
    deleted. Every file is tried; ``OSError`` when one stays."""
    failed: Optional[OSError] = None
    for path in _held_files_dir(None, user_scope_id).glob("*"):
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            failed = failed or e
    if failed:
        raise failed


def park_held_send(username: str, channel: str, tool: str, args_json: str, *,
                   user_scope_id: Optional[str] = None, chat_id: str = "", recipient: str = "",
                   preview: str = "", session_id: str = "", file_name: str = "",
                   file_data: Optional[bytes] = None) -> int:
    """Park an outward call for the person's word and return its id.

    The CALL is parked, not a message: nothing is written to `channel_messages`, so a send
    nobody has agreed to cannot open the channel's reply window, and nothing is on the wire
    until the person approves. `args_json` is the call as it would have been dispatched;
    `preview` is what the person reads before deciding. ``file_data`` is the call's file, kept
    under ``file_name`` and sent on approval; when it cannot be kept this raises (`HeldFilesFull`
    for the limit), and neither a row nor a copy stays."""
    init_store(username, user_scope_id)
    copy, sha256 = None, ""
    try:
        if file_data is not None:
            from vaf.core import data_files
            copy = _held_files_dir(username, user_scope_id) / f"{uuid.uuid4().hex}.bin"
            sha256 = hashlib.sha256(file_data).hexdigest()
            data_files.write_bytes_atomic(copy, file_data)
        conn = _get_conn(username, user_scope_id)
        try:
            if copy:
                # The write lock of the account's database, before the others are counted: two
                # calls parked at once, in two processes too, each see the other's file.
                conn.execute("BEGIN IMMEDIATE")
                others = sum(_size_of(_held_file_path(ref, username, user_scope_id))
                             for ref in _kept_refs(conn))
                if others + _size_of(copy) > HELD_FILES_LIMIT:
                    raise HeldFilesFull()
            cur = conn.execute(
                "INSERT INTO held_sends (username, channel, chat_id, recipient, tool, args, preview, "
                "session_id, created_ts, state, file_ref, file_name, file_sha256) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'held', ?, ?, ?)",
                ((username or "").strip() or "", channel or "", chat_id or "", recipient or "",
                 tool or "", args_json or "{}", preview or "", session_id or "", time.time(),
                 copy.name if copy else "", file_name or "", sha256),
            )
            conn.commit()
            entry_id = int(cur.lastrowid)
        finally:
            conn.close()
    except BaseException:
        if copy:
            _remove_held_file(copy)
        raise
    _announce_changed(username, user_scope_id)
    return entry_id


def held_sends(username: str, user_scope_id: Optional[str] = None, *,
               state: str = "held", limit: Optional[int] = 50,
               session_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The parked calls of this identity, newest first. A missing store answers [].

    `state=""` lists every state; `session_id` narrows the list to the calls one chat asked
    for, in the query, so a chat's drafts are never cut off by another chat's newer ones.
    `limit=None` lists all of them (SQLite's LIMIT -1), which is what a listing of the calls
    that still WAIT needs: those must never fall off the end of a long history."""
    if not store_exists(username, user_scope_id):
        return []
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        clauses, params = ["username = ?"], [(username or "").strip() or ""]
        if state:
            clauses.append("state = ?")
            params.append(state)
        if session_id:
            clauses.append("session_id = ?")
            params.append(str(session_id))
        cur = conn.execute(
            f"SELECT * FROM held_sends WHERE {' AND '.join(clauses)} "
            "ORDER BY created_ts DESC, id DESC LIMIT ?",
            (*params, -1 if limit is None else max(1, int(limit))),
        )
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def held_send(entry_id: int, username: str, user_scope_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """One parked call of this identity, or None. The username is part of the lookup, never a
    filter applied afterwards: one store file can hold more than one identity's rows."""
    if not store_exists(username, user_scope_id):
        return None
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        row = conn.execute(
            "SELECT * FROM held_sends WHERE id = ? AND username = ?",
            (int(entry_id), (username or "").strip() or ""),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def revise_held_send(entry_id: int, username: str, args_json: str, preview: str,
                     user_scope_id: Optional[str] = None,
                     expect: Any = ("held", "failed")) -> bool:
    """New words for a parked call before anybody sent it: the call's arguments and the
    preview the person reads, in one UPDATE, and `edited` set. False when the call was not in
    `expect` any more: a call being sent, sent, or dropped keeps the words it had. The guard
    is in the WHERE, like `settle_held_send`, so an edit cannot land on a draft an approval
    has just claimed."""
    init_store(username, user_scope_id)
    expected = (expect,) if isinstance(expect, str) else tuple(expect or ())
    expected = tuple(e for e in expected if e) or ("held",)
    conn = _get_conn(username, user_scope_id)
    try:
        cur = conn.execute(
            "UPDATE held_sends SET args = ?, preview = ?, edited = 1 "
            f"WHERE id = ? AND username = ? AND state IN ({','.join('?' for _ in expected)})",
            (args_json or "{}", preview or "", int(entry_id), (username or "").strip() or "",
             *expected),
        )
        conn.commit()
        changed = cur.rowcount == 1
    finally:
        conn.close()
    if changed:
        _announce_changed(username, user_scope_id)
    return changed


def settle_held_send(entry_id: int, username: str, state: str,
                     user_scope_id: Optional[str] = None, error: str = "",
                     expect: Any = "held", replaced_by: str = "",
                     result: Optional[str] = None) -> bool:
    """Move a parked call from `expect` to `state`. False when it was not in `expect` any
    more, which is what makes a double click harmless: the guard is in the WHERE, so two
    approvals cannot both claim the same draft. The states are the mail outbox's vocabulary:
    held, sending (claimed by an approval), sent, discarded, failed (the tool answered and the
    message did not leave), ambiguous (a worker died mid-send; nobody knows). `expect` may be several
    states, because a draft the person may act on is either waiting or one whose last attempt
    failed, and both are theirs to send or drop. `replaced` is the one more: a newer draft to
    the same person took its place, and `replaced_by` names it. `result` keeps what the send
    answered (None leaves it as it was). The call's kept file goes with the last state it could
    be sent from."""
    init_store(username, user_scope_id)
    expected = (expect,) if isinstance(expect, str) else tuple(expect or ())
    expected = tuple(e for e in expected if e) or ("held",)
    conn = _get_conn(username, user_scope_id)
    try:
        cur = conn.execute(
            "UPDATE held_sends SET state = ?, decided_ts = ?, error = ?, replaced_by = ?, "
            "result = COALESCE(?, result) "
            f"WHERE id = ? AND username = ? AND state IN ({','.join('?' for _ in expected)})",
            (state, time.time(), error or "", replaced_by or "", result, int(entry_id),
             (username or "").strip() or "", *expected),
        )
        changed = cur.rowcount == 1
        # Before the commit: once the state is saved, nothing may fail that hides it.
        copy = conn.execute("SELECT file_ref FROM held_sends WHERE id = ?", (int(entry_id),)).fetchone()
        conn.commit()
    finally:
        conn.close()
    if changed and state not in _FILE_STATES:
        path = _held_file_path(copy[0], username, user_scope_id)
        if path:
            _remove_held_file(path)
    if changed:
        _announce_changed(username, user_scope_id)
    return changed


def reclaim_stranded_held_sends(username: str, user_scope_id: Optional[str] = None,
                                lease_seconds: float = 300.0, now: Optional[float] = None) -> int:
    """Park calls left in `sending` by a crashed or killed worker, and return how many.

    `decided_ts` is written when an approval CLAIMS the row, so it is the lease clock; a draft
    may sit in `held` for days and is never touched here. The stranded row goes to `ambiguous`
    and to no other state: the worker died between handing the message to the bridge and
    writing down what happened, so it may already have been delivered. `failed` would be a
    claim nobody can make, and it is one click from being sent a second time; `ambiguous` is
    listed with its reason and can only be dropped, so the person checks the conversation and
    decides. Same answer as the mail outbox for an interrupted send, which parks the op and
    never retries it (`MailStore.reclaim_stale_ops`). Kept files that belong to no call any
    more are removed here too (`_sweep_held_files`)."""
    if not store_exists(username, user_scope_id):
        return 0
    init_store(username, user_scope_id)
    now = time.time() if now is None else now
    cutoff = now - max(1.0, float(lease_seconds))
    conn = _get_conn(username, user_scope_id)
    try:
        cur = conn.execute(
            "UPDATE held_sends SET state = 'ambiguous', error = ? "
            "WHERE username = ? AND state = 'sending' AND decided_ts IS NOT NULL AND decided_ts < ?",
            ("The last attempt was interrupted. It may already have been sent, so it is "
             "neither sent again nor counted as failed: check the conversation.",
             (username or "").strip() or "", cutoff),
        )
        conn.commit()
        changed = int(cur.rowcount or 0)
    finally:
        conn.close()
    _sweep_held_files(username, user_scope_id, now)
    if changed:
        _announce_changed(username, user_scope_id)
    return changed


def append_message(
    username: str,
    chat_id: str,
    body: str,
    direction: str = "in",
    chat_name: Optional[str] = None,
    sender_jid: Optional[str] = None,
    message_id: Optional[str] = None,
    content_type: str = "text",
    user_scope_id: Optional[str] = None,
    ts: Optional[float] = None,
    channel: str = "whatsapp",
    keep_existing: bool = False,
) -> None:
    """Append one message to the store. ts: optional Unix timestamp (e.g. from history sync); default now.
    channel: messaging channel ('whatsapp' default, 'telegram', 'discord', ...). `keep_existing`
    leaves a row with the same key as it is (a history import must not relabel what the send
    path stored, the person's compose-box row included); the default replaces it."""
    import sqlite3
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        # Without a message_id the key is made of the time. A time the caller gave names the same
        # message again (a history import); the clock's own does not: two messages can come within
        # one step of it (15.6 ms on Windows), and the second would replace the first.
        unique = "" if ts is not None else f"_{uuid.uuid4().hex[:12]}"
        ts = float(ts) if ts is not None else time.time()
        mid = message_id or f"_{ts}_{direction}{unique}"
        conn.execute(
            f"""
            INSERT OR {'IGNORE' if keep_existing else 'REPLACE'} INTO channel_messages
            (username, chat_id, chat_name, sender_jid, body, direction, ts, message_id, content_type, channel)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (username or "").strip() or "",
                chat_id or "",
                chat_name or "",
                sender_jid or "",
                body or "",
                direction or "in",
                ts,
                mid,
                content_type or "text",
                channel or "whatsapp",
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        pass
    finally:
        conn.close()
    _announce_changed(username, user_scope_id)


def delete_message(
    username: str,
    chat_id: str,
    message_id: str,
    direction: str = "in",
    user_scope_id: Optional[str] = None,
    channel: str = "whatsapp",
) -> int:
    """Hard-delete one message by its primary key (username, chat_id, message_id, direction).
    Returns the number of rows removed (0 if no match). message_id must be the real id stored on
    the row. Used by reconcile paths and channels that deliver real delete events (e.g. Discord)."""
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        cur = conn.execute(
            """
            DELETE FROM channel_messages
            WHERE username = ? AND chat_id = ? AND message_id = ? AND direction = ? AND channel = ?
            """,
            (
                (username or "").strip() or "",
                chat_id or "",
                str(message_id or ""),
                direction or "in",
                channel or "whatsapp",
            ),
        )
        conn.commit()
        removed = cur.rowcount or 0
    finally:
        conn.close()
    if removed:
        _announce_changed(username, user_scope_id)
    return removed


def mark_deleted(
    username: str,
    chat_id: str,
    message_id: str,
    direction: str = "in",
    user_scope_id: Optional[str] = None,
    channel: str = "whatsapp",
) -> int:
    """Tombstone a message in place (content_type='deleted', body='') without dropping the row.
    Use when a delete event carries no content (e.g. Discord on_message_delete) but the row should
    stay visible as a placeholder in chat history. Returns rows affected (0 if no match)."""
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        cur = conn.execute(
            """
            UPDATE channel_messages
            SET content_type = 'deleted', body = ''
            WHERE username = ? AND chat_id = ? AND message_id = ? AND direction = ? AND channel = ?
            """,
            (
                (username or "").strip() or "",
                chat_id or "",
                str(message_id or ""),
                direction or "in",
                channel or "whatsapp",
            ),
        )
        conn.commit()
        changed = cur.rowcount or 0
    finally:
        conn.close()
    if changed:
        _announce_changed(username, user_scope_id)
    return changed


def scrub_values(env: Dict[str, str], *, username: Optional[str] = None,
                 user_scope_id: Optional[str] = None) -> int:
    """Replace forgotten credentials ({NAME: value}) in this account's stored messages and held
    sends with `[NAME]` (vaf/core/forget_secrets.py). Rows are rewritten, never removed, and the
    write-ahead log is folded back so the old page does not linger in it. What a waiting send's
    file holds stays as it is, like the person's own file. Returns rows changed."""
    from vaf.core.forget_secrets import forms, scrub_text, usable
    env = usable(env)
    if not env or not store_exists(username, user_scope_id):
        return 0
    # The columns read below include ones added later (`held_sends.result`): a store written
    # by an older version gets them here, or the first query fails and nothing is forgotten.
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    changed = 0
    try:
        for table, cols in (("channel_messages", ("body",)),
                            ("held_sends", ("args", "preview", "result", "file_name"))):
            for form in {f for value in env.values() for f in forms(value)}:
                for col in cols:
                    rows = conn.execute(
                        f"SELECT rowid, {col} FROM {table} WHERE instr({col}, ?) > 0", (form,)
                    ).fetchall()
                    for row in rows:
                        conn.execute(f"UPDATE {table} SET {col} = ? WHERE rowid = ?",
                                     (scrub_text(row[1], env), row[0]))
                        changed += 1
        conn.commit()
        if changed:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    if changed:
        _announce_changed(username, user_scope_id)
    return changed


def replace_chat_rows(
    username: str,
    chat_id: str,
    channel: str,
    rows: List[Dict[str, Any]],
    user_scope_id: Optional[str] = None,
) -> int:
    """Atomically make the store mirror `rows` for one (username, chat_id, channel): in a single
    transaction, delete every existing row for that chat+channel, then bulk-insert `rows`. This is
    the derived-index re-sync primitive - the store becomes an exact projection of the authoritative
    session, so stale rows vanish and re-syncs never accumulate duplicates.

    Each row is a dict with keys: body, direction ('in'/'out'), ts (Unix float), message_id,
    content_type, chat_name, sender_jid (missing keys fall back to defaults). Rows without a
    message_id get a stable per-index synthetic key so the bulk insert never collides on the PK.
    Returns the number of rows inserted."""
    import time
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        u = (username or "").strip() or ""
        cid = chat_id or ""
        ch = channel or "whatsapp"
        conn.execute(
            "DELETE FROM channel_messages WHERE username = ? AND chat_id = ? AND channel = ?",
            (u, cid, ch),
        )
        inserted = 0
        for idx, r in enumerate(rows or []):
            direction = (r.get("direction") or "in")
            ts = r.get("ts")
            ts = float(ts) if ts is not None else time.time()
            mid = r.get("message_id")
            mid = str(mid) if mid else f"_sync_{idx}_{direction}"
            conn.execute(
                """
                INSERT OR REPLACE INTO channel_messages
                (username, chat_id, chat_name, sender_jid, body, direction, ts, message_id, content_type, channel)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    u,
                    cid,
                    (r.get("chat_name") or ""),
                    (r.get("sender_jid") or ""),
                    (r.get("body") or ""),
                    direction,
                    ts,
                    mid,
                    (r.get("content_type") or "text"),
                    ch,
                ),
            )
            inserted += 1
        conn.commit()
    finally:
        conn.close()
    _announce_changed(username, user_scope_id)
    return inserted


def search_messages(
    username: str,
    query: str,
    chat_id: Optional[str] = None,
    limit: int = 20,
    user_scope_id: Optional[str] = None,
    channel: Optional[str] = "whatsapp",
) -> List[Dict[str, Any]]:
    """Search messages by query (matches body, chat_name, sender). channel: filter to one channel
    ('whatsapp' default, 'telegram', ...); pass None/'' to search across all channels."""
    import sqlite3
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        u = (username or "").strip() or ""
        q = f"%{(query or '').strip()}%"
        if not q or q == "%%":
            return []
        params = [u, q, q, q]
        sql = """
            SELECT chat_id, chat_name, body, direction, ts, content_type, channel
            FROM channel_messages
            WHERE username = ? AND (body LIKE ? OR chat_name LIKE ? OR sender_jid LIKE ?)
        """
        if channel:
            sql += " AND channel = ?"
            params.append(channel)
        if chat_id:
            sql += " AND chat_id = ?"
            params.append(chat_id)
        sql += " ORDER BY ts DESC, rowid DESC LIMIT ?"
        params.append(min(max(limit, 1), 100))
        cur = conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def chat_overview(
    username: str,
    user_scope_id: Optional[str] = None,
    channel: Optional[str] = None,
    limit: int = 500,
    reply_window_seconds: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """One row per chat, newest first, in ONE statement: everything a conversation list
    needs to say "who, what, when, unread, waiting" without a query per chat.

    Per (channel, chat_id): `last_ts`, `message_count` (tombstones excluded, as `chat_stats`
    counts), `last_in_ts` (newest inbound), `last_agent_ts` (newest outbound the AGENT sent),
    `last_owner_ts` (newest outbound the person sent from the dashboard, `OWNER_SENDER`),
    `unread` (inbound rows after the person's `seen_ts`), the marks (`seen_ts`, `done_ts`,
    `owner_asked_ts`), the newest row's `chat_name` (newest non-empty), `last_body` (160
    chars), `last_direction`, `last_sender`, `last_content_type`, and, when
    `reply_window_seconds` is given, `last_in_within_ts`: the newest inbound that arrived
    inside the window the agent's last message opened (the reply-window rule's second
    input, `inbox.reply_window_until`). `channel=None` lists every channel.
    Correlated subqueries instead of window functions: the store must run on the SQLite
    every install ships, and `idx_ch_msg_channel` serves each of them."""
    if not store_exists(username, user_scope_id):
        return []
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        u = (username or "").strip() or ""
        limit = min(max(int(limit or 1), 1), 500)
        chan_clause = " AND m.channel = ?" if channel else ""
        chan_param: List[Any] = [channel] if channel else []
        same_chat = "n.username = m.username AND n.channel = m.channel AND n.chat_id = m.chat_id"
        live = "COALESCE(n.content_type, 'text') != 'deleted'"
        newest = (f"(SELECT n.{{col}} FROM channel_messages n WHERE {same_chat} AND {live} "
                  f"ORDER BY n.ts DESC, n.rowid DESC LIMIT 1)")
        within = "NULL"
        window_param: List[Any] = []
        if reply_window_seconds is not None and float(reply_window_seconds) > 0:
            within = (f"(SELECT MAX(n.ts) FROM channel_messages n WHERE {same_chat} AND n.direction = 'in' AND {live} "
                      f"AND n.ts <= (SELECT MAX(o.ts) FROM channel_messages o WHERE o.username = m.username "
                      f"AND o.channel = m.channel AND o.chat_id = m.chat_id AND o.direction = 'out' "
                      f"AND COALESCE(o.sender_jid, '') != ? AND COALESCE(o.content_type, 'text') != 'deleted') + ?)")
            window_param = [OWNER_SENDER, float(reply_window_seconds)]
        cur = conn.execute(
            f"""
            SELECT m.channel, m.chat_id,
                   MAX(m.ts) AS last_ts,
                   COUNT(*) AS message_count,
                   MAX(CASE WHEN m.direction = 'in' THEN m.ts END) AS last_in_ts,
                   MAX(CASE WHEN m.direction = 'out' AND COALESCE(m.sender_jid, '') != ? THEN m.ts END) AS last_agent_ts,
                   MAX(CASE WHEN m.direction = 'out' AND COALESCE(m.sender_jid, '') = ? THEN m.ts END) AS last_owner_ts,
                   SUM(CASE WHEN m.direction = 'in' AND m.ts > COALESCE(k.seen_ts, 0) THEN 1 ELSE 0 END) AS unread,
                   k.seen_ts AS seen_ts, k.done_ts AS done_ts, k.owner_asked_ts AS owner_asked_ts,
                   (SELECT n.chat_name FROM channel_messages n WHERE {same_chat} AND n.chat_name IS NOT NULL
                    AND n.chat_name != '' ORDER BY n.ts DESC, n.rowid DESC LIMIT 1) AS chat_name,
                   {newest.format(col='body')} AS last_body,
                   {newest.format(col='direction')} AS last_direction,
                   {newest.format(col='sender_jid')} AS last_sender,
                   {newest.format(col='content_type')} AS last_content_type,
                   {within} AS last_in_within_ts
            FROM channel_messages m
            LEFT JOIN chat_marks k ON k.username = m.username AND k.channel = m.channel AND k.chat_id = m.chat_id
            WHERE m.username = ?{chan_clause} AND COALESCE(m.content_type, 'text') != 'deleted'
            GROUP BY m.channel, m.chat_id
            ORDER BY last_ts DESC
            LIMIT ?
            """,
            (OWNER_SENDER, OWNER_SENDER, *window_param, u, *chan_param, limit),
        )
        rows = []
        for row in cur.fetchall():
            d = dict(row)
            d["chat_name"] = (d.get("chat_name") or "").strip()
            d["last_body"] = (d.get("last_body") or "").strip()[:160]
            d["last_direction"] = d.get("last_direction") or ""
            d["last_sender"] = d.get("last_sender") or ""
            d["last_content_type"] = d.get("last_content_type") or "text"
            d["message_count"] = int(d.get("message_count") or 0)
            d["unread"] = int(d.get("unread") or 0)
            rows.append(d)
        return rows
    finally:
        conn.close()


def list_chats_from_store(
    username: str,
    limit: int = 500,
    user_scope_id: Optional[str] = None,
    channel: Optional[str] = "whatsapp",
) -> List[Dict[str, Any]]:
    """List all chats that have at least one message in the store (for inbox/dashboard merge).
    Returns list of dicts with chat_id, last_ts, message_count, chat_name (newest non-empty),
    last_body and last_direction: a projection of `chat_overview`, which is the one grouped
    read. channel: filter to one channel ('whatsapp' default, 'telegram', ...); None/'' = all."""
    init_store(username, user_scope_id)
    keys = ("chat_id", "last_ts", "message_count", "chat_name", "last_body", "last_direction")
    return [{k: row[k] for k in keys}
            for row in chat_overview(username, user_scope_id=user_scope_id, channel=channel or None, limit=limit)]


def _is_there(path: Path) -> bool:
    """Also as the file of an older version, which `init_store` brings along."""
    return path.exists() or (path.parent / _OLD_DB_NAME).exists()


_LATER_MARKS = "ON CONFLICT (username, channel, chat_id) DO UPDATE SET " + ", ".join(
    f"{c} = NULLIF(MAX(COALESCE({c}, 0), COALESCE(excluded.{c}, 0)), 0)"
    for c in ("seen_ts", "done_ts", "owner_asked_ts"))


def _separate_store(name: str) -> Path:
    return Platform.data_dir() / "users" / name / _DB_NAME


def has_separate_store(name: str) -> bool:
    """Whether `users/<name>/` holds a message history. An owner who was not called "admin" had
    Discord's rows in `users/admin/`, apart from their own."""
    return is_one_folder_name(name) and _is_there(_separate_store(name))


def is_store_entry(name: str) -> bool:
    """Whether the entry `name` of an account's data folder belongs to this store: the database, its
    journals, the older file name, the kept files. Whoever moves such a folder leaves them to
    `rename_owner`, which finds a store that is not collected yet by its folder."""
    return name == _HELD_FILES or name.startswith((_DB_NAME, _OLD_DB_NAME))


def _collect_separate_store(old: str, conn: Any, folder: Path) -> None:
    """What `users/<old>/` holds, into the owner's store `conn` in `folder`: the files of the waiting
    sends, then all rows in one commit, and only then is it removed there. Stopped anywhere it can
    be done again: nothing is missing and nothing comes twice."""
    from vaf.core.secure_store import atomic_write_bytes, read_past_a_writer
    aside = _separate_store(old)
    _init_db(aside)
    conn.execute("ATTACH DATABASE ? AS aside", (str(aside),))
    kept = aside.parent / _HELD_FILES
    held = [dict(row) for row in conn.execute("SELECT * FROM aside.held_sends ORDER BY id")]
    for row in held:
        ref = str(row["file_ref"] or "")
        if _HELD_FILE_NAME.fullmatch(ref) and (kept / ref).is_file():
            atomic_write_bytes(folder / _HELD_FILES / ref, read_past_a_writer(kept / ref))
    with conn:
        for table, twice in (("channel_messages", "ON CONFLICT DO NOTHING"), ("chat_marks", _LATER_MARKS)):
            columns = ", ".join(row["name"] for row in conn.execute(f"PRAGMA main.table_info({table})"))
            conn.execute(f"INSERT INTO main.{table} ({columns}) "
                         f"SELECT {columns} FROM aside.{table} WHERE true {twice}")
        numbers, answers = {}, []
        # A send that came before a stop may be decided by now and must not wait again. Compared is
        # what a decision leaves alone, and the arguments unless the person changed them since.
        here = [dict(row) for row in conn.execute("SELECT * FROM main.held_sends")]
        for row in held:
            if any(all(row[c] == came[c] for c in ("created_ts", "tool", "channel", "recipient", "session_id"))
                   and (came["edited"] or row["args"] == came["args"]) for came in here):
                continue
            number = row["id"]
            if conn.execute("SELECT 1 FROM main.held_sends WHERE id = ?", (number,)).fetchone():
                row["id"] = None                        # both stores counted from 1
            cur = conn.execute(f"INSERT INTO main.held_sends ({', '.join(row)}) "
                               f"VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
            numbers[number] = cur.lastrowid
            answers.append((cur.lastrowid, row["replaced_by"]))
        refs = {f"call:{number}": f"call:{now}" for number, now in numbers.items()}
        conn.executemany("UPDATE main.held_sends SET replaced_by = ? WHERE id = ?",
                         [(refs[ref], mine) for mine, ref in answers if ref in refs])
    with conn:
        for table in ("channel_messages", "chat_marks", "held_sends"):
            conn.execute(f"DELETE FROM aside.{table}")
    for path in kept.glob("*.bin"):
        _remove_held_file(path)


def rename_owner(old: str, new: str) -> None:
    """The machine owner's rows under the name `old` get the name `new`, in one transaction: the
    messages, the marks per chat and the waiting sends. A message `new` already has stays that
    one; of two marks for one chat the later times count. Run again, it finds nothing.

    Discord's rows stay: that lane writes and reads them under "admin" whatever the owner is called
    (`contacts_store.message_channel_username`). A store of its own under the former name comes
    into the owner's first (`_collect_separate_store`)."""
    scope = _local_admin_scope_id()
    place = _db_path(new, scope)
    aside = has_separate_store(old)
    if old == new or not (aside or _is_there(place)):
        return
    init_store(new, scope)
    conn = _get_conn(new, scope)
    try:
        if aside:
            _collect_separate_store(old, conn, place.parent)
        with conn:
            conn.execute("UPDATE OR IGNORE channel_messages SET username = ? "
                         "WHERE username = ? AND channel != 'discord'", (new, old))
            conn.execute("DELETE FROM channel_messages WHERE username = ? AND channel != 'discord'", (old,))
            conn.execute(
                "INSERT INTO chat_marks (username, channel, chat_id, seen_ts, done_ts, owner_asked_ts) "
                "SELECT ?, channel, chat_id, seen_ts, done_ts, owner_asked_ts FROM chat_marks "
                f"WHERE username = ? AND channel != 'discord' {_LATER_MARKS}", (new, old))
            conn.execute("DELETE FROM chat_marks WHERE username = ? AND channel != 'discord'", (old,))
            conn.execute("UPDATE held_sends SET username = ? WHERE username = ?", (new, old))
    finally:
        conn.close()


def store_exists(username: Optional[str] = None, user_scope_id: Optional[str] = None) -> bool:
    """Whether this identity's message store file exists. Every reader here runs init_store
    and thereby creates the file; a glance that only wants to know "anything stored for this
    person?" asks this first so a read never materialises an empty database."""
    return _db_path(username, user_scope_id).exists()


def _chat_ids(chat_id: str, user_scope_id: Optional[str], channel: Optional[str]) -> List[str]:
    """Every chat_id one chat's rows can sit under (`contacts_store.whatsapp_chat_keys` for a
    WhatsApp chat, else the id alone), each once."""
    if channel in (None, "", "whatsapp"):
        try:
            from vaf.core.contacts_store import whatsapp_chat_keys
            return [k for k in dict.fromkeys(whatsapp_chat_keys(chat_id or "", user_scope_id)) if k]
        except Exception:
            pass
    return [chat_id] if chat_id else []


def get_chat_messages(
    username: str,
    chat_id: str,
    limit: int = 50,
    user_scope_id: Optional[str] = None,
    channel: Optional[str] = "whatsapp",
    before_ts: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Get messages for a chat, newest first. A WhatsApp person can have rows under their number
    and under their LIDs, because WhatsApp addresses a chat by either; the account's LID map
    (contacts_store.whatsapp_lid_map) joins them, so either key reads all of them. The rows stay
    where they are, and a message stored under both keys is answered once (same id and
    direction), the row under the number first.
    Each row carries its message_id (the channel's own id, or the store's own `_<ts>_<dir>...` key),
    so a reader that pages by time can tell two messages of the same second apart.
    channel: filter to one channel ('whatsapp' default, 'telegram', ...); None/'' = all channels.
    before_ts: only rows at or before this unix time (inclusive), the cursor a paged reader
    passes so page two starts where page one ended instead of at the newest row again."""
    import sqlite3
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        all_rows = []
        for cid in _chat_ids(chat_id, user_scope_id, channel):
            chan_clause = " AND channel = ?" if channel else ""
            chan_param = [channel] if channel else []
            ts_clause = " AND ts <= ?" if before_ts is not None else ""
            ts_param = [float(before_ts)] if before_ts is not None else []
            cur = conn.execute(
                f"""
                SELECT chat_id, chat_name, body, direction, ts, content_type, channel, message_id, sender_jid
                FROM channel_messages
                WHERE username = ? AND chat_id = ?{chan_clause}{ts_clause}
                ORDER BY ts DESC, rowid DESC
                LIMIT ?
                """,
                ((username or "").strip() or "", cid, *chan_param, *ts_param, min(max(limit, 1), 200)),
            )
            all_rows.extend([dict(row) for row in cur.fetchall()])
        kept = {}
        for row in all_rows:
            mid = str(row.get("message_id") or "")
            # The store's own `_<ts>_<dir>...` id is a time and no WhatsApp id: two different
            # messages of one moment must both stay, so time, text and whether the person wrote
            # it themselves decide instead. Not the sender's address: one incoming message can
            # carry the number under one key and the LID under the other.
            real = mid if mid and not mid.startswith("_") else (
                row.get("ts"), row.get("body"), row.get("sender_jid") == OWNER_SENDER)
            same = (row.get("channel"), row.get("direction"), real)
            kept.setdefault(same, row)
        return sorted(kept.values(), key=lambda r: -(r.get("ts") or 0))[: min(max(limit, 1), 200)]
    finally:
        conn.close()


def get_message(
    username: str,
    chat_id: str,
    message_id: str,
    *,
    direction: str = "out",
    user_scope_id: Optional[str] = None,
    channel: str = "whatsapp",
) -> Optional[Dict[str, Any]]:
    """One message by its key (username, chat, message id, direction, channel), or None. A
    lane that keeps only ids (the Veyllo App's per-device outbox) reads the text from here,
    the one copy."""
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        row = conn.execute(
            """
            SELECT chat_id, body, direction, ts, content_type, channel, message_id
            FROM channel_messages
            WHERE username = ? AND chat_id = ? AND message_id = ? AND direction = ? AND channel = ?
            """,
            ((username or "").strip() or "", chat_id or "", str(message_id or ""),
             direction or "out", channel or "whatsapp"),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def oldest_message(
    username: str,
    chat_id: str,
    user_scope_id: Optional[str] = None,
    channel: Optional[str] = "whatsapp",
) -> Optional[Dict[str, Any]]:
    """The oldest stored message of a chat as {chat_id, message_id, direction, ts,
    sender_jid}, or None; a WhatsApp person's rows are looked up under every key (`_chat_ids`), and `chat_id` is the
    one this row sits under.

    This is the cursor an on-demand history fetch starts from: a channel that can ask
    the network for "messages before X" (WhatsApp's per-chat history sync) needs the
    key of the oldest message it already holds, and the store is where every message
    that passed the bridge is recorded. Rows without a real id (the `_<ts>_<dir>...`
    key) are skipped, because the network would not know them."""
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        ids = _chat_ids(chat_id, user_scope_id, channel) or [""]
        clauses = ["username = ?", f"chat_id IN ({','.join('?' * len(ids))})", "message_id IS NOT NULL", "message_id NOT LIKE '\\_%' ESCAPE '\\'"]
        params: List[Any] = [(username or "").strip() or "", *ids]
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        cur = conn.execute(
            f"SELECT chat_id, message_id, direction, ts, sender_jid FROM channel_messages WHERE {' AND '.join(clauses)} ORDER BY ts ASC LIMIT 1",
            tuple(params),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def chat_stats(
    username: str,
    chat_ids: List[str],
    user_scope_id: Optional[str] = None,
    channel: Optional[str] = None,
) -> Dict[str, Any]:
    """Counts and bounds over a set of chats in one query: {"count", "out_count", "first_ts",
    "last_ts"}. out_count is what the agent (or the owner's own number) sent; deleted
    tombstones are not counted; first_ts is the oldest STORED row, which for a channel that
    loads history on demand is not the first contact ever. A missing store or an empty id
    list answers zeros without creating a database."""
    zeros: Dict[str, Any] = {"count": 0, "out_count": 0, "first_ts": None, "last_ts": None}
    ids = [str(c) for c in (chat_ids or []) if c]
    if not ids or not store_exists(username, user_scope_id):
        return zeros
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        placeholders = ",".join("?" for _ in ids)
        clauses = ["username = ?", f"chat_id IN ({placeholders})", "COALESCE(content_type, 'text') != 'deleted'"]
        params: List[Any] = [(username or "").strip() or "", *ids]
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        cur = conn.execute(
            f"SELECT COUNT(*) AS count, COALESCE(SUM(direction = 'out'), 0) AS out_count, "
            f"MIN(ts) AS first_ts, MAX(ts) AS last_ts FROM channel_messages WHERE {' AND '.join(clauses)}",
            tuple(params),
        )
        row = dict(cur.fetchone() or {})
        return {
            "count": int(row.get("count") or 0),
            "out_count": int(row.get("out_count") or 0),
            "first_ts": float(row["first_ts"]) if row.get("first_ts") is not None else None,
            "last_ts": float(row["last_ts"]) if row.get("last_ts") is not None else None,
        }
    finally:
        conn.close()


def last_message_ts(
    username: str,
    chat_id: str,
    direction: Optional[str] = None,
    user_scope_id: Optional[str] = None,
    channel: Optional[str] = "whatsapp",
    until_ts: Optional[float] = None,
    exclude_sender: Optional[str] = None,
) -> Optional[float]:
    """Unix timestamp of the newest stored message in a chat, or None when the chat has none.

    direction: "out" = newest message the agent SENT, "in" = newest inbound, None =
    either. `until_ts` bounds the answer from above (rows at or before that time), so a
    caller can ask for the newest inbound that fell INSIDE a window. This is the one query
    behind a channel's reply window: "did the agent write to this number within the last N
    hours" is answered by the store that already records every outbound send, so no bridge
    keeps a second ledger of open conversations. An "in" row does NOT mean the sender was
    accepted: the store keeps a rejected sender's message for the owner's inbox too, which
    is why the reply-window rule (vaf/core/inbox.reply_window_until) reads inbound rows only
    inside the window an outbound message opened. `exclude_sender` leaves out rows stored
    under that sender label: the reply rule passes OWNER_SENDER, because a message the
    person sent from the dashboard left the number without the agent writing anything."""
    init_store(username, user_scope_id)
    conn = _get_conn(username, user_scope_id)
    try:
        clauses = ["username = ?", "chat_id = ?"]
        params: List[Any] = [(username or "").strip() or "", chat_id or ""]
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        if until_ts is not None:
            clauses.append("ts <= ?")
            params.append(float(until_ts))
        if exclude_sender:
            clauses.append("COALESCE(sender_jid, '') != ?")
            params.append(exclude_sender)
        cur = conn.execute(
            f"SELECT MAX(ts) AS ts FROM channel_messages WHERE {' AND '.join(clauses)}",
            tuple(params),
        )
        row = cur.fetchone()
        ts = dict(row).get("ts") if row else None
        return float(ts) if ts is not None else None
    finally:
        conn.close()
