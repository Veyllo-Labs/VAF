# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The attached terminal app's token (`vaf run`, `sessions.mint_terminal_token`).

The service's `/ws` requires a token from this machine too, so the terminal mints one after
its door: 12 hours, the `this_machine` and `is_2fa_verified` claims, recorded as a token for
programs named "Terminal app" so the account's session list shows and ends it. It ends on
every way out of the lane, and it never reaches the screen, a log or an exception. The
accounts and sessions are the in-memory store of `auth_harness`. Each test names the mutation
it catches.
"""
import logging

import jwt
import pytest

from attach_harness import FakeService
from auth_harness import JWT_SECRET, Harness

ADMIN = "admin-test"


@pytest.fixture
def h(monkeypatch):
    harness = Harness(monkeypatch)
    harness.add_user(ADMIN, "admin-password-1", role="admin", no_second_factor=True)
    import vaf.core.config as config_mod
    monkeypatch.setattr(config_mod, "get_local_admin_username", lambda: ADMIN)
    import vaf.cli.gate as gate
    monkeypatch.setattr(gate, "require_admin_password", lambda *a, **k: True)
    return harness


def _mint(h):
    from vaf.auth import sessions
    user = h.user(ADMIN)
    return h.run_db(lambda db: sessions.mint_terminal_token(db, user))


def test_the_token_is_bound_to_this_machine_and_listed(h):
    """Claims, 12 hours, and a `program` row named "Terminal app" in the account's list.
    MUTATION: drop `this_machine`, or `is_2fa_verified`; record it as a web sign-in - red."""
    from vaf.auth import sessions
    from vaf.auth.crypto import THIS_MACHINE_CLAIM
    token, row_id = _mint(h)
    claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    assert claims[THIS_MACHINE_CLAIM] is True
    assert claims["is_2fa_verified"] is True and claims["type"] == "access"
    assert claims["exp"] - claims["iat"] == 12 * 3600
    user = h.user(ADMIN)
    assert claims["user_scope_id"] == str(user.user_scope_id) and claims["role"] == "admin"
    # A copy presented from another address is refused from the token alone.
    assert sessions.refused_by_claim(claims, from_this_machine=False) is True
    listed = h.run_db(lambda db: sessions.list_account_sessions(db, user.id))
    row = next(s for s in listed if s["id"] == row_id)
    assert row["kind"] == "program" and row["name"] == "Terminal app"
    assert row["ip"] == "127.0.0.1" and row["idle_until"] is None


def test_a_changed_account_record_mints_nothing(h, monkeypatch):
    """MUTATION: skip the seal check - red."""
    from vaf.auth import account_seal, sessions
    monkeypatch.setattr(account_seal, "check", lambda *a, **k: False)
    with pytest.raises(sessions.ProgramTokenRefused) as caught:
        _mint(h)
    assert caught.value.code == "record_changed"
    assert h.sessions() == []


def _patch_connect(monkeypatch, fn):
    from vaf.harness import ws_client
    monkeypatch.setattr(ws_client.ServiceSocket, "connect", classmethod(
        lambda cls, token, **k: fn(token)))


def _only_row(h):
    rows = h.sessions()
    assert len(rows) == 1, rows
    return rows[0]


def test_token_ended_on_quit_refusal_and_exception(h, monkeypatch):
    """Three ways out after the mint: the person quits, the service refuses the connection,
    something raises while the chat is opened. Each ends the row. MUTATION: skip
    `end_session` on any one of the three paths - red."""
    from vaf.cli.tui_app.service_bridge import AttachRefused, boot_service_bridge
    from vaf.harness.ws_client import ServiceRefused
    from attach_harness import Recorder

    # 1. Quit.
    fake = FakeService()
    _patch_connect(monkeypatch, lambda token: fake)
    bridge = boot_service_bridge(Recorder(), "vaf", None)
    assert _only_row(h).is_active is True
    bridge.shutdown()
    assert _only_row(h).is_active is False
    assert fake.closed.is_set()

    # 2. A refused connection.
    h2_rows_before = len(h.sessions())

    def _refuse(token):
        raise ServiceRefused("The VAF service did not accept this terminal's sign-in.", 4001)
    _patch_connect(monkeypatch, _refuse)
    with pytest.raises(SystemExit) as caught:
        boot_service_bridge(Recorder(), "vaf", None)
    assert caught.value.code == 1
    rows = h.sessions()
    assert len(rows) == h2_rows_before + 1 and not any(r.is_active for r in rows)

    # 3. An exception after the mint (the connection breaks while the chat is opened).
    broken = FakeService()
    broken.send_fails = True
    _patch_connect(monkeypatch, lambda token: broken)
    with pytest.raises(AttachRefused):
        boot_service_bridge(Recorder(), "vaf", None)
    rows = h.sessions()
    assert len(rows) == h2_rows_before + 2 and not any(r.is_active for r in rows)
    assert broken.closed.is_set()


def test_token_never_printed(h, monkeypatch, capsys, caplog):
    """The real client against a port nothing answers on (the suite refuses 8001): the token
    is in no output, no log record and not in the exception. MUTATION: put the token (or an
    address carrying it) into the refusal - red."""
    from vaf.auth import sessions
    from vaf.cli.tui_app.service_bridge import boot_service_bridge
    from attach_harness import Recorder
    minted = []
    real = sessions.mint_terminal_token

    async def _spy(db, user, **kw):
        out = await real(db, user, **kw)
        minted.append(out[0])
        return out
    monkeypatch.setattr(sessions, "mint_terminal_token", _spy)
    # The address the client dials is one the suite refuses without dialing, 8001 or, with
    # TLS on, 8005: no running VAF on this machine can answer it.
    import conftest
    from urllib.parse import urlsplit

    from vaf.core.parent_relay import internal_api_base
    assert urlsplit(internal_api_base()).port in conftest.REFUSED_SERVICE_PORTS
    # Plain on both settings (8001, or the internal 8005 with TLS on): a refusal names http.
    from vaf.core.config import Config
    real_get = Config.get
    for tls in (True, False):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(Config, "get", staticmethod(
                lambda key, default=None, _t=tls: _t if key == "local_network_tls_enabled"
                else real_get(key, default)))
            assert internal_api_base().startswith("http://127.0.0.1:")
    assert {8001, 8005} <= conftest.REFUSED_SERVICE_PORTS
    caplog.set_level(logging.DEBUG)
    with pytest.raises(SystemExit) as caught:
        boot_service_bridge(Recorder(), "vaf", None)
    assert minted, "the boot never minted a token"
    token = minted[0]
    out = capsys.readouterr()
    assert "web server does not answer at http://127.0.0.1:" in caught.value.reason
    for text in (out.out, out.err, caplog.text, repr(caught.value), str(caught.value),
                 caught.value.reason):
        assert token not in text
    assert not any(r.is_active for r in h.sessions())
