# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf users reset-password`: the way back in when an admin's password is gone.

It needs a person at the terminal and a proof (the admin password or the recovery key from
VAF-BackThisUp.md), never the group door, which opens for a caller without a terminal and
asks for exactly the password that is gone. The account layer is faked; what is pinned is
who gets through and what the reset sets.
"""
import contextlib
import uuid
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import vaf.cli.cmd.users as users_cmd

# 32 base32 characters (160 bits), the length pyotp.random_base32() hands the product: pyotp
# 2.12 refuses a secret under 112 bits, so a 16-character fixture only worked on older pins.
_TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


@pytest.fixture
def world(monkeypatch):
    """A fake account store, a recovery key, prompts answered from a list."""
    import vaf.auth.database as database
    import vaf.auth.user_admin as user_admin
    import vaf.cli.gate as gate
    import vaf.core.recovery_kit as recovery_kit
    import vaf.core.security_events as security_events

    state = {"user": SimpleNamespace(username="alice", role="admin", seal="x",
                                     id="11111111-0000-4000-8000-0000000000a1",
                                     user_scope_id="22222222-0000-4000-8000-0000000000a1"),
             "resets": [], "events": [], "answers": [], "sealed": True, "closed": [],
             "close_answer": None,
             "after": {"must_change": False, "copied": None}}

    @contextlib.asynccontextmanager
    async def _db():
        yield object()

    async def _find(_db, name):
        return state["user"] if name.lower() == "alice" else None

    async def _reset(_db, user, password, *, seen, keep=False):
        state["resets"].append((user.username, password))
        state["seen"], state["keep"] = seen, keep
        return state["after"]

    monkeypatch.setattr(database, "get_auth_db", _db)
    monkeypatch.setattr(user_admin, "find_user", _find)
    monkeypatch.setattr(user_admin, "reset_password_from_terminal", _reset)
    from vaf.auth import account_seal
    monkeypatch.setattr(account_seal, "is_sealed", lambda u: state["sealed"])
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr("vaf.auth.owner_password.stored_hash", lambda: ("", False))
    wrap = SimpleNamespace(exists=lambda: True)
    monkeypatch.setattr(recovery_kit, "recovery_wrap_path", lambda: wrap)
    monkeypatch.setattr(recovery_kit, "unwrap_with_secret",
                        lambda s: b"dek" if s == "the-real-key" else None)
    monkeypatch.setattr(security_events, "log_security_event",
                        lambda kind, **kw: state["events"].append((kind, kw.get("detail", ""))))
    def _getpass(_p=""):
        answer = state["answers"].pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(users_cmd.getpass, "getpass", _getpass)
    # Never the running VAF on this machine: the call that closes open connections is recorded.
    monkeypatch.setattr(users_cmd, "_close_open_connections",
                        lambda user_id: state["closed"].append(user_id) or state["close_answer"])
    return state


def _run(args, input_text=""):
    return CliRunner().invoke(users_cmd.app, args, input=input_text)


def test_a_reset_needs_a_person_at_the_terminal(world, monkeypatch):
    """The agent's shell and scripts have no terminal; the group door would have let them in.
    MUTATION: drop the is_interactive check - red."""
    import vaf.cli.gate as gate
    monkeypatch.setattr(gate, "is_interactive", lambda: False)
    world["answers"] = ["the-real-key", "new-password-123", "new-password-123"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1 and world["resets"] == []


def test_the_agents_own_command_cannot_reset_even_with_a_terminal(world, monkeypatch):
    """The agent can give its command a terminal of its own (`script`), and could read a
    recovery note left on the machine. MUTATION: drop the refuse_agent_command check - red."""
    from vaf.core.processes import AGENT_COMMAND_ENV
    monkeypatch.setenv(AGENT_COMMAND_ENV, "1")
    world["answers"] = ["the-real-key", "new-password-123", "new-password-123"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1 and world["resets"] == []


def test_a_wrong_recovery_key_resets_nothing_and_is_recorded(world):
    world["answers"] = ["guessed"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1 and world["resets"] == []
    assert world["events"] and world["events"][0][0] == "cli_password_gate_failed"


def test_the_recovery_key_lets_the_owner_who_forgot_the_password_back_in(world):
    """MUTATION: accept the recovery key without unwrapping it - the wrong-key test goes red;
    drop the reset - this one goes red."""
    world["answers"] = ["the-real-key", "new-password-123", "new-password-123"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 0, r.output
    assert world["resets"] == [("alice", "new-password-123")]
    assert ("password_changed", "reset in a terminal on this machine (recovery key)") in world["events"]


def test_without_a_recorded_password_the_admin_password_route_points_to_the_key(world):
    r = _run(["reset-password", "alice"])
    assert r.exit_code == 1 and "--recovery-key" in r.output and world["resets"] == []


@pytest.mark.parametrize("after, said", [
    ({"must_change": True, "copied": None}, ["alice chooses a password of their own at the next sign-in."]),
    ({"must_change": False, "copied": True}, []),
    ({"must_change": False, "copied": False}, ["The terminal could not store the new password for itself"]),
], ids=["another account", "the owner", "the owner, not copied"])
def test_a_reset_says_what_it_left(world, after, said):
    """Whoever types the password is usually not the person it is for, and a terminal that keeps
    the old one is no reason to fail: the password is set. MUTATION: drop either sentence - red."""
    every = ["chooses a password of their own", "could not store the new password"]
    world["after"] = after
    world["answers"] = ["the-real-key", "new-password-123", "new-password-123"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    out = " ".join(r.output.split())
    assert r.exit_code == 0 and world["keep"] is False, r.output
    assert all(text in out for text in said) and sum(text in out for text in every) == len(said), out
    assert {e[0] for e in world["events"]} == {"password_changed", "second_factor_changed"}


def test_keep_is_handed_on(world):
    world["answers"] = ["the-real-key", "new-password-123", "new-password-123"]
    assert _run(["reset-password", "alice", "--recovery-key", "--keep"]).exit_code == 0
    assert world["keep"] is True


@pytest.mark.parametrize("owner, role, words", [
    (True, "user", "it is the account of this machine's owner"),
    (False, "admin", "it is an administrator (role 'admin')."),
    (False, "user", "its role is 'user'."),
])
def test_a_changed_record_is_named_for_what_it_opens(world, monkeypatch, owner, role, words):
    """The scope makes an account the owner's, whatever its role says. MUTATION: decide by the
    role only - red."""
    from vaf.auth import owner_password
    monkeypatch.setattr(owner_password, "is_local_admin_account", lambda **_k: owner)
    world["sealed"], world["user"].role = False, role
    world["answers"] = ["the-real-key"]
    r = _run(["reset-password", "alice", "--recovery-key"], input_text="n\n")
    out = " ".join(r.output.split())
    assert words in out and "accepts the record as it stands" in out, out


@pytest.mark.parametrize("owner", [True, False])
@pytest.mark.parametrize("keep", [True, False])
def test_the_terminal_marks_everybody_but_the_owner(monkeypatch, owner, keep):
    """On the real store. MUTATION: mark the owner, or ignore `keep` - red."""
    from auth_harness import Harness
    from vaf.auth import owner_password, sign_in_state, user_admin
    h = Harness(monkeypatch)
    monkeypatch.setattr(owner_password, "is_local_admin_account", lambda **_k: owner)
    monkeypatch.setattr(owner_password, "mirror_admin_password_hash", lambda _hash: False)
    h.add_user("alice", "alice-password-1", totp=True)

    async def _reset(db):
        user = await user_admin.find_user(db, "alice")
        return await user_admin.reset_password_from_terminal(
            db, user, "alice-password-2", seen=user_admin.terminal_reset_view(user), keep=keep)
    due = not owner and not keep
    assert h.run_db(_reset) == {"must_change": due, "copied": False if owner else None}
    assert sign_in_state.must_change(h.user("alice")) is due


def test_the_list_says_how_many_codes_are_left_and_what_is_due(monkeypatch):
    from auth_harness import Harness
    from sqlalchemy.orm import Session
    from vaf.auth import sign_in_state
    from vaf.auth.models import LocalUser
    h = Harness(monkeypatch)
    monkeypatch.setattr("vaf.cli.gate.require_admin_password", lambda *_a, **_k: True)
    for name in ("alice", "bob"):
        h.add_user(name, "a-password-123", totp=name == "alice")
    with Session(h.engine) as s:
        alice, bob = s.query(LocalUser).order_by(LocalUser.username).all()
        codes = sign_in_state.make_codes(alice)
        sign_in_state.set_must_change(bob, True)
        s.commit()
        for left, words in ((7, "7 backup codes left"), (1, "1 backup code left")):
            while sign_in_state.codes_left(alice) > left:
                sign_in_state.use_code(alice, codes.pop())
            s.commit()
            out = " ".join(_run(["list"]).output.split())
            assert f"2FA on, {words}" in out and "2FA not set up, must choose a new password" in out, out


def test_a_record_changed_outside_vaf_is_shown_and_asked_about(world):
    """Resetting accepts the record as it stands (its role included): the person sees that
    first. A "no" is a choice, not a failure: `Cancelled.` and exit 0, like `vaf backup
    restore` and `vaf secure`. MUTATION: skip the question - red; keep exit 1, or drop the
    `Cancelled.` line - red."""
    world["sealed"] = False
    world["answers"] = ["the-real-key"]
    r = _run(["reset-password", "alice", "--recovery-key"], input_text="n\n")
    assert r.exit_code == 0, r.output
    assert "changed outside VAF" in r.output and "Cancelled." in r.output
    assert world["resets"] == []
    assert not [e for e in world["events"] if e[0] == "password_changed"]


def test_the_reset_runs_two_loops_on_the_real_engine_path(world, monkeypatch):
    """The reported failure: the reset asks, then opens the account store in a second
    `asyncio.run`, and the cached engine of the first loop failed there with "attached to a
    different loop" - after the person had typed the new password twice. Here `get_auth_db`
    is the real `get_db` on a fake engine bound to its loop the way asyncpg is
    (tests/loop_bound_engine.py); only the engine, the session maker, `find_user` and the
    reset are faked. MUTATION: revert vaf/memory/database.py to the engine that ignores the
    loop - exit 1 and "different loop" in the output."""
    import loop_bound_engine
    import vaf.auth.database as auth_database
    import vaf.auth.user_admin as user_admin
    import vaf.memory.database as memory_database

    loop_bound_engine.install(monkeypatch)
    monkeypatch.setattr(auth_database, "get_auth_db", memory_database.get_db)

    async def _find(db, name):
        await db.execute("SELECT the account")
        return world["user"] if name.lower() == "alice" else None

    async def _reset(db, user, password, *, seen, keep=False):
        await db.execute("UPDATE the account")
        world["resets"].append((user.username, password))
        return world["after"]

    monkeypatch.setattr(user_admin, "find_user", _find)
    monkeypatch.setattr(user_admin, "reset_password_from_terminal", _reset)
    world["answers"] = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 0, r.output
    assert world["resets"] == [("alice", "a-new-password-1")]
    assert ("password_changed", "reset in a terminal on this machine (recovery key)") in world["events"]


def test_no_prompt_runs_inside_an_event_loop(world, monkeypatch):
    """Measured on a pty with Python 3.13: getpass before `asyncio.run` stops at the first
    Ctrl+C; getpass inside it keeps waiting, and the interrupt lands only after Enter, because
    asyncio.run's SIGINT handler (3.11+, Windows too) only cancels the main task, which a
    blocking prompt cannot notice. Signals are not sent here (POSIX-only, and 3.10 has no such
    handler); the portable cause is pinned instead: no loop runs while a prompt waits.
    MUTATION: ask the confirm and the new password inside one asyncio.run - red."""
    import asyncio

    import typer

    seen = []

    def _loop_running():
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    def _getpass(_p=""):
        seen.append(("getpass", _loop_running()))
        return world["answers"].pop(0)

    def _confirm(*_a, **_k):
        seen.append(("confirm", _loop_running()))
        return True

    monkeypatch.setattr(users_cmd.getpass, "getpass", _getpass)
    monkeypatch.setattr(typer, "confirm", _confirm)
    world["sealed"] = False
    world["answers"] = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 0, r.output
    assert [kind for kind, _ in seen] == ["getpass", "confirm", "getpass", "getpass"]
    assert seen == [(kind, False) for kind, _ in seen], seen


def test_three_failed_new_passwords_exit_1(world):
    """Failing three times is a failure, not a choice: exit 1, each attempt said why, and a
    closing line says that nothing was set. MUTATION: exit 0 on the empty password - red; drop
    the closing line - red."""
    world["answers"] = ["the-real-key", "short", "short", "short"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1 and world["resets"] == []
    assert "No password was set. Run the command again." in " ".join(r.output.split())


def test_three_wrong_admin_passwords_say_that_nothing_was_set(world, monkeypatch):
    """MUTATION: drop the closing line in _proof - red."""
    from vaf.auth.crypto import hash_password
    monkeypatch.setattr("vaf.auth.owner_password.stored_hash",
                        lambda: (hash_password("the-admin-password"), False))
    world["answers"] = ["wrong-1", "wrong-2", "wrong-3"]
    r = _run(["reset-password", "alice"])
    assert r.exit_code == 1 and world["resets"] == []
    assert "No password was set. Run the command again." in " ".join(r.output.split())


def test_a_refused_token_says_that_no_token_was_made(world, monkeypatch, capsys):
    """The token command shares the proof; its closing line names its own outcome.
    MUTATION: one fixed "No password was set." for every action - red."""
    from vaf.auth.crypto import hash_password
    monkeypatch.setattr("vaf.auth.owner_password.stored_hash",
                        lambda: (hash_password("the-admin-password"), False))
    world["answers"] = ["wrong-1", "wrong-2", "wrong-3"]
    assert users_cmd._proof(False, "token for programs", "No token was made.") == ""
    said = " ".join(capsys.readouterr().out.split())
    assert "No token was made. Run the command again." in said and "No password" not in said


@pytest.mark.parametrize("at", ["new password", "again"])
@pytest.mark.parametrize("how", [KeyboardInterrupt, EOFError])
def test_ctrl_c_or_end_of_input_at_the_new_password_cancels(world, at, how):
    """Measured on the real app before: Ctrl+C at "New password" exited 130 with nothing said
    and the cursor left on the prompt line. Stopping there is a choice like a declined confirm:
    a new line, `Cancelled.`, exit 0. MUTATION: let the interrupt through - red."""
    world["answers"] = (["the-real-key", how()] if at == "new password"
                        else ["the-real-key", "a-new-password-1", how()])
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 0, r.output
    assert "Cancelled." in r.output and world["resets"] == []
    assert not [e for e in world["events"] if e[0] == "password_changed"]


@pytest.mark.parametrize("how", ["ctrl-c", "end of input"])
def test_ctrl_c_or_end_of_input_at_the_confirm_cancels(world, monkeypatch, how):
    """click turns both into `Aborted.` and exit 1; here they mean "no", like typing n.
    MUTATION: call typer.confirm unguarded - red."""
    import typer
    world["sealed"] = False
    world["answers"] = ["the-real-key"]
    if how == "ctrl-c":
        def _abort(*_a, **_k):
            raise typer.Abort()
        monkeypatch.setattr(typer, "confirm", _abort)
    r = _run(["reset-password", "alice", "--recovery-key"], input_text="")
    assert r.exit_code == 0, r.output
    assert "Cancelled." in r.output and "Aborted" not in r.output and world["resets"] == []


@pytest.mark.parametrize("name", ["bob", "a-name-of-thirty-characters-x", "abcdefghijklmnopqrstuvwxyz0123456789"])
def test_an_unknown_account_is_named(world, name):
    """The command stays whole on a line of its own whatever the name's length. MUTATION: put
    the hint back on the name's line - red for the longer names."""
    world["answers"] = ["the-real-key"]
    r = _run(["reset-password", name, "--recovery-key"])
    assert r.exit_code == 1 and world["resets"] == []
    said = " ".join(r.output.split())
    assert f"No account named {name!r}. `vaf users list` shows the accounts." in said
    assert any("`vaf users list` shows the accounts." in line for line in r.output.splitlines())


@pytest.mark.parametrize("how", [KeyboardInterrupt, EOFError])
def test_ctrl_c_at_the_recovery_key_ends_like_the_admin_password_prompt(world, how):
    """No proof is not a choice to cancel: exit 1, as at the admin password prompt, and no
    `Aborted!` or exit 130 with the cursor left on the prompt line. MUTATION: leave the
    recovery-key prompt unguarded - red."""
    world["answers"] = [how()]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1 and world["resets"] == []
    assert isinstance(r.exception, SystemExit), repr(r.exception)
    assert "Aborted" not in r.output


def test_an_account_gone_before_the_reset_is_named_with_the_hint(world, monkeypatch):
    """Deleted in the web UI while the person typed the new password: the person just saw the
    account accepted, so the message says it is gone now and nothing changed. MUTATION: print
    the plain not-found message - red."""
    import vaf.auth.user_admin as user_admin

    calls = []

    async def _find(_db, name):
        calls.append(name)
        return world["user"] if len(calls) == 1 else None

    monkeypatch.setattr(user_admin, "find_user", _find)
    world["answers"] = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1 and world["resets"] == [] and len(calls) == 2
    said = " ".join(r.output.split())
    assert ("No account named 'alice' any more, so nothing was changed. "
            "`vaf users list` shows the accounts.") in said
    # At 80 columns the command stays whole, ready to copy. MUTATION: one line again - red.
    assert any("`vaf users list` shows the accounts." in line for line in r.output.splitlines())


def test_each_run_keeps_its_own_error_message(world, monkeypatch):
    """An unreadable account store before the prompts and a failed reset after them are two
    different things to tell the person. MUTATION: one except around both runs with one
    message - red."""
    import vaf.auth.user_admin as user_admin

    async def _unreadable(_db, _name):
        raise RuntimeError("the store is down")

    monkeypatch.setattr(user_admin, "find_user", _unreadable)
    world["answers"] = ["the-real-key"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1
    assert "The accounts could not be read: the store is down" in " ".join(r.output.split())

    async def _find(_db, name):
        return world["user"]

    async def _failed(_db, _user, _password, **_k):
        raise RuntimeError("the commit failed")

    monkeypatch.setattr(user_admin, "find_user", _find)
    monkeypatch.setattr(user_admin, "reset_password_from_terminal", _failed)
    world["answers"] = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1
    said = " ".join(r.output.split())
    assert "The password could not be reset (RuntimeError). Run the command again." in said


def test_a_failed_write_never_prints_the_new_hash_or_any_parameter(world, monkeypatch):
    """SQLAlchemy writes the statement and its parameters into the error's text: a failed
    write printed the new password's whole Argon2 hash and the seal to the terminal, and after
    a reset that hash is all that stands between a cracker and a sign-in. MUTATION: print the
    error's text again - red."""
    from sqlalchemy.exc import StatementError

    import vaf.auth.user_admin as user_admin

    fake_hash = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA"

    async def _failed(_db, _user, _password, **_k):
        raise StatementError("the write failed", "UPDATE local_users SET password_hash=?, seal=?",
                             (fake_hash, "v1:feedbeef"), RuntimeError("server closed"))

    monkeypatch.setattr(user_admin, "reset_password_from_terminal", _failed)
    world["answers"] = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1
    assert "(StatementError)" in r.output
    for leaked in (fake_hash, "argon2", "v1:feedbeef", "parameters", "password_hash", "UPDATE"):
        assert leaked not in r.output, leaked


def test_the_terminal_reset_sets_a_fresh_second_factor_and_reseals(monkeypatch):
    """On a real row (SQLite): a new hash, the second factor set up again, and a row changed
    outside VAF re-sealed under the trusted rewrite."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.dialects.postgresql import JSONB
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.orm import Session

    from vaf.auth import account_seal
    from vaf.auth.crypto import verify_password
    from vaf.auth.models import LocalUser, UserSession
    from vaf.auth.user_admin import apply_terminal_reset

    @compiles(JSONB, "sqlite")
    def _jsonb(_t, _c, **_kw):
        return "JSON"

    monkeypatch.setattr(account_seal, "_key_cache", b"k" * 32)
    monkeypatch.setattr(account_seal, "_enforced_cache", True)
    eng = create_engine("sqlite://")
    LocalUser.__table__.create(eng)
    UserSession.__table__.create(eng)
    with Session(eng) as s:
        s.add(LocalUser(username="alice", password_hash="old", role="admin",
                        totp_secret=b"s", totp_nonce=b"n", requires_2fa_setup=False))
        s.commit()
    with eng.begin() as conn:
        conn.execute(text("UPDATE local_users SET role = 'user'"))   # an outside change
    with Session(eng) as s:
        user = s.query(LocalUser).one()
        assert not account_seal.is_sealed(user)
        apply_terminal_reset(user, "new-password-123")
        with account_seal.trusted_rewrite():
            s.commit()
        assert verify_password(user.password_hash, "new-password-123")
        assert user.totp_secret is None and user.requires_2fa_setup is True
        assert account_seal.is_sealed(user)
    account_seal.reset_caches()
    _ = uuid


# -- an account changes its own password (Settings, Account) -----------------------

def _own_change(monkeypatch, user, caller_user_id=None):
    from fastapi import FastAPI, Request
    from starlette.testclient import TestClient

    import vaf.api.auth_routes as auth_routes
    import vaf.auth.rate_limit as rate_limit
    events = []

    class _Db:
        async def execute(self, *_a, **_k):
            # rowcount: the change also ends the account's other sessions (an UPDATE).
            return SimpleNamespace(scalar_one_or_none=lambda: user, rowcount=0,
                                   scalars=lambda: SimpleNamespace(all=lambda: []))

        async def commit(self):
            user.committed = True

    @contextlib.asynccontextmanager
    async def _get_db(*_a, **_k):
        yield _Db()

    monkeypatch.setattr(auth_routes, "get_auth_db", _get_db)
    # The real limiter, middleware and route both, counting what stays in its window (the
    # middleware counts a request before it runs and takes it back unless it failed).
    tracker = rate_limit._AttemptTracker()

    class _Counted:
        def __len__(self):
            return sum(len(v) for v in tracker._attempts.values())

    failures = _Counted()
    monkeypatch.setattr(rate_limit, "_tracker", tracker)
    import vaf.core.security_events as security_events
    monkeypatch.setattr(security_events, "log_security_event",
                        lambda kind, **kw: events.append((kind, kw.get("detail", ""))))
    app = FastAPI()

    @app.middleware("http")
    async def _as_caller(request: Request, call_next):
        if caller_user_id:
            request.state.user = {"user_id": caller_user_id}
        return await call_next(request)

    app.include_router(auth_routes.router)
    app.add_middleware(rate_limit.RateLimitMiddleware)
    return TestClient(app, raise_server_exceptions=False), events, failures


def _account(password="old-password-123", totp=False):
    from vaf.auth.crypto import encrypt_totp_secret, hash_password
    secret = nonce = None
    if totp:
        secret, nonce = encrypt_totp_secret(_TOTP_SECRET)
    return SimpleNamespace(id=uuid.uuid4(), username="bob", password_hash=hash_password(password),
                           role="user", totp_secret=secret, totp_nonce=nonce,
                           requires_2fa_setup=not totp, is_active=True, user_scope_id=uuid.uuid4(),
                           permissions={}, seal=None, committed=False)


def test_a_wrong_current_password_changes_nothing_and_counts_as_a_failed_login(monkeypatch):
    """Counted ONCE: the 401 is the rate limiter's to count (review finding: the route counted it
    a second time). MUTATION: drop the current-password check, or count it in the route - red."""
    import vaf.auth.crypto as crypto
    monkeypatch.setattr(crypto, "_get_jwt_secret", lambda: "x" * 48)
    user = _account()
    c, events, failures = _own_change(monkeypatch, user, caller_user_id=str(user.id))
    r = c.post("/api/auth/change-password", json={"current_password": "nope",
                                                  "new_password": "brand-new-password"})
    assert r.status_code == 401 and not user.committed
    assert len(failures) == 1 and events[0][0] == "login_failed"


def test_with_2fa_on_the_code_is_needed_too(monkeypatch):
    """A session left open on another screen must not be enough. MUTATION: skip the code - red."""
    import pyotp

    import vaf.auth.crypto as crypto
    monkeypatch.setattr(crypto, "_get_jwt_secret", lambda: "x" * 48)
    user = _account(totp=True)
    c, events, failures = _own_change(monkeypatch, user, caller_user_id=str(user.id))
    body = {"current_password": "old-password-123", "new_password": "brand-new-password"}
    assert c.post("/api/auth/change-password", json=dict(body, code="000000")).status_code == 400
    # A 400 the limiter does not see on its own: the route counts it. MUTATION: drop that - red.
    assert not user.committed and len(failures) == 1
    ok = c.post("/api/auth/change-password",
                json=dict(body, code=pyotp.TOTP(_TOTP_SECRET).now()))
    assert ok.status_code == 200 and user.committed
    from vaf.auth.crypto import verify_password
    assert verify_password(user.password_hash, "brand-new-password")
    assert ("password_changed", "changed by the account itself in Settings") in events


def test_every_refusal_of_the_own_change_is_said_in_the_readers_language():
    """The page maps each refusal code to a translated sentence and shows the server's English
    one for any code it does not know. Review finding: `twofa_unreadable` was missing. Every
    code the change can raise must be in the map, and every key it uses in the catalogue.
    MUTATION: drop a code from the map, or raise a new one in user_admin - red."""
    import inspect
    import json
    import re
    from pathlib import Path

    from vaf.auth import user_admin
    raised = set()
    for fn in (user_admin.change_own_password, user_admin.validate_password,
               user_admin.judged_new_password, user_admin._check_own_password,
               user_admin._own_row_for_change):
        raised |= set(re.findall(r'UserAdminError\(\s*"(\w+)"', inspect.getsource(fn)))
    assert {"wrong_password", "wrong_code", "backup_code_spent", "password_too_short"} <= raised   # the scan works

    root = Path(__file__).resolve().parents[1]
    shared = (root / "web/lib/ownChangeRefusal.ts").read_text(encoding="utf-8")
    section = (root / "web/components/settings/AccountSection.tsx").read_text(encoding="utf-8")
    known = (shared.split("const known", 1)[1].split("};", 1)[0]
             + section.split("useOwnChangeRefusal(t(", 1)[1].split("});", 1)[0])
    mapped = {code: (area or "account", key) for code, area, key
              in re.findall(r"(\w+): t(Auth)?\('(\w+)'", known)}
    assert raised <= set(mapped), sorted(raised - set(mapped))
    messages = json.loads((root / "web/messages/en.json").read_text(encoding="utf-8"))
    for area, key in mapped.values():
        assert key in messages[area.lower()], (area, key)



def test_the_reset_asks_the_running_service_to_close_open_connections(world):
    """The command ended the sessions in the database, but a socket is checked only at its
    handshake and only the service holds it: an intruder's open chat stayed until a restart
    while the command said every device was signed out. MUTATION: skip the call - red."""
    world["answers"] = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 0, r.output
    assert world["closed"] == ["11111111-0000-4000-8000-0000000000a1"]
    assert "Every device signed in to it is signed out" in " ".join(r.output.split())


def test_an_unconfirmed_close_is_said_plainly(world):
    """When the service does not confirm, the command does not claim it. MUTATION: print the
    success line whatever the answer - red."""
    world["answers"] = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    world["close_answer"] = "it answered 500"
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 0, r.output
    said = " ".join(r.output.split())
    assert "restart VAF" in said and "Every device signed in to it is signed out" not in said


def _loopback_server():
    """A stand-in for the running VAF on a free loopback port: records each request."""
    import http.server
    import threading

    seen = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


def test_the_close_goes_through_the_loopback_lane_and_no_proxy(monkeypatch):
    """The same lane as the other commands (internal_api_base), never through a proxy from the
    environment: with HTTP_PROXY set and no loopback exception, the call went to the proxy,
    failed like a VAF that is not running, and the command said every device was signed out.
    MUTATION: honour the environment again - red."""
    import os

    import vaf.core.parent_relay as parent_relay
    from vaf.cli.cmd import users as cmd
    server, seen = _loopback_server()
    try:
        monkeypatch.setattr(parent_relay, "internal_api_base",
                            lambda: f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
        monkeypatch.delenv("NO_PROXY", raising=False)
        if os.name != "nt":
            # Linux and macOS read both spellings as two variables; on Windows the
            # environment is case-insensitive and the upper-case lines above are both.
            monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
            monkeypatch.delenv("no_proxy", raising=False)
        assert cmd._close_open_connections("u1") is None
        assert seen == ["/api/users/u1/sign-out"]
    finally:
        server.shutdown()


def test_only_a_refused_connection_means_no_vaf_runs(monkeypatch):
    """A refused connection: nothing listens, nothing is open. A timeout, a TLS or a proxy
    failure: a VAF may run and hold the sockets, so the restart warning. MUTATION: treat
    every ConnectionError as not running - red."""
    import socket

    import requests

    import vaf.core.parent_relay as parent_relay
    from vaf.cli.cmd import users as cmd
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()
    monkeypatch.setattr(parent_relay, "internal_api_base", lambda: f"http://127.0.0.1:{free_port}")
    assert cmd._close_open_connections("u1") is None             # refused: really not running
    worded = requests.exceptions.ConnectionError("reset")
    worded.reason = "a reason that is only text"
    for error in (requests.exceptions.ProxyError("proxy"), requests.exceptions.SSLError("tls"),
                  requests.exceptions.ConnectTimeout("slow"), requests.exceptions.ReadTimeout("hung"),
                  worded):
        def _fail(self, *_a, _error=error, **_k):
            raise _error
        monkeypatch.setattr(requests.Session, "post", _fail)
        why = cmd._close_open_connections("u1")
        assert why and why.startswith("no answer:"), (error, why)


def test_the_close_reads_the_answer(monkeypatch):
    import requests

    from vaf.cli.cmd import users as cmd

    class _Answer:
        def __init__(self, code):
            self.status_code = code

    answers = [_Answer(200), _Answer(500)]
    monkeypatch.setattr(requests.Session, "post", lambda self, *a, **k: answers.pop(0))
    assert cmd._close_open_connections("u1") is None
    assert cmd._close_open_connections("u1") == "it answered 500"


# ── sessions, signing out and tokens for programs, against the real session store ───

def test_sessions_sign_out_and_token(monkeypatch):
    """`vaf users sessions` lists the live sessions, `sign-out` ends them and asks the running
    VAF to close the open chats, and `token` needs a person at the terminal and the proof
    before it mints anything. All output is ASCII. MUTATION: mint before the proof; print
    nothing for the token - red."""
    import re

    from auth_harness import Harness

    import vaf.cli.gate as gate
    from vaf.auth.crypto import hash_password
    h = Harness(monkeypatch)
    user_id, _ = h.add_user("alice", "alice-password-1", no_second_factor=True)
    a = h.sign_in(h.client("192.168.81.1"), "alice", "alice-password-1", None)
    b = h.sign_in(h.client("192.168.81.2"), "alice", "alice-password-1", None)
    closed = []
    monkeypatch.setattr(users_cmd, "_close_open_connections", lambda uid: closed.append(uid) or None)
    monkeypatch.setattr(gate, "require_admin_password", lambda **_k: True)

    r = _run(["sessions", "alice"])
    assert r.exit_code == 0, r.output
    assert "192.168.81.1" in r.output and "192.168.81.2" in r.output and "browser" in r.output
    assert r.output.isascii()
    # An 80-column terminal reads every line whole: the facts go on indented lines, the id last.
    lines = r.output.splitlines()
    assert all(len(line) <= 80 for line in lines), max(lines, key=len)
    heads = [i for i, line in enumerate(lines) if line.startswith("browser: ")]
    assert len(heads) == 2
    for i in heads:
        assert lines[i + 1].startswith("    192.168.81.") and lines[i + 3].startswith("    id ")
    assert _run(["sessions", "nobody"]).exit_code == 1

    def _probe(token):
        return h.client("192.168.81.9").get("/api/probe",
                                            headers={"Authorization": f"Bearer {token}"}).status_code

    r = _run(["sign-out", "alice"])
    assert r.exit_code == 0 and "2 session(s) of alice ended" in r.output, r.output
    assert closed == [user_id] and _probe(a) == 401 and _probe(b) == 401

    # The token: no terminal, then a wrong proof, then the right one.
    rows_before = len(h.sessions())
    monkeypatch.setattr(gate, "is_interactive", lambda: False)
    r = _run(["token", "alice", "--label", "backup"])
    assert r.exit_code == 1 and len(h.sessions()) == rows_before
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr("vaf.auth.owner_password.stored_hash", lambda: (hash_password("the-admin-password"), False))
    answers = ["guess-1", "guess-2", "guess-3"]
    monkeypatch.setattr(users_cmd.getpass, "getpass", lambda _p="": answers.pop(0))
    r = _run(["token", "alice", "--label", "backup"])
    assert r.exit_code == 1 and len(h.sessions()) == rows_before
    assert not h.kinds("program_token_created")
    answers[:] = ["the-admin-password"]
    r = _run(["token", "alice", "--label", "backup", "--days", "90"])
    assert r.exit_code == 0, r.output
    assert r.output.isascii()
    tokens = re.findall(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$", r.output, re.M)
    assert len(tokens) == 1
    me = h.client("192.168.81.3").get("/api/auth/me", headers={"Authorization": f"Bearer {tokens[0]}"})
    assert me.status_code == 200 and me.json()["username"] == "alice"
    created = h.kinds("program_token_created")
    assert len(created) == 1 and "admin password" in created[0]["detail"]
    assert "90 days" in created[0]["detail"] and tokens[0] not in str(created)
    assert _run(["token", "alice", "--label", "x", "--days", "14"]).exit_code == 1


def test_the_token_call_works_as_printed_and_never_over_plain_http(monkeypatch):
    """With TLS off no other machine reaches VAF, so no call to a network address is printed,
    only the one on this machine. With TLS on the call names a host the served certificate
    covers (the room invitation's choice), not an address a certificate of your own may not
    name; under VAF's own certificate curl gets the authority, never -k. MUTATION: the LAN
    address over http when TLS is off; the first address whatever the certificate names;
    no authority under VAF's own certificate - red."""
    import vaf.network.binding as binding
    import vaf.network.ssl_utils as ssl_utils

    monkeypatch.setattr(binding, "access_addresses", lambda: [SimpleNamespace(ip="192.168.81.5")])
    served = {"source": "none"}
    monkeypatch.setattr(ssl_utils, "served_certificate",
                        lambda cfg=None: SimpleNamespace(source=served["source"]))
    monkeypatch.setattr(ssl_utils, "ca_certificate_path", lambda: None)
    choice = {"host": None, "why": None}
    monkeypatch.setattr(ssl_utils, "room_host_choice",
                        lambda address, cfg=None: (choice["host"], choice["why"]))

    monkeypatch.setattr(binding, "resolve_lan_access_ports", lambda wait_for_proxy=False: (8001, 3000))
    lines = users_cmd._token_use_lines()
    assert not any("192.168.81.5" in line for line in lines), lines
    assert lines[-1] == ('On this machine: curl -H "Authorization: Bearer <token>" '
                         "http://127.0.0.1:8001/api/auth/me")
    assert "vaf server on" in lines[0]

    monkeypatch.setattr(binding, "resolve_lan_access_ports", lambda wait_for_proxy=False: (8443, 8001))
    served["source"] = "own"
    choice.update(host="vaf.example.lan", why=None)
    assert users_cmd._token_use_lines() == [
        'Use it as: curl -H "Authorization: Bearer <token>" https://vaf.example.lan:8443/api/auth/me']
    choice.update(host=None, why="the served certificate names www.example.org, but it is not "
                                 "the host's name")
    lines = users_cmd._token_use_lines()
    assert lines[0].startswith("Not to 192.168.81.5: the served certificate names www.example.org")
    assert lines[-1].endswith("https://<a name the certificate covers>:8443/api/auth/me")

    served["source"] = "automatic"
    choice.update(host="192.168.81.5", why=None)
    hint = "\n".join(users_cmd._token_use_lines())
    assert ("curl --cacert vaf-authority.pem -H \"Authorization: Bearer <token>\" "
            "https://192.168.81.5:8443/api/auth/me") in hint and "vaf server ca" in hint
    assert " -k " not in hint.replace("Not -k instead", "")


# ── the reset on a real store: the record is re-checked, the write is one ─────────────

@pytest.fixture
def store(monkeypatch):
    """The real account primitives on the in-memory store of tests/auth_harness.py (real rows,
    the real seal hook and key, real sessions); only the proof, the prompts and the call to
    the running VAF are faked. An answer may be a callable: it runs while that prompt waits."""
    import vaf.cli.gate as gate
    import vaf.core.recovery_kit as recovery_kit
    from auth_harness import Harness

    h = Harness(monkeypatch)
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    wrap = SimpleNamespace(exists=lambda: True)
    monkeypatch.setattr(recovery_kit, "recovery_wrap_path", lambda: wrap)
    monkeypatch.setattr(recovery_kit, "unwrap_with_secret",
                        lambda s: b"dek" if s == "the-real-key" else None)
    h.answers = []

    def _getpass(_p=""):
        answer = h.answers.pop(0)
        return answer() if callable(answer) else answer

    monkeypatch.setattr(users_cmd.getpass, "getpass", _getpass)
    monkeypatch.setattr(users_cmd, "_close_open_connections", lambda _uid: None)
    return h


def _alice_with_two_devices(h, role="user"):
    h.add_user("alice", "alice-password-1", role=role, no_second_factor=True)
    for ip in ("192.168.21.1", "192.168.21.2"):
        h.sign_in(h.client(ip), "alice", "alice-password-1", None)
    assert [s.is_active for s in h.sessions()] == [True, True]


def _outside(h, sql):
    """A write straight into the table, the way a process with the database password can."""
    from sqlalchemy import text
    with h.engine.begin() as conn:
        conn.execute(text(sql))


def _state(h):
    from vaf.auth import account_seal
    from vaf.auth.crypto import verify_password
    user = h.user("alice")
    return {"role": user.role, "sealed": account_seal.is_sealed(user),
            "new_password": verify_password(user.password_hash, "a-new-password-1"),
            "old_password": verify_password(user.password_hash, "alice-password-1"),
            "sessions": [s.is_active for s in h.sessions()]}


def _while_typing(h, sql):
    """The first new-password answer, given after an outside write landed during the prompt."""
    def _answer():
        _outside(h, sql)
        return "a-new-password-1"
    return _answer


def test_the_reset_on_a_real_store_sets_the_password_seals_and_ends_every_session(store):
    _alice_with_two_devices(store)
    store.answers = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 0, r.output
    assert _state(store) == {"role": "user", "sealed": True, "new_password": True,
                             "old_password": False, "sessions": [False, False]}


def test_a_role_changed_while_the_password_is_typed_is_not_sealed(store):
    """Measured on PostgreSQL before the re-check: `UPDATE local_users SET role='admin'` during
    the new-password prompt, and the reset re-sealed the row as it stood, so a `user` came out a
    sealed admin without the question ever being asked. MUTATION: drop the comparison with
    `seen` in reset_password_from_terminal - red."""
    _alice_with_two_devices(store)
    store.answers = ["the-real-key",
                     _while_typing(store, "UPDATE local_users SET role = 'admin'"),
                     "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1, r.output
    # Exactly this line, straight after the label: no generic "could not be reset" prefix.
    # MUTATION: drop the UserAdminError branch - red.
    assert ("Error The account record changed while you typed; nothing was changed. "
            "Run the command again.") in " ".join(r.output.split())
    assert "could not be reset" not in r.output
    assert _state(store) == {"role": "admin", "sealed": False, "new_password": False,
                             "old_password": True, "sessions": [True, True]}
    assert not [e for e in store.events if e[0] == "password_changed"]


def test_a_seal_broken_while_the_password_is_typed_resets_nothing(store):
    """Every sealed value the same, only the seal changed: the row no longer verifies and the
    reset must not re-establish it unseen. MUTATION: compare the sealed columns only, without
    the seal and its verdict - red."""
    _alice_with_two_devices(store)
    store.answers = ["the-real-key",
                     _while_typing(store, "UPDATE local_users SET seal = NULL"),
                     "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1, r.output
    state = _state(store)
    assert state["sealed"] is False and state["old_password"] and not state["new_password"]
    assert state["sessions"] == [True, True]


def test_a_confirmed_record_is_reset_only_as_it_was_confirmed(store):
    """A record changed outside VAF is reset when the person says yes to what they were shown,
    and refused when it changes again while they type. MUTATION: drop the comparison - the
    second half goes red."""
    _alice_with_two_devices(store)
    _outside(store, "UPDATE local_users SET role = 'admin'")
    store.answers = ["the-real-key",
                     _while_typing(store, "UPDATE local_users SET is_active = 0"),
                     "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"], input_text="y\n")
    assert r.exit_code == 1, r.output
    assert "changed while you typed" in " ".join(r.output.split())
    assert _state(store)["old_password"] is True

    _outside(store, "UPDATE local_users SET is_active = 1")
    store.answers = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"], input_text="y\n")
    assert r.exit_code == 0, r.output
    assert _state(store) == {"role": "admin", "sealed": True, "new_password": True,
                             "old_password": False, "sessions": [False, False]}


@pytest.fixture(params=[("Alice", "alice"), ("alice", "Alice")], ids=["capital first", "capital last"])
def twins(store, request, monkeypatch):
    """Two accounts from before that differ in capitals alone, each signed in once."""
    import vaf.cli.gate as gate
    monkeypatch.setattr(gate, "require_admin_password", lambda *_a, **_k: True)
    store.ids = {name: store.add_user(name, "a-password-1", no_second_factor=True)[0]
                 for name in request.param}
    for name in store.ids:
        store.sign_in(store.client("192.168.21.1"), name, "a-password-1", None)
    return store


def _of_twins(h):
    """Per account: the hash, and its sessions as (live, program)."""
    from sqlalchemy.orm import Session
    from vaf.auth.models import LocalUser
    with Session(h.engine) as s:
        hashes = {u.username: u.password_hash for u in s.query(LocalUser)}
    return {name: (hashes[name], sorted((s.is_active, s.device_info.get("device_type") == "program")
                                        for s in h.sessions() if str(s.user_id) == uid))
            for name, uid in h.ids.items()}


TWIN_COMMANDS = {
    "reset-password": ["--recovery-key"], "sessions": [], "sign-out": [],
    "token": ["--label", "x", "--recovery-key"], "delete": ["--recovery-key"]}


@pytest.mark.parametrize("command", TWIN_COMMANDS)
def test_a_command_acts_on_the_account_that_was_typed(twins, command):
    """MUTATION: take the first account that matches in small letters - red for every command that
    changes something."""
    before = _of_twins(twins)
    for name, other in (("alice", "Alice"), ("Alice", "alice")):
        kept = _of_twins(twins)[other]
        twins.answers = ["the-real-key", "a-new-password-1", "a-new-password-1"]
        r = _run([command, name, *TWIN_COMMANDS[command]], input_text="n\n")
        assert r.exit_code == 0, r.output
        assert _of_twins(twins)[other] == kept, "the other account was changed"
        if command in ("reset-password", "sign-out", "token"):
            assert _of_twins(twins)[name] != before[name]


@pytest.mark.parametrize("command", TWIN_COMMANDS)
def test_a_command_refuses_a_name_that_means_two_accounts(twins, command):
    """MUTATION: no `except UserAdminError` in the command - "could not be read" in front, red."""
    before = _of_twins(twins)
    twins.answers = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run([command, "ALICE", *TWIN_COMMANDS[command]], input_text="y\n")
    said = " ".join(r.output.split())
    assert r.exit_code == 1 and _of_twins(twins) == before
    assert ("Error More than one account matches this name: 'Alice', 'alice'. Type the name "
            "exactly as it is written here.") in said, said


@pytest.mark.parametrize("failing_commit", [1, 2])
def test_the_password_and_the_ended_sessions_are_one_write(store, monkeypatch, failing_commit):
    """Committed one after the other, a failure between the two left the password reset while
    the old sessions stayed active, and the command said nothing was reset. Whichever commit
    fails, the store ends up either fully reset or untouched. MUTATION: end the sessions with
    their own commit after the password's - the second case goes red."""
    import auth_harness
    from vaf.auth.user_admin import find_user, reset_password_from_terminal, terminal_reset_view

    _alice_with_two_devices(store)
    calls = {"n": 0}
    real_commit = auth_harness.AsyncSessionShim.commit

    async def _commit(self):
        calls["n"] += 1
        if calls["n"] == failing_commit:
            raise RuntimeError("the database went away")
        await real_commit(self)

    monkeypatch.setattr(auth_harness.AsyncSessionShim, "commit", _commit)

    async def _reset(db):
        user = await find_user(db, "alice")
        await reset_password_from_terminal(db, user, "a-new-password-1",
                                           seen=terminal_reset_view(user))

    try:
        store.run_db(_reset)
    except RuntimeError:
        pass
    state = _state(store)
    untouched = state["old_password"] and state["sessions"] == [True, True]
    reset = state["new_password"] and state["sessions"] == [False, False]
    assert untouched or reset, state
    assert untouched if failing_commit == 1 else reset


def test_the_reset_reads_the_row_again_instead_of_trusting_the_callers_object(store):
    """A caller may hand over an object loaded before the change. The reset re-reads the row
    (under FOR UPDATE on PostgreSQL) before it compares. MUTATION: drop the refresh - red."""
    from vaf.auth.user_admin import (UserAdminError, find_user, reset_password_from_terminal,
                                     terminal_reset_view)
    _alice_with_two_devices(store)

    async def _stale(db):
        user = await find_user(db, "alice")
        seen = terminal_reset_view(user)
        _outside(store, "UPDATE local_users SET role = 'admin'")
        with pytest.raises(UserAdminError) as refused:
            await reset_password_from_terminal(db, user, "a-new-password-1", seen=seen)
        return refused.value.code

    assert store.run_db(_stale) == "record_changed_meanwhile"
    state = _state(store)
    assert state["old_password"] and state["sessions"] == [True, True] and not state["sealed"]



def test_a_permission_coerced_while_typing_on_a_confirmed_record_is_refused(store):
    """Python's `==` calls `1` and `true` equal; the seal and the permission readers do not.
    Measured on PostgreSQL: a confirmed record with `confirmation_bypass: 1` (read as no
    bypass, `is True`) was set to `true` while the password was typed, and the reset sealed
    the bypass. The view compares the seal's canonical form. MUTATION: compare the raw values
    with `==` - red."""
    _alice_with_two_devices(store)
    _outside(store, """UPDATE local_users SET permissions = '{"confirmation_bypass": 1}'""")
    store.answers = ["the-real-key",
                     _while_typing(store, """UPDATE local_users SET permissions = '{"confirmation_bypass": true}'"""),
                     "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"], input_text="y\n")
    assert r.exit_code == 1, r.output
    assert "changed while you typed" in " ".join(r.output.split())
    state = _state(store)
    assert state["old_password"] and state["sessions"] == [True, True] and not state["sealed"]
    assert store.user("alice").permissions == {"confirmation_bypass": True}


def test_the_reset_locks_the_row_it_compares(store):
    """FOR UPDATE keeps another writer out between the comparison and the commit. SQLite
    renders no lock, so the statement the refresh sends is compiled for PostgreSQL here.
    MUTATION: refresh without `with_for_update` - red."""
    from sqlalchemy import event
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.orm import Session

    from vaf.auth.models import LocalUser
    _alice_with_two_devices(store)
    sent = []

    def _capture(state):
        if state.is_select and LocalUser.__table__ in state.statement.get_final_froms():
            sent.append(str(state.statement.compile(dialect=postgresql.dialect())))

    event.listen(Session, "do_orm_execute", _capture)
    try:
        store.answers = ["the-real-key", "a-new-password-1", "a-new-password-1"]
        r = _run(["reset-password", "alice", "--recovery-key"])
    finally:
        event.remove(Session, "do_orm_execute", _capture)
    assert r.exit_code == 0, r.output
    assert [s for s in sent if s.rstrip().endswith("FOR UPDATE")], sent


def test_an_account_deleted_just_before_the_write_is_named_as_gone(store, monkeypatch):
    """Deleted between the second lookup and the locked re-read: SQLAlchemy cannot refresh the
    row. The person hears that the account is gone and nothing was changed. MUTATION: let the
    refresh error through to the generic message - red."""
    import vaf.auth.user_admin as user_admin
    _alice_with_two_devices(store)
    real_find = user_admin.find_user
    calls = []

    async def _find_then_delete(db, name):
        user = await real_find(db, name)
        calls.append(name)
        if len(calls) == 2:
            _outside(store, "DELETE FROM local_users")
        return user

    monkeypatch.setattr(user_admin, "find_user", _find_then_delete)
    store.answers = ["the-real-key", "a-new-password-1", "a-new-password-1"]
    r = _run(["reset-password", "alice", "--recovery-key"])
    assert r.exit_code == 1, r.output
    said = " ".join(r.output.split())
    assert "No account named 'alice' any more, so nothing was changed." in said
    assert "could not be reset" not in said
    assert store.sessions() and all(s.is_active for s in store.sessions())


# ── deleting an account and kept data ────────────────────────────────────────

ALICE = "11111111-0000-4000-8000-0000000000a1"


@pytest.fixture
def ends(world, monkeypatch):
    """`world` with a service that answers what a test says, and the shared functions recorded."""
    import requests

    from vaf.auth import user_admin
    calls = {"http": [], "here": [], "answer": None, "kept": [
        {"id": "3f9a12c4e001", "name": "zoe", "at": "2026-12-30T10:00:00Z", "state": "kept", "left": [],
         "can_be_deleted": True, "name_only": False},
        {"id": "77b0d1a2e002", "name": "olga", "at": "2026-12-01T10:00:00Z", "state": "kept", "left": [],
         "can_be_deleted": False, "name_only": False}]}

    def _request(self, method, url, params=None, timeout=None):
        assert self.trust_env is False
        calls["http"].append((method, url.split("/api/")[1], dict(params or {})))
        if isinstance(calls["answer"], BaseException):
            raise calls["answer"]
        status, body = calls["answer"]
        return SimpleNamespace(status_code=status, json=lambda: body)

    async def _delete(_db, user, *, caller, delete_data, by):
        from vaf.core.config import get_local_admin_scope_id
        assert caller == (None, str(get_local_admin_scope_id()))
        calls["here"].append((user.username, delete_data))
        return {"data": "deleted" if delete_data else "kept", "left": [], "kept_id": "x"}

    async def _delete_kept(entry_id, *, name, by):
        calls["here"].append((entry_id, name))
        return {"data": "deleted", "left": []}

    async def _view():
        return calls["kept"]
    monkeypatch.setattr(requests.Session, "request", _request)
    monkeypatch.setattr(user_admin, "delete_account", _delete)
    monkeypatch.setattr(user_admin, "delete_kept_data", _delete_kept)
    monkeypatch.setattr(user_admin, "ended_accounts_view", _view)
    monkeypatch.setattr("vaf.cli.gate.require_admin_password", lambda: True)
    calls["refused"] = requests.exceptions.ConnectionError(
        "refused", ConnectionRefusedError(111, "refused"))
    calls["refused"].__cause__ = ConnectionRefusedError(111, "refused")
    calls["slow"] = requests.exceptions.ReadTimeout("slow")
    calls["hung"] = requests.exceptions.ConnectTimeout("hung")
    world["answers"] = ["the-real-key"]
    return calls


def _said(result):
    return " ".join(result.output.split())


@pytest.mark.parametrize("typed, args, wanted", [
    ("\ny\n", [], "keep"), ("1\ny\n", [], "keep"), ("x\n2\nalice\n", [], "delete"),
    ("alice\n", ["--delete-data"], "delete")])
def test_the_deletion_goes_through_the_running_vaf(ends, typed, args, wanted):
    """Enter keeps the data, and the name goes with a deletion for good. MUTATION: make 2 the
    default, or send no `data` or no `name` - red."""
    ends["answer"] = (200, {"data": "kept" if wanted == "keep" else "deleted", "left": []})
    r = _run(["delete", "alice", "--recovery-key", *args], input_text=typed)
    assert r.exit_code == 0, r.output
    assert ends["http"] == [("DELETE", f"users/{ALICE}", {
        "data": wanted, **({"name": "alice"} if wanted == "delete" else {})})] and ends["here"] == []
    assert ("kept" if wanted == "keep" else "deleted for good") in _said(r)
    assert r.output.isascii()


@pytest.mark.parametrize("typed, args", [
    ("1\nn\n", []), ("2\nbob\n", []), ("\n", ["--delete-data"]), ("", []),
    ("y\n", ["--delete-data"])])
def test_a_deletion_that_is_not_confirmed(ends, typed, args):
    """The name has to be typed for good, "yes" is not it. MUTATION: take any answer - red."""
    r = _run(["delete", "alice", "--recovery-key", *args], input_text=typed)
    assert r.exit_code == 0 and "Nothing was deleted" in _said(r)
    assert ends["http"] == [] and ends["here"] == []


def test_without_a_running_vaf_the_command_does_it(ends):
    """Only a refused connection means that. MUTATION: do nothing then - red."""
    ends["answer"] = ends["refused"]
    r = _run(["delete", "alice", "--recovery-key", "--delete-data"], input_text="alice\n")
    assert r.exit_code == 0, r.output
    assert ends["here"] == [("alice", True)]


@pytest.mark.parametrize("answer, text", [
    ("slow", "not known whether something was deleted"), ("hung", "Nothing was changed"),
    ((400, {"detail": "Cannot delete the last active admin account."}), "last active admin"),
    ((500, None), "not known whether something was deleted"),
    ((504, "<html>"), "not known whether something was deleted"),
    ((200, None), "not known whether something was deleted"),
    ((200, {"data": "kept"}), "not known whether something was deleted")])
def test_a_vaf_that_does_not_do_it(ends, answer, text):
    """A VAF that is slow is running: two processes must not both delete.
    A proxy's page and an answer without a report say nothing about it either.
    MUTATIONS: treat a timeout like a refused connection; take any 200 for a deletion; say
    "Nothing was changed" for an answer without a reason - red."""
    ends["answer"] = ends[answer] if isinstance(answer, str) else answer
    r = _run(["delete", "alice", "--recovery-key"], input_text="1\ny\n")
    assert r.exit_code == 1 and text in _said(r) and ends["here"] == []


def test_what_is_left_is_named(ends):
    ends["answer"] = (200, {"data": "partly_deleted", "left": [
        {"what": "the browser profile", "why": "Docker does not answer"}]})
    r = _run(["delete", "alice", "--recovery-key", "--delete-data"], input_text="alice\n")
    assert r.exit_code == 0 and "still there: the browser profile (Docker does not answer)" in _said(r)


@pytest.mark.parametrize("shared", [False, True])
def test_what_is_left_of_kept_data_is_tried_again(ends, shared):
    """MUTATION: say it only for a deletion for good, or for what another account uses - red."""
    row = {"what": "the passwords", "why": "locked", **({"shared": True} if shared else {})}
    ends["answer"] = (200, {"data": "kept", "left": [row]})
    r = _run(["delete", "alice", "--recovery-key"], input_text="1\ny\n")
    assert ("VAF tries again when it starts." in _said(r)) != shared


@pytest.mark.parametrize("args", [["delete", "alice"], ["delete-kept", "3f9a12c4"]])
@pytest.mark.parametrize("who", ["the agent", "a script", "a guess"])
def test_only_an_administrator_deletes(ends, world, monkeypatch, args, who):
    """MUTATION: take the terminal door instead of `_proof` - red."""
    import vaf.cli.gate as gate
    if who == "the agent":
        from vaf.core.processes import AGENT_COMMAND_ENV
        monkeypatch.setenv(AGENT_COMMAND_ENV, "1")
    elif who == "a script":
        monkeypatch.setattr(gate, "is_interactive", lambda: False)
    else:
        world["answers"] = ["guessed"]
    r = _run([*args, "--recovery-key"], input_text="2\nalice\n")
    assert r.exit_code == 1 and ends["http"] == [] and ends["here"] == []


def test_the_kept_list_and_its_deletion(ends, world, monkeypatch):
    """By the code the list shows, with the name typed; the machine owner's data is refused. The
    place in the list would be another account's as soon as one more is deleted.
    MUTATIONS: take a place in the list; take a code that fits two - red."""
    r = _run(["kept"])
    assert "3f9a12c4 zoe, deleted 2026-12-30 10:00, data kept" in _said(r)
    assert "77b0d1a2 olga" in _said(r)
    # A second "zoe", deleted after the list was read, stands above the one that was chosen.
    ends["kept"].insert(0, {**ends["kept"][0], "id": "aa00aa00e003"})
    ends["answer"] = (200, {"data": "deleted", "left": []})
    r = _run(["delete-kept", "3f9a12c4", "--recovery-key"], input_text="zoe\n")
    assert r.exit_code == 0, r.output
    assert ends["http"] == [("DELETE", "users/ended/3f9a12c4e001", {"name": "zoe"})]
    for number, text in (("77b0d1a2", "computer's owner"), ("1", "no entry"), ("3f9a", "no entry"),
                         ("bbbbbbbb", "no entry")):
        world["answers"] = ["the-real-key"]
        r = _run(["delete-kept", number, "--recovery-key"], input_text="olga\n")
        assert r.exit_code == 1 and text in _said(r)
    ends["answer"], world["answers"] = ends["refused"], ["the-real-key"]
    assert _run(["delete-kept", "3f9a12c4", "--recovery-key"], input_text="zoe\n").exit_code == 0
    assert len(ends["http"]) == 2 and ends["here"] == [("3f9a12c4e001", "zoe")]
    ends["kept"] = []
    assert "No data of deleted accounts" in _said(_run(["kept"]))


def test_two_ids_that_begin_alike_get_a_longer_code(ends, world):
    """MUTATION: always show eight signs - red."""
    ends["kept"][1].update(id="3f9a12c4e0f2", can_be_deleted=True)
    ends["answer"] = (200, {"data": "deleted", "left": []})
    said = _said(_run(["kept"]))
    assert "3f9a12c4e00 zoe" in said and "3f9a12c4e0f olga" in said
    world["answers"] = ["the-real-key"]
    assert "no entry" in _said(_run(["delete-kept", "3f9a12c4", "--recovery-key"]))
    world["answers"] = ["the-real-key"]
    assert _run(["delete-kept", "3f9a12c4e0f", "--recovery-key"], input_text="olga\n").exit_code == 0
    assert ends["http"] == [("DELETE", "users/ended/3f9a12c4e0f2", {"name": "olga"})]


def test_what_an_earlier_version_deleted_is_said_as_it_is(ends):
    """Only its name is known, so not everything is promised right before the last question.
    MUTATION: print both texts - red."""
    ends["kept"][0]["name_only"] = True
    said = _said(_run(["delete-kept", "3f9a12c4", "--recovery-key"], input_text="no\n"))
    assert "stored under its name" in said and "Everything the account stored" not in said


def test_the_kept_list_is_behind_the_terminal_door(ends, monkeypatch):
    """MUTATION: drop the door - red."""
    monkeypatch.setattr("vaf.cli.gate.require_admin_password", lambda: False)
    r = _run(["kept"])
    assert r.exit_code == 1 and "zoe" not in r.output


# ── which tools and workflows an account may use ──────────────────────────────────────

@pytest.fixture
def limits(store, monkeypatch):
    """`store` with one account and a VAF that runs (`serve`) or not; its route is the real one's
    answer, and what reached it is recorded."""
    import requests

    from vaf.auth import user_admin
    monkeypatch.setattr("vaf.cli.gate.require_admin_password", lambda: True)
    monkeypatch.setattr(users_cmd, "_known_tools", lambda: {"read_file", "write_file", "web_search", "bash"})
    monkeypatch.setattr(users_cmd, "_known_workflows", lambda: {"deep_research", "release_notes"})
    monkeypatch.setattr("vaf.core.mcp_registry.registered_server_names", lambda: ["files"])
    store.add_user("alice", "alice-password-1", no_second_factor=True)
    store.sent, store.answer, store.here = [], None, 0

    def _request(self, method, url, timeout=None, json=None):
        assert self.trust_env is False
        store.sent.append((method, url.split("/api/")[1], json))
        if isinstance(store.answer, tuple):
            status, body = store.answer
            return SimpleNamespace(status_code=status, json=lambda: body)
        if store.answer:
            raise store.answer
        raise requests.exceptions.ConnectionError("refused") from ConnectionRefusedError(111, "refused")
    monkeypatch.setattr(requests.Session, "request", _request)
    real = user_admin.set_allowed_lists

    async def _counted(*args):
        store.here += 1
        return await real(*args)
    monkeypatch.setattr(user_admin, "set_allowed_lists", _counted)

    def run(*args, answers=("the-real-key",)):
        store.answers = list(answers)
        changes = any(a.startswith("--") for a in args)
        return _run(["tools", "alice", *args, *(["--recovery-key"] if changes else [])])
    store.run = run
    return store


def _permissions(h):
    from vaf.auth import account_seal
    user = h.user("alice")
    assert account_seal.is_sealed(user)
    return {k: v for k, v in (user.permissions or {}).items() if k in ("tools", "workflows")}


@pytest.mark.parametrize("args, stored", [
    (["--only", "read_file, bash"], {"tools": ["read_file", "bash"]}),
    (["--only", "mcp_files_open"], {"tools": ["mcp_files_open"]}),
    (["--none"], {"tools": ["!none"]}),
    (["--no-limit"], {"tools": []}),
    (["--workflows-only", "deep_research"], {"workflows": ["deep_research"]}),
    (["--workflows-none"], {"workflows": ["!none"]}),
    (["--workflows-no-limit"], {"workflows": []}),
    (["--none", "--workflows-only", "deep_research"],
     {"tools": ["!none"], "workflows": ["deep_research"]}),
])
@pytest.mark.parametrize("running", [True, False])
def test_every_way_to_set_a_limit(limits, args, stored, running):
    """A running VAF gets it, and only without one the command writes the sealed row itself.
    MUTATION: write both ways - red."""
    limits.answer = (200, {"message": "User updated successfully"}) if running else None
    r = limits.run(*args)
    assert r.exit_code == 0, r.output
    user_id = str(limits.user("alice").id)
    assert limits.sent == [("PUT", f"users/{user_id}", stored)]
    assert limits.here == (0 if running else 1)
    assert _permissions(limits) == ({} if running else stored)
    assert r.output.isascii() and "alice may use:" in r.output


def test_tools_are_added_and_taken_away(limits):
    """Taking the last one away leaves nothing allowed, not everything. MUTATION: store `[]` for the
    last one - red."""
    assert limits.run("--only", "read_file,write_file").exit_code == 0
    assert limits.run("--allow", "bash", "--remove", "write_file").exit_code == 0
    assert _permissions(limits)["tools"] == ["bash", "read_file"]
    r = limits.run("--remove", "bash,read_file")
    assert _permissions(limits)["tools"] == ["!none"] and "tools: nothing" in r.output
    assert limits.run("--allow", "web_search").exit_code == 0
    assert _permissions(limits)["tools"] == ["web_search"]
    shown = limits.run()
    assert "tools: 1: web_search" in shown.output and "workflows: no limit" in shown.output


def test_an_account_without_a_limit_has_not_every_tool(limits):
    """The tools allowed only by name are named, from the tools themselves. MUTATIONS: leave them
    out of any of the texts; a typed list of them - red each."""
    from vaf.core.tool_contract import scan_tool_classes
    by_name = sorted({cls.name for _m, cls in scan_tool_classes() if cls and cls.account_opt_in})
    assert {"ssh", "ftp"} <= set(by_name)
    said = _said(limits.run())
    assert f"tools: no limit (all tools except those allowed only by name: {', '.join(by_name)})" in said
    assert "workflows: no limit" in said and "every tool" not in said
    assert f"only by name: {', '.join(by_name)}" in _said(limits.run("--no-limit"))


def test_allowing_such_a_tool_without_a_limit_says_it_is_not_allowed(limits, monkeypatch):
    """MUTATION: one sentence for every tool - red."""
    monkeypatch.setattr(users_cmd, "_known_tools", lambda: {"ssh", "bash"})
    said = _said(limits.run("--allow", "ssh,bash"))
    assert "this account does NOT have ssh." in said and "--only and every tool it should keep, ssh among them" in said
    assert "NOT have" not in _said(limits.run("--allow", "bash"))
    assert limits.sent == [] and "allowed only by name, like ssh" in _said(_run(["tools", "--help"]))


def test_a_long_list_breaks_between_names(limits):
    """MUTATION: print one line - red."""
    from vaf.auth import user_admin
    names = [f"mcp_files_tool-number_{i:02d}" for i in range(40)]
    limits.run_db(lambda db: user_admin.set_allowed_lists(
        db, limits.user("alice").id, lambda _p: {"tools": names}))
    lines = [line for line in limits.run().output.splitlines() if "mcp_files" in line]
    assert len(lines) > 5 and max(map(len, lines)) <= 78
    assert [n.strip(" ,") for line in lines for n in line.replace("tools: 40:", "").split(",") if n.strip(" ,")] == names


def test_lists_that_do_not_apply_are_headed_so(limits):
    """MUTATION: "alice may use" above them - red."""
    _outside(limits, "UPDATE local_users SET role = 'guest' WHERE username = 'alice'")
    said = _said(limits.run())
    assert "Stored lists (not in effect):" in said and "alice may use" not in said


def test_a_store_that_is_down_is_named_so(limits, monkeypatch):
    """MUTATION: point back at the same command - red."""
    from vaf.auth import user_admin

    async def down(*_a):
        raise OSError("refused")
    monkeypatch.setattr(user_admin, "find_user", down)
    said = _said(limits.run())
    assert "accounts cannot be read (OSError)" in said and "Start VAF" in said and "tools NAME" not in said


def test_a_running_vaf_hears_what_the_change_was_made_from(limits):
    """So it can refuse when somebody else changed the list since. MUTATION: send the new list
    alone - red."""
    assert limits.run("--only", "read_file,bash").exit_code == 0
    limits.sent.clear()
    limits.answer = (409, {"detail": "changed by somebody else in the meantime"})
    r = limits.run("--allow", "web_search")
    assert r.exit_code == 1 and "changed by somebody else" in _said(r)
    assert limits.sent[0][2] == {"tools": ["bash", "read_file", "web_search"],
                                 "expected_tools": ["read_file", "bash"]}
    assert _permissions(limits)["tools"] == ["read_file", "bash"]


def test_the_terminal_writes_the_same_security_event(limits):
    """Without a running VAF; a running one writes it itself, in its route. MUTATIONS: no call in
    set_allowed_lists; one in the command as well - red."""
    def said():
        return [e["detail"] for e in limits.kinds("account_tools_changed")]
    assert limits.run("--only", "read_file,bash").exit_code == 0
    assert limits.run("--only", "bash,read_file").exit_code == 0
    assert limits.run("--allow", "web_search", "--remove", "bash", "--workflows-none").exit_code == 0
    by = "by a terminal on this machine: "
    assert said() == [by + "tools limited to bash, read_file (no limit before)",
                      by + "tools removed bash, added web_search; "
                           "workflows limited to nothing (no limit before)"]
    assert {e["username"] for e in limits.kinds("account_tools_changed")} == {"alice"}
    limits.answer = (200, {"message": "User updated successfully"})
    assert limits.run("--none").exit_code == 0 and len(said()) == 2


def test_the_route_gives_back_nothing_that_was_taken_away(monkeypatch):
    """Two changes made from one look; any client may say what it looked at, and one that does not
    is served as ever. MUTATION: no check - red."""
    from auth_harness import Harness
    h = Harness(monkeypatch)
    h.add_user("alice", "alice-password-1", no_second_factor=True)
    client, url = h.client(None), f"/api/users/{h.user('alice').id}"

    def put(**body):
        return client.put(url, json=body).status_code

    def stored():
        return (h.user("alice").permissions or {}).get("tools")
    assert put(tools=["read_file", "bash"], expected_tools=[], expected_workflows=[]) == 200
    assert put(tools=["read_file"], expected_tools=["bash", "read_file"]) == 200
    answer = client.put(url, json={"tools": ["read_file", "bash", "web_search"], "expected_tools": ["read_file", "bash"],
                                   "is_active": False})
    assert answer.status_code == 409 and "Nothing was changed" in answer.json()["detail"]
    assert stored() == ["read_file"] and h.user("alice").is_active
    assert put(workflows=["x"], expected_workflows=["y"]) == 409
    assert put(tools=["bash"]) == 200 and stored() == ["bash"]


def test_a_tool_that_is_gone_can_be_taken_away(limits):
    """A name from an uploaded tool that was deleted since. MUTATION: refuse every unknown name - red."""
    from vaf.auth import user_admin
    limits.run_db(lambda db: user_admin.set_allowed_lists(
        db, limits.user("alice").id, lambda _p: {"tools": ["old_tool", "bash"]}))
    assert limits.run("--remove", "old_tool").exit_code == 0
    assert _permissions(limits)["tools"] == ["bash"]


@pytest.mark.parametrize("args, text", [
    (["--allow", "bash"], "Give it one with --only"), (["--remove", "bash"], "Give it one with --only"),
    (["--only", "read_fil"], "Did you mean read_file?"), (["--only", "xyzzy"], "no tool named 'xyzzy'"),
    (["--only", "mcp_other_open"], "no tool named"), (["--remove", "xyzzy"], "no tool named"),
    (["--workflows-only", "deep_reserch"], "Did you mean deep_research?"),
    (["--only", " , "], "names nothing"), (["--none", "--no-limit"], "Choose one"),
    (["--allow", "bash", "--only", "bash"], "Choose one"),
    (["--allow", "bash", "--remove", "bash"], "in --allow and in --remove"),
    (["--workflows-none", "--workflows-no-limit"], "Choose one")])
def test_what_cannot_be_meant_changes_nothing(limits, args, text):
    """MUTATION: accept an unknown name, or --allow without a limit - red."""
    r = limits.run(*args)
    assert r.exit_code == 1 and text in _said(r), r.output
    assert limits.sent == [] and limits.here == 0 and _permissions(limits) == {}


@pytest.mark.parametrize("who", ["the agent", "a script", "a guess"])
def test_only_a_person_with_the_proof_changes_a_limit(limits, monkeypatch, who):
    """MUTATION: skip `_proof` - red."""
    import vaf.cli.gate as gate
    if who == "the agent":
        from vaf.core.processes import AGENT_COMMAND_ENV
        monkeypatch.setenv(AGENT_COMMAND_ENV, "1")
    elif who == "a script":
        monkeypatch.setattr(gate, "is_interactive", lambda: False)
    r = limits.run("--only", "bash", answers=["guessed" if who == "a guess" else "the-real-key"])
    assert r.exit_code == 1 and limits.sent == [] and limits.here == 0 and _permissions(limits) == {}


def test_showing_is_behind_the_terminal_door(limits, monkeypatch):
    monkeypatch.setattr("vaf.cli.gate.require_admin_password", lambda: False)
    r = limits.run()
    assert r.exit_code == 1 and "no limit" not in r.output


@pytest.mark.parametrize("answer, text", [
    ((403, {"detail": "Only an admin can do this."}), "Only an admin"),
    ((500, None), "not known whether the change was stored"),
    ((200, {"data": "kept"}), "not known whether the change was stored"),
    ("slow", "not known whether the change was stored"), ("hung", "Nothing was changed")])
def test_a_vaf_that_refuses_is_not_gone_round(limits, answer, text):
    """MUTATION: write the row after any answer but a stored one - red."""
    import requests
    limits.answer = {"slow": requests.exceptions.ReadTimeout("x"),
                     "hung": requests.exceptions.ConnectTimeout("x")}.get(answer, answer) \
        if isinstance(answer, str) else answer
    r = limits.run("--only", "bash")
    assert r.exit_code == 1 and text in _said(r), r.output
    assert limits.here == 0 and _permissions(limits) == {}


@pytest.mark.parametrize("what", ["an administrator", "changed outside"])
def test_an_account_a_limit_does_not_fit(limits, what):
    """Refused before the running VAF is asked, and by the function that writes the row as well.
    MUTATION: drop either check - red."""
    from vaf.auth import user_admin
    if what == "an administrator":
        limits.add_user("carol", "carol-password-1", role="admin", no_second_factor=True)
        limits.answers = ["the-real-key"]
        r = _run(["tools", "carol", "--only", "bash", "--recovery-key"])
        user, text = limits.user("carol"), "may use every tool and workflow"
        assert text in _said(_run(["tools", "carol"]))
    else:
        _outside(limits, "UPDATE local_users SET role = 'guest' WHERE username = 'alice'")
        r, user, text = limits.run("--only", "bash"), limits.user("alice"), "changed outside VAF"
    assert r.exit_code == 1 and text in _said(r) and limits.sent == [] and limits.here == 0, r.output
    with pytest.raises(user_admin.UserAdminError):
        limits.run_db(lambda db: user_admin.set_allowed_lists(db, user.id, lambda _p: {"tools": ["bash"]}))


def test_an_unknown_account_has_no_limits(limits):
    limits.answers = ["the-real-key"]
    r = _run(["tools", "zoe", "--none", "--recovery-key"])
    assert r.exit_code == 1 and "No account named" in _said(r) and limits.sent == []


def test_the_names_a_limit_can_hold():
    """Every tool the main registry or the coding agent offers, without building an agent.
    MUTATION: leave the modules of `vaf.tools` out - red."""
    from vaf.tools.coder import CODER_ONLY_TOOL_NAMES
    known = users_cmd._known_tools()
    assert {*CODER_ONLY_TOOL_NAMES, "read_file", "host_bash", "ssh", "memory_save"} <= known
    assert "" not in known and users_cmd._known_workflows()


def test_a_running_vaf_stops_what_lost_its_right(monkeypatch):
    """The route the command uses is the one of the settings. MUTATION: no `stop` for a narrowed
    list - red."""
    import vaf
    from auth_harness import Harness
    h = Harness(monkeypatch)
    h.add_user("alice", "alice-password-1", no_second_factor=True)
    stopped = []
    monkeypatch.setitem(vars(vaf), "stop_account_work", stopped.append)
    user = h.user("alice")
    r = h.client(None).put(f"/api/users/{user.id}", json={"tools": ["!none"]})
    assert r.status_code == 200 and isinstance(r.json()["message"], str)
    assert stopped == [str(user.user_scope_id)]


def test_a_reset_disconnects_the_paired_apps_when_told_to(world, monkeypatch):
    """After the reset, and only then; a removal that fails is said and the reset stands.
    MUTATIONS: never call it; call it before the reset; say nothing about a failure - red."""
    from vaf.core.app_link import devices
    scope, told = world["user"].user_scope_id, []
    monkeypatch.setattr(devices, "count_by_account", lambda: {scope: 2})
    monkeypatch.setattr(users_cmd, "_disconnect_apps",
                        lambda uid, s: told.append((uid, s, len(world["resets"]))) or world.get("gone"))

    def reset(*options, text=""):
        world["answers"] = ["the-real-key", "a-new-password-1", "a-new-password-1"]
        world["resets"].clear()
        told.clear()
        r = _run(["reset-password", "alice", "--recovery-key", *options], text)
        assert r.exit_code == 0 and len(world["resets"]) == 1, r.output
        return " ".join(r.output.split())
    assert "Disconnect?" in reset(text="n\n") and told == []
    assert "Disconnect?" not in reset("--keep-apps") and told == []
    world["gone"] = 2
    assert "2 Veyllo Apps disconnected" in reset(text="y\n")
    assert told == [(world["user"].id, scope, 1)]
    world["gone"] = 0
    monkeypatch.setattr(devices, "count_by_account", lambda: {})
    assert "No Veyllo App is paired, so there is nothing to disconnect." in reset("--disconnect-apps")
    assert told == [(world["user"].id, scope, 1)]           # asked all the same
    assert "Veyllo App" not in reset()
    world["gone"] = None
    said = reset("--disconnect-apps")
    assert "still connected" in said and "vaf devices remove" in said and "New password set" in said
