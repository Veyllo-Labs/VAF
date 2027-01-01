# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract tests for the security-overview sandbox status derivation.

The dashboard's traffic light depends on these exact semantics:
ok (container-enforced, running or ephemeral-on-demand), warn (docker down ->
execution blocked, fail-closed), and honest hardening booleans derived from the
LIVE docker inspect payload rather than compose claims.
"""
import types

import pytest

from vaf.api.security_routes import collect_sandbox_status, derive_sandbox_status


def _inspect_payload(running=True, cap_drop=("ALL",), sec_opt=("no-new-privileges:true",),
                     memory=536870912, nano_cpus=500000000, networks=("vaf-env-net-ab12cd34",),
                     user="1000:1000", cap_add=(), pids=512):
    """One sandbox environment as `docker inspect` reports it."""
    return {
        "State": {"Running": running},
        "Config": {"User": user},
        "HostConfig": {
            "CapDrop": list(cap_drop),
            "CapAdd": list(cap_add) or None,
            "SecurityOpt": list(sec_opt),
            "Memory": memory,
            "NanoCpus": nano_cpus,
            "PidsLimit": pids,
        },
        "NetworkSettings": {"Networks": {n: {} for n in networks}},
    }


def test_running_hardened_environments_are_ok():
    s = derive_sandbox_status(True, [_inspect_payload(),
                                     _inspect_payload(networks=("vaf-env-net-ef56ab78",), memory=1073741824)])
    assert s["state"] == "ok"
    assert s["reason"] == "container_running"
    assert s["container_running"] is True and s["environments"] == 2
    h = s["hardening"]
    assert h["cap_drop_all"] is True
    assert h["no_new_privileges"] is True
    assert h["non_root"] is True
    assert h["isolated_network"] is True
    assert h["memory_bytes"] == 1073741824
    assert h["networks"] == ["vaf-env-net-ab12cd34", "vaf-env-net-ef56ab78"]


def test_docker_down_is_warn_fail_closed():
    """Daemon down: executions are BLOCKED (fail-closed) -> attention, not critical."""
    s = derive_sandbox_status(False, None)
    assert s["state"] == "warn"
    assert s["reason"] == "docker_unavailable"
    assert s["container_running"] is False


def test_no_running_environment_is_still_enforced():
    """Environments start on demand with the same hardening."""
    for inspects in (None, [], [_inspect_payload(running=False)]):
        s = derive_sandbox_status(True, inspects)
        assert s["state"] == "ok"
        assert s["reason"] == "ephemeral_on_demand"
        assert s["container_running"] is False


def test_the_root_lanes_six_capabilities_are_the_only_ones_an_environment_may_add():
    """MUTATION: drop the CapAdd check - red: an environment with NET_ADMIN read as hardened."""
    from vaf.core.environments import ROOT_LANE_CAPS
    lane = derive_sandbox_status(True, [_inspect_payload(cap_add=ROOT_LANE_CAPS)])
    assert lane["hardening"]["cap_drop_all"] is True
    more = derive_sandbox_status(True, [_inspect_payload(cap_add=ROOT_LANE_CAPS + ("NET_ADMIN",))])
    assert more["hardening"]["cap_drop_all"] is False


@pytest.mark.parametrize("weak, field", [
    ({"cap_drop": ()}, "cap_drop_all"),
    ({"sec_opt": ()}, "no_new_privileges"),
    ({"user": ""}, "non_root"),
    ({"user": "0:0"}, "non_root"),
    ({"networks": ("vaf-env-net-ab12cd34", "vaf-network")}, "isolated_network"),
    ({"networks": ("bridge",)}, "isolated_network"),
])
def test_one_weakened_environment_spoils_the_flag(weak, field):
    """A flag is reported True only when EVERY running environment carries it.
    MUTATION: report the first environment's hardening only - red."""
    s = derive_sandbox_status(True, [_inspect_payload(), _inspect_payload(**weak)])
    assert s["hardening"][field] is False
    # MUTATION: keep the state ok whatever the flags say - red.
    assert s["state"] == "warn" and s["reason"] == "hardening_incomplete"
    assert derive_sandbox_status(True, [_inspect_payload()])["state"] == "ok"


@pytest.mark.parametrize("unlimited", [{"memory": 0}, {"nano_cpus": 0}, {"pids": 0}, {"pids": -1}])
def test_an_environment_without_its_limits_is_weak(unlimited):
    """One unlimited environment can take the whole machine. MUTATION: leave the limits out
    of the weak flags - red."""
    s = derive_sandbox_status(True, [_inspect_payload(), _inspect_payload(**unlimited)])
    assert s["hardening"]["limits"] is False and s["state"] == "warn"
    full = derive_sandbox_status(True, [_inspect_payload()])
    assert full["hardening"]["limits"] is True and full["hardening"]["pids_limit"] == 512


def test_unlisted_environments_are_unmeasured_never_green(monkeypatch):
    """docker answers but `docker ps` for the environments fails. MUTATION: read the failed
    listing as an empty one - red: the tile went green while nothing had been measured."""
    import vaf.api.security_routes as sr
    s = collect_sandbox_status(docker_probe=lambda: True, inspect_probe=lambda: None)
    assert s["state"] == "nodata"
    monkeypatch.setattr(sr, "_docker_available", lambda: True)
    monkeypatch.setattr(sr, "_environment_container_ids", lambda: None)
    assert sr.collect_docker_isolation() is None


def test_the_registries_proxy_is_no_environment_but_its_ports_are_looked_at(monkeypatch):
    """It shares the environment label without an id, runs with no CPU limit and on a
    network of its own. MUTATION: list by the environment label alone - red: the tile went
    amber whenever a registries environment ran."""
    import vaf.api.security_routes as sr
    from vaf.core import containers
    from vaf.core.environments import LABEL, PROXY_CONTAINER
    seen = {}
    monkeypatch.setattr(containers, "docker", lambda args, timeout=60, **kw:
                        seen.setdefault("ps", args) and types.SimpleNamespace(returncode=0, stdout="abc\n", stderr=""))
    assert sr._environment_container_ids() == ["abc"]
    assert f"label={LABEL}.id" in seen["ps"] and f"label={LABEL}=1" in seen["ps"]
    looked = {}
    monkeypatch.setattr(sr, "_docker_available", lambda: True)
    monkeypatch.setattr(sr, "inspect_containers", lambda names: looked.setdefault("names", names) and [])
    sr.collect_docker_isolation()
    assert PROXY_CONTAINER in looked["names"] and "abc" in looked["names"]


def test_a_sandbox_on_the_internal_network_warns():
    """MUTATION: leave the state to LAN exposure alone - red."""
    from vaf.api.security_routes import derive_docker_isolation
    inside = {"Name": "/vaf-env-ab12-cd34", "State": {"Running": True},
              "NetworkSettings": {"Networks": {"vaf-network": {}}}, "HostConfig": {}}
    assert derive_docker_isolation([inside])["state"] == "warn"
    apart = dict(inside, NetworkSettings={"Networks": {"vaf-env-net-cd34": {}}})
    assert derive_docker_isolation([apart])["state"] == "ok"


def test_collect_uses_probes_and_skips_inspect_when_docker_down():
    calls = {"inspect": 0}

    def fake_inspect():
        calls["inspect"] += 1
        return [_inspect_payload()]

    s = collect_sandbox_status(docker_probe=lambda: False, inspect_probe=fake_inspect)
    assert s["state"] == "warn"
    assert calls["inspect"] == 0  # no pointless inspect when the daemon is gone

    s2 = collect_sandbox_status(docker_probe=lambda: True, inspect_probe=fake_inspect)
    assert s2["state"] == "ok" and calls["inspect"] == 1


def test_dir_size_bounded(tmp_path):
    from vaf.api.security_routes import dir_size_bounded
    (tmp_path / "a").write_bytes(b"x" * 100)
    sub = tmp_path / "sub"; sub.mkdir()
    (sub / "b").write_bytes(b"y" * 50)
    # symlink loops must be skipped, not followed
    try:
        (tmp_path / "loop").symlink_to(tmp_path)
    except OSError:
        pass
    info = dir_size_bounded(tmp_path)
    assert info["size_bytes"] == 150 and info["files"] == 2 and info["truncated"] is False


def test_dir_size_bounded_cap(tmp_path):
    from vaf.api.security_routes import dir_size_bounded
    for i in range(5):
        (tmp_path / f"f{i}").write_bytes(b"z")
    info = dir_size_bounded(tmp_path, file_cap=3)
    assert info["truncated"] is True and info["files"] == 3


def _container(name, networks=("vaf-network",), bindings=None, running=True):
    return {
        "Name": f"/{name}",
        "State": {"Running": running},
        "NetworkSettings": {"Networks": {n: {} for n in networks}},
        "HostConfig": {"PortBindings": bindings or {}},
    }


def test_docker_isolation_all_loopback_is_ok():
    from vaf.api.security_routes import derive_docker_isolation
    d = derive_docker_isolation([
        _container("vaf-memory-db", bindings={"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]}),
        _container("vaf-env-ab12cd34ef56-scratch", networks=("vaf-env-net-s-ab12cd34ef56",)),
        _container("vaf-browser", networks=("vaf-browser-network",), bindings={"9222/tcp": [{"HostIp": "127.0.0.1", "HostPort": "9222"}]}),
    ])
    assert d["state"] == "ok" and d["any_lan_exposed"] is False
    assert d["sandbox_off_internal"] is True


def test_docker_isolation_flags_lan_exposed_binding():
    """A port bound to 0.0.0.0 (or empty HostIp) is reachable from the LAN -> warn."""
    from vaf.api.security_routes import derive_docker_isolation
    d = derive_docker_isolation([
        _container("vaf-memory-db", bindings={"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5432"}]}),
    ])
    assert d["state"] == "warn" and d["any_lan_exposed"] is True
    assert d["containers"][0]["lan_exposed"] is True


def test_docker_isolation_sandbox_on_internal_net_is_not_isolated():
    from vaf.api.security_routes import derive_docker_isolation
    d = derive_docker_isolation([
        _container("vaf-env-ab12cd34ef56-0a1b2c3d", networks=("vaf-env-net-y", "vaf-network")),
        _container("vaf-env-ab12cd34ef56-scratch", networks=("vaf-env-net-x",)),
    ])
    # The weak one first: a later, well-isolated one must not overwrite the verdict.
    assert d["sandbox_off_internal"] is False, "one environment on the internal net spoils it"
    d = derive_docker_isolation([
        _container("vaf-env-ab12cd34ef56-scratch", networks=("vaf-env-net-x",),
                   bindings={"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]}),
    ])
    assert d["sandbox_off_internal"] is False, "an environment publishes no port"
    assert derive_docker_isolation([_container("vaf-memory-db")])["sandbox_off_internal"] is None


def test_workspace_metrics_aggregate_per_user(tmp_path):
    """Folders aggregate PER USER: username dirs directly, uid8/scope_ dirs via the
    map; legacy project dirs land in the unassigned bucket; hidden dirs skipped."""
    from vaf.api.security_routes import UNASSIGNED, collect_workspace_metrics
    users = tmp_path / "users"; users.mkdir()
    (users / "alice").mkdir(); (users / "alice" / "a").write_bytes(b"x" * 100)
    (users / "scope_ab12cd34").mkdir(); (users / "scope_ab12cd34" / "b").write_bytes(b"y" * 50)
    projects = tmp_path / "VAF_Projects"; projects.mkdir()
    (projects / "ab12cd34").mkdir(); (projects / "ab12cd34" / "c").write_bytes(b"z" * 25)
    (projects / "Legacy Project").mkdir(); (projects / "Legacy Project" / "d").write_bytes(b"w" * 10)
    (projects / ".git").mkdir(); (projects / ".git" / "e").write_bytes(b"v" * 999)

    out = collect_workspace_metrics(names_by_key={"ab12cd34": "bob"}, roots=[("users", users), ("projects", projects)])
    assert out["workspace_count"] == 4 and out["total_size_bytes"] == 185  # .git skipped
    by_name = {u["name"]: u for u in out["user_folders"]}
    assert by_name["alice"]["folders"] == 1 and by_name["alice"]["size_bytes"] == 100
    # scope_ab12cd34 (users root) + ab12cd34 (projects root) merge under "bob"
    assert by_name["bob"]["folders"] == 2 and by_name["bob"]["size_bytes"] == 75
    assert by_name[UNASSIGNED]["folders"] == 1 and by_name[UNASSIGNED]["size_bytes"] == 10


def test_channels_status_derivation():
    """The module answers one question: can somebody nobody authorized talk to the agent?
    That is the channel switch now, not the ingress mode the expert doors used to set: a
    stored `permissive` is read once and coerced, so warning about it would point at a key
    nothing writes any more. MUTATION: derive the warning from `mode` again and the first
    assertion goes red, because the open channel is the only one that warns."""
    from vaf.api.security_routes import derive_channels_status
    channels = [
        {"name": "telegram", "enabled": True, "paired": 3, "last_ts": 123.0, "open": False},
        {"name": "whatsapp", "enabled": True, "paired": 1, "last_ts": None, "open": True},
        {"name": "discord", "enabled": False, "paired": 0, "last_ts": None, "open": True},
    ]
    out = derive_channels_status(channels)
    # an ENABLED open channel -> warn; a disabled open one alone would not
    assert out["state"] == "warn" and out["any_open"] is True
    tg = next(c for c in out["channels"] if c["name"] == "telegram")
    assert tg["paired"] == 3 and tg["open"] is False
    assert "any_permissive" not in out and all("mode" not in c for c in out["channels"]), \
        "the mode is one value and decides nothing; a module showing it would show a constant"
    # Posture only: a refused sender is channel traffic, not a number on this module.
    assert "rejected_today" not in out and all("rejected_today" not in c for c in out["channels"])

    out_ok = derive_channels_status([dict(channels[0]), dict(channels[2])])
    assert out_ok["state"] == "ok" and out_ok["any_open"] is False


def test_every_front_office_channel_counts_as_the_perimeter():
    """The module answers "can somebody nobody authorized talk to the agent?", and mail has the
    same switch as the messengers: an open mail channel answers a verified stranger. The list
    used to be a hand-kept trio, so a perimeter with mail wide open reported "ok".

    MUTATION: put the three messenger names back in place of FRONT_OFFICE_CHANNELS and the mail
    assertion goes red.
    """
    from vaf.core.channel_ingress_policy import FRONT_OFFICE_CHANNELS, set_front_office
    from vaf.core.security_misconfig import collect_security_findings

    for channel in FRONT_OFFICE_CHANNELS:
        cfg = {"channel_ingress_policy": set_front_office(None, True, channel)}
        codes = {f["code"] for f in collect_security_findings(cfg)}
        assert f"{channel}_open_to_new_senders" in codes, channel
    closed = {"channel_ingress_policy": set_front_office(None, False)}
    assert not [c for c in (f["code"] for f in collect_security_findings(closed))
                if c.endswith("_open_to_new_senders")]
    # Mail says what is true of mail: only a verified sender, and the answer waits as a draft.
    mail = collect_security_findings({"channel_ingress_policy": set_front_office(None, True, "email")})
    text = next(f["message"] for f in mail if f["code"] == "email_open_to_new_senders")
    assert "verified" in text and "draft" in text


def test_guardrails_derivation_shape_and_unrestricted_passthrough():
    from vaf.api.security_routes import derive_guardrails_status
    out = derive_guardrails_status(
        {"plan_gate": True, "proactive_reply_gate": True, "ask_first_drain_gate": False, "channel_tools_unrestricted": True},
        {"total": 40, "read": 20, "write": 12, "dangerous": 6, "system": 2, "admin_only": 2, "channel_restricted": 7},
        {"trusted_dirs": ["/home/user/proj"], "allow_always_tools": ["run_command"]},
    )
    # deliberate: unrestricted flag surfaces but the module stays ok (default-True
    # must not amber every install - row-level warning only)
    assert out["state"] == "ok" and out["channel_tools_unrestricted"] is True
    assert out["confirmation_gate"] is True  # structural, always on
    assert out["tools"]["dangerous"] == 6 and out["tools"]["total"] == 40
    assert out["trust"]["allow_always_tools"] == ["run_command"]
    assert out["ask_first_drain_gate"] is False


def test_skills_status_derivation():
    from vaf.api.security_routes import derive_skills_status
    skills = {
        "clean-one": {"scan": {"score": 0, "level": "clean", "count": 0}},
        "risky": {"scan": {"score": 20, "level": "medium", "count": 2}},
        "no-scan-block": {},
    }
    events = [{"kind": "skill_blocked"}, {"kind": "skill_blocked"}, {"kind": "skill_override"}, {"kind": "skill_scan_alert"}, {"kind": "skill_quarantined"}]
    out = derive_skills_status(skills, events, {"ts": "2026-01-01T00:00:00", "scanned": 3})
    assert out["state"] == "warn" and out["worst"] == "medium"
    assert out["counts"]["clean"] == 2 and out["counts"]["medium"] == 1  # missing scan counts as clean
    assert out["blocked_today"] == 2 and out["overrides_today"] == 1 and out["alerts_today"] == 2  # scan_alert + quarantined
    assert out["skills"][0]["id"] == "risky"  # riskiest first

    out_high = derive_skills_status({"bad": {"scan": {"score": 90, "level": "high", "count": 5}}}, [], None)
    assert out_high["state"] == "critical"


def test_an_unreadable_hardening_result_is_unmeasured_not_green():
    """A field docker answered in a shape the derivation cannot read emptied the hardening,
    and an empty one fell through to "ok". MUTATION: go back to hardening = {} - red."""
    from vaf.api.security_routes import derive_sandbox_status
    broken = {"State": {"Running": True},
              "HostConfig": {"CapDrop": ["ALL"], "Memory": "lots", "NanoCpus": 1, "PidsLimit": 1},
              "Config": {"User": "1000:1000"},
              "NetworkSettings": {"Networks": {"vaf-env-net-ab12cd34": {}}}}
    out = derive_sandbox_status(True, [broken])
    assert out["state"] == "nodata" and out["reason"] == "hardening_unreadable"
    assert out["container_running"] is True and out["environments"] == 1
