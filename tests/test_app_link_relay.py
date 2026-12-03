# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The relay connector against a scripted relay: idle unless needed, every claim answer,
the token in the upgrade header only, renewal, close codes, off, rotate, dissolve, member
deletion and the notify rhythm. Nothing here touches the network."""
import asyncio
import json

import pytest

from app_link_client import paired_device
from app_link_env import SCOPE_A, app_link_home  # noqa: F401  (fixture)
from app_link_relay_stub import FakeConnect, FakeHttp, FakeResponse, KeepaliveGate
from timing import async_wait_until
from vaf.core import channel_pairing
from vaf.core.app_link import bridge, devices, pairing, relay
from vaf.core.channel_secrets import channel_secret, set_channel_secret

MEMBER = "0f8fad5b-d9cb-469f-a165-70867728950e"
MEMBER2 = "1f8fad5b-d9cb-469f-a165-70867728950e"
CID = "ab" * 16


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    bridge.reset()
    pairing.reset()
    monkeypatch.setattr(pairing, "direct_addresses", lambda: [])
    # The test relay's name resolves to a public address; every other name as it really does.
    from vaf.network import egress
    real_resolve = egress._resolve
    monkeypatch.setattr(egress, "_resolve", lambda host, port: ["93.184.216.34"]
                        if host in ("relay.test", "relay.veyllo.com") else real_resolve(host, port))
    yield
    pairing.reset()
    bridge.reset()


def _connector(http, connect=None, clock=None):
    clock = clock or Clock()
    c = relay.RelayConnector(http_factory=lambda: http, ws_connect=connect or FakeConnect(),
                             clock=clock, wall=lambda: 1_800_000_000.0, rng=lambda: 0.5)
    c._http = http
    c.clock = clock
    return c


def _run(coro_fn):
    async def _go():
        out = await coro_fn()
        await asyncio.sleep(0)
        return out
    return asyncio.run(_go())


async def _until_connected(c):
    """The connection is up and its link exists (both are set with no await between)."""
    assert await async_wait_until(lambda: c.state == "connected" and c._link is not None), \
        f"never connected: state {c.state!r}, last error {c.last_error!r}"


async def _until_done(task):
    """The connection task ended (closed, refused or failed)."""
    assert task is not None
    assert await async_wait_until(task.done), "the connection task never ended"


def _relay_qr(scope=SCOPE_A):
    pairing.open_window(scope, "alice")
    return pairing.issue(scope, "alice", "relay")


def _claimed(member=MEMBER, cid=CID, secret="vrs_first", instance="inst-1"):
    body = {"instanceId": instance, "member": member, "cid": cid}
    if secret:
        body["secret"] = secret
    return FakeResponse(200, body)


def test_idle_without_a_qr_or_a_relay_device(app_link_home):
    http, connect = FakeHttp(), FakeConnect()
    c = _connector(http, connect)
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    paired_device(SCOPE_A)                 # a direct-path device: no relay member
    _run(c.tick)
    assert http.calls == [] and connect.upgrades == []
    assert c.status()["state"] == "idle"


def test_claim_answers(app_link_home):
    p = _relay_qr()
    http = FakeHttp({"POST /v1/relay/claim": [FakeResponse(202), _claimed()]})
    c = _connector(http)
    _run(lambda: c.claim_tick(c.clock()))
    assert pairing.current(SCOPE_A)["state"] == "issued"
    assert http.calls[0]["json"] == {"pair": relay.pr.b64url(p.p)}
    assert "Authorization" not in http.calls[0]["headers"]
    c.clock.now += 3
    _run(lambda: c.claim_tick(c.clock()))
    assert pairing.current(SCOPE_A)["state"] == "claimed"
    assert pairing._issued[SCOPE_A].member == MEMBER and pairing._issued[SCOPE_A].cid == CID
    assert channel_secret("veyllo_app", "relay_secret") == "vrs_first"
    from vaf.core.app_link import settings
    assert settings()["relay_instance_id"] == "inst-1"
    assert "app_relay_changed" in app_link_home.kinds()
    # With S, the next claim carries it.
    _relay_qr()
    c.clock.now += 3
    http.script["POST /v1/relay/claim"] = [FakeResponse(202)]
    _run(lambda: c.claim_tick(c.clock()))
    assert http.calls[-1]["headers"] == {"Authorization": "Bearer vrs_first"}


@pytest.mark.parametrize("code,state", [(409, "used_elsewhere"), (410, "expired")])
def test_claim_used_or_expired(app_link_home, code, state):
    p = _relay_qr()
    c = _connector(FakeHttp({"POST /v1/relay/claim": [FakeResponse(code)]}))
    _run(lambda: c.claim_tick(c.clock()))
    assert pairing.current(SCOPE_A)["state"] == state
    assert channel_pairing.pairing_code_state("veyllo_app", p.k) == "unknown"
    if code == 409:
        assert "app_pairing_refused" in app_link_home.kinds()


def test_claim_secret_rejected_stops_polling(app_link_home):
    _relay_qr()
    http = FakeHttp({"POST /v1/relay/claim": [FakeResponse(401)]})
    c = _connector(http)
    _run(lambda: c.claim_tick(c.clock()))
    assert c.state == "secret_rejected"
    c.clock.now += 60
    _run(lambda: c.claim_tick(c.clock()))
    assert len(http.calls) == 1


@pytest.mark.parametrize("code,wait", [(429, 60), (503, 30)])
def test_claim_waits_on_429_and_503(app_link_home, code, wait):
    _relay_qr()
    http = FakeHttp({"POST /v1/relay/claim": [FakeResponse(code), FakeResponse(202)]})
    c = _connector(http)
    _run(lambda: c.claim_tick(c.clock()))
    c.clock.now += wait - 1
    _run(lambda: c.claim_tick(c.clock()))
    assert len(http.calls) == 1
    c.clock.now += 2
    _run(lambda: c.claim_tick(c.clock()))
    assert len(http.calls) == 2
    retry = FakeHttp({"POST /v1/relay/claim": [FakeResponse(code, headers={"retry-after": "7"}),
                                               FakeResponse(202)]})
    c2 = _connector(retry)
    _run(lambda: c2.claim_tick(c2.clock()))
    c2.clock.now += 8
    _run(lambda: c2.claim_tick(c2.clock()))
    assert len(retry.calls) == 2


def test_another_instance_is_refused(app_link_home):
    app_link_home.set_block(relay_instance_id="inst-mine")
    _relay_qr()
    c = _connector(FakeHttp({"POST /v1/relay/claim": [_claimed(instance="inst-other")]}))
    _run(lambda: c.claim_tick(c.clock()))
    from vaf.core.app_link import settings
    assert settings()["relay_instance_id"] == "inst-mine"
    assert channel_secret("veyllo_app", "relay_secret") == ""
    assert c.last_error == "instance_mismatch" and pairing.current(SCOPE_A)["state"] == "issued"


def _connected(app_link_home, *, expires_in=600):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    paired_device(SCOPE_A, relay_member=MEMBER)
    http = FakeHttp({"POST /v1/relay/token": [FakeResponse(200, {
        "token": "tok-1", "url": "wss://relay.test/v1/connect/inst-1",
        "expiresAt": 1_800_000_000 + expires_in})]})
    connect = FakeConnect()
    return http, connect


def test_token_only_in_the_upgrade_header(app_link_home):
    http, connect = _connected(app_link_home)
    c = _connector(http, connect)

    async def _go():
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        connect.last.close_from_relay(1000)
        await _until_done(task)
    asyncio.run(_go())
    url, headers = connect.upgrades[0]
    assert headers == {"Authorization": "Bearer tok-1"} and "tok-1" not in url
    assert http.calls[0]["headers"] == {"Authorization": "Bearer vrs_known"}


def test_a_token_url_must_be_wss_without_userinfo(app_link_home):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    paired_device(SCOPE_A, relay_member=MEMBER)
    for url in ("ws://relay.test/x", "wss://user:pw@relay.test/x", "https://relay.test/x"):
        connect = FakeConnect()
        c = _connector(FakeHttp({"POST /v1/relay/token": [FakeResponse(200, {
            "token": "t", "url": url, "expiresAt": 1_800_000_600})]}), connect)

        async def _go():
            await c.tick()
            await _until_done(c._ws_task)
        asyncio.run(_go())
        assert connect.upgrades == [] and c.state == "backoff", url


def test_in_band_renewal_before_expiry(app_link_home, monkeypatch):
    """A token 59 s from expiry is renewed in band by the next keepalive round, which the test
    hands out itself instead of racing the real one-second timer. MUTATION: drop the renewal
    branch from `_keepalive` - red (no second token call, no `auth` frame)."""
    gate = KeepaliveGate.install(monkeypatch, relay)
    http, connect = _connected(app_link_home, expires_in=59)
    c = _connector(http, connect)

    def _token_calls():
        return len([call for call in http.calls if call["path"] == "/v1/relay/token"])

    async def _go():
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        assert _token_calls() == 1 and gate.taken == 0
        gate.release()
        assert await async_wait_until(
            lambda: _token_calls() == 2 and {"t": "auth", "token": "tok-1"} in connect.last.texts()), \
            (_token_calls(), connect.last.texts())
        connect.last.close_from_relay(1000)
        await _until_done(task)
    asyncio.run(_go())


def test_frames_reach_link_sessions_and_never_the_broadcast_cid(app_link_home):
    http, connect = _connected(app_link_home)
    c = _connector(http, connect)

    async def _go():
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        link = c._link
        connect.last.push(b"\x01" + bytes.fromhex(CID) + b"\x16\x03\x01\x02\x00" + b"\x01" * 3)
        connect.last.push(json.dumps({"t": "apps", "cids": [CID]}))
        assert await async_wait_until(lambda: link.online == {CID})
        assert bytes.fromhex(CID) in link.sessions
        # The writer sends in queue order: once the second frame is out, the first one had
        # its turn.
        link._send_frame(b"\x01" + bytes(16) + b"x")
        link._send_frame(b"\x01" + bytes.fromhex(CID) + b"y")
        assert await async_wait_until(
            lambda: b"\x01" + bytes.fromhex(CID) + b"y" in connect.last.binaries())
        connect.last.close_from_relay(1000)
        await _until_done(task)
    asyncio.run(_go())
    sent = connect.sockets[0].binaries()
    assert b"\x01" + bytes.fromhex(CID) + b"y" in sent
    assert all(f[1:17] != bytes(16) for f in sent)


@pytest.mark.parametrize("code,state,wait", [(4001, "replaced", 300), (4003, "revoked", float("inf")),
                                             (4008, "backoff", 60)])
def test_close_codes(app_link_home, code, state, wait):
    c = _connector(FakeHttp())
    c.after_close(code)
    assert c.state == state
    assert c._hold_until - c.clock() == wait


def test_4002_reconnects_with_a_new_token_and_others_back_off(app_link_home):
    c = _connector(FakeHttp())
    c.after_close(4002)
    assert c._hold_until <= c.clock() and c.state == "connecting"
    c.after_close(1006)
    first = c._hold_until - c.clock()
    c.after_close(1006)
    c.after_close(1006)
    assert c.state == "backoff" and 0 < first <= 1 and c._hold_until - c.clock() <= 4
    for _ in range(20):
        c.after_close(1006)
    assert c._hold_until - c.clock() <= relay.BACKOFF_MAX_SECONDS


def test_replaced_is_not_reconnected_at_once(app_link_home):
    """A second tick right after a 4001 starts no connection: `tick` would set a new
    `_ws_task` before it returns, so the old task still in place is the witness, not a wait.
    MUTATION: let `after_close(4001)` hold until `now` - red."""
    http, connect = _connected(app_link_home)
    c = _connector(http, connect)
    seen = {}

    async def _go():
        await c.tick()
        old = c._ws_task
        await _until_connected(c)
        connect.last.close_from_relay(4001)
        await _until_done(old)
        await c.tick()
        seen["same task"] = c._ws_task is old
    asyncio.run(_go())
    assert seen["same task"]
    assert c.state == "replaced" and len(connect.upgrades) == 1


def test_off_closes_and_stops_claims_and_notify_but_keeps_s(app_link_home):
    http, connect = _connected(app_link_home)
    app_link_home.set_block(relay_instance_id="inst-1")
    c = _connector(http, connect)
    _relay_qr()
    row = devices.all_devices()[0]
    devices.outbox_add(row["device_id"], "m1")
    c.schedule_notify(devices.get(row["device_id"]))

    async def _go():
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        relay.set_relay_enabled(False)
        c.clock.now += 120
        await c.tick()
        await c.notify_tick(c.clock())
        assert await async_wait_until(lambda: connect.sockets[0].close_code == 1000)
        await _until_done(task)
    asyncio.run(_go())
    assert connect.sockets[0].close_code == 1000
    assert c.status()["state"] == "off"
    paths = http.paths()
    assert "/v1/relay/notify" not in paths
    assert paths.count("/v1/relay/claim") <= 1
    assert channel_secret("veyllo_app", "relay_secret") == "vrs_known"
    from vaf.core.app_link import settings
    assert settings()["relay_instance_id"] == "inst-1"
    assert "off" in [f.get("detail") for k, f in app_link_home.events if k == "app_relay_changed"]
    with pytest.raises(pairing.PairingRefused):
        pairing.issue(SCOPE_A, "alice", "relay")


def test_rotate_stores_the_new_secret(app_link_home):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_old")
    app_link_home.set_block(relay_instance_id="inst-1")
    http = FakeHttp({"POST /v1/relay/instance": [FakeResponse(200, {"secret": "vrs_new"})]})
    c = _connector(http)
    assert asyncio.run(c.rotate(username="admin")) is True
    assert http.calls[0]["json"] == {"action": "rotate"}
    assert http.calls[0]["headers"] == {"Authorization": "Bearer vrs_old"}
    assert channel_secret("veyllo_app", "relay_secret") == "vrs_new"


def test_dissolve_clears_s_instance_and_members_and_keeps_devices(app_link_home):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_old")
    app_link_home.set_block(relay_instance_id="inst-1")
    kept = paired_device(SCOPE_A, relay_member=MEMBER)[0]
    gone = paired_device(SCOPE_A, relay_member=MEMBER2)[0]
    devices.remove_device(gone["device_id"], by="alice", reason="lost")
    http = FakeHttp({"DELETE /v1/relay/instance": [FakeResponse(200)]})
    assert asyncio.run(_connector(http).dissolve(username="admin")) is True
    assert channel_secret("veyllo_app", "relay_secret") == ""
    from vaf.core.app_link import settings
    assert settings()["relay_instance_id"] == ""
    row = devices.get(kept["device_id"])
    assert row is not None and row["relay_member"] is None and row["relay_cid"] is None
    assert devices.tombstones() == []
    assert "dissolved" in [f.get("detail") for k, f in app_link_home.events if k == "app_relay_changed"]


def test_members_are_deleted_one_by_one_and_retried(app_link_home):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    for member in (MEMBER, MEMBER2):
        row = paired_device(SCOPE_A, relay_member=member)[0]
        devices.remove_device(row["device_id"], by="alice", reason="lost")
    answers = {MEMBER: [FakeResponse(200)], MEMBER2: [FakeResponse(500), FakeResponse(404)]}
    http = FakeHttp({"DELETE /v1/relay/members": lambda call: answers[call["params"]["member"]].pop(0)})
    c = _connector(http)
    _run(lambda: c.reconcile_members(c.clock()))
    assert devices.tombstones() == [MEMBER2]
    _run(lambda: c.reconcile_members(c.clock()))
    assert len(http.calls) == 2
    c.clock.now += 3
    _run(lambda: c.reconcile_members(c.clock()))
    assert devices.tombstones() == []
    assert all(call["headers"] == {"Authorization": "Bearer vrs_known"} for call in http.calls)


def test_notify_30s_then_5min(app_link_home):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    row = paired_device(SCOPE_A, relay_member=MEMBER)[0]
    http = FakeHttp({"POST /v1/relay/notify": [FakeResponse(200)]})
    c = _connector(http)
    bridge.add_offline_hook(c.schedule_notify)
    bridge.add_online_hook(c.cancel_notify)
    try:
        bridge.deliver(SCOPE_A, "alice", "first")
        _run(lambda: c.notify_tick(c.clock()))
        assert http.calls == []
        c.clock.now += 29
        _run(lambda: c.notify_tick(c.clock()))
        assert http.calls == []
        c.clock.now += 2
        _run(lambda: c.notify_tick(c.clock()))
        assert [x["json"] for x in http.calls] == [{"member": MEMBER}]
        bridge.deliver(SCOPE_A, "alice", "second")
        c.clock.now += 60
        _run(lambda: c.notify_tick(c.clock()))
        assert len(http.calls) == 1
        c.clock.now += 300
        _run(lambda: c.notify_tick(c.clock()))
        assert len(http.calls) == 2
        # A device that comes back cancels the pending notice.
        c.clock.now += 400
        bridge.deliver(SCOPE_A, "alice", "third")
        bridge._came_online(row["device_id"])
        c.clock.now += 60
        _run(lambda: c.notify_tick(c.clock()))
        assert len(http.calls) == 2
        # Nothing is sent for a device whose outbox is empty.
        for entry in devices.get(row["device_id"])["outbox"]:
            devices.outbox_ack(row["device_id"], entry["id"])
        bridge.deliver(SCOPE_A, "alice", "fourth")
        devices.outbox_ack(row["device_id"], devices.get(row["device_id"])["outbox"][0]["id"])
        c.clock.now += 400
        _run(lambda: c.notify_tick(c.clock()))
        assert len(http.calls) == 2
    finally:
        bridge.remove_hooks(c.schedule_notify)
        bridge.remove_hooks(c.cancel_notify)


def test_notify_secret_rejected_and_unreachable(app_link_home):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    row = paired_device(SCOPE_A, relay_member=MEMBER)[0]
    devices.outbox_add(row["device_id"], "m1")
    c = _connector(FakeHttp({"POST /v1/relay/notify": [FakeResponse(401)]}))
    c.schedule_notify(devices.get(row["device_id"]))
    c.clock.now += 31
    _run(lambda: c.notify_tick(c.clock()))
    assert c.state == "secret_rejected" and c.last_error == "invalid_relay_secret"
    http = FakeHttp({"POST /v1/relay/notify": [FakeResponse(404)]})
    c = _connector(http)
    c.schedule_notify(devices.get(row["device_id"]))
    c.clock.now += 31
    _run(lambda: c.notify_tick(c.clock()))
    c.clock.now += 400
    _run(lambda: c.notify_tick(c.clock()))
    assert len(http.calls) == 1 and c.state != "secret_rejected"


def test_the_member_and_cid_shapes():
    assert relay._member(MEMBER.upper()) == MEMBER and relay._member("nope") is None
    assert relay._cid_hex(bytes.fromhex(CID)) == CID and relay._cid_hex(CID.upper()) == CID
    assert relay._cid_hex("ab") is None


def test_no_relay_secret_or_token_in_logs_or_events(app_link_home, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    _relay_qr()
    http = FakeHttp({"POST /v1/relay/claim": [_claimed(secret="vrs_secret_value")],
                     "POST /v1/relay/token": [FakeResponse(200, {
                         "token": "tok-secret-value", "url": "wss://relay.test/v1/connect/inst-1",
                         "expiresAt": 1_800_000_600})]})
    connect = FakeConnect()
    c = _connector(http, connect)

    async def _go():
        await c.claim_tick(c.clock())
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        connect.last.close_from_relay(4003)
        await _until_done(task)
    asyncio.run(_go())
    assert connect.upgrades, "the flow never connected"
    text = caplog.text + repr(app_link_home.events) + json.dumps(c.status())
    for value in ("vrs_secret_value", "tok-secret-value"):
        assert value not in text


@pytest.mark.parametrize("url,ok", [
    ("wss://relay.test/v1/connect/i", True),
    ("wss://relay.veyllo.com/v1/connect/i", True),
    ("wss://127.0.0.1:8443/ws", False),
    ("wss://localhost/api/x", False),
    ("wss://192.168.1.10:8001/ws", False),
    ("wss://169.254.169.254/latest", False),
    ("wss://[::1]/ws", False),
    ("wss://evil.example/v1/connect/i", False),
    ("ws://relay.test/v1/connect/i", False),
    ("wss://user:pw@relay.test/x", False),
])
def test_a_hostile_relay_cannot_point_the_connection_elsewhere(url, ok):
    assert (relay.ws_destination(url, "https://relay.test") is not None) is ok


def test_a_token_answer_pointing_at_this_machine_is_never_dialled(app_link_home):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    paired_device(SCOPE_A, relay_member=MEMBER)
    connect = FakeConnect()
    c = _connector(FakeHttp({"POST /v1/relay/token": [FakeResponse(200, {
        "token": "t", "url": "wss://127.0.0.1:8443/ws", "expiresAt": 1_800_000_600})]}), connect)

    async def _go():
        await c.tick()
        await _until_done(c._ws_task)
    asyncio.run(_go())
    assert connect.upgrades == [] and c.last_error == "bad_url"


def test_a_fresh_claim_ends_the_hold_of_a_revoked_instance(app_link_home):
    c = _connector(FakeHttp({"POST /v1/relay/claim": [_claimed(secret="vrs_new", instance="inst-2")]}))
    c.after_close(4003)
    assert c._hold_until == float("inf")
    _relay_qr()
    _run(lambda: c.claim_tick(c.clock()))
    assert c._hold_until == 0.0 and channel_secret("veyllo_app", "relay_secret") == "vrs_new"


def test_a_secret_that_cannot_be_stored_is_a_visible_state(app_link_home, monkeypatch):
    import vaf.core.channel_secrets as cs

    def _broken(*a, **k):
        raise OSError("key ring locked")
    monkeypatch.setattr(cs, "set_channel_secret", _broken)
    _relay_qr()
    c = _connector(FakeHttp({"POST /v1/relay/claim": [_claimed()]}))
    _run(lambda: c.claim_tick(c.clock()))
    assert c.state == "secret_not_stored" and c.status()["last_error"] == "secret_not_stored"
    assert pairing.current(SCOPE_A)["relay_error"] == "secret_not_stored"
    assert pairing.current(SCOPE_A)["state"] == "issued"
    from vaf.core import health
    # Exactly as the failure leaves it: the first claim, no device and no instance yet.
    assert devices.all_devices() == []
    row = health.app_link_check(c.status())
    assert row is not None and row["status"] == health.DEGRADED
    assert "`vaf secure status`" in row["reason"]


def test_relay_bytes_are_fed_off_the_connection_loop(app_link_home, monkeypatch):
    import threading

    from vaf.core.app_link import session as sess
    seen = []
    real_feed = sess.LinkSession.feed
    monkeypatch.setattr(sess.LinkSession, "feed",
                        lambda self, data: (seen.append(threading.current_thread().name),
                                            real_feed(self, data)))
    http, connect = _connected(app_link_home)
    c = _connector(http, connect)

    async def _go():
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        connect.last.push(b"\x01" + bytes.fromhex(CID) + b"\x16\x03\x01\x02\x00" + b"\x01" * 3)
        assert await async_wait_until(lambda: seen)
        connect.last.close_from_relay(1000)
        await _until_done(task)
    asyncio.run(_go())
    assert seen and threading.main_thread().name not in seen


def test_closed_sessions_leave_the_link(app_link_home):
    link = relay.RelayLink(lambda frame: None, "r9")
    link.on_binary(b"\x01" + bytes.fromhex(CID) + b"\x16\x03\x01\x02\x00" + b"\x01" * 3)
    session = link.sessions[bytes.fromhex(CID)]
    session.close("gone", bye=False)
    link.on_binary(b"\x01" + bytes.fromhex("cd" * 16) + b"\x16\x03\x01\x02\x00" + b"\x01" * 3)
    assert bytes.fromhex(CID) not in link.sessions


def test_each_half_of_the_url_check_holds_on_its_own(monkeypatch):
    from vaf.network import egress
    answers = {"evil.example": ["93.184.216.34"], "relay.test": ["192.168.1.10"]}
    monkeypatch.setattr(egress, "_resolve", lambda host, port: answers[host])
    # A public host that is not the relay: refused by the host rule alone.
    assert relay.ws_destination("wss://evil.example/v1/connect/i", "https://relay.test") is None
    # The relay's own name resolving into the LAN (DNS rebinding): refused by the address rule.
    assert relay.ws_destination("wss://relay.test/v1/connect/i", "https://relay.test") is None


def test_the_connection_goes_to_the_checked_address(app_link_home, monkeypatch):
    http, connect = _connected(app_link_home)
    c = _connector(http, connect)

    async def _go():
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        connect.last.close_from_relay(1000)
        await _until_done(task)
    asyncio.run(_go())
    assert connect.addresses == ["93.184.216.34"]
    # The real dialler pins it: TCP to that address, TLS checked against the name.
    seen = {}
    monkeypatch.setattr(relay, "_relay_connect_class", lambda: lambda url, **kw: seen.update(kw) or "ctx")
    monkeypatch.setattr("vaf.network.binding.system_proxy_for", lambda scheme, host: None)
    relay._default_ws_connect("wss://relay.test/v1/connect/i", {"Authorization": "x"}, "93.184.216.34")
    assert seen["host"] == "93.184.216.34" and seen["server_hostname"] == "relay.test"
    assert seen["port"] == 443 and seen["proxy"] is None


def test_the_name_is_resolved_off_the_loop(app_link_home, monkeypatch):
    import threading
    threads = []
    real = relay.ws_destination
    monkeypatch.setattr(relay, "ws_destination",
                        lambda url, base: threads.append(threading.current_thread().name) or real(url, base))
    http, connect = _connected(app_link_home)
    c = _connector(http, connect)

    async def _go():
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        connect.last.close_from_relay(1000)
        await _until_done(task)
    asyncio.run(_go())
    assert threads and threading.main_thread().name not in threads


def test_workers_of_gone_sessions_end(app_link_home, monkeypatch):
    """(a) A frame for a new cid prunes the closed sessions before it, so their workers end:
    after each frame the worker table holds that cid alone, sampled while the keepalive has
    provably not run (its timer is held by the gate). (b) One keepalive round prunes the last
    closed session, which gets no further frame. MUTATION: drop `self._prune()` in
    `RelayLink.on_binary` - red (several cids); drop `link._prune()` in `_keepalive` - red
    (the table never empties); drop `self._gone(cid)` in `_drop` - red (workers stay)."""
    gate = KeepaliveGate.install(monkeypatch, relay)
    http, connect = _connected(app_link_home)
    c = _connector(http, connect)
    cids = [bytes([i + 1]) * 16 for i in range(5)]
    record = []

    async def _go():
        await c.tick()
        task = c._ws_task
        await _until_connected(c)
        link = c._link
        for cid in cids:
            # A garbage handshake: the session closes at once, in the executor.
            connect.last.push(b"\x01" + cid + b"\x16\x03\x01\x00\x05hello")
            assert await async_wait_until(lambda: cid in link.sessions)
            record.append(sorted(c._feeders))
            assert await async_wait_until(lambda: link.sessions[cid].closed)
        assert gate.taken == 0, "the keepalive ran during the frame phase"
        gate.release()
        assert await async_wait_until(lambda: not c._feeders), sorted(c._feeders)
        connect.last.close_from_relay(1000)
        await _until_done(task)
    asyncio.run(_go())
    assert record == [[cid] for cid in cids]


def test_a_relay_refusal_names_the_next_step():
    text = relay.admin_failure("rotate:500")
    assert "nothing was changed" in text and "`vaf relay status`" in text


def test_failure_reasons():
    """One classification for the terminal, the route and the web UI."""
    cases = {"not_set_up": "not_set_up", "unreachable:ConnectError": "unreachable",
             "unreachable:TimeoutException": "unreachable", "rotate:409": "refused",
             "dissolve:500": "refused", "rotate:no_secret": "refused", "": "refused",
             "busy:41": "busy"}
    for code, reason in cases.items():
        assert relay.failure_reason(code) == reason, code
    assert set(cases.values()) == set(relay.FAILURE_REASONS)
    assert relay.admin_failure("busy:41") == ("The Veyllo relay is busy; nothing was changed. "
                                              "Try again in 41 seconds.")
    assert relay.busy_seconds("busy:41") == 41 and relay.busy_seconds("rotate:409") is None
    # The relay's own code stays for support, labelled, at the end of the sentence.
    assert relay.admin_failure("rotate:500").endswith("(relay answer: rotate:500).")
    assert "could not be reached" in relay.admin_failure("unreachable:ConnectError")
    assert relay.admin_failure("not_set_up").startswith("No relay is set up")


# ── every outcome of a notice is logged, every relay wait is honoured ─────────────────

def _notify_once(app_link_home, response):
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    row = paired_device(SCOPE_A, relay_member=MEMBER)[0]
    devices.outbox_add(row["device_id"], "m1")
    http = FakeHttp({"POST /v1/relay/notify": response if callable(response) else [response]})
    c = _connector(http)
    c.schedule_notify(devices.get(row["device_id"]))
    c.clock.now += 31
    _run(lambda: c.notify_tick(c.clock()))
    return c, http, row


class _BrokenBody(FakeResponse):
    def json(self):
        raise ValueError("not JSON")


@pytest.mark.parametrize("response,line", [
    (FakeResponse(200), "HTTP 200"),
    (FakeResponse(404, {"code": "not_reachable"}), "HTTP 404 (not_reachable)"),
    (FakeResponse(429, {"code": "rate_limited", "member": MEMBER}), "HTTP 429 (rate_limited)"),
    (FakeResponse(503, {"error": "unavailable"}), "HTTP 503 (unavailable)"),
    (FakeResponse(400, {"code": "bad\ncode " + MEMBER}), "HTTP 400"),
    (_BrokenBody(502), "HTTP 502"),
    ("raise", "failed: ConnectError"),
])
def test_every_notify_outcome_is_logged(app_link_home, caplog, response, line):
    """Whether a push reached the device could not be settled because nothing was logged.
    Each attempt is one info line: the device's first 8 characters, the status and the relay's
    code, or the exception's class; never the member, the secret or a body. MUTATION: drop the
    `_ERROR_CODE` check, or log `row["relay_member"]` - red."""
    import logging

    import httpx
    caplog.set_level(logging.INFO, logger="vaf.core.app_link.relay")
    if response == "raise":
        def response(call):
            raise httpx.ConnectError("relay.test:443 down, member " + MEMBER)
    _c, http, row = _notify_once(app_link_home, response)
    assert len(http.calls) == 1
    lines = [r.getMessage() for r in caplog.records if "relay notify" in r.getMessage()]
    assert len(lines) == 1, lines
    assert lines[0].startswith(f"app link: relay notify for device {row['device_id'][:8]}")
    assert lines[0].endswith(line)
    assert MEMBER not in caplog.text and "vrs_known" not in caplog.text
    assert "\n" not in lines[0] and "(bad" not in lines[0]


@pytest.mark.parametrize("code,header,wait", [(429, "17", 17), (503, "45", 45), (429, None, 60),
                                               (503, None, 30)])
def test_notify_honours_retry_after(app_link_home, code, header, wait):
    """A notice the relay refused with 429 or 503 did not go out: it is due again after the
    relay's `retry-after`, not after the fixed five minutes. MUTATION: keep
    `NOTIFY_EVERY_SECONDS` on 429/503 - red."""
    headers = {"retry-after": header} if header else {}
    c, http, row = _notify_once(app_link_home, FakeResponse(code, {}, headers))
    http.script["POST /v1/relay/notify"] = [FakeResponse(200)]
    c.clock.now += wait - 1
    _run(lambda: c.notify_tick(c.clock()))
    assert len(http.calls) == 1
    c.clock.now += 2
    _run(lambda: c.notify_tick(c.clock()))
    assert len(http.calls) == 2
    # A notice that went out keeps the five-minute rhythm.
    c.clock.now += relay.NOTIFY_EVERY_SECONDS - 1
    _run(lambda: c.notify_tick(c.clock()))
    assert len(http.calls) == 2


def test_token_429_holds(app_link_home):
    """MUTATION: let a token 429 fall into the generic backoff again - red."""
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    paired_device(SCOPE_A, relay_member=MEMBER)
    connect = FakeConnect()
    c = _connector(FakeHttp({"POST /v1/relay/token": [
        FakeResponse(429, {"code": "rate_limited"}, {"retry-after": "90"})]}), connect)

    async def _go():
        await c.tick()
        await _until_done(c._ws_task)
    asyncio.run(_go())
    assert c.state == "unavailable" and c.last_error == "rate_limited"
    assert c._hold_until == c.clock.now + 90 and connect.upgrades == []


def test_member_delete_honours_retry_after(app_link_home):
    """MUTATION: treat a 429 like any failure (exponential backoff, 2 s) - red."""
    set_channel_secret("veyllo_app", "relay_secret", "vrs_known")
    row = paired_device(SCOPE_A, relay_member=MEMBER)[0]
    devices.remove_device(row["device_id"], by="alice", reason="lost")
    http = FakeHttp({"DELETE /v1/relay/members": [FakeResponse(429, {}, {"retry-after": "40"}),
                                                  FakeResponse(204)]})
    c = _connector(http)
    _run(lambda: c.reconcile_members(c.clock()))
    c.clock.now += 39
    _run(lambda: c.reconcile_members(c.clock()))
    assert len(http.calls) == 1 and devices.tombstones() == [MEMBER]
    c.clock.now += 2
    _run(lambda: c.reconcile_members(c.clock()))
    assert len(http.calls) == 2 and devices.tombstones() == []
    assert f"{MEMBER}:n" not in c._members_retry, "the relay's own wait is no failed try"


@pytest.mark.parametrize("action,path", [("rotate", "POST /v1/relay/instance"),
                                         ("dissolve", "DELETE /v1/relay/instance")])
def test_admin_calls_hold_after_429(app_link_home, action, path):
    """An admin action the relay answered 429 or 503 says it is busy and for how long, and a
    second one before the wait is over makes no request. MUTATION: drop the
    `_admin_hold_until` check - red."""
    set_channel_secret("veyllo_app", "relay_secret", "vrs_old")
    app_link_home.set_block(relay_instance_id="inst-1")
    http = FakeHttp({path: [FakeResponse(429, {}, {"retry-after": "41"}),
                            FakeResponse(200, {"secret": "vrs_new"})]})
    c = _connector(http)
    assert asyncio.run(getattr(c, action)(username="admin")) is False
    assert c.last_error == "busy:41" and relay.failure_reason(c.last_error) == "busy"
    c.clock.now += 30
    assert asyncio.run(getattr(c, action)(username="admin")) is False
    assert len(http.calls) == 1 and c.last_error == "busy:11"
    c.clock.now += 12
    assert asyncio.run(getattr(c, action)(username="admin")) is True
    assert len(http.calls) == 2


@pytest.mark.parametrize("header,wait", [("Infinity", 60), ("1e309", 60), ("nan", 60),
                                         ("-inf", 60), ("999999", relay.RETRY_AFTER_MAX_SECONDS)])
def test_a_retry_after_that_is_no_finite_number_is_bounded(app_link_home, header, wait):
    """A relay `retry-after` of Infinity, 1e309 or nan must not hold the relay forever or make
    the rounding of `busy:<seconds>` raise. MUTATION: drop the `math.isfinite` check (or the
    upper bound) in `_retry_after` - red."""
    set_channel_secret("veyllo_app", "relay_secret", "vrs_old")
    app_link_home.set_block(relay_instance_id="inst-1")
    http = FakeHttp({"POST /v1/relay/instance": [FakeResponse(429, {}, {"retry-after": header}),
                                                 FakeResponse(200, {"secret": "vrs_new"})]})
    c = _connector(http)
    assert asyncio.run(c.rotate(username="admin")) is False
    assert c.last_error == f"busy:{wait}"
    c.clock.now += wait - 1
    assert asyncio.run(c.rotate(username="admin")) is False and c.last_error == "busy:1"
    c.clock.now += 2
    assert asyncio.run(c.rotate(username="admin")) is True


def test_the_proxy_is_passed_explicitly(monkeypatch):
    """Behind a site proxy the connector hands websockets that proxy, so websockets does not
    decide a second time from the environment; without one it pins the checked address.
    MUTATION: leave `proxy` unset on the proxy path - red."""
    seen = {}
    monkeypatch.setattr(relay, "_relay_connect_class", lambda: lambda url, **kw: seen.update(kw) or "ctx")
    monkeypatch.setattr("vaf.network.binding.system_proxy_for",
                        lambda scheme, host: "http://proxy.test:3128")
    relay._default_ws_connect("wss://relay.test/v1/connect/i", {"Authorization": "x"}, "93.184.216.34")
    assert seen["proxy"] == "http://proxy.test:3128" and "host" not in seen
    assert not hasattr(relay, "ws_url_allowed")


def _closed_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("route", ["proxy", "pinned", "plain"])
def test_the_installed_websockets_takes_every_dial(monkeypatch, route):
    """A real dial, construction not intercepted: each route's keywords must reach the socket
    and fail only on the refused port. websockets 14.x hands `proxy` on to
    loop.create_connection, which raises TypeError before any connect (measured on 14.2); the
    manifests floor it at 15.0. MUTATION: add an unknown keyword to the route, or pass the
    proxy as `proxy_url` - red (TypeError)."""
    port = _closed_port()
    proxy = f"http://127.0.0.1:{port}" if route == "proxy" else None
    monkeypatch.setattr("vaf.network.binding.system_proxy_for", lambda scheme, host: proxy)
    if route == "pinned":
        url, address = f"wss://relay.test:{port}/v1/connect/i", "127.0.0.1"
    else:
        url, address = f"wss://127.0.0.1:{port}/v1/connect/i", None

    async def _dial():
        async with relay._default_ws_connect(url, {"Authorization": "x"}, address):
            pass
    with pytest.raises(OSError):
        asyncio.run(_dial())


def test_a_redirect_goes_only_to_the_relays_own_origin():
    """websockets refuses a cross-origin redirect only while host and port are pinned; behind a
    proxy nothing is pinned. MUTATION: return `super().process_redirect(exc)` unchanged - red."""
    from websockets.datastructures import Headers
    from websockets.exceptions import InvalidStatus, SecurityError
    from websockets.http11 import Response

    def _redirect(location):
        return InvalidStatus(Response(302, "Found", Headers({"Location": location})))
    dial = relay._relay_connect_class()("wss://relay.test/v1/connect/i", proxy="http://proxy.test:3128")
    assert dial.process_redirect(_redirect("/v1/connect/other")) == "wss://relay.test/v1/connect/other"
    assert isinstance(dial.process_redirect(_redirect("wss://evil.example/x")), SecurityError)
    assert isinstance(dial.process_redirect(_redirect("wss://relay.test:8443/x")), SecurityError)
