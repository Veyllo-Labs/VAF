# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""DELETE /api/memory/chat/{chat_key} empties one chat's memory namespace (vaf/memory/routes.py).

Hard, scoped, fail-closed: the route refuses a missing scope instead of passing None down
(the pipeline would read that as the legacy NULL-scope rows), rejects a malformed key, and
invalidates the graph cache so the node is gone on the next fetch. Declared before the
/{memory_id} catch-all, or the catch-all would swallow it as an invalid UUID.
"""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from vaf.memory import routes

_ROUTES = Path(__file__).resolve().parent.parent / "vaf" / "memory" / "routes.py"


class _FakeGetDb:
    def __init__(self, user_scope_id=None):
        _FakeGetDb.scopes.append(user_scope_id)

    scopes = []

    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakePipeline:
    cleared = []

    def __init__(self, db):
        pass

    async def clear_chat_namespace(self, chat_key, user_scope_id):
        _FakePipeline.cleared.append((chat_key, user_scope_id))
        return 3


def _arm(monkeypatch):
    _FakeGetDb.scopes = []
    _FakePipeline.cleared = []
    invalidated = []

    async def _invalidate():
        invalidated.append(True)
    monkeypatch.setattr(routes, "get_db", _FakeGetDb)
    monkeypatch.setattr(routes, "RagPipeline", _FakePipeline)
    monkeypatch.setattr(routes, "get_cache", lambda: SimpleNamespace(invalidate_graph=_invalidate))
    return invalidated


def test_the_route_is_declared_before_the_memory_id_catch_all():
    src = _ROUTES.read_text(encoding="utf-8")
    assert src.index('.delete("/chat/{chat_key}")') < src.index('.delete("/{memory_id}")')


def test_deleting_a_chat_empties_exactly_that_namespace_and_invalidates_the_graph(monkeypatch):
    invalidated = _arm(monkeypatch)
    scope = uuid4()
    out = asyncio.run(routes.delete_chat_namespace("whatsapp_alice_49", user_scope_id=scope))
    assert out == {"status": "deleted", "chat_key": "whatsapp_alice_49", "count": 3, "hard": True}
    assert _FakePipeline.cleared == [("whatsapp_alice_49", scope)]
    assert _FakeGetDb.scopes == [scope] and invalidated == [True]


def test_a_missing_scope_or_a_malformed_key_is_refused(monkeypatch):
    _arm(monkeypatch)
    with pytest.raises(HTTPException) as no_scope:
        asyncio.run(routes.delete_chat_namespace("whatsapp_alice_49", user_scope_id=None))
    assert no_scope.value.status_code == 403
    with pytest.raises(HTTPException) as bad_key:
        asyncio.run(routes.delete_chat_namespace("alice 49/../x", user_scope_id=uuid4()))
    assert bad_key.value.status_code == 400
    with pytest.raises(HTTPException):
        asyncio.run(routes.delete_chat_namespace("whatsapp_alice\n_49", user_scope_id=uuid4()))
    assert _FakePipeline.cleared == []
    # A username may carry a space or an accent; the session id, and so the key, carries it too.
    scope = uuid4()
    asyncio.run(routes.delete_chat_namespace("whatsapp_Max Müller_491701234567", user_scope_id=scope))
    assert _FakePipeline.cleared == [("whatsapp_Max Müller_491701234567", scope)]


def test_no_route_can_drop_or_recreate_the_schema():
    """POST /api/memory/init?drop_existing=true had no admin check, and dropping the tables took
    the accounts with them: with no admin row left, /api/auth/bootstrap reopened for the next
    caller. Nothing in VAF called it; the schema is created at startup. MUTATION: put the route
    back - red."""
    import ast
    from pathlib import Path

    from vaf.memory.routes import memory_router
    assert not [r.path for r in memory_router.routes if r.path.rstrip("/").endswith("/init")]
    root = Path(__file__).resolve().parents[1] / "vaf"
    callers = []
    for f in list(root.rglob("*routes*.py")) + [root / "harness" / "web_server.py"]:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in (
                    "init_db", "init_db_sync"):
                callers.append(f"{f.relative_to(root).as_posix()}:{node.lineno}")
    assert callers == [], callers

