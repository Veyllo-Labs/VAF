# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A session the caller already loaded is judged by the one ownership rule.

`session_access_allowed(..., loaded=x)` answers about `x` without loading the id again. Its
callers in the web server used to decide by hand, with a text comparison of the two scopes
(`scope is not None and str(scope) == str(caller)`), in three places: the WebSocket gate's
check of the chat `set_sidebar_documents` opened, `_resolve_session_workspace` and
`/api/image/describe`. Each lacked the rule's non-empty clause, so a caller whose scope is
None passed on a chat recorded under the text "None", and a caller whose scope is "" passed
on a chat recorded under "". Measured before the change: 4 of 80 identity x owner cells
differed, all of them the copy allowing what the rule refuses.

Holding an object is no proof of anything about the id: an object under another id is
refused, and an unsaved one for a missing id (what `load_or_new` returns, already naming the
caller as owner) is judged as that missing id, so it claims nothing the load path refuses.
"""
from __future__ import annotations

import errno
import itertools
import os
import random
import re
import types
from pathlib import Path

import pytest
from fastapi import HTTPException

import vaf.core.config as cfg
from vaf.core.config import is_admin_identity
from vaf.core.session import (SESSION_COLOURS, SessionManager, default_session_id,
                              session_access_allowed, session_file_paths)

REPO = Path(__file__).resolve().parents[1]
ADMIN = "12345678-1234-5678-1234-567812345678"     # synthetic machine owner
ALICE = "ab12cd34-0000-4000-8000-000000000001"     # synthetic account
BOB = "ab12cd34-0000-4000-8000-000000000002"       # synthetic account
SID = "red654321"
OTHER = "yellow012345"
_ABSENT = object()                                 # the session records no owner key


@pytest.fixture(autouse=True)
def _admin_scope(monkeypatch):
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: ADMIN)


def _session(owner, sid=SID):
    metadata = {} if owner is _ABSENT else {"user_scope_id": owner}
    return types.SimpleNamespace(id=sid, metadata=metadata)


def _on_disk(storage_dir, sid=SID):
    """A file under the id, so the rule sees a stored chat (its content is never read)."""
    session_file_paths(storage_dir, sid)[0].write_bytes(b"{}")
    return storage_dir


class _NoLoadStore:
    """A store the `loaded` path must not read: `load` fails the test loudly."""

    def __init__(self, storage_dir):
        self.storage_dir = storage_dir
        self.loads = 0

    def load(self, sid):
        self.loads += 1
        raise AssertionError(f"load({sid!r}) called although the session was handed in")


class _OneSessionStore:
    """The unchanged path: `load` returns the very object the `loaded` call is handed."""

    def __init__(self, storage_dir, session):
        self.storage_dir = storage_dir
        self._session = session

    def load(self, sid):
        return self._session


def _reference(role, scope, owner) -> bool:
    """The policy as the rule's docstring states it: an admin passes; otherwise the recorded
    owner exists, the caller's scope is not empty, and the two are the same text."""
    if is_admin_identity(role, scope):
        return True
    if owner is _ABSENT or owner is None:
        return False
    return str(scope or "") != "" and str(owner) == str(scope)


def _both_paths(tmp_path, role, scope, owner):
    session = _session(owner)
    is_admin = is_admin_identity(role, scope)
    _on_disk(tmp_path)
    no_load = _NoLoadStore(tmp_path)
    with_loaded = session_access_allowed(no_load, SID, user_scope_id=scope,
                                         is_admin=is_admin, loaded=session)
    via_load = session_access_allowed(_OneSessionStore(tmp_path, session), SID,
                                      user_scope_id=scope, is_admin=is_admin)
    return session, no_load, with_loaded, via_load


_ROLES = ["user", "admin", None]
_SCOPES = [ALICE, None, "", " ", "None", ADMIN]
_OWNERS = [_ABSENT, None, "", " ", "None", ALICE, ADMIN, "ALICE "]


def test_a_loaded_session_is_judged_without_a_load(tmp_path):
    """MUTATIONS: call `manager.load` despite `loaded` - red (the store raises, the rule
    answers without the session); drop the `str(user_scope_id or "") != ""` clause - red on
    4 cells (the reference model); return the old hand copy's answer for `loaded` - red."""
    for role, scope, owner in itertools.product(_ROLES, _SCOPES, _OWNERS):
        session, no_load, with_loaded, via_load = _both_paths(tmp_path, role, scope, owner)
        cell = (role, scope, "absent" if owner is _ABSENT else owner)
        assert no_load.loads == 0, cell
        assert with_loaded[1] is session, cell
        assert with_loaded[0] == via_load[0], cell
        assert with_loaded[0] is _reference(role, scope, owner), cell


@pytest.mark.parametrize("sid", ["../x", ".hidden", "app:veyllo_app"])
def test_a_refused_id_is_refused_with_a_loaded_session(tmp_path, sid):
    """MUTATION: run the id checks only when the session is loaded here - red."""
    store = _NoLoadStore(tmp_path)
    assert session_access_allowed(store, sid, user_scope_id=ADMIN, is_admin=True,
                                  loaded=_session(ADMIN, sid)) == (False, None)
    assert store.loads == 0


@pytest.mark.parametrize("scope,is_admin", [(ALICE, False), (ADMIN, True)])
def test_a_session_of_another_id_is_refused(tmp_path, scope, is_admin):
    """Alice's own session handed in for another id answers nothing about that id.
    MUTATION: drop the id comparison - red."""
    store = _NoLoadStore(_on_disk(tmp_path))
    assert session_access_allowed(store, SID, user_scope_id=scope, is_admin=is_admin,
                                  loaded=_session(scope, OTHER)) == (False, None)


# An unsaved session for a missing id (what `load_or_new` returns) claims nothing.

CAROL = "ef56ab12-0000-4000-8000-000000000003"     # synthetic account

_MISSING_IDS = ["telegram_4242", "whatsapp_bob_1", "system", default_session_id(CAROL),
                "red123", "RED123456", "green123456", default_session_id(ALICE)]


def _may_start(sid, scope) -> bool:
    """Reference for the ids a non-admin may start: a minted <colour><6 digits> or the
    caller's own default chat."""
    minted = re.fullmatch(r"(?:%s)[0-9]{6}" % "|".join(map(re.escape, SESSION_COLOURS)), sid)
    return bool(minted) or sid == default_session_id(scope)


def _missing_reference(role, scope, sid, allow_missing, owner) -> bool:
    if is_admin_identity(role, scope):
        return True
    return bool(allow_missing) and _may_start(sid, scope) and _reference(role, scope, owner)


def _missing_paths(mgr, role, scope, sid, allow_missing):
    is_admin = is_admin_identity(role, scope)
    fresh = mgr.load_or_new(sid, user_scope_id=scope, restore_state=False, repoint=False)
    owner = (fresh.metadata or {}).get("user_scope_id", _ABSENT)
    with_loaded = session_access_allowed(mgr, sid, user_scope_id=scope, is_admin=is_admin,
                                         allow_missing=allow_missing, loaded=fresh)
    via_load = session_access_allowed(mgr, sid, user_scope_id=scope, is_admin=is_admin,
                                      allow_missing=allow_missing)
    return fresh, owner, with_loaded, via_load


def test_an_unsaved_session_for_a_missing_id_claims_nothing(tmp_path):
    """MUTATIONS: judge a handed-in session as stored without looking for its file - red
    (Alice's unsaved `telegram_4242`, `system`, Carol's default chat pass); drop the owner
    match for a missing id - red (a caller without a scope passes on a minted id)."""
    mgr = SessionManager(storage_dir=str(tmp_path / "sessions"))
    for role, scope, sid, allow_missing in itertools.product(
            _ROLES, _SCOPES, _MISSING_IDS, [False, True]):
        fresh, owner, with_loaded, via_load = _missing_paths(mgr, role, scope, sid,
                                                             allow_missing)
        cell = (role, scope, sid, allow_missing)
        assert with_loaded[1] is fresh, cell
        assert with_loaded[0] is (via_load[0] and _reference(role, scope, owner)), cell
        assert with_loaded[0] is _missing_reference(role, scope, sid, allow_missing, owner), cell
    assert not any(mgr.storage_dir.iterdir()), "judging an unsaved session wrote a file"

    def ask(scope, sid, role="user"):
        fresh = mgr.load_or_new(sid, user_scope_id=scope, restore_state=False, repoint=False)
        return session_access_allowed(mgr, sid, user_scope_id=scope,
                                      is_admin=is_admin_identity(role, scope),
                                      allow_missing=True, loaded=fresh)[0]
    for foreign in ("telegram_4242", "whatsapp_bob_1", "system", default_session_id(CAROL)):
        assert ask(ALICE, foreign) is False, foreign
    assert ask(ALICE, "green123456") is True
    assert ask(ALICE, default_session_id(ALICE)) is True
    assert ask(None, "green123456") is False
    assert ask(None, "telegram_4242", role="admin") is True


class _UncheckablePath:
    """A file name whose look fails (a symlink into a directory the process may not enter)."""

    def exists(self):
        raise PermissionError(errno.EACCES, "permission denied")


def _stored(mgr, sid, owner):
    s = mgr.new(name="Stored", user_scope_id=owner)
    s.id = sid
    s.add_message("user", "keep me")
    mgr.save(s, sync_state=False)
    return mgr.load(sid, restore_state=False, repoint=False)


def test_a_stored_chat_is_found_when_its_legacy_name_cannot_be_looked_at(tmp_path,
                                                                        monkeypatch):
    """The plain file is there and the look at the legacy gz name fails: one file is enough,
    so the account's own chat under an id it may not start is still its own.
    MUTATION: ask `existing_session_files` for every file (no `first=True`) - red."""
    import vaf.core.session as session_mod
    mgr = SessionManager(storage_dir=str(tmp_path / "sessions"))
    chat = _stored(mgr, "telegram_4242", ALICE)
    plain = session_mod.existing_session_files(mgr.storage_dir, "telegram_4242")
    assert len(plain) == 1
    monkeypatch.setattr(session_mod, "session_file_paths",
                        lambda storage_dir, sid: [plain[0], _UncheckablePath()])
    assert session_access_allowed(mgr, "telegram_4242", user_scope_id=ALICE, is_admin=False,
                                  loaded=chat) == (True, chat)
    # A missing id still has both names looked at: the failed look counts as missing.
    monkeypatch.setattr(session_mod, "session_file_paths",
                        lambda storage_dir, sid: [tmp_path / "absent.json", _UncheckablePath()])
    assert session_access_allowed(mgr, "telegram_4242", user_scope_id=ALICE, is_admin=False,
                                  loaded=chat)[0] is False


def test_a_chat_file_whose_recorded_id_is_another_is_refused(tmp_path):
    """A chat file copied by hand under a new name opens for nobody as the chat it was copied from:
    saving that would write the source chat's file. Neither does the source chat handed in under the copy's id. MUTATION: compare the
    ids only for a session with no file; drop the comparison in `load` - red."""
    mgr = SessionManager(storage_dir=str(tmp_path / "sessions"))
    _stored(mgr, SID, ALICE)
    source = session_file_paths(mgr.storage_dir, SID)[0]
    session_file_paths(mgr.storage_dir, OTHER)[0].write_bytes(source.read_bytes())
    with pytest.raises(ValueError, match="holds the chat"):
        mgr.load(OTHER, restore_state=False, repoint=False)
    copied = mgr.load(SID, restore_state=False, repoint=False)
    for scope, is_admin in ((ALICE, False), (ADMIN, True)):
        # An admin passes without a session, as for any file that cannot be read.
        assert session_access_allowed(mgr, OTHER, user_scope_id=scope,
                                      is_admin=is_admin) == (is_admin, None)
        assert session_access_allowed(mgr, OTHER, user_scope_id=scope, is_admin=is_admin,
                                      loaded=copied) == (False, None)


class _BlindStore:
    """A store that cannot say whether a file is there."""
    storage_dir = None

    def load(self, sid):
        raise AssertionError("load called although the session was handed in")


def test_a_session_whose_file_cannot_be_looked_for_counts_as_missing():
    """MUTATION: count it as stored when the look fails - red (passes without
    allow_missing)."""
    chat = _session(ALICE, "telegram_4242")
    assert session_access_allowed(_BlindStore(), "telegram_4242", user_scope_id=ALICE,
                                  is_admin=False, loaded=chat)[0] is False
    assert session_access_allowed(_BlindStore(), "telegram_4242", user_scope_id=ALICE,
                                  is_admin=False, allow_missing=True, loaded=chat)[0] is False
    minted = _session(ALICE, "green123456")
    assert session_access_allowed(_BlindStore(), "green123456", user_scope_id=ALICE,
                                  is_admin=False, allow_missing=True, loaded=minted)[0] is True
    assert session_access_allowed(_BlindStore(), "telegram_4242", user_scope_id=ADMIN,
                                  is_admin=True, loaded=chat)[0] is True


# The WebSocket gate, with the connection identity forced.

class _Connection:
    def __init__(self, scope, role):
        self._scope, self._role = scope, role

    def get_connection_user(self, _ws):
        return self._scope

    def get_connection_user_role(self, _ws):
        return self._role


@pytest.mark.parametrize("scope,role,owner,expected", [
    (None, "user", "None", False),
    ("", "user", "", False),
    (ALICE, "user", ALICE, True),
    (BOB, "user", ALICE, False),
    (None, "admin", "None", True),
    (ADMIN, None, None, True),
], ids=["no-scope", "empty-scope", "owner", "foreign", "admin-by-role", "local-admin"])
def test_the_ws_gate_asks_the_core_rule_for_a_loaded_chat(tmp_path, monkeypatch, scope, role,
                                                          owner, expected):
    """MUTATION: restore the gate's hand comparison for `loaded=` - red (no-scope,
    empty-scope)."""
    import vaf.harness.web_server as server
    monkeypatch.setattr(server, "manager", _Connection(scope, role))
    store = _NoLoadStore(_on_disk(tmp_path))
    monkeypatch.setattr(server, "session_mgr", store)
    chat = _session(owner)
    allowed, got = server._ws_session_owner_ok(object(), SID, loaded=chat)
    assert allowed is expected
    assert got is chat
    assert store.loads == 0


# The workspace resolver of the HTTP workspace routes.

@pytest.fixture
def workspace(tmp_path, monkeypatch):
    import vaf.core.session as session_mod
    import vaf.harness.web_server as server
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: sessions_dir)
    # The workspace lookup creates the module-global manager on this scratch store;
    # scoped here, it does not outlive the test.
    monkeypatch.setattr(session_mod, "_manager", None)
    store = session_mod.SessionManager(storage_dir=str(sessions_dir))
    monkeypatch.setattr(server, "session_mgr", store)
    return server, store


def _as(monkeypatch, scope, role):
    import vaf.api.config_routes as config_routes
    monkeypatch.setattr(config_routes, "get_current_user_or_local_admin",
                        lambda request: {"user_scope_id": scope, "role": role})


def _chat(store, sid, owner):
    s = store.new(name="Workspace", user_scope_id=owner)
    s.id = sid
    store.save(s, sync_state=False)
    assert (store.load(sid, restore_state=False, repoint=False).metadata or {}).get(
        "user_scope_id") == owner
    return s


def test_the_workspace_resolver_asks_the_core_rule(workspace, monkeypatch):
    """MUTATION: restore the resolver's hand comparison - red (no 403 for the caller
    without a scope)."""
    server, store = workspace
    _chat(store, SID, "None")
    _as(monkeypatch, None, "user")
    with pytest.raises(HTTPException) as err:
        server._resolve_session_workspace(SID, request=None, create=True)
    assert err.value.status_code == 403

    _as(monkeypatch, None, "admin")
    assert server._resolve_session_workspace(SID, request=None, create=True)

    _chat(store, OTHER, ALICE)
    _as(monkeypatch, ALICE, "user")
    assert server._resolve_session_workspace(OTHER, request=None, create=True)
    _as(monkeypatch, BOB, "user")
    with pytest.raises(HTTPException) as err:
        server._resolve_session_workspace(OTHER, request=None, create=True)
    assert err.value.status_code == 403


class _JsonRequest:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def test_the_image_description_asks_the_core_rule(workspace, monkeypatch):
    """MUTATION: restore the route's hand comparison - red (the caller without a scope is
    answered for a chat recorded under "None")."""
    import asyncio
    from vaf.core.platform import Platform
    server, store = workspace
    image = Platform.documents_dir() / "VAF_Projects" / "ab12cd34" / "chat" / "a.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"png")
    monkeypatch.setattr(server, "_allowed_file_path", lambda path, request: image)
    _chat(store, SID, "None")
    with_desc = store.load(SID, restore_state=False, repoint=False)
    with_desc.runtime_state = {"image_descriptions": {str(image.resolve()): "a red square"}}
    store.save(with_desc, sync_state=False)
    body = {"sessionId": SID, "path": str(image)}

    _as(monkeypatch, None, "user")
    with pytest.raises(HTTPException) as err:
        asyncio.run(server.describe_image(_JsonRequest(body)))
    assert err.value.status_code == 403

    _as(monkeypatch, None, "admin")
    answer = asyncio.run(server.describe_image(_JsonRequest(body)))
    assert "a red square" in str(answer)


# The idiom that drifted three times.

_HAND_COPY = re.compile(r"\b\w*scope\w*\s+is not None\s+and\s+str\(\w+\)\s*==\s*str\(\w+\)")


def _hand_copies(base: Path):
    """Every hit of the idiom under `base/vaf`, as `path:line`, the session module aside."""
    hits = []
    for path in sorted((base / "vaf").rglob("*.py")):
        rel = path.relative_to(base).as_posix()
        if rel == "vaf/core/session.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in _HAND_COPY.finditer(text):
            hits.append(f"{rel}:{text.count(chr(10), 0, match.start()) + 1}")
    return hits


def test_no_hand_copy_of_the_ownership_decision():
    """A session's ownership decision is `session_access_allowed`, handed the session when the
    caller loaded it. Named limit: a copy spelled differently passes this scan; the
    behavioural tests above are the proof, this catches the idiom that already drifted
    three times. MUTATION: re-add any one of the three copies - red."""
    assert _hand_copies(REPO) == []


@pytest.mark.parametrize("line,hit", [
    ("ok = session_scope is not None and str(session_scope) == str(user_scope_id)", True),
    ("_owner = _sscope is not None and str(_sscope) == str(_uscope)", True),
    ("ok = (sess_scope is not None\n      and str(sess_scope) == str(caller))", True),
    ("editable = owner is not None and str(owner) == str(user_scope_id)", False),
], ids=["workspace-copy", "describe-copy", "wrapped", "skill-owner"])
def test_the_scan_reads_a_planted_copy(tmp_path, line, hit):
    """The scan finds a copy planted in a tree of the same shape, and the session module
    itself is exempt. MUTATION: scan only `vaf/core` - red (the planted copy is missed)."""
    for rel in ("vaf/harness/planted.py", "vaf/core/session.py"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x = 1\n" + line + "\n", encoding="utf-8")
    assert _hand_copies(tmp_path) == (["vaf/harness/planted.py:2"] if hit else [])


# Seeded differential: the loaded path against the load path and the stated policy.

_POOL = [None, "", " ", "None", "none", ALICE, BOB, " " + ALICE, ALICE + " ", ADMIN]
_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789 -"


def _draw(rng):
    if rng.random() < 0.7:
        return rng.choice(_POOL)
    return "".join(rng.choice(_ALPHABET) for _ in range(rng.randint(0, 8)))


def _draw_missing_id(rng, scope):
    roll = rng.random()
    if roll < 0.3:
        return rng.choice(_MISSING_IDS)
    if roll < 0.55:
        return rng.choice(SESSION_COLOURS) + f"{rng.randint(0, 999_999):06d}"
    if roll < 0.7:
        return default_session_id(rng.choice([scope, ALICE, BOB, None]))
    return "".join(rng.choice("abcdefghijklmnopqrstuvwxyz0123456789_-")
                   for _ in range(rng.randint(1, 14)))


def test_fuzz_loaded_rule_matches_the_load_path(tmp_path):
    """Two lanes per draw: a stored session handed in, and an unsaved `load_or_new` session
    for a missing id. MUTATIONS: drop the non-empty clause - red (reference); skip the admin
    pass for a loaded session - red (both oracles); judge a handed-in session as stored
    without looking for its file - red (missing lane)."""
    from vaf.core.session import InvalidSessionId
    rng = random.Random(721)
    draws = int(os.environ.get("F721_FUZZ_DRAWS", "400"))
    mgr = SessionManager(storage_dir=str(tmp_path / "sessions"))
    mismatches, missing_lane = [], 0
    for _ in range(draws):
        scope = _draw(rng)
        role = rng.choice(["user", "admin", None, "", "Admin", _draw(rng)])
        owner = _ABSENT if rng.random() < 0.1 else _draw(rng)
        session, no_load, with_loaded, via_load = _both_paths(tmp_path, role, scope, owner)
        if (no_load.loads or with_loaded[1] is not session
                or with_loaded[0] != via_load[0]
                or with_loaded[0] is not _reference(role, scope, owner)):
            mismatches.append(("stored", role, scope, owner))
        sid = _draw_missing_id(rng, scope)
        allow_missing = rng.random() < 0.7
        try:
            fresh, fowner, m_loaded, m_load = _missing_paths(mgr, role, scope, sid,
                                                             allow_missing)
        except InvalidSessionId:
            continue
        missing_lane += 1
        if (m_loaded[1] is not fresh
                or m_loaded[0] is not (m_load[0] and _reference(role, scope, fowner))
                or m_loaded[0] is not _missing_reference(role, scope, sid, allow_missing,
                                                         fowner)):
            mismatches.append(("missing", role, scope, sid, allow_missing))
    assert mismatches == [], mismatches[:10]
    assert missing_lane > draws // 2
    assert not any(mgr.storage_dir.iterdir())
