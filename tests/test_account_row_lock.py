# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Two writers of one account at the same moment leave a sealed row with both changes.

The seal covers the values a writer's session holds. A writer that read the row before another
one stored it sealed what it had read: the seal then did not match the row, and the account could
neither sign in nor be edited. `account_seal.row_for_update` reads the row under its lock.

The real routes on a SQLite FILE with one connection per session, so a session really holds what
it read. SQLite has no row lock, so the shim gives `FOR UPDATE` one: an asyncio lock per row,
held until the session commits, rolls back or closes, as PostgreSQL holds it. The first writer is
stopped right before its commit, the second one started, and the first goes on once the second is
done or waits for the row. No sleeping, no luck. That the statement PostgreSQL gets says
FOR UPDATE is compiled, not run: no PostgreSQL server takes part here.
"""
import ast
import asyncio
import contextlib
import contextvars
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pyotp
import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

import auth_harness
from auth_harness import PROXY_PEER, Harness, code_at
from vaf.auth import account_seal, crypto, sign_in_state, user_admin
from vaf.auth.models import LocalUser, UserSession
from vaf.core.platform import Platform

ROOT = Path(__file__).resolve().parents[1]
OLD, NEW = "the-old-password-1", "the-new-password-1"
_who = contextvars.ContextVar("writer", default="")


class _Rows:
    """The row locks of one store, and the meeting of two writers."""

    def __init__(self):
        self.locks = {}
        self.held = 0                       # rows locked right now
        self.statements = []
        self.stop = ""                      # the writer to stop before its commit
        self.stopped = asyncio.Event()
        self.go_on = asyncio.Event()
        self.waits = asyncio.Event()        # the other writer waits for the row


class _Shim(auth_harness.AsyncSessionShim):
    rows = None

    def __init__(self, session):
        super().__init__(session)
        self._mine = []

    async def execute(self, statement, *a, **k):
        if getattr(statement, "_for_update_arg", None) is None:
            return await super().execute(statement, *a, **k)
        rows = type(self).rows
        rows.statements.append(str(statement.compile(dialect=postgresql.dialect())))
        for user in (await super().execute(statement, *a, **k)).scalars().all():
            lock = rows.locks.setdefault(user.id, asyncio.Lock())
            if lock not in self._mine:
                if lock.locked():
                    rows.waits.set()
                await lock.acquire()
                self._mine.append(lock)
                rows.held += 1
        # As PostgreSQL does it: whoever waited reads the row as it is now.
        return await super().execute(statement, *a, **k)

    def _let_go(self):
        for lock in self._mine:
            lock.release()
            type(self).rows.held -= 1
        self._mine.clear()

    async def commit(self):
        rows = type(self).rows
        if rows.stop and rows.stop == _who.get() and any(
                isinstance(o, LocalUser) for o in (*self._s.dirty, *self._s.deleted)):
            rows.stop = ""
            rows.stopped.set()
            await rows.go_on.wait()
        try:
            await super().commit()
        finally:
            self._let_go()

    async def rollback(self):
        await super().rollback()
        # The real session cannot load a row again without an await, so a row read before is no
        # longer readable here either.
        self._s.expunge_all()
        self._let_go()


@pytest.fixture
def h(monkeypatch, tmp_path):
    harness = Harness(monkeypatch)
    engine = create_engine(f"sqlite:///{tmp_path / 'accounts.db'}")
    LocalUser.__table__.create(engine)
    UserSession.__table__.create(engine)
    harness.engine, harness.shim = engine, type("Shim", (_Shim,), {"rows": _Rows()})

    @contextlib.asynccontextmanager
    async def _store():
        with Session(engine, expire_on_commit=False, autoflush=False) as session:
            db = harness.shim(session)
            try:
                yield db
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
            finally:
                db._let_go()

    import vaf.auth.database as database
    from vaf.api import auth_routes, user_routes
    from vaf.core import revocation
    database.use_auth_store(_store)
    # The person at this machine changes alice's password in Settings: she is its owner there.
    monkeypatch.setattr(auth_routes, "get_local_admin_username", lambda: "alice")
    for name in ("revoke_account", "restore_account", "stop_account_work"):
        monkeypatch.setattr(revocation, name, lambda scope: None)
    # A hash costs a few hundredths of a second, and some two hundred are made here.
    monkeypatch.setattr(crypto, "_ph", crypto.PasswordHasher(time_cost=1, memory_cost=64))
    harness.id, _ = harness.add_user("alice", OLD, no_second_factor=True)
    harness.http = harness.app()
    yield harness
    engine.dispose()


def _changed(h, **columns):
    """Set columns the way VAF would: an ORM write, sealed by the hook."""
    with Session(h.engine) as s:
        user = s.query(LocalUser).one()
        for name, value in columns.items():
            setattr(user, name, value)
        s.commit()


def _signing_in(h) -> dict:
    """Alice between her password and her second factor: a secret, not confirmed yet."""
    secret = pyotp.random_base32()
    cipher, nonce = crypto.encrypt_totp_secret(secret)
    _changed(h, totp_secret=cipher, totp_nonce=nonce, requires_2fa_setup=True, last_login=None)
    step = Harness.login(h.client("192.168.1.60", app=h.http), "alice", OLD).json()["temp_token"]
    _changed(h, last_login=None)
    return {"step": step, "secret": secret, "cipher": cipher}


def _codes(permissions) -> list:
    return (permissions or {}).get("sign_in", {}).get("backup_codes", {}).get("codes", [])


# Every writer of a sealed column: its request, and what it leaves in the row by column.
WRITERS = {
    "edit": (lambda w, u: ("PUT", f"/api/users/{u}", {"tools": ["read_file"]}, {}),
             lambda w: {"permissions": lambda v: (v or {}).get("tools") == ["read_file"]}),
    "reset 2FA": (lambda w, u: ("POST", f"/api/users/{u}/reset-2fa", None, {}),
                  lambda w: {"totp_secret": lambda v: v is None,
                             "requires_2fa_setup": lambda v: v is True}),
    "set up 2FA": (lambda w, u: ("POST", "/api/auth/setup-2fa", None,
                                 {"Authorization": f"Bearer {w['step']}"}),
                   lambda w: {"totp_secret": lambda v: v is not None and v != w["cipher"],
                              "requires_2fa_setup": lambda v: v is True}),
    "confirm 2FA": (lambda w, u: ("POST", "/api/auth/verify-2fa",
                                  {"temp_token": w["step"], "code": code_at(w["secret"]),
                                   "backup_codes": True}, {}),
                    lambda w: {"requires_2fa_setup": lambda v: v is False,
                               "permissions": lambda v: len(_codes(v)) == 10,
                               "last_login": lambda v: v is not None}),
    "sign in": (lambda w, u: ("POST", "/api/auth/login", {"username": "alice", "password": OLD}, {}),
                lambda w: {"last_login": lambda v: v is not None}),
    "reset password": (lambda w, u: ("POST", f"/api/users/{u}/reset-password", None, {}),
                       lambda w: {"password_hash": lambda v: not crypto.verify_password(v, OLD)}),
    "own password": (lambda w, u: ("POST", "/api/auth/change-password",
                                   {"current_password": OLD, "new_password": NEW}, {}),
                     lambda w: {"password_hash": lambda v: crypto.verify_password(v, NEW)}),
}

# What the second writer hears when the first one took away what it stands on. Every other pair
# answers 200 twice.
REFUSED = {
    ("reset 2FA", "confirm 2FA"): 400,          # there is nothing to confirm any more
    ("set up 2FA", "confirm 2FA"): 401,         # a code of the secret before
    ("confirm 2FA", "set up 2FA"): 400,         # it is set up
    **{(first, second): code for first in ("reset password", "own password")
       for second, code in (("set up 2FA", 401), ("confirm 2FA", 401), ("sign in", 401),
                            ("reset password", 409), ("own password", 409))},
    ("confirm 2FA", "confirm 2FA"): 400,        # a code works once
    ("confirm 2FA", "own password"): 400,       # now the change needs a code too
}


# A reset that takes the row between the code and the session of the same sign-in: what the code was
# right for is over, so the first one is told to start again, and no backup codes are stored that
# nobody was shown.
OVERTAKEN = {("confirm 2FA", "reset 2FA"): 401, ("confirm 2FA", "reset password"): 401}


async def _send(h, writer, w, name=""):
    return await _ask(h, name, *WRITERS[writer][0](w, h.id))


async def _ask(h, name, method, path, body, headers):
    import httpx
    _who.set(name)
    if path.startswith("/api/auth/") and not path.endswith(_HERE):
        headers = {**headers, "X-Forwarded-For": "192.168.1.60"}
    transport = httpx.ASGITransport(app=h.http, client=PROXY_PEER)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        return await c.request(method, path, json=body, headers=headers)


async def _at_once(h, first, second, w):
    return await _both(h, lambda name: _send(h, first, w, name), lambda name: _send(h, second, w, name))


async def _both(h, first, second):
    """The first writer stands before its commit while the second one runs."""
    rows = h.shim.rows = _Rows()
    rows.loop = asyncio.get_running_loop()
    rows.stop = "first"
    one = asyncio.create_task(first("first"))
    stopped = asyncio.create_task(rows.stopped.wait())
    await asyncio.wait({one, stopped}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
    assert rows.stopped.is_set(), f"the first one wrote nothing: {one.done() and one.result().text}"
    two = asyncio.create_task(second("second"))
    waits = asyncio.create_task(rows.waits.wait())
    await asyncio.wait({two, waits}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
    assert two.done() or rows.waits.is_set(), "the second one neither ended nor waited"
    rows.go_on.set()
    answers = [await asyncio.wait_for(one, 20), await asyncio.wait_for(two, 20)]
    waits.cancel()
    assert rows.held == 0, "a row stayed locked"
    return answers


@pytest.mark.parametrize("second", sorted(WRITERS))
@pytest.mark.parametrize("first", sorted(WRITERS))
def test_two_writers_at_once_leave_both_changes_and_the_seal(h, first, second):
    """All 49 ordered pairs. MUTATIONS: read the row with a plain select in one writer - its pairs
    go red (another one's change is lost, or the seal does not match); make the first backup codes
    in the commit before the sign-in's last check - red."""
    w = _signing_in(h)
    one, two = asyncio.run(_at_once(h, first, second, w))
    assert one.status_code == OVERTAKEN.get((first, second), 200), (first, one.status_code, one.text)
    assert two.status_code == REFUSED.get((first, second), 200), (second, two.text)
    row = h.user("alice")
    assert account_seal.is_sealed(row) and h.kinds("account_seal_broken") == []
    mine, others = WRITERS[first][1](w), WRITERS[second][1](w) if two.status_code == 200 else {}
    # The later one stands where both set a column, except `permissions`, which holds the tools of
    # one and the codes of the other; codes end with their second factor.
    kept = {c: holds for c, holds in mine.items() if c == "permissions" or c not in others}
    if one.status_code != 200:
        del kept["permissions"]
        assert _codes(row.permissions) == []
    left = {column: getattr(row, column) for column, holds in (*kept.items(), *others.items())
            if not holds(getattr(row, column))}
    assert left == {}, "a change of the two is lost"


def test_of_two_password_resets_one_hands_out_a_password_that_works(h):
    """MUTATION: leave out the comparison with the hash read first - both answer 200, and the
    first administrator hands out a password that does not work."""
    one, two = asyncio.run(_at_once(h, "reset password", "reset password", {}))
    assert (one.status_code, two.status_code) == (200, 409)
    assert two.json()["code"] == "record_changed_meanwhile" and "temporary_password" not in two.text
    assert crypto.verify_password(h.user("alice").password_hash, one.json()["temporary_password"])


def test_a_refused_change_of_the_own_password_spends_no_code(h):
    """The code comes last, on the locked row. MUTATION: check it before the hash comparison -
    the same code is "used already" at the next try."""
    secret = pyotp.random_base32()
    cipher, nonce = crypto.encrypt_totp_secret(secret)
    _changed(h, totp_secret=cipher, totp_nonce=nonce, requires_2fa_setup=False)
    code = code_at(secret)

    async def _raced():
        rows = h.shim.rows = _Rows()
        rows.stop = "first"
        one = asyncio.create_task(_send(h, "reset password", {}, "first"))
        await asyncio.wait_for(rows.stopped.wait(), 20)

        async def _change():
            from vaf.auth.database import get_auth_db
            from sqlalchemy import select
            async with get_auth_db() as db:
                user = (await db.execute(select(LocalUser))).scalar_one()
                with pytest.raises(user_admin.UserAdminError) as refused:
                    await user_admin.change_own_password(db, user, OLD, NEW, code)
                return refused.value.code
        two = asyncio.create_task(_change())
        await asyncio.wait_for(rows.waits.wait(), 20)
        rows.go_on.set()
        return (await one).json()["temporary_password"], await two

    temporary, refused = asyncio.run(_raced())
    assert refused == "record_changed_meanwhile"
    c = h.client("192.168.1.61", app=h.http)
    step = Harness.login(c, "alice", temporary).json()["temp_token"]
    # The code is taken; what comes next is a password of her own instead of the temporary one.
    assert Harness.verify(c, step, code).json()["code"] == "password_change_required"


# ── an account with a second factor and backup codes ──────────────────────────

def _enrolled(h) -> dict:
    """Alice with a second factor, her ten codes, the token between her password and her code, and
    the token of the step after an administrator's reset of her password."""
    secret = pyotp.random_base32()
    cipher, nonce = crypto.encrypt_totp_secret(secret)
    _changed(h, totp_secret=cipher, totp_nonce=nonce, requires_2fa_setup=False)
    with Session(h.engine) as s:
        user = s.query(LocalUser).one()
        codes = sign_in_state.make_codes(user)
        s.commit()
    step = Harness.login(h.client("192.168.1.62", app=h.http), "alice", OLD).json()["temp_token"]
    return {"secret": secret, "codes": codes, "step": step}


def _due(h) -> dict:
    """The same after a reset: she has to choose a password, `chooses` is the token of that step."""
    w = _enrolled(h)
    with Session(h.engine) as s:
        sign_in_state.set_must_change(s.query(LocalUser).one(), True)
        s.commit()
    answer = Harness.verify(h.client("192.168.1.63", app=h.http), w["step"], code_at(w["secret"]))
    return {**w, "chooses": answer.json()["temp_token"]}


OWN = {
    "sign in with a code": lambda w, u: ("POST", "/api/auth/verify-2fa",
                                         {"temp_token": w["step"], "code": w["codes"][0]}, {}),
    "own password with a code": lambda w, u: ("POST", "/api/auth/change-password", {
        "current_password": OLD, "new_password": NEW, "code": w["codes"][0]}, {}),
    "new app with a code": lambda w, u: ("POST", "/api/auth/second-factor/replace", {
        "current_password": OLD, "code": w["codes"][0]}, {}),
    "new codes": lambda w, u: ("POST", "/api/auth/backup-codes", {"code": code_at(w["secret"])}, {}),
    "choose": lambda w, u: ("POST", "/api/auth/choose-password", {
        "temp_token": w["chooses"], "new_password": NEW, "backup_codes": True}, {}),
}
_HERE = ("change-password", "second-factor/replace", "backup-codes")    # no sign-in: this machine


def _own(h, writer, w):
    return lambda name: _ask(h, name, *(OWN.get(writer) or WRITERS[writer][0])(w, h.id))


@pytest.mark.parametrize("second, refused", [("sign in with a code", 400),
                                             ("own password with a code", 400),
                                             ("new app with a code", 400)])
def test_of_two_requests_with_one_backup_code_one_succeeds(h, second, refused):
    """The second one waits for the row and reads the code as used. MUTATIONS: a plain select in
    `/verify-2fa`, or in the shared half of the own changes; leave the used mark out - red."""
    w = _enrolled(h)
    one, two = asyncio.run(_both(h, _own(h, "sign in with a code", w), _own(h, second, w)))
    assert (one.status_code, two.status_code) == (200, refused), (one.text, two.text)
    assert two.json()["code"] == "backup_code_spent"
    row = h.user("alice")
    assert account_seal.is_sealed(row) and sign_in_state.codes_left(row) == 9
    assert crypto.verify_password(row.password_hash, OLD) and sign_in_state.factor_is_set_up(row)


def test_new_codes_made_at_the_moment_of_a_sign_in_end_the_old_one(h):
    """MUTATION: keep what was read before the lock - red (the used old codes come back)."""
    w = _enrolled(h)
    one, two = asyncio.run(_both(h, _own(h, "new codes", w), _own(h, "sign in with a code", w)))
    assert (one.status_code, two.status_code) == (200, 401), two.text
    assert sign_in_state.codes_left(h.user("alice")) == 10


@pytest.mark.parametrize("first", ["choose", "reset password", "reset 2FA"])
def test_a_password_is_chosen_once_and_not_after_a_reset(h, first):
    """MUTATION: drop the second comparison with the password, under the lock - red."""
    w = _due(h)
    one, two = asyncio.run(_both(h, _own(h, first, w), _own(h, "choose", w)))
    assert one.status_code == 200, one.text
    assert (two.status_code, two.json()["code"]) == (401, "sign_in_expired"), two.text
    row = h.user("alice")
    assert account_seal.is_sealed(row) and sign_in_state.must_change(row) is (first != "choose")
    assert crypto.verify_password(row.password_hash, {
        "choose": NEW, "reset password": one.json().get("temporary_password"), "reset 2FA": OLD}[first])


@pytest.mark.parametrize("writer", sorted(OWN))
def test_nor_while_codes_or_a_chosen_password_are_stored(h, monkeypatch, writer):
    """The key of the codes is read before the lock. MUTATION: drop `need_keys` from one of the
    doors - red."""
    w = (_due if writer == "choose" else _enrolled)(h)
    if writer == "choose":                  # none left, so the step makes new ones
        with Session(h.engine) as s:
            user = s.query(LocalUser).one()
            for code in w["codes"]:
                sign_in_state.use_code(user, code)
            s.commit()
    assert "key" in _nothing_slow(h, monkeypatch, OWN[writer](w, h.id))


@pytest.mark.parametrize("writer", ["sign in with a code", "sign in with the app"])
def test_a_key_that_cannot_be_read_is_not_asked_again_under_the_lock(h, monkeypatch, writer):
    """The keyring may wait for a person. MUTATION: let `_key` read it once more - red."""
    from vaf.core import data_keyring
    w, asked = _enrolled(h), []
    _changed(h, permissions={})                 # no codes, so the app's code would make new ones

    def _locked(_name):
        asked.append(h.shim.rows.held)
        raise RuntimeError("the key store is locked")
    if writer == "sign in with a code":         # an entry to compare with needs the key
        with Session(h.engine) as s:
            w["codes"] = sign_in_state.make_codes(s.query(LocalUser).one())
            s.commit()
    monkeypatch.setattr(sign_in_state, "_key_cache", None)
    monkeypatch.setattr(data_keyring, "get_data_key", _locked)
    h.shim.rows = _Rows()
    code = w["codes"][0] if writer == "sign in with a code" else code_at(w["secret"])
    sent = _ask(h, "", "POST", "/api/auth/verify-2fa",
                {"temp_token": w["step"], "code": code, "backup_codes": True}, {})
    answer = asyncio.run(sent)
    if writer == "sign in with a code":
        assert (answer.status_code, answer.json()["code"]) == (503, "keys_unavailable"), answer.text
    else:
        assert answer.json() == {"ok": True}
    assert asked == [0]


# ── between the end of the sign-in and its session ────────────────────────────

def _login_alone(h):
    return ("POST", "/api/auth/login", {"username": "alice", "password": OLD}, {})


def _outside(h):
    from sqlalchemy import text
    with h.engine.begin() as conn:
        conn.execute(text("UPDATE local_users SET role = 'admin'"))


def _mark_alone(h):
    with Session(h.engine) as s:
        sign_in_state.set_must_change(s.query(LocalUser).one(), True)
        s.commit()


MEANWHILE = {"reset password": lambda h: WRITERS["reset password"][0]({}, h.id),
             "reset 2FA": lambda h: WRITERS["reset 2FA"][0]({}, h.id),
             "deactivate": lambda h: ("PUT", f"/api/users/{h.id}", {"is_active": False}, {}),
             "another password": lambda h: _changed(
                 h, password_hash=crypto.hash_password("the-other-password-1")),
             "changed outside": _outside, "a new password is due": _mark_alone}


@pytest.mark.parametrize("meanwhile", sorted(MEANWHILE))
@pytest.mark.parametrize("door", ["password alone", "with 2FA", "chosen password"])
def test_what_changes_before_the_session_opens_leaves_no_session(h, monkeypatch, door, meanwhile):
    """The sign-in stored its part, and the account changes before its session opens. MUTATIONS:
    leave the password, the second factor, the mark, the active flag or the seal out of what is
    asked again; open the session without asking; read the row after the rollback - red."""
    from vaf.api import auth_routes
    request = (_login_alone(h) if door == "password alone" else
               OWN["sign in with a code"](_enrolled(h), h.id) if door == "with 2FA" else
               OWN["choose"](_due(h), h.id))
    real = auth_routes._complete_sign_in

    async def _later(*a, **k):
        change = MEANWHILE[meanwhile](h)
        if change:
            assert (await _ask(h, "", *change)).status_code == 200
        return await real(*a, **k)
    monkeypatch.setattr(auth_routes, "_complete_sign_in", _later)
    h.shim.rows = _Rows()
    answer = asyncio.run(_ask(h, "", *request))
    assert (answer.status_code, answer.json()["code"]) == (401, "sign_in_expired"), answer.text
    assert "set-cookie" not in answer.headers and h.sessions() == [] and h.shim.rows.held == 0
    # Whoever reads the log sees whose sign-in it was, a deactivated account's too.
    assert [e["username"] for e in h.kinds("twofa_failed")] == ["alice"]


def test_the_session_opens_in_the_commit_that_holds_the_row(h, monkeypatch):
    """So a reset comes before it, or finds it. Another edit meanwhile stops nobody. MUTATION:
    commit between the question and the session - red."""
    from vaf.api import auth_routes
    real, held = auth_routes._complete_sign_in, []

    async def _later(*a, **k):
        assert (await _ask(h, "", *WRITERS["edit"][0]({}, h.id))).status_code == 200
        return await real(*a, **k)
    monkeypatch.setattr(auth_routes, "_complete_sign_in", _later)
    commit = h.shim.commit

    async def _commit(self):
        if any(isinstance(o, UserSession) for o in self._s.new):
            held.append(type(self).rows.held)
        await commit(self)
    monkeypatch.setattr(h.shim, "commit", _commit)
    answer = asyncio.run(_ask(h, "", *_login_alone(h)))
    assert answer.status_code == 200 and "set-cookie" in answer.headers, answer.text
    assert held == [1] and [s.is_active for s in h.sessions()] == [True]


def test_the_first_backup_codes_are_stored_with_the_session(h, monkeypatch):
    """One commit, so nobody is signed in without the codes the answer shows. MUTATION: make them
    after that commit - red."""
    w, stored = _signing_in(h), []
    commit = h.shim.commit

    async def _commit(self):
        if any(isinstance(o, UserSession) for o in self._s.new):
            stored.extend(len(_codes(o.permissions)) for o in self._s.dirty if isinstance(o, LocalUser))
        await commit(self)
    monkeypatch.setattr(h.shim, "commit", _commit)
    h.shim.rows = _Rows()
    answer = asyncio.run(_send(h, "confirm 2FA", w))
    assert answer.status_code == 200 and len(answer.json()["backup_codes"]) == 10, answer.text
    assert stored == [10]


def test_a_request_between_the_end_of_the_sessions_and_the_commit_lets_nobody_in(h, monkeypatch):
    """The store still says `live` then. MUTATION: ask the cache before what this process ended -
    red."""
    from vaf.auth import sessions
    w = _enrolled(h)
    c = h.client("192.168.1.64", app=h.http)
    step = Harness.login(c, "alice", OLD).json()["temp_token"]
    assert Harness.verify(c, step, w["codes"][1]).status_code == 200
    token, seen = c.cookies.get("vaf_token"), []
    commit = h.shim.commit

    async def _commit(self):
        if any(isinstance(o, LocalUser) for o in self._s.dirty):
            key = crypto.token_hash_for_db(token)
            sessions._cache[key] = (sessions.time.monotonic(), sessions.LIVE, False)   # a check in this moment
            seen.append([s.is_active for s in h.sessions()])
        await commit(self)
    monkeypatch.setattr(h.shim, "commit", _commit)
    answer = asyncio.run(_ask(h, "", *OWN["new app with a code"](w, h.id)))
    assert answer.status_code == 200 and seen == [[True]], answer.text
    assert asyncio.run(sessions.session_standing_async(token)) == sessions.ENDED


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_nothing_slow_happens_while_the_row_is_locked(h, monkeypatch, writer):
    """No Argon2 and no keyring: everybody else's write to this account waits for the lock, and a
    keyring may wait for a person. MUTATION: hash the new password after the locked read (reset,
    own password), or ask the keyring before the commit (sign-in) - red."""
    seen = _nothing_slow(h, monkeypatch, WRITERS[writer][0](_signing_in(h), h.id))
    if "password" in writer or writer == "sign in":
        assert "mirror" in seen and {"hash", "verify"} & set(seen)


def _nothing_slow(h, monkeypatch, request) -> list:
    """Sends it; what slow things it did, none of them with the row locked."""
    from vaf.auth import owner_password
    from vaf.core import data_keyring
    h.shim.rows = _Rows()
    seen, slow = [], []

    def _watch(what, real):
        def _run(*a, **k):
            seen.append(what)
            if h.shim.rows.held:
                slow.append(what)
            return real(*a, **k)
        return _run

    class _Hasher:
        hash = staticmethod(_watch("hash", crypto._ph.hash))
        verify = staticmethod(_watch("verify", crypto._ph.verify))

    monkeypatch.setattr(crypto, "_ph", _Hasher)
    monkeypatch.setattr(owner_password, "mirror_if_owner",
                        _watch("mirror", lambda *_a, **_k: None))
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(**{
        name: _watch("keyring", lambda *_a, **_k: None)
        for name in ("get_password", "set_password", "delete_password")}))
    # As in a process that has not read the key of the codes yet.
    monkeypatch.setattr(data_keyring, "get_data_key", _watch("key", lambda _n, k=sign_in_state._key_cache: k))
    monkeypatch.setattr(sign_in_state, "_key_cache", None)
    answer = asyncio.run(_ask(h, "", *request))
    assert answer.status_code == 200, answer.text
    assert slow == []
    assert [s for s in h.shim.rows.statements if s.rstrip().endswith("FOR UPDATE")], request
    return seen


ENDS = {"demote": lambda u: ("PUT", f"/api/users/{u}", {"role": "user"}, {}),
        "deactivate": lambda u: ("PUT", f"/api/users/{u}", {"is_active": False}, {}),
        "delete": lambda u: ("DELETE", f"/api/users/{u}", None, {})}


@pytest.fixture
def two_admins(h, monkeypatch, tmp_path):
    """dana and erin are the administrators; alice sits at the machine."""
    from vaf.core import account_end

    class _End:
        id = "one"
        end_access = withdraw = leave = staticmethod(lambda *_a: None)
        remove_data = staticmethod(lambda *_a: {"data": "kept", "left": []})
    monkeypatch.setattr(account_end, "begin_account_end", lambda *_a: _End())
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    take = user_admin._NamesHeld._take

    def _take(self):
        # A deletion waits for the lock on the names before it waits for a row.
        if account_end._tlock.acquire(blocking=False):
            account_end._tlock.release()
        else:
            rows = h.shim.rows
            rows.loop.call_soon_threadsafe(rows.waits.set)
        take(self)
    monkeypatch.setattr(user_admin._NamesHeld, "_take", _take)
    return [h.add_user(name, OLD, role="admin", no_second_factor=True)[0] for name in ("dana", "erin")]


@pytest.mark.parametrize("second", ENDS)
@pytest.mark.parametrize("first", ENDS)
@pytest.mark.parametrize("turned", [False, True], ids=["in order", "turned round"])
def test_the_last_administrator_stays_when_two_go_at_once(h, two_admins, first, second, turned):
    """Each change is fine on its own. MUTATION: lock only the row that changes in `update_user` or
    in `delete_account` - both answer 200 and nobody is left, red."""
    one, other = reversed(two_admins) if turned else two_admins
    answers = asyncio.run(_both(h, *(
        (lambda name, a=action, u=who: _ask(h, name, *ENDS[a](u)))
        for action, who in ((first, one), (second, other)))))
    assert [a.status_code for a in answers] == [200, 400], [a.text for a in answers]
    with Session(h.engine) as s:
        left = [str(u.id) for u in s.query(LocalUser) if u.role == "admin" and u.is_active]
    assert left == [other]


def test_all_administrators_are_locked_in_one_order(h, two_admins):
    """Two that lock the same rows in another order wait for each other for ever. MUTATION: no
    `order_by` - red."""
    async def _go():
        from vaf.auth.database import get_auth_db
        async with get_auth_db() as db:
            row = await user_admin.row_and_admins_for_update(db, uuid.UUID(h.id))
            return row.username, h.shim.rows.held, await user_admin.row_and_admins_for_update(db, uuid.uuid4())
    h.shim.rows = _Rows()
    assert asyncio.run(_go()) == ("alice", 3, None)
    assert all(" ".join(s.split()).endswith("ORDER BY local_users.id FOR UPDATE")
               for s in h.shim.rows.statements)


def test_a_deletion_that_waits_for_the_names_keeps_nobody_else_waiting(h, two_admins):
    """Another end can hold the names for a minute, and every administrator's sign-in writes the
    row. MUTATION: lock the rows before the names in `delete_account` - red."""
    from vaf.core import account_end

    async def _go():
        rows = h.shim.rows = _Rows()
        rows.loop = asyncio.get_running_loop()
        with account_end.names_held():              # this thread; the deletion waits in its own
            deletion = asyncio.create_task(_ask(h, "deletion", *ENDS["delete"](two_admins[0])))
            waits = asyncio.create_task(rows.waits.wait())
            await asyncio.wait({deletion, waits}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
            assert rows.waits.is_set() and not deletion.done() and rows.held == 0
            edit = await asyncio.wait_for(_ask(h, "edit", "PUT", f"/api/users/{two_admins[0]}",
                                               {"tools": ["read_file"]}, {}), 20)
        return edit, await asyncio.wait_for(deletion, 20)

    assert [a.status_code for a in asyncio.run(_go())] == [200, 200]


def test_a_deletion_that_does_not_get_the_names_deletes_nothing(h, two_admins, monkeypatch):
    """MUTATION: no `except AccountEndError` around the lock - a 500 without the reason, red."""
    from vaf.core import account_end
    monkeypatch.setattr(account_end, "_LOCK_SECONDS", 0.05)

    async def _go():
        h.shim.rows = _Rows()
        h.shim.rows.loop = asyncio.get_running_loop()
        with account_end.names_held():
            return await _ask(h, "deletion", *ENDS["delete"](two_admins[0]))
    answer = asyncio.run(_go())
    assert (answer.status_code, answer.json()["code"]) == (500, "end_not_recorded"), answer.text
    assert "deleted or created right now" in answer.json()["detail"] and h.user("dana")


@pytest.mark.parametrize("writer", ["reset password", "own password", "choose"])
def test_a_row_changed_outside_vaf_while_the_password_is_hashed_is_refused(h, monkeypatch, writer):
    """Between the first look and the lock. MUTATION: no second `account_seal.check` in the writer -
    500 and no event, red."""
    from sqlalchemy import text

    from vaf.api import user_routes
    w = _due(h) if writer == "choose" else {}
    module = user_routes if writer == "reset password" else user_admin
    real, before = module.hash_password_async, h.user("alice").password_hash

    async def _hash(password):
        with h.engine.begin() as conn:
            conn.execute(text("UPDATE local_users SET role = 'admin'"))
        return await real(password)
    monkeypatch.setattr(module, "hash_password_async", _hash)
    answer = asyncio.run(_own(h, writer, w)(""))
    assert answer.status_code == (403 if writer == "choose" else 409), answer.text
    assert len(h.kinds("account_seal_broken")) == 1 and h.user("alice").password_hash == before


def test_an_account_deleted_twice_at_once_is_deleted_once(h, two_admins):
    """MUTATION: go on with the row read before the lock - red."""
    answers = asyncio.run(_both(h, *[lambda name: _ask(h, name, *ENDS["delete"](two_admins[0]))] * 2))
    assert [a.status_code for a in answers] == [200, 404], [a.text for a in answers]


def test_the_one_time_adoption_locks_the_rows_it_seals(h, monkeypatch):
    """MUTATION: a plain select in `adopt_once` - red."""
    from vaf.core import data_keyring
    monkeypatch.setattr(account_seal, "_enforced_cache", None)
    monkeypatch.setattr(data_keyring, "peek_data_secret", lambda *_a, **_k: "")
    monkeypatch.setattr(data_keyring, "set_data_secret", lambda *_a, **_k: None)
    h.shim.rows = _Rows()
    assert asyncio.run(account_seal.adopt_once()) == 1
    assert h.shim.rows.statements and all(
        s.rstrip().endswith("FOR UPDATE") for s in h.shim.rows.statements)


def test_a_session_that_had_the_row_already_reads_it_again(h):
    """MUTATION: drop `populate_existing` from `row_for_update` - the session keeps the old
    values, and seals them."""
    from sqlalchemy import select

    async def _go():
        from vaf.auth.database import get_auth_db
        async with get_auth_db() as db:
            before = (await db.execute(select(LocalUser))).scalar_one()
            _changed(h, permissions={"tools": ["read_file"]})
            row = await account_seal.row_for_update(db, LocalUser.id == before.id)
            return row.permissions, await account_seal.row_for_update(db, LocalUser.username == "x")

    assert asyncio.run(_go()) == ({"tools": ["read_file"]}, None)


# ── every writer, also the next one ───────────────────────────────────────────

# `create_local_user` and the test server's `_open_accounts` write a row nobody else can know yet. The
# others are handed a row their caller holds: the terminal's reset (`refresh(with_for_update=True)`),
# the check of a code and the codes of a sign-in (the sign-in routes and `_own_row_for_change`).
_WITHOUT_A_LOCK = {"create_local_user", "apply_terminal_reset", "_open_accounts",
                   "check_second_factor", "_first_backup_codes"}
# Writing the sign-in state writes `permissions`, and so does letting a backup code in.
_STATE_WRITERS = {"use_code", "make_codes", "set_must_change", "forget_second_factor", "_first_backup_codes"}
_LOCKS = ("row_for_update", "row_and_admins_for_update", "with_for_update",
          "_own_row_for_change")


def _unlocked_writers(source: str):
    """The functions that set a sealed column on something and never lock a row."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        inner = list(ast.walk(node))
        targets = [t for n in inner if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign))
                   for t in (n.targets if isinstance(n, ast.Assign) else [n.target])]
        writes = any(isinstance(t, ast.Attribute) and t.attr in account_seal.SEALED_COLUMNS
                     and not (isinstance(t.value, ast.Name) and t.value.id == "self")
                     for t in targets)
        writes = writes or any(
            getattr(n.func, "attr", getattr(n.func, "id", "")) in _STATE_WRITERS
            or any(k.arg == "backup" for k in n.keywords) for n in inner if isinstance(n, ast.Call))
        names = {getattr(n, "attr", getattr(n, "id", getattr(n, "arg", None))) for n in inner}
        if writes and not names & set(_LOCKS):
            yield node.name


def test_the_scan_sees_a_writer_without_the_lock():
    assert list(_unlocked_writers(
        "async def bad(db, user):\n    user.role = 'admin'\n"
        "async def good(db):\n    user = await row_for_update(db)\n    user.role = 'admin'\n"
        "def reads(user):\n    role = user.role\n"
        "async def codes(db, user):\n    sign_in_state.make_codes(user)\n"
        "async def lets_in(db, user):\n    check_second_factor(user, '1', backup=True)\n")) == [
            "bad", "codes", "lets_in"]


def test_every_writer_of_a_sealed_column_locks_the_row():
    """MUTATION: `row_for_update` back to a plain select in one writer - red by its name."""
    found = {}
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        source = path.read_bytes().decode("utf-8")
        if "LocalUser" in source or "sign_in_state" in source:
            for name in _unlocked_writers(source):
                found.setdefault(name, path.relative_to(ROOT).as_posix())
    assert set(found) == _WITHOUT_A_LOCK, json.dumps(found, indent=1)
