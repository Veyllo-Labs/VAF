# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Sandbox environments: a container, a volume and a network of their own, per person.

An environment is where an agent runs, edits and tests code without touching the
host or anybody else's work. The main agent and the coder reach the same one by its
id; the CLI (`vaf env`) and the web UI list and remove them.

THE MODEL
- Kinds:
  - `temporary`: removed whole (container, volume, network, state) when it
    expires, default 24 h after the last use;
  - `project`: kept across restarts, packages stay installed. Stopped after
    `sandbox_env_idle_stop_minutes` without a running process, never removed
    unasked;
  - the scratch environment: exactly one per person, fixed name, for
    python_sandbox and run_tests. It extends itself on use and is exempt from the
    count and memory limits, because those lanes must keep answering.
- Names are `vaf-env-<scope hash>-<id>`, `vaf-env-vol-<id>`, `vaf-env-net-<id>`.
  The scope hash (containers.scope_hash) keeps a listing from saying who uses the
  machine.
- Docker LABELS on all three carry the identity (`org.veyllo.vaf.env.*`: id, owner,
  kind, network, created). Labels cannot change after creation, so what changes
  (name, expiry, last use, the project path) lives in a state file per environment
  under `<vaf dir>/environments/`, written atomically under a cross-process lock:
  the web server, the CLI and a coder child each run their own manager.
- Ownership is the owner label, checked on every operation. An admin may list and
  delete another person's environment, never run anything in it.
- A missing scope means the machine owner, the one definition everywhere in VAF
  (config.resolve_caller_username); no owner configured means refused. The old
  sandbox's shared "no scope" bucket does not come back.

ISOLATION, measured on Docker 29.7 before this was written
- Every environment runs non-root (the caller's uid:gid on Linux, so files in a
  mounted project stay theirs; the image's uid 10001 elsewhere), with `--init`,
  every capability dropped, `no-new-privileges`, a pids limit, memory and CPU limits.
- THE ROOT LANE, for the coder only (`exec_in(as_root=True)`, behind the coder's
  `bash(as_root=true)`): a temporary or project environment is created with six
  capabilities added back (ROOT_LANE_CAPS), which only a root process can use - the
  environment's own user has no ambient capabilities and no-new-privileges keeps setuid
  from granting any. Measured: with every capability dropped a root `apt-get` fails;
  with these six it updates and installs, while the environment's user still cannot
  write a system folder. What a root command leaves in /workspace is given back to the
  environment's user at once (a mounted project is the person's own folder: a root-owned
  file there could not be removed without sudo). NAMED BOUNDARY: the main agent's
  sandbox_exec and `vaf env exec` have no root lane; it exists to let the coder set up
  what it builds, and nothing reaches the host as root. The scratch environment has none.
  No docker socket and no host path besides the project are ever mounted, and no host
  secret is passed in.
- The project folder is mounted by name (`-v`, which `:z` needs) and checked at EVERY start
  (create, `readopt`, a restart after an idle stop, which resolves the stored path anew):
  before it, the stored path is held as a handle with itself as the expected real path
  (`_held_mount`); after it, on a daemon that shares this kernel, the host's kernel is asked
  for the `dev:ino` of /workspace through the container's process (`_mounted_identity`,
  never a tool inside the container, which a root command could replace), and it must be
  the handle's (`_check_mount`), else the container is stopped (killed if a stop does not
  take) and the start refused. Until that check passed the start is marked unverified in a
  file beside the record, with the identity held for that start and a token of the start,
  and every command path (`_ensure_running`) that finds the container running and still
  marked checks the mount itself first, against that identity: a second request, or another
  process, cannot slip a command in between `docker start` and the check, a check that
  finishes late clears only its own start's mark, and a container whose stop failed (or
  whose removal did not take, which keeps its record and mark) stays refused.
  NAMED BOUNDARIES (and those of `vaf.core.folder_mount`):
  - the container's own command runs at the start, before the check: a project environment
    keeps its writable layer, so a program the root lane put in place of `sleep` (or a
    library it loads) runs then. With a folder swapped in during the moment between VAF's
    open and docker's start, it can reach that folder, whatever folder the link names, until
    the check stops the container: about 100 ms later (114 ms measured under the lowest CPU
    priority). It needs the root lane AND a process winning that moment; a start lane that
    runs nothing from the writable layer would close it.
  - a daemon in a VM (Docker Desktop) is not checked after the start (other numbers); for a
    daemon on this kernel that runs containers under another user (rootless, userns-remap),
    whether the host can read `/proc/<pid>/root` is unmeasured: where it cannot, the start is
    refused (measured readable on a native rootful daemon);
  - `:z` relabels what docker resolved before the check can refuse;
  - a `docker start` made outside VAF (a person at the terminal) is not checked.
- Network profiles, each on the environment's own network:
  - `none`: an `--internal` network created with
    `com.docker.network.bridge.gateway_mode_ipv4=isolated`. A plain internal network
    still reached the host through its own gateway (measured: VAF's port 8443
    answered from one); with the isolated gateway mode the host was unreachable on
    every address. That mode needs Docker 28; on an older engine the network is
    created without it and the environment says so (`degraded`).
  - `registries`: the same isolated network plus the shared proxy `vaf-env-proxy`
    (tinyproxy from the environment image, `FilterDefaultDeny`, anchored host
    patterns from `sandbox_env_registry_hosts`, CONNECT to ports 443 and 80 only).
    Measured: pip and npm installed through it, while example.com, an IP literal
    and a look-alike host were refused with 403 and the direct route was closed.
  - `open`: an ordinary bridge with internet access.
  - scratch: open, plus `host.docker.internal` for the Tool Bridge, which is how
    python_sandbox always worked.
- NAMED BOUNDARIES, also said in the tools' descriptions:
  - `open` is not "internet only": the gateway reaches whatever listens on the host's
    0.0.0.0 (the Tool Bridge, token-protected; VAF in LAN mode, login-protected), and
    the LAN is reachable.
  - `registries` does not stop data leaving through the allowed hosts themselves
    (`npm publish`, a push with a token the code brought along).
  - No disk quota: overlay2 has none without xfs project quotas. The count of
    environments per person is limited and their size is shown.

LIFECYCLE
- The reaper (a thread in the long-lived process; `start_reaper`) removes expired
  temporary environments and stops idle project ones. "Busy" is asked of docker - a
  process carrying a VAF run or process marker inside the container - never of this
  process's memory, because another process may be the one using it. Removal is
  idempotent: several reapers may race.
- Background processes (`start_process`): at most `processes.MAX_PER_CHAT` (8) run in
  one environment at a time, counted and reserved (a placeholder record) in one step
  under the state lock; the status read before it runs outside the lock, and a start
  docker answered after that read counts as running. A stop that comes while docker is
  still starting one ends it once docker has. Whether a start may promise a report is the
  caller's question (`processes.background_refusal`, asked by VAF's tools). The process
  that started one with a chat to report to watches it itself, every
  PROCESS_WATCH_INTERVAL_S (5 s), so the wake turn lands in that process's own queue: the
  web server's, the TUI's. The reaper is the backstop for a process whose watcher is gone
  (a restart, a short CLI command) and for records without one (no chat, a sub-agent
  child); it leaves the report of a record another LIVE process watches to that process,
  but applies `sandbox_env_process_max_hours` to every record, because a live pid does
  not prove its watcher still looks; an overdue process counts as ended only once its
  kill succeeded and docker no longer lists it. Whoever reports claims the record under
  the state lock first (re-read, `notified` set, written), so one ended process is
  reported once by intent; without `filelock` that lock holds only between threads. A
  process started with a `cleanup_dir` has that folder removed when it is reported or
  stopped; its log under PROC_DIR stays as long as the container, so it can still be read
  after the wake. A placeholder that never ran is removed on the next look.
- VAF's quit stops every environment that is not busy (`stop_all_at_quit`); they are
  started with `docker run`, so the stack's `compose stop` never sees them.
- An account whose access is taken away has its environments stopped (a revocation
  listener).
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import posixpath
import re
import secrets
import subprocess
import tarfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from vaf.core import containers, environment_image

logger = logging.getLogger("vaf.core.environments")

LABEL = "org.veyllo.vaf.env"
KINDS = ("temporary", "project")
SCRATCH_KIND = "scratch"
# Ordered by how much reaches out; `sandbox_env_network_max` caps along this order.
NETWORKS = ("none", "registries", "open")
WORKSPACE = "/workspace"
IMAGE_UID = "10001:10001"
PROXY_CONTAINER = "vaf-env-proxy"
PROXY_NETWORK = "vaf-env-proxy-out"
PROXY_PORT = 8888
ISOLATED_GATEWAY = {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
READ_LIMIT_BYTES = 200_000
PROC_DIR = "/tmp/vaf-env-proc"
# How often the starting process looks at the background processes it watches. One
# `docker ps` and one `docker exec` per watched environment and tick (an exec is ~80 ms).
PROCESS_WATCH_INTERVAL_S = 5.0
# A background process's `label` (what lists and the wake show instead of the command).
PROCESS_LABEL_MAX = 160
# How long a start's placeholder record ("starting") counts as running: the start's
# `docker exec -d` gives up after 30 s, so an older one was left by a crash in between.
PROCESS_START_GRACE_S = 60.0
# The only folders a background process may have removed when it ends: a run folder of
# VAF's own under /tmp, named by a lane and a hex id (python_sandbox's /tmp/vaf_run_<id>).
_CLEANUP_RE = re.compile(r"/tmp/vaf_[a-z]+_[0-9a-f]{6,32}")      # fullmatch only
# Added back to a temporary or project environment for the coder's root lane (see the
# module docstring): what a package manager needs as root, and nothing for anyone else.
ROOT_LANE_CAPS = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "SETUID", "SETGID")
_PROC_ID_RE = re.compile(r"^p[0-9a-f]{8}$")
TRANSFER_LIMIT_BYTES = 200 * 1024 * 1024

# The defaults live here as well as in Config.DEFAULTS: an embedder building on the
# facade without a config file still gets working limits. A guard test pins the two
# copies together.
DEFAULTS: Dict[str, Any] = {
    "max_per_user": 3,
    "memory_mb": 1024,
    "memory_max_mb": 4096,
    "cpus": 1.0,
    "pids": 512,
    "temp_ttl_hours": 24,
    "idle_stop_minutes": 30,
    "min_free_mb": 1500,
    "process_max_hours": 8,
    "network_max": "open",
    "registry_hosts": [
        "pypi.org", "files.pythonhosted.org",
        "registry.npmjs.org", "registry.yarnpkg.com",
        "github.com", "codeload.github.com", "objects.githubusercontent.com",
        # The image's own apt sources, for the root lane: apt honours the proxy variables.
        "deb.debian.org", "security.debian.org",
    ],
}
SCRATCH_MEMORY_MB = 512
SCRATCH_CPUS = 0.5

_ID_RE = re.compile(r"^[a-z0-9-]{1,40}$")
_OWNER_RE = re.compile(r"^[0-9a-f]{12}$")        # containers.scope_hash
MIN_MEMORY_MB = 128


def housekeeping_off() -> bool:
    """`VAF_SANDBOX_ENV_HOUSEKEEPING_OFF`: no reaper thread, no stop on quit or
    revocation. The test suite sets it session-wide: a reaper there would judge the
    developer's REAL environments against the suite's scratch state directory and clear
    their volumes as orphans."""
    return str(os.environ.get("VAF_SANDBOX_ENV_HOUSEKEEPING_OFF", "")).strip().lower() in ("1", "true", "yes")


class EnvironmentRefused(Exception):
    """An operation that cannot be done, with the reason a person can act on."""


class EnvironmentsUnlisted(EnvironmentRefused):
    """Docker did not list the environments (it is down or did not answer): unmeasured, which
    is not the same as "no such environment". A subclass, so every caller that catches a
    refusal still catches it; the web routes answer it with 503 instead of 404."""


def setting(name: str) -> Any:
    """One limit: `VAF_SANDBOX_ENV_<NAME>` first, then the admin-only config key
    `sandbox_env_<name>`, then DEFAULTS. Typed like the default; a value that does
    not parse falls back to the default rather than switching a limit off."""
    default = DEFAULTS[name]
    raw: Any = os.environ.get(f"VAF_SANDBOX_ENV_{name.upper()}")
    if raw is None or str(raw).strip() == "":
        try:
            from vaf.core.config import Config
            raw = Config.get(f"sandbox_env_{name}")
        except Exception:
            raw = None
    if raw is None:
        return default
    try:
        if isinstance(default, bool):
            return str(raw).strip().lower() in ("1", "true", "yes", "on")
        if isinstance(default, int):
            return int(raw)
        if isinstance(default, float):
            return float(raw)
        if isinstance(default, list):
            if isinstance(raw, str):
                raw = [p for p in re.split(r"[,\s]+", raw) if p]
            return [str(x).strip() for x in raw if str(x).strip()]
        return str(raw).strip()
    except Exception:
        return default


def resolve_owner(scope: Any) -> str:
    """The scope an environment belongs to. None or blank means the machine owner;
    with no owner configured there is nobody to give it to."""
    s = str(scope or "").strip()
    if s:
        return s
    try:
        from vaf.core.config import get_local_admin_scope_id
        owner = str(get_local_admin_scope_id() or "").strip()
    except Exception:
        owner = ""
    if not owner:
        raise EnvironmentRefused("no account to own the environment (no scope, and no "
                                 "local owner is configured)")
    return owner


@dataclass
class Environment:
    id: str
    kind: str
    network: str
    owner: str                      # scope hash, never the scope
    container: str
    volume: str
    net: str
    name: str = ""
    project_path: str = ""
    image: str = ""
    created: float = 0.0
    expires: float = 0.0            # 0: does not expire
    last_used: float = 0.0
    memory_mb: int = 0
    session_id: str = ""
    degraded: str = ""
    state: str = ""                 # docker's view, filled in when listed

    def describe(self) -> str:
        bits = [f"{self.id}", f"kind={self.kind}", f"network={self.network}",
                f"state={self.state or 'unknown'}"]
        if self.name:
            bits.insert(1, f"name={self.name!r}")
        if self.project_path:
            bits.append(f"project={self.project_path}")
        if self.expires:
            left = max(0, int((self.expires - time.time()) / 3600))
            bits.append(f"expires in ~{left} h")
        if self.degraded:
            bits.append(f"degraded: {self.degraded}")
        return ", ".join(bits)


@dataclass
class ExecResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    cancelled: bool = False
    extra: Dict[str, Any] = field(default_factory=dict)


def _host_user() -> str:
    """The uid:gid an environment runs as. The caller's own on a POSIX host, so files
    written into a mounted project belong to them; the image's user elsewhere (Docker
    Desktop maps ownership on its own), and also when VAF itself runs as root - the
    caller's uid would then be root in the container. NAMED BOUNDARY: under a root VAF
    a mounted project must be writable by uid 10001, and what the environment writes
    there belongs to it."""
    if hasattr(os, "getuid") and hasattr(os, "getgid") and os.name == "posix" and os.getuid() != 0:
        return f"{os.getuid()}:{os.getgid()}"
    return IMAGE_UID


def _container_path(path: str) -> str:
    """A path inside the environment: relative paths resolve against /workspace.
    posixpath on purpose - the container is Linux whatever the host is."""
    p = str(path or "").strip() or "."
    return posixpath.normpath(p if p.startswith("/") else posixpath.join(WORKSPACE, p))


class EnvironmentManager:
    """Creates, finds, runs in and removes sandbox environments. One per process
    (`get_environment_manager`); state shared through docker and the state files."""

    def __init__(self, state_dir: Optional[Path] = None) -> None:
        self._state_dir_override = Path(state_dir) if state_dir else None
        self._thread_lock = threading.RLock()
        self._reaper_alive = False
        self._closing = False
        # The background processes this process watches: env id -> (owner hash, proc ids).
        self._watched: Dict[str, Dict[str, Any]] = {}
        self._watcher_alive = False

    # -- state files ---------------------------------------------------------
    def _state_dir(self) -> Path:
        if self._state_dir_override is not None:
            d = self._state_dir_override
        else:
            from vaf.core.platform import Platform
            d = Path(Platform.vaf_dir()) / "environments"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _file_lock(self):
        from vaf.core.secure_store import _get_filelock_cls
        cls = _get_filelock_cls()
        if cls is None:
            return None
        try:
            return cls(str(self._state_dir() / ".lock"), timeout=30)
        except Exception:
            return None

    def _locked(self):
        manager = self

        class _Ctx:
            def __enter__(self_inner):
                manager._thread_lock.acquire()
                try:
                    self_inner.lock = manager._file_lock()
                    if self_inner.lock is not None:
                        self_inner.lock.acquire()
                except BaseException:
                    # A file lock that times out (filelock raises after 30 s) must not
                    # leave the thread lock held: every later operation of this
                    # process would wait on it for good.
                    manager._thread_lock.release()
                    raise
                return self_inner

            def __exit__(self_inner, *exc):
                try:
                    if self_inner.lock is not None:
                        self_inner.lock.release()
                finally:
                    manager._thread_lock.release()
                return False

        return _Ctx()

    def _read_state(self, env_id: str) -> Optional[Dict[str, Any]]:
        from vaf.core.secure_store import read_past_a_writer
        if not _ID_RE.match(env_id or ""):
            return None
        try:
            return json.loads(read_past_a_writer(self._state_dir() / f"{env_id}.json"))
        except Exception:
            return None

    def _recorded_ids(self) -> List[str]:
        """The ids of all records. `<id>.procs.json` is the process record of an environment, not
        an environment, and its stem never matches an id: taken for one, every live
        environment's process records were deleted on each pass."""
        return sorted(n[:-5] for n in os.listdir(self._state_dir())
                      if n.endswith(".json") and _ID_RE.match(n[:-5]))

    def _write_state(self, env: Environment) -> None:
        data = asdict(env)
        data.pop("state", None)
        path = self._state_dir() / f"{env.id}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        try:
            from vaf.core.secure_store import harden_path
            harden_path(path)
        except Exception:
            pass

    def _delete_state(self, env_id: str) -> None:
        for suffix in (".json", ".procs.json", ".mount-unverified"):
            try:
                (self._state_dir() / f"{env_id}{suffix}").unlink()
            except FileNotFoundError:
                pass

    # Background processes: the RECORD (who started it, from which chat, when) is kept
    # here on the host, because the wake turn needs the person's identity and code in the
    # environment must not be able to rewrite it; WHETHER it runs, its exit code and its
    # output are read from the container (a VAF_PROC_ID marker, files under PROC_DIR), so
    # the web server, the CLI and a coder child all see the same truth.
    def _read_procs(self, env_id: str, *, to_write: bool = False) -> Dict[str, Dict[str, Any]]:
        """The records. `to_write`: whoever changes and writes them gets the error of a file
        that is there but cannot be read now: written from {}, processes would run on that
        nobody lists, stops or counts."""
        from vaf.core.secure_store import read_past_a_writer
        if not _ID_RE.match(env_id or ""):
            return {}
        try:
            data = json.loads(read_past_a_writer(self._state_dir() / f"{env_id}.procs.json"))
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except OSError:
            if to_write:
                raise
            return {}
        except Exception:
            return {}

    def _write_procs(self, env_id: str, procs: Dict[str, Dict[str, Any]]) -> None:
        path = self._state_dir() / f"{env_id}.procs.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(procs, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        try:
            from vaf.core.secure_store import harden_path
            harden_path(path)
        except Exception:
            pass

    # -- docker views ----------------------------------------------------------
    def _labels(self, env: Environment) -> Dict[str, str]:
        return {
            LABEL: "1",
            f"{LABEL}.id": env.id,
            f"{LABEL}.owner": env.owner,
            f"{LABEL}.kind": env.kind,
            f"{LABEL}.network": env.network,
            f"{LABEL}.created": str(int(env.created)),
        }

    def _docker_rows(self, owner_hash: Optional[str] = None, *,
                     strict: bool = False) -> List[Dict[str, str]]:
        """Every environment container docker knows, optionally one owner's. A docker
        that does not answer reads as none, except with `strict`, which raises instead:
        the reaper must not take an outage for an empty machine and clear every record
        as an orphan."""
        args = ["ps", "-a", "--filter", f"label={LABEL}=1"]
        if owner_hash:
            args += ["--filter", f"label={LABEL}.owner={owner_hash}"]
        args += ["--format", "{{.Names}}\t{{.State}}\t{{.Label \"" + LABEL + ".id\"}}\t"
                 "{{.Label \"" + LABEL + ".owner\"}}\t{{.Label \"" + LABEL + ".kind\"}}\t"
                 "{{.Label \"" + LABEL + ".network\"}}"]
        r = containers.docker(args, timeout=30)
        if r.returncode != 0:
            if strict:
                raise EnvironmentsUnlisted(f"docker did not list the environments: "
                                           f"{(r.stderr or '').strip()[:200]}")
            return []
        rows = []
        for line in (r.stdout or "").splitlines():
            parts = line.split("\t")
            if len(parts) == 6 and parts[2]:
                rows.append(dict(zip(("container", "state", "id", "owner", "kind", "network"), parts)))
        return rows

    def _rows_of(self, owner_scope: Any, *, strict: bool = False) -> List[Dict[str, str]]:
        """One person's environment containers. Docker cannot change a label, so the machine
        owner's from under an earlier scope still carry that one and are asked for as well."""
        return [row for owner_hash in self._hashes_of(resolve_owner(owner_scope))
                for row in self._docker_rows(owner_hash, strict=strict)]

    @staticmethod
    def _hashes_of(owner: str) -> List[str]:
        from vaf.core.config import former_owner_scopes, get_local_admin_scope_id
        former = former_owner_scopes() if owner == get_local_admin_scope_id() else ()
        return [containers.scope_hash(scope) for scope in (owner, *former)]

    def _from_row(self, row: Dict[str, str]) -> Environment:
        st = self._read_state(row["id"]) or {}
        env = Environment(
            id=row["id"], kind=row["kind"], network=row["network"], owner=row["owner"],
            container=row["container"],
            volume=st.get("volume", ""), net=st.get("net", ""),
        )
        for key in ("name", "project_path", "image", "created", "expires", "last_used",
                    "memory_mb", "session_id", "degraded"):
            if key in st:
                setattr(env, key, st[key])
        env.state = row["state"]
        return env

    # -- finding ---------------------------------------------------------------
    def list(self, owner_scope: Any = None, *, everyone: bool = False) -> List[Environment]:
        """One person's environments, or with `everyone` all of them (the admin's view;
        the caller decides who may ask for it)."""
        rows = self._docker_rows() if everyone else self._rows_of(owner_scope)
        return [self._from_row(r) for r in rows]

    def summary(self) -> Dict[str, Any]:
        """The machine's sandbox at a glance, for a status surface: how many environments
        exist and how many run, everybody's, counted and nobody named, and whether the
        image is built (until it is, the scratch environment runs on FALLBACK_IMAGE).
        Raises EnvironmentRefused when docker does not list them: unmeasured is not none."""
        rows = self._docker_rows(strict=True)
        return {"environments": len(rows),
                "running": sum(1 for r in rows if r["state"] == "running"),
                "image_built": environment_image.image_present(environment_image.image_tag())}

    def get(self, owner_scope: Any, env_id: str, *, admin: bool = False) -> Environment:
        """The caller's environment by id. Someone else's answers like a missing one,
        so an id cannot be probed; `admin` lets an admin reach it to stop or delete."""
        env_id = str(env_id or "").strip()
        if not _ID_RE.match(env_id):
            raise EnvironmentRefused(f"no environment {env_id!r}")
        # Strict: a docker that does not answer raises EnvironmentsUnlisted instead of
        # reading as "no such environment", which sent people looking for a wrong id.
        rows = self._docker_rows(strict=True) if admin else self._rows_of(owner_scope, strict=True)
        for row in rows:
            if row["id"] == env_id:
                return self._from_row(row)
        raise EnvironmentRefused(f"no environment {env_id!r}")

    @staticmethod
    def _same_dir(a: str, b: str) -> bool:
        try:
            return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
        except Exception:
            return False

    def find_for_project(self, owner_scope: Any, project_dir: str) -> Optional[Environment]:
        """The caller's project environment whose /workspace is this host directory, or
        None. Compared on resolved, case-normalised paths (a symlinked home, Windows)."""
        try:
            envs = self.list(owner_scope)
        except EnvironmentRefused:
            return None
        for env in envs:
            if env.kind == "project" and env.project_path and self._same_dir(env.project_path, project_dir):
                return env
        return None

    def bind_for_project(self, owner_scope: Any, project_dir: str,
                         env_id: Optional[str] = None) -> Optional[Environment]:
        """The environment a coder run in `project_dir` works in. With `env_id`, that one,
        which must be the caller's project environment mounted at exactly this directory
        (refused otherwise: a bind mount is fixed when the container is made, so a run
        elsewhere would edit files the environment never sees). Without it, the caller's
        project environment for this directory if there is one, else None."""
        if not env_id:
            return self.find_for_project(owner_scope, project_dir)
        env = self.get(owner_scope, env_id)
        if env.kind != "project" or not env.project_path:
            raise EnvironmentRefused(f"environment {env_id} has no project folder; create one "
                                     f"with kind='project' and project_path")
        if not self._same_dir(env.project_path, project_dir):
            raise EnvironmentRefused(f"environment {env_id} works in {env.project_path}, not in "
                                     f"{project_dir}")
        return env

    # -- creating ----------------------------------------------------------------
    def _network_rank(self, network: str) -> int:
        return NETWORKS.index(network)

    @staticmethod
    def _network_cap() -> str:
        """The widest network profile the administrator allows. A cap that is no profile
        (a typo) is the narrowest one, never no cap."""
        cap = setting("network_max")
        return cap if cap in NETWORKS else NETWORKS[0]

    @staticmethod
    def _names(env_id: str, owner_hash: str, mount: str) -> tuple:
        """(container, volume, net) of a temporary or project environment, from its id and
        owner. Never read back from a record: a record is data from a file (a restored one
        among them), and these are the names removing an environment deletes."""
        return (f"vaf-env-{owner_hash}-{env_id}", "" if mount else f"vaf-env-vol-{env_id}",
                f"vaf-env-net-{env_id}")

    def create(self, owner_scope: Any, *, kind: str = "temporary", name: str = "",
               project_path: Optional[str] = None, network: Optional[str] = None,
               memory_mb: Optional[int] = None, session_id: str = "",
               user_role: Optional[str] = None, wait_for_image: bool = False) -> Environment:
        """A new temporary or project environment. Refused, with the reason, when a
        limit says no, the network profile is above the admin's cap, the project path
        is not one this person may mount, or the image is not built yet (it then starts
        building; `wait_for_image` waits for it instead - the CLI does)."""
        owner_scope = resolve_owner(owner_scope)
        if kind not in KINDS:
            raise EnvironmentRefused(f"kind must be one of {', '.join(KINDS)}")
        network = (network or ("registries" if kind == "project" else "none")).strip()
        if network not in NETWORKS:
            raise EnvironmentRefused(f"network must be one of {', '.join(NETWORKS)}")
        cap = self._network_cap()
        if self._network_rank(network) > self._network_rank(cap):
            raise EnvironmentRefused(f"network {network!r} is above what the administrator "
                                     f"allows ({cap!r}, sandbox_env_network_max)")
        mem = int(memory_mb or setting("memory_mb"))
        if mem < MIN_MEMORY_MB or mem > int(setting("memory_max_mb")):
            raise EnvironmentRefused(f"memory must be between {MIN_MEMORY_MB} and "
                                     f"{setting('memory_max_mb')} MB")
        owner_hash = containers.scope_hash(owner_scope)
        mine = [r for r in self._rows_of(owner_scope) if r["kind"] in KINDS]
        if len(mine) >= int(setting("max_per_user")):
            raise EnvironmentRefused(f"you have {len(mine)} environments, the limit is "
                                     f"{setting('max_per_user')}: delete one first")
        free = containers.mem_available_mb()
        if free is not None and free < int(setting("min_free_mb")):
            raise EnvironmentRefused(f"not enough free memory ({free} MB, the floor is "
                                     f"{setting('min_free_mb')} MB)")
        mount = self._project_mount(project_path, owner_scope, user_role)
        image = environment_image.image_tag()
        if not environment_image.image_present(image):
            if wait_for_image:
                image = environment_image.ensure_image()
            else:
                environment_image.start_background_build()
                image = None
            if not image:
                raise EnvironmentRefused("the environment image is not built yet; it is being "
                                         "built now (the first time takes a few minutes)")
        env_id = secrets.token_hex(4)
        now = time.time()
        container, volume, net = self._names(env_id, owner_hash, mount)
        env = Environment(
            id=env_id, kind=kind, network=network, owner=owner_hash,
            container=container, volume=volume, net=net,
            name=str(name or "")[:80], project_path=mount or "", image=image,
            created=now, last_used=now, memory_mb=mem, session_id=str(session_id or ""),
            expires=now + float(setting("temp_ttl_hours")) * 3600 if kind == "temporary" else 0.0,
        )
        with self._locked():
            self._write_state(env)            # first, so a crash leaves a findable record
        try:
            self._start_new(env, memory_mb=mem, cpus=float(setting("cpus")))
        except Exception:
            self._remove(env)
            raise
        return env

    def _project_mount(self, project_path: Optional[str], owner_scope: str,
                       user_role: Optional[str]) -> str:
        """The resolved project directory to mount at /workspace, or "" for none."""
        if not project_path:
            return ""
        p = self._safe_mount_path(project_path)
        try:
            from vaf.tools.filesystem import jail_allows
            allowed = jail_allows(p, user_scope_id=owner_scope, user_role=user_role, mode="write")
        except Exception:
            allowed = False
        if not allowed:
            raise EnvironmentRefused(f"{p} is outside your own project folder")
        return p

    @staticmethod
    def _safe_mount_path(project_path: str) -> str:
        """The resolved directory, when it may be mounted at /workspace at all: not the home
        directory or a folder above it, not VAF's own data, the home directory's
        configuration or VAF's code (the `:z` relabel must
        never reach those), not the folder set as VAF's web interface or one that holds it,
        and not a network share or device path, refused before anything
        resolves it (on Windows that already contacts the share). Raises EnvironmentRefused."""
        from vaf.core.path_jail import is_remote_path
        from vaf.core.workspace_guard import (REMOTE_PROJECT_DIR, assert_safe_workspace,
                                              is_unsafe_project_dir, web_ui_refusal)
        if is_remote_path(str(project_path)):
            raise EnvironmentRefused(f"{project_path} cannot be mounted: {REMOTE_PROJECT_DIR}")
        p = os.path.realpath(os.path.expanduser(str(project_path)))
        if not os.path.isdir(p):
            raise EnvironmentRefused(f"{project_path} is not a directory")
        web_ui = web_ui_refusal(p)
        if web_ui:
            raise EnvironmentRefused(f"{p} cannot be mounted: {web_ui}")
        if is_unsafe_project_dir(p):
            raise EnvironmentRefused(f"{p} cannot be mounted: it is the home directory, a "
                                     f"standard folder itself, VAF's own data, the home "
                                     f"directory's configuration or VAF's code; "
                                     f"choose a folder under Documents")
        try:
            assert_safe_workspace(p)
        except ValueError as e:
            raise EnvironmentRefused(str(e))
        return p

    @staticmethod
    def _held_mount(env: Environment):
        """The project folder held for one start (`vaf.core.folder_mount.HeldFolder`), or None
        without one. The record stores the resolved path, which is opened with itself as
        `expect_folder`: a folder swapped for a link anywhere on the way, or gone, is refused
        before docker resolves the name. `docker start` resolves the stored path again on
        every start (measured: a folder renamed aside and linked elsewhere while the
        environment was stopped was mounted, and relabelled with `:z`, at the next start)."""
        if not env.project_path:
            return None
        from vaf.core.folder_mount import HeldFolder
        from vaf.core.path_jail import PathEscape
        try:
            return HeldFolder(env.project_path, expect_folder=env.project_path)
        except (PathEscape, OSError):
            raise EnvironmentRefused(
                f"{env.project_path} is not the folder this environment was made for: it was "
                f"moved, replaced by a link, or removed, and nothing was started. Put the "
                f"folder back, or delete the environment and create a new one for the "
                f"project") from None

    @staticmethod
    def _mounted_identity(container: str, inside: str = WORKSPACE, pid: int = 0) -> str:
        """`dev:ino` of the folder mounted at ``inside`` in the running container, asked of
        the host's kernel: `/proc/<the container's process>/root` reaches the container's own
        root, so nothing of the container runs for the answer. A tool inside the container
        (its `stat`) could be replaced by a root command of the account and lie (measured: a
        planted `stat` passed the check with another folder mounted). The last part is not
        followed (a link at /workspace would resolve against the host's root) and must be a
        folder. Raises OSError when it cannot be read: no process, or a daemon whose
        container runs under another user (rootless, userns-remap). ``pid`` is the process a
        caller just asked docker for; without it docker is asked here."""
        import stat as _stat
        pid = pid or containers.container_state_and_pid(container)[1]
        if pid <= 0:
            raise OSError("the container has no running process")
        st = os.stat(f"/proc/{pid}/root{inside}", follow_symlinks=False)
        if not _stat.S_ISDIR(st.st_mode):
            raise OSError(f"{inside} is not a folder in the container")
        return f"{st.st_dev}:{st.st_ino}"

    @staticmethod
    def _quarantine(container: str) -> bool:
        """Stop a container whose mount was refused, killing it when a stop does not take.
        True when docker no longer lists it running."""
        for args in (["stop", "-t", "0", container], ["kill", container]):
            try:
                containers.docker(args, timeout=60)
            except Exception:
                pass
            try:
                state = containers.container_state(container)
                # None is also "docker did not answer": only a listed state that is not
                # running, or docker's own "no such container", counts as stopped.
                if (state is not None and state != "running") or (
                        state is None and containers.container_gone(container)):
                    return True
            except Exception:
                pass
        return False

    def _check_mount(self, env: Environment, identity: Optional[str],
                     path: Optional[str] = None) -> None:
        """Right after a start: /workspace must be the folder held for that start (its
        ``identity``, `dev:ino`, read from the host, `_mounted_identity`). Asked only of a
        daemon on this kernel (`containers.docker_shares_kernel`); a daemon in a VM shows
        other numbers, and its mount stays by name. Anything else stops the container and
        refuses; the start's unverified mark (`_mark_unverified`) stays, so no command runs in
        it until a check passes, whatever docker says about its state."""
        if not identity or not containers.docker_shares_kernel():
            return
        try:
            seen, why = self._mounted_identity(env.container), ""
        except OSError as e:
            seen, why = "", (e.strerror or str(e))
        if seen == identity:
            return
        stopped = self._quarantine(env.container)
        state = ("the environment was stopped" if stopped else
                 "the environment could not be stopped, and every command in it is refused "
                 "until the check passes")
        if why:
            raise EnvironmentRefused(
                f"could not check which folder is mounted at {WORKSPACE} ({why}); {state} and "
                f"nothing was run in it. Run the command again; if this keeps happening, the "
                f"docker daemon may run containers under another user (rootless or "
                f"userns-remap), where VAF may not be able to check the mount")
        raise EnvironmentRefused(
            f"the folder mounted at {WORKSPACE} is not {path or env.project_path}: it was "
            f"moved or replaced while the environment started; {state} and nothing was run "
            f"in it. Check the folder, then run the command again")

    # The start of an environment with a project folder is marked unverified, in a file of its
    # own beside the record, until `_check_mount` passed: a command of another request or
    # another process that finds the container already running checks the mount itself
    # first (`_ensure_running`), instead of running in a mount nobody checked yet. A file of
    # its own, because `_touch` and other writers rewrite the record from memory. The mark
    # carries the identity held for THAT start, so the other request compares with what was
    # judged, never with a folder it opens again (a folder renamed into place before the
    # start would pass that), and a token of the start: a check clears only its own start's
    # mark, so a check that finishes late never clears a newer start's.
    def _unverified_file(self, env_id: str) -> Path:
        return self._state_dir() / f"{env_id}.mount-unverified"

    def _read_mark(self, env_id: str) -> Optional[Dict[str, Any]]:
        """The start's mark, or None. A file that is there but unreadable counts as a mark
        with nothing to compare with (refused, never passed)."""
        from vaf.core.secure_store import read_past_a_writer
        path = self._unverified_file(env_id)
        try:
            raw = read_past_a_writer(path).decode("utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            return {"token": "", "identity": "", "path": ""}
        try:
            mark = json.loads(raw)
            if isinstance(mark, dict):
                return {k: str(mark.get(k) or "") for k in ("token", "identity", "path")}
        except ValueError:
            pass
        return {"token": "", "identity": "", "path": ""}

    def _mark_unverified(self, env: Environment, held) -> Optional[str]:
        """Mark a start unverified before docker starts it; returns the start's token."""
        if not env.project_path or held is None:
            return None
        token = secrets.token_hex(8)
        data = json.dumps({"token": token, "identity": held.identity, "path": env.project_path})
        with self._locked():
            path = self._unverified_file(env.id)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, path)
        return token

    def _clear_unverified(self, env: Environment, token: Optional[str]) -> bool:
        """Remove the mark of the start ``token`` names, and only that start's. False when a
        newer start's mark is there instead: the container was started again after this
        check, so what was checked is not what runs now, and the caller must not go on."""
        if not token:
            return True
        with self._locked():
            mark = self._read_mark(env.id)
            if mark is None:
                return True
            if mark["token"] != token:
                return False
            try:
                self._unverified_file(env.id).unlink()
            except FileNotFoundError:
                pass
            return True

    def _settle(self, env: Environment, token: Optional[str]) -> None:
        """After a passing check: clear its start's mark, or, when a newer start replaced it,
        check that newer start against its own held identity before the caller's command
        runs (a few times, then refuse)."""
        for _ in range(3):
            if self._clear_unverified(env, token):
                return
            mark = self._read_mark(env.id)
            if mark is None:
                return
            self._check_marked(env, mark)
            token = mark["token"]
        raise EnvironmentRefused(f"environment {env.id} was started again while it was being "
                                 f"checked; run the command again")

    def _verify_running(self, env: Environment) -> None:
        """A running environment whose start is not checked yet (another request is between
        `docker start` and its check, or a check refused and the stop did not take): check
        the mount now, against the identity held for that start, before the caller's
        command."""
        mark = self._read_mark(env.id)
        if mark is None:
            return
        self._check_marked(env, mark)
        self._settle(env, mark["token"])

    def _check_marked(self, env: Environment, mark: Dict[str, Any]) -> None:
        if not mark["identity"]:
            raise EnvironmentRefused(
                f"environment {env.id} was started without a check that can be repeated; stop "
                f"it with `vaf env stop {env.id}`, then run the command again")
        self._check_mount(env, mark["identity"], mark["path"])

    def _start_new(self, env: Environment, *, memory_mb: int, cpus: float,
                   host_gateway: bool = False) -> None:
        held = self._held_mount(env)
        try:
            self._start_new_held(env, held, memory_mb=memory_mb, cpus=cpus,
                                 host_gateway=host_gateway)
        finally:
            if held is not None:
                held.close()

    def _start_new_held(self, env: Environment, held, *, memory_mb: int, cpus: float,
                        host_gateway: bool) -> None:
        token = self._mark_unverified(env, held)
        labels = self._labels(env)
        if env.network in ("none", "registries"):
            ok = containers.ensure_network(env.net, internal=True, labels=labels,
                                           options=ISOLATED_GATEWAY)
            if not ok:
                # Docker before 28 knows no isolated gateway mode: the network still has
                # no route out, but the host answers on its gateway address.
                ok = containers.ensure_network(env.net, internal=True, labels=labels)
                if ok:
                    env.degraded = ("this Docker has no isolated gateway mode (Docker 28 or "
                                    "newer): the host is reachable on the network's gateway")
        else:
            ok = containers.ensure_network(env.net, labels=labels)
        if not ok:
            raise EnvironmentRefused("the environment's network could not be created")
        if env.volume:
            r = containers.docker(["volume", "create", *self._label_args(labels), env.volume],
                                  timeout=30)
            if r.returncode != 0:
                raise EnvironmentRefused(f"the environment's volume could not be created: "
                                         f"{(r.stderr or '').strip()[:200]}")
        built = env.image != environment_image.FALLBACK_IMAGE
        args = [
            "run", "-d", "--name", env.container, "--hostname", "sandbox",
            *self._label_args(labels),
            "--init", "--restart", "no",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            *self._root_lane_args(env),
            "--pids-limit", str(int(setting("pids"))),
            "--memory", f"{int(memory_mb)}m", "--cpus", str(cpus),
            "--network", env.net,
            "--user", _host_user(),
            "-e", f"HOME={'/home/sandbox' if built else '/tmp'}",
        ]
        if env.project_path:
            # :z relabels the project for SELinux (enforcing on this kind of host);
            # assert_safe_workspace already refused HOME and /, which must never be
            # relabelled. The source stays a name (`:z` needs `-v`); `_check_mount` asks
            # afterwards what docker mounted. NAMED BOUNDARY: docker relabels before that
            # check, so a folder swapped in during the moment between `_held_mount` and
            # docker's start is relabelled (see the module docstring for what can run then).
            args += ["-v", f"{env.project_path}:{WORKSPACE}:z"]
        elif env.volume:
            args += ["-v", f"{env.volume}:{WORKSPACE}"]
        if env.network == "registries":
            proxy = f"http://{PROXY_CONTAINER}:{PROXY_PORT}"
            for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                args += ["-e", f"{var}={proxy}"]
            args += ["-e", "NO_PROXY=localhost,127.0.0.1", "-e", "no_proxy=localhost,127.0.0.1"]
        if host_gateway:
            args += ["--add-host", "host.docker.internal:host-gateway"]
        args += ["-w", WORKSPACE if (env.project_path or env.volume) else "/tmp",
                 env.image, "sleep", "infinity"]
        r = containers.docker(args, timeout=120)
        if r.returncode != 0:
            raise EnvironmentRefused(f"the environment could not be started: "
                                     f"{(r.stderr or '').strip()[:300]}")
        self._check_mount(env, held.identity if held is not None else None)
        self._settle(env, token)
        env.state = "running"
        if env.network == "registries":
            self._attach_proxy(env)
        with self._locked():
            self._write_state(env)

    @staticmethod
    def _root_lane_args(env: Environment) -> List[str]:
        """The capabilities the root lane needs, for the kinds that have one."""
        if env.kind not in KINDS:
            return []
        out: List[str] = []
        for cap in ROOT_LANE_CAPS:
            out += ["--cap-add", cap]
        return out

    def _require_root_lane(self, env: Environment) -> None:
        """Refuse a root command where it cannot work: the scratch environment has no root
        lane, and an environment made before the lane existed lacks its capabilities (they
        are fixed when the container is made). Asked of docker, not of a stored flag."""
        if env.kind not in KINDS:
            raise EnvironmentRefused(f"environment {env.id} has no root lane (only temporary "
                                     f"and project environments do)")
        r = containers.docker(["inspect", env.container, "--format", "{{json .HostConfig.CapAdd}}"],
                              timeout=20)
        try:
            have = {str(c).upper().replace("CAP_", "") for c in (json.loads(r.stdout or "null") or [])}
        except Exception:
            have = set()
        if r.returncode != 0 or not set(ROOT_LANE_CAPS) <= have:
            raise EnvironmentRefused(f"environment {env.id} was created without the capabilities a "
                                     f"root command needs; create a new environment for root "
                                     f"commands")

    # A whole project tree is walked twice; a large one (node_modules) takes minutes, not
    # the two a plain docker call is given.
    GIVE_BACK_TIMEOUT = 900

    def _give_back_workspace(self, env: Environment) -> Optional[str]:
        """Hand what a root command left in /workspace back to the environment's user, so a
        mounted project stays its owner's folder. None when done, else what went wrong.

        A mounted project is a folder ON THE HOST: a setuid file a root command left there is
        a way to root on this machine for as long as it stays. The setuid and setgid bits come
        off every file in /workspace first, whoever owns it (root may chown a file to another
        user as well), then root's files go to the environment's user."""
        if not (env.project_path or env.volume):
            return None
        script = (f"find {WORKSPACE} -xdev -type f \\( -perm -4000 -o -perm -2000 \\) "
                  f"-exec chmod ug-s {{}} + ; "
                  f"find {WORKSPACE} -xdev -uid 0 -exec chown -h {_host_user()} {{}} +")
        try:
            # Marked like any run, so busy() sees the walk and the reaper leaves it alone.
            r = containers.docker(["exec", "-u", "0:0", "-e", f"VAF_RUN_ID={secrets.token_hex(6)}",
                                   env.container, "sh", "-c", script],
                                  timeout=self.GIVE_BACK_TIMEOUT)
        except Exception as e:
            return str(e)[:300]
        if r.returncode != 0:
            return ((r.stderr or "").strip() or f"exit {r.returncode}")[:300]
        return None

    @staticmethod
    def _label_args(labels: Dict[str, str]) -> List[str]:
        out: List[str] = []
        for key, value in labels.items():
            out += ["--label", f"{key}={value}"]
        return out

    # -- the registries proxy ------------------------------------------------------
    @staticmethod
    def _proxy_filter(hosts: List[str]) -> str:
        """Anchored, escaped host patterns, one per line, for tinyproxy's filter."""
        lines = []
        for h in hosts:
            h = h.strip().lower()
            if re.fullmatch(r"[a-z0-9.-]+", h) and "." in h:
                lines.append("^" + re.escape(h) + "$")
        return "\n".join(lines)

    def _proxy_hash(self) -> str:
        import hashlib
        return hashlib.sha256(self._proxy_filter(setting("registry_hosts")).encode()).hexdigest()[:12]

    def _ensure_proxy(self) -> None:
        """The one shared proxy, on an open network of its own, recreated when the
        allowed hosts changed. Runs from the environment image as its non-root user."""
        want = self._proxy_hash()
        r = containers.docker(["inspect", PROXY_CONTAINER, "--format",
                               "{{.State.Status}}\t{{index .Config.Labels \"" + LABEL + ".proxy\"}}"],
                              timeout=20)
        if r.returncode == 0:
            status, _, have = (r.stdout or "").strip().partition("\t")
            if have == want and status == "running":
                return
            if have == want and status == "exited":
                if containers.docker(["start", PROXY_CONTAINER], timeout=60).returncode == 0:
                    return
            containers.docker(["rm", "-f", PROXY_CONTAINER], timeout=60)
        image = environment_image.image_tag()
        if not environment_image.image_present(image):
            raise EnvironmentRefused("the registries network needs the environment image, "
                                     "which is not built yet")
        if not containers.ensure_network(PROXY_NETWORK, labels={LABEL: "1", f"{LABEL}.proxy": want}):
            raise EnvironmentRefused("the proxy's network could not be created")
        conf = "\n".join([
            f"Port {PROXY_PORT}", "Listen 0.0.0.0", "Timeout 120", "MaxClients 100",
            "Allow 0.0.0.0/0", "ConnectPort 443", "ConnectPort 80",
            'Filter "/tmp/vaf-proxy/filter"', "FilterDefaultDeny Yes",
            "FilterExtended Yes", "FilterCaseSensitive No", "LogLevel Connect",
        ])
        script = ('mkdir -p /tmp/vaf-proxy && printf "%s\\n" "$VAF_PROXY_CONF" > /tmp/vaf-proxy/conf '
                  '&& printf "%s\\n" "$VAF_PROXY_FILTER" > /tmp/vaf-proxy/filter '
                  '&& exec tinyproxy -d -c /tmp/vaf-proxy/conf')
        args = ["run", "-d", "--name", PROXY_CONTAINER, "--restart", "no", "--init",
                "--label", f"{LABEL}=1", "--label", f"{LABEL}.proxy={want}",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                "--memory", "128m", "--pids-limit", "128",
                "--network", PROXY_NETWORK,
                "-e", "VAF_PROXY_CONF", "-e", "VAF_PROXY_FILTER",
                image, "sh", "-c", script]
        env_values = {**os.environ, "VAF_PROXY_CONF": conf,
                      "VAF_PROXY_FILTER": self._proxy_filter(setting("registry_hosts"))}
        r = containers.docker(args, timeout=120, env=env_values)
        if r.returncode != 0:
            # Another process (the web server, the CLI, a coder child) may have started the
            # same proxy in the same moment: the name is taken, and by the right proxy.
            again = containers.docker(["inspect", PROXY_CONTAINER, "--format",
                                       "{{.State.Status}}\t{{index .Config.Labels \"" + LABEL + ".proxy\"}}"],
                                      timeout=20)
            status, _, have = (again.stdout or "").strip().partition("\t")
            if again.returncode == 0 and have == want and status in ("running", "created"):
                return
            raise EnvironmentRefused(f"the proxy could not be started: {(r.stderr or '').strip()[:200]}")
        # A new proxy container sits on none of the registries networks the old one had
        # joined: every other registries environment would lose its package access.
        self._reconnect_registries()

    def _attach_proxy(self, env: Environment) -> None:
        self._ensure_proxy()
        r = containers.docker(["network", "connect", env.net, PROXY_CONTAINER], timeout=30)
        if r.returncode != 0 and "already exists" not in (r.stderr or ""):
            raise EnvironmentRefused(f"the proxy could not join the environment's network: "
                                     f"{(r.stderr or '').strip()[:200]}")

    def _reconnect_registries(self) -> None:
        """After the proxy was (re)created, every registries environment needs it back
        on its network."""
        for row in self._docker_rows():
            if row["network"] == "registries":
                st = self._read_state(row["id"]) or {}
                if st.get("net"):
                    containers.docker(["network", "connect", st["net"], PROXY_CONTAINER], timeout=30)

    # -- running -------------------------------------------------------------------
    @staticmethod
    def _mounts_web_ui(env: Environment, pid: int = 0) -> str:
        """Why the environment's project folder may not be mounted now, or "": it is or holds
        the folder set as VAF's web interface. `_safe_mount_path` asked when the environment
        was made; the folder can have been set since, and the mount is read-write.

        The record names a path, and a mount keeps the folder it was made with, wherever that
        folder is moved. So while a folder is set, a running environment must also still have
        the folder at its recorded path mounted (`_held_mount`, `_mounted_identity`); one that
        cannot be checked counts as moved. Without a folder set nothing is asked. NAMED
        BOUNDARY: a daemon in a VM shows other numbers, so there only a recorded folder that
        is gone or became a link is seen."""
        if not env.project_path:
            return ""
        from vaf.core.data_stores import web_ui_is_set
        from vaf.core.workspace_guard import web_ui_refusal
        why = web_ui_refusal(env.project_path)
        if why or env.state != "running" or not web_ui_is_set():
            return why
        try:
            with EnvironmentManager._held_mount(env) as held:
                if (not containers.docker_shares_kernel()
                        or EnvironmentManager._mounted_identity(env.container, pid=pid)
                        == held.identity):
                    return ""
        except (EnvironmentRefused, OSError, subprocess.SubprocessError):
            pass
        return ("it still runs with a folder that was moved away from there or replaced, which "
                "is not allowed while a folder is set as VAF's web interface. Put the folder "
                "back and run the command again, or delete the environment and create a new one")

    def _ensure_running(self, env: Environment) -> None:
        # The object can be older than the container's last stop: a coder holds its environment
        # for a whole run, and the reaper or a person stops it from another process. Asked before
        # the command and never after it: what a command answers is its own text, so it says
        # nothing about whether it ran. When docker does not say, the object is believed.
        pid = 0
        if env.state == "running":
            try:
                state, pid = containers.container_state_and_pid(env.container)
            except (OSError, subprocess.SubprocessError):
                state = None
            if state == "exited":
                env.state = state
        web_ui = self._mounts_web_ui(env, pid)
        if web_ui:
            if env.state == "running" and self._quarantine(env.container):
                env.state = "exited"    # a caller that keeps this object starts it again later
            raise EnvironmentRefused(f"environment {env.id} works in {env.project_path}: "
                                     f"{web_ui}")
        # Not asked of the record's project path: a record that is gone (a removal that did
        # not take) must not turn a marked start into an unchecked one.
        if env.state == "running" and self._unverified_file(env.id).exists():
            self._verify_running(env)
        if env.state == "running":
            if env.network == "registries":
                # The proxy can be gone while the environment runs (the reaper stopped it
                # between its listing and this environment's start, a quit left a busy one
                # running): bring it back. Best effort - a command that needs no package
                # must not be refused for it, and one that does says why it failed.
                try:
                    self._attach_proxy(env)
                except EnvironmentRefused:
                    pass
            return
        if env.kind != SCRATCH_KIND:
            free = containers.mem_available_mb()
            if free is not None and free < int(setting("min_free_mb")):
                raise EnvironmentRefused(f"not enough free memory to start it ({free} MB, the "
                                         f"floor is {setting('min_free_mb')} MB)")
        # A restart after an idle stop resolves the stored path again, like a new start.
        with (self._held_mount(env) or contextlib.nullcontext()) as held:
            token = self._mark_unverified(env, held)
            r = containers.docker(["start", env.container], timeout=60)
            if r.returncode != 0:
                raise EnvironmentRefused(f"the environment could not be started: "
                                         f"{(r.stderr or '').strip()[:200]}")
            self._check_mount(env, held.identity if held is not None else None)
        self._settle(env, token)
        env.state = "running"
        if env.network == "registries":
            self._attach_proxy(env)

    def _touch(self, env: Environment) -> None:
        env.last_used = time.time()
        if env.kind in ("temporary", SCRATCH_KIND):
            env.expires = env.last_used + float(setting("temp_ttl_hours")) * 3600
        with self._locked():
            if self._read_state(env.id) is not None:
                self._write_state(env)

    def stop(self, owner_scope: Any, env_id: str, *, admin: bool = False) -> Environment:
        env = self.get(owner_scope, env_id, admin=admin)
        containers.docker(["stop", "-t", "5", env.container], timeout=60)
        env.state = "exited"
        return env

    def delete(self, owner_scope: Any, env_id: str, *, admin: bool = False) -> Environment:
        """Container, volume, network and state, all of them. Idempotent: what is
        already gone is skipped, so racing reapers and a person clicking twice agree. One
        whose container went in an earlier try while docker kept its volume is found by its
        record."""
        try:
            env = self.get(owner_scope, env_id, admin=admin)
        except EnvironmentsUnlisted:
            raise
        except EnvironmentRefused:
            env = self._recorded_leftover(owner_scope, str(env_id or "").strip(), admin)
            if env is None:
                raise
        if not self._remove(env):
            raise EnvironmentRefused(f"environment {env_id} could not be removed: docker still "
                                     f"has its container or its volume; try again")
        return env

    def _recorded_leftover(self, owner_scope: Any, env_id: str, admin: bool) -> Optional[Environment]:
        """The environment of a record without a container, to remove the rest of it. The names
        are the ones VAF gives this id; the record only says whose it is and whether it has a
        project folder in place of a volume."""
        state = self._read_state(env_id)
        if not isinstance(state, dict) or state.get("kind") not in KINDS:
            return None
        owner = str(state.get("owner") or "")
        if not admin and owner not in self._hashes_of(resolve_owner(owner_scope)):
            return None
        container, volume, net = self._names(env_id, owner, str(state.get("project_path") or ""))
        return Environment(id=env_id, kind=state["kind"], network=str(state.get("network") or ""),
                           owner=owner, container=container, volume=volume, net=net,
                           name=str(state.get("name") or ""))

    def delete_everything_of(self, owner_scope: Any) -> List[str]:
        """Every environment of an account that is deleted for good, also one whose container is
        gone while its volume and record remain. Returns the ids docker did not remove; raises
        `EnvironmentsUnlisted` while docker does not answer. A machine without a docker client
        and without a record of this account has none. No blank scope: that is the machine
        owner."""
        if not str(owner_scope or "").strip():
            raise EnvironmentRefused("no account to delete the environments of")
        owner = containers.scope_hash(str(owner_scope).strip())
        recorded, unreadable = {}, set()
        for env_id in self._recorded_ids():
            state = self._read_state(env_id)
            if not isinstance(state, dict):
                unreadable.add(env_id)
            elif state.get("owner") == owner:
                recorded[env_id] = state
        try:
            rows = self._docker_rows(owner, strict=True)
        except FileNotFoundError as e:
            if not recorded and not unreadable:
                return []
            raise EnvironmentsUnlisted("docker is not installed any more, and there are records "
                                       "of environments") from e
        failed = [row["id"] for row in rows if not self._remove(self._from_row(row))]
        for env_id, state in recorded.items():
            if any(row["id"] == env_id for row in rows):
                continue
            # Only the names VAF gives this id, as in `_clear_orphans`.
            if state.get("volume") and not containers.volume_removed(f"vaf-env-vol-{env_id}"):
                failed.append(env_id)
                continue
            if state.get("net"):
                containers.docker(["network", "rm", f"vaf-env-net-{env_id}"], timeout=30)
            with self._locked():
                self._delete_state(env_id)
        # A volume with neither a container nor a record still carries its owner's label.
        r = containers.docker(["volume", "ls", "--filter", f"label={LABEL}.owner={owner}",
                               "--format", "{{.Name}}"], timeout=30)
        if r.returncode != 0:
            raise EnvironmentsUnlisted("docker did not list the volumes of the environments")
        for name in (line.partition("\t")[0] for line in (r.stdout or "").splitlines()):
            env_id = name.removeprefix("vaf-env-vol-")
            if not name.startswith("vaf-env-vol-") or env_id in failed:
                continue
            if not containers.volume_removed(name):
                failed.append(env_id)
            elif env_id in unreadable:          # the label says whose the torn record is
                unreadable.discard(env_id)
                with self._locked():
                    self._delete_state(env_id)
        # Of a torn record with neither a container nor a labelled volume nobody knows whose it is,
        # until the reaper has cleared it (`_clear_orphans`).
        unknown = unreadable - set(failed) - {row["id"] for row in rows}
        if unknown:
            raise EnvironmentsUnlisted(f"{len(unknown)} record(s) of environments cannot be read, "
                                       "so it is not known whose they are")
        return failed

    def _remove(self, env: Environment) -> bool:
        """Container, then volume, network, record and mark. False, with the record and the
        mark kept, when docker still lists the container afterwards: a container whose mount
        a check refused may still run, and without its record a later `get` would rebuild it
        without the project folder that marks it for a check. False as well while docker keeps
        the volume: the record is what a later try finds it by. Without a readable record the
        volume of this id is asked for all the same."""
        try:
            containers.docker(["rm", "-f", env.container], timeout=60)
        except Exception:
            pass
        gone = containers.container_gone(env.container)
        if not gone:
            return False
        if env.network == "registries" and env.net:
            containers.docker(["network", "disconnect", "-f", env.net, PROXY_CONTAINER], timeout=30)
        if (env.volume or self._read_state(env.id) is None) \
                and not containers.volume_removed(f"vaf-env-vol-{env.id}"):
            return False
        if env.net:
            containers.docker(["network", "rm", env.net], timeout=30)
        with self._locked():
            self._delete_state(env.id)
        return True

    # -- the scratch environment ---------------------------------------------------
    def scratch_for(self, owner_scope: Any) -> Environment:
        """This person's scratch environment, created or started on demand. Fixed
        name, so concurrent callers in different processes converge on one container
        (the loser of a creation race adopts the winner's). Runs on the built image when
        it exists, else on the fallback image."""
        owner_scope = resolve_owner(owner_scope)
        owner_hash = containers.scope_hash(owner_scope)
        env_id = f"s-{owner_hash}"
        wanted = environment_image.usable_image()
        if wanted == environment_image.FALLBACK_IMAGE:
            # Running on the fallback means the image is missing: have it built, so the next
            # scratch environment gets Node, the browser and the rest.
            environment_image.start_background_build()
        for row in self._docker_rows(owner_hash):
            if row["id"] == env_id:
                env = self._from_row(row)
                if not self._runs_image(env, wanted) and not self.busy(env):
                    # Made on the fallback, or on an image a refresh replaced. Every use
                    # extends it, so it would never expire into the right one: recreated
                    # now, unless something runs in it.
                    self._remove(env)
                    break
                if self._read_state(env_id) is None:
                    # Adopted from a process whose record is gone: write one, or the
                    # reaper would never see this scratch environment expire.
                    env.net = env.net or f"vaf-env-net-{env_id}"
                    env.name, env.memory_mb = "scratch", SCRATCH_MEMORY_MB
                    env.created = env.created or time.time()
                    with self._locked():
                        self._write_state(env)
                self._ensure_running(env)
                self._touch(env)
                return env
        now = time.time()
        env = Environment(
            id=env_id, kind=SCRATCH_KIND, network="open", owner=owner_hash,
            container=f"vaf-env-{owner_hash}-scratch", volume="",
            net=f"vaf-env-net-{env_id}", name="scratch",
            image=environment_image.usable_image(), created=now, last_used=now,
            memory_mb=SCRATCH_MEMORY_MB,
            expires=now + float(setting("temp_ttl_hours")) * 3600,
        )
        with self._locked():
            self._write_state(env)
        try:
            self._start_new(env, memory_mb=SCRATCH_MEMORY_MB, cpus=SCRATCH_CPUS,
                            host_gateway=True)
        except EnvironmentRefused:
            if containers.container_state(env.container) is None:
                self._remove(env)
                raise
            # Another process created it in the meantime: use theirs.
            self._ensure_running(env)
        return env

    @staticmethod
    def _runs_image(env: Environment, image: str) -> bool:
        """Whether the container runs `image`, compared by image ID (a refresh keeps the tag
        and changes the ID). Cannot tell counts as yes: a lookup that failed must not throw
        away a working environment."""
        try:
            have = containers.docker(["inspect", env.container, "--format", "{{.Image}}"], timeout=20)
            want = containers.docker(["image", "inspect", image, "--format", "{{.Id}}"], timeout=20)
        except Exception:
            return True
        if have.returncode != 0 or want.returncode != 0:
            return True
        return (have.stdout or "").strip() == (want.stdout or "").strip()

    # -- working in it ---------------------------------------------------------------
    def _workdir(self, env: Environment, cwd: Optional[str]) -> str:
        if cwd:
            return _container_path(cwd)
        return WORKSPACE if (env.project_path or env.volume) else "/tmp"

    def exec_in(self, env: Environment, argv: List[str], *, timeout: float = 120,
                cwd: Optional[str] = None, env_values: Optional[Dict[str, str]] = None,
                check_stop: Optional[Callable[[], bool]] = None,
                input_text: Optional[str] = None, run_id: Optional[str] = None,
                as_root: bool = False) -> ExecResult:
        """Run argv in an environment the caller already holds (ownership checked by
        whoever fetched it). Bounded twice: `timeout -s KILL` inside the container, and
        a backstop here that also kills the run's own processes by their marker - the
        docker client dying does not stop them. `as_root` is the coder's root lane (see
        the module docstring): refused where the environment has none, and what the
        command leaves in /workspace is given back to the environment's user."""
        self._ensure_running(env)
        if as_root:
            self._require_root_lane(env)
        # Before as well as after: a temporary environment whose expiry is near must not
        # be judged by the reaper in the moment before the run's process shows up.
        self._touch(env)
        run_id = run_id or secrets.token_hex(6)
        rc, out, err, timed_out, cancelled = containers.exec_bounded(
            env.container, argv, timeout=timeout, workdir=self._workdir(env, cwd),
            env_values=env_values, run_id=run_id, check_stop=check_stop,
            input_text=input_text, user="0:0" if as_root else None)
        if as_root:
            failed = self._give_back_workspace(env)
            if failed:
                err = (f"{err.rstrip()}\n" if err.strip() else "") + (
                    f"[warning] what this root command left in {WORKSPACE} could not be handed "
                    f"back to the project's owner ({failed}); files there may still be root's.")
        self._touch(env)
        return ExecResult(rc, out, err, timed_out=timed_out, cancelled=cancelled,
                          extra={"run_id": run_id})

    def exec(self, owner_scope: Any, env_id: str, command: str, *, timeout: float = 120,
             cwd: Optional[str] = None, env_values: Optional[Dict[str, str]] = None,
             check_stop: Optional[Callable[[], bool]] = None) -> ExecResult:
        """A shell command in one of the caller's environments. Never someone else's,
        admin or not."""
        env = self.get(owner_scope, env_id)
        return self.exec_in(env, ["sh", "-c", command], timeout=timeout, cwd=cwd,
                            env_values=env_values, check_stop=check_stop)

    def read_file(self, owner_scope: Any, env_id: str, path: str,
                  max_bytes: int = READ_LIMIT_BYTES) -> str:
        env = self.get(owner_scope, env_id)
        p = _container_path(path)
        r = self.exec_in(env, ["head", "-c", str(int(max_bytes) + 1), "--", p], timeout=30)
        if r.returncode != 0:
            raise EnvironmentRefused(f"cannot read {p}: {(r.stderr or '').strip()[:200]}")
        text = r.stdout
        if len(text.encode("utf-8", errors="replace")) > max_bytes:
            text = text[:max_bytes] + f"\n[... truncated at {max_bytes} bytes]"
        return text

    def write_file(self, owner_scope: Any, env_id: str, path: str, content: str) -> str:
        env = self.get(owner_scope, env_id)
        p = _container_path(path)
        r = self.exec_in(env, ["sh", "-c", 'mkdir -p "$(dirname "$1")" && cat > "$1"', "sh", p],
                         timeout=60, input_text=str(content))
        if r.returncode != 0:
            raise EnvironmentRefused(f"cannot write {p}: {(r.stderr or '').strip()[:200]}")
        return p

    def list_files(self, owner_scope: Any, env_id: str, path: str = ".", depth: int = 2) -> str:
        env = self.get(owner_scope, env_id)
        p = _container_path(path)
        depth = max(1, min(int(depth), 6))
        r = self.exec_in(env, ["find", p, "-maxdepth", str(depth), "-not", "-path", "*/.git/*",
                               "-printf", "%y %10s %P\\n"], timeout=30)
        if r.returncode != 0:
            raise EnvironmentRefused(f"cannot list {p}: {(r.stderr or '').strip()[:200]}")
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        return "\n".join(lines[:500]) + ("\n[... more entries]" if len(lines) > 500 else "")

    def copy_in(self, owner_scope: Any, env_id: str, host_path: str, dest: str = ".", *,
                walk=None) -> str:
        """A host file or folder into the environment, owned by the environment's user.
        The caller vouches for the host path; this refuses a path that is not a file or a
        folder. ``walk`` decides about every file below it: pass ``vaf.walk_allowed(host_path)``
        for a path somebody else chose, as VAF's own tool does, and nothing arrives that a file
        tool would not read for the caller. Without one, everything arrives but VAF's own data.
        Links are left out either way."""
        env = self.get(owner_scope, env_id)
        self._ensure_running(env)
        src = Path(host_path)
        if not (src.is_file() or src.is_dir()):
            raise EnvironmentRefused(f"{host_path} is not a file or a folder")
        buf = io.BytesIO()
        total = 0
        from vaf.core.path_jail import JudgedWalk, PathEscape
        if walk is None:
            from vaf.core.data_stores import in_state_roots, is_vaf_state
            walk = JudgedWalk(
                src, lambda p: "VAF's own data" if is_vaf_state(p, mode="read") else "",
                clear=lambda folder: not in_state_roots(folder, holds=True),
                plain=lambda _name: True)
        folder = src.is_dir()
        try:
            entries = walk.tree()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                if folder:
                    top = tarfile.TarInfo(src.name)
                    top.type, top.mode = tarfile.DIRTYPE, src.stat().st_mode & 0o7777
                    top.mtime = int(src.stat().st_mtime)
                    tar.addfile(top)
                for rel, entry in entries:
                    if entry.is_file:
                        total += entry.stat().st_size
                        if total > TRANSFER_LIMIT_BYTES:
                            raise EnvironmentRefused(f"{host_path} is larger than "
                                                     f"{TRANSFER_LIMIT_BYTES // (1024 * 1024)} MB")
                    elif not entry.is_dir:
                        continue
                    entry.add_to_tar(tar, f"{src.name}/{rel}" if folder else rel)
        except PathEscape as e:
            raise EnvironmentRefused(str(e)) from None
        target = _container_path(dest)
        r = containers.docker(["exec", "-i", env.container, "sh", "-c",
                               'mkdir -p "$1" && tar -xf - -C "$1" --no-same-owner', "sh", target],
                              timeout=300, input=buf.getvalue(), binary=True)
        if r.returncode != 0:
            raise EnvironmentRefused(f"copy into the environment failed: "
                                     f"{(r.stderr or b'').decode(errors='replace').strip()[:200]}")
        self._touch(env)
        return posixpath.join(target, src.name)

    def copy_out(self, owner_scope: Any, env_id: str, path: str, host_dir: str) -> List[str]:
        """A file or folder out of the environment into a host folder. Only regular
        files and folders arrive: a link, a device or a name that climbs out of the
        target is dropped, so code in the environment cannot plant a pointer to a host
        file (docker cp would have copied a link as a link).

        Nothing lands in VAF's own state (`data_stores.is_vaf_state`, the folder set as VAF's
        web interface included) or in the home
        directory's configuration (`workspace_guard.is_host_config`: a member ``.bashrc``
        copied into the home folder): the folders of the
        stream are chosen inside the environment, so a host folder that only CONTAINS that
        state (the parent of the data directory) would let a member named
        ``vaf/custom_tools/...`` plant code VAF runs. Every member is checked before the
        first one is written, and one that would land there refuses the whole copy.

        The host folder is resolved once, before docker is asked, and judged by the file jail
        the running tool is held to. From then on it is that folder: its levels are opened one
        below the other (`folder_below`) and every file is held to the folder it was meant for
        (`open_for_write(expect_folder=)`), so a folder replaced while the copy runs ends it."""
        from vaf.core.path_jail import (PathEscape, WriteRefused, _protected, _protected_below,
                                        folder_below, open_for_write)
        from vaf.tools.filesystem import _librarian_jail_ok
        env = self.get(owner_scope, env_id)
        dest_root = Path(host_dir).resolve()
        what = _protected(dest_root)
        if what or not _librarian_jail_ok(str(dest_root)):
            raise EnvironmentRefused(f"cannot copy into {dest_root}: it is "
                                     f"{what or 'outside your own data'}; pick another folder")
        self._ensure_running(env)
        p = _container_path(path)
        parent, base = posixpath.split(p)
        # Measured inside first: the tar stream is held in memory whole, so a source over
        # the limit is refused before it is read, not after. The check after the read
        # stays for what grows in between. A failed measurement leaves the error to tar.
        size = containers.docker(["exec", env.container, "du", "-sb", "--", p], timeout=60)
        try:
            measured = int((size.stdout or "").split()[0]) if size.returncode == 0 else 0
        except (IndexError, ValueError):
            measured = 0
        if measured > TRANSFER_LIMIT_BYTES:
            raise EnvironmentRefused(f"{p} is larger than {TRANSFER_LIMIT_BYTES // (1024 * 1024)} MB")
        r = containers.docker(["exec", env.container, "tar", "-cf", "-", "-C", parent or "/", base],
                              timeout=300, binary=True)
        if r.returncode != 0:
            raise EnvironmentRefused(f"cannot copy {p}: "
                                     f"{(r.stderr or b'').decode(errors='replace').strip()[:200]}")
        if len(r.stdout) > TRANSFER_LIMIT_BYTES:
            raise EnvironmentRefused(f"{p} is larger than {TRANSFER_LIMIT_BYTES // (1024 * 1024)} MB")
        written: List[str] = []

        def _folder(path: Path) -> str:
            """``path`` (the host folder or one in it) as a real folder, made level by level."""
            base, missing = dest_root, []
            while not base.is_dir() and base.parent != base:
                missing.insert(0, base.name)
                base = base.parent
            return folder_below(base, (*missing, *path.relative_to(dest_root).parts), create=True)

        # A target outside dest_root is dropped, so only a dest_root that holds state or the
        # home directory's configuration (the home itself: a member named .bashrc) can
        # receive a member inside it; the per-member check is skipped otherwise.
        check = bool(_protected_below(dest_root))

        def _target(member: tarfile.TarInfo) -> Optional[Path]:
            target = (dest_root / member.name).resolve()
            if target != dest_root and dest_root not in target.parents:
                return None
            folders = target if member.isdir() else target.parent
            if any("\\" in part for part in folders.relative_to(dest_root).parts):
                return None                     # no folder name on every host
            what = _protected(target) if check else ""
            if what:
                raise EnvironmentRefused(f"cannot copy {member.name} into {dest_root}: it "
                                         f"would write into {what}; pick another folder")
            return target

        with tarfile.open(fileobj=io.BytesIO(r.stdout), mode="r") as tar:
            members = [m for m in tar.getmembers() if m.isfile() or m.isdir()]
            for member in members:
                _target(member)  # the whole stream is judged before anything is written
            try:
                _folder(dest_root)
                for member in members:
                    # Resolved again right before the write, as before the pass existed: a
                    # mounted project can change while the earlier members are written.
                    target = _target(member)
                    if target is None:
                        continue
                    if member.isdir():
                        _folder(target)
                        continue
                    src = tar.extractfile(member)
                    if src is None:
                        continue
                    folder = _folder(target.parent)
                    with open_for_write(target, "wb", expect_folder=folder) as f:
                        f.write(src.read())
                    written.append(str(target))
            except (PathEscape, WriteRefused) as e:
                logger.warning("Copy out of environment %s ended: %s", env.id, e)
                raise EnvironmentRefused(
                    f"the copy into {dest_root} was ended after {len(written)} files: a folder or "
                    f"a file there is a link or was replaced while it ran. Check the folder and "
                    f"copy again") from None
        self._touch(env)
        return written

    # -- looking at what it serves ---------------------------------------------------------
    def render(self, owner_scope: Any, env_id: str, target: str, *, width: int = 1280,
               height: int = 800, wait_ms: int = 1500) -> Dict[str, Any]:
        """One look at a page, from INSIDE the environment: `target` is a URL (localhost
        is the environment itself, so a dev server bound to 127.0.0.1 works) or a path
        under /workspace. chromium-headless-shell in the environment's own container
        takes the screenshot, logs the console and dumps the DOM; no browser container
        joins the environment's network, nothing is published, no CDP port exists.

        Returns the dict render_check formats: ok, url, title, page_errors, console,
        failed_requests and remote_requests (None: not measured this way, the headless
        shell's screenshot and DOM dump have no request stream), text, screenshot_b64,
        screenshot_ext ("png")."""
        import base64
        env = self.get(owner_scope, env_id)
        url = self._render_url(target)
        width = min(max(320, int(width)), 3840)
        height = min(max(240, int(height)), 2160)
        budget = min(max(0, int(wait_ms)), 10000)
        run = secrets.token_hex(6)
        out_dir = f"/tmp/vaf-preview/{run}"
        common = ["chromium-headless-shell", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                  f"--virtual-time-budget={budget}", "--no-first-run"]
        try:
            mk = self.exec_in(env, ["mkdir", "-p", out_dir], timeout=20)
            if mk.returncode != 0:
                raise EnvironmentRefused(f"the preview could not be prepared: {mk.stderr.strip()[:200]}")
            shot = self.exec_in(env, [*common, f"--user-data-dir={out_dir}/p1", "--enable-logging=stderr",
                                      "--v=0", f"--window-size={width},{height}",
                                      f"--screenshot={out_dir}/shot.png", url], timeout=60)
            # 127 is `timeout` failing to start the binary. Not a text match: the page's
            # own console output ("404 (Not Found)") lands in the same stderr.
            if shot.returncode == 127:
                raise EnvironmentRefused("this environment has no browser for previews (it runs on "
                                         "the fallback image); create a new one once the "
                                         "environment image is built")
            dom = self.exec_in(env, [*common, f"--user-data-dir={out_dir}/p2", "--dump-dom", url],
                               timeout=60)
            png = containers.docker(["exec", env.container, "cat", f"{out_dir}/shot.png"],
                                    timeout=30, binary=True)
        finally:
            try:
                self.exec_in(env, ["rm", "-rf", out_dir], timeout=20)
            except Exception:
                pass
        console, errors = [], []
        for line in (shot.stderr or "").splitlines():
            if ":CONSOLE" not in line:
                continue
            msg = line.split("] ", 1)[-1].strip()
            (errors if '"Uncaught ' in msg else console).append(msg[:300])
        html = dom.stdout or ""
        title, text = _page_title_and_text(html)
        ok = png.returncode == 0 and bool(png.stdout)
        result: Dict[str, Any] = {
            "ok": ok, "url": url, "title": title, "page_errors": errors[:20],
            "console": console[:30], "failed_requests": None, "remote_requests": None,
            "text": text[:6000],
            "screenshot_b64": base64.b64encode(png.stdout).decode("ascii") if ok else "",
            "screenshot_ext": "png",
        }
        if not ok:
            result["error"] = ((shot.stderr or "").strip().splitlines() or ["no screenshot"])[-1][:300]
        return result

    @staticmethod
    def _render_url(target: str) -> str:
        t = str(target or "").strip()
        if not t:
            raise EnvironmentRefused("nothing to render")
        low = t.lower()
        if low.startswith(("http://", "https://")):
            return t
        if low.startswith("file://"):
            t = t[len("file://"):]
        return "file://" + _container_path(t)

    # -- background processes ----------------------------------------------------------
    @staticmethod
    def process_handle(env_id: str, proc_id: str) -> str:
        """The id a person and the agent use for a background process: e-<env>-<proc>."""
        return f"e-{env_id}-{proc_id}"

    @staticmethod
    def parse_process_handle(handle: str):
        """(env_id, proc_id) for an e-<env>-<proc> handle, or None."""
        m = re.fullmatch(r"e-([a-z0-9-]{1,40})-(p[0-9a-f]{8})", str(handle or "").strip())
        return (m.group(1), m.group(2)) if m else None

    def start_process(self, owner_scope: Any, env_id: str, command: str, *,
                      session_id: str = "", username: Optional[str] = None,
                      user_role: Optional[str] = None, cwd: Optional[str] = None,
                      cleanup_dir: Optional[str] = None, label: str = "") -> str:
        """Start a command that keeps running (a dev server, a long job) and return its
        handle. Its output goes to a log inside the environment; it ends when it exits, is
        stopped, the environment stops, or after `sandbox_env_process_max_hours`.

        `label` is what lists and the wake show instead of the command (at most
        PROCESS_LABEL_MAX characters). `cleanup_dir` is a run folder of VAF's own
        (`/tmp/vaf_<lane>_<hex>`, anything else raises ValueError) removed when the
        process is reported or stopped. Raises EnvironmentRefused when the environment
        already runs `processes.MAX_PER_CHAT` of them, naming the running ones. With a
        chat to report to, this process watches it (see the module docstring)."""
        from vaf.core.processes import MAX_PER_CHAT

        cleanup = str(cleanup_dir or "")
        if cleanup and not _CLEANUP_RE.fullmatch(cleanup):
            raise ValueError(f"cleanup_dir must be a run folder under /tmp (/tmp/vaf_<lane>_<hex>), "
                             f"not {cleanup!r}")
        label = str(label or "").strip()[:PROCESS_LABEL_MAX]
        owner_scope = resolve_owner(owner_scope)
        env = self.get(owner_scope, env_id)
        self._ensure_running(env)
        watch = self._watches_here(session_id)
        proc = "p" + secrets.token_hex(4)
        record: Dict[str, Any] = {
            "command": str(command)[:400], "label": label,
            "session_id": str(session_id or ""), "user_scope_id": owner_scope,
            "username": username, "role": user_role, "started": time.time(),
            "stopped": False, "notified": False, "cleanup": cleanup, "starting": True}
        # The turn that reports its end goes on in the folder this one works in.
        from vaf.core.work_folder import declared_work_folder
        if declared_work_folder():
            record["work_folder"] = declared_work_folder()
        if watch:
            record["watcher_pid"] = os.getpid()
        # Counted and reserved in one step under the state lock: a placeholder record
        # ("starting") counts as running until docker has answered, so starts at the same
        # moment cannot all pass the count. Rolled back when the start fails. Which
        # processes run is read BEFORE the lock (a docker exec, up to 20 s, that must not
        # hold up every other start and the watchers); a start docker answered after that
        # read (`running_since`) counts as running whatever the read saw, so the count
        # cannot miss a start that finished in between.
        status_at = time.time()
        alive = self._proc_status(env)[0] if self._read_procs(env.id) else set()
        with self._locked():
            known = self._read_procs(env.id, to_write=True)
            running = [p for p, r in known.items()
                       if p in alive or self._starting(r)
                       or float(r.get("running_since") or 0) >= status_at]
            if len(running) >= MAX_PER_CHAT:
                raise EnvironmentRefused(
                    f"this sandbox already runs {len(running)} background commands (the limit "
                    f"is {MAX_PER_CHAT}); stop one first with host_process(action=\"stop\", "
                    f"id=...):\n" + "\n".join(
                        f"{self.process_handle(env.id, p)}: "
                        f"{str(known[p].get('label') or known[p].get('command') or '')[:120]}"
                        for p in running))
            # Grace counts from the reservation, not from before the status read and the
            # wait for this lock.
            record["started"] = time.time()
            known[proc] = record
            self._write_procs(env.id, known)
        script = (f'mkdir -p {PROC_DIR} && cd "$VAF_CWD" && '
                  f'( sh -c "$VAF_CMD" > {PROC_DIR}/{proc}.log 2>&1; '
                  f'echo $? > {PROC_DIR}/{proc}.exit )')
        values = {**os.environ, "VAF_CMD": str(command), "VAF_CWD": self._workdir(env, cwd)}
        try:
            r = containers.docker(["exec", "-d", "-e", f"VAF_PROC_ID={proc}", "-e", "VAF_CMD",
                                   "-e", "VAF_CWD", env.container, "sh", "-c", script],
                                  timeout=30, env=values)
            started = r.returncode == 0
        except Exception:
            started, r = False, None

        def end_it() -> bool:
            try:
                return containers.docker(
                    ["exec", env.container, "sh", "-c",
                     containers.kill_marked_cmd("VAF_PROC_ID", proc)], timeout=20).returncode == 0
            except Exception:
                return False

        def unrecorded(e: OSError) -> EnvironmentRefused:
            # The record can say "stopped" by now, and a process with such a record is watched
            # by nobody and has no time limit: it must not run on.
            logger.warning("sandbox %s: records of its processes not readable: %r", env.id, e)
            return EnvironmentRefused(
                "the records of this sandbox's processes cannot be read now, so " + (
                    "the process was ended; try again" if end_it() else
                    "it is not known whether the process still runs; stop the sandbox to end it"))

        try:
            procs = self._record_start(env, proc, started)
        except OSError as e:
            raise unrecorded(e) from e
        if not started:
            reason = (r.stderr or "").strip()[:200] if r is not None else "docker did not answer"
            raise EnvironmentRefused(f"the process could not be started: {reason}")
        record_gone = proc not in procs
        stopped_meanwhile = not record_gone and bool(procs[proc].get("stopped"))
        if stopped_meanwhile or record_gone:
            if end_it():
                self._finish(env, procs[proc] if proc in procs else record)
                raise EnvironmentRefused(
                    "it was stopped while it was starting, so it does not run" if stopped_meanwhile
                    else "its start took too long and was given up, so it does not run")
            # Not ended: tracked again as a running process (not stopped, not reported), so
            # the cap, the limit and the report still reach it, and the start answers as a
            # start that worked.
            try:
                with self._locked():
                    fresh = self._read_procs(env.id, to_write=True)
                    rec = fresh.get(proc) or {k: v for k, v in record.items() if k != "starting"}
                    rec.update(stopped=False, notified=False, running_since=time.time())
                    fresh[proc] = rec
                    self._write_procs(env.id, fresh)
            except OSError as e:
                raise unrecorded(e) from e
        self._touch(env)
        if watch:
            self._register_watch(env, proc)
        return self.process_handle(env.id, proc)

    def _record_start(self, env: Environment, proc: str, started: bool) -> Dict[str, Dict[str, Any]]:
        """Docker answered: the placeholder becomes a running process, or goes. The records as
        they are then."""
        with self._locked():
            procs = self._read_procs(env.id, to_write=True)
            if started and proc in procs:
                procs[proc].pop("starting", None)
                procs[proc]["running_since"] = time.time()
                # Stopped while docker was starting it (its handle is listed from the
                # placeholder on): the stop may have found nothing to kill yet, so the caller
                # kills it. stop_process marks `stopped` before its kill and reports the
                # record only while it is still marked, so in every ordering the process is
                # either killed by one of the two or, when both kills fail, stays tracked.
                #
                # Not in the records any more: the placeholder was removed while docker was
                # still answering (a looker took it for a start that never ran). Running
                # without a record it would be unlisted, unstoppable, outside the cap and the
                # limit, so the caller ends that one too.
            elif not started:
                procs.pop(proc, None)
            self._write_procs(env.id, procs)
        return procs

    @staticmethod
    def _starting(rec: Dict[str, Any], now: Optional[float] = None) -> bool:
        """A start still waiting for docker's answer (its placeholder record)."""
        now = time.time() if now is None else now
        try:
            return bool(rec.get("starting")) and now - float(rec.get("started") or 0) < PROCESS_START_GRACE_S
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _watches_here(session_id: Any) -> bool:
        """Whether this process watches a process it starts. Only with a chat to report to
        (nothing to deliver otherwise), never with housekeeping off, and never in a
        sub-agent child: it ends with its run and drains no wake queue, so a wake it
        claimed would be lost while the reaper left the record to it."""
        if not str(session_id or "").strip() or housekeeping_off():
            return False
        from vaf.core.processes import in_subagent_process
        return not in_subagent_process()

    def _proc_status(self, env: Environment):
        """(running proc ids, {proc id: exit text}) read from inside the container."""
        if env.state != "running":
            return set(), {}
        script = (f'for d in /proc/[0-9]*; do tr "\\0" "\\n" < "$d/environ" 2>/dev/null '
                  f'| sed -n "s/^VAF_PROC_ID=//p"; done | sort -u | sed "s/^/alive /"; '
                  f'for f in {PROC_DIR}/*.exit; do [ -f "$f" ] && '
                  f'printf "exit %s %s\\n" "$(basename "$f" .exit)" "$(cat "$f")"; done; true')
        try:
            r = containers.docker(["exec", env.container, "sh", "-c", script], timeout=20)
        except Exception:
            return set(), {}
        alive, exits = set(), {}
        for line in (r.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "alive":
                alive.add(parts[1])
            elif len(parts) >= 3 and parts[0] == "exit":
                exits[parts[1]] = parts[2]
        return alive, exits

    def processes(self, owner_scope: Any, *, session_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """This person's background processes in all their environments, optionally only
        those one chat started. Each: handle, env, command, label, state, started."""
        out: List[Dict[str, Any]] = []
        for env in self.list(owner_scope):
            procs = self._read_procs(env.id)
            if not procs:
                continue
            alive, exits = self._proc_status(env)
            for proc, rec in procs.items():
                if session_id is not None and rec.get("session_id") != str(session_id):
                    continue
                if proc in alive:
                    state = "running"
                elif self._starting(rec):
                    state = "starting"
                elif rec.get("starting") and proc not in exits:
                    state = "did not start"
                elif rec.get("stopped"):
                    state = "stopped"
                elif proc in exits:
                    state = f"exited with code {exits[proc]}"
                else:
                    state = "ended (the environment stopped)"
                out.append({"handle": self.process_handle(env.id, proc), "env": env.id,
                            "command": rec.get("command", ""), "label": rec.get("label", ""),
                            "state": state, "started": rec.get("started", 0.0)})
        return out

    def process_log(self, owner_scope: Any, handle: str, max_chars: int = 4000) -> str:
        env_id, proc = self._own_process(owner_scope, handle)
        env = self.get(owner_scope, env_id)
        if env.state != "running":
            return "(the environment is stopped; its processes ended with it)"
        r = containers.docker(["exec", env.container, "tail", "-c", str(int(max_chars)),
                               f"{PROC_DIR}/{proc}.log"], timeout=20)
        return r.stdout if r.returncode == 0 else "(no output yet)"

    def stop_process(self, owner_scope: Any, handle: str) -> str:
        env_id, proc = self._own_process(owner_scope, handle)
        env = self.get(owner_scope, env_id)
        # `stopped` first, under the lock, THEN the kill: a start still waiting for docker
        # either sees `stopped` when docker answers and kills the process itself, or has
        # answered already, and then this kill finds the process. Marked after the kill, one
        # ordering left a process nobody tracked. A look skips a record being stopped, so
        # the kill is not reported as an exit.
        with self._locked():
            procs = self._read_procs(env.id, to_write=True)
            if proc in procs:
                procs[proc]["stopped"] = True
                self._write_procs(env.id, procs)
        if env.state == "running":
            try:
                containers.docker(["exec", env.container, "sh", "-c",
                                   containers.kill_marked_cmd("VAF_PROC_ID", proc)], timeout=20)
            except BaseException:
                # The kill did not happen (docker timed out): left marked, every look would
                # skip a process that runs on. Tracked again before the error goes up.
                with self._locked():
                    procs = self._read_procs(env.id, to_write=True)
                    if proc in procs and not procs[proc].get("notified"):
                        procs[proc]["stopped"] = False
                        self._write_procs(env.id, procs)
                raise
        rec = None
        with self._locked():
            procs = self._read_procs(env.id, to_write=True)
            # Only while still marked: a start whose own kill failed has taken the record
            # back as running (`stopped` cleared), and it must stay tracked.
            if proc in procs and procs[proc].get("stopped"):
                procs[proc]["notified"] = True
                self._write_procs(env.id, procs)
                rec = procs[proc]
        if rec is not None:
            self._finish(env, rec)
        return f"stopped {handle}"

    def _own_process(self, owner_scope: Any, handle: str):
        parsed = self.parse_process_handle(handle)
        if parsed is None or parsed[1] not in self._read_procs(parsed[0]):
            raise EnvironmentRefused(f"no process {handle!r}")
        self.get(owner_scope, parsed[0])            # someone else's reads as missing
        return parsed

    @staticmethod
    def _watched_elsewhere(rec: Dict[str, Any]) -> bool:
        """Whether another LIVE process watches this record: its wake belongs in that
        process's queue. A record without a watcher (legacy, no chat, a sub-agent child) or
        with a dead one is anybody's."""
        try:
            pid = int(rec.get("watcher_pid") or 0)
        except (TypeError, ValueError):
            return False
        if pid <= 0 or pid == os.getpid():
            return False
        try:
            from vaf.core.platform import Platform
            return bool(Platform.is_process_running(pid))
        except Exception:
            return False

    @staticmethod
    def _limit_note() -> str:
        return (f"it was ended after {setting('process_max_hours')} h, the longest a background "
                f"command may run")

    def _watch_processes(self, env: Environment, now: float) -> None:
        """One look at one environment's processes, from the watcher or the reaper: one that
        ended on its own wakes the chat that started it; one past
        `sandbox_env_process_max_hours` is stopped, and its chat is told.

        The limit is applied by every looker, also to a process another live process watches:
        whether that watcher still looks (a pid reused after a crash, a watcher thread that
        died) cannot be told from here, and the bound must hold anyway. The record is marked
        `ended_at_limit`; its report is left to its watcher for that look, and from the next
        look on whoever sees it reports it, so a watcher that stopped looking does not swallow
        it.

        Exactly one looker reports an ended process: the candidates are claimed under the
        state lock (re-read, still not `notified`, then marked and written) BEFORE anyone is
        woken, so a second watcher that saw the same exit finds the record taken."""
        procs = self._read_procs(env.id)
        pending = {p: r for p, r in procs.items()
                   if not r.get("notified") and not r.get("stopped")
                   and not self._starting(r, now)}
        if not pending:
            return
        alive, exits = self._proc_status(env)
        limit = float(setting("process_max_hours")) * 3600
        ended: Dict[str, str] = {}
        at_limit: List[str] = []
        overdue: List[str] = []
        never_started: List[str] = []
        for proc, rec in pending.items():
            if proc in alive:
                if now - float(rec.get("started") or now) > limit:
                    overdue.append(proc)
            elif rec.get("ended_at_limit"):
                # Ended at the limit on an earlier look: reported by whoever sees it now,
                # because the watcher it was left to may be the one that stopped looking.
                ended[proc] = self._limit_note()
            elif rec.get("starting") and proc not in exits:
                # A placeholder past its grace that never ran: its start died between the
                # reservation and docker's answer. Removed, not reported: nothing ran.
                never_started.append(proc)
            elif self._watched_elsewhere(rec):
                continue
            elif proc in exits:
                note = f"exit {exits[proc]}"
                if exits[proc] == "137":
                    note += " (killed: out of memory or ended from outside)"
                ended[proc] = note
            elif env.state != "running":
                ended[proc] = "the environment stopped"
        if overdue:
            # Ended only once docker confirms it: a kill that failed, or a process that
            # survived it, stays as it is and gets another attempt on the next look.
            killed = set()
            for proc in overdue:
                try:
                    r = containers.docker(["exec", env.container, "sh", "-c",
                                           containers.kill_marked_cmd("VAF_PROC_ID", proc)],
                                          timeout=20)
                    if r.returncode == 0:
                        killed.add(proc)
                except Exception:
                    continue
            still = self._proc_status(env)[0] if killed else set()
            for proc in overdue:
                if proc in killed and proc not in still:
                    at_limit.append(proc)
                    if not self._watched_elsewhere(pending[proc]):
                        ended[proc] = self._limit_note()
        if not ended and not at_limit and not never_started:
            return
        pruned: List[Dict[str, Any]] = []
        with self._locked():
            fresh = self._read_procs(env.id, to_write=True)
            for p in never_started:
                if p in fresh and fresh[p].get("starting") and not self._starting(fresh[p], now):
                    pruned.append(fresh.pop(p))
            for p in at_limit:
                if p in fresh:
                    fresh[p]["ended_at_limit"] = True
            claimed = {p: n for p, n in ended.items()
                       if p in fresh and not fresh[p].get("notified")}
            for p in claimed:
                fresh[p]["notified"] = True
            self._write_procs(env.id, fresh)
        for proc, note in claimed.items():
            self._wake(env, proc, fresh[proc], note, now)
            self._finish(env, fresh[proc])
        for rec in pruned:
            self._finish(env, rec)

    def _wake(self, env: Environment, proc: str, rec: Dict[str, Any], note: str,
              now: Optional[float] = None) -> None:
        if not rec.get("session_id"):
            return
        handle = self.process_handle(env.id, proc)
        tail = ""
        if env.state == "running":
            try:
                r = containers.docker(["exec", env.container, "tail", "-c", "1500",
                                       f"{PROC_DIR}/{proc}.log"], timeout=20)
                tail = (r.stdout or "").strip()
            except Exception:
                tail = ""
        now = time.time() if now is None else now
        try:
            took = max(0, int(now - float(rec.get("started") or now)))
        except (TypeError, ValueError):
            took = 0
        what = str(rec.get("label") or rec.get("command") or "")[:PROCESS_LABEL_MAX]
        text = (f"Background command finished: {what} ({handle}, {note}, after {took} s).\n"
                f"End of its output:\n{tail or '(no output)'}\n\n"
                f"Continue with what it was started for, or tell the user how it went. "
                f"host_process(action=\"log\", id=\"{handle}\") shows more of the output.")
        try:
            from vaf.core.task_queue import enqueue_wake_turn
            enqueue_wake_turn(kind="process", session_id=rec["session_id"], text=text,
                              user_scope_id=rec.get("user_scope_id"), username=rec.get("username"),
                              role=rec.get("role"), extra={
                                  "process_id": handle,
                                  **({"work_folder": rec["work_folder"]}
                                     if rec.get("work_folder") else {})})
        except Exception:
            pass

    def _finish(self, env: Environment, rec: Dict[str, Any]) -> None:
        """Remove the run folder a reported or stopped process was started with. The record
        is checked again (it is a file), and a stopped environment keeps its folder until
        it is removed with the container. Never raises."""
        cleanup = str(rec.get("cleanup") or "")
        if not _CLEANUP_RE.fullmatch(cleanup) or env.state != "running":
            return
        try:
            containers.docker(["exec", env.container, "rm", "-rf", cleanup], timeout=30)
        except Exception:
            pass

    # -- the watcher: the starting process looks at its own processes ------------------
    def _register_watch(self, env: Environment, proc: str) -> None:
        with self._thread_lock:
            entry = self._watched.setdefault(env.id, {"owner": env.owner, "procs": set()})
            entry["procs"].add(proc)
            if self._watcher_alive or self._closing:
                return
            self._watcher_alive = True
        self._start_watch_thread()

    def _start_watch_thread(self) -> None:
        threading.Thread(target=self._watch_loop, daemon=True,
                         name="sandbox-env-process-watch").start()

    def _watch_loop(self) -> None:
        try:
            while not self._closing:
                time.sleep(PROCESS_WATCH_INTERVAL_S)
                if self._closing:
                    break
                self._watch_tick()
                with self._thread_lock:
                    # Decided and cleared under the lock _register_watch takes, so a
                    # registration in between finds the thread either running or gone.
                    if not any(w["procs"] for w in self._watched.values()):
                        self._watched.clear()
                        self._watcher_alive = False
                        return
        except Exception:
            logger.debug("sandbox process watcher ended", exc_info=True)
        # Closing, or an exception past the tick's own guard: the next registration starts
        # a new thread instead of finding this one marked alive.
        with self._thread_lock:
            self._watcher_alive = False

    def _watch_tick(self, now: Optional[float] = None) -> None:
        """One look at every environment with a watched process. Each environment is read
        fresh from docker (a stopped one then reports "the environment stopped"); a record
        that is reported, stopped or gone is no longer watched. Never raises."""
        now = time.time() if now is None else now
        with self._thread_lock:
            watched = {e: (w["owner"], set(w["procs"])) for e, w in self._watched.items()}
        for env_id, (owner, procs) in watched.items():
            try:
                rows = self._docker_rows(owner, strict=True)
            except Exception:
                continue                    # docker did not answer: look again next tick
            try:
                row = next((r for r in rows if r["id"] == env_id), None)
                if row is not None:
                    self._watch_processes(self._from_row(row), now)
                recs = self._read_procs(env_id)
                done = {p for p in procs if row is None or p not in recs
                        or recs[p].get("notified") or recs[p].get("stopped")}
            except Exception:
                continue
            with self._thread_lock:
                entry = self._watched.get(env_id)
                if entry is not None:
                    entry["procs"] -= done
                    if not entry["procs"]:
                        self._watched.pop(env_id, None)

    # -- housekeeping ----------------------------------------------------------------
    def busy(self, env: Environment) -> bool:
        """Whether anything VAF started is running inside: a process carrying a run or
        process marker in its environment. Asked of docker, because the process using
        the environment may be another one. Cannot tell counts as busy - a stopped
        environment costs a restart, a cut run costs the work.

        Asked as the environment's user AND, where a root lane can exist, as root: with
        every capability but the root lane's dropped (no CAP_SYS_PTRACE), each reads only
        its own processes' environment. Measured: the user sees its dev server and not a
        root apt-get, root sees the apt-get and not the dev server."""
        if env.state != "running":
            return False
        for as_user in ([[], ["-u", "0:0"]] if env.kind in KINDS else [[]]):
            try:
                r = containers.docker(["exec", *as_user, env.container, "sh", "-c",
                                       containers.MARKED_PROCESSES_CMD], timeout=20)
            except Exception:
                return True
            if r.returncode != 0 or (r.stdout or "").strip():
                return True
        return False

    def reap_once(self, now: Optional[float] = None) -> Dict[str, int]:
        """One pass: expired temporary environments are removed, idle project ones are
        stopped, a running one that may still write into the folder set as VAF's web interface
        is stopped whatever runs in it (`_mounts_web_ui`), records left by a crash are cleared,
        and a background process that ended with nobody else watching it is reported to its
        chat. Never raises."""
        now = time.time() if now is None else now
        summary = {"removed": 0, "stopped": 0, "orphans": 0}
        try:
            rows = self._docker_rows(strict=True)
        except Exception:
            return summary
        seen = set()
        registries_running = False
        for row in rows:
            seen.add(row["id"])
            if row["network"] == "registries" and row["state"] == "running":
                registries_running = True
            try:
                env = self._from_row(row)
                # Before anything that can fail on its own, such as the look at the processes:
                # an error there skips the rest of this environment's turn.
                refused = env.state == "running" and self._mounts_web_ui(env)
                if refused and self._quarantine(env.container):
                    env.state = "exited"
                    summary["stopped"] += 1
                self._watch_processes(env, now)
                if refused:
                    continue
                if env.kind in ("temporary", SCRATCH_KIND):
                    if env.expires and env.expires < now and not self.busy(env):
                        if self._remove(env):
                            summary["removed"] += 1
                elif env.kind == "project" and env.state == "running":
                    idle = now - float(env.last_used or env.created or now)
                    if idle > float(setting("idle_stop_minutes")) * 60 and not self.busy(env):
                        containers.docker(["stop", "-t", "5", env.container], timeout=60)
                        summary["stopped"] += 1
            except Exception:
                continue
        summary["orphans"] = self._clear_orphans(seen, now)
        if not registries_running:
            # Nobody needs the proxy now; the next registries environment starts it again.
            try:
                if containers.container_state(PROXY_CONTAINER) == "running":
                    containers.docker(["stop", "-t", "2", PROXY_CONTAINER], timeout=30)
            except Exception:
                pass
        return summary

    def _clear_orphans(self, live_ids: set, now: float) -> int:
        """State files without a container (older than ten minutes, so a creation in
        flight is left alone), and labelled volumes and networks whose environment is
        gone."""
        cleared = 0
        try:
            for env_id in self._recorded_ids():
                if env_id in live_ids:
                    continue
                st = self._read_state(env_id) or {}
                if now - float(st.get("created") or 0) > 600:
                    # Only the name VAF gives this id: the record is data from a file (a
                    # restored one among them), and the name it carries is what gets deleted.
                    for kind, name, own in (("volume", st.get("volume"), f"vaf-env-vol-{env_id}"),
                                            ("network", st.get("net"), f"vaf-env-net-{env_id}")):
                        if name and name == own:
                            containers.docker([kind, "rm", name], timeout=30)
                    with self._locked():
                        self._delete_state(env_id)
                    cleared += 1
        except Exception:
            pass
        for kind in ("volume", "network"):
            try:
                r = containers.docker([kind, "ls", "--filter", f"label={LABEL}=1", "--format",
                                       "{{.Name}}\t{{.Label \"" + LABEL + ".id\"}}"], timeout=30)
                for line in (r.stdout or "").splitlines():
                    name, _, env_id = line.partition("\t")
                    if env_id and env_id not in live_ids and not self._read_state(env_id):
                        if containers.docker([kind, "rm", name], timeout=30).returncode == 0:
                            cleared += 1
            except Exception:
                continue
        return cleared

    def readopt(self) -> Dict[str, List[str]]:
        """Recreate the container of every recorded environment that has none.

        A restore on another machine (vaf/core/backup.py) brings back the records and the
        volumes, never the containers; the reaper would then clear such a record AND its
        volume as an orphan ten minutes later. Here each one gets its container again, from
        the record, with today's image: a project environment comes back as it was. A
        temporary one is dropped instead, record and volume (it would have expired), and a
        project environment whose host folder does not exist on this machine is reported
        and left to the reaper. A record is held to what `create` allows (see the comment
        in the loop). Returns {"readopted", "dropped", "missing_folder",
        "failed"}: lists of ids. Raises EnvironmentsUnlisted when docker cannot be asked."""
        live = {row["id"] for row in self._docker_rows(strict=True)}
        out: Dict[str, List[str]] = {"readopted": [], "dropped": [], "missing_folder": [],
                                     "failed": []}
        for env_id in self._recorded_ids():
            if env_id in live:
                continue
            st = self._read_state(env_id) or {}
            if st.get("kind") not in KINDS:
                continue
            if st.get("kind") == "temporary":
                if st.get("volume"):
                    containers.docker(["volume", "rm", f"vaf-env-vol-{env_id}"], timeout=30)
                with self._locked():
                    self._delete_state(env_id)
                out["dropped"].append(env_id)
                continue
            if st.get("project_path") and not os.path.isdir(str(st["project_path"])):
                out["missing_folder"].append(env_id)
                continue
            try:
                # A restored record is data from a file, held to what create() allows. Its
                # mount passes the same checks (`:z` relabels it); the account's file jail
                # cannot be asked here - the record names the owner only by hash - and the
                # restore runs as the machine owner at the terminal. The id is the file's,
                # the names are derived from it, and the network and memory are capped by
                # today's limits rather than refused: refusing would hand the person's work
                # to the reaper.
                owner = str(st.get("owner") or "")
                if not _OWNER_RE.match(owner):
                    raise EnvironmentRefused("the record names no owner")
                mount = self._safe_mount_path(st["project_path"]) if st.get("project_path") else ""
                image = environment_image.ensure_image()
                if not image:
                    raise EnvironmentRefused("the environment image could not be built")
                fields = {k: v for k, v in st.items() if k in Environment.__dataclass_fields__}
                env = Environment(**fields)
                # The record's own spelling, not the resolved one: it stores the resolved path,
                # so one that leads through a link now is refused by `_held_mount` in
                # `_start_new` instead of followed.
                env.id, env.owner = env_id, owner
                env.project_path = (os.path.abspath(os.path.expanduser(str(st["project_path"])))
                                    if mount else "")
                env.container, env.volume, env.net = self._names(env_id, owner, mount)
                network = env.network if env.network in NETWORKS else NETWORKS[0]
                cap = self._network_cap()
                if self._network_rank(network) > self._network_rank(cap):
                    network = cap
                env.network = network
                env.memory_mb = min(max(int(env.memory_mb or setting("memory_mb")), MIN_MEMORY_MB),
                                    int(setting("memory_max_mb")))
                env.image, env.state, env.last_used = image, "", time.time()
                self._start_new(env, memory_mb=env.memory_mb, cpus=float(setting("cpus")))
                out["readopted"].append(env_id)
            except Exception as e:
                logger.warning("Environment %s could not be recreated: %s", env_id, e)
                out["failed"].append(env_id)
        return out

    def prune(self) -> Dict[str, int]:
        """What `vaf env prune` runs: one reaper pass now. Raises EnvironmentRefused when
        docker does not list the environments: the reaper then does nothing and returns
        zeros, and a pass that could not look must not report "removed 0"."""
        self._docker_rows(strict=True)
        return self.reap_once()

    def start_reaper(self, interval_s: float = 60.0) -> None:
        """The housekeeping thread, for the long-lived process (the web server or the
        tray). The CLI does not start it; a short command must not leave a thread."""
        if housekeeping_off():
            return
        with self._thread_lock:
            if self._reaper_alive:
                return
            self._reaper_alive = True

        def _loop():
            while not self._closing:
                time.sleep(interval_s)
                if self._closing:
                    break
                self.reap_once()
            with self._thread_lock:
                self._reaper_alive = False

        threading.Thread(target=_loop, daemon=True, name="sandbox-env-reaper").start()

    def stop_all_at_quit(self, timeout_s: float = 20.0) -> int:
        """VAF's quit: every running environment that is not busy is stopped, and the
        proxy with them. Stopped, not removed - the next use starts them again. A busy
        one is left alone: a `vaf env exec` or a coder in another process is using it."""
        self._closing = True
        if housekeeping_off():
            return 0
        names: List[str] = []
        registries_stay = False
        for row in self._docker_rows():
            if row["state"] != "running":
                continue
            env = self._from_row(row)
            if not self.busy(env):
                names.append(env.container)
            elif env.network == "registries":
                registries_stay = True
        # The proxy goes with the last registries environment: one left running because it
        # is busy (a pip install in another terminal) still needs its package access.
        workers = []
        for name in names + ([] if registries_stay else [PROXY_CONTAINER]):
            t = threading.Thread(target=containers.docker, args=(["stop", "-t", "5", name],),
                                 kwargs={"timeout": 60}, daemon=True)
            t.start()
            workers.append(t)
        deadline = time.monotonic() + timeout_s
        for t in workers:
            t.join(timeout=max(0.0, deadline - time.monotonic()))
        return len(names)

    def stop_all_for(self, owner_scope: Any) -> int:
        """An account's access was taken away: stop its environments now (the work in
        them ends with them)."""
        try:
            rows = self._rows_of(owner_scope)
        except EnvironmentRefused:
            return 0
        stopped = 0
        for row in rows:
            if row["state"] == "running":
                containers.docker(["stop", "-t", "5", row["container"]], timeout=60)
                stopped += 1
        return stopped


def _page_title_and_text(html: str):
    """The <title> and the visible text of a DOM dump (scripts and styles left out)."""
    from html.parser import HTMLParser

    class _Text(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts, self.title, self._skip, self._in_title = [], "", 0, False

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style", "noscript"):
                self._skip += 1
            if tag == "title":
                self._in_title = True

        def handle_endtag(self, tag):
            if tag in ("script", "style", "noscript") and self._skip:
                self._skip -= 1
            if tag == "title":
                self._in_title = False

        def handle_data(self, data):
            if self._in_title:
                self.title += data
            elif not self._skip and data.strip():
                self.parts.append(data.strip())

    parser = _Text()
    try:
        parser.feed(html or "")
    except Exception:
        pass
    return parser.title.strip(), "\n".join(parser.parts)


_manager: Optional[EnvironmentManager] = None
_manager_lock = threading.Lock()


def _on_revocation(user_scope_id: str) -> None:
    if housekeeping_off():
        return
    try:
        get_environment_manager().stop_all_for(user_scope_id)
    except Exception:
        pass


def get_environment_manager() -> EnvironmentManager:
    """The process's manager. Its first use registers the revocation listener."""
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = EnvironmentManager()
            try:
                from vaf.core.revocation import add_revocation_listener
                add_revocation_listener(_on_revocation)
            except Exception:
                pass
        return _manager
