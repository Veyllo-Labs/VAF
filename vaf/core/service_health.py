# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Is the service stack healthy, and can it be repaired without a human?

`service_stack` starts and stops the stack. This module answers the two
questions that come afterwards and had no home: what state is each service in,
and what can be done about a broken one. Both are needed by three callers at
once (the `vaf repair` command, the TUI, the admin API), which is why they live
here and not in whichever of the three was written first.

Shape: probes are subprocess/socket calls, derivations are pure functions over
their results, and every collector takes its probes as arguments so tests run
without Docker (the pattern of vaf/api/security_routes.py, itself copied from
vaf/harness/display_platform.py). Everything is synchronous; async callers wrap it
in a thread (`run_in_threadpool`) exactly as the security overview does.

The failure modes this exists for, all seen in the field:
- a container is stopped or crashed;
- a container runs, but the published host port and the port VAF is configured
  to reach disagree, so a healthy service reads as a dead one;
- the docker daemon is down, or its socket is unreadable for this user;
- the OS firewall drops traffic between VAF and its own local containers;
- the Linux host has IP forwarding switched off, so every container runs but
  none can reach the internet (the browser never comes up, nothing can be
  pulled). Docker switches it on when it starts; a firewalld reload or a system
  update that re-applies /etc/sysctl.d (openSUSE's 70-yast.conf carries
  `net.ipv4.ip_forward = 0`) switches it back off behind Docker's back.
  Measured twice on the same host; nothing inside a container can repair it,
  and a container restart only hides the cause for a while.

What repair deliberately never does: no `compose down`, no volume or image
removal, no config writes (the port keys are a security decision, so a mismatch
is REPORTED, never silently corrected), no restart of a container runtime that
is already running (that stops the engine for minutes), and no privilege
escalation for the engine (a Linux daemon that needs `systemctl start docker`
gets a named instruction, not a sudo attempt). The ONE elevated step is the
host's IP forwarding switch, through the same lane the firewall setup uses
(`vaf.network.firewall.elevation_argv`: a native polkit dialog on a desktop,
non-interactive sudo headless, never a hanging TTY prompt): one kernel setting
and one drop-in file, both named in the step's message, both reversible. A
process that cannot gain root at all (`elevation_unavailable`: the server's
systemd service) does not try; the step names why and the commands instead.
"""
from __future__ import annotations

import json
import logging
import platform
import socket
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Sequence
from urllib.parse import urlparse

from vaf.core import inference_profile
from vaf.core.service_stack import (
    NO_STACK_HERE,
    SERVICES,
    ServiceSpec,
    attempt_docker_daemon_start,
    diagnose_docker_daemon,
    ensure_service_stack,
    find_stack_root,
    start_in_progress,
    is_docker_daemon_running,
    needed_services,
    resolve_docker_exe,
    service_by_container,
)

logger = logging.getLogger(__name__)

# How long a single service probe may take. Short on purpose: the API calls
# this for every service in a row while a user waits on a dialog.
PROBE_TIMEOUT = 3.0
INSPECT_TIMEOUT = 10.0
# Ceiling for waiting on an engine that was just asked to start. The boot path
# waits far longer (three rounds of 300s), but that is a boot; this is a button.
DAEMON_WAIT_SECONDS = 120
# The kernel switch every container's internet access hangs on (Linux only), and
# the drop-in that keeps it on across the next `sysctl --system`. 99- sorts after
# the distribution files (openSUSE's 70-yast.conf writes 0), so it has the last word.
HOST_FORWARDING_PATH = "/proc/sys/net/ipv4/ip_forward"
HOST_FORWARDING_DROPIN = "/etc/sysctl.d/99-vaf-docker-ip-forward.conf"
# How long the password dialog may stay open before the step gives up.
ELEVATION_TIMEOUT = 120


def _run_docker(args: Sequence[str], timeout: float) -> subprocess.CompletedProcess:
    """One docker invocation, resolved and windowless on Windows."""
    kwargs: Dict[str, Any] = {"capture_output": True, "text": True}
    if platform.system() == "Windows" and getattr(subprocess, "CREATE_NO_WINDOW", None) is not None:
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run([resolve_docker_exe(), *args], timeout=timeout, **kwargs)


def inspect_containers(names: Sequence[str],
                       timeout: float = INSPECT_TIMEOUT) -> List[Dict[str, Any]]:
    """Raw `docker inspect` for all named containers in one call.

    Missing containers are simply absent from the result - docker still prints
    the ones it found, and their absence IS the answer for the others.
    """
    if not names:
        return []
    try:
        result = _run_docker(["inspect", *names], timeout=timeout)
        parsed = json.loads(result.stdout or "[]")
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def configured_port(spec: ServiceSpec,
                    config_get: Optional[Callable[[str, Any], Any]] = None,
                    environ: Optional[Dict[str, str]] = None) -> Optional[int]:
    """The host port VAF expects to reach this service on, or None.

    Reads the environment override first (the browser lane has no config key),
    then the config URL, then the compose default. None means the service
    publishes no port at all, and a port comparison is skipped.
    """
    if not spec.default_port:
        return None
    import os

    env = os.environ if environ is None else environ
    if spec.env_url_var:
        raw = env.get(spec.env_url_var) or ""
        port = _port_of(raw)
        if port:
            return port
    if spec.config_url_key:
        if config_get is None:
            try:
                from vaf.core.config import Config
                config_get = Config.get
            except Exception:
                config_get = None
        if config_get is not None:
            try:
                port = _port_of(str(config_get(spec.config_url_key, "") or ""))
                if port:
                    return port
            except Exception:
                pass
    return spec.default_port


def _port_of(url: str) -> Optional[int]:
    """The port in a URL or DSN, or None. Never raises on user-edited text."""
    if not url:
        return None
    try:
        parsed = urlparse(url if "://" in url else "//" + url)
        return int(parsed.port) if parsed.port else None
    except Exception:
        return None


def probe_service(spec: ServiceSpec, port: Optional[int],
                  timeout: float = PROBE_TIMEOUT) -> Optional[Dict[str, Any]]:
    """Talk to the service the way VAF talks to it. None when it has no probe.

    A running container is not a reachable one: this is the step that catches a
    firewall dropping loopback traffic, a service still starting, and a port
    published somewhere other than where VAF looks.
    """
    if not spec.probe:
        return None
    if spec.probe != "postgres" and not port:
        return None
    try:
        if spec.probe == "postgres":
            try:
                from vaf.memory.database import check_db_connection_sync
            except Exception:
                return _probe_tcp(port, timeout)
            ok = bool(check_db_connection_sync(timeout_seconds=timeout))
            return {"kind": "postgres", "ok": ok,
                    "detail": "" if ok else "SELECT 1 did not answer"}
        if spec.probe == "tcp":
            return _probe_tcp(port, timeout)
        if spec.probe.startswith("http:"):
            return _probe_http(spec.probe[len("http:"):], port, timeout)
    except Exception as e:
        return {"kind": spec.probe, "ok": False, "detail": str(e)[:200]}
    return None


def _probe_tcp(port: Optional[int], timeout: float) -> Dict[str, Any]:
    try:
        with socket.create_connection(("127.0.0.1", int(port or 0)), timeout=timeout):
            return {"kind": "tcp", "ok": True, "detail": ""}
    except Exception as e:
        return {"kind": "tcp", "ok": False, "detail": str(e)[:200]}


def _probe_http(path: str, port: Optional[int], timeout: float) -> Dict[str, Any]:
    import urllib.request

    url = f"http://127.0.0.1:{int(port or 0)}{path or '/'}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - loopback only
            code = int(getattr(resp, "status", 0) or 0)
            return {"kind": "http", "ok": 200 <= code < 500, "detail": f"HTTP {code}"}
    except Exception as e:
        return {"kind": "http", "ok": False, "detail": str(e)[:200]}


def probe_host_forwarding(path: str = HOST_FORWARDING_PATH,
                          system: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Is the Linux host forwarding packets for its containers? None where the
    question does not arise (macOS and Windows run the engine in a VM that
    forwards for itself) or the file cannot be read; else {"ok", "value"}.

    A file read, not a command: it costs nothing, needs no privilege, and is the
    same number `sysctl net.ipv4.ip_forward` prints."""
    if (system or platform.system()) != "Linux":
        return None
    try:
        with open(path, "r", encoding="ascii") as fh:
            value = int((fh.read() or "").strip() or "0")
    except Exception:
        return None
    return {"ok": value == 1, "value": value}


def derive_host_status(forwarding: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure: the host row of a snapshot. `forwarding_ok` is None where the probe
    does not apply, so a caller can tell "fine" from "not a Linux host"."""
    if forwarding is None:
        return {"ip_forward": None, "forwarding_ok": None, "reason": ""}
    if forwarding.get("ok"):
        return {"ip_forward": 1, "forwarding_ok": True, "reason": ""}
    return {
        "ip_forward": int(forwarding.get("value") or 0),
        "forwarding_ok": False,
        "reason": ("IP forwarding is off on this host (net.ipv4.ip_forward = 0), so the "
                   "containers run but none of them can reach the internet: the browser "
                   "cannot start, and no image or model can be pulled. Docker switches it on "
                   "when it starts; a firewall reload or a system update that re-applies "
                   "/etc/sysctl.d switches it back off. Repair switches it on again."),
    }


def enable_host_forwarding(run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                           elevation: Optional[Callable[[], List[str]]] = None,
                           ) -> Dict[str, Any]:
    """Switch IP forwarding on for good, with the privilege dialog of the platform.

    One elevation covers both halves: the live switch (`sysctl -w`) and the drop-in
    under /etc/sysctl.d that wins the next `sysctl --system`, which is exactly the
    call that keeps switching it off. Returns {"ok", "detail"}; never raises.

    With the default lane, a process that cannot gain root (the server's systemd service,
    `vaf.network.firewall.elevation_unavailable`) does not try: the detail names why, and
    the repair step adds the two commands to run by hand. An injected `elevation` is the
    caller's own lane and is not second-guessed."""
    if elevation is None:
        from vaf.network.firewall import elevation_unavailable
        reason = elevation_unavailable()
        if reason:
            return {"ok": False, "detail": f"this process cannot gain root: {reason}"}
        from vaf.network.firewall import elevation_argv as elevation
    inner = ("sysctl -w net.ipv4.ip_forward=1 && mkdir -p /etc/sysctl.d && "
             f"printf 'net.ipv4.ip_forward = 1\\n' > {HOST_FORWARDING_DROPIN}")
    argv = list(elevation()) + ["sh", "-c", inner]
    try:
        result = run(argv, capture_output=True, text=True, timeout=ELEVATION_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"ok": False, "detail": "the password dialog was not answered in time"}
    except Exception as e:
        return {"ok": False, "detail": str(e)[:200]}
    if result.returncode != 0:
        detail = ((result.stderr or "") or (result.stdout or "")).strip().splitlines()
        return {"ok": False, "detail": (detail[-1].strip()[:200] if detail
                                       else f"exit status {result.returncode}")}
    return {"ok": True, "detail": ""}


def derive_service_status(spec: ServiceSpec,
                          inspect: Optional[Dict[str, Any]],
                          cfg_port: Optional[int],
                          probe: Optional[Dict[str, Any]],
                          stack_starting: bool = False,
                          needed: bool = True) -> Dict[str, Any]:
    """Pure: one service's row from its probe results.

    States: ok, warn (something is off but nothing the user depends on is
    down), error (a required service is unusable), absent (never created),
    off (the inference profile leaves it out: `service_stack.needed_services`).
    `reason` is one honest sentence, because it is what the dialog and the
    terminal both print.
    """
    exists = inspect is not None
    running = False
    crashed = False
    health = "none"
    starting_left = 0
    host_ports: List[Dict[str, str]] = []
    if inspect is not None:
        try:
            state = inspect.get("State") or {}
            running = bool(state.get("Running"))
            # Stopped by a stop ends in 0, 143 (SIGTERM) or 137 (SIGKILL after the stop's
            # grace): measured, `compose stop` leaves tts and stt at 143. Anything else is a
            # crash, and a stack start under way does not make that "on its way up".
            crashed = (str(state.get("Status") or "") in ("exited", "dead")
                       and int(state.get("ExitCode") or 0) not in (0, 137, 143))
            health = str(((state.get("Health") or {}).get("Status") or "none"))
            if running:
                starting_left = _startup_seconds_left(inspect, health)
            bindings = (inspect.get("HostConfig") or {}).get("PortBindings") or {}
            for cport, binds in (bindings or {}).items():
                for b in (binds or []):
                    host_ports.append({
                        "container_port": str(cport),
                        "host_ip": str(b.get("HostIp") or ""),
                        "host_port": str(b.get("HostPort") or ""),
                    })
        except Exception:
            pass

    bound = {p.get("host_port") for p in host_ports if p.get("host_port")}
    port_mismatch = bool(running and cfg_port and bound and str(cfg_port) not in bound)

    probe_ok: Optional[bool] = None if probe is None else bool(probe.get("ok"))
    # A container inside its own start window is BOOTING, not broken. Checked
    # before the probe verdict on purpose: a database that has not finished
    # starting does not answer yet, and calling that "does not answer" sends the
    # user to a repair button for something that only needs a few more seconds.
    # Docker's own health verdict outranks the window in both directions
    # (`_counts_as_starting`): a container it calls healthy that answers is up.
    starting = _counts_as_starting(running, health, starting_left, probe_ok)
    # A stack start under way brings the containers up in phases, the optional ones after
    # a build that can take minutes: one it has not reached yet is on its way, not broken.
    pending = bool(stack_starting and not running and not crashed)

    if not needed:
        # Left out by the inference profile: never started, never repaired, never a fault.
        return {
            "name": spec.container_name, "service_key": spec.service_key,
            "required": False, "needed": False, "exists": exists, "running": running,
            "health": health, "host_ports": host_ports, "configured_port": cfg_port,
            "port_mismatch": False, "probe": None, "probe_ok": None,
            "starting": False, "starting_seconds_left": 0, "state": "off",
            "reason": inference_profile.not_used() + (
                " It still runs from before; `vaf profile api --prune` stops and removes it."
                if running else ""),
        }
    if pending:
        starting = True
        state = "warn"
        reason = "The stack start has not brought this container up yet."
    elif not exists:
        state = "error" if spec.required else "absent"
        reason = ("The container was never created. Repair can bring it up."
                  if spec.required else
                  "Optional service, not installed on this machine.")
    elif not running:
        state = "error" if spec.required else "warn"
        reason = "The container exists but is stopped."
    elif port_mismatch:
        state = "error" if spec.required else "warn"
        reason = (f"The container publishes host port {sorted(bound)[0]}, but VAF is "
                  f"configured to reach it on {cfg_port}.")
    elif starting:
        state = "warn"
        reason = ("The container is still starting up"
                  + (f" (about {starting_left}s left)." if starting_left else "."))
    elif probe_ok is False:
        state = "error" if spec.required else "warn"
        detail = str((probe or {}).get("detail") or "").strip()
        reason = "The container runs but does not answer" + (f": {detail}" if detail else ".")
    elif health == "unhealthy":
        state = "warn"
        reason = "The container answers, but its own health check reports unhealthy."
    else:
        state = "ok"
        reason = "Connected."

    return {
        "name": spec.container_name,
        "service_key": spec.service_key,
        "required": spec.required,
        "needed": True,
        "exists": exists,
        "running": running,
        "health": health,
        "host_ports": host_ports,
        "configured_port": cfg_port,
        "port_mismatch": port_mismatch,
        "probe": probe,
        "probe_ok": probe_ok,
        "starting": starting,
        # A row that is not starting carries no countdown, even inside its window.
        "starting_seconds_left": starting_left if starting else 0,
        "state": state,
        "reason": reason,
    }


def _counts_as_starting(running: bool, health: str, starting_left: int,
                        probe_ok: Optional[bool]) -> bool:
    """Pure: whether a container is booting rather than up or broken.

    Docker's own health verdict decides wherever it exists; the start window
    (`_startup_seconds_left`) only fills the gap Docker leaves:

    - `starting`: always, inside the window and past it. No check has succeeded yet.
    - `healthy`: only inside the window AND while VAF's own probe fails. Healthy and
      answering, or healthy with no probe, is up. The exception is STT: its compose
      check ends in `|| exit 0`, so Docker calls it healthy at the first check while
      the webservice is still loading its model and not listening yet.
    - `unhealthy`: never. Docker reports it only after a check succeeded and then
      failed `retries` times (failures before the first success do not count, measured
      on Docker 29), so it is a fault, never a boot.
    - no `Health` block (`none`): only inside the window. Without a Docker verdict the
      window is all there is, and a container without a check has no start period.
    """
    if not running:
        return False
    if health == "starting":
        return True
    if health == "unhealthy" or starting_left <= 0:
        return False
    if health == "healthy":
        return probe_ok is False
    return True


def _startup_seconds_left(inspect: Dict[str, Any], health: str) -> int:
    """How much of this container's own start window is left, or 0.

    Both numbers come from the container rather than from a constant here: the
    compose file gives each service its own start period (30s for the database,
    120s for the speech services), so any figure VAF invented would be wrong for
    most of them in one direction or the other.
    """
    from datetime import datetime, timezone

    try:
        period_ns = int(((inspect.get("Config") or {}).get("Healthcheck") or {})
                        .get("StartPeriod") or 0)
        if period_ns <= 0:
            return 0
        started_raw = str((inspect.get("State") or {}).get("StartedAt") or "")
        if not started_raw:
            return 0
        # Docker prints nanosecond precision, which fromisoformat rejects.
        cleaned = started_raw.replace("Z", "+00:00")
        if "." in cleaned:
            head, _, tail = cleaned.partition(".")
            frac = "".join(ch for ch in tail if ch.isdigit())[:6]
            offset = tail[len(frac):] if not tail[len(frac):].isdigit() else ""
            for marker in ("+", "-"):
                idx = tail.find(marker)
                if idx != -1:
                    offset = tail[idx:]
                    break
            cleaned = f"{head}.{frac or '0'}{offset or '+00:00'}"
        started = datetime.fromisoformat(cleaned)
        elapsed = (datetime.now(timezone.utc) - started).total_seconds()
        left = int(period_ns / 1_000_000_000 - elapsed)
        # health "starting" is docker's own verdict and outranks the arithmetic:
        # a slow first boot can outlast the window and still be starting.
        if left <= 0:
            return 1 if health == "starting" else 0
        return left
    except Exception:
        return 0


def probe_sandbox() -> Optional[Dict[str, Any]]:
    """The sandbox environments at a glance (`EnvironmentManager.summary`), or None
    when docker does not list them."""
    try:
        from vaf.core.environments import get_environment_manager
        return get_environment_manager().summary()
    except Exception:
        return None


def derive_sandbox_status(summary: Optional[Dict[str, Any]],
                          reason: str = "") -> Dict[str, Any]:
    """Pure: the snapshot's sandbox row.

    The environments are not compose services: VAF starts them itself, on demand,
    one set per person. So they are reported NEXT TO the services, not among them -
    a repair has nothing to start for them, and none existing is the normal state of
    a machine nobody has run code on yet, never a fault. States: ok (at least one
    runs), idle (none runs, or none exists yet), unknown (not listed; `reason` says
    why when the caller knows better)."""
    row = {"key": "sandbox", "name": "vaf-env-*"}
    if summary is None:
        return {**row, "state": "unknown", "environments": None, "running": None,
                "image_built": None,
                "reason": reason or "Docker did not list the sandbox environments."}
    from vaf.core.environment_image import FALLBACK_IMAGE
    total = int(summary.get("environments") or 0)
    running = min(int(summary.get("running") or 0), total)
    built = bool(summary.get("image_built"))
    text = ("None created yet; they start when code runs." if total == 0
            else f"{running} running, {total - running} stopped.")
    if not built:
        text += (f" The image is not built yet; until it is, the scratch environment runs "
                 f"on {FALLBACK_IMAGE}, without Node and without a preview.")
    return {**row, "state": "ok" if running else "idle", "environments": total,
            "running": running, "image_built": built, "reason": text}


def probe_browser_pool() -> Optional[Dict[str, Any]]:
    """The per-user browser pool at a glance (`browser_pool.pool_status`), or None
    when it cannot be read."""
    try:
        from vaf.core.browser_pool import pool_status
        return pool_status()
    except Exception:
        return None


def _gb(mb: Any) -> str:
    """Megabytes as the row's reason says them: one decimal, trailing .0 dropped."""
    text = f"{float(mb) / 1024:.1f}"
    return (text[:-2] if text.endswith(".0") else text) + " GB"


def derive_browser_pool_status(summary: Optional[Dict[str, Any]],
                               reason: str = "") -> Dict[str, Any]:
    """Pure: the snapshot's browser pool row.

    The personal browsers are no compose service: the pool starts one per person on
    demand and the idle reaper stops it, so they are reported NEXT TO the services,
    like the sandbox. None running is the normal state, and a full pool is no fault
    either (people share the fallback browser, the designed lane), so this row is
    never a problem of the stack. States: ok (at least one runs), idle (none runs),
    off (`browser_pool_max` is 0), unknown (not readable; `reason` says why when the
    caller knows better)."""
    row = {"key": "browser_pool", "name": "vaf-browser-u-*"}
    if summary is None:
        return {**row, "state": "unknown", "mode": None, "running": None, "ceiling": None,
                "room": None, "free_mb": None,
                "reason": reason or "The personal browsers could not be read."}
    mode = str(summary.get("mode") or "")
    ceiling = int(summary.get("ceiling") or 0)
    running = max(0, int(summary.get("running") or 0))
    room = max(0, int(summary.get("room") or 0))
    free = summary.get("free_mb")
    floor = int(summary.get("floor_mb") or 0)
    reserve = int(summary.get("reserve_mb") or 0)
    base = {**row, "mode": mode, "running": running, "ceiling": ceiling, "room": room,
            "free_mb": free}
    if mode == "off":
        return {**base, "state": "off", "running": 0, "room": 0,
                "reason": "Off (browser_pool_max is 0): everyone uses the shared browser."}
    if summary.get("running") is None:
        # docker did not list them: the pool refuses new ones until it does.
        return {**base, "state": "unknown", "running": None, "room": 0,
                "reason": "Docker did not list the personal browsers; none is started "
                          "until it does."}
    counts = f"{running} running, room for {room} more"
    if mode == "auto":
        if free is None:
            detail = "free memory cannot be read here, so at most the first two"
        else:
            detail = (f"{_gb(free)} free, {_gb(floor)} kept free, "
                      f"{_gb(reserve)} reserved per browser")
        text = f"Automatic: {counts} ({detail})."
    else:
        detail = f"at most {ceiling}" + ("" if free is None
                                         else f", {_gb(free)} free, {_gb(floor)} kept free")
        text = f"Fixed: {counts} ({detail})."
    return {**base, "state": "ok" if running else "idle", "reason": text}


def probe_local_engine() -> Dict[str, Any]:
    """The local engine's row (``local_engine.status_row``); never raises: a failure is a
    row in state ``unknown``."""
    try:
        from vaf.core import local_engine
        return local_engine.status_row()
    except Exception as e:      # noqa: BLE001 - shown, not raised
        return {"engine": "", "state": "unknown", "code": "unknown", "params": {},
                "text": f"The local engine's state is unknown: {e}", "version": "", "model": ""}


def collect_service_status(
    daemon_probe: Callable[[], Dict[str, Any]] = diagnose_docker_daemon,
    inspect_probe: Callable[[Sequence[str]], List[Dict[str, Any]]] = inspect_containers,
    port_reader: Callable[[ServiceSpec], Optional[int]] = configured_port,
    service_probe: Callable[[ServiceSpec, Optional[int]], Optional[Dict[str, Any]]] = probe_service,
    host_probe: Callable[[], Optional[Dict[str, Any]]] = probe_host_forwarding,
    sandbox_probe: Callable[[], Optional[Dict[str, Any]]] = probe_sandbox,
    start_probe: Optional[Callable[[], bool]] = None,
    browser_pool_probe: Callable[[], Optional[Dict[str, Any]]] = probe_browser_pool,
    engine_probe: Callable[[], Dict[str, Any]] = probe_local_engine,
) -> Dict[str, Any]:
    """Every service's state in one snapshot, plus the host's forwarding switch, the
    sandbox environments (`derive_sandbox_status`), the per-user browser pool
    (`derive_browser_pool_status`) and the local engine (`local_engine.status_row`). None
    of the last three is a service, so none is a row of `services`, and none is a repair
    target (the repair cannot install an engine).

    With the daemon down nothing else is attempted: no inspect, no probes. That
    keeps the worst case at one `docker info` (10s) instead of a timeout per service,
    which matters because a web request waits on this. The host probe is a file
    read and runs regardless: with forwarding off the containers ARE running,
    which is what makes the failure look like one per service.
    """
    daemon = daemon_probe()
    root = find_stack_root()
    host = derive_host_status(host_probe())
    services: List[Dict[str, Any]] = []

    needed = {s.service_key for s in needed_services()}
    if not daemon.get("ok"):
        sandbox = derive_sandbox_status(
            None, "Docker is not reachable, so the sandbox environments' state is unknown.")
        browser_pool = derive_browser_pool_status(
            None, "Docker is not reachable, so the personal browsers' state is unknown.")
        for spec in SERVICES:
            if spec.service_key not in needed:
                services.append(derive_service_status(spec, None, None, None, needed=False))
                continue
            services.append({
                "name": spec.container_name,
                "service_key": spec.service_key,
                "required": spec.required,
                "exists": None,
                "running": False,
                "health": "none",
                "host_ports": [],
                "configured_port": None,
                "port_mismatch": False,
                "probe": None,
                "probe_ok": None,
                "state": "unknown",
                "reason": "Docker is not reachable, so this container's state is unknown.",
            })
    else:
        sandbox = derive_sandbox_status(sandbox_probe())
        browser_pool = derive_browser_pool_status(browser_pool_probe())
        try:
            stack_starting = bool((start_probe or start_in_progress)())
        except Exception:
            stack_starting = False
        inspects = inspect_probe([s.container_name for s in SERVICES])
        by_name: Dict[str, Dict[str, Any]] = {}
        for ins in inspects:
            try:
                by_name[str(ins.get("Name") or "").lstrip("/")] = ins
            except Exception:
                continue
        for spec in SERVICES:
            ins = by_name.get(spec.container_name)
            if spec.service_key not in needed:
                services.append(derive_service_status(spec, ins, None, None, needed=False))
                continue
            cfg_port = port_reader(spec)
            probe = None
            if ins is not None and bool((ins.get("State") or {}).get("Running")):
                probe = service_probe(spec, cfg_port)
            services.append(derive_service_status(spec, ins, cfg_port, probe, stack_starting))

    # Is the stack still coming up? Surfaced at the top so a caller does not have
    # to re-derive it, and so a button can wait instead of offering to repair
    # something that is merely booting.
    starting = [s for s in services if s.get("starting")]
    return {
        "docker": {
            "available": bool(daemon.get("ok")),
            "reason": str(daemon.get("reason") or ""),
            "detail": str(daemon.get("detail") or ""),
            "root_dir": str(daemon.get("root_dir") or ""),
        },
        "stack_root": str(root) if root else None,
        "host": host,
        "services": services,
        "sandbox": sandbox,
        "browser_pool": browser_pool,
        "local_engine": engine_probe(),
        "starting": bool(starting),
        "starting_seconds_left": max([int(s.get("starting_seconds_left") or 0)
                                      for s in starting], default=0),
        "checked_at": _now_iso(),
    }


# How bad a problem of the stack is. DOWN: something VAF depends on is unusable (a required
# service, or Docker itself where VAF runs a stack). DEGRADED: VAF works, a part of it does not.
DOWN = "down"
DEGRADED = "degraded"


def stack_problems(status: Dict[str, Any]) -> List[Dict[str, str]]:
    """Pure: what is wrong in a `collect_service_status` snapshot, one entry per problem
    ({name, severity, reason}). The one reading of the snapshot both verdicts use: the exit
    code of `vaf repair --check` (any DOWN) and the health check (vaf/core/health.py).

    A required service in `error` or `unknown` is DOWN; any other needed service in `warn`,
    `error` or `unknown` (still starting included) is DEGRADED, and so is the host's IP
    forwarding switched off (every container runs, none reaches the internet). Rows the
    profile leaves out (`off`) and optional services never installed (`absent`) are no
    problem. Without a compose file (a pip install) VAF manages no container, so their rows
    are no problem either - `vaf repair` says the same; the host row still counts, because the
    sandbox environments are VAF's containers there too."""
    problems: List[Dict[str, str]] = []
    for svc in (status.get("services") or []) if status.get("stack_root") else []:
        state = str(svc.get("state") or "")
        if state in ("ok", "off", "absent") or svc.get("needed") is False:
            continue
        severity = DOWN if svc.get("required") and state in ("error", "unknown") else DEGRADED
        problems.append({"name": str(svc.get("name") or svc.get("service_key") or "?"),
                         "severity": severity, "reason": str(svc.get("reason") or state)})
    host = status.get("host") or {}
    if host.get("forwarding_ok") is False:
        problems.append({"name": "host", "severity": DEGRADED,
                         "reason": str(host.get("reason") or "IP forwarding is off.")})
    return problems


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _daemon_hint() -> str:
    """What to type when the daemon is down, per platform."""
    system = platform.system()
    if system == "Linux":
        return ("Start it with `sudo systemctl start docker` (or start Docker Desktop) "
                "and run the repair again.")
    if system == "Darwin":
        return "Start Docker Desktop, or run `colima start`, and repair again."
    return "Start Rancher Desktop or Docker Desktop and run the repair again."


def _firewall_hint() -> str:
    """Where to look when a container runs, publishes its port, and still cannot be reached."""
    system = platform.system()
    if system == "Linux":
        return ("Check the local firewall (iptables/nftables, the DOCKER-USER chain) "
                "for a rule dropping traffic to the published loopback ports.")
    if system == "Darwin":
        return "Check the macOS application firewall for a rule blocking the container ports."
    return ("Check Windows Defender Firewall for a rule blocking loopback traffic to "
            "the container ports.")


def repair_service_stack(
    log: Optional[Callable[[str], None]] = None,
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    status_probe: Callable[[], Dict[str, Any]] = collect_service_status,
) -> Dict[str, Any]:
    """Try to make the stack healthy, and say what was done at every step.

    Returns {ok, steps: [{step, action, ok, message}], status_after}. `progress`
    is called with each step as it finishes, so the terminal and the dialog can
    show a run that takes minutes instead of a spinner that says nothing.
    """
    steps: List[Dict[str, Any]] = []

    def add(step: str, action: str, ok: bool, message: str) -> None:
        entry = {"step": step, "action": action, "ok": bool(ok), "message": message}
        steps.append(entry)
        if log is not None:
            try:
                log(f"[{'ok' if ok else 'failed'}] {step}: {message}")
            except Exception:
                pass
        if progress is not None:
            try:
                progress(dict(entry))
            except Exception:
                pass

    def finish(status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        final_status = status if status is not None else status_probe()
        failed_required = [
            s for s in final_status.get("services", [])
            if s.get("required") and s.get("state") in ("error", "unknown")
        ]
        # Anything still not green, optional included. `ok` decides the exit
        # code and stays required-only (an optional image that will not build
        # must not fail a repair), but a caller that says "healthy" out loud
        # needs to know about the rest - saying it while a container the user
        # can SEE listed as a problem is still down is how a report stops
        # being believed.
        degraded = [str(s.get("name")) for s in final_status.get("services", [])
                    if s.get("state") not in ("ok", "absent", "off")]
        return {
            "ok": not failed_required and all(s["ok"] for s in steps),
            "degraded": degraded,
            "steps": steps,
            "status_after": final_status,
        }

    # 1. The engine itself.
    daemon = diagnose_docker_daemon()
    if daemon.get("ok"):
        add("daemon", "check", True, "The Docker daemon is reachable.")
    elif daemon.get("reason") == "permission_denied":
        add("daemon", "check", False,
            "Docker refuses this user access to its socket. Add yourself to the docker "
            "group (`sudo usermod -aG docker $USER`) and log in again, or use rootless "
            "Docker. VAF will not change system permissions for you.")
        return finish()
    elif daemon.get("reason") == "no_cli":
        add("daemon", "check", False,
            "No docker executable was found. Install Docker (or Rancher Desktop) and "
            "run the repair again.")
        return finish()
    else:
        launched = attempt_docker_daemon_start(log)
        ready = False
        if launched:
            deadline = time.time() + DAEMON_WAIT_SECONDS
            while time.time() < deadline:
                if is_docker_daemon_running():
                    ready = True
                    break
                time.sleep(2)
        if ready:
            add("daemon", "start", True, "The container engine was started and is ready.")
        else:
            add("daemon", "start", False,
                "The container engine did not come up. " + _daemon_hint())
            return finish()

    # 2. The compose file. A pip install has none, and that is not a defect -
    #    so this step passes. Marking it failed would drag the whole run's
    #    verdict down while its own message says nothing is wrong, and the
    #    services themselves already decide the verdict.
    root = find_stack_root()
    if root is None:
        add("stack_root", "check", True,
            NO_STACK_HERE + " This is normal for a pip install. VAF does not use a compose "
            "file from the current folder. To have VAF start the services of its own source "
            "checkout, install it from there with `pip install -e .`.")
        return finish()
    add("stack_root", "check", True, f"Using the compose file in {root}.")

    before = status_probe()

    # 3. The host's forwarding switch, BEFORE any container is touched: with it
    #    off, every restart below would succeed and change nothing, and the
    #    final firewall hint would send the user looking in the wrong place.
    forwarding_was_off = (before.get("host") or {}).get("forwarding_ok") is False
    if forwarding_was_off:
        switched = enable_host_forwarding()
        if switched.get("ok"):
            add("host_forwarding", "sysctl", True,
                "Switched IP forwarding on (net.ipv4.ip_forward = 1) and wrote "
                f"{HOST_FORWARDING_DROPIN} so it stays on. The containers have their "
                "internet access back; the browser recovers on its own within a minute.")
        else:
            add("host_forwarding", "sysctl", False,
                "IP forwarding is off on this host and could not be switched on "
                f"({switched.get('detail') or 'no privileges'}). Run "
                "`sudo sysctl -w net.ipv4.ip_forward=1` and put `net.ipv4.ip_forward = 1` "
                f"into {HOST_FORWARDING_DROPIN}; until then no container can reach the internet.")

    # 4. Anything missing or stopped: one idempotent `compose up`. Optional
    #    services count here too - `compose up` starts them best-effort anyway,
    #    and a stopped optional container is shown to the user as a problem, so
    #    a repair that skips it answers a question nobody asked.
    down = [s for s in before.get("services", [])
            if s.get("state") != "off" and (not s.get("exists") or not s.get("running"))]
    if down:
        names = ", ".join(str(s.get("name")) for s in down)
        lines: List[str] = []
        started = ensure_service_stack(log=lines.append)
        tail = " ".join(lines[-2:]).strip()
        add("compose_up", "up", bool(started),
            (f"Started the missing services ({names})." if started
             else f"Could not start {names}." ) + (f" {tail}" if tail else ""))
    else:
        add("compose_up", "skip", True, "Every container was already running.")

    # 5. Running but unreachable: restart the container itself. A port mismatch
    #    is excluded here on purpose - restarting cannot fix a disagreement
    #    about which port to use, it only hides the reason for a while.
    after_up = status_probe()
    for svc in after_up.get("services", []):
        if not svc.get("running") or svc.get("port_mismatch") or svc.get("state") == "off":
            continue
        if svc.get("starting"):
            # Restarting a container that is still booting throws away the
            # progress it has made and starts the wait over.
            add(f"starting:{svc.get('name')}", "wait", True,
                f"{svc.get('name')} is still starting; left alone.")
            continue
        unhealthy = svc.get("health") == "unhealthy"
        unreachable = svc.get("probe_ok") is False
        if not (unhealthy or unreachable):
            continue
        name = str(svc.get("name"))
        try:
            result = _run_docker(["restart", "-t", "5", name], timeout=90)
            ok = result.returncode == 0
            detail = ((result.stderr or "") or (result.stdout or "")).strip()[:200]
        except Exception as e:
            ok, detail = False, str(e)[:200]
        add(f"restart:{name}", "restart", ok,
            f"Restarted {name}." if ok else f"Could not restart {name}: {detail}")

    # 6. Port mismatches: named, never corrected.
    for svc in after_up.get("services", []):
        if not svc.get("port_mismatch"):
            continue
        spec = service_by_container(str(svc.get("name")))
        where = (f"the config key `{spec.config_url_key}`" if spec and spec.config_url_key
                 else (f"the environment variable {spec.env_url_var}" if spec and spec.env_url_var
                       else "the configured URL"))
        add(f"config:{svc.get('name')}", "report", False,
            f"{svc.get('reason')} Change {where} to the published port, or set the "
            f"matching port variable in ~/.vaf/compose.env and start the stack again. "
            f"VAF does not rewrite this for you.")

    # 7. Whatever is still unreachable after a restart: the network in between.
    #    Unless forwarding was just switched on - then the container is
    #    recovering from THAT, and a firewall hint would point the wrong way.
    final = status_probe()
    for svc in final.get("services", []):
        if svc.get("running") and svc.get("probe_ok") is False and not svc.get("port_mismatch"):
            if forwarding_was_off:
                add(f"recovering:{svc.get('name')}", "report", True,
                    f"{svc.get('name')} does not answer yet; it is recovering from the "
                    f"forwarding switch. Check again in a minute.")
                continue
            add(f"firewall:{svc.get('name')}", "report", False,
                f"{svc.get('name')} runs and publishes its port but still does not "
                f"answer. " + _firewall_hint())

    return finish(final)
