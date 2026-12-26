# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The main-thread database engine follows the running event loop.

An asyncpg connection belongs to the loop that opened it. The main thread caches one pooled
engine, and a command that calls `asyncio.run` twice (`vaf users reset-password` does) gets
a new loop the second time. Measured against a real PostgreSQL with five consecutive
`asyncio.run(select 1)` on the main thread: run 1 ok, run 2 "attached to a different loop",
runs 3-5 "another operation is in progress" - the pool stayed broken for the life of the
process. Now the engine remembers its loop, and another loop gets a new engine while the old
pool is let go without being awaited (its loop is closed or not running).

The engine is a fake that binds to its loop the way asyncpg does (tests/loop_bound_engine.py);
`get_db`, `get_owner_db`, `get_engine`, `get_owner_engine`, `get_session_factory` and
`close_db` are the real ones.
"""
import asyncio
import threading

import pytest
from sqlalchemy import text

import loop_bound_engine
import vaf.memory.database as db


@pytest.fixture
def engines(monkeypatch):
    return loop_bound_engine.install(monkeypatch)


async def _select_one():
    async with db.get_db() as session:
        return (await session.execute(text("SELECT 1"))).scalar()


def test_get_db_works_in_a_second_asyncio_run(engines):
    """The reported failure, in its smallest form. MUTATION: drop the loop check in
    get_engine (the code before the fix) - run 2 raises "attached to a different loop"."""
    assert asyncio.run(_select_one()) == 1
    assert asyncio.run(_select_one()) == 1
    assert asyncio.run(_select_one()) == 1


def test_one_loop_builds_one_engine(engines):
    """Within one loop the pool is still reused: one engine, the same object every call.
    MUTATION: build a new engine on every call - red."""
    async def _three():
        return [await db.get_engine() for _ in range(3)]

    first, second, third = asyncio.run(_three())
    assert first is second is third
    assert len(engines.app) == 1
    assert engines.app[0].sync_disposals == []


def test_a_new_loop_releases_the_old_pool_without_awaiting_it(engines):
    """The old pool's loop is closed, so its connections cannot be closed from the new one;
    `dispose(close=False)` lets go of the pool and nothing else. MUTATION: drop the release -
    red; await `old.dispose()` instead - red (the fake raises on the foreign loop, as asyncpg
    does)."""
    one = asyncio.run(_engine_after_use())
    two = asyncio.run(_engine_after_use())
    assert one is not two
    assert one.sync_disposals == [False]
    assert one.awaited_disposals == 0
    assert two.sync_disposals == []
    assert db._main_engine is two


async def _engine_after_use():
    engine = await db.get_engine()
    await engine.execute()
    return engine


def test_the_session_factory_follows_the_engine(engines):
    """A factory left on the old engine hands out sessions of the old pool. MUTATION: keep
    `_main_session_factory` on a rebind - red."""
    async def _factory():
        factory = await db.get_session_factory()
        await factory().execute(text("SELECT 1"))
        return factory

    first = asyncio.run(_factory())
    second = asyncio.run(_factory())
    assert first.engine is engines.app[0]
    assert second.engine is engines.app[1] is db._main_engine


def test_the_owner_engine_follows_the_loop(engines):
    """`get_owner_db` (DDL, migrations, global stats) has its own cached main-thread engine and
    the same trap. MUTATION: apply the rebind to `_main_engine` only - run 2 red."""
    async def _owner_select():
        async with db.get_owner_db() as session:
            return (await session.execute(text("SELECT 1"))).scalar()

    assert asyncio.run(_owner_select()) == 1
    assert asyncio.run(_owner_select()) == 1
    assert len(engines.owner) == 2
    assert engines.owner[0].sync_disposals == [False]
    assert engines.owner[0].awaited_disposals == 0


def test_a_worker_thread_still_gets_a_throwaway_engine(engines):
    """Off the main thread nothing changes: a NullPool engine per call, the cache untouched.
    MUTATION: send worker threads through the cached engine - red."""
    got = []

    def _worker():
        got.append(asyncio.run(db.get_engine()))
        got.append(asyncio.run(db.get_engine()))

    t = threading.Thread(target=_worker)
    t.start()
    t.join(10)
    assert len(got) == 2 and got[0] is not got[1]
    assert all(e.kwargs.get("poolclass") is db.NullPool for e in got)
    assert db._main_engine is None and db._main_engine_loop is None


def test_close_db_forgets_the_loop(engines):
    """MUTATION: leave `_main_engine_loop` set in close_db - red."""
    async def _open_and_close():
        await (await db.get_engine()).execute()
        await db.close_db()

    asyncio.run(_open_and_close())
    assert db._main_engine is None
    assert db._main_engine_loop is None
    assert engines.app[0].awaited_disposals == 1


def test_switching_back_and_forth(engines):
    """Two loops that both stay open, driven in the order A, A, B, A: the engine follows the
    loop that RUNS, not the one that closed. MUTATION: rebind only when the old loop
    `is_closed()` - B gets A's engine and fails."""
    loop_a, loop_b = asyncio.new_event_loop(), asyncio.new_event_loop()
    try:
        for loop in (loop_a, loop_a, loop_b, loop_a):
            assert loop.run_until_complete(_select_one()) == 1
    finally:
        loop_a.close()
        loop_b.close()
    assert len(engines.app) == 3
    released = [e for e in engines.app if e.sync_disposals]
    assert len(released) == 2
    assert all(e.sync_disposals == [False] and e.awaited_disposals == 0 for e in released)


def test_every_engine_hides_its_parameters(engines):
    """SQLAlchemy writes a statement's parameters into its error text and its echo log: a
    failed terminal reset printed the new password's Argon2 hash and the seal. Every engine
    this module builds (main, owner, and both throwaway kinds on a worker thread) hides them.
    MUTATION: `_HIDE_PARAMETERS = False`, or drop the keyword from any one engine - red."""
    async def _main():
        await db.get_engine()
        await db.get_owner_engine()

    asyncio.run(_main())

    def _worker():
        asyncio.run(db.get_engine())
        asyncio.run(db.get_owner_engine())

    t = threading.Thread(target=_worker)
    t.start()
    t.join(10)
    kinds = sorted((e.url, e.kwargs.get("poolclass") is db.NullPool) for e in engines.built)
    assert kinds == sorted([(loop_bound_engine.APP_URL, False), (loop_bound_engine.OWNER_URL, False),
                            (loop_bound_engine.APP_URL, True), (loop_bound_engine.OWNER_URL, True)])
    assert all(e.kwargs.get("hide_parameters") is True for e in engines.built), \
        [(e.url, e.kwargs) for e in engines.built]
