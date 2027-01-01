# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A password somebody else set is replaced before the first session.

The real sign-in routes behind the real middleware (tests/auth_harness.py), the real page gate and
the real `/ws`. Until the person has chosen, there is no session at all, so nothing has to be closed
route by route. Two requests at once are in tests/test_account_row_lock.py.
"""
import pytest

from auth_harness import JWT_SECRET, Harness, code_at
from vaf.auth import owner_password, sign_in_state
from vaf.auth.crypto import verify_password

OLD, NEW = "alice-password-1", "alice-password-2"


@pytest.fixture
def h(monkeypatch):
    return Harness(monkeypatch)


def _reset(h, name="alice"):
    """An administrator at the machine resets the password; the temporary one."""
    r = h.client(None).post(f"/api/users/{h.user(name).id}/reset-password")
    assert r.status_code == 200, r.text
    return r.json()["temporary_password"]


def _asked(r):
    """The answer asks for a password of one's own and opened nothing; its token."""
    assert (r.status_code, r.json()["code"]) == (403, "password_change_required"), r.text
    assert "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store"
    return r.json()["temp_token"]


def _choose(c, token, password=NEW, **more):
    return c.post("/api/auth/choose-password", json={"temp_token": token, "new_password": password, **more})


def _live(h):
    return [s for s in h.sessions() if s.is_active]


@pytest.mark.parametrize("totp", [False, True], ids=["password alone", "with 2FA"])
def test_after_a_reset_the_person_chooses_before_there_is_a_session(h, totp):
    """And is then signed in, the mark is gone and the next sign-in asks nothing. MUTATIONS: open
    the session before asking the mark; do not set the mark in `reset_password`; do not clear it -
    red."""
    _id, secret = h.add_user("alice", OLD, totp=totp, no_second_factor=not totp)
    temporary = _reset(h)
    c = h.client()
    r = h.login(c, "alice", temporary)
    if totp:
        r = h.verify(c, r.json()["temp_token"], code_at(secret), backup_codes=True)
    token = _asked(r)
    assert _live(h) == [] and c.get("/api/auth/me").status_code == 401
    r = _choose(c, token, backup_codes=True)
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert c.cookies.get("vaf_token") and c.get("/api/auth/me").json()["username"] == "alice"
    # The codes come after this step, and only for somebody who came with the app's code.
    assert len(r.json().get("backup_codes", [])) == (10 if totp else 0)
    assert verify_password(h.user("alice").password_hash, NEW)
    assert [e["detail"] for e in h.kinds("password_changed")][-1] == "chosen at the sign-in"
    again = h.login(h.client(), "alice", NEW)
    assert again.status_code == 200 and again.json().get("requires_2fa", False) is totp


def test_a_backup_code_leads_to_the_step_and_to_no_new_codes(h):
    """MUTATION: say `app_code` for every code - red."""
    _id, secret = h.add_user("alice", OLD, totp=True)
    c = h.client()
    codes = h.verify(c, h.login(c, "alice", OLD).json()["temp_token"], code_at(secret),
                     backup_codes=True).json()["backup_codes"]
    temporary = _reset(h)
    from sqlalchemy.orm import Session
    from vaf.auth.models import LocalUser
    with Session(h.engine) as s:            # one left, so the step uses the last
        user = s.query(LocalUser).one()
        for code in codes[1:]:
            assert sign_in_state.use_code(user, code) is None
        s.commit()
    fresh = h.client("192.168.1.70")
    r = h.verify(fresh, h.login(fresh, "alice", temporary).json()["temp_token"], codes[0], backup_codes=True)
    assert _choose(fresh, _asked(r), backup_codes=True).json() == {"ok": True}


@pytest.mark.parametrize("given", ["a-typed-password-1", ""], ids=["typed", "generated"])
def test_an_account_an_administrator_creates_chooses_too(h, monkeypatch, given):
    """The list and the single view say so until then. MUTATION: create without the mark - red."""
    from vaf.auth import user_admin
    monkeypatch.setattr(user_admin, "_prepare_user_home", lambda *_a, **_k: None)
    r = h.client(None).post("/api/users", json={"username": "bob", "password": given, "role": "user"})
    assert r.status_code in (200, 201), r.text
    password = given or r.json()["temporary_password"]
    desk, user = h.client(None), h.user("bob")
    assert sign_in_state.must_change(user)
    assert desk.get(f"/api/users/{user.id}").json()["must_change_password"] is True
    assert [u["must_change_password"] for u in desk.get("/api/users").json()] == [True]
    c = h.client()
    step = h.login(c, "bob", password).json()["temp_token"]
    secret = c.post("/api/auth/setup-2fa", headers={"Authorization": f"Bearer {step}"}).json()["secret"]
    token = _asked(h.verify(c, step, code_at(secret)))
    assert _choose(c, token).status_code == 200
    assert desk.get(f"/api/users/{user.id}").json()["must_change_password"] is False


def test_the_first_administrator_and_an_own_change_have_nothing_due(h):
    """MUTATION: set the mark in `create_local_user` by default - red."""
    from vaf.auth import user_admin
    import inspect
    assert inspect.signature(user_admin.create_local_user).parameters["must_change_password"].default is False
    h.add_user("alice", OLD, no_second_factor=True)
    _reset(h)

    async def _own(db):
        user = await user_admin.find_user(db, "alice")
        user.password_hash = h_hash
        sign_in_state.set_must_change(user, True)
        await db.commit()
        await user_admin.change_own_password(db, user, OLD, NEW)
    from vaf.auth.crypto import hash_password
    h_hash = hash_password(OLD)
    h.run_db(_own)
    assert not sign_in_state.must_change(h.user("alice"))


# ── what the token of the step opens ──────────────────────────────────────────

@pytest.fixture
def due(h):
    """alice after a reset, with the token of the step; (harness, token, temporary password)."""
    h.add_user("alice", OLD, no_second_factor=True)
    temporary = _reset(h)
    return h, _asked(h.login(h.client(), "alice", temporary)), temporary


@pytest.mark.parametrize("as_cookie", [True, False], ids=["cookie", "bearer"])
def test_the_token_of_the_step_opens_no_route(due, as_cookie):
    """MUTATION: say that its second factor is done - red."""
    h, token, _temporary = due
    c = h.client()
    headers = {} if as_cookie else {"Authorization": f"Bearer {token}"}
    if as_cookie:
        c.cookies.set("vaf_token", token)
    for method, path in (("GET", "/api/auth/me"), ("GET", "/api/probe"), ("GET", "/api/users"),
                         ("GET", "/api/auth/sessions"), ("POST", "/api/auth/setup-2fa"),
                         ("POST", "/api/auth/change-password"), ("POST", "/api/auth/backup-codes")):
        r = c.request(method, path, headers=headers, **({"json": {}} if method == "POST" else {}))
        assert r.status_code in (401, 403), (path, r.status_code, r.text)
    assert h.verify(c, token, "123456").json()["code"] == "sign_in_expired"
    assert _live(h) == []


def test_it_opens_no_page(due):
    import asyncio

    from starlette.requests import Request
    from vaf.harness import ui_bundle
    _h, token, _temporary = due
    request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"",
                       "client": ("192.168.1.50", 1), "server": ("vaf", 80), "scheme": "http",
                       "headers": [(b"cookie", f"vaf_token={token}".encode())]})
    assert asyncio.run(ui_bundle._session_valid(request)) == (False, True)


def test_it_names_nobody_at_the_room_socket(due, monkeypatch):
    import vaf.auth.crypto as crypto
    from vaf.core.a2a.wire import HandshakeRefused, resolve_account
    _h, token, _temporary = due
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: JWT_SECRET)
    with pytest.raises(HandshakeRefused):
        resolve_account(token, client_ip="192.168.1.50")


@pytest.mark.parametrize("network", [True, False], ids=["network", "this machine only"])
def test_it_opens_no_socket(due, monkeypatch, network):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    import vaf.auth.crypto as crypto
    from server_app import shared_app
    from vaf.core.config import Config
    from vaf.harness.web_server import manager
    _h, token, _temporary = due
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: JWT_SECRET)
    real = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: network if key == "local_network_enabled" else real(key, default)))
    opened = []

    async def _connect(ws, hello=None):
        opened.append(ws)
        raise RuntimeError("opened")
    monkeypatch.setattr(manager, "connect", _connect)
    c = TestClient(shared_app(), client=("192.168.1.50", 40000) if network else ("127.0.0.1", 40000))
    c.cookies.set("vaf_token", token)
    with pytest.raises(WebSocketDisconnect) as refused:
        with c.websocket_connect(f"/ws?token={token}") as socket:
            socket.receive_json()
    assert refused.value.code in (4001, 4003) and opened == []


# ── what the step takes ───────────────────────────────────────────────────────

def test_the_token_of_the_password_alone_chooses_nothing(h):
    """It is handed out before the second factor. MUTATION: do not ask for the `step` claim - red."""
    h.add_user("alice", OLD, totp=True)
    temporary = _reset(h)
    c = h.client()
    step = h.login(c, "alice", temporary).json()["temp_token"]
    before = h.user("alice").password_hash
    for token in (step, "not a token", ""):
        r = _choose(c, token)
        assert (r.status_code, r.json()["code"]) == (401, "sign_in_expired"), r.text
    assert h.user("alice").password_hash == before


def test_the_token_counts_once_and_not_after_another_reset(due):
    """MUTATION: drop the comparison with the password - red."""
    h, token, _temporary = due
    c = h.client()
    _reset(h)
    assert _choose(c, token).json()["code"] == "sign_in_expired"
    token = _asked(h.login(c, "alice", _reset(h)))
    assert _choose(c, token).status_code == 200
    before = h.user("alice").password_hash
    assert _choose(h.client("192.168.1.80"), token, "alice-password-3").json()["code"] == "sign_in_expired"
    assert h.user("alice").password_hash == before


def test_a_reset_of_the_second_factor_ends_the_step_too(h):
    """MUTATION: leave the second factor out of the token - red."""
    _id, secret = h.add_user("alice", OLD, totp=True)
    temporary, c = _reset(h), h.client()
    token = _asked(h.verify(c, h.login(c, "alice", temporary).json()["temp_token"], code_at(secret)))
    h.client(None).post(f"/api/users/{h.user('alice').id}/reset-2fa")
    assert _choose(c, token).json()["code"] == "sign_in_expired"


def test_the_new_password_passes_the_rule_and_is_not_the_temporary_one(due):
    """A refusal keeps the step open. MUTATION: accept the same password again - red."""
    h, token, temporary = due
    c = h.client()
    for password, code in ((temporary, "same_password"), ("short", "password_too_short"),
                           ("password1234", "password_common")):
        r = _choose(c, token, password)
        assert (r.status_code, r.json()["code"]) == (400, code), r.text
    assert sign_in_state.must_change(h.user("alice")) and _live(h) == []
    assert _choose(c, token).status_code == 200


def test_a_token_from_after_the_sign_in_does_not_lead_to_the_step(h):
    """It was made without the account's password (a token for programs). It sets up no second factor
    either while the password is due. MUTATION: ask `/verify-2fa` for the mark only after the code -
    red."""
    from vaf.auth import sessions, user_admin
    h.add_user("alice", OLD)

    async def _token(db):
        user = await user_admin.find_user(db, "alice")
        sign_in_state.set_must_change(user, True)
        await db.commit()
        return (await sessions.mint_program_token(db, user, name="backup job", days=7))[0]
    token, c = h.run_db(_token), h.client()
    secret = c.post("/api/auth/setup-2fa", headers={"Authorization": f"Bearer {token}"}).json()["secret"]
    r = h.verify(c, token, code_at(secret))
    assert (r.status_code, r.json()["code"]) == (401, "sign_in_expired"), r.text
    assert "temp_token" not in r.json() and h.user("alice").requires_2fa_setup is True


def test_a_deactivated_account_chooses_nothing(due):
    """MUTATION: leave the active flag out of the question - red."""
    h, token, _temporary = due
    assert h.client(None).put(f"/api/users/{h.user('alice').id}", json={"is_active": False}).status_code == 200
    before = h.user("alice").password_hash
    assert _choose(h.client(), token).json()["code"] == "sign_in_expired"
    assert h.user("alice").password_hash == before and _live(h) == []


def test_no_database_session_is_open_while_the_passwords_are_hashed(due, monkeypatch):
    """Two workers hash, so a burst would hold a connection each. MUTATION: judge the password inside
    the first session - red."""
    import contextlib

    import vaf.auth.database as database
    from vaf.auth import user_admin
    h, token, _temporary = due
    store, judged, open_now, seen = database._store, user_admin.judged_new_password, [], []

    @contextlib.asynccontextmanager
    async def _counted():
        async with store() as db:
            open_now.append(1)
            try:
                yield db
            finally:
                open_now.pop()

    async def _judge(*a):
        seen.append(len(open_now))
        return await judged(*a)
    monkeypatch.setattr(database, "_store", _counted)
    monkeypatch.setattr(user_admin, "judged_new_password", _judge)
    assert _choose(h.client(), token).status_code == 200
    assert seen == [0]


def test_guessing_tokens_is_held_by_the_address_window(h):
    """MUTATION: leave the path out of `_RATE_LIMITED_PATHS` - red."""
    c = h.client("192.168.1.81")
    assert 429 in [_choose(c, "guess").status_code for _ in range(12)]


def test_the_owners_terminal_learns_the_chosen_password_after_the_commit(h, monkeypatch):
    """MUTATION: copy before the commit - red."""
    from vaf.core.config import Config
    import auth_harness
    h.add_user("alice", OLD, no_second_factor=True, role="admin")
    real, scope = Config.get, str(h.user("alice").user_scope_id)
    copies = []
    monkeypatch.setattr(Config, "get", staticmethod(lambda key, default=None: {
        "local_admin_username": "alice", "local_admin_scope_id": scope}.get(key) or real(key, default)))
    monkeypatch.setattr(owner_password, "mirror_admin_password_hash",
                        lambda value: copies.append(value) or True)
    monkeypatch.setattr("vaf.core.data_keyring.set_data_secret", lambda *_a: None)
    c = h.client()
    token = _asked(h.login(c, "alice", _reset(h)))
    copies.clear()
    real_commit = auth_harness.AsyncSessionShim.commit

    async def _commit(self):
        raise RuntimeError("the database went away")
    monkeypatch.setattr(auth_harness.AsyncSessionShim, "commit", _commit)
    with pytest.raises(RuntimeError):
        _choose(c, token)
    assert copies == []
    monkeypatch.setattr(auth_harness.AsyncSessionShim, "commit", real_commit)
    assert _choose(c, token).status_code == 200
    assert copies[0] == h.user("alice").password_hash
