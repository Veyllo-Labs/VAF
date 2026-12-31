# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`create_app(settings)`: one server instance per listener, the router table, one lifespan.

The backend used to be one module-global FastAPI app, built as a side effect of importing
`vaf.harness.web_server`, and every listener served that same object. In TLS mode the tray runs
two uvicorn servers (8001 and the internal 8005 channel), and each ran the app's startup
hooks: two cloud sync loops, two WhatsApp reconnectors, and the internal channel's shutdown
stopped the Veyllo App link for the whole process. Now each listener gets its own instance,
and only the instance whose settings say so starts and stops the process services.

The exact middleware order is pinned in tests/test_network_mode_layers.py, the wire in
tests/test_wire_contract_snapshot.py.
"""
import ast
import asyncio
import importlib.util
import os
import re
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from vaf.harness import web_server as ws
from vaf.core.config import Config

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "vaf" / "harness" / "web_server.py"
LOCAL = ("127.0.0.1", 50000)


def _config(monkeypatch, **overrides):
    """Answer the named keys from `overrides`, every other key from the real config."""
    real = Config.get

    def get(cls, key, default=None):
        return overrides[key] if key in overrides else real(key, default)

    monkeypatch.setattr(Config, "get", classmethod(get))


def _run_lifespans(*apps, inner=None):
    """Run the lifespans of `apps` nested in one event loop (the first outermost); `inner` is
    called inside each level after it started, with that level's index."""
    async def nest(index):
        if index == len(apps):
            return
        async with apps[index].router.lifespan_context(apps[index]):
            await nest(index + 1)
            if inner:
                inner(index)

    asyncio.run(nest(0))


# ── the module builds nothing at import ─────────────────────────────────────

def test_no_module_global_app():
    """MUTATIONS: add `app = create_app()` at module level; put back an `@router.on_event`
    hook; add a middleware outside install_middleware - red."""
    assert not hasattr(ws, "app"), "a module-global instance is back"
    tree = ast.parse(SERVER.read_bytes())
    owners = {}
    for top in tree.body:
        for node in ast.walk(top):
            owners.setdefault(node, getattr(top, "name", "<module>"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    fastapi_calls = [owners[c] for c in calls
                     if isinstance(c.func, ast.Name) and c.func.id == "FastAPI"]
    assert fastapi_calls == ["create_app"], fastapi_calls
    attr_calls = [(c.func.attr, owners[c]) for c in calls if isinstance(c.func, ast.Attribute)]
    assert not [o for a, o in attr_calls if a == "on_event"], "a deprecated startup hook is back"
    assert {o for a, o in attr_calls if a == "add_middleware"} == {"install_middleware"}


def test_each_call_builds_a_new_instance():
    """MUTATION: cache the first instance in a module global and return it - red."""
    first, second = ws.create_app(), ws.create_app()
    assert first is not second
    assert first.user_middleware is not second.user_middleware
    from starlette.middleware.base import BaseHTTPMiddleware
    first.add_middleware(BaseHTTPMiddleware)
    assert len(second.user_middleware) == 4, "a middleware added to one instance reached another"
    assert first.state.settings == ws.AppSettings()
    assert ws.create_app(ws.AppSettings(label="x", starts_services=False)).state.settings == \
        ws.AppSettings(label="x", starts_services=False)


# ── the router table ────────────────────────────────────────────────────────

def test_router_table_rows_and_memory_row(monkeypatch):
    """MUTATIONS: read `memory_enabled` at import instead of when an instance is built; let one
    failing row abort the whole mount; count a switched-off row as a failure; do not keep the
    count on the instance - red."""
    assert len(ws.ROUTER_TABLE) == 32
    assert len({row.module for row in ws.ROUTER_TABLE}) == 32, "a router is mounted twice"

    lines = []
    monkeypatch.setattr(ws, "log", lambda _domain, message: lines.append(message))
    _config(monkeypatch, memory_enabled=False)
    app = ws.create_app()
    paths = app.openapi()["paths"]
    assert not [p for p in paths if p.startswith("/api/memory")]
    assert "/api/version" in paths and "/ws" not in paths  # sockets are not in OpenAPI
    assert app.state.mounted_rows == 31
    assert "backend: mounted 31 of 32 route groups (1 switched off)" in lines

    _config(monkeypatch, memory_enabled=True)
    lines.clear()
    app = ws.create_app()
    paths = app.openapi()["paths"]
    assert [p for p in paths if p.startswith("/api/memory")]
    assert app.state.mounted_rows == 32
    assert "backend: mounted 32 of 32 route groups" in lines

    broken = ws.RouterRow("Missing probe", "vaf.api.no_such_routes_module")
    monkeypatch.setattr(ws, "ROUTER_TABLE", (broken,) + tuple(ws.ROUTER_TABLE))
    app = ws.create_app(ws.AppSettings(label="probe"))
    assert [line for line in lines if line.startswith("Missing probe routes not available")]
    assert "probe: mounted 32 of 33 route groups" in lines
    assert app.state.mounted_rows == 32
    paths = app.openapi()["paths"]
    assert "/api/auth/needs-setup" in paths and "/api/agent/brain" in paths


def test_the_shared_test_instance_refuses_a_partial_build(monkeypatch):
    """tests/server_app.py builds one instance for the whole process; one built under a
    switched-off row must fail loudly instead of serving every later test without it.
    MUTATION: drop the row count check from server_app._build - red."""
    import server_app

    assert server_app._build().state.mounted_rows == len(ws.ROUTER_TABLE)
    _config(monkeypatch, memory_enabled=False)
    with pytest.raises(AssertionError, match="mounted 31 of 32 route groups"):
        server_app._build()


def test_every_instance_answers_errors_as_json():
    """MUTATION: remove add_exception_handler from create_app - red."""
    from fastapi.testclient import TestClient

    app = ws.create_app()
    assert app.exception_handlers[Exception] is ws.json_exception_handler

    async def boom():
        raise RuntimeError("probe failure")

    app.add_api_route("/probe-boom", boom)
    answer = TestClient(app, raise_server_exceptions=False, client=LOCAL).get("/probe-boom")
    assert answer.status_code == 500
    assert answer.json()["ok"] is False and answer.json()["error"]


# ── the lifespan ────────────────────────────────────────────────────────────

@pytest.fixture
def steps(monkeypatch):
    """Every lifespan step replaced by a recorder; the dispatch loop left alone."""
    seen = []

    def recorder(name):
        async def step(*_args, **kwargs):
            seen.append((name, kwargs["spawn_retry"]) if "spawn_retry" in kwargs else name)
        return step

    for name, attr in (("early_services", "_start_early_services"), ("auth_db", "_init_auth_db"),
                       ("one_time_repairs", "_run_one_time_repairs"),
                       ("wait_chat_repair", "_wait_for_chat_repair"),
                       ("process_services", "_start_process_services"),
                       ("stop_services", "_stop_process_services")):
        monkeypatch.setattr(ws, attr, recorder(name))
    monkeypatch.setattr(ws.manager, "set_server_loop", lambda loop: seen.append("loop"))
    return seen


def test_lifespan_roles_and_order(steps):
    """MUTATIONS: let the internal instance call _start_process_services; move
    _wait_for_chat_repair after _start_process_services; skip _init_auth_db on the internal
    instance - red."""
    services = ws.create_app(ws.AppSettings(label="backend"))
    _run_lifespans(services)
    assert steps == ["early_services", ("auth_db", True), "loop", "one_time_repairs",
                     "wait_chat_repair", "process_services", "stop_services"]

    steps.clear()
    internal = ws.create_app(ws.AppSettings(label="internal", starts_services=False))
    _run_lifespans(internal)
    assert steps == [("auth_db", False), "loop", "wait_chat_repair"]


async def _noop(*_args, **_kwargs):
    return None


def test_one_time_repairs_run_once_per_process(monkeypatch):
    """A tray restart runs a new services lifespan in the same process; the claim of the
    unscoped chats and the maintenance broadcast (a new thread per call) must not run again.
    The real repairs step, with what it reaches stubbed.
    The recovery of unfinished account deletions is a task of the loop, so it does start again
    when the loop it ran on has ended. MUTATION: remove the `_legacy_claim_done` check - red;
    return at that check before the recovery - red."""
    import vaf.core.at_rest_migration as at_rest
    import vaf.harness.web_interface as web_interface
    import vaf.memory.reembed as reembed

    calls = []
    for name in ("_start_early_services", "_init_auth_db", "_wait_for_chat_repair",
                 "_start_process_services", "_stop_process_services"):
        monkeypatch.setattr(ws, name, _noop)
    monkeypatch.setattr(ws.manager, "set_server_loop", lambda loop: None)
    monkeypatch.setattr(ws, "_legacy_claim_done", False)
    monkeypatch.setattr(ws.session_mgr, "claim_unscoped",
                        lambda scope: calls.append("claim") or 0)
    monkeypatch.setattr(at_rest, "run_once", lambda: calls.append("run_once") or {"skipped": True})
    monkeypatch.setattr(reembed, "ensure_embedding_model_current", lambda: calls.append("reembed"))
    monkeypatch.setattr(web_interface, "start_maintenance_broadcast",
                        lambda: calls.append("broadcast"))

    ends = []

    async def account_ends():
        ends.append("started")
        if len(ends) == 1:
            await asyncio.sleep(3600)           # unfinished when the tray stops this loop
        return len(ends) > 2                    # the second gives up, the third finishes
    monkeypatch.setattr(ws, "_resume_account_ends", account_ends)
    monkeypatch.setattr(ws, "_account_end_task", None)

    _run_lifespans(ws.create_app())
    _run_lifespans(ws.create_app())
    assert calls == ["claim", "run_once", "reembed", "broadcast"]
    assert ends == ["started"] * 2, "the recovery of the stopped loop is replaced"
    _run_lifespans(ws.create_app())
    assert ends == ["started"] * 3, "one that gave up is replaced too"
    _run_lifespans(ws.create_app())
    assert ends == ["started"] * 3, "one that has finished is not"


def test_a_recovery_on_a_stopped_loop_is_replaced(monkeypatch):
    """The tray stops a loop without cancelling its tasks; such a task never ends. MUTATION: count
    it as running - red; start one beside a living one - red."""
    started = []

    async def account_ends():
        started.append(1)
        await asyncio.sleep(3600)
    monkeypatch.setattr(ws, "_resume_account_ends", account_ends)
    monkeypatch.setattr(ws, "_account_end_task", None)
    stopped = asyncio.new_event_loop()

    async def once():
        ws._spawn_account_ends()
        ws._spawn_account_ends()
        await asyncio.sleep(0)
    stopped.run_until_complete(once())
    assert len(started) == 1
    asyncio.run(once())
    assert len(started) == 2
    for task in asyncio.all_tasks(stopped):
        task.cancel()
    stopped.run_until_complete(asyncio.sleep(0))
    stopped.close()


@pytest.fixture
def starters(monkeypatch):
    """Every process service the real start and stop steps reach, as a recorder. The
    tasks the lifespan creates are recorded when their coroutine is made."""
    import vaf
    import vaf.api.whatsapp_bridge as whatsapp_bridge
    import vaf.cloud.sync_worker as sync_worker
    import vaf.core.app_link.bridge as link_bridge
    import vaf.core.app_link.relay as link_relay
    import vaf.core.automation as automation
    import vaf.core.backup_schedule as backup_schedule
    import vaf.core.calendar_sync as calendar_sync
    import vaf.core.garbage_collector as garbage_collector
    import vaf.core.speech as speech
    import vaf.core.sync_supervisor as sync_supervisor
    import vaf.core.thinking_mode as thinking_mode
    import vaf.core.whatsapp_auth as whatsapp_auth
    import vaf.mail.supervisor as mail_supervisor
    import vaf.skills.rescan as rescan
    import vaf.whare_wananga.eager as eager

    seen = []

    def rec(name, result=None):
        return lambda *a, **k: seen.append(name) or result

    def task(name):
        def make():
            seen.append(name)
            return asyncio.sleep(3600)
        return make

    class _Supervisor:
        def on_change(self, _callback):
            return None

    monkeypatch.setitem(vars(vaf), "get_environment_manager",
                        lambda: types.SimpleNamespace(start_reaper=rec("reaper")))
    monkeypatch.setattr(link_bridge, "start", rec("bridge.start"))
    monkeypatch.setattr(link_relay, "start", rec("relay.start"))
    monkeypatch.setattr(link_relay, "stop", rec("relay.stop"))
    monkeypatch.setattr(link_bridge, "stop", rec("bridge.stop"))
    monkeypatch.setattr(rescan, "start_periodic_rescan", rec("rescan", False))
    monkeypatch.setattr(eager, "start", rec("eager"))
    monkeypatch.setattr(speech.SpeechManager, "get_instance",
                        classmethod(lambda cls: types.SimpleNamespace()))
    monkeypatch.setattr(garbage_collector.GarbageCollector, "get_instance",
                        classmethod(lambda cls: types.SimpleNamespace(start=rec("gc"))))
    monkeypatch.setattr(mail_supervisor, "MailSyncSupervisor", _Supervisor)
    monkeypatch.setattr(mail_supervisor, "on_new_mail", rec("on_new_mail"))
    monkeypatch.setattr(calendar_sync, "CalendarSyncSupervisor", _Supervisor)
    monkeypatch.setattr(sync_supervisor, "start_supervisor", rec("supervisor", True))
    monkeypatch.setattr(sync_worker, "cloud_sync_loop", task("cloud_sync_loop"))
    monkeypatch.setattr(thinking_mode, "start_thinking_mode_background", rec("thinking"))
    monkeypatch.setattr(automation, "ensure_scheduler_started", rec("scheduler", (None, True)))
    monkeypatch.setattr(backup_schedule, "ensure_started", rec("backups", False))
    monkeypatch.setattr(whatsapp_auth, "harden_linked_auth_dirs", rec("harden"))
    monkeypatch.setattr(whatsapp_bridge, "is_bridge_running", rec("wa.running", False))
    monkeypatch.setattr(whatsapp_bridge, "start_bridge", rec("wa.start", False))
    monkeypatch.setattr(ws, "_whatsapp_reconnect_worker", task("whatsapp_reconnect_worker"))
    monkeypatch.setattr(Config, "is_docker_mode", classmethod(lambda cls: False))
    _config(monkeypatch, cloud_sync_enabled=True, thinking_enabled=True,
            local_network_enabled=False, telegram_config={}, discord_config={})

    for name in ("_init_auth_db", "_run_one_time_repairs", "_wait_for_chat_repair"):
        monkeypatch.setattr(ws, name, _noop)
    monkeypatch.setattr(ws.manager, "set_server_loop", lambda loop: None)
    return seen


def test_tls_layout_starts_and_stops_services_once(starters, monkeypatch):
    """The TLS layout: the services instance and the internal channel's instance in one
    process. MUTATIONS: call _start_process_services unconditionally; run
    _stop_process_services on every lifespan's exit; drop the log line that says the link
    stopped - red."""
    lines = []
    monkeypatch.setattr(ws, "log", lambda _domain, message: lines.append(message))
    services = ws.create_app(ws.AppSettings(label="backend"))
    internal = ws.create_app(ws.AppSettings(label="internal", starts_services=False))
    after_internal = []

    def inner(index):
        if index == 0:  # the internal instance has ended, the services one still runs
            after_internal.extend(n for n in starters if n.endswith(".stop"))

    _run_lifespans(services, internal, inner=inner)
    assert starters.count("whatsapp_reconnect_worker") == 1
    assert starters.count("cloud_sync_loop") == 1
    assert starters.count("bridge.start") == 1 and starters.count("relay.start") == 1
    assert after_internal == [], "ending the internal channel alone stopped the app link"
    assert [n for n in starters if n.endswith(".stop")] == ["relay.stop", "bridge.stop"]
    # A bind failure of 8001 ends the services lifespan while 8005 serves on; the log says why
    # a paired device stops connecting.
    assert [line for line in lines if line.startswith("Veyllo App link stopped")] == [
        "Veyllo App link stopped: the server that runs it has ended; "
        "the next start of the server starts it again"]


# ── the listeners ───────────────────────────────────────────────────────────

class _Config:
    """uvicorn.Config: records which instance each port is handed."""

    def __init__(self, app=None, host=None, port=None, **_kw):
        _Config.handed.append((port, app))


class _Server:
    def __init__(self, config):
        self.config = config
        self.should_exit = False
        self.install_signal_handlers = lambda: None

    async def serve(self):
        return None


def _stub_listeners(monkeypatch):
    """Stub uvicorn, certificates and the proxy so a serving path runs without binding."""
    import socket

    import uvicorn

    import vaf.network.https_proxy as https_proxy
    import vaf.network.ssl_utils as ssl_utils
    import vaf.core.platform as platform_mod

    _Config.handed = []
    monkeypatch.setattr(uvicorn, "Config", _Config)
    monkeypatch.setattr(uvicorn, "Server", _Server)
    monkeypatch.setattr(ssl_utils, "ensure_ssl_certificates", lambda *a, **k: ("cert", "key"))
    monkeypatch.setattr(ssl_utils, "server_tls_options", lambda *a, **k: {})
    monkeypatch.setattr(ssl_utils, "register_tls_listener", lambda *a, **k: None)
    monkeypatch.setattr(https_proxy, "run_https_proxy", lambda *a, **k: None)
    monkeypatch.setattr(platform_mod, "scrub_inherited_subagent_env", lambda: None)
    monkeypatch.setattr(ws.manager, "set_server_loop", lambda loop: None)
    # The tray probes port 8001 before it starts; the probe must not reach a real listener.
    class _NoConnect(socket.socket):
        def connect_ex(self, _address):
            return 111

    monkeypatch.setattr(socket, "socket", _NoConnect)
    # The serving path marks the process as the web UI's (mark_webui_process). setenv records
    # the old state for the restore; delenv on an absent variable records nothing, and the "1"
    # would then flip every later sub-agent spawn test in this process to piped output.
    monkeypatch.setenv("VAF_WEBUI_ACTIVE", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    _config(monkeypatch, local_network_enabled=True, local_network_tls_enabled=True)
    return _Config.handed


@pytest.fixture
def listeners(monkeypatch):
    return _stub_listeners(monkeypatch)


def _in_thread(target, **kwargs):
    thread = threading.Thread(target=target, kwargs=kwargs, daemon=True)
    thread.start()
    thread.join(timeout=30)
    assert not thread.is_alive()


def _wait_for(predicate, timeout=30.0):
    import time
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.02)
    return predicate()


def test_tray_hands_each_listener_its_own_instance(listeners, monkeypatch):
    """MUTATIONS: pass the 8001 instance to 8005; drop starts_services=False on 8005 - red."""
    import vaf.tray as tray

    for name in ("uvicorn_server", "uvicorn_loop", "internal_api_server"):
        monkeypatch.setattr(tray, name, getattr(tray, name, None), raising=False)
    _in_thread(tray.start_uvicorn, wait_for_db=False)
    assert _wait_for(lambda: len(listeners) == 2), listeners
    by_port = dict(listeners)
    assert set(by_port) == {8001, 8005}
    assert by_port[8001] is not by_port[8005]
    assert by_port[8001].state.settings.starts_services is True
    assert by_port[8005].state.settings.starts_services is False


def test_without_a_certificate_the_tray_listens_on_this_machine_only(monkeypatch):
    """Local Network on, and the certificate authority cannot be read: nothing speaks plain
    HTTP to the network. Both listeners bind 127.0.0.1, the HTTPS proxy does not start, and
    Settings, Local Network gets the reason. MUTATIONS: bind 0.0.0.0 without TLS; start the
    proxy without a certificate; drop `set_proxy_failed` - red."""
    import uvicorn

    import vaf.network.https_proxy as https_proxy
    import vaf.network.ssl_utils as ssl_utils
    import vaf.tray as tray
    from vaf.network import runtime_status

    for name in ("uvicorn_server", "uvicorn_loop", "internal_api_server"):
        monkeypatch.setattr(tray, name, getattr(tray, name, None), raising=False)
    monkeypatch.setattr(runtime_status, "_status", dict(runtime_status._status))
    _stub_listeners(monkeypatch)
    bound, proxies = [], []

    class Config(_Config):
        def __init__(self, app=None, host=None, port=None, **kw):
            bound.append((port, host, kw.get("ssl_certfile")))

    def refused(*_a, **_k):
        raise PermissionError("ca-key.pem cannot be read")

    monkeypatch.setattr(uvicorn, "Config", Config)
    monkeypatch.setattr(ssl_utils, "ensure_ssl_certificates", refused)
    monkeypatch.setattr(https_proxy, "run_https_proxy", lambda *a, **k: proxies.append(a))
    _in_thread(tray.start_uvicorn, wait_for_db=False)
    assert _wait_for(lambda: len(bound) == 2), bound
    assert sorted(bound) == [(8001, "127.0.0.1", None), (8005, "127.0.0.1", None)]
    assert proxies == []
    status = runtime_status.get_proxy_status()
    assert status["bound"] is False and status["error"] == "ca-key.pem cannot be read"


def test_listener_stubs_leave_the_environment_as_found():
    """A serving path writes VAF_WEBUI_ACTIVE=1; the stubs must hand the process back
    without it. MUTATION: delenv in place of setenv in _stub_listeners - red."""
    with pytest.MonkeyPatch.context() as outer:
        # Start from a process that is not marked, whatever ran before this test.
        outer.delenv("VAF_WEBUI_ACTIVE", raising=False)
        before = {key: os.environ.get(key) for key in ("VAF_WEBUI_ACTIVE", "PYTHONIOENCODING")}
        with pytest.MonkeyPatch.context() as mp:
            import vaf.tray as tray
            for name in ("uvicorn_server", "uvicorn_loop", "internal_api_server"):
                mp.setattr(tray, name, getattr(tray, name, None), raising=False)
            handed = _stub_listeners(mp)
            _in_thread(tray.start_uvicorn, wait_for_db=False)
            assert _wait_for(lambda: len(handed) == 2)
            assert os.environ.get("VAF_WEBUI_ACTIVE") == "1"
        assert {key: os.environ.get(key) for key in before} == before
        assert "VAF_WEBUI_ACTIVE" not in os.environ


# ── the tests themselves stay meaningful ───────────────────────────────────

_AT = "@"
_OLD_DECORATOR = re.compile(
    _AT + r"app\.(?:get|post|put|delete|patch|websocket|on_event|exception_handler)\b")
# A split on the old decorator text; `@app.command()` belongs to typer CLIs, not the server.
_OLD_SPLIT = re.compile(r"\\n" + _AT + r"app\b(?!\.command\b)")


def test_no_test_reads_the_old_decorators():
    """The server's routes sit on `router`; a test that still looks for the old decorator
    text either fails or, for a negative check, passes without testing anything.
    MUTATION: write the old delete decorator back into a test - red."""
    offenders = []
    for path in sorted((ROOT / "tests").rglob("*.py")):
        text = path.read_bytes().decode("utf-8", errors="replace")
        for pattern in (_OLD_DECORATOR, _OLD_SPLIT):
            offenders += [f"{path.relative_to(ROOT).as_posix()}: {m.group(0)}"
                          for m in pattern.finditer(text)]
    assert not offenders, offenders


# ── nothing at import ───────────────────────────────────────────────────────

def _wire_contract():
    spec = importlib.util.spec_from_file_location("wire_contract_for_factory",
                                                  ROOT / "scripts" / "wire_contract.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_IMPORT_PROBE = """
import vaf.core.config as config
real = config.Config.get
def get(cls, key, default=None):
    if key in ("local_network_enabled", "local_network_tls_enabled"):
        return True
    return real(key, default)
config.Config.get = classmethod(get)
import vaf.network.ssl_utils as ssl_utils
calls = []
ssl_utils.ensure_ssl_certificates = lambda *a, **k: calls.append(1) or (None, None)
import vaf.harness.web_server
print("CALLS", len(calls), hasattr(vaf.harness.web_server, "app"))
"""


def test_import_issues_no_certificate(tmp_path):
    """Both serving paths make sure of the certificate before any listener starts; importing
    the module with Local Network and TLS on asks for none. A child process on a scratch home,
    so the import really runs. MUTATION: restore the import-time TLS block - red."""
    env = _wire_contract().child_env(tmp_path, root=ROOT)
    done = subprocess.run([sys.executable, "-c", _IMPORT_PROBE], env=env, cwd=str(tmp_path),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=180)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "CALLS 0 False" in done.stdout, done.stdout[-2000:]
