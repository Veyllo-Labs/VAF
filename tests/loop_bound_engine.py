# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A database engine that is bound to its event loop, the way an asyncpg pool is.

Not a test module: tests import it (`import loop_bound_engine`), like fake_clock.

A real asyncpg connection belongs to the loop that opened it; used from another loop it
fails with asyncio's own "Task ... got Future ... attached to a different loop". This fake
reproduces exactly that error without a database: the engine binds to the first loop that
uses it, and every later use creates a future ON THAT loop and awaits it from the current
one. On the same loop the future is already done (no yield, no cost); on another loop the
running task meets a pending future of a foreign loop and asyncio raises.

`install(monkeypatch)` puts the fake `create_async_engine` and `async_sessionmaker` into
`vaf.memory.database`, makes the schema migrations a no-op, and resets every module global
the engine cache keeps (through monkeypatch, so nothing leaks into the next test). The
returned `Engines` records every engine built, its URL and keyword arguments, every
`sync_engine.dispose(close=...)` and every awaited `dispose()`.
"""
import asyncio

APP_URL = "postgresql+asyncpg://app@fake/vaf"
OWNER_URL = "postgresql+asyncpg://owner@fake/vaf"


class _SyncEngine:
    def __init__(self, engine):
        self._engine = engine

    def dispose(self, close=True):
        self._engine.sync_disposals.append(close)


class _Result:
    @staticmethod
    def scalar():
        return 1


class LoopBoundEngine:
    """Binds to the first loop that uses it; any later use from another loop raises."""

    def __init__(self, registry, url, **kwargs):
        self.url, self.kwargs = url, kwargs
        self.loop = None
        self.uses = 0
        self.sync_disposals = []
        self.awaited_disposals = 0
        self.sync_engine = _SyncEngine(self)
        registry.built.append(self)

    async def use(self):
        current = asyncio.get_running_loop()
        if self.loop is None:
            self.loop = current
        fut = self.loop.create_future()
        if self.loop is current:
            fut.set_result(None)
        # A pending future of another loop: the task raises "attached to a different loop".
        await fut
        self.uses += 1

    async def dispose(self):
        await self.use()
        self.awaited_disposals += 1

    async def execute(self, *_a, **_k):
        await self.use()
        return _Result()

    def _conn(self):
        engine = self

        class _Conn:
            async def __aenter__(self):
                await engine.use()
                return self

            async def __aexit__(self, *_exc):
                return False

            async def execute(self, *_a, **_k):
                return await engine.execute()

            async def run_sync(self, fn, *_a, **_k):
                await engine.use()

        return _Conn()

    def connect(self):
        return self._conn()

    def begin(self):
        return self._conn()


class LoopBoundSession:
    """`execute` and `commit` go through the engine; `rollback` and `close` do not, so the
    error a test provokes is the one it sees."""

    def __init__(self, engine):
        self.engine = engine
        self.committed = False

    async def execute(self, *_a, **_k):
        return await self.engine.execute()

    async def scalar(self, *_a, **_k):
        await self.engine.use()
        return 1

    async def commit(self):
        await self.engine.use()
        self.committed = True

    async def rollback(self):
        pass

    async def close(self):
        pass


class LoopBoundSessionmaker:
    def __init__(self, engine, **kwargs):
        self.engine, self.kwargs = engine, kwargs

    def __call__(self):
        return LoopBoundSession(self.engine)


class Engines:
    """Every engine the code under test built, split by the URL it was built for."""

    def __init__(self):
        self.built = []

    @property
    def app(self):
        return [e for e in self.built if e.url == APP_URL]

    @property
    def owner(self):
        return [e for e in self.built if e.url == OWNER_URL]


def install(monkeypatch):
    """Fake engines in vaf.memory.database, with every cache global reset for this test."""
    import vaf.memory.database as db

    engines = Engines()

    async def _migrations(_engine):
        return True

    monkeypatch.setattr(db, "create_async_engine",
                        lambda url, **kw: LoopBoundEngine(engines, url, **kw))
    monkeypatch.setattr(db, "async_sessionmaker", LoopBoundSessionmaker)
    monkeypatch.setattr(db, "get_database_url", lambda: APP_URL)
    monkeypatch.setattr(db, "get_owner_database_url", lambda: OWNER_URL)
    monkeypatch.setattr(db, "_run_schema_migrations", _migrations)
    for name in ("_main_engine", "_main_session_factory", "_main_thread_id", "_owner_engine",
                 "_main_engine_loop", "_owner_engine_loop"):
        # raising=False: the loop markers do not exist on the code before the fix, and the
        # regression test that reproduces the old failure must still be able to run there.
        monkeypatch.setattr(db, name, None, raising=False)
    monkeypatch.setattr(db, "_migrations_attempted", False)
    return engines
