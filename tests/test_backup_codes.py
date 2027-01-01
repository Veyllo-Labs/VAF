# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Backup codes: the way in without the phone, and the move to a new app.

The real sign-in routes behind the real middleware (tests/auth_harness.py). Each code works once,
guessing one is held like guessing the app's digits, the store keeps none, and every reset of the
second factor ends them. Two requests with one code at the same moment are in
tests/test_account_row_lock.py, which has the row's lock.
"""
import hashlib
import json
import logging
import random

import pyotp
import pytest
from sqlalchemy import text

from auth_harness import Harness, code_at, wrong_code
from vaf.auth import account_seal, second_factor, sign_in_alerts, sign_in_state

PASSWORD = "alice-password-1"
_SPAWN = sign_in_alerts._spawn          # the harness puts a list in its place


@pytest.fixture
def h(monkeypatch):
    return Harness(monkeypatch)


@pytest.fixture
def alice(h):
    """An account with a second factor; its secret."""
    return h.add_user("alice", PASSWORD, totp=True)[1]


def _step(h, c, name="alice", password=PASSWORD):
    return h.login(c, name, password).json()["temp_token"]


def _enrolled(h, c, secret, steps=0):
    """Signs in with the app on a page that can show codes; the codes."""
    r = h.verify(c, _step(h, c), code_at(secret, steps), backup_codes=True)
    assert r.status_code == 200, r.text
    return r.json()["backup_codes"]


def _sign_in(h, c, code):
    return h.verify(c, _step(h, c), code, backup_codes=True)


def _left(h):
    return sign_in_state.codes_left(h.user("alice"))


# ── making them ───────────────────────────────────────────────────────────────

def test_the_first_set_up_shows_ten_codes_once(h):
    """And no other sign-in shows them again. MUTATION: make new codes while there are unused
    ones - red."""
    h.add_user("bob", "bob-password-12")
    c = h.client()
    step = _step(h, c, "bob", "bob-password-12")
    secret = c.post("/api/auth/setup-2fa", headers={"Authorization": f"Bearer {step}"}).json()["secret"]
    r = h.verify(c, step, code_at(secret), backup_codes=True)
    codes = r.json()["backup_codes"]
    assert len(set(codes)) == 10 and r.headers["cache-control"] == "no-store"
    assert all(len(code) == 14 and code[4] == code[9] == "-" for code in codes)
    again = h.verify(c, _step(h, c, "bob", "bob-password-12"), code_at(secret, 1), backup_codes=True)
    assert again.status_code == 200 and again.json() == {"ok": True}


def test_an_account_from_before_gets_them_at_its_next_sign_in_with_the_app(h, alice):
    """Only when the page says it can show them: an older page would not, and the account would
    count codes nobody has. MUTATION: make them without being asked - red."""
    c = h.client()
    old_page = h.verify(c, _step(h, c), code_at(alice))
    assert old_page.json() == {"ok": True} and _left(h) == 0
    assert len(_enrolled(h, c, alice, 1)) == 10 and _left(h) == 10


# ── using them ────────────────────────────────────────────────────────────────

def test_a_code_works_once_however_it_is_typed(h, alice):
    """Used again it is named as used and not counted, like a used code of the app, so six tries
    close nothing. A sign-in with the last one makes no new codes: whoever came in with it may not
    have the app. MUTATIONS: leave the used mark out; count a used one; make codes after one - red."""
    c = h.client()
    codes = _enrolled(h, c, alice)
    spellings = [codes[0], codes[1].lower(), codes[2].replace("-", ""), f"  {codes[3].replace('-', ' ')} ",
                 codes[4].replace("0", "o").replace("1", "l")]
    for n, spelling in enumerate(spellings, 1):
        r = _sign_in(h, c, spelling)
        assert r.status_code == 200 and r.json() == {"ok": True}, (spelling, r.text)
        assert _left(h) == 10 - n
    for spelling in spellings + spellings[:1]:
        r = _sign_in(h, c, spelling)
        assert (r.status_code, r.json()["code"]) == (400, "backup_code_spent"), r.text
    assert all("backup code already used" in e["detail"] for e in h.kinds("twofa_failed"))
    for code in codes[5:]:
        assert _sign_in(h, c, code).json() == {"ok": True}
    assert _left(h) == 0 and len(h.kinds("backup_code_used")) == 10
    assert h.kinds("backup_code_used")[-1]["detail"].endswith("0 left")


def test_guessing_codes_is_held_like_guessing_the_apps(h, alice):
    """Five wrong ones close the account's window, and then a right one is refused too, from any
    address. MUTATIONS: do not count a wrong one; compare before asking the window - red."""
    codes = _enrolled(h, h.client("192.168.9.1"), alice)
    for n in range(5):
        r = _sign_in(h, h.client(f"192.168.9.{10 + n}"), "ZZZZ-ZZZZ-ZZZ" + str(n))
        assert r.status_code == 401, r.text
    for code in (codes[0], code_at(alice, 1)):
        r = _sign_in(h, h.client("192.168.9.99"), code)
        assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0, r.text
    assert _left(h) == 10


def test_a_wrong_code_of_either_kind_is_the_same_answer(h, alice):
    c = h.client()
    _enrolled(h, c, alice)
    said = {(r.status_code, r.text) for r in (_sign_in(h, c, "ZZZZ-ZZZZ-ZZZZ"),
                                            _sign_in(h, c, wrong_code(alice)))}
    assert len(said) == 1 and {s for s, _ in said} == {401}


# ── what is kept ──────────────────────────────────────────────────────────────

def test_no_code_is_kept_or_said_anywhere(h, alice, caplog):
    """The store, the events, the alerts and the log hold no code and nothing one could be looked
    up by: a plain hash of 60 bits can be searched. MUTATIONS: keep a SHA-256 of the code; log the
    code in the event - red."""
    caplog.set_level(logging.DEBUG)
    c = h.client()
    codes = _enrolled(h, c, alice)
    _sign_in(h, c, codes[0])
    _sign_in(h, c, codes[0])
    _sign_in(h, c, "ZZZZ-ZZZZ-ZZZZ")
    with h.engine.connect() as conn:
        store = "".join(str(tuple(row)) for row in conn.execute(text("SELECT * FROM local_users")))
    said = store + repr(h.events) + caplog.text
    assert "backup_code_used" in said and '"mac"' in store
    for code in codes:
        raw = code.replace("-", "")
        for form in (code, raw, *(hashlib.sha256(t.encode()).hexdigest() for t in (code, raw))):
            assert form.lower() not in said.lower()


@pytest.mark.parametrize("edit", ["a used one unused", "one added", "one exchanged"])
def test_codes_changed_in_the_database_break_the_seal(h, alice, edit):
    """They are part of the sealed record. MUTATION: keep them outside `permissions` - red."""
    c = h.client()
    codes = _enrolled(h, c, alice)
    _sign_in(h, c, codes[0])
    stored = h.user("alice").permissions
    entries = stored["sign_in"]["backup_codes"]["codes"]
    if edit == "a used one unused":
        entries[0]["used"] = False
    elif edit == "one added":
        entries.append({"mac": "0" * 64, "used": False})
    else:
        entries[1]["mac"] = "0" * 64
    with h.engine.begin() as conn:
        conn.execute(text("UPDATE local_users SET permissions = :p"), {"p": json.dumps(stored)})
    assert not account_seal.is_sealed(h.user("alice"))
    assert h.login(c, "alice", PASSWORD).status_code == 403


@pytest.mark.parametrize("stored", [None, {}, {"tools": ["read_file"]}])
def test_a_row_without_the_state_is_as_before(h, stored):
    """No codes, nothing due, no write and the same seal. MUTATION: read a missing mark as due -
    red."""
    secret = h.add_user("alice", PASSWORD, totp=True)[1]
    from sqlalchemy.orm import Session
    from vaf.auth.models import LocalUser
    with Session(h.engine) as s:
        s.query(LocalUser).one().permissions = stored
        s.commit()
    before = h.user("alice")
    assert not sign_in_state.must_change(before) and sign_in_state.codes_left(before) == 0
    c = h.client()
    assert h.verify(c, _step(h, c), code_at(secret)).status_code == 200
    after = h.user("alice")
    assert after.permissions == before.permissions and after.seal == before.seal


# ── the end of them ───────────────────────────────────────────────────────────

def _admin_reset(h, c, secret):
    user_id = h.user("alice").id
    assert h.client(None).post(f"/api/users/{user_id}/reset-2fa").status_code == 200


def _terminal_reset(h, c, secret):
    from vaf.auth import user_admin

    async def _reset(db):
        user = await user_admin.find_user(db, "alice")
        await user_admin.reset_password_from_terminal(
            db, user, PASSWORD, seen=user_admin.terminal_reset_view(user), keep=True)
    h.run_db(_reset)


def _replace(h, c, secret):
    r = c.post("/api/auth/second-factor/replace",
               json={"current_password": PASSWORD, "code": code_at(secret, 1)})
    assert r.status_code == 200, r.text


def _older_vaf(h, c, secret):
    """What a version without backup codes writes: it knows three fields."""
    from sqlalchemy.orm import Session
    from vaf.auth.models import LocalUser
    with Session(h.engine) as s:
        user = s.query(LocalUser).one()
        user.totp_secret = user.totp_nonce = None
        user.requires_2fa_setup = True
        s.commit()


def _unreadable(h, c, secret):
    """A stored secret nobody can read any more: the sign-in sets the second factor up again."""
    from sqlalchemy.orm import Session
    from vaf.auth.models import LocalUser
    with Session(h.engine) as s:
        s.query(LocalUser).one().totp_secret = b"\x00" * 40
        s.commit()
    # Already the password's answer leads to the new QR code. MUTATION: no repair in `/login` - red.
    said = h.login(c, "alice", PASSWORD).json()
    assert said["needs_2fa_setup"] is True
    assert h.verify(c, said["temp_token"], "123456").status_code != 200


@pytest.mark.parametrize("reset", [_admin_reset, _terminal_reset, _replace, _older_vaf, _unreadable],
                         ids=lambda f: f.__name__.strip("_"))
def test_every_reset_of_the_second_factor_ends_the_codes(h, alice, reset):
    """Also one by an older VAF that does not know them: they belong to the second factor they were
    made for. MUTATIONS: leave the mark out of the entries and the nonce out of the keyed hash;
    keep the codes in `forget_second_factor` - red."""
    c = h.client()
    codes = _enrolled(h, c, alice)
    reset(h, c, alice)
    assert _left(h) == 0
    assert reset is _older_vaf or "sign_in" not in (h.user("alice").permissions or {})
    fresh = h.client("192.168.1.77")
    step = _step(h, fresh)
    assert h.verify(fresh, step, codes[0]).status_code != 200
    secret = fresh.post("/api/auth/setup-2fa", headers={"Authorization": f"Bearer {step}"}).json()["secret"]
    second_factor.forget_spent_codes()
    assert h.verify(fresh, step, codes[0]).status_code != 200          # not for the new one either
    assert h.verify(fresh, step, code_at(secret)).status_code == 200
    assert h.verify(fresh, _step(h, fresh), codes[0]).status_code == 401


def test_a_code_belongs_to_the_account_and_the_second_factor_it_was_made_for(h, alice):
    """A row's codes copied to another account, or kept beside another second factor, open nothing.
    MUTATION: leave the account or the nonce out of the keyed hash - red."""
    from vaf.auth.crypto import encrypt_totp_secret
    h.add_user("bob", "bob-password-12", totp=True)
    one, two = h.user("alice"), h.user("bob")
    code = sign_in_state.make_codes(one)[0]
    state = one.permissions["sign_in"]["backup_codes"]
    two.permissions = {"sign_in": {"backup_codes": {**state, "for": sign_in_state.factor_mark(two)}}}
    assert sign_in_state.codes_left(two) == 10
    assert sign_in_state.use_code(two, code) == sign_in_state.WRONG
    own_id, own_nonce = two.id, two.totp_nonce
    two.id = one.id
    assert sign_in_state.use_code(two, code) == sign_in_state.WRONG         # the nonce is bob's
    two.id, two.totp_nonce = own_id, one.totp_nonce
    two.permissions = {"sign_in": {"backup_codes": state}}
    assert sign_in_state.use_code(two, code) == sign_in_state.WRONG         # the account is bob's
    two.totp_nonce = own_nonce
    one.totp_secret, one.totp_nonce = encrypt_totp_secret(pyotp.random_base32())
    assert sign_in_state.codes_left(one) == 0


# ── which doors take one ──────────────────────────────────────────────────────

def _signed_in(h, secret):
    c = h.client()
    return c, _enrolled(h, c, secret)


def test_the_own_password_change_takes_one(h, alice):
    """A refused new password spends nothing: the code is judged last. MUTATION: judge the code
    before the new password - red."""
    c, codes = _signed_in(h, alice)
    body = {"current_password": PASSWORD, "code": codes[0]}
    assert c.post("/api/auth/change-password", json={**body, "new_password": "short"}).status_code == 400
    assert _left(h) == 10
    r = c.post("/api/auth/change-password", json={**body, "new_password": "alice-password-2"})
    assert r.status_code == 200 and _left(h) == 9, r.text
    r = c.post("/api/auth/change-password", json={"current_password": "alice-password-2",
                                                  "new_password": PASSWORD, "code": codes[0]})
    assert (r.status_code, r.json()["code"]) == (400, "backup_code_spent")


def test_what_lasts_takes_the_apps_code_only(h, alice):
    """One code off a sheet of paper must not buy a token for a program, ten new codes or the
    confirmation of an administrator. MUTATION: `backup=True` as the default - red."""
    c, codes = _signed_in(h, alice)
    r = c.post("/api/auth/tokens", json={"name": "script", "days": 7, "code": codes[0]})
    assert (r.status_code, r.json()["code"]) == (401, "wrong_code")
    r = c.post("/api/auth/backup-codes", json={"code": codes[0]})
    assert (r.status_code, r.json()["code"]) == (401, "wrong_code")
    assert second_factor.check_second_factor(h.user("alice"), codes[0]) == second_factor.WRONG_CODE
    assert _left(h) == 10


def test_only_three_doors_name_backup_codes():
    """Every call that lets one in, in the whole tree. MUTATION: pass `backup=True` in a fourth
    place, the relay or the app pairing say - red."""
    import ast
    from pathlib import Path
    root, found = Path(__file__).resolve().parents[1] / "vaf", []
    for path in sorted(root.rglob("*.py")):
        source = path.read_bytes().decode("utf-8")
        if "check_second_factor" not in source:
            continue
        for fn in ast.walk(ast.parse(source)):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found += [fn.name for n in ast.walk(fn) if isinstance(n, ast.Call)
                          and "check_second_factor" in (getattr(n.func, "attr", ""), getattr(n.func, "id", ""))
                          and any(k.arg == "backup" for k in n.keywords)]
    # `_own_row_for_change` is the password change and the move to a new app.
    assert sorted(found) == ["_own_row_for_change", "verify_2fa"]


# ── Settings, Account ─────────────────────────────────────────────────────────

def test_settings_show_the_count_and_make_new_codes(h, alice):
    """New codes end the old ones. MUTATION: add the new ones to the old - red."""
    c, codes = _signed_in(h, alice)
    assert c.get("/api/auth/second-factor").json() == {"set_up": True, "backup_codes_left": 10}
    _sign_in(h, h.client(), codes[0])
    assert c.get("/api/auth/second-factor").json()["backup_codes_left"] == 9
    assert c.post("/api/auth/backup-codes", json={"code": wrong_code(alice)}).status_code == 401
    r = c.post("/api/auth/backup-codes", json={"code": code_at(alice, 1)})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    new = r.json()["backup_codes"]
    assert len(new) == 10 and not set(new) & set(codes)
    assert _sign_in(h, h.client(), codes[1]).status_code == 401
    assert _sign_in(h, h.client(), new[0]).status_code == 200
    assert [e["detail"] for e in h.kinds("second_factor_changed")] == ["new backup codes"]


def test_the_second_factor_of_nobody_is_not_answered(h):
    assert h.client().get("/api/auth/second-factor").status_code == 401
    for path in ("backup-codes", "second-factor/replace"):
        assert h.client().post(f"/api/auth/{path}", json={}).status_code == 401


def test_an_account_without_2fa_hears_that(h):
    h.add_user("bob", "bob-password-12", no_second_factor=True)
    c = h.client()
    h.sign_in(c, "bob", "bob-password-12", None)
    assert c.get("/api/auth/second-factor").json() == {"set_up": False, "backup_codes_left": 0}
    for path, body in (("backup-codes", {"code": "123456"}),
                       ("second-factor/replace", {"current_password": "bob-password-12", "code": "1"})):
        r = c.post(f"/api/auth/{path}", json=body)
        assert (r.status_code, r.json()["code"]) == (400, "twofa_not_set_up"), r.text


def test_the_move_to_a_new_app_needs_both_proofs_and_ends_every_session(h, alice, monkeypatch):
    """With a backup code, because the old phone may be gone. The next sign-in shows the QR code.
    The open sockets close, the account's paired Veyllo Apps go and a pairing it has open ends, only
    when it happened. MUTATIONS: skip the password; end the sessions after the commit; drop the
    closing, the removal, or the end of the pairing - red."""
    from vaf.auth import sessions
    from vaf.core.app_link import devices, pairing
    from vaf.harness.web_interface import WebInterfaceManager
    closed, removed, scope = [], [], str(h.user("alice").user_scope_id)
    monkeypatch.setattr(WebInterfaceManager, "close_account_connections",
                        lambda self, scope: closed.append(scope))
    monkeypatch.setattr(devices, "remove_account_devices",
                        lambda scope, **why: removed.append((scope, why)) or 1)
    monkeypatch.setattr(pairing, "end_for_account", lambda scope: removed.append(scope))
    c, codes = _signed_in(h, alice)
    other = h.client("192.168.1.99")
    assert _sign_in(h, other, codes[0]).status_code == 200
    for body, code in (({"current_password": "wrong", "code": codes[1]}, "wrong_password"),
                       ({"current_password": PASSWORD, "code": "ZZZZ-ZZZZ-ZZZZ"}, "wrong_code"),
                       ({"current_password": PASSWORD, "code": codes[0]}, "backup_code_spent")):
        r = c.post("/api/auth/second-factor/replace", json=body)
        assert r.json()["code"] == code, r.text
    assert other.get("/api/auth/me").status_code == 200 and _left(h) == 9
    assert closed == [] and removed == []
    r = c.post("/api/auth/second-factor/replace", json={"current_password": PASSWORD, "code": codes[1]})
    assert r.status_code == 200 and not c.cookies.get("vaf_token"), r.text
    assert closed == [scope]
    assert removed == [scope, (scope, {"by": "alice", "reason": "set up a new authenticator app"})]
    sessions.forget_cached_sessions()
    assert other.get("/api/auth/me").status_code == 401
    assert h.login(h.client(), "alice", PASSWORD).json()["needs_2fa_setup"] is True
    assert h.kinds("second_factor_changed")[-1]["detail"] == "replaced by the account"
    assert h.kinds("backup_code_used")[-1]["detail"] == "new authenticator app: 8 left"


def test_the_sessions_end_with_the_second_factor_in_one_commit(h, alice, monkeypatch):
    """A commit that fails leaves both, and no commit stores one without the other. MUTATION: end
    the sessions in a commit after that one - red."""
    import auth_harness
    c, codes = _signed_in(h, alice)
    real, stored = auth_harness.AsyncSessionShim.commit, []

    async def _fails(self):
        raise RuntimeError("the database went away")
    monkeypatch.setattr(auth_harness.AsyncSessionShim, "commit", _fails)
    with pytest.raises(RuntimeError):
        c.post("/api/auth/second-factor/replace", json={"current_password": PASSWORD, "code": codes[0]})
    monkeypatch.setattr(auth_harness.AsyncSessionShim, "commit", real)
    assert sign_in_state.factor_is_set_up(h.user("alice")) and _left(h) == 10
    assert [s.is_active for s in h.sessions()] == [True]

    async def _commits(self):
        await real(self)
        stored.append((sign_in_state.factor_is_set_up(h.user("alice")), any(s.is_active for s in h.sessions())))
    c = h.client()              # this process forgot the session at once, whatever became of the commit
    _sign_in(h, c, codes[1])
    monkeypatch.setattr(auth_harness.AsyncSessionShim, "commit", _commits)
    r = c.post("/api/auth/second-factor/replace", json={"current_password": PASSWORD, "code": codes[0]})
    assert r.status_code == 200 and set(stored) <= {(True, True), (False, False)} and stored[-1] == (False, False)


def test_a_key_that_cannot_be_read_stops_no_sign_in_with_the_app(h, alice, monkeypatch):
    """The codes wait for the next one. MUTATION: let the failure out of `_first_backup_codes` -
    red."""
    monkeypatch.setattr(sign_in_state, "_key_cache", None)

    def _locked(name):
        raise RuntimeError("the key store is locked")
    monkeypatch.setattr("vaf.core.data_keyring.get_data_key", _locked)
    r = _sign_in(h, h.client(), code_at(alice))
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_a_message_that_cannot_be_sent_stops_no_sign_in(h, alice, monkeypatch):
    """The code is used by then. MUTATION: let a thread that does not start out of `_spawn` - red."""
    from types import SimpleNamespace
    _c, codes = _signed_in(h, alice)

    def _none_left(**_k):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(sign_in_alerts, "_spawn", _SPAWN)
    monkeypatch.setattr(sign_in_alerts, "threading", SimpleNamespace(Thread=_none_left))
    r = _sign_in(h, h.client("192.168.1.98"), codes[0])
    assert r.status_code == 200 and r.cookies.get("vaf_token"), r.text


# ── any text at all ───────────────────────────────────────────────────────────

_PIECES = (sign_in_state.ALPHABET + "oilOILu-  -\t\n" + "\u00a0\u2013\u0130\u00df\uff10\u0661\ufb01\u212a\U0001d7d8")


def _draw(rng, codes):
    """A text a person, a program or nobody would type."""
    kind = rng.randrange(6)
    if kind == 0:
        return f"{rng.randrange(10 ** 6):06d}"
    if kind <= 2:
        raw = rng.choice(codes)
        out = []
        for ch in raw:
            ch = {"0": rng.choice("0oO"), "1": rng.choice("1lLiI")}.get(ch, ch)
            out.append(ch.lower() if rng.random() < .5 else ch)
            if rng.random() < .2:
                out.append(rng.choice(" -\t\u00a0"))
        if kind == 2 and out:
            out[rng.randrange(len(out))] = rng.choice(_PIECES)
        return "".join(out)
    length = rng.choice((0, 1, 11, 12, 13, 14, 63, 64, 65, 500, 5000))
    return "".join(rng.choice(_PIECES) for _ in range(length))


def _model(text):
    """The rule in other words: what is left of the text without blanks and dashes, or None."""
    if len(text) > 64:
        return None
    left = "".join(text.split()).replace("-", "").upper()
    for wrong, right in (("O", "0"), ("I", "1"), ("L", "1")):
        left = left.replace(wrong, right)
    return left if len(left) == 12 and set(left) <= set(sign_in_state.ALPHABET) else None


def fuzz(draws, seed, user):
    """(draws, accepted, mismatches) against a plain model: a set of codes and a set of used ones."""
    rng, mismatches, accepted = random.Random(seed), [], 0
    codes, used = [], set()
    for n in range(draws):
        if n % 250 == 0:
            codes, used = [c.replace("-", "") for c in sign_in_state.make_codes(user)], set()
        text = _draw(rng, codes)
        code = _model(text)
        expected = (sign_in_state.WRONG if code not in codes
                    else sign_in_state.SPENT if code in used else None)
        said = sign_in_state.use_code(user, text)
        if said != expected or sign_in_state.backup_code(text) != (code or ""):
            mismatches.append((n, text, said, expected))
        if expected is None:
            used.add(code)
            accepted += 1
        if sign_in_state.codes_left(user) != 10 - len(used):
            mismatches.append((n, text, "count"))
    return draws, accepted, mismatches


def test_any_text_is_answered_like_the_plain_rule(h, alice):
    """Seeded. Never an exception, six digits never one of these codes, each code once."""
    draws, accepted, mismatches = fuzz(500, 59, h.user("alice"))
    assert mismatches == [] and accepted >= 15
    assert all(sign_in_state.backup_code(f"{n:06d}") == "" for n in range(0, 10 ** 6, 9973))
