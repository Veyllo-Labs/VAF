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
"""
from __future__ import annotations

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
from vaf.core.session import session_access_allowed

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


def _session(owner):
    metadata = {} if owner is _ABSENT else {"user_scope_id": owner}
    return types.SimpleNamespace(metadata=metadata)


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
                                  loaded=_session(ADMIN)) == (False, None)
    assert store.loads == 0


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
    store = _NoLoadStore(tmp_path)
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


def test_fuzz_loaded_rule_matches_the_load_path(tmp_path):
    """MUTATIONS: drop the non-empty clause - red (reference); skip the admin pass for a
    loaded session - red (both oracles)."""
    rng = random.Random(721)
    draws = int(os.environ.get("F721_FUZZ_DRAWS", "400"))
    mismatches = []
    for _ in range(draws):
        scope = _draw(rng)
        role = rng.choice(["user", "admin", None, "", "Admin", _draw(rng)])
        owner = _ABSENT if rng.random() < 0.1 else _draw(rng)
        session, no_load, with_loaded, via_load = _both_paths(tmp_path, role, scope, owner)
        if (no_load.loads or with_loaded[1] is not session
                or with_loaded[0] != via_load[0]
                or with_loaded[0] is not _reference(role, scope, owner)):
            mismatches.append((role, scope, owner))
    assert mismatches == [], mismatches[:10]
