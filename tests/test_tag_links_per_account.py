# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Tag links are each account's own: what one person links changes nobody else's memories.

One file keeps them all (`tag_links.json`): `links`, the only list there used to be, is the
machine owner's, `links_by_scope` everybody else's."""
import asyncio
import json
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI, Request
from starlette.testclient import TestClient

from vaf.core.config import Config
from vaf.memory import tag_links

OWNER = UUID("ab12cd34-0000-4000-8000-0000000000aa")
ALICE = UUID("ab12cd34-0000-4000-8000-000000000001")
BOB = UUID("ab12cd34-0000-4000-8000-000000000002")


@pytest.fixture
def file(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(tag_links, "get_local_admin_scope_id", lambda: str(OWNER))
    path = tmp_path / "tag_links.json"
    path.write_text(json.dumps({"links": [["home", "garden"]]}), encoding="utf-8")
    return path


def test_the_links_from_before_are_the_machine_owners(file):
    """MUTATION: everybody reads `links` - red."""
    assert tag_links.list_links(OWNER) == [("garden", "home")]
    assert tag_links.list_links(ALICE) == [] and tag_links.list_links(None) == []
    assert tag_links.expand_tags_with_links(["home"], OWNER) == ["garden", "home"]
    assert tag_links.expand_tags_with_links(["home"], ALICE) == ["home"]


def test_a_change_touches_the_asking_account_only(file):
    """MUTATION: write every account's change into `links` - red."""
    assert tag_links.add_link("Work", "office", ALICE) and not tag_links.add_link("office", "work", ALICE)
    assert tag_links.add_link("work", "travel", BOB)
    assert tag_links.get_linked_tags("work", ALICE) == {"office"}
    assert tag_links.get_linked_tags("work", BOB) == {"travel"}
    assert tag_links.get_linked_tags("work", OWNER) == set()
    assert not tag_links.remove_link("home", "garden", ALICE)
    assert tag_links.remove_link("garden", "home", OWNER) and tag_links.list_links(OWNER) == []
    assert tag_links.remove_link("office", "work", ALICE)
    assert json.loads(file.read_text(encoding="utf-8")) == {
        "links": [], "links_by_scope": {str(BOB): [["travel", "work"]]}}


def test_a_change_needs_an_account(file):
    """MUTATION: no account reads as the machine owner - red."""
    before = file.read_bytes()
    for change in (tag_links.add_link, tag_links.remove_link):
        with pytest.raises(ValueError):
            change("home", "garden", None)
    assert file.read_bytes() == before


@pytest.mark.parametrize("content", [b"{half", b"[]", b'{"links": [], "links_by_scope": []}'])
def test_a_file_that_cannot_be_read_is_not_written_over(file, content):
    """It holds every account's links. MUTATION: start from an empty one - red."""
    file.write_bytes(content)
    assert tag_links.list_links(ALICE) == []
    with pytest.raises(ValueError):
        tag_links.add_link("a", "b", ALICE)
    assert file.read_bytes() == content


def test_parallel_changes_of_several_accounts_all_stay(file, monkeypatch):
    """MUTATION: no lock around read and write - red."""
    real, started = tag_links._read, threading.Barrier(2, timeout=0.3)

    def slow_read():
        data = real()
        try:
            started.wait()      # both have read before either writes, unless the lock forbids it
        except threading.BrokenBarrierError:
            pass
        return data

    monkeypatch.setattr(tag_links, "_read", slow_read)
    both = [threading.Thread(target=tag_links.add_link, args=("a", "b", who)) for who in (ALICE, BOB)]
    for t in both:
        t.start()
    for t in both:
        t.join(10)
    monkeypatch.setattr(tag_links, "_read", real)
    assert tag_links.list_links(ALICE) == tag_links.list_links(BOB) == [("a", "b")]


def _client(monkeypatch, scope) -> TestClient:
    from vaf.memory import routes

    async def no_memories(*_a, **_k):
        return 0

    async def nothing():
        return None
    monkeypatch.setattr(routes, "sync_memories_for_tag_link", no_memories)
    monkeypatch.setattr(routes, "get_cache", lambda: SimpleNamespace(invalidate_graph=nothing))
    app = FastAPI()

    @app.middleware("http")
    async def signed_in(request: Request, call_next):
        if scope:
            request.state.user = {"user_scope_id": str(scope), "role": "user", "username": "x"}
        return await call_next(request)
    app.include_router(routes.memory_router, prefix="/api/memory")
    return TestClient(app)


def test_the_routes_act_for_the_account_that_asks(file, monkeypatch):
    """MUTATION: the owner's scope in any of the three - red."""
    alice, bob, owner = (_client(monkeypatch, who) for who in (ALICE, BOB, OWNER))
    url = "/api/memory/tag-links"
    assert alice.post(url, json={"tag_a": "work", "tag_b": "office"}).status_code == 200
    assert alice.get(url).json()["links"] == [{"tag_a": "office", "tag_b": "work"}]
    assert bob.get(url).json()["links"] == []
    assert owner.get(url).json()["links"] == [{"tag_a": "garden", "tag_b": "home"}]
    assert bob.delete(url, params={"tag_a": "work", "tag_b": "office"}).status_code == 404
    assert alice.delete(url, params={"tag_a": "work", "tag_b": "office"}).status_code == 200
    # In network mode a request nobody signed is no account.
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: key == "local_network_enabled"))
    nobody = _client(monkeypatch, None)
    assert nobody.get(url).json()["links"] == []
    assert nobody.post(url, json={"tag_a": "a", "tag_b": "b"}).status_code == 403
    assert nobody.delete(url, params={"tag_a": "home", "tag_b": "garden"}).status_code == 403


def test_every_save_of_a_memory_follows_the_links_of_its_own_account():
    """The four places that expand tags name the account they act for (`update_memory` the memory's
    own, because an admin route may update without naming one). MUTATION: drop or swap one - red."""
    import ast
    import inspect

    from vaf.memory import rag, routes
    calls = sorted((n.lineno, ast.unparse(n.args[1])) for n in ast.walk(ast.parse(inspect.getsource(rag)))
                   if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "expand_tags_with_links")
    assert [who for _, who in calls] == ["user_scope_id", "memory.user_scope_id", "user_scope_id", "user_scope_id"]
    assert "get_linked_tags(new_tag, user_scope_id)" in inspect.getsource(routes.add_tag_to_memory)


def test_linking_updates_the_accounts_own_memories_only(monkeypatch):
    """MUTATION: no account on the update - red."""
    from vaf.memory import tag_link_sync
    seen = []

    class Pipeline:
        def __init__(self, _db):
            pass

        async def list_memories(self, *, offset, tag_filter, user_scope_id, **_k):
            seen.append(("list", user_scope_id))
            return [{"id": str(BOB), "metadata": {"tags": list(tag_filter)}}] if not offset else []

        async def update_memory(self, _id, *, metadata, user_scope_id=None):
            seen.append(("update", user_scope_id))

    @asynccontextmanager
    async def db(**_k):
        yield None
    monkeypatch.setattr(tag_link_sync, "RagPipeline", Pipeline)
    monkeypatch.setattr(tag_link_sync, "get_db", db)
    assert asyncio.run(tag_link_sync.sync_memories_for_tag_link("a", "b", ALICE)) == 2
    assert {who for _, who in seen} == {ALICE} and {what for what, _ in seen} == {"list", "update"}
