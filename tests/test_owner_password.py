# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The terminal door's copy of the owner's password (vaf/auth/owner_password.py).

It follows the owner's account and no other, it is written after the account's own commit, and a
copy an earlier version stored still opens the door. Each test names the mutation it catches.
"""
import asyncio

import pytest

from auth_harness import Harness

from vaf.auth import owner_password

OWNER_SCOPE = "ab12cd34-0000-4000-8000-000000000001"


def _own(monkeypatch, scope):
    from vaf.core.config import Config
    real = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(lambda key, default=None: {
        "local_admin_username": "alice", "local_admin_scope_id": scope,
    }.get(key) or real(key, default)))


@pytest.fixture
def owner(monkeypatch):
    """A machine whose owner is `alice`; the copies written, instead of the keyring."""
    _own(monkeypatch, OWNER_SCOPE)
    copies = []
    monkeypatch.setattr("vaf.core.data_keyring.set_data_secret",
                        lambda key, value: copies.append((key, value)))
    return copies


@pytest.mark.parametrize("account, copied", [
    ({"username": "Alice"}, True),
    ({"username": "alice", "user_scope_id": OWNER_SCOPE}, True),
    ({"username": "renamed", "user_scope_id": OWNER_SCOPE}, True),
    ({"username": "bob", "user_scope_id": "ab12cd34-0000-4000-8000-000000000002"}, False),
    ({"username": "alice", "user_scope_id": "ab12cd34-0000-4000-8000-000000000002"}, False),
    ({"username": "bob"}, False),
])
def test_only_the_owners_hash_is_copied(owner, account, copied):
    """A second admin is another person, whatever the name says. MUTATION: copy any account's -
    red."""
    owner_password.mirror_if_owner("a hash", **account)
    assert owner == ([("admin_password_hash", "a hash")] if copied else [])


def test_a_keyring_that_fails_costs_nothing(owner, monkeypatch):
    """MUTATION: let the exception out of the mirror - red."""
    def _fails(*a):
        raise RuntimeError("no keyring")
    monkeypatch.setattr("vaf.core.data_keyring.set_data_secret", _fails)
    assert owner_password.mirror_if_owner("a hash", username="alice", temporary=True) is False


def test_the_caller_hears_whether_the_terminal_knows_the_password(owner, monkeypatch, caplog):
    """True, False when the key store refused (and the log says so), None for an account whose
    password the terminal does not ask for. MUTATION: answer None again - red."""
    assert owner_password.mirror_if_owner("a hash", username="alice") is True
    assert owner_password.mirror_if_owner("a hash", username="bob") is None

    def _fails(*a):
        raise RuntimeError("no keyring")
    monkeypatch.setattr("vaf.core.data_keyring.set_data_secret", _fails)
    with caplog.at_level("WARNING"):
        assert owner_password.mirror_if_owner("a hash", username="alice") is False
    assert "could not be stored" in caplog.text and "a hash" not in caplog.text


def test_a_copy_an_earlier_version_stored_opens_the_door(monkeypatch):
    """Stored under the literal key, read by the real door. MUTATION: rename `RING_KEY` - red."""
    from vaf.auth.crypto import hash_password
    from vaf.cli import gate
    from vaf.core.data_keyring import set_data_secret
    set_data_secret("admin_password_hash", hash_password("from before"))
    monkeypatch.setattr(gate, "_unlocked", False)
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr(gate.getpass, "getpass", lambda _p: "from before")
    assert gate.require_admin_password() is True
    monkeypatch.setattr(gate, "_unlocked", False)
    monkeypatch.setattr(gate.getpass, "getpass", lambda _p: "another")
    assert gate.require_admin_password() is False


def test_the_setup_door_reads_the_same_key(monkeypatch):
    """An installation from before the marker shows by its owner's hash that it had an admin.
    MUTATION: write the key's name out in account_seal again - red."""
    from vaf.auth import account_seal
    monkeypatch.setattr(owner_password, "RING_KEY", "the-one-name")
    held = {}
    monkeypatch.setattr("vaf.core.data_keyring.peek_data_secret", held.get)
    assert account_seal.admin_established() is False
    held["the-one-name"] = "a hash"
    assert account_seal.admin_established() is True


# ── after the commit ────────────────────────────────────────────────────────────────

def _admin_reset(h, user_id):
    from vaf.api.user_routes import reset_password
    asyncio.run(reset_password(user_id, admin={}))


def _own_change(h, user_id):
    async def _change():
        from vaf.api.user_routes import get_auth_db
        from vaf.auth.user_admin import change_own_password, find_user
        async with get_auth_db() as db:
            await change_own_password(db, await find_user(db, "alice"), "alice-password-1",
                                      "alice-password-2")
    asyncio.run(_change())


def _terminal_reset(h, user_id):
    async def _reset():
        from vaf.api.user_routes import get_auth_db
        from vaf.auth.user_admin import (find_user, reset_password_from_terminal,
                                         terminal_reset_view)
        async with get_auth_db() as db:
            user = await find_user(db, "alice")
            await reset_password_from_terminal(db, user, "alice-password-2",
                                               seen=terminal_reset_view(user))
    asyncio.run(_reset())


@pytest.mark.parametrize("change", [_admin_reset, _own_change, _terminal_reset],
                         ids=lambda f: f.__name__.lstrip("_"))
@pytest.mark.parametrize("fails", [True, False])
def test_the_copy_waits_for_the_commit(owner, monkeypatch, change, fails):
    """A commit that fails leaves the account with its old password, and the terminal too;
    otherwise the copy is the account's new hash. MUTATION: copy before the commit in one of the
    places - red."""
    from sqlalchemy.orm import Session

    import auth_harness
    from vaf.auth.models import LocalUser
    real_mirror = owner_password.mirror_admin_password_hash
    h = Harness(monkeypatch)                                # it silences the mirror
    monkeypatch.setattr(owner_password, "mirror_admin_password_hash", real_mirror)
    user_id, _ = h.add_user("alice", "alice-password-1", role="admin", no_second_factor=True)

    def _row():
        with Session(h.engine) as s:
            return s.query(LocalUser).filter_by(username="alice").one()
    before = _row().password_hash
    _own(monkeypatch, str(_row().user_scope_id))
    if fails:
        async def _commit(self):
            raise RuntimeError("the database went away")
        monkeypatch.setattr(auth_harness.AsyncSessionShim, "commit", _commit)
        with pytest.raises(Exception):
            change(h, user_id)
        assert owner == [] and _row().password_hash == before
        return
    change(h, user_id)
    assert [c for c in owner if c[0] != owner_password.TEMPORARY_KEY] == [
        ("admin_password_hash", _row().password_hash)]
    assert _row().password_hash != before
    # Another administrator's reset is marked as a temporary password, the owner's own are not.
    assert (owner_password.TEMPORARY_KEY in dict(owner)) == (change is _admin_reset)
