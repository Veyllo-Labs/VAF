# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Admin-only security overview API for the Logs "Overview" dashboard.

GET /api/security/overview -> aggregated protection-module status. Starts with
the code-sandbox block (live `docker inspect` of the running sandbox
environments: the actually-enforced hardening, not the configured claims);
further modules (isolation, phishing, findings, ...) join this response as
their dashboard rows are wired.

Design rules carried over from the dashboard plan:
- Admin-gated like /api/logs (an unauthenticated localhost caller is floored to
  admin by the auth middleware in genuine single-user mode, so the desktop
  window keeps working).
- The status derivation is a pure function over the probe results so it is
  unit-testable without Docker (pattern: vaf/harness/display_platform.py).
- Absent data is reported as absent ("state": "nodata"), never as a green
  default - the dashboard's honesty floor depends on it.
"""
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from vaf.api.user_routes import GrantRevokeRequest, require_admin
from vaf.auth.caller import request_account, signed_in_identity
from vaf.auth.crypto import KeyStoreUnavailable
from vaf.auth.keys_answer import KeysRoute
from vaf.core.account_names import ACCOUNT_FOLDER, account_key, account_parts
from vaf.core.channels import CHAT_CHANNELS
from vaf.core.security_events import read_security_events
from vaf.core.service_health import inspect_containers
from vaf.core.service_stack import SERVICES, is_docker_daemon_running

router = APIRouter(prefix="/api/security", tags=["security"], route_class=KeysRoute)

# The internal network postgres and redis live on; no sandbox may join it.
_INTERNAL_NETWORK = "vaf-network"


def _docker_available() -> bool:
    """True when the docker daemon answers."""
    return is_docker_daemon_running()


def _environment_container_ids() -> Optional[List[str]]:
    """Every running sandbox environment container, whoever owns it (the dashboard is
    the admin's view of the machine). None when docker could not be asked: that is an
    unmeasured state, not an empty machine. An environment carries an id label; the
    registries proxy shares the environment label but has none, and is not an environment
    (no CPU limit, a network of its own: it would read as weak hardening)."""
    try:
        from vaf.core import containers
        from vaf.core.environments import LABEL
        r = containers.docker(["ps", "-q", "--filter", f"label={LABEL}=1",
                               "--filter", f"label={LABEL}.id",
                               "--filter", "status=running"], timeout=10)
        if r.returncode != 0:
            return None
        return [line.strip() for line in (r.stdout or "").splitlines() if line.strip()]
    except Exception:
        return None


def _inspect_environments() -> Optional[List[Dict[str, Any]]]:
    """Raw `docker inspect` JSON for the running sandbox environments (empty when none,
    None when they could not be listed)."""
    ids = _environment_container_ids()
    return None if ids is None else inspect_containers(ids)


def derive_sandbox_status(docker_available: bool,
                          inspects: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Pure derivation of the sandbox module status from probe results.

    Code runs in per-person sandbox environments (vaf/core/environments.py), created
    on demand. States (dashboard traffic light):
      ok      -> docker up; execution is container-enforced. With environments
                 running, their hardening is read live and reported together: all
                 of them must drop every capability (adding back at most the six
                 of the coder's root lane, ROOT_LANE_CAPS), set no-new-privileges, run
                 non-root, carry a memory, CPU and process limit, and sit on a network
                 of their own. Without one running,
                 they start on demand with that same hardening.
      warn    -> docker daemon down/missing: sandboxed execution is BLOCKED.
                 Fail-closed (nothing escapes to the host), but the feature is
                 unavailable - attention, not critical. Also: a running
                 environment that misses one of the hardening flags above.
      (nodata is produced by the caller when the probe itself was impossible.)

    The field names (`container_running`, `hardening`) are the ones the shared
    vaf-sandbox container had, so the dashboard reads the environments unchanged.
    """
    if not docker_available:
        return {"state": "warn", "reason": "docker_unavailable", "container_running": False}

    running = [i for i in (inspects or []) if (i.get("State") or {}).get("Running")]
    if not running:
        return {"state": "ok", "reason": "ephemeral_on_demand", "container_running": False,
                "environments": 0}
    try:
        from vaf.core.environments import ROOT_LANE_CAPS
        cap_drop_all = no_new_privileges = non_root = own_network = limited = True
        networks: List[str] = []
        memory = cpus = pids = 0
        for ins in running:
            host_cfg = ins.get("HostConfig") or {}
            cap_drop = [str(c).upper() for c in (host_cfg.get("CapDrop") or [])]
            cap_add = {str(c).upper().replace("CAP_", "") for c in (host_cfg.get("CapAdd") or [])}
            security_opt = [str(s) for s in (host_cfg.get("SecurityOpt") or [])]
            nets = list(((ins.get("NetworkSettings") or {}).get("Networks") or {}).keys())
            user = str((ins.get("Config") or {}).get("User") or "")
            cap_drop_all &= "ALL" in cap_drop and cap_add <= set(ROOT_LANE_CAPS)
            no_new_privileges &= any("no-new-privileges" in s for s in security_opt)
            non_root &= bool(user) and user.split(":")[0] not in ("0", "root")
            own_network &= bool(nets) and _INTERNAL_NETWORK not in nets and all(
                n.startswith("vaf-env-net-") for n in nets)
            networks.extend(nets)
            own_memory = int(host_cfg.get("Memory") or 0)
            own_cpus = int(host_cfg.get("NanoCpus") or 0)
            own_pids = int(host_cfg.get("PidsLimit") or 0)
            # 0 (or docker's -1 for pids) means unlimited: one such environment can take
            # the whole machine.
            limited &= own_memory > 0 and own_cpus > 0 and own_pids > 0
            memory = max(memory, own_memory)
            cpus = max(cpus, own_cpus)
            pids = max(pids, own_pids)
        hardening = {
            "cap_drop_all": cap_drop_all,
            "no_new_privileges": no_new_privileges,
            "non_root": non_root,
            "memory_bytes": memory,
            "nano_cpus": cpus,
            "pids_limit": pids,
            "limits": limited,
            "networks": sorted(set(networks)),
            "isolated_network": own_network,
        }
    except Exception:
        # A field docker answered in a shape this cannot read: the hardening is unmeasured,
        # and an empty result must not fall through to the green below.
        return {"state": "nodata", "reason": "hardening_unreadable", "container_running": True,
                "environments": len(running)}
    weak = [k for k in ("cap_drop_all", "no_new_privileges", "non_root", "isolated_network",
                        "limits")
            if not hardening.get(k)]
    return {
        "state": "warn" if weak else "ok",
        "reason": "hardening_incomplete" if weak else "container_running",
        "container_running": True,
        "environments": len(running),
        **({"hardening": hardening} if hardening else {}),
    }


def collect_sandbox_status(
    docker_probe=_docker_available,
    inspect_probe=_inspect_environments,
) -> Dict[str, Any]:
    """Run the probes (injectable for tests) and derive the sandbox block."""
    docker_ok = docker_probe()
    inspects: Optional[List[Dict[str, Any]]] = None
    if docker_ok:
        inspects = inspect_probe()
        if inspects is None:
            # Docker answers but could not list the environments: unmeasured, never green.
            return {"state": "nodata", "reason": "environments_unlisted", "container_running": False}
    return derive_sandbox_status(docker_ok, inspects)


# ── Firewall / LAN perimeter block ───────────────────────────────────────────

# Event kinds that count as "blocked access attempts" vs "failed logins" for the
# dashboard's firewall module (source: vaf/core/security_events.py contract).
_BLOCKED_KINDS = ("ip_blocked", "unauthenticated_blocked", "token_rejected", "ws_rejected",
                  "foreign_origin_blocked")
_LOGIN_KINDS = ("login_failed", "twofa_failed", "login_throttled")

# Per-module views of the one log, for a dashboard popup that explains a module's
# own counter: the list it shows must be drawn from the same kinds the number
# above it is counted from, or a pairing event turns up under "deflected
# attempts". Only the firewall has such a popup; the shield badge opens the
# unfiltered day. Held here next to the counters rather than in the core kind
# registry because this grouping has exactly one consumer.
_MODULE_KINDS: Dict[str, tuple] = {"firewall": _BLOCKED_KINDS + _LOGIN_KINDS}


def events_for_module(events: List[Dict[str, Any]], module: str) -> List[Dict[str, Any]]:
    """Pure: the events a module's popup may list, in the order given."""
    kinds = _MODULE_KINDS[module]
    return [e for e in events if e.get("kind") in kinds]


def summarize_security_events(events: List[Dict[str, Any]]) -> Dict[str, int]:
    """Pure: count blocked-access vs failed-login events for the firewall module."""
    blocked = sum(1 for e in events if e.get("kind") in _BLOCKED_KINDS)
    logins = sum(1 for e in events if e.get("kind") in _LOGIN_KINDS)
    return {"blocked": blocked, "failed_logins": logins}


def derive_firewall_status(lan_enabled: bool, firewall_flag: bool,
                           counts: Dict[str, int]) -> Dict[str, Any]:
    """Pure derivation of the firewall/LAN-perimeter module status.

    Semantics: blocks HAPPENING is the firewall doing its job (stays ok);
    lan disabled means the remote surface is closed entirely (ok, different
    label). No warn state yet - a burst-of-failed-logins heuristic can add one
    later without changing this contract.
    """
    return {
        "state": "ok",
        "reason": "lan_enabled" if lan_enabled else "lan_disabled",
        "lan_enabled": bool(lan_enabled),
        "os_rules_enabled": bool(firewall_flag),
        "blocked_today": int(counts.get("blocked", 0)),
        "failed_logins_today": int(counts.get("failed_logins", 0)),
    }


def collect_firewall_status() -> Dict[str, Any]:
    """Read config flags + today's security events and derive the firewall block."""
    try:
        from vaf.core.config import Config
        lan_enabled = bool(Config.get("local_network_enabled", False))
        firewall_flag = bool(Config.get("local_network_firewall_enabled", True))
    except Exception:
        lan_enabled, firewall_flag = False, True
    today = datetime.now().strftime("%Y-%m-%d")
    counts = summarize_security_events(read_security_events(today, limit=1000))
    return derive_firewall_status(lan_enabled, firewall_flag, counts)


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@router.get("/alert-count")
def security_alert_count(_: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Cheap poll for the sidebar Logs notification dot: how many security
    events were recorded today and the timestamp of the newest one. Every entry
    in the security log is a rejected/blocked/failed attempt or a door opened on
    purpose (a pairing, a token for programs, a sign-in from a new address), so all
    count.
    The frontend compares latest_ts against a per-user 'last seen' marker to
    show an UNREAD dot that clears when the Logs window is opened."""
    today = datetime.now().strftime("%Y-%m-%d")
    events = read_security_events(today, limit=1000)
    latest = events[-1].get("ts") if events else None
    return {"count": len(events), "latest_ts": latest}


@router.get("/events")
def security_events(
    date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    limit: int = Query(default=100, ge=1, le=1000),
    module: Optional[str] = Query(default=None),
    _: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Structured security events for a day (admin only), oldest first.

    Backs the dashboard popups: without ``module`` the whole day (the shield
    badge), with ``module=firewall`` only the kinds the firewall counter is
    built from. The same data is mirrored human-readably into
    security_<date>.log (the "security" domain in the Logs file rail).
    """
    day = date or datetime.now().strftime("%Y-%m-%d")
    if not _DATE_RE.match(day):
        raise HTTPException(status_code=400, detail="Invalid date")
    if module is None:
        return {"date": day, "events": read_security_events(day, limit=limit)}
    if module not in _MODULE_KINDS:
        raise HTTPException(status_code=400, detail="Unknown module")
    # Filter before the limit, so a busy day of skill or pairing events cannot
    # push the firewall's own lines out of the window.
    events = events_for_module(read_security_events(day, limit=1000), module)
    return {"date": day, "events": events[-limit:]}


# ── Docker network isolation (the "inner firewall") ──────────────────────────

_LOOPBACK_IPS = ("127.0.0.1", "::1")


def derive_docker_isolation(inspects: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure derivation of the Docker network-segmentation status.

    This is VAF's inner firewall and exists independent of LAN mode: every sandbox
    environment lives on a network of its own (must NOT touch the internal
    vaf-network) and publishes no port, and every published port must bind to
    loopback only. Any 0.0.0.0/:: binding is LAN exposure -> state warn, and so is a
    sandbox environment on the internal network or with a published port.
    `sandbox_off_internal` is None while no environment runs.
    """
    containers: List[Dict[str, Any]] = []
    any_exposed = False
    sandbox_off_internal: Optional[bool] = None
    for ins in inspects:
        try:
            name = str(ins.get("Name") or "").lstrip("/")
            running = bool((ins.get("State") or {}).get("Running"))
            networks = list(((ins.get("NetworkSettings") or {}).get("Networks") or {}).keys())
            bindings = (ins.get("HostConfig") or {}).get("PortBindings") or {}
            ports: List[Dict[str, str]] = []
            exposed = False
            for cport, binds in bindings.items():
                for b in (binds or []):
                    host_ip = str(b.get("HostIp") or "")
                    ports.append({"port": str(cport), "host_ip": host_ip, "host_port": str(b.get("HostPort") or "")})
                    if host_ip not in _LOOPBACK_IPS:
                        # "" and 0.0.0.0/:: bind on all interfaces -> reachable from the LAN
                        exposed = True
            if name.startswith("vaf-env-"):
                off = _INTERNAL_NETWORK not in networks and not ports
                sandbox_off_internal = off if sandbox_off_internal is None else (sandbox_off_internal and off)
            any_exposed = any_exposed or exposed
            containers.append({
                "name": name, "running": running, "networks": networks,
                "ports": ports, "lan_exposed": exposed,
            })
        except Exception:
            continue
    return {
        "state": "warn" if (any_exposed or sandbox_off_internal is False) else "ok",
        "any_lan_exposed": any_exposed,
        "sandbox_off_internal": sandbox_off_internal,
        "containers": containers,
    }


def collect_docker_isolation() -> Optional[Dict[str, Any]]:
    """Probe + derive; None when docker is unavailable (no phantom green).

    The container list comes from the framework's service registry
    (vaf/core/service_stack.py SERVICES), which a CI guard keeps in step with
    the compose file - this module used to carry its own copy of the names - plus
    the running sandbox environments, found by their label.
    """
    if not _docker_available():
        return None
    env_ids = _environment_container_ids()
    if env_ids is None:
        return None                     # the environments could not be listed: unmeasured
    from vaf.core.environments import PROXY_CONTAINER
    # The registries proxy is no environment, but it is a container VAF started: its ports
    # are looked at like every other one's (a missing container is simply absent).
    return derive_docker_isolation(
        inspect_containers([s.container_name for s in SERVICES] + env_ids + [PROXY_CONTAINER])
    )


def derive_browser_engine(age_days: Optional[float], budget_days: int,
                          browser_version: str) -> Optional[Dict[str, Any]]:
    """Pure derivation of the browser-engine freshness tile.

    None when the age is unknowable (no container, no docker) - honesty rule,
    no phantom green. stale means: an age budget is set and exceeded, i.e. the
    engine runs without current Chromium security fixes.
    """
    if age_days is None:
        return None
    stale = bool(budget_days > 0 and age_days > budget_days)
    return {
        "age_days": round(float(age_days), 1),
        "budget_days": int(budget_days),
        "stale": stale,
        "browser_version": str(browser_version or ""),
    }


def collect_browser_engine() -> Optional[Dict[str, Any]]:
    """Age and version of the browser engine, for the firewall module.

    The age comes from the same helpers the start-time rebuild gate uses (one
    truth for 'how old is the browser'); the Chromium version is read from the
    live CDP endpoint, best-effort - an unreachable browser leaves it empty
    without hiding the age."""
    if not _docker_available():
        return None
    try:
        from vaf.core.service_stack import (_browser_image_age_days,
                                            _browser_image_max_age_days)
        age = _browser_image_age_days()
        budget = _browser_image_max_age_days()
    except Exception:
        return None
    version = ""
    try:
        import json as _json
        import urllib.request
        cdp = os.environ.get("VAF_BROWSER_CDP_URL", "http://127.0.0.1:9222")
        with urllib.request.urlopen(f"{cdp.rstrip('/')}/json/version", timeout=2) as r:
            version = str(_json.loads(r.read().decode("utf-8", "replace")).get("Browser", ""))
    except Exception:
        pass
    return derive_browser_engine(age, budget, version)


# ── Channel perimeter (messenger ingress) ────────────────────────────────────

_CHANNELS = CHAT_CHANNELS


def derive_channels_status(channels: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure derivation of the channel-perimeter module.

    Input per channel: {name, enabled, paired, last_ts, open}.
    warn when any ENABLED channel is OPEN to new senders - that answers the
    owner's core question "is someone unauthorized able to talk to the bot?".
    It used to warn about the permissive ingress mode; that mode is gone, and
    the switch is the state that now means the same thing, so the warning
    follows it rather than pointing at a key nothing writes. The module reads
    the posture only: senders the agent refused to answer are the channel's
    traffic, recorded in its inbound log, and are not counted here (they used
    to be, which made every stranger's message a number on the dashboard).
    """
    out_channels: List[Dict[str, Any]] = []
    any_open = False
    for ch in channels:
        name = str(ch.get("name") or "")
        enabled = bool(ch.get("enabled"))
        is_open = bool(ch.get("open"))
        if enabled and is_open:
            any_open = True
        out_channels.append({
            "name": name,
            "enabled": enabled,
            "open": is_open,
            "paired": int(ch.get("paired") or 0),
            "last_ts": ch.get("last_ts"),
        })
    return {
        "state": "warn" if any_open else "ok",
        "any_open": any_open,
        "channels": out_channels,
    }


def collect_channels_status() -> Dict[str, Any]:
    """Read the messenger configs and derive the perimeter posture."""
    channels: List[Dict[str, Any]] = []
    try:
        from vaf.core.config import Config
        from vaf.core.channel_ingress_policy import resolve_channel_policy
        from vaf.core.messaging_connections import whatsapp_owner_entries
        raw_policy = Config.get("channel_ingress_policy")

        def last_ts(cfg: Dict[str, Any]) -> Optional[float]:
            try:
                acts = cfg.get("chat_activity") or []
                return float(acts[-1].get("ts")) if acts else None
            except Exception:
                return None

        tc = Config.get("telegram_config") or {}
        tc = tc if isinstance(tc, dict) else {}
        wc = Config.get("whatsapp_config") or {}
        wc = wc if isinstance(wc, dict) else {}
        dc = Config.get("discord_config") or {}
        dc = dc if isinstance(dc, dict) else {}

        for name, cfg, paired in (
            ("telegram", tc, len(tc.get("whitelist") or []) + len(tc.get("relay_whitelist") or [])),
            ("whatsapp", wc, len(whatsapp_owner_entries())),
            ("discord", dc, 1 if (dc.get("verified") and str(dc.get("admin_user_id") or "").strip()) else 0),
        ):
            pol = resolve_channel_policy(name, raw_policy)
            channels.append({
                "name": name,
                "enabled": bool(cfg.get("enabled")),
                "paired": paired,
                "last_ts": last_ts(cfg),
                "open": bool(pol.get("open_to_new_senders")),
            })
        # The Veyllo App: its paired devices; it never opens to new senders (only an
        # account's own paired device reaches it).
        try:
            from vaf.core.app_link import devices as app_devices
            from vaf.core.app_link import settings as app_settings
            app_rows = app_devices.all_devices()
            channels.append({"name": "veyllo_app", "enabled": bool(app_settings().get("enabled")),
                             "paired": len(app_rows),
                             "last_ts": max((float(r["last_seen_at"]) for r in app_rows
                                             if r.get("last_seen_at")), default=None),
                             "open": False})
        except Exception:
            pass
    except Exception:
        pass
    return derive_channels_status(channels)


# ── Skills scanned / threats blocked ─────────────────────────────────────────

_SKILL_LEVELS = ("clean", "low", "medium", "high")


def derive_skills_status(skills: Dict[str, Any], events: List[Dict[str, Any]],
                         last_rescan: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure derivation of the skills module.

    critical when a HIGH-level skill is INSTALLED (only possible via an admin
    override or post-install tampering caught by the re-scan), warn on medium.
    Blocked/override/alert counters come from today's security events.
    """
    counts = {lvl: 0 for lvl in _SKILL_LEVELS}
    items: List[Dict[str, Any]] = []
    worst = "clean"
    rank = {lvl: i for i, lvl in enumerate(_SKILL_LEVELS)}
    quarantined_total = 0
    acknowledged_total = 0
    # "effective" worst drives the banner colour and EXCLUDES acknowledged
    # mediums (admin reviewed + kept them). `worst` still reflects the true
    # riskiest level so the panel/donut are unchanged.
    effective_worst = "clean"
    for sid, entry in (skills or {}).items():
        scan = (entry or {}).get("scan") if isinstance(entry, dict) else None
        level = str((scan or {}).get("level", "clean") or "clean")
        if level not in counts:
            level = "clean"
        counts[level] += 1
        if rank[level] > rank[worst]:
            worst = level
        is_quarantined = bool(isinstance(entry, dict) and entry.get("quarantined"))
        is_acknowledged = bool(isinstance(entry, dict) and entry.get("acknowledged"))
        if is_quarantined:
            quarantined_total += 1
        if is_acknowledged:
            acknowledged_total += 1
        # An acknowledged MEDIUM no longer counts toward the banner state;
        # highs always count (acknowledge is a medium-only concept).
        eff = "clean" if (level == "medium" and is_acknowledged) else level
        if rank.get(eff, 0) > rank.get(effective_worst, 0):
            effective_worst = eff
        items.append({
            "id": str(sid), "level": level,
            "score": int((scan or {}).get("score", 0) or 0),
            "quarantined": is_quarantined,
            "acknowledged": is_acknowledged,
        })
    items.sort(key=lambda s: (-int(s["quarantined"]), -rank.get(s["level"], 0) if not s["acknowledged"] else 0, -s["score"], s["id"]))
    blocked = sum(1 for e in events if e.get("kind") == "skill_blocked")
    overrides = sum(1 for e in events if e.get("kind") == "skill_override")
    alerts = sum(1 for e in events if e.get("kind") in ("skill_scan_alert", "skill_quarantined"))
    return {
        "state": "critical" if effective_worst == "high" else "warn" if effective_worst == "medium" else "ok",
        "total": len(items),
        "counts": counts,
        "worst": worst,
        "quarantined_total": quarantined_total,
        "acknowledged_total": acknowledged_total,
        "skills": items,
        "blocked_today": blocked,
        "overrides_today": overrides,
        "alerts_today": alerts,
        "last_rescan": last_rescan,
    }


def collect_skills_status() -> Dict[str, Any]:
    """Read the skills manifest, today's skill events and the last re-scan summary."""
    skills: Dict[str, Any] = {}
    try:
        from vaf.core.skills_registry import load_manifest
        skills = load_manifest().get("skills") or {}
    except Exception:
        pass
    last: Optional[Dict[str, Any]] = None
    try:
        from vaf.skills.rescan import get_last_rescan
        last = get_last_rescan()
    except Exception:
        pass
    today = datetime.now().strftime("%Y-%m-%d")
    return derive_skills_status(skills, read_security_events(today, limit=1000), last)


# ── Arriving content / known-bad list ────────────────────────────


def derive_content_status(listed_total: int, events: List[Dict[str, Any]],
                          enabled: bool) -> Dict[str, Any]:
    """Pure assembly of the arriving-content module.

    States follow the dashboard's own convention, and the distinction is the same
    one the skills module makes: a BLOCK is the guard working, so it stays green
    while reporting the count. Only two things move it: the lookup being switched
    OFF (every lane is accepting anything, which is a real posture change and must
    not read as green), and a FLAGGED upload, which is a finding nobody has looked
    at yet.
    """
    blocked = sum(1 for e in events if e.get("kind") == "upload_blocked")
    flagged = sum(1 for e in events if e.get("kind") == "upload_flagged")
    return {
        "state": "warn" if (not enabled or flagged > 0) else "ok",
        "enabled": bool(enabled),
        "listed_total": int(listed_total),
        "blocked_today": blocked,
        "flagged_today": flagged,
        "listed_today": sum(1 for e in events if e.get("kind") == "threat_listed"),
        "delisted_today": sum(1 for e in events if e.get("kind") == "threat_delisted"),
    }


def collect_content_status() -> Dict[str, Any]:
    """Count the known-bad list and today's ingress events."""
    try:
        from vaf.core.threat_db import threat_count
        listed = threat_count()
    except Exception:
        listed = 0
    try:
        from vaf.core.config import Config
        enabled = bool(Config.get("upload_threat_scan_enabled", True))
    except Exception:
        enabled = True
    today = datetime.now().strftime("%Y-%m-%d")
    return derive_content_status(listed, read_security_events(today, limit=1000), enabled)


# ── Guardrails / tool policy ─────────────────────────────────────────────────


def derive_guardrails_status(flags: Dict[str, bool],
                             tool_levels: Dict[str, int],
                             trust: Dict[str, Any]) -> Dict[str, Any]:
    """Pure assembly of the guardrails module.

    Deliberate call: channel_tools_unrestricted=True is surfaced as a warning
    ROW in the popup but does NOT amber the module/hero - it is the shipped
    DEFAULT, and a banner that is amber on every default install teaches alarm
    fatigue. The row coloring keeps it visible to the admin.
    """
    return {
        "state": "ok",
        "plan_gate": bool(flags.get("plan_gate")),
        "confirmation_gate": True,  # structural: dangerous tools always require confirmation
        "proactive_reply_gate": bool(flags.get("proactive_reply_gate")),
        "ask_first_drain_gate": bool(flags.get("ask_first_drain_gate")),
        "channel_tools_unrestricted": bool(flags.get("channel_tools_unrestricted")),
        "tools": {
            "total": int(tool_levels.get("total", 0)),
            "read": int(tool_levels.get("read", 0)),
            "write": int(tool_levels.get("write", 0)),
            "dangerous": int(tool_levels.get("dangerous", 0)),
            "system": int(tool_levels.get("system", 0)),
            "admin_only": int(tool_levels.get("admin_only", 0)),
            "channel_restricted": int(tool_levels.get("channel_restricted", 0)),
        },
        "trust": {
            "trusted_dirs": list(trust.get("trusted_dirs") or []),
            "allow_always_tools": list(trust.get("allow_always_tools") or []),
        },
    }


def collect_guardrails_status(user_scope_id: Optional[str] = None) -> Dict[str, Any]:
    """Read gate flags (config), the LIVE agent tool registry (permission-level
    inventory) and the CALLER's standing grants (the trust store is per account; without
    a scope it read the local admin's, whoever was looking)."""
    flags: Dict[str, bool] = {}
    try:
        from vaf.core.config import Config
        flags = {
            "plan_gate": bool(Config.get("plan_gate_enabled", True)),
            "proactive_reply_gate": bool(Config.get("proactive_reply_mutation_gate_enabled", True)),
            "ask_first_drain_gate": bool(Config.get("ask_first_drain_gate_enabled", True)),
            "channel_tools_unrestricted": bool(Config.get("channel_tools_unrestricted", True)),
        }
    except Exception:
        pass
    levels: Dict[str, int] = {"total": 0, "read": 0, "write": 0, "dangerous": 0, "system": 0, "admin_only": 0, "channel_restricted": 0}
    try:
        from vaf.harness.web_interface import get_web_interface
        agent = getattr(get_web_interface(), "agent_instance", None)
        tools = getattr(agent, "tools", None) or {}
        for tool in tools.values():
            levels["total"] += 1
            lvl = str(getattr(tool, "permission_level", "read") or "read").strip().lower()
            if lvl not in ("read", "write", "dangerous", "system"):
                lvl = "read"
            levels[lvl] += 1
            if getattr(tool, "admin_only", False):
                levels["admin_only"] += 1
            if getattr(tool, "channel_restrictions", None):
                levels["channel_restricted"] += 1
    except Exception:
        pass
    trust: Dict[str, Any] = {}
    try:
        from vaf import list_standing_grants
        grants = list_standing_grants(user_scope_id)
        trust = {
            "trusted_dirs": grants["dirs"],
            "allow_always_tools": [t for t, how in grants["tools"].items() if how["always"]],
        }
    except Exception:
        pass
    return derive_guardrails_status(flags, levels, trust)


# ── Isolation admin metrics (workspace folders) ──────────────────────────────

_DIR_SIZE_FILE_CAP = 20000  # bounded walk: stop counting after this many files


def dir_size_bounded(root: Path, file_cap: int = _DIR_SIZE_FILE_CAP) -> Dict[str, Any]:
    """Pure-ish bounded recursive dir size: {size_bytes, files, truncated}.

    Never raises; unreadable entries are skipped. The cap keeps a pathological
    workspace from stalling the admin endpoint - when hit, `truncated` marks the
    size as a lower bound.
    """
    size = 0
    files = 0
    truncated = False
    try:
        stack = [Path(root)]
        while stack:
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    for entry in it:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False):
                                size += entry.stat(follow_symlinks=False).st_size
                                files += 1
                                if files >= file_cap:
                                    return {"size_bytes": size, "files": files, "truncated": True}
                        except OSError:
                            continue
            except OSError:
                continue
    except Exception:
        truncated = True
    return {"size_bytes": size, "files": files, "truncated": truncated}


UNASSIGNED = "__unassigned__"  # bucket for folders no user can be attributed to


def _folder_owner(root_kind: str, dirname: str, names_by_key: Dict[str, str]) -> Optional[str]:
    """Map a per-user folder name to its owning user for aggregation.

    users/<username> dirs carry the username directly (``scope_<account key>`` ones
    resolve via ``names_by_key``, `account_names.account_key` -> username). In the shared
    VAF_Projects root only the folders called by such a key are per-user by design; legacy project folders land in the
    UNASSIGNED bucket instead of masquerading as users. Hidden dirs (.git,
    .vaf, ...) are skipped entirely (None).
    """
    if dirname.startswith("."):
        return None
    name = dirname
    if name.startswith("scope_"):
        name = name[len("scope_"):]
    if ACCOUNT_FOLDER.fullmatch(name.lower()):
        return names_by_key.get(name.lower(), dirname)
    if root_kind == "projects":
        return UNASSIGNED
    return dirname


def _names_by_key(names: Dict[str, str]) -> Dict[str, str]:
    """scope -> username as the name of the account's own folder -> username. An account whose
    folder nobody can tell now is left out: its folder is counted under its own name. The whole id
    is always its account's (a ``scope_`` folder can have it beside a short project folder)."""
    out: Dict[str, str] = {}
    for scope, username in names.items():
        try:
            out[account_parts(scope)[-1]] = username
            out[account_key(scope, claim=False)] = username
        except (ValueError, IndexError):
            continue
    return out


def collect_workspace_metrics(names_by_key: Optional[Dict[str, str]] = None,
                              roots: Optional[List[Any]] = None) -> Dict[str, Any]:
    """PER-USER folder totals: who owns how many
    isolated folders and how big they are in sum - plus the grand total.

    Two roots: ~/.vaf/users/<username> (identity/soul/logs per user) and
    Documents/VAF_Projects/<uid8> (the per-user filesystem jail for outputs).
    `roots` is injectable for tests.
    """
    names_by_key = names_by_key or {}
    out: Dict[str, Any] = {"user_folders": [], "workspace_count": 0, "total_size_bytes": 0, "truncated": False}
    if roots is None:
        roots = []
        try:
            from vaf.core.config import Config
            roots.append(("users", Path(Config.APP_DIR) / "users"))
        except Exception:
            pass
        try:
            from vaf.core.platform import Platform
            roots.append(("projects", Platform.documents_dir() / "VAF_Projects"))
        except Exception:
            pass
    per_user: Dict[str, Dict[str, Any]] = {}
    for root_kind, root in roots:
        try:
            if not root.is_dir():
                continue
            for child in root.iterdir():
                if not child.is_dir():
                    continue
                owner = _folder_owner(root_kind, child.name, names_by_key)
                if owner is None:
                    continue
                info = dir_size_bounded(child)
                agg = per_user.setdefault(owner, {"name": owner, "folders": 0, "size_bytes": 0, "truncated": False})
                agg["folders"] += 1
                agg["size_bytes"] += info["size_bytes"]
                agg["truncated"] = agg["truncated"] or bool(info.get("truncated"))
                out["workspace_count"] += 1
                out["total_size_bytes"] += info["size_bytes"]
                out["truncated"] = out["truncated"] or bool(info.get("truncated"))
        except Exception:
            continue
    out["user_folders"] = sorted(per_user.values(), key=lambda u: -u["size_bytes"])
    return out


async def _scope_username_map() -> Dict[str, str]:
    """Map full user_scope_id -> username from the auth DB. Defensive: {} on failure."""
    try:
        from sqlalchemy import select
        from vaf.auth.database import get_auth_db
        from vaf.auth.models import LocalUser
        async with get_auth_db() as db:
            rows = (await db.execute(select(LocalUser.username, LocalUser.user_scope_id))).all()
        return {str(r.user_scope_id): str(r.username) for r in rows if r.user_scope_id}
    except Exception:
        return {}


def _caller_ip(request: Request) -> str:
    """The real client of a step-up, for the security log (the resolver, never the peer)."""
    from vaf.network.binding import connection_client_ip
    return connection_client_ip(request)


async def verify_admin_totp(user: Dict[str, Any], code: str, ip: str = "") -> None:
    """Verify the CURRENT admin's TOTP code or raise (403 wrong code, 400 no 2FA, 429 held, and
    `KeyStoreUnavailable`: 503 through `KeysRoute`).

    The one admin step-up check: every route that must not yield to a stolen admin session
    alone calls it. The false-positive restore here re-exposes a HIGH-scanned skill to the
    agent; the certificate routes (vaf/api/network_routes.py) change what every device is
    served."""
    code = str(code or "").strip().replace(" ", "")
    if not code:
        raise HTTPException(status_code=403, detail="2FA code required")
    user_id = str(user.get("user_id") or "").strip()
    if not user_id:
        # Tokenless localhost floor has no user record to verify against.
        raise HTTPException(status_code=400, detail="2FA verification requires a logged-in admin account")
    try:
        import uuid as _uuid
        from sqlalchemy import select
        from vaf.auth.database import get_auth_db
        from vaf.auth.models import LocalUser
        async with get_auth_db() as db:
            result = await db.execute(select(LocalUser).where(LocalUser.id == _uuid.UUID(user_id)))
            db_user = result.scalar_one_or_none()
        from vaf.auth import account_seal, second_factor
        second_factor.need_keys()
        if db_user is not None and not account_seal.check(db_user, where="step-up 2FA"):
            raise HTTPException(status_code=403, detail=account_seal.REFUSAL_LOGIN)
        if db_user is None or not db_user.totp_secret or not db_user.totp_nonce:
            raise HTTPException(status_code=400, detail="2FA is not configured for this account")
        # The same check as at sign-in: a wrong code counts in the account's window (a stolen
        # session guessed here without limit before), and a code works once.
        reason = second_factor.check_second_factor(db_user, code, ip=ip, where="step-up")
        if reason == second_factor.THROTTLED:
            raise HTTPException(status_code=429, detail="Too many wrong 2FA codes. Try again later.",
                                headers={"Retry-After": str(max(1, int(second_factor.held_for(db_user))))})
        if reason == second_factor.SPENT:
            raise HTTPException(status_code=403, detail="This code was already used. Wait for the "
                                                        "next code in your authenticator app.")
        if reason is not None:
            raise HTTPException(status_code=403, detail="Invalid 2FA code")
    except (HTTPException, KeyStoreUnavailable):
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="2FA verification failed")


@router.post("/skills/{skill_id}/delete")
def quarantined_skill_delete(skill_id: str,
                             user: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Delete a QUARANTINED skill entirely (admin). Deleting removes the threat,
    so no second factor is required - unlike restoring it."""
    from vaf.core.skills_registry import delete_skill, get_skill_manifest_entry, validate_skill_id
    sid = validate_skill_id(skill_id)
    entry = get_skill_manifest_entry(sid)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown skill")
    if not entry.get("quarantined"):
        raise HTTPException(status_code=400, detail="Skill is not quarantined")

    # Keep the verdict before the evidence goes. Deleting a quarantined skill is the
    # point at which a human has CONFIRMED it is hostile - the one signal worth
    # remembering machine-wide, and the last moment its bytes still exist to hash.
    # Without this the identical bundle walks back in through any upload lane an hour
    # later and nothing is looking at it. Never fatal: a failure here must not leave a
    # quarantined skill undeletable.
    listed: List[Dict[str, Any]] = []
    try:
        from vaf.core.skills_registry import resolve_skill_folder
        from vaf.core.threat_db import record_skill_threat
        folder = resolve_skill_folder(sid)
        if folder is not None:
            listed = record_skill_threat(
                folder, skill_id=sid,
                reason=f"quarantined skill deleted ({(entry.get('quarantined') or {}).get('reason', 'manual')})",
                scan=(entry.get("scan") or {}),
                listed_by=str(user.get("username") or ""))
    except Exception:
        listed = []

    delete_skill(sid)
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("skill_removed", username=str(user.get("username") or ""), detail=f"quarantine-delete:{sid}")
    except Exception:
        pass
    return {"ok": True, "deleted": sid, "listed_digests": len(listed)}


# ── the known-bad hash list ────────────────────────────────────────
#
# The list is machine-wide, so every route here is admin-gated. The asymmetry
# mirrors the quarantine routes exactly: ADDING an entry only refuses more content,
# so it needs no second factor; REMOVING one re-opens every upload lane to those
# bytes, so it requires the admin's TOTP - the same reasoning as restoring a
# quarantined skill.

@router.get("/threats")
def threats_list(_: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Every currently listed digest, newest first, plus today's block count."""
    from vaf.core.threat_db import list_threats
    items = list_threats()
    today = datetime.now().strftime("%Y-%m-%d")
    events = read_security_events(today, limit=1000)
    return {
        "items": items,
        "total": len(items),
        "blocked_today": sum(1 for e in events if e.get("kind") == "upload_blocked"),
        "flagged_today": sum(1 for e in events if e.get("kind") == "upload_flagged"),
    }


@router.post("/threats")
def threats_add(payload: Dict[str, Any] = Body(default={}),
                user: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """List one digest by hand.

    Takes digests, never a file: the browser hashes locally and sends 64 hex
    characters, so listing a large sample never uploads it to the machine it is
    meant to be kept off. `sha3_256` is optional but strongly preferred - without
    it the entry only matches on one hash family.
    """
    from vaf import record_threat
    sha256 = str(payload.get("sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise HTTPException(status_code=400, detail="sha256 must be 64 hex characters")
    sha3 = str(payload.get("sha3_256") or "").strip().lower()
    if sha3 and not re.fullmatch(r"[0-9a-f]{64}", sha3):
        raise HTTPException(status_code=400, detail="sha3_256 must be 64 hex characters")
    record = record_threat(
        sha256=sha256, sha3_256=sha3, size=int(payload.get("size") or 0),
        name=str(payload.get("name") or "")[:200],
        reason=str(payload.get("reason") or "listed by an administrator")[:300],
        listed_by=str(user.get("username") or ""))
    return {"ok": True, "record": record}


@router.post("/threats/{sha256}/remove")
async def threats_remove(sha256: str, request: Request, payload: Dict[str, Any] = Body(default={}),
                         user: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Delist a digest. Requires the admin's TOTP: this is the one action that puts
    content back within reach of every upload lane at once."""
    from vaf.core.threat_db import remove_threat
    digest = str(sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise HTTPException(status_code=400, detail="sha256 must be 64 hex characters")
    await verify_admin_totp(user, str(payload.get("code") or ""), ip=_caller_ip(request))
    if not remove_threat(digest, by=str(user.get("username") or "")):
        raise HTTPException(status_code=404, detail="That digest is not listed")
    return {"ok": True, "delisted": digest}


@router.get("/skills/{skill_id}/scan")
def skill_scan_detail(skill_id: str,
                      _: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Live re-scan of an installed skill so the dashboard can show WHY it was
    flagged (per-rule findings). Manifest stores only the aggregate, so the
    reasons are recomputed on demand from the folder on disk (static, cheap)."""
    from vaf.core.skills_registry import get_skill_manifest_entry, skill_folder, validate_skill_id
    from vaf.skills.scanner import scan_skill_folder
    sid = validate_skill_id(skill_id)
    entry = get_skill_manifest_entry(sid)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown skill")
    try:
        scan = scan_skill_folder(skill_folder(sid))
    except Exception:
        raise HTTPException(status_code=500, detail="scan failed")
    return {
        "id": sid,
        "level": scan.get("level"),
        "score": scan.get("score"),
        "quarantined": bool(entry.get("quarantined")),
        "acknowledged": bool(entry.get("acknowledged")),
        "findings": [
            {k: f.get(k) for k in ("category", "severity", "message", "file", "line", "snippet")}
            for f in (scan.get("findings") or [])
        ][:40],
    }


@router.post("/skills/{skill_id}/acknowledge")
async def skill_acknowledge(skill_id: str, request: Request,
                            payload: Dict[str, Any] = Body(...),
                            user: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Acknowledge a MEDIUM-risk skill (admin reviewed + keeps it). Requires the
    admin's 2FA code (deliberate: silencing a security warning is a security
    decision). The skill stays visible + still shown as medium, but the banner
    stops going amber for it. Refused for high-risk skills."""
    from vaf.core.skills_registry import get_skill_manifest_entry, set_skill_acknowledged, validate_skill_id
    sid = validate_skill_id(skill_id)
    entry = get_skill_manifest_entry(sid)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown skill")
    level = str(((entry.get("scan") or {}).get("level")) or "clean")
    if level == "high":
        raise HTTPException(status_code=400, detail="High-risk skills cannot be acknowledged - delete or restore instead")
    await verify_admin_totp(user, str(payload.get("code") or ""), ip=_caller_ip(request))
    set_skill_acknowledged(sid, by=str(user.get("username") or ""))
    return {"ok": True, "acknowledged": sid}


@router.post("/skills/{skill_id}/isolate")
def skill_isolate(skill_id: str,
                  user: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Manually quarantine an installed skill (e.g. an override-installed high).
    Hiding it reduces risk, so no second factor is required."""
    from vaf.core.skills_registry import get_skill_manifest_entry, set_skill_quarantined, validate_skill_id
    sid = validate_skill_id(skill_id)
    entry = get_skill_manifest_entry(sid)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown skill")
    set_skill_quarantined(sid, "manual")
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("skill_quarantined", username=str(user.get("username") or ""), detail=f"manual:{sid}")
    except Exception:
        pass
    return {"ok": True, "quarantined": sid}


@router.post("/skills/{skill_id}/restore")
async def quarantined_skill_restore(skill_id: str, request: Request,
                                    payload: Dict[str, Any] = Body(...),
                                    user: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """False-positive resolution: lift the quarantine. Requires the admin's 2FA
    code (deliberate, same rule as acknowledge) - this re-exposes the skill to the agent."""
    from vaf.core.skills_registry import clear_skill_quarantine, get_skill_manifest_entry, validate_skill_id
    sid = validate_skill_id(skill_id)
    entry = get_skill_manifest_entry(sid)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown skill")
    if not entry.get("quarantined"):
        raise HTTPException(status_code=400, detail="Skill is not quarantined")
    await verify_admin_totp(user, str(payload.get("code") or ""), ip=_caller_ip(request))
    clear_skill_quarantine(sid)
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("skill_override", username=str(user.get("username") or ""), detail=f"quarantine-restore:{sid}")
    except Exception:
        pass
    return {"ok": True, "restored": sid}


@router.get("/grants")
async def my_grants(request: Request) -> Dict[str, Any]:
    """The caller's OWN standing grants, for any signed-in account: tools set to "always" or
    allowed for a chat, and trusted folders - each skips the confirmation dialog."""
    from vaf import list_standing_grants
    return await run_in_threadpool(list_standing_grants, request_account(request)["user_scope_id"])


@router.post("/grants/revoke")
async def revoke_my_grants(request: Request, data: GrantRevokeRequest) -> Dict[str, Any]:
    """Take the caller's own standing grants back: the next call asks again."""
    from vaf import revoke_standing_grants
    scope = request_account(request)["user_scope_id"]
    removed = await run_in_threadpool(lambda: revoke_standing_grants(
        scope, tools=data.tools, dirs=data.dirs, everything=data.everything))
    return {"removed": removed}


@router.get("/overview")
async def security_overview(admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Aggregated protection-module status for the Overview dashboard (admin only).

    Blocking probes (docker subprocesses, file walks) run in the threadpool;
    the DB metrics are async on the owner engine. Every block degrades
    independently - one failing collector never takes the others down.
    """
    sandbox = await run_in_threadpool(collect_sandbox_status)
    firewall = await run_in_threadpool(collect_firewall_status)
    # Docker network segmentation is the inner firewall and is shown regardless
    # of LAN mode, deliberately; it can independently flip the module amber.
    try:
        firewall["docker"] = await run_in_threadpool(collect_docker_isolation)
    except Exception:
        firewall["docker"] = None
    # Browser-engine freshness rides on the firewall module too: an aging
    # Chromium is a perimeter fact, and this reuses the start-gate's helpers.
    try:
        firewall["browser_engine"] = await run_in_threadpool(collect_browser_engine)
    except Exception:
        firewall["browser_engine"] = None
    isolation: Optional[Dict[str, Any]] = None
    try:
        from vaf.memory.database import get_admin_isolation_metrics
        isolation = await get_admin_isolation_metrics()
        # Attach usernames (auth DB) to the memory scopes, then shorten the ids
        # for display - the full UUIDs never leave the backend.
        names = await _scope_username_map()
        for s in isolation.get("scopes", []):
            full = str(s.get("scope") or "")
            username = names.get(full)
            if username:
                s["username"] = username
            s["scope"] = full[:8] or "unscoped"
        isolation.update(await run_in_threadpool(
            lambda: collect_workspace_metrics(_names_by_key(names))))
    except Exception:
        isolation = None
    channels = await run_in_threadpool(collect_channels_status)
    guardrails = await run_in_threadpool(collect_guardrails_status, admin.get("user_scope_id"))
    skills = await run_in_threadpool(collect_skills_status)
    content = await run_in_threadpool(collect_content_status)
    # Newest security-event timestamp today: lets the window's log badge be
    # unread-based (clears when the admin opens the security log), shared with
    # the sidebar dot via the same seen-marker.
    _today = datetime.now().strftime("%Y-%m-%d")
    _evts = read_security_events(_today, limit=1000)
    security_latest_ts = _evts[-1].get("ts") if _evts else None
    # The COUNT as well, not just the newest timestamp. The window used to derive
    # its own number by adding up the firewall, channel and skill module
    # counters, which silently excluded every event kind that belongs to no
    # module - so a new kind lit the sidebar dot (which counts the log) while the
    # window stayed blank and nothing said where the notification came from.
    # Both now read the same number, so they cannot drift again.
    security_events_today = len(_evts)
    return {
        "sandbox": sandbox,
        "firewall": firewall,
        "isolation": isolation,
        "channels": channels,
        "guardrails": guardrails,
        "skills": skills,
        "content": content,
        "security_latest_ts": security_latest_ts,
        "security_events_today": security_events_today,
    }


# ── the page policy's reports ─────────────────────────────────────────────────

# What a page's report-only script policy would have blocked (web/lib/csp.ts), written to the
# webui log so the policy can be enforced once the list is clean. Bounded, because any page a
# signed-in account opens can send reports: a body over CSP_REPORT_MAX_BYTES is refused unread
# past that, each distinct (directive, blocked, page, reporter) is written once per day and
# process, and at most CSP_REPORT_DAILY_LINES lines a day, then one line that says the rest is
# dropped. Every line names who reported it first (the account, quoted, or "this machine" for
# the tokenless window), and the sender's fields after it hold no space (written %20), so a
# field cannot pose as the reporter: any signed-in account can write lines, so an origin is
# reproduced before the enforcing policy allows it, never taken from a line alone.
CSP_REPORT_MAX_BYTES = 16 * 1024
CSP_REPORT_DAILY_LINES = 200
_csp_lock = threading.Lock()
_csp_day = {"day": "", "seen": set(), "dropped_said": False}


def _origin_and_path(value: Any) -> str:
    """A URL as origin and path, with no credentials, query or fragment (they can carry
    passwords, tokens and personal data); a keyword such as `inline` or `eval` as it is.
    Control characters and spaces become %20 (a browser never reports a raw space in a URL):
    one report is one log line, and no field holds a space that would read as the line's own
    words."""
    from urllib.parse import urlsplit
    text = str(value or "").strip()[:500]
    try:
        if "://" in text:
            parts = urlsplit(text)
            host = parts.hostname or ""
            if ":" in host:
                host = f"[{host}]"
            try:
                port = f":{parts.port}" if parts.port else ""
            except ValueError:
                port = ""
            text = f"{parts.scheme}://{host}{port}{parts.path}"
        elif text.startswith("/"):
            text = urlsplit(text).path
    except ValueError:
        # urlsplit refuses some hosts outright (an unbalanced or non-IP bracket): such a
        # field is written as unknown, and the rest of the batch is still recorded.
        return "-"
    return "".join(ch if ch.isprintable() and not ch.isspace() else "%20" for ch in text)[:300] or "-"


def _first_word(value: Any) -> str:
    """A directive as its first word (a violated directive carries its sources after it)."""
    words = str(value or "").split()
    return _origin_and_path(words[0] if words else "")


def _reporter(username: str) -> str:
    """Who sent a report, for the line: the account's name quoted, so it cannot read as the
    machine or close early; the tokenless window is this machine."""
    if not username:
        return "this machine"
    import json
    return json.dumps("".join(ch if ch.isprintable() else " " for ch in username)[:64],
                      ensure_ascii=False)


def _csp_fields(report: Any) -> Optional[tuple]:
    """(directive, blocked, page) of one report, in the legacy `csp-report` shape or the
    Reporting API's `csp-violation` shape; None for anything else."""
    if isinstance(report, dict) and isinstance(report.get("csp-report"), dict):
        body = report["csp-report"]
        directive = body.get("effective-directive") or body.get("violated-directive")
        return (_first_word(directive), _origin_and_path(body.get("blocked-uri")),
                _origin_and_path(body.get("document-uri")))
    if isinstance(report, dict) and report.get("type") == "csp-violation" and isinstance(report.get("body"), dict):
        body = report["body"]
        return (_first_word(body.get("effectiveDirective")),
                _origin_and_path(body.get("blockedURL")), _origin_and_path(body.get("documentURL")))
    return None


def _record_csp(fields: tuple, reporter: str) -> None:
    from vaf.core.log_helper import append_domain_log
    today = datetime.now().strftime("%Y-%m-%d")
    with _csp_lock:
        if _csp_day["day"] != today:
            _csp_day.update(day=today, seen=set(), dropped_said=False)
        key = fields + (reporter,)
        if key in _csp_day["seen"]:
            return
        if len(_csp_day["seen"]) >= CSP_REPORT_DAILY_LINES:
            if _csp_day["dropped_said"]:
                return
            _csp_day["dropped_said"] = True
            line = (f"[CSP] {CSP_REPORT_DAILY_LINES} reports today; further CSP reports today "
                    "are dropped")
        else:
            _csp_day["seen"].add(key)
            directive, blocked, page = fields
            line = f"[CSP] reported by {reporter}: {directive} blocked {blocked} on {page}"
    append_domain_log("webui", line)


@router.post("/csp-report")
async def csp_report(request: Request):
    """A browser's report of what the page's report-only policy would have blocked. Taken from
    any signed-in account (the auth middleware asks for the token like on every route), never
    from a foreign page (the origin guard). Answers 204; 413 for a body over 16 KiB, which is
    not written."""
    from starlette.responses import Response
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > CSP_REPORT_MAX_BYTES:
        return Response(status_code=413)
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > CSP_REPORT_MAX_BYTES:
            return Response(status_code=413)
    try:
        import json
        payload = json.loads(raw.decode("utf-8") or "null")
    except Exception:
        return Response(status_code=204)
    caller = signed_in_identity(request) or {}
    reporter = _reporter(str(caller.get("username") or ""))
    for report in (payload if isinstance(payload, list) else [payload])[:20]:
        fields = _csp_fields(report)
        if fields:
            _record_csp(fields, reporter)
    return Response(status_code=204)
