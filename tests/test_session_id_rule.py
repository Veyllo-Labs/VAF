# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One rule for what may name a session, and a working-memory store keyed by the exact id.

The defect this file pins: the working-memory folder of a chat was derived by a sanitiser
that trimmed punctuation and rewrote characters, so "red654321." and "red654321" shared one
folder. The ownership gate reads the session by its EXACT id, so a second account could
start the variant, pass the gate as its owner, and read and write the first account's goal,
plan, tasks and notes. Closed from both sides, because each side alone leaves a hole:

- the store name is injective (`MainPersistenceManager._safe_session_dir`): a plain id is
  its own folder, every other id gets "_" plus a hash. A variant planted BEFORE the fix
  still passes the gate as its holder's chat, and now reaches only its own store;
- the session store refuses an id that is not one plain entry (`check_session_id`), so
  "../escape" never reads or writes outside it, and a non-admin may start only ids the
  server hands out (`session_access_allowed`), so "telegram_<id>" or another account's
  default chat cannot be claimed before its first message.
"""
import ast
import json
import os
import random
import re
import sys
from pathlib import Path

import pytest

import vaf.core.config as cfg
from vaf.core import main_persistence
from vaf.core.main_persistence import MainPersistenceManager
from vaf.core.session import (
    SESSION_COLOURS,
    SESSION_ID_MAX_BYTES,
    InvalidSessionId,
    Session,
    SessionManager,
    _generate_session_id,
    check_session_id,
    default_session_id,
    existing_session_files,
    session_access_allowed,
)

OWNER = "aaaa1111-2222-3333-4444-555555555555"
BOB = "bbbb1111-2222-3333-4444-555555555555"
ADMIN = "cccc1111-2222-3333-4444-555555555555"

_REPO = Path(__file__).resolve().parents[1]
_HEX_NAME = re.compile(r"_[0-9a-f]{40}")

# Every form the server mints (vaf/core/session.py, web_server.py, the channel bridges,
# messaging_connections.whatsapp_session_id, the thinking lane, the task queue).
SERVER_FORMS = [
    "red654321", "green123456", "yellow012345",       # <colour><6 digits>
    "ab12cd34",                                       # legacy uuid prefix
    "web-default-aaaa1111", "web-default-default",
    "telegram_123456789", "telegram_-1001234567890",
    "discord_123456789012345678",
    "whatsapp_alice_4915112345678", "whatsapp_alice_self", "whatsapp_alice_unknown",
    "whatsapp_anna m_4915112345678", "whatsapp_Jörg_4915112345678",
    "whatsapp_" + "\U0001f600" * 50 + "_" + "9" * 20,  # the longest: 230 bytes
    "thinking_default_20261028", "thinking_aaaa1111-2222-3333-4444-5555_0123abcd",
    "email_alice_bob_example_com",
    "email_alice_" + "x" * 238,                       # the longest a mail id may be: 250
    "system",
]


def _old_safe_session_dir(session_id: str) -> str:
    """The mapping before this change, verbatim: the reference for "kept unchanged"."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(session_id).strip())
    safe = re.sub(r"\.+", ".", safe)
    safe = safe.strip("._-") or "default"
    return safe[:128]


def _store(session_id):
    return MainPersistenceManager(session_id=session_id)


def _random_ids(n=3000, seed=7):
    rng = random.Random(seed)
    alphabet = "ab12_.- äZ9"
    out = set()
    while len(out) < n:
        out.add("".join(rng.choice(alphabet) for _ in range(rng.randint(1, 12))))
    return sorted(i for i in out if i.strip())


# ── the working-memory store: one folder per id ────────────────────────────────────────────

@pytest.mark.parametrize("variant", [
    "red654321.", "red654321_", "-red654321", "red654321ä", " red654321",
    ".red654321", "red654321 ",
])
def test_a_variant_of_a_chat_id_gets_its_own_store(variant):
    assert _store(variant).context_dir != _store("red654321").context_dir


def test_two_accounts_whatsapp_chats_with_one_contact_get_two_stores(tmp_path):
    """Two accounts named "anna m" and "anna_m" writing to the same contact: the server
    mints both ids, and the old mapping put them into one folder."""
    a = _store("whatsapp_anna m_4915112345678")
    b = _store("whatsapp_anna_m_4915112345678")
    assert a.context_dir != b.context_dir


def test_no_two_ids_share_a_store_name():
    ids = _random_ids() + SERVER_FORMS
    names = {MainPersistenceManager._safe_session_dir(i) for i in ids}
    assert len(names) == len(set(ids)), "two different ids map onto one working-memory folder"


def test_a_plain_id_keeps_its_folder_and_every_other_id_is_hashed():
    """Every id the old mapping left unchanged is still its own folder name, so existing
    chats and agent rooms find their stores where they were; everything else is "_" plus
    40 hex digits."""
    for sid in _random_ids() + SERVER_FORMS:
        name = MainPersistenceManager._safe_session_dir(sid)
        if _old_safe_session_dir(sid) == sid:
            assert name == sid, f"{sid!r} moved to {name!r}"
        else:
            assert _HEX_NAME.fullmatch(name), f"{sid!r} -> {name!r}"
    kept = [s for s in SERVER_FORMS if _old_safe_session_dir(s) == s]
    assert len(kept) == len(SERVER_FORMS) - 4, "a server-minted plain id is no longer kept"


def test_an_old_store_is_read_in_place(tmp_path):
    folder = main_persistence.store_dir() / "sessions" / "telegram_123456789"
    folder.mkdir(parents=True)
    (folder / "working_memory.json").write_bytes(
        b'{"notes": ["OLD-LAYOUT-NOTE"], "plan": [], "tasks": []}')
    mpm = _store("telegram_123456789")
    assert Path(mpm.context_dir) == folder
    assert "OLD-LAYOUT-NOTE" in str(mpm.get_working_memory()["notes"])


def test_a_hashed_name_is_never_a_plain_id():
    """A hashed name, given back as an id, must not land in its own folder: otherwise the
    chat named "_<hex>" would share the store of the id that hashed to it."""
    for sid in ["red654321.", " red654321", "whatsapp_anna m_4915112345678", "a..b"]:
        name = MainPersistenceManager._safe_session_dir(sid)
        assert MainPersistenceManager._safe_session_dir(name) != name


def test_the_store_keeps_the_id_exactly_as_given(tmp_path):
    assert _store(" red654321").session_id == " red654321"
    assert _store(" red654321").context_dir != _store("red654321").context_dir
    assert _store("   ").session_id is None
    assert _store("   ").context_dir.parent == main_persistence.store_dir() / "folders"


# ── an agent room's conversation store keeps its key as its folder name ───────────────────

def test_a_room_conversation_store_is_named_by_its_key_and_the_collector_reads_it(
        tmp_path, monkeypatch):
    """A room's working memory lives under `~/.vaf/main/conversations/<room>.p-<hex>/`, and the
    collector reads that folder name back as the conversation key to ask whether the room is
    still open. A key the mapping rewrote would name no room, and the open room's store would
    be swept after 48 hours."""
    import time as _time
    from datetime import datetime, timedelta

    import vaf.core.a2a.store as store_mod
    from vaf.core.a2a.room import Room, conversation_key, derive_peer_id
    from vaf.core.a2a.store import new_room_id
    from vaf.core.garbage_collector import GarbageCollector

    for _ in range(200):
        rid = new_room_id()
        key = conversation_key(rid, derive_peer_id(f"agent:{OWNER}", rid))
        assert MainPersistenceManager._safe_session_dir(key) == key

    rooms = tmp_path / "rooms"
    rooms.mkdir()
    monkeypatch.setattr(store_mod, "rooms_root", lambda base=None: Path(base) if base else rooms)
    monkeypatch.chdir(tmp_path)
    open_id, gone_id = new_room_id(), new_room_id()
    Room.create(kind="round", owner_scope=OWNER, base=rooms, room_id=open_id)
    stores = {
        rid: MainPersistenceManager(conversation=conversation_key(
            rid, derive_peer_id(f"agent:{OWNER}", rid)))
        for rid in (open_id, gone_id)
    }
    stale = _time.time() - 10 * 86400
    for mpm in stores.values():
        assert Path(mpm.context_dir).name == mpm.conversation
        for f in Path(mpm.context_dir).rglob("*"):
            if f.is_file():
                os.utime(f, (stale, stale))

    GarbageCollector.__new__(GarbageCollector)._clean_old_session_persistence(
        datetime.now() - timedelta(hours=48), {"deleted": 0, "freed_bytes": 0, "errors": 0})

    assert Path(stores[open_id].context_dir).exists(), "an open room lost its working memory"
    assert not Path(stores[gone_id].context_dir).exists(), "the control store was not swept"


# ── the structural rule ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    "", " red654321", "red654321 ",
    "../escape", "a/b", "a\\b", ".", "..",
    ".hidden", "x\x00y", "D:escape",
    "x" * 251, "x" * 125 + "\u00e4" * 63,           # 251 bytes
    None, 123,
])
def test_check_session_id_refuses(bad):
    with pytest.raises(InvalidSessionId):
        check_session_id(bad)


@pytest.mark.parametrize("sid", SERVER_FORMS)
def test_check_session_id_accepts_every_server_form(sid):
    assert check_session_id(sid) == sid


def test_every_server_form_round_trips_through_the_store(tmp_path):
    sm = SessionManager(storage_dir=str(tmp_path / "sessions"))
    # The longest forms stay out: under a temp folder their full path passes the 260
    # characters a Windows host refuses without long-path support.
    for sid in (s for s in SERVER_FORMS if len(s) <= 100):
        sm.save(Session(id=sid, name=sid))
        assert sm.load(sid, repoint=False).id == sid


# ── the session store never leaves its folder ──────────────────────────────────────────────

@pytest.fixture
def outside(tmp_path):
    """A store, and session files planted just outside it where "../escape" points."""
    storage = tmp_path / "sessions"
    sm = SessionManager(storage_dir=str(storage))
    beside = Session(id="escape", name="beside the store")
    beside.metadata["user_scope_id"] = OWNER
    SessionManager(storage_dir=str(tmp_path)).save(beside)
    archived = Session(id="escape", name="beside the archive")
    archived.metadata["user_scope_id"] = OWNER
    archive_root = storage / "archive"
    SessionManager(storage_dir=str(archive_root)).save(archived)
    # The account's own archive folder exists (it has archived a chat before); without it
    # "<archive>/<scope>/../escape.json" does not resolve on POSIX and proves nothing.
    sm.archive_dir(OWNER).mkdir(parents=True, exist_ok=True)
    return sm, tmp_path / "escape.json", archive_root / "escape.json"


def test_save_refuses_an_id_that_is_not_one_entry(outside, tmp_path):
    sm, _beside, _archived = outside
    for compress in (False, True):
        with pytest.raises(InvalidSessionId):
            sm.save(Session(id="../planted", name="x"), compress=compress)
    assert not (tmp_path / "planted.json").exists()
    assert not (tmp_path / "planted.json.gz").exists()


def test_load_does_not_read_beside_the_store(outside):
    sm, beside, _archived = outside
    assert beside.exists()
    with pytest.raises(FileNotFoundError):
        sm.load("../escape")


def test_delete_archive_and_delete_archived_leave_outside_files_alone(outside):
    sm, beside, archived = outside
    assert sm.delete("../escape") is False
    assert sm.archive("../escape", user_scope_id=OWNER) is False
    assert sm.delete_archived("../escape", user_scope_id=OWNER) is False
    assert beside.exists(), "a file beside the store was removed or moved"
    assert archived.exists(), "a file beside the archive was removed"


# ── the gate ───────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def gate_store(tmp_path):
    sm = SessionManager(storage_dir=str(tmp_path / "sessions"))
    owned = Session(id="red654321", name="owner's chat")
    owned.metadata["user_scope_id"] = OWNER
    sm.save(owned)
    return sm


@pytest.mark.parametrize("bad", ["../escape", "a/b", "D:escape", " red654321", ".hidden"])
@pytest.mark.parametrize("is_admin", [False, True])
def test_the_gate_refuses_a_structurally_invalid_id_for_everyone(gate_store, bad, is_admin):
    scope = ADMIN if is_admin else BOB
    assert session_access_allowed(gate_store, bad, user_scope_id=scope, is_admin=is_admin,
                                  allow_missing=True) == (False, None)


@pytest.mark.parametrize("sid,ok", [
    ("green123456", True),
    (default_session_id(BOB), True),
    ("red654321.", False),
    ("telegram_123456789", False),
    (default_session_id(OWNER), False),
    ("system", False),
    ("never-used", False),
    ("green123456" + "7", False),
    ("pink123456", False),
])
def test_a_non_admin_may_start_only_ids_the_server_hands_out(gate_store, sid, ok):
    allowed, _ = session_access_allowed(gate_store, sid, user_scope_id=BOB, is_admin=False,
                                        allow_missing=True)
    assert allowed is ok
    # Without allow_missing nothing missing passes.
    assert session_access_allowed(gate_store, sid, user_scope_id=BOB, is_admin=False)[0] is False


@pytest.mark.parametrize("sid", ["red654321.", "telegram_123456789", "never-used",
                                 default_session_id(OWNER), "green123456"])
def test_the_admin_keeps_every_missing_valid_id(gate_store, sid):
    assert session_access_allowed(gate_store, sid, user_scope_id=ADMIN, is_admin=True)[0] is True


def test_an_existing_chat_answers_by_ownership_as_before(gate_store):
    assert session_access_allowed(gate_store, "red654321", user_scope_id=OWNER,
                                  is_admin=False)[0] is True
    assert session_access_allowed(gate_store, "red654321", user_scope_id=BOB,
                                  is_admin=False, allow_missing=True)[0] is False
    assert session_access_allowed(gate_store, "red654321", user_scope_id=ADMIN,
                                  is_admin=True)[0] is True


# ── the reported scenario, end to end through the WebSocket gate ──────────────────────────

class _Connection:
    def __init__(self, scope, role):
        self._scope, self._role = scope, role

    def get_connection_user(self, _ws):
        return self._scope

    def get_connection_user_role(self, _ws):
        return self._role


def test_bob_cannot_reach_the_owners_working_memory_through_a_variant_id(tmp_path, monkeypatch):
    import vaf.harness.web_server as ws

    sm = SessionManager(storage_dir=str(tmp_path / "sessions"))
    owned = Session(id="red654321", name="owner's chat")
    owned.metadata["user_scope_id"] = OWNER
    sm.save(owned)
    monkeypatch.setattr(ws, "session_mgr", sm)
    monkeypatch.setattr(ws, "manager", _Connection(BOB, "user"))
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: ADMIN)
    _store("red654321").update_working_memory(add_notes=["OWNER-SECRET-NOTE"])

    # Today: Bob cannot start the variant at all.
    assert ws._ws_session_owner_ok(None, "red654321.", allow_missing=True)[0] is False

    # A variant Bob claimed before the fix is his chat and passes the gate ...
    planted = Session(id="red654321.", name="claimed")
    planted.metadata["user_scope_id"] = BOB
    sm.save(planted)
    assert ws._ws_session_owner_ok(None, "red654321.", allow_missing=True)[0] is True
    # ... and reaches only its own working memory, in both directions.
    bobs = _store("red654321.")
    assert "OWNER-SECRET-NOTE" not in str(bobs.get_working_memory())
    bobs.update_working_memory(add_notes=["BOB-PLANTED"])
    assert "BOB-PLANTED" not in str(_store("red654321").get_working_memory())
    assert "OWNER-SECRET-NOTE" in str(_store("red654321").get_working_memory())


# ── one default-chat recipe, one colour list ───────────────────────────────────────────────

@pytest.mark.parametrize("scope", [None, "default", OWNER])
def test_a_background_run_reads_the_chat_the_web_opens(monkeypatch, scope):
    """Without a messenger the run reads the account's default chat, and the machine owner's is
    one, however the run names them. MUTATION: cut the id in `_thinking_pass` by hand - red."""
    from vaf.core import config
    from vaf.core.session import default_session_id
    from vaf.core.thinking_mode import scope_data_id
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: OWNER)
    assert default_session_id(scope_data_id(scope)) == default_session_id(OWNER)
    assert default_session_id(scope_data_id(BOB)) == default_session_id(BOB) != default_session_id(OWNER)
    text = (_REPO / "vaf" / "core" / "thinking_mode.py").read_bytes().decode("utf-8")
    assert "default_session_id(scope_data_id(user_scope_id))" in text


def test_nobody_makes_the_default_chats_id_by_hand():
    """One recipe in `vaf/core/session.py`. MUTATION: put a hand copy anywhere - red."""
    for path in sorted((_REPO / "vaf").rglob("*.py")):
        assert 'f"web-default-' not in path.read_bytes().decode("utf-8"), (
            f"{path.relative_to(_REPO).as_posix()} builds the default chat id by hand; "
            "call vaf.core.session.default_session_id")


def test_the_minted_colours_are_the_hygiene_guards_colours():
    text = (_REPO / "tests" / "test_public_repo_hygiene.py").read_bytes().decode("utf-8")
    m = re.search(r'_SESSION_ID_RE = re\.compile\(r"\(\?:([a-z|]+)\)', text)
    assert m, "the session-id pattern of tests/test_public_repo_hygiene.py was not found"
    assert set(SESSION_COLOURS) == set(m.group(1).split("|"))


def test_every_minted_id_may_be_started_by_its_account(tmp_path, monkeypatch):
    import vaf.core.session as session_mod
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: tmp_path)
    sm = SessionManager(storage_dir=str(tmp_path))
    for _ in range(50):
        sid = _generate_session_id()
        assert check_session_id(sid) == sid
        assert session_access_allowed(sm, sid, user_scope_id=BOB, is_admin=False,
                                      allow_missing=True)[0] is True, sid


# ── the WhatsApp history route asks the one rule, not the id's prefix ──────────────────────

ANNA = "dddd1111-2222-3333-4444-555555555555"
ANNA_M = "eeee1111-2222-3333-4444-555555555555"


@pytest.fixture
def channel_store(tmp_path, monkeypatch):
    """The default session store under tmp, for routes that open it themselves."""
    import vaf.core.session as session_mod
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(session_mod, "_manager", None)
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: ADMIN)
    return SessionManager()


def _account(username, scope, role="user"):
    from types import SimpleNamespace
    return SimpleNamespace(state=SimpleNamespace(
        user={"username": username, "role": role, "user_scope_id": scope}))


def _history(request, session_id):
    import asyncio

    from vaf.api import whatsapp_routes
    return asyncio.run(whatsapp_routes.get_whatsapp_session_history(session_id, request))


def test_whatsapp_history_is_refused_to_an_account_whose_name_prefixes_the_owners(channel_store):
    """"whatsapp_anna_" is a prefix of every chat of the account "anna_m"; the route
    decided ownership by that prefix, and "anna" read "anna_m"'s messages."""
    from fastapi import HTTPException
    sid = "whatsapp_anna_m_4915112345678"
    chat = Session(id=sid, name="anna_m's contact")
    chat.metadata["user_scope_id"] = ANNA_M
    chat.add_message("user", "ANNA-M-PRIVATE-TEXT")
    channel_store.save(chat)

    with pytest.raises(HTTPException) as refused:
        _history(_account("anna", ANNA), sid)
    assert refused.value.status_code == 403

    own = _history(_account("anna_m", ANNA_M), sid)
    assert "ANNA-M-PRIVATE-TEXT" in str(own["messages"])
    assert "ANNA-M-PRIVATE-TEXT" in str(_history(_account("admin", ADMIN, "admin"), sid))
    with pytest.raises(HTTPException) as shape:
        _history(_account("anna_m", ANNA_M), "telegram_123456789")
    assert shape.value.status_code == 400


# ── a lossy workspace name never reaches another chat's legacy folder ──────────────────────

@pytest.fixture
def documents(tmp_path, monkeypatch, channel_store):
    from vaf.core.platform import Platform
    docs = tmp_path / "docs"
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: docs))
    return docs / "VAF_Projects"


def _chat(store, sid, scope=None):
    chat = Session(id=sid, name=sid)
    if scope:
        chat.metadata["user_scope_id"] = scope
    store.save(chat)


def test_a_variant_chat_does_not_get_the_legacy_folder_of_the_chat_it_resembles(
        channel_store, documents):
    from vaf.core.session import get_session_workspace_dir
    legacy = documents / "red654321"
    legacy.mkdir(parents=True)
    _chat(channel_store, "red654321", OWNER)
    _chat(channel_store, "red654321.", BOB)        # claimed before the id rule

    assert get_session_workspace_dir("red654321.") is None, (
        "a variant id reached the flat legacy folder of another account's chat")
    assert get_session_workspace_dir("red654321") == legacy, (
        "a chat lost its own legacy folder")


def test_a_chat_without_a_scope_keeps_the_legacy_fallback(channel_store, documents):
    """A chat stored before every chat had a folder of its own (`chat_folder_name`)."""
    from vaf.core import data_files
    from vaf.core.session import get_session_workspace_dir
    legacy = documents / "green123456"
    legacy.mkdir(parents=True)
    _chat(channel_store, "green123456.")
    path = channel_store.storage_dir / "green123456..json"
    record = json.loads(data_files.read_bytes(path))
    assert record["metadata"].pop("folder_rule") == 2
    data_files.write_json_atomic(path, record)
    assert get_session_workspace_dir("green123456.") == legacy


def test_an_id_no_session_can_have_has_no_workspace(channel_store, documents):
    """Trimming first read the owner of another chat and returned its folder."""
    from vaf.core.session import get_session_workspace_dir
    own = documents / OWNER[:8] / "red654321"
    own.mkdir(parents=True)
    _chat(channel_store, "red654321", OWNER)
    assert get_session_workspace_dir("red654321") == own
    assert get_session_workspace_dir(" red654321") is None
    assert get_session_workspace_dir("../red654321") is None


# ── a chat at the length limit: missing is missing, not an OSError ─────────────────────────
#
# The legacy name "<id>.json.gz" is 3 bytes longer than "<id>.json", so for an id of 248-250
# bytes, which `check_session_id` accepts, it passes the 255-byte name limit. `Path.exists`
# re-raises ENAMETOOLONG on POSIX, and every reader probed that name: a missing chat of that
# length (the mail chat of a correspondent with a long address) raised OSError 36 instead of
# FileNotFoundError, so the lanes that create a chat on its first message failed, and
# `delete` and `archive` raised after they had already done their work.

_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the full path of a 250-byte name passes the 260 characters a Windows host "
           "refuses without long-path support")


def _long_id(n_bytes):
    return "email_a_" + "x" * (n_bytes - len("email_a_"))


_LONG_IDS = [_long_id(n) for n in (247, 248, 249, 250)] + ["email_a_" + "\u00e4" * 121]


def test_the_long_ids_are_the_lengths_they_claim():
    assert [len(s.encode("utf-8")) for s in _LONG_IDS] == [247, 248, 249, 250, 250]
    for sid in _LONG_IDS:
        assert check_session_id(sid) == sid


@pytest.mark.parametrize("sid", _LONG_IDS, ids=lambda s: f"{len(s.encode())}b")
def test_a_missing_chat_of_every_storable_length_is_missing_not_an_error(tmp_path, sid):
    sm = SessionManager(storage_dir=str(tmp_path / "sessions"))
    with pytest.raises(FileNotFoundError):
        sm.load(sid)
    assert existing_session_files(sm.storage_dir, sid) == []
    fresh = sm.load_or_new(sid, user_scope_id=OWNER, repoint=False)
    assert fresh.id == sid
    assert fresh.metadata.get("user_scope_id") == OWNER
    assert existing_session_files(sm.storage_dir, sid) == [], "load_or_new must not save"


@_POSIX_ONLY
@pytest.mark.parametrize("sid", _LONG_IDS, ids=lambda s: f"{len(s.encode())}b")
def test_a_missing_chat_at_the_length_limit_is_created_by_its_first_message(tmp_path, sid):
    sm = SessionManager(storage_dir=str(tmp_path / "sessions"))
    saved = sm.append_background_message(sid, "hi", create=True, user_scope_id=OWNER)
    assert saved is not None and saved.id == sid
    back = SessionManager(storage_dir=str(tmp_path / "sessions")).load(sid, repoint=False)
    assert back.id == sid
    assert back.metadata.get("user_scope_id") == OWNER
    assert [m.content for m in back.messages] == ["hi"]


def _read_archived(chat_id, scope):
    import asyncio

    from vaf.api import config_routes
    return asyncio.run(config_routes.read_archived_chat(chat_id, _account("someone", scope)))


@_POSIX_ONLY
@pytest.mark.parametrize("n_bytes", [248, 250])
def test_a_stored_chat_at_the_length_limit_archives_and_deletes(channel_store, documents,
                                                                n_bytes):
    """`load` of a stored chat already worked (the plain file is found before the gz name
    is probed), and so did the archive viewer: the `read_archived_chat` step is a
    non-regression check of its conversion. `archive`, `delete_archived` and `delete`
    raised OSError 36 after their move or unlink."""
    sm, sid = channel_store, _long_id(n_bytes)
    chat = Session(id=sid, name="long correspondent")
    chat.metadata["user_scope_id"] = OWNER
    chat.add_message("user", "LONG-CHAT-TEXT")
    sm.save(chat)
    assert sm.load(sid, repoint=False).id == sid

    assert sm.archive(sid, user_scope_id=OWNER) is True
    assert existing_session_files(sm.storage_dir, sid) == []
    assert sid in [c["id"] for c in sm.list_archived(user_scope_id=OWNER)]
    viewed = _read_archived(sid, OWNER)
    assert viewed["id"] == sid and "LONG-CHAT-TEXT" in str(viewed["messages"])
    assert sm.delete_archived(sid, user_scope_id=OWNER) is True
    assert existing_session_files(sm.archive_dir(OWNER), sid) == []

    sm.save(chat)
    assert sm.delete(sid) is True
    assert existing_session_files(sm.storage_dir, sid) == []
    assert sorted(p.name for p in sm.storage_dir.iterdir()) == ["archive", "trash"]
    assert [row["id"] for row in sm.list_deleted(OWNER)] == [sid, sid]


def test_delete_archive_and_delete_archived_act_on_both_files_of_a_chat(channel_store,
                                                                         documents):
    """A chat can sit in "<id>.json" and the legacy "<id>.json.gz" at once. The callers that
    act on a chat's files take every one: a copy left behind would bring the chat back
    through `load`, which falls back to the gz file."""
    sm, sid = channel_store, "red654321"

    def both(store_dir):
        chat = Session(id=sid, name="two files")
        chat.metadata["user_scope_id"] = OWNER
        sm.save(chat)
        sm.save(chat, compress=True)
        pair = [store_dir / f"{sid}.json", store_dir / f"{sid}.json.gz"]
        assert existing_session_files(store_dir, sid) == pair
        return pair

    both(sm.storage_dir)
    assert sm.delete(sid) is True
    assert existing_session_files(sm.storage_dir, sid) == []

    both(sm.storage_dir)
    assert sm.archive(sid, user_scope_id=OWNER) is True
    assert existing_session_files(sm.storage_dir, sid) == []
    archive = sm.archive_dir(OWNER)
    assert existing_session_files(archive, sid) == [archive / f"{sid}.json",
                                                    archive / f"{sid}.json.gz"]
    assert sm.delete_archived(sid, user_scope_id=OWNER) is True
    assert existing_session_files(archive, sid) == []


@_POSIX_ONLY
def test_a_queued_task_opens_a_missing_chat_at_the_length_limit(channel_store):
    """The terminal's task lane creates the chat and then checks whether it is on disk; that
    check probed the gz name too and raised after the chat had been opened."""
    from vaf.cli.cmd import run as run_mod
    sid = _long_id(250)
    chat = run_mod._open_chat(channel_store, sid, OWNER)
    assert chat.id == sid and chat.metadata.get("user_scope_id") == OWNER
    assert existing_session_files(channel_store.storage_dir, sid) == [
        channel_store.storage_dir / f"{sid}.json"]


@_POSIX_ONLY
def test_the_unit_view_sees_a_long_chat_as_its_owners(channel_store):
    """The sub-agent view asks the live store first and the account's archive only when the
    live store has no file; for a chat archived while its unit runs, that probe raised on
    the gz name, and the owner lost the view of the units running from that chat."""
    from vaf.api import supervisor_routes as srv
    live, archived = _long_id(250), _long_id(249)
    _chat(channel_store, live, OWNER)
    _chat(channel_store, archived, OWNER)
    assert channel_store.archive(archived, user_scope_id=OWNER) is True
    assert srv._owned_session_ids(OWNER, [live, archived]) == {live, archived}
    assert srv._owned_session_ids(BOB, [live, archived]) == set()


@_POSIX_ONLY
def test_the_channel_mirror_finds_a_long_chat_file_or_none(channel_store):
    from vaf.core import channel_history
    sid = _long_id(250)
    assert channel_history._session_file(sid) is None
    _chat(channel_store, sid, OWNER)
    assert channel_history._session_file(sid) == channel_store.storage_dir / f"{sid}.json"
    assert channel_history._session_file("../escape") is None


@pytest.mark.parametrize("sid", _LONG_IDS[1:4], ids=lambda s: f"{len(s.encode())}b")
def test_the_gate_on_a_missing_long_id_is_unchanged(gate_store, sid):
    """Non-regression: the gate failed closed on the OSError before (it treats a chat it
    cannot prove absent as existing), so it answered these the same way. This pins that
    the conversion keeps its answers."""
    assert session_access_allowed(gate_store, sid, user_scope_id=BOB, is_admin=False,
                                  allow_missing=True)[0] is False
    assert session_access_allowed(gate_store, sid, user_scope_id=ADMIN, is_admin=True)[0] is True


@_POSIX_ONLY
@pytest.mark.parametrize("n_bytes", [248, 250])
def test_the_gate_on_a_stored_long_chat_answers_by_ownership(gate_store, n_bytes):
    sid = _long_id(n_bytes)
    chat = Session(id=sid, name="owner's long chat")
    chat.metadata["user_scope_id"] = OWNER
    gate_store.save(chat)
    allowed, loaded = session_access_allowed(gate_store, sid, user_scope_id=OWNER,
                                             is_admin=False)
    assert allowed is True and loaded.id == sid
    assert session_access_allowed(gate_store, sid, user_scope_id=BOB, is_admin=False,
                                  allow_missing=True)[0] is False


class _StatFails:
    """A candidate path whose stat fails with one errno; its name is the real one."""

    def __init__(self, real, err):
        self._real, self._err = real, err

    def __fspath__(self):
        return os.fspath(self._real)

    def exists(self):
        raise OSError(self._err, os.strerror(self._err))


@pytest.mark.parametrize("which", [0, 1], ids=["json", "gz"])
def test_only_a_name_too_long_counts_as_missing(tmp_path, monkeypatch, which):
    """ENAMETOOLONG for a name longer than the filesystem holds means no file can carry it.
    The same errno for a name that fits (the whole path is past the path limit) and any
    other stat failure mean the chat may exist and cannot be checked: it must not be
    replaced by an empty one, and the gate must not let a caller start it."""
    import errno

    import vaf.core.session as session_mod

    sid = "green123456"            # a minted id: a non-admin may start it when it is missing
    sm = SessionManager(storage_dir=str(tmp_path / "sessions"))
    real = session_mod.session_file_paths

    def failing(err):
        def paths(storage_dir, session_id):
            pair = list(real(storage_dir, session_id))
            pair[which] = _StatFails(pair[which], err)
            return tuple(pair)
        return paths

    # A filesystem whose names hold 8 units: this name is too long to exist.
    monkeypatch.setattr(session_mod, "session_file_paths", failing(errno.ENAMETOOLONG))
    monkeypatch.setattr(session_mod, "_max_name_length", lambda directory: 8)
    with pytest.raises(FileNotFoundError):
        sm.load(sid)
    assert sm.load_or_new(sid, user_scope_id=OWNER, repoint=False).id == sid
    assert session_access_allowed(sm, sid, user_scope_id=BOB, is_admin=False,
                                  allow_missing=True)[0] is True

    # A filesystem without a name limit (-1): the errno cannot be about the name.
    monkeypatch.setattr(session_mod, "_max_name_length", lambda directory: -1)
    with pytest.raises(OSError) as refused:
        sm.load(sid)
    assert refused.value.errno == errno.ENAMETOOLONG

    # A name exactly as long as the limit fits, so the errno cannot be about it.
    exact = len((f"{sid}.json", f"{sid}.json.gz")[which])
    monkeypatch.setattr(session_mod, "_max_name_length", lambda directory: exact)
    with pytest.raises(OSError) as refused:
        sm.load(sid)
    assert refused.value.errno == errno.ENAMETOOLONG
    monkeypatch.setattr(session_mod, "_max_name_length", lambda directory: exact - 1)
    with pytest.raises(FileNotFoundError):
        sm.load(sid)

    # The real limit: the name fits, so the errno is about the path, not the file.
    monkeypatch.undo()
    for err in (errno.ENAMETOOLONG, errno.EACCES):
        monkeypatch.setattr(session_mod, "session_file_paths", failing(err))
        with pytest.raises(OSError) as refused:
            sm.load(sid)
        assert refused.value.errno == err
        with pytest.raises(OSError) as refused:
            sm.load_or_new(sid, user_scope_id=OWNER, repoint=False)
        assert refused.value.errno == err
        assert session_access_allowed(sm, sid, user_scope_id=BOB, is_admin=False,
                                      allow_missing=True)[0] is False
        assert session_access_allowed(sm, sid, user_scope_id=ADMIN, is_admin=True)[0] is True
        assert list(sm.storage_dir.iterdir()) == [], "a chat that could not be checked was created"
        monkeypatch.undo()


@pytest.mark.skipif(sys.platform == "win32" or os.mkdir not in os.supports_dir_fd,
                    reason="builds the deep store relative to directory descriptors (POSIX)")
def test_a_store_past_the_path_limit_is_not_read_as_empty(tmp_path):
    """Measured on the real kernel: a store whose full path passes the system's path limit
    answers ENAMETOOLONG for every name in it, a short one included. That says nothing
    about the chat, so it must not read as missing: the gate kept refusing a non-admin
    the minted id another account's chat already holds."""
    import errno

    names = ["d" * 200] * 24                 # 4824 bytes below tmp_path, past 4096 and 1024
    fds = [os.open(str(tmp_path), os.O_RDONLY)]
    try:
        for name in names:
            os.mkdir(name, dir_fd=fds[-1])
            fds.append(os.open(name, os.O_RDONLY, dir_fd=fds[-1]))
        os.close(os.open("green123456.json", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=fds[-1]))
        deep = tmp_path.joinpath(*names)
        with pytest.raises(OSError) as refused:
            existing_session_files(deep, "green123456")
        assert refused.value.errno == errno.ENAMETOOLONG
        sm = SessionManager(storage_dir=str(tmp_path / "sessions"))
        sm.storage_dir = deep
        assert session_access_allowed(sm, "green123456", user_scope_id=BOB, is_admin=False,
                                      allow_missing=True)[0] is False
    finally:
        # By descriptor: no call below may name the deep path itself.
        if len(fds) == len(names) + 1:
            try:
                os.unlink("green123456.json", dir_fd=fds[-1])
            except FileNotFoundError:
                pass
        for i in range(len(fds) - 1, 0, -1):
            os.close(fds[i])
            os.rmdir(names[i - 1], dir_fd=fds[i - 1])
        os.close(fds[0])


@_POSIX_ONLY
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="root enters a directory without permission")
def test_a_plain_chat_opens_when_its_legacy_name_cannot_be_checked(channel_store, tmp_path):
    """A reader that opens one file stops at the plain one, as the store's lookup always
    did: a legacy gz name that cannot be checked (a link into a directory the process may
    not enter) is never looked at. A caller that needs every file still fails closed."""
    from vaf.api import supervisor_routes as srv
    from vaf.cli.cmd import run as run_mod
    from vaf.core import channel_history

    sm, sid = channel_store, "red654321"
    _chat(sm, sid, OWNER)
    plain = sm.storage_dir / f"{sid}.json"
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "chat").write_bytes(b"x")
    (sm.storage_dir / f"{sid}.json.gz").symlink_to(locked / "chat")
    locked.chmod(0)
    try:
        assert sm.load(sid, repoint=False).metadata.get("user_scope_id") == OWNER
        assert existing_session_files(sm.storage_dir, sid, first=True) == [plain]
        assert channel_history._session_file(sid) == plain
        assert run_mod._open_chat(sm, sid, OWNER).id == sid
        assert srv._owned_session_ids(OWNER, [sid]) == {sid}
        assert session_access_allowed(sm, sid, user_scope_id=OWNER, is_admin=False)[0] is True
        with pytest.raises(PermissionError):
            existing_session_files(sm.storage_dir, sid)
    finally:
        locked.chmod(0o700)


# The web server's delete and hide confirmation asks whether a chat has a file at all: an
# absent chat has nothing to confirm, one that may exist and cannot be checked is asked about.

@_POSIX_ONLY
@pytest.mark.parametrize("sid", _LONG_IDS[1:4], ids=lambda s: f"{len(s.encode())}b")
def test_the_delete_confirmation_sees_a_missing_long_chat_as_missing(channel_store,
                                                                     monkeypatch, sid):
    """The legacy gz name of a 248-250-byte id is past the name limit; probing it by hand
    raised ENAMETOOLONG, which read as "cannot tell", so deleting a chat that was already
    gone asked for a confirmation."""
    import vaf.harness.web_server as ws
    monkeypatch.setattr(ws, "session_mgr", channel_store)
    assert ws._session_record_exists(sid) is False


def test_the_delete_confirmation_answers_present_or_absent_as_before(channel_store,
                                                                     monkeypatch):
    import vaf.harness.web_server as ws
    sm = channel_store
    monkeypatch.setattr(ws, "session_mgr", sm)
    assert ws._session_record_exists("green123456") is False
    assert ws._session_record_exists("../x") is False
    _chat(sm, "red654321", OWNER)
    assert ws._session_record_exists("red654321") is True
    sm.save(Session(id="yellow012345", name="legacy"), compress=True)
    assert existing_session_files(sm.storage_dir, "yellow012345") == [
        sm.storage_dir / "yellow012345.json.gz"]
    assert ws._session_record_exists("yellow012345") is True
    if sys.platform != "win32":
        long_sid = _long_id(250)
        _chat(sm, long_sid, OWNER)
        assert ws._session_record_exists(long_sid) is True


@_POSIX_ONLY
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="root enters a directory without permission")
def test_the_delete_confirmation_asks_when_the_store_cannot_be_read(channel_store,
                                                                    monkeypatch):
    import vaf.harness.web_server as ws
    sm = channel_store
    monkeypatch.setattr(ws, "session_mgr", sm)
    _chat(sm, "red654321", OWNER)
    sm.storage_dir.chmod(0o600)
    try:
        assert ws._session_record_exists("green123456") is True
        assert ws._session_record_exists("red654321") is True
    finally:
        sm.storage_dir.chmod(0o700)


# Every probe of the two files of one id goes through `existing_session_files`. Two checks:
# the pair is spelled in one place, and no function that builds the pair with
# `session_file_paths` (under its own name or an import alias) stats what it got, inline,
# in a loop or through a variable: the idiom that carried the defect into nine readers.
# Named boundary: it catches that idiom, not every possible probe. It does not see code
# outside a function (module level, a module-level lambda), a function that returns the
# pair to a caller that stats it, a probe by reading or opening (`read_bytes` inside
# `try/except FileNotFoundError`), `os.access`, or a call reached through
# `getattr(p, "exists")()`. The behaviour tests above pin every converted reader.
_PAIR_SPELLED = re.compile(r"\}\.json\.gz|\(\s*['\"]\.json['\"]\s*,\s*['\"]\.json\.gz['\"]\s*\)"
                           r"|\(\s*['\"]\.json\.gz['\"]\s*,\s*['\"]\.json['\"]\s*\)")
_STAT_CALLS = {"exists", "is_file", "isfile", "stat", "lstat", "lexists"}
_PAIR_ALLOWED = {
    # The one place the pair is spelled.
    ("vaf/core/session.py", 'return base / f"{sid}.json", base / f"{sid}.json.gz"'),
    # Parses a globbed file name back into its id; probes nothing.
    ("vaf/core/channel_history.py", 'for suffix in (".json.gz", ".json"):'),
}
_PROBE_ALLOWED = {
    # The helper itself.
    ("vaf/core/session.py", "existing_session_files"),
    # Reads modification time and size of each candidate for a cache key; any OSError
    # skips that candidate. Not converted: it needs each file's stat, not its existence, so
    # `existing_session_files` plus a stat per result would stat every candidate twice on
    # each room projection, keep the per-path `except OSError` for the race between the two,
    # and delete no code.
    ("vaf/core/app_link/room.py", "_file_signature"),
}


def _builds_pair(node, names):
    return any(isinstance(n, ast.Call) and (
        getattr(n.func, "id", None) in names or getattr(n.func, "attr", None) in names)
        for n in ast.walk(node))


def _stats(node):
    """A stat call on anything but a ``.parent``: the directory a candidate sits in is
    not one of the pair."""
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr in _STAT_CALLS
               and not (isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "parent")
               for n in ast.walk(node))


def _hand_probes(source):
    """Names of the functions in ``source`` that call `session_file_paths` and stat."""
    tree = ast.parse(source)
    names = {"session_file_paths"} | {
        alias.asname for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        for alias in node.names if alias.name == "session_file_paths" and alias.asname}
    return [fn.name for fn in ast.walk(tree)
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and _builds_pair(fn, names) and _stats(fn)]


def _session_pair_offences():
    found = []
    for path in sorted((_REPO / "vaf").rglob("*.py")):
        rel = path.relative_to(_REPO).as_posix()
        source = path.read_bytes().decode("utf-8")
        for i, line in enumerate(source.splitlines()):
            if _PAIR_SPELLED.search(line) and (rel, line.strip()) not in _PAIR_ALLOWED:
                found.append(f"{rel}:{i + 1}: {line.strip()}")
        if "session_file_paths" in source:
            found += [f"{rel}: {name}()" for name in _hand_probes(source)
                      if (rel, name) not in _PROBE_ALLOWED]
    return found


def test_the_session_file_pair_is_spelled_in_one_place():
    assert _session_pair_offences() == []


def test_the_pair_guard_sees_each_hand_written_form():
    """The guard proves itself on the forms the store's readers used before."""
    forms = [
        'for cand in (d / f"{sid}.json", d / f"{sid}.json.gz"):',
        'for ext in (".json", ".json.gz"):',
    ]
    assert all(_PAIR_SPELLED.search(f) for f in forms)
    probes = {
        "inline": "def f(d, sid):\n    return any(p.exists() for p in session_file_paths(d, sid))\n",
        "loop": "def f(d, sid):\n    for p in session_file_paths(d, sid):\n        if p.exists():\n"
                "            return p\n",
        "variable": "def f(self, sid):\n    paths = session_file_paths(self.storage_dir, sid)\n"
                    "    for p in paths:\n        if p.is_file():\n            return p\n",
        "stat": "def f(d, sid):\n    return [p.stat() for p in vaf.core.session.session_file_paths(d, sid)]\n",
        "alias": "def f(d, sid):\n    from vaf.core.session import session_file_paths as sfp\n"
                 "    return any(p.exists() for p in sfp(d, sid))\n",
    }
    for form, source in probes.items():
        assert _hand_probes(source) == ["f"], form
    assert _hand_probes("def f(d, sid):\n    return existing_session_files(d, sid)\n") == []
    # The candidates' directory is not a candidate.
    assert _hand_probes("def f(d, sid):\n    a, b = session_file_paths(d, sid)\n"
                        "    return a.parent.exists()\n") == []
    for (rel, text) in _PAIR_ALLOWED:
        assert text in (_REPO / rel).read_bytes().decode("utf-8"), f"stale entry: {rel}: {text}"
    for (rel, name) in _PROBE_ALLOWED:
        assert name in _hand_probes((_REPO / rel).read_bytes().decode("utf-8")), (
            f"stale entry: {rel}: {name}")


_FUZZ_ASCII = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
_FUZZ_ALPHABET = _FUZZ_ASCII + " " + "\u00e4\u20ac\U0001f600"


def _fuzz_id(rng):
    """An id of a byte length drawn uniformly from 1 to the limit; a space only inside."""
    target = rng.randint(1, SESSION_ID_MAX_BYTES)
    chars, size = [], 0
    while size < target:
        c = rng.choice(_FUZZ_ALPHABET)
        if size + len(c.encode("utf-8")) > target:
            c = rng.choice(_FUZZ_ASCII)
        chars.append(c)
        size += len(c.encode("utf-8"))
    for end in (0, -1):
        if chars[end] == " ":
            chars[end] = "a"
    return "".join(chars)


def test_any_accepted_id_is_missing_or_stored_never_an_oserror(channel_store, documents,
                                                               monkeypatch):
    """Seeded: VAF_FUZZ_SEED (704) and VAF_FUZZ_DRAWS (150; raise it outside the suite)."""
    import vaf.harness.web_server as ws
    rng = random.Random(int(os.environ.get("VAF_FUZZ_SEED", "704")))
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "150"))
    sm = channel_store
    monkeypatch.setattr(ws, "session_mgr", sm)
    mismatches, checked = [], 0
    for _ in range(draws):
        sid = _fuzz_id(rng)
        try:
            check_session_id(sid)
        except InvalidSessionId:
            continue
        checked += 1
        size = len(sid.encode("utf-8"))
        try:
            with pytest.raises(FileNotFoundError):
                sm.load(sid, repoint=False)
            assert ws._session_record_exists(sid) is False
            assert sm.load_or_new(sid, user_scope_id=OWNER, repoint=False).id == sid
            if sys.platform != "win32":
                sm.save(Session(id=sid, name="fuzz"))
                assert sm.load(sid, repoint=False).id == sid
                assert ws._session_record_exists(sid) is True
                assert sm.delete(sid) is True
                assert list(sm.storage_dir.iterdir()) == []
        except (Exception, pytest.fail.Exception) as exc:  # collected, reported below
            mismatches.append((size, sid[:40], repr(exc)[:120]))
    assert checked > draws // 2
    assert mismatches == []
