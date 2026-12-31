# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One unreadable entry in the sessions store must not break the session listing.

The listing sorted the store's entries by modification time with `stat()` in the sort key,
outside every try, so a dangling `<id>.json` link (or a chat deleted between the glob and the
sort) raised `FileNotFoundError` out of `SessionManager.list()`. Everything built on it failed
with it: `list_conversations`, `newest_web_chat`, `list_ui`, `vaf.list_sessions`, `vaf session
list`, and the web connect, which closed the socket right after `model_state` for every
account. Now each entry is stat'ed in `_newest_first`, an entry that cannot be stat'ed or read
is skipped and logged once as a warning, and a name deleted mid-scan is skipped silently.

MUTATIONS, each turns the named tests red:
- restore `sorted(self.storage_dir.glob("*.json*"), key=lambda p: p.stat().st_mtime,
  reverse=True)` in `list()` -> test_listing_survives_a_dangling_entry,
  test_facade_and_cli_listings_survive_a_dangling_entry, test_ws_connect_survives_a_dangling_entry,
  test_owned_walk_shares_the_guard (text assertion);
- drop the reverse ordering in `_newest_first` -> test_listing_keeps_newest_first;
- remove the `_report_skipped_entry` call on a failed stat in `_newest_first` ->
  test_dangling_entry_is_reported_once (no record), test_owned_walk_shares_the_guard;
- do not record the key in `_REPORTED_STORE_SKIPS` -> test_dangling_entry_is_reported_once
  (two records);
- drop the `os.path.lexists` check in `_report_skipped_entry` ->
  test_vanished_entry_is_skipped_silently;
- revert `list()`'s per-file except to a bare `continue` ->
  test_damaged_entry_is_listed_around_and_reported;
- restore `iter_owned_sessions`' own stat loop -> test_owned_walk_shares_the_guard;
- revert `iter_owned_sessions`' read except to a bare `continue` ->
  test_owned_walk_reports_a_damaged_entry;
- classify "gone" with `os.path.lexists` again (False for ANY OSError) ->
  test_uninspectable_entry_keeps_the_warning;
- drop `one_line` from the message arguments -> test_hostile_file_name_stays_one_line,
  test_hostile_error_detail_stays_one_line;
- apply `one_line` to the file name only -> test_hostile_error_detail_stays_one_line.
"""
import logging
import os
import threading
from pathlib import Path

import pytest

import vaf.core.session as session_mod
from vaf.core.platform import Platform

_REPO = Path(__file__).resolve().parents[1]

SCOPE = "ab12cd34-0000-4000-8000-000000000001"
OWNED = "yellow012345"
OWNED_OLDER = "red654321"
DANGLING = "green123456"


def _seed(store: Path, session_id: str, scope: str = SCOPE) -> Path:
    from vaf.core.session import Session, SessionManager
    session = Session(id=session_id, name=session_id)
    session.metadata["user_scope_id"] = scope
    session.add_message(role="user", content="hello")
    SessionManager(storage_dir=store).save(session, sync_state=False)
    return store / f"{session_id}.json"


def _dangling(store: Path, session_id: str = DANGLING) -> Path:
    link = store / f"{session_id}.json"
    try:
        os.symlink(store / "missing-target.json", link)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    assert not link.exists() and os.path.lexists(link)
    return link


def _warnings(caplog, needle: str):
    return [r for r in caplog.records
            if r.name == "vaf.core.session" and r.levelno == logging.WARNING
            and needle in r.getMessage()]


@pytest.fixture
def store(monkeypatch, tmp_path):
    """A scratch store this test owns, a fresh report set, and the default store pointed here."""
    from vaf.core.context import ContextManager

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.setattr(session_mod, "_REPORTED_STORE_SKIPS", set())
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "docs"))
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_mod, "_manager", None)
    monkeypatch.setattr(ContextManager, "ARCHIVE_DIR", tmp_path / "context_archive")
    return sessions


def _ids(rows):
    return [r.get("id") for r in rows]


def test_listing_survives_a_dangling_entry(store):
    from vaf.core.session import SessionManager
    _seed(store, OWNED)
    _dangling(store)
    mgr = SessionManager(storage_dir=store)

    assert OWNED in _ids(mgr.list())
    assert OWNED in _ids(mgr.list_conversations(SCOPE))
    assert OWNED in _ids(mgr.list_ui(user_scope_id=SCOPE))
    assert mgr.newest_web_chat(SCOPE) == OWNED


def test_listing_keeps_newest_first(store):
    from vaf.core.session import SessionManager
    older = _seed(store, OWNED_OLDER)
    newer = _seed(store, OWNED)
    os.utime(older, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_800_000_000, 1_800_000_000))
    _dangling(store)

    assert _ids(SessionManager(storage_dir=store).list()) == [OWNED, OWNED_OLDER]


def test_dangling_entry_is_reported_once(store, caplog):
    from vaf.core.session import SessionManager
    _seed(store, OWNED)
    _dangling(store)
    mgr = SessionManager(storage_dir=store)

    with caplog.at_level(logging.DEBUG, logger="vaf.core.session"):
        mgr.list()
        assert len(_warnings(caplog, f"{DANGLING}.json")) == 1
        mgr.list()
        assert len(_warnings(caplog, f"{DANGLING}.json")) == 1
    message = _warnings(caplog, f"{DANGLING}.json")[0].getMessage()
    # By file name, never by the full path: the store sits under the person's home.
    assert str(store) not in message
    assert message.isascii()
    assert all(ord(ch) >= 0x20 for ch in message), repr(message)


def test_vanished_entry_is_skipped_silently(store, tmp_path, caplog):
    with caplog.at_level(logging.DEBUG, logger="vaf.core.session"):
        assert session_mod._newest_first([tmp_path / "gone.json"]) == []
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert session_mod._REPORTED_STORE_SKIPS == set()


def test_damaged_entry_is_listed_around_and_reported(store, caplog):
    from vaf.core.session import SessionManager
    _seed(store, OWNED)
    (store / "damaged-ab12cd34.json").write_bytes(b"\x00not a session{")

    with caplog.at_level(logging.WARNING, logger="vaf.core.session"):
        rows = SessionManager(storage_dir=store).list()
    assert _ids(rows) == [OWNED]
    assert len(_warnings(caplog, "damaged-ab12cd34.json")) == 1


def test_owned_walk_shares_the_guard(store, caplog):
    from vaf.core.session import SessionManager
    _seed(store, OWNED)
    _dangling(store)

    with caplog.at_level(logging.WARNING, logger="vaf.core.session"):
        rows = SessionManager(storage_dir=store).list_owned(user_scope_id=SCOPE)
    assert _ids(rows) == [OWNED]
    assert len(_warnings(caplog, f"{DANGLING}.json")) == 1

    source = (_REPO / "vaf" / "core" / "session.py").read_bytes().decode("utf-8")
    assert "key=lambda p: p.stat().st_mtime" not in source


def test_owned_walk_reports_a_damaged_entry(store, caplog):
    """The owned walk's READ failure, not only its stat: a damaged regular file is passed
    over by `list_owned` and named once."""
    from vaf.core.session import SessionManager
    _seed(store, OWNED)
    (store / "damaged-ab12cd34.json").write_bytes(b"\x00not a session{")

    with caplog.at_level(logging.WARNING, logger="vaf.core.session"):
        rows = SessionManager(storage_dir=store).list_owned(user_scope_id=SCOPE)
    assert _ids(rows) == [OWNED]
    assert len(_warnings(caplog, "damaged-ab12cd34.json")) == 1


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs POSIX directory permissions that bind the caller")
def test_uninspectable_entry_keeps_the_warning(store, caplog):
    """A store that can be read but not searched: every stat and lstat fails with EACCES
    while the name is still there. That is not a chat deleted mid-scan and must not be
    hidden at DEBUG."""
    from vaf.core.session import SessionManager
    _seed(store, OWNED)
    mgr = SessionManager(storage_dir=store)
    os.chmod(store, 0o600)
    try:
        with caplog.at_level(logging.DEBUG, logger="vaf.core.session"):
            assert mgr.list() == []
    finally:
        os.chmod(store, 0o700)
    records = _warnings(caplog, f"{OWNED}.json")
    assert len(records) == 1 and "PermissionError" in records[0].getMessage()


def test_hostile_file_name_stays_one_line(store, caplog):
    """A file name is chosen by whoever wrote it. A newline in it must not forge a second
    log line, and an escape sequence must not reach a terminal."""
    from vaf.core.session import SessionManager
    _seed(store, OWNED)
    name = "evil\nERROR forged line\x1b[31m\t.json"
    try:
        (store / name).write_bytes(b"\x00not a session{")
    except (OSError, ValueError):
        pytest.skip("this platform refuses control characters in a file name")

    with caplog.at_level(logging.WARNING, logger="vaf.core.session"):
        assert _ids(SessionManager(storage_dir=store).list()) == [OWNED]
    records = _warnings(caplog, "ERROR forged line")
    assert len(records) == 1
    message = records[0].getMessage()
    assert message.isascii()
    assert all(ord(ch) >= 0x20 for ch in message), repr(message)


def test_hostile_error_detail_stays_one_line(store, caplog):
    """The error's own text is free text too (an exception may quote what it read), so it
    gets the same one-line treatment as the file name."""
    bad = store / "damaged-ab12cd34.json"
    bad.write_bytes(b"\x00not a session{")

    with caplog.at_level(logging.WARNING, logger="vaf.core.session"):
        session_mod._report_skipped_entry(bad, ValueError("a\nERROR forged\x1b[31m\x7f"))
    records = _warnings(caplog, "damaged-ab12cd34.json")
    assert len(records) == 1
    message = records[0].getMessage()
    assert "ERROR forged" in message
    assert all(0x20 <= ord(ch) != 0x7F for ch in message), repr(message)


def test_facade_and_cli_listings_survive_a_dangling_entry(store, monkeypatch, capsys):
    import vaf
    from vaf.core.session import SessionManager
    _seed(store, OWNED)
    _dangling(store)

    assert _ids(vaf.list_sessions(SCOPE)) == [OWNED]

    monkeypatch.setattr(session_mod, "get_manager", lambda: SessionManager(storage_dir=store))
    session_mod.list_sessions_command(limit=5)
    assert OWNED in capsys.readouterr().out


def test_ws_connect_survives_a_dangling_entry(store, monkeypatch):
    """The real `/ws` endpoint. Before the fix the frames stopped after `model_state` and the
    socket closed, for every account, because the connect lists the store."""
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    import vaf.harness.web_server as web_server
    from vaf.core.config import get_local_admin_scope_id
    from server_app import shared_app

    app = shared_app()
    admin = str(get_local_admin_scope_id())
    _seed(store, OWNED, scope=admin)
    _dangling(store)
    monkeypatch.setattr(web_server.session_mgr, "storage_dir", store)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "1", "user_scope_id": admin, "username": "admin",
                        "role": "admin"}, "s" * 32, algorithm="HS256")

    box = {"types": []}
    with TestClient(app, client=("127.0.0.1", 40000)).websocket_connect(f"/ws?token={token}") as ws:
        def pump():
            try:
                for _ in range(100):
                    msg = ws.receive_json()
                    box["types"].append(msg.get("type"))
                    if msg.get("type") == "session_list":
                        box["session_list"] = msg
                    if msg.get("type") == "history_update":
                        return
            except Exception as e:  # noqa: BLE001 - reported by the assert below
                box["error"] = e

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        reader.join(20)
    assert "history_update" in box["types"], (box["types"], box.get("error"))
    assert "session_list" in box, box["types"]
    listed = [r.get("id") for r in box["session_list"].get("sessions") or []]
    assert OWNED in listed, box["session_list"]
