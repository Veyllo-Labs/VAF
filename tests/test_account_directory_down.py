# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The account directory remembers a store it could not reach (vaf/auth/permissions.py).

The directory is asked on hot paths: every send to a Veyllo App device asks whether its
account still stands. On Windows a connect to a closed local port is refused only after
about two seconds, so a directory that asked the store again on every call made the
app-link test files take 20 to 150 minutes on the Windows CI. These tests fake the store
and the clock; they need no database and run the same on every platform."""
import asyncio
import contextlib
import errno

import pytest

from vaf.auth import permissions
from vaf.core.outage import OutageMemory

_URL = "postgresql://test-store"


class _Store:
    def __init__(self):
        self.calls = 0
        self.down = True
        self.fault = ConnectionRefusedError("store down")
        self.while_dialing = lambda: None

    @contextlib.asynccontextmanager
    async def session(self):
        self.calls += 1
        if self.down:
            self.while_dialing()
            raise self.fault
        yield _Session()


class _Session:
    async def execute(self, _query):
        return _Result()


class _Result:
    def scalars(self):
        return self

    def all(self):
        return []


@pytest.fixture
def store(monkeypatch):
    import vaf.auth.database as auth_db
    fake = _Store()
    monkeypatch.setattr(auth_db, "get_auth_db", fake.session)
    clock = {"t": 1000.0}
    monkeypatch.setattr(permissions.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(permissions, "_store_url", lambda: _URL)
    monkeypatch.setattr(permissions, "_store_down", OutageMemory(permissions._STORE_DOWN_S))
    # With the pause the code really uses.
    monkeypatch.setattr(permissions, "_standing_down", OutageMemory(permissions._standing_down.pause_s))
    monkeypatch.setattr(permissions, "_standing_cache", {})
    fake.clock = clock
    return fake


def test_an_unreachable_store_is_not_asked_again_for_a_while(store):
    assert permissions.list_accounts() == []
    assert store.calls == 1
    # MUTATION: drop the down check in _ask_store and every call asks the store again.
    for _ in range(5):
        assert permissions.list_accounts() == []
    assert store.calls == 1
    store.clock["t"] += permissions._STORE_DOWN_S + 0.1
    assert permissions.list_accounts() == []
    assert store.calls == 2


def test_a_store_that_is_back_is_asked_every_time(store):
    permissions.list_accounts()
    store.down = False
    store.clock["t"] += permissions._STORE_DOWN_S + 0.1
    assert permissions.list_accounts() == []
    assert permissions.list_accounts() == []
    assert store.calls == 3
    assert not permissions._store_down.is_down(_URL)


def test_the_outage_is_kept_per_database(store, monkeypatch):
    permissions.list_accounts()
    monkeypatch.setattr(permissions, "_store_url", lambda: "sqlite:///another-store")
    permissions.list_accounts()
    assert store.calls == 2


class _Row:
    def scalar_one_or_none(self):
        return None

    first = scalar_one_or_none


def test_the_permission_row_remembers_the_outage_too(store, monkeypatch):
    """Every tool call reads the account's permission row; an unreachable store still
    raises (the callers decide what that means), but without a new connect each time."""
    for _ in range(3):
        with pytest.raises(Exception):
            permissions._fetch_permissions_row("ab12cd34-0000-4000-8000-000000000001")
    assert store.calls == 1
    store.down = False
    monkeypatch.setattr(_Session, "execute", lambda self, q: _async(_Row()))
    store.clock["t"] += permissions._STORE_DOWN_S + 0.1
    assert permissions._fetch_permissions_row("ab12cd34-0000-4000-8000-000000000001") \
        is permissions._NO_ACCOUNT
    assert store.calls == 2 and not permissions._store_down.is_down(_URL)


def _standings(token="t"):
    from vaf.auth import sessions
    sessions.forget_cached_sessions()
    return (asyncio.run(permissions.account_standing_async("ab12cd34-0000-4000-8000-000000000001"))[0],
            asyncio.run(sessions.session_standing_async(token)))


def test_the_two_questions_about_a_token_ask_a_store_that_is_away_once(store, monkeypatch):
    """Every request of a device and every socket asks both, and on Windows each refused connect
    takes seconds. The answer stays "unknown", and no longer than a cached "active" is kept.
    MUTATION: drop the pause in either question; keep it for `_STORE_DOWN_S`."""
    for _ in range(3):
        assert _standings() == ("unknown", "unknown")
    assert store.calls == 1
    store.down = False
    monkeypatch.setattr(_Session, "execute", lambda self, q: _async(_Row()))
    store.clock["t"] += permissions._TTL_SECONDS + 0.1
    assert _standings() == ("missing", "ended")


@pytest.mark.parametrize("fault", [TimeoutError("slow"), RuntimeError("a broken row")])
def test_a_store_that_was_reached_is_asked_about_every_token(store, monkeypatch, fault):
    """MUTATION: remember every error as an outage."""
    store.down = False

    async def _fault(self, _query):
        raise fault
    monkeypatch.setattr(_Session, "execute", _fault)
    _standings()
    assert _standings() == ("unknown", "unknown")
    assert store.calls == 4


def test_a_saved_change_of_an_account_ends_the_pause(store):
    """The next request must not wait for it. MUTATION: do not forget it in
    `invalidate_permissions_cache`."""
    _standings()
    permissions.invalidate_permissions_cache()
    _standings()
    assert store.calls == 2


def _account():
    return asyncio.run(permissions.account_standing_async("ab12cd34-0000-4000-8000-000000000001"))[0]


def _session(token="t"):
    from vaf.auth import sessions
    return asyncio.run(sessions.session_standing_async(token))


@pytest.fixture
def no_sessions(monkeypatch):
    from vaf.auth import sessions
    monkeypatch.setattr(sessions, "_cache", {})
    monkeypatch.setattr(sessions, "_ended", type(sessions._ended)())


@pytest.mark.parametrize("ask", [_account, _session], ids=["account", "session"])
@pytest.mark.parametrize("fault,paused", [
    (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), True),
    (OSError("Multiple exceptions: [Errno 111] ::1, [Errno 111] 127.0.0.1"), True),
    (OSError(errno.EMFILE, "Too many open files"), False),
    (OSError(errno.ENFILE, "Too many open files in system"), False),
    (OSError(errno.ENOBUFS, "No buffer space available"), False),
    (OSError(errno.ENOMEM, "Cannot allocate memory"), False),
], ids=["refused", "localhost", "emfile", "enfile", "enobufs", "enomem"])
def test_each_question_alone_starts_the_pause_for_a_store_out_of_reach(store, no_sessions, ask,
                                                                       fault, paused):
    """A process that has run out of something could not even dial. MUTATIONS: drop
    `note_standing_failure` from either question; drop one errno from `_LOCAL_SHORTAGE`; count
    only errors with a number - red."""
    store.fault = fault
    assert ask() == "unknown" and ask() == "unknown"
    assert store.calls == (1 if paused else 2)
    assert permissions.standing_store_is_down() is paused


def test_an_ended_session_stays_ended_during_the_pause(store, no_sessions, monkeypatch):
    """What this process knows to be ended needs no store: an ended sign-in must not stand again
    because the database went away. MUTATION: ask for the pause before `_ended` or before the
    cache in `session_standing_async` - red."""
    from vaf.auth import sessions
    from vaf.auth.crypto import token_hash_for_db
    store.down = False
    monkeypatch.setattr(_Session, "execute", lambda self, q: _async(_Row()))
    assert _session("cached") == "ended"            # no row: the store said so
    sessions._remember_ended([token_hash_for_db("signed-out")])
    store.down = True
    assert _account() == "unknown" and permissions.standing_store_is_down()
    assert _session("signed-out") == "ended"
    assert _session("cached") == "ended"
    assert _session("other") == "unknown" and store.calls == 2


@pytest.mark.parametrize("ask,down", [
    (_account, "_standing_down"), (_session, "_standing_down"),
    (permissions.list_accounts, "_store_down")], ids=["account", "session", "directory"])
def test_a_dial_from_before_a_change_does_not_bring_the_pause_back(store, no_sessions, ask, down):
    """The admin's save ended the pause while a question was still waiting for the store; its late
    failure says nothing about the store now. MUTATION: call `failed` without the mark, in
    `_ask_store` or in `note_standing_failure` - red."""
    store.while_dialing = permissions.invalidate_permissions_cache
    ask()
    assert not getattr(permissions, down).is_down(_URL)
    store.while_dialing = lambda: None
    ask()
    assert getattr(permissions, down).is_down(_URL), "a dial from after the change counts"


async def _async(value):
    return value


def test_an_invalidation_forgets_the_outage(store):
    """The admin save that invalidates the caches reached the store; a test or a route that
    invalidates must not be answered from an outage another caller remembered.
    MUTATION: drop the clear in invalidate_permissions_cache - red."""
    permissions.list_accounts()
    assert permissions._store_down.is_down(_URL)
    permissions.invalidate_permissions_cache()
    assert not permissions._store_down.is_down(_URL)


def test_the_store_pause_is_thirty_seconds():
    """The documented pause (docs/security/USER_ISOLATION.md): the constant AND the instance
    the code really uses, read without the store fixture, which installs its own memory.
    MUTATION: `_STORE_DOWN_S = 7.0` - red; `_store_down = OutageMemory(0.0)` - red."""
    assert permissions._STORE_DOWN_S == 30.0
    assert permissions._store_down.pause_s == 30.0


class _SlowStore:
    """A store that answers only after `delay` seconds (or refuses at once)."""

    def __init__(self, delay: float, refuse: bool = False):
        self.delay = delay
        self.refuse = refuse
        self.calls = 0

    @contextlib.asynccontextmanager
    async def session(self):
        import asyncio
        self.calls += 1
        if self.refuse:
            raise ConnectionRefusedError("store down")
        await asyncio.sleep(self.delay)
        yield _Session()


def _on_a_running_loop(fn):
    import asyncio

    async def _call():
        return fn()

    return asyncio.run(_call())


@pytest.mark.parametrize("refuse", [False, True])
def test_a_slow_store_is_not_remembered_as_down(refuse, monkeypatch):
    """On a running loop the directory waits `_DIRECTORY_JOIN_S` for its side thread. A
    store still answering after that was reached, not refused: remembering it as down
    would make every permission row read as an unreachable store (every account refused) for
    the whole pause. A refusal is still remembered. MUTATION: drop the `worker.is_alive()`
    branch in `_ask_store` (the timeout is counted as an outage)."""
    import time as _time

    import vaf.auth.database as auth_db
    fake = _SlowStore(delay=0.6, refuse=refuse)
    monkeypatch.setattr(auth_db, "get_auth_db", fake.session)
    monkeypatch.setattr(permissions, "_store_url", lambda: _URL)
    monkeypatch.setattr(permissions, "_store_down", OutageMemory(permissions._STORE_DOWN_S))
    monkeypatch.setattr(permissions, "_DIRECTORY_JOIN_S", 0.1)
    assert _on_a_running_loop(permissions.list_accounts) == []
    _time.sleep(0.8)        # the side thread finishes either way
    assert fake.calls == 1
    assert permissions._store_down.is_down(_URL) is refuse
