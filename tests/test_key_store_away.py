# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The key store cannot be read for a moment: every door that asks for a second factor says "try
again" and changes nothing. Only a key that WAS read and does not open the stored secret makes the
person set 2FA up again.

The real sign-in routes (tests/auth_harness.py) over the real key store (vaf/core/data_keyring.py)
in this test's own folder.
"""
import asyncio
import errno
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from auth_harness import PROXY_PEER, Harness, code_at
from vaf.auth import account_seal, crypto, rate_limit, second_factor, sign_in_state
from vaf.auth.models import LocalUser
from vaf.core import data_keyring, secure_store

PASSWORD, NEW = "alice-password-1", "alice-password-2"
_REAL = (crypto._get_jwt_secret, account_seal.same_key_store)      # the harness replaces them


def _opened_anew(monkeypatch):
    """This test's own store (tests/conftest.py) without the key a running process remembers."""
    monkeypatch.setattr(data_keyring, "_store",
                        secure_store.SecureBlobStore("data_keys", data_keyring._ring().enc_path))


def _just_started(monkeypatch):
    """Nothing read yet, as in a process that has just started."""
    monkeypatch.setattr(account_seal, "_key_cache", None)
    monkeypatch.setattr(sign_in_state, "_key_cache", None)
    _opened_anew(monkeypatch)


@pytest.fixture
def h(monkeypatch):
    from vaf.api import auth_routes
    from vaf.api.app_link_routes import router as app_link
    h = Harness(monkeypatch)
    monkeypatch.setattr(crypto, "_get_jwt_secret", _REAL[0])
    monkeypatch.setattr(account_seal, "same_key_store", _REAL[1])
    _just_started(monkeypatch)
    data_keyring.set_data_secret(account_seal._ADOPTED, "1")
    monkeypatch.setattr(auth_routes, "get_local_admin_username", lambda: "alice")
    _id, h.secret = h.add_user("alice", PASSWORD, role="admin", totp=True)
    app = h.app()
    app.include_router(app_link)
    h.c = TestClient(app, client=PROXY_PEER)        # the machine itself: no token to read first
    yield h
    for path in (data_keyring._ring().enc_path, secure_store._kek_file_path()):
        if os.path.exists(f"{path}.away"):          # a test that failed leaves the next one its store
            os.replace(f"{path}.away", path)


def _step(h):
    return h.login(h.c, "alice", PASSWORD).json()["temp_token"]


def _change(h, change):
    with Session(h.engine) as s:
        user = s.query(LocalUser).one()
        done = change(user)
        s.commit()
        return done


def _own(path, **body):
    """A change in Settings, confirmed with the app's code."""
    return lambda h: lambda: h.c.post(path, json={**body, "code": code_at(h.secret)})


def _login(h):
    return lambda: h.login(h.c, "alice", PASSWORD)


def _with_the_app(h):
    step = _step(h)
    return lambda: h.verify(h.c, step, code_at(h.secret), backup_codes=True)


def _with_a_backup_code(h):
    sign_in_state.load_key()
    code, step = _change(h, sign_in_state.make_codes)[0], _step(h)
    return lambda: h.verify(h.c, step, code)


def _set_up(h):
    _change(h, sign_in_state.forget_second_factor)
    step = _step(h)
    return lambda: h.c.post("/api/auth/setup-2fa", headers={"Authorization": f"Bearer {step}"})


def _choose(h):
    _change(h, lambda user: sign_in_state.set_must_change(user, True))
    said = h.verify(h.c, _step(h), code_at(h.secret, -1)).json()
    assert said["code"] == "password_change_required", said
    return lambda: h.c.post("/api/auth/choose-password",
                            json={"temp_token": said["temp_token"], "new_password": NEW})


DOORS = {
    "login": _login, "verify-2fa, app": _with_the_app, "verify-2fa, backup code": _with_a_backup_code,
    "setup-2fa": _set_up, "choose-password": _choose,
    "change-password": _own("/api/auth/change-password", current_password=PASSWORD, new_password=NEW),
    "tokens": _own("/api/auth/tokens", name="script", days=7),
    "backup-codes": _own("/api/auth/backup-codes"),
    "second-factor/replace": _own("/api/auth/second-factor/replace", current_password=PASSWORD),
    "Veyllo App pairing": _own("/api/app-link/pairing-window"),
}


def _file_away(monkeypatch):
    path = data_keyring._ring().enc_path
    os.replace(path, f"{path}.away")
    return lambda: os.replace(f"{path}.away", path)


def _machine_key_away(monkeypatch):
    path = secure_store._kek_file_path()
    os.replace(path, f"{path}.away")
    _opened_anew(monkeypatch)
    return lambda: os.replace(f"{path}.away", path)


def _no_descriptor(monkeypatch):
    real = secure_store.read_past_a_writer

    def _none_left(*_a, **_k):
        raise OSError(errno.EMFILE, "Too many open files")
    monkeypatch.setattr(secure_store, "read_past_a_writer", _none_left)
    return lambda: monkeypatch.setattr(secure_store, "read_past_a_writer", real)


AWAY = {"file away": _file_away, "machine key away": _machine_key_away, "no descriptor": _no_descriptor}


def _row(h):
    with h.engine.connect() as conn:
        return conn.execute(text("SELECT * FROM local_users")).all()


def _counted():
    return [k for t in Harness._trackers(rate_limit) for k, v in t._attempts.items() if v]


def _put_off(h, ask):
    """`ask` hears 503, and neither the account nor a count changed."""
    before, counted, events = _row(h), _counted(), len(h.events)
    r = ask()
    assert r.status_code == 503 and r.json()["code"] == "keys_unavailable", r.text
    assert int(r.headers["retry-after"]) > 0
    assert _row(h) == before
    assert _counted() == counted and h.events[events:] == []


@pytest.mark.parametrize("started", ["running", "just started"])
@pytest.mark.parametrize("away", sorted(AWAY))
@pytest.mark.parametrize("door", sorted(DOORS))
def test_a_key_store_that_is_away_changes_nothing(h, monkeypatch, door, away, started):
    """Afterwards the same request goes through, so the code was not spent. MUTATIONS: take a key
    that cannot be read for a secret that cannot be opened; drop `need_keys` from a door - red."""
    ask = DOORS[door](h)
    if started == "just started":
        _just_started(monkeypatch)
    back = AWAY[away](monkeypatch)
    _put_off(h, ask)
    back()
    r = ask()
    assert r.status_code in (200, 201), r.text


@pytest.mark.parametrize("door", ["login", "change-password", "tokens"])
def test_nor_when_it_goes_after_the_first_look(h, monkeypatch, door):
    """The keys could be read before the row was locked, and not any more when the secret is opened.
    MUTATION: answer None from `stored_secret` for `KeyStoreUnavailable` - red."""
    ask = DOORS[door](h)
    monkeypatch.setattr(second_factor, "need_keys", lambda **_k: None)
    back = _file_away(monkeypatch)
    _put_off(h, ask)
    back()
    assert ask().status_code in (200, 201)


@pytest.mark.parametrize("door, holder, key", [("backup-codes", sign_in_state, sign_in_state.KEY_NAME),
                                               ("tokens", account_seal, account_seal._KEY_NAME)],
                         ids=["backup-codes", "tokens"])
def test_one_key_that_cannot_be_read_is_enough(h, monkeypatch, door, holder, key):
    """The app's secret opens, and what comes after the code needs the other key. MUTATIONS: let
    `/backup-codes` not ask for the key of the codes; drop `need_keys` from
    `own_second_factor_refusal` - red: the code is used up."""
    ask, real = DOORS[door](h), data_keyring.get_data_key

    def _one_missing(name, *a, **k):
        if name == key:
            raise OSError(errno.EIO, "Input/output error")
        return real(name, *a, **k)
    monkeypatch.setattr(holder, "_key_cache", None)
    monkeypatch.setattr(data_keyring, "get_data_key", _one_missing)
    _put_off(h, ask)
    monkeypatch.setattr(data_keyring, "get_data_key", real)
    assert ask().status_code in (200, 201)


@pytest.mark.parametrize("started", ["running", "just started"])
def test_an_administrators_confirmation_is_put_off_too(h, monkeypatch, started):
    """MUTATIONS: let `verify_admin_totp` turn it into a 400, or not ask `need_keys`; a router
    without `KeysRoute` - red."""
    from vaf.api import app_link_routes, auth_routes, network_routes, security_routes
    from vaf.auth.keys_answer import KeysRoute
    me = {"user_id": str(h.user("alice").id)}
    if started == "just started":
        _just_started(monkeypatch)
    back = _file_away(monkeypatch)
    with pytest.raises(crypto.KeyStoreUnavailable):
        asyncio.run(security_routes.verify_admin_totp(me, code_at(h.secret)))
    assert _counted() == [] and h.events == []
    back()
    asyncio.run(security_routes.verify_admin_totp(me, code_at(h.secret)))
    for module in (app_link_routes, auth_routes, network_routes, security_routes):
        assert module.router.route_class is KeysRoute, module.__name__


def test_a_device_keeps_its_cookie(h, monkeypatch):
    """The sign-in check in front of the routes reads the same key. MUTATION: call the token
    invalid there - red: 401, and the cookie is deleted."""
    c = h.client("192.168.1.60", app=h.c.app)
    h.sign_in(c, "alice", PASSWORD, h.secret)
    back = _file_away(monkeypatch)
    _put_off(h, lambda: c.get("/api/auth/second-factor"))
    assert c.cookies.get("vaf_token")
    back()
    assert c.get("/api/auth/second-factor").status_code == 200


def test_another_store_in_its_place_clears_nothing_either(h, monkeypatch):
    """The folder came back empty and VAF made new keys in it: under those no stored secret opens.
    The seal key this process uses is not in that store. MUTATION: leave out `same_key_store` - red."""
    ring, marker = data_keyring._ring().enc_path, data_keyring._established_marker()
    os.replace(ring, f"{ring}.away")
    marker.unlink()
    data_keyring.get_data_secret("local_network_jwt_secret")
    assert ring.exists()
    _put_off(h, _login(h))
    os.replace(f"{ring}.away", ring)
    assert h.login(h.c, "alice", PASSWORD).json()["needs_2fa_setup"] is False


@pytest.mark.parametrize("door", ["login", "verify-2fa"])
def test_a_key_that_really_changed_still_leads_to_a_new_set_up(h, monkeypatch, door):
    """MUTATION: put the repair off as well - red."""
    step = _step(h)
    if door == "login":
        data_keyring.set_data_secret("local_network_jwt_secret", "another secret " * 4)
        assert h.login(h.c, "alice", PASSWORD).json()["needs_2fa_setup"] is True
    else:
        # The same change between the two steps: the step's token is signed anew for it.
        claims = crypto.open_token(step)
        data_keyring.set_data_secret("local_network_jwt_secret", "another secret " * 4)
        import jwt
        step = jwt.encode(claims, crypto.get_jwt_secret(), algorithm="HS256")
        assert h.verify(h.c, step, code_at(h.secret)).status_code == 400
    assert not sign_in_state.factor_is_set_up(h.user("alice"))
