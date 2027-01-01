# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What becomes of paired Veyllo Apps when a password or a second factor is set anew.

VAF cannot know whether somebody only wants another password or a device was stolen, so the one who
does it says. Here the real routes over accounts in memory and the real device list: what nobody
asked for stays connected, only the account it is about loses its apps, and a removal that fails
leaves the reset done and is said. The pages are in tests/test_reset_and_paired_apps_web.py, the
terminal below."""
import pytest

import auth_harness
from app_link_env import app_link_home  # noqa: F401  (fixture)
from vaf.core.app_link import devices, pairing

PASSWORD = "alice-password-12"


@pytest.fixture
def h(monkeypatch, app_link_home):  # noqa: F811
    harness = auth_harness.Harness(monkeypatch)
    pairing.reset()
    harness.add_user("dana", "dana-password-12", role="admin", no_second_factor=True)
    for name, apps in (("alice", 2), ("bob", 1), ("carol", 0)):
        harness.add_user(name, PASSWORD, no_second_factor=True)
        for n in range(apps):
            devices.add_device(user_scope_id=harness.user(name).user_scope_id, username=name,
                               spki_sha256=f"{name}-{n}", cert_serial=str(n), model=f"Phone {n}", platform="android", app_version="1")
    yield harness
    pairing.reset()


def _admin(h):
    """A request from this machine without a sign-in: the owner's, an administrator's."""
    return h.client(None)


def _apps(h, name):
    return len(devices.for_scope(h.user(name).user_scope_id))


RESETS = ("reset-password", "reset-2fa", "sign-out")


@pytest.mark.parametrize("what", RESETS)
@pytest.mark.parametrize("sent", [None, {}, {"disconnect_apps": False}])
def test_apps_stay_connected_unless_somebody_says_otherwise(h, what, sent):
    """An interface written before the question sends no body. MUTATIONS: default True; ignore the
    answer and remove always - red."""
    r = _admin(h).post(f"/api/users/{h.user('alice').id}/{what}", **({} if sent is None else {"json": sent}))
    assert (r.status_code, r.json()["apps_disconnected"]) == (200, 0), r.text
    assert (_apps(h, "alice"), _apps(h, "bob")) == (2, 1)


@pytest.mark.parametrize("what", RESETS)
def test_disconnect_takes_this_accounts_apps_and_nobody_elses(h, what):
    """Each one is a `channel_unpaired` with who did it, and a pairing that is open ends too.
    MUTATIONS: the administrator's scope in place of the account's; every device; leave the pairing
    open - red."""
    scope = str(h.user("alice").user_scope_id)
    pairing.open_window(scope, "alice")
    r = _admin(h).post(f"/api/users/{h.user('alice').id}/{what}", json={"disconnect_apps": True})
    assert (r.status_code, r.json()["apps_disconnected"]) == (200, 2), r.text
    assert (_apps(h, "alice"), _apps(h, "bob")) == (0, 1)
    assert not pairing.window_until(scope)
    gone = h.kinds("channel_unpaired")
    assert len(gone) == 2 and all("administrator" in e["detail"] and e["username"] not in ("", "alice") for e in gone)


@pytest.mark.parametrize("what", RESETS)
def test_a_removal_that_fails_leaves_the_reset_done_and_is_said(h, what, monkeypatch):
    """MUTATIONS: answer 0 for a failure; let the error out, so the temporary password is lost - red."""
    def _fails(*_a, **_k):
        raise OSError("in use by another program")
    monkeypatch.setattr(devices, "remove_account_devices", _fails)
    before = h.user("alice").password_hash
    r = _admin(h).post(f"/api/users/{h.user('alice').id}/{what}", json={"disconnect_apps": True})
    assert r.status_code == 200 and r.json()["apps_disconnected"] is None, r.text
    assert _apps(h, "alice") == 2
    if what == "reset-password":
        assert r.json()["temporary_password"] and h.user("alice").password_hash != before


def test_the_account_list_says_how_many_are_paired(h, monkeypatch):
    """The number an interface needs to know whether to ask; null is not none. MUTATIONS: the field
    gone from one answer; 0 for a list that cannot be read - red."""
    c = _admin(h)

    def told():
        rows = {u["username"]: u["paired_apps"] for u in c.get("/api/users").json()}
        assert c.get(f"/api/users/{h.user('alice').id}").json()["paired_apps"] == rows["alice"]
        return rows
    assert told() == {"dana": 0, "alice": 2, "bob": 1, "carol": 0}
    monkeypatch.setattr(devices, "_load", _unreadable)
    assert told() == {"dana": None, "alice": None, "bob": None, "carol": None}


def _unreadable(*, to_write=False):
    if to_write:
        raise PermissionError("its key is not here")
    return devices._empty()


def _signed_in(h, name):
    from vaf.api.app_link_routes import list_devices
    c = h.client(app=h.app([("/api/app-link/devices", list_devices, ["GET"])]))
    secret = h.user(name).totp_secret
    assert secret is None or secret
    h.sign_in(c, name, PASSWORD, None)
    return c


def _change(c, **more):
    return c.post("/api/auth/change-password", json={"current_password": PASSWORD, "new_password": "another-password-34", **more})


def test_changing_your_own_password_disconnects_only_when_you_say_so(h):
    """MUTATIONS: default True; ignore the field - red."""
    c = _signed_in(h, "alice")
    r = _change(c)
    assert r.json() == {"ok": True, "apps_disconnected": 0} and _apps(h, "alice") == 2, r.text
    r = c.post("/api/auth/change-password", json={"current_password": "another-password-34",
                                                  "new_password": "a-third-password-56", "disconnect_apps": True})
    assert r.json() == {"ok": True, "apps_disconnected": 2}, r.text
    assert (_apps(h, "alice"), _apps(h, "bob")) == (0, 1)
    assert {(e["username"], "password changed" in e["detail"]) for e in h.kinds("channel_unpaired")} == {("alice", True)}


def test_a_refused_change_disconnects_nothing(h):
    """MUTATION: remove the apps before the password is checked - red."""
    r = _signed_in(h, "alice").post("/api/auth/change-password", json={
        "current_password": "wrong", "new_password": "another-password-34", "disconnect_apps": True})
    assert r.status_code == 401 and _apps(h, "alice") == 2


def test_your_own_device_list_says_when_it_cannot_be_read(h, monkeypatch):
    """The page asks about apps by this list. MUTATION: drop `unreadable` - red."""
    c = _signed_in(h, "carol")
    assert c.get("/api/app-link/devices").json() == {"devices": []}
    monkeypatch.setattr(devices, "_load", _unreadable)
    assert c.get("/api/app-link/devices").json() == {"devices": [], "unreadable": True}


def test_a_list_that_can_be_read_again_a_moment_later_is_not_none(h, monkeypatch):
    """The first read failed, the second finds the apps. MUTATION: ask only whether it can be read - red."""
    c = _signed_in(h, "alice")
    monkeypatch.setattr(devices, "for_scope", lambda scope: [])
    assert c.get("/api/app-link/devices").json() == {"devices": [], "unreadable": True}


def _replace(c, **more):
    return c.post("/api/auth/second-factor/replace", json={"current_password": PASSWORD, "code": "123456", **more})


@pytest.fixture
def new_app(h, monkeypatch):
    """Alice, signed in, whose password and code are right."""
    from vaf.auth import user_admin

    async def replaced(*_a, **_k):
        return None
    monkeypatch.setattr(user_admin, "replace_second_factor", replaced)
    return _signed_in(h, "alice")


@pytest.mark.parametrize("sent, gone", [({}, 2), ({"disconnect_apps": True}, 2), ({"disconnect_apps": False}, 0)])
def test_a_new_authenticator_app_disconnects_them_unless_told_otherwise(h, new_app, sent, gone):
    """Here a request without the field does what it always did. MUTATIONS: default False; ignore the
    field; no number in the answer - red."""
    scope = str(h.user("alice").user_scope_id)
    pairing.open_window(scope, "alice")
    r = _replace(new_app, **sent)
    assert (r.status_code, r.json()) == (200, {"ok": True, "apps_disconnected": gone}), r.text
    assert (_apps(h, "alice"), _apps(h, "bob")) == (2 - gone, 1)
    assert bool(pairing.window_until(scope)) is not bool(gone)


def test_a_new_authenticator_app_says_when_they_are_still_connected(h, new_app, monkeypatch):
    """MUTATION: answer 0 for a failure - red."""
    monkeypatch.setattr(devices, "_load", _unreadable)
    r = _replace(new_app)
    assert r.status_code == 200 and r.json() == {"ok": True, "apps_disconnected": None}, r.text


# ── the terminal ──────────────────────────────────────────────────────────────

@pytest.fixture
def terminal(monkeypatch, app_link_home):  # noqa: F811
    """`_apps_shall_go` and `_disconnect_apps` with a person who answers from a list."""
    import vaf.cli.cmd.devices as devices_cmd
    import vaf.cli.cmd.users as cmd
    import vaf.cli.gate as gate

    class Terminal:
        person, answers, asked, said, running = True, [], [], [], None
    t = Terminal()
    t.answers, t.asked, t.said, t.calls, t.cmd = [], [], [], [], cmd
    monkeypatch.setattr(gate, "is_interactive", lambda: t.person)
    monkeypatch.setattr(cmd, "_confirmed", lambda q: t.asked.append(q) or t.answers.pop(0))
    for kind in ("info", "success", "warning"):
        monkeypatch.setattr(cmd.UI, kind, lambda text, *_a, **_k: t.said.append(text))

    def _ask(*call, json=None):
        t.calls.append((*call, json))
        if isinstance(t.running, Exception):
            raise t.running
        return t.running
    monkeypatch.setattr(devices_cmd, "ask_running_vaf", _ask)
    pairing.reset()
    for scope, n in (("scope-a", 2), ("scope-b", 1)):
        for i in range(n):
            devices.add_device(user_scope_id=scope, username="x", spki_sha256=f"{scope}{i}", cert_serial="1",
                                model="Phone", platform="android", app_version="1")
    return t


def test_the_terminal_asks_only_when_an_app_is_paired(terminal):
    """MUTATION: ask for an account without one - red."""
    assert terminal.cmd._apps_shall_go("scope-c", "carol", None) is False
    assert terminal.asked == terminal.said == []
    terminal.answers = [True, False]
    assert terminal.cmd._apps_shall_go("scope-a", "alice", None) is True
    assert terminal.cmd._apps_shall_go("scope-a", "alice", None) is False
    assert len(terminal.asked) == 2 and "alice has 2 Veyllo Apps paired" in terminal.said[0]


def test_an_option_answers_instead(terminal):
    """Also without a paired app: a pairing that is open ends with it, and one that came in between goes.
    MUTATIONS: ask in spite of the option; drop it when none is paired - red."""
    assert terminal.cmd._apps_shall_go("scope-c", "carol", True) is True
    assert terminal.cmd._apps_shall_go("scope-a", "alice", True) is True
    assert terminal.cmd._apps_shall_go("scope-a", "alice", False) is False
    assert terminal.asked == []


def test_nobody_at_the_terminal_keeps_them_and_one_line_says_so(terminal):
    """MUTATIONS: ask anyway; say nothing - red."""
    terminal.person = False
    assert terminal.cmd._apps_shall_go("scope-a", "alice", None) is False
    assert terminal.asked == [] and len(terminal.said) == 1
    assert "Nothing is disconnected" in terminal.said[0] and "--disconnect-apps" in terminal.said[0]


def test_an_unreadable_list_is_asked_about(terminal, monkeypatch):
    """MUTATION: read it as none - red."""
    monkeypatch.setattr(devices, "_load", _unreadable)
    terminal.answers = [True]
    assert terminal.cmd._apps_shall_go("scope-a", "alice", None) is True
    assert "cannot be read" in terminal.said[0]


@pytest.mark.parametrize("running", [None, (500, {}), (200, {"ended": 1}), (200, {"apps_disconnected": None}),
                                     RuntimeError("no answer")])
def test_without_a_vaf_that_says_how_many_the_command_does_it(terminal, running):
    """Nothing runs, it refuses, it is an older one, or it failed. MUTATION: trust any answer - red."""
    terminal.running = running
    assert terminal.cmd._disconnect_apps("u1", "scope-a") == 2
    assert [len(devices.for_scope(s)) for s in ("scope-a", "scope-b")] == [0, 1]


def test_a_running_vaf_does_it_itself(terminal, monkeypatch):
    """It holds the connections and the open pairing. MUTATION: never ask it - red."""
    terminal.running = (200, {"ended": 0, "apps_disconnected": 2})
    assert terminal.cmd._disconnect_apps("u1", "scope-a") == 2
    assert terminal.calls == [("POST", "/api/users/u1/sign-out", {"disconnect_apps": True})]
    assert len(devices.for_scope("scope-a")) == 2           # this process left the list alone
    terminal.running = None
    monkeypatch.setattr(devices, "_load", _unreadable)
    assert terminal.cmd._disconnect_apps("u1", "scope-a") is None
