# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One owner rule for every list of chats: `vaf.list_sessions`, `list_conversations` and the
chat surfaces' `list_ui` built on it.

A chat without an owner is the machine owner's (`is_session_owner`), the same answer the open
gate gives: before, the sidebar listed such a chat to every account, and every account but
the machine owner was refused opening it. Real `SessionManager`s on scratch stores.

MUTATIONS, each turns the named tests red:
- filter after `list(limit)` in `list_conversations` -> test_list_sessions_limits_after_the_filter
  and the store fuzz;
- `list()`'s lenient rule instead of the owner rule -> test_list_sessions_of_a_tenant,
  test_list_ui_*_tenant, the classifier fuzz;
- None means no filter -> test_list_sessions_none_is_the_machine_owner,
  test_list_ui_none_is_the_owner;
- keep the old `list_ui` loop -> test_list_ui_rooms_then_conversations (tenant);
- hand `user_scope_id` to the row sources unresolved -> test_list_ui_none_is_the_owner.

FUZZ: the classifier draws 400 cases in the suite (seed 564) and the store walk 40 stores
(seed 5640); the larger runs (20,000 and 1,000) run outside the suite with the same code and
the seed given on the command line (`python tests/test_session_owner_rule.py <seed> <draws>
<stores>`).
"""
import json
import os
import random
import sys
from pathlib import Path

import pytest

from vaf.core.channels import CHAT_CHANNELS, CHAT_SESSION_PREFIXES

ADMIN = "6f9619ff-8b86-d011-b42d-00c04fc964ff"
ALICE = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
BOB = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"

ROW_KEYS = {"id", "name", "created_at", "updated_at", "model", "message_count", "summary",
            "metadata"}


@pytest.fixture
def owner(monkeypatch):
    import vaf.core.config as config_mod
    monkeypatch.setattr(config_mod, "get_local_admin_scope_id", lambda: ADMIN)
    return ADMIN


@pytest.fixture
def store(monkeypatch, tmp_path, owner):
    import vaf.core.session as session_module
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_module, "_manager", None)
    return sessions


_clock = [1_700_000_000]


def _seed(directory, sid, *, scope=None, source=None, hidden=False, mtime=None):
    """One stored session; `mtime` orders the store (newest first)."""
    from vaf.core.session import Session, SessionManager
    session = Session(id=sid, name=f"name-{sid}")
    if scope is not None:
        session.metadata["user_scope_id"] = scope
    if source is not None:
        session.metadata["source"] = source
    if hidden:
        session.metadata["hidden_from_list"] = True
    session.add_message(role="user", content=f"hello {sid}")
    mgr = SessionManager(storage_dir=str(directory))
    mgr.save(session, sync_state=False)
    if mtime is None:
        _clock[0] += 10
        mtime = _clock[0]
    for path in Path(directory).glob(f"{sid}.json*"):
        os.utime(path, (mtime, mtime))


def _ids(rows):
    return [r["id"] for r in rows]


# ── vaf.list_sessions ────────────────────────────────────────────────────────────────

def _a_mixed_store(d):
    _seed(d, "alice-old", scope=ALICE)
    _seed(d, "legacy-chat")                                    # no owner: the machine owner's
    _seed(d, "admin-chat", scope=ADMIN)
    _seed(d, "bob-chat", scope=BOB)
    _seed(d, "telegram_42", scope=ALICE)                       # messenger, by its id
    _seed(d, "alice-wa", scope=ALICE, source="whatsapp")       # messenger, by its source
    _seed(d, "thinking_alice_1", scope=ALICE)                  # thinking run, by its id
    _seed(d, "alice-think", scope=ALICE, source="thinking")    # thinking run, by its source
    _seed(d, "alice-hidden", scope=ALICE, hidden=True)
    _seed(d, "alice-new", scope=ALICE)


def test_list_sessions_of_a_tenant(store):
    import vaf
    _a_mixed_store(store)
    rows = vaf.list_sessions(ALICE)
    assert _ids(rows) == ["alice-new", "alice-old"]
    assert all(set(r) == ROW_KEYS for r in rows)


def test_list_sessions_of_the_machine_owner_holds_its_legacy_chats(store):
    import vaf
    _a_mixed_store(store)
    assert _ids(vaf.list_sessions(ADMIN)) == ["admin-chat", "legacy-chat"]


def test_list_sessions_none_is_the_machine_owner(store):
    import vaf
    _a_mixed_store(store)
    assert vaf.list_sessions() == vaf.list_sessions(ADMIN)
    assert vaf.list_sessions(None, limit=0) == [] and vaf.list_sessions(ALICE, limit=-1) == []


def test_list_sessions_limits_after_the_filter(store):
    import vaf
    _seed(store, "alice-chat", scope=ALICE)
    for i in range(25):
        _seed(store, f"telegram_{i}", scope=ALICE)
    assert _ids(vaf.list_sessions(ALICE, limit=1)) == ["alice-chat"]


def test_a_blank_owner_is_the_machine_owners(store):
    """Regression row from the store fuzz (seed 5640, store 1): an owner of spaces only is
    a missing owner, so the machine owner's chat. `list()`'s own scope filter read it as
    another account and dropped the row before the owner rule was asked."""
    import vaf
    _seed(store, "blank-owner", scope="   ")
    _seed(store, "empty-owner", scope="")
    assert _ids(vaf.list_sessions(ADMIN)) == ["empty-owner", "blank-owner"]
    assert vaf.list_sessions(ALICE) == []
    from vaf.core.session import SessionManager
    assert SessionManager().newest_web_chat(None) == "empty-owner"


@pytest.mark.parametrize("bad", ["", "   ", "\t", f"  {ALICE} ", "not-a-uuid", 123])
def test_only_none_names_the_machine_owner(store, bad):
    """A blank or malformed scope raises, as `vaf.Agent(user_scope=...)` does: answering it
    with the machine owner's chats (names and first-message excerpts) is the fall-toward-
    admin leak the facade refuses everywhere else."""
    import vaf
    _a_mixed_store(store)
    with pytest.raises(ValueError, match="user_scope"):
        vaf.list_sessions(bad)
    with pytest.raises(ValueError, match="user_scope"):
        vaf.Agent(user_scope=bad)


def test_the_facade_scope_is_parsed_like_the_constructors(store):
    """The same canonical spelling as `Agent(user_scope=...)`, which binds str(UUID)."""
    import vaf
    _seed(store, "alice-chat", scope=ALICE)
    assert _ids(vaf.list_sessions(ALICE.upper())) == ["alice-chat"]


def test_a_padded_owner_is_nobodys_as_at_the_gate(store):
    """The owner rule compares a stored owner exactly, as the web's ownership gate does: an
    owner written with padding (only a hand-edited or restored file has one) is not the
    account it resembles, in the list, in the facade and at the gate alike."""
    import vaf
    from vaf.core.session import SessionManager, is_session_owner, session_access_allowed
    _seed(store, "padded-owner", scope=f"{ALICE} ")
    assert vaf.list_sessions(ALICE) == []
    assert not is_session_owner({"user_scope_id": f"{ALICE} "}, ALICE)
    allowed, _ = session_access_allowed(SessionManager(), "padded-owner",
                                        user_scope_id=ALICE, is_admin=False)
    assert not allowed


# ── list_ui: rooms, then the conversations ───────────────────────────────────────────

@pytest.fixture
def rooms(monkeypatch):
    import vaf.core.session as session_module
    asked = []

    def room_rows(scope=None):
        asked.append(("room", scope))
        return [{"id": "room:r1", "kind": "room"}]

    def app_rows(scope=None):
        asked.append(("app", scope))
        return [{"id": "app:1", "kind": "app_room"}] if scope else []

    monkeypatch.setattr(session_module, "_room_rows", room_rows)
    monkeypatch.setattr(session_module, "_app_room_rows", app_rows)
    return asked


def test_list_ui_rooms_then_conversations(store, rooms):
    from vaf.core.session import SessionManager
    _a_mixed_store(store)
    mgr = SessionManager()
    # A tenant: rooms first, then only its own chats; no ownerless chat it could not open.
    assert _ids(mgr.list_ui(limit=50, user_scope_id=ALICE)) == \
        ["app:1", "room:r1", "alice-new", "alice-old"]
    # The machine owner: the same rows the old rule gave on a store without channel-sourced
    # chats under a web-style id (here: the hidden-free web chats it or nobody owns).
    old_rule = [r["id"] for r in mgr.list(limit=50, user_scope_id=ADMIN)
                if not r["id"].startswith(("thinking_",) + CHAT_SESSION_PREFIXES)
                and (r["metadata"] or {}).get("source") not in ("thinking",) + CHAT_CHANNELS]
    assert _ids(mgr.list_ui(limit=50, user_scope_id=ADMIN))[2:] == old_rule


def test_list_ui_none_is_the_owner(store, rooms):
    from vaf.core.session import SessionManager
    _a_mixed_store(store)
    mgr = SessionManager()
    assert mgr.list_ui(limit=50) == mgr.list_ui(limit=50, user_scope_id=ADMIN)
    assert ("room", ADMIN) in rooms and ("app", ADMIN) in rooms
    assert ("room", None) not in rooms and ("app", None) not in rooms


# ── fuzz: the classifier ─────────────────────────────────────────────────────────────

_ACCOUNTS = (None, "", "   ", ADMIN, f"  {ADMIN} ", ALICE, BOB)
_SOURCES = (None, "web", "thinking", "automation_result") + tuple(CHAT_CHANNELS)
_ID_SHAPES = ("green123456", "web-default-ab12cd34", "thinking_ab12cd34_1") + tuple(
    f"{p}42" for p in CHAT_SESSION_PREFIXES)


def _reference_owner(meta, account, admin):
    """The rule's words: an account of None or blank is the local admin, otherwise the
    account stripped; an owner that is missing or blank is the local admin, otherwise the
    owner exactly as stored, as the web's gate compares it."""
    acct = (account or "").strip() or admin
    own = (meta or {}).get("user_scope_id")
    own = own if (own or "").strip() else admin
    return bool(acct) and acct == own


def _reference_web_chat(sid, meta):
    """A web chat: not a thinking run's or a messenger chat's id, not a thinking or channel
    source, not hidden."""
    sid = (sid or "").strip()
    if not sid or sid.startswith("thinking_"):
        return False
    if any(sid.startswith(p) for p in CHAT_SESSION_PREFIXES):
        return False
    meta = meta or {}
    if meta.get("source") == "thinking" or meta.get("source") in CHAT_CHANNELS:
        return False
    return not meta.get("hidden_from_list")


def _draw_meta(rng):
    if rng.random() < 0.1:
        return None
    meta = {}
    if rng.random() < 0.8:
        meta["user_scope_id"] = rng.choice(_ACCOUNTS)
    if rng.random() < 0.6:
        meta["source"] = rng.choice(_SOURCES)
    if rng.random() < 0.15:
        meta["hidden_from_list"] = True
    return meta


def classifier_mismatches(seed, draws, admin=ADMIN):
    from vaf.core.session import is_owned_web_chat, is_session_owner
    rng = random.Random(seed)
    bad = []
    for _ in range(draws):
        sid, meta, account = rng.choice(_ID_SHAPES), _draw_meta(rng), rng.choice(_ACCOUNTS)
        owner_ok = _reference_owner(meta, account, admin)
        if is_session_owner(meta, account) != owner_ok:
            bad.append(("owner", sid, meta, account))
        want = _reference_web_chat(sid, meta) and owner_ok
        if is_owned_web_chat(sid, meta, account) != want:
            bad.append(("web_chat", sid, meta, account))
    return bad


def test_the_owner_rule_matches_its_words(owner):
    assert classifier_mismatches(564, 400) == []


def test_no_configured_owner_names_nobody(monkeypatch):
    """No scope given and none configured: no account can be named, so nothing is owned."""
    import vaf.core.config as config_mod
    from vaf.core.session import is_session_owner
    monkeypatch.setattr(config_mod, "get_local_admin_scope_id", lambda: "")
    assert not is_session_owner({}, None)
    assert is_session_owner({"user_scope_id": ALICE}, ALICE)


# ── fuzz: the store walk with its limit ──────────────────────────────────────────────

_STORE_IDS = ("web", "chat", "default") + tuple(p.rstrip("_") for p in CHAT_SESSION_PREFIXES) \
    + ("thinking",)


def _draw_store(rng, directory):
    rows = []
    for i in range(rng.randint(0, 30)):
        stem = rng.choice(_STORE_IDS)
        sid = f"{stem}_{i}x{rng.randint(0, 99)}" if stem in ("thinking",) + tuple(
            p.rstrip("_") for p in CHAT_SESSION_PREFIXES) else f"{stem}{i}x{rng.randint(0, 99)}"
        meta = _draw_meta(rng) or {}
        scope = meta.get("user_scope_id")
        mtime = 1_600_000_000 + i * 7
        _seed(directory, sid, scope=scope, source=meta.get("source"),
              hidden=bool(meta.get("hidden_from_list")), mtime=mtime)
        rows.append((mtime, sid, {k: v for k, v in meta.items() if v is not None}))
    return rows


def store_mismatches(seed, stores, base, admin=ADMIN):
    from vaf.core.session import SessionManager
    rng = random.Random(seed)
    bad = []
    for n in range(stores):
        directory = Path(base) / f"store{n}"
        directory.mkdir(parents=True)
        rows = _draw_store(rng, directory)
        account, limit = rng.choice(_ACCOUNTS), rng.randint(0, 35)
        want = [sid for _m, sid, meta in sorted(rows, key=lambda r: r[0], reverse=True)
                if _reference_web_chat(sid, meta) and _reference_owner(meta, account, admin)]
        want = want[:limit] if limit > 0 else []
        got = _ids(SessionManager(storage_dir=str(directory)).list_conversations(account, limit))
        if got != want:
            bad.append((n, account, limit, got, want))
    return bad


def test_the_listing_matches_its_reference(owner, tmp_path):
    assert store_mismatches(5640, 40, tmp_path) == []


if __name__ == "__main__":
    # The large runs, outside the suite: python tests/test_session_owner_rule.py SEED DRAWS
    # STORES, with a scratch HOME, the admin scope fixed to ADMIN by the caller's config.
    import tempfile

    import vaf.core.config as _config
    _config.get_local_admin_scope_id = lambda: ADMIN
    seed, draws, stores = (int(a) for a in sys.argv[1:4])
    classifier = classifier_mismatches(seed, draws)
    with tempfile.TemporaryDirectory() as base:
        listing = store_mismatches(seed, stores, base)
    print(json.dumps({"seed": seed, "classifier_draws": draws,
                      "classifier_mismatches": len(classifier), "stores": stores,
                      "store_mismatches": len(listing),
                      "first": (classifier + listing)[:3]}, default=str))
