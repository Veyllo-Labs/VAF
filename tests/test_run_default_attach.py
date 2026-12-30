# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf run` chats with the running VAF service, or runs its own agent (vaf/cli/cmd/run.py).

Which way a start takes, that every reason it cannot attach is said once and the terminal goes
on with an agent of its own (`--attach` ends instead), that a start the person stopped starts
nothing, and that the sign-in token goes only to the service's own process. The command line,
`run_tui` and the attached boot are the real ones; the account store, the service's frames, the
app and the in-process boot are stand-ins. Whether a person is at the terminal, whether a
service runs and which port its web server has are the test's own in every case, so a run from a
real terminal meets no real service. Each test names the mutation it catches.
"""
import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from typer.testing import CliRunner

from attach_harness import FakeService, Recorder
from test_attach_token_lifecycle import (  # noqa: F401 - store and _fresh_lines are fixtures
    _child, _fresh_lines, _handler, _posix, store)

ROOT = Path(__file__).resolve().parents[1]
CHAT = "web_chat-stored-0001"
INSTEAD = " The agent runs in this terminal instead."


@pytest.fixture
def start(monkeypatch, store):  # noqa: F811
    """`vaf run` with a person at the terminal and a running service, whose process is this one
    and which listens on `world.port`. `invoke(*args)` runs the command line. Recorded: the
    in-process boots (`boots`), what each app that ran had to say (`shown`: attached or not,
    the notes, the first message) and which SIGINT handler was in force then (`handlers`)."""
    import vaf.cli.cmd.run as run_mod
    import vaf.cli.cmd.update as update_mod
    import vaf.cli.gate as gate
    import vaf.cli.tui_app.agent_bridge as agent_bridge
    import vaf.cli.tui_app.app as app_mod
    import vaf.core.instance as instance
    import vaf.core.parent_relay as parent_relay
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.cli.tui_app.local_commands import LocalCommands
    from vaf.core.config import Config

    world = SimpleNamespace(
        boots=[], shown=[], handlers=[], searches=0, store=store, terminal=True, taken=False,
        service=instance.Instance(pid=os.getpid(), mode="tray"), alive=True, left=0.0,
        record=instance.Instance(pid=os.getpid(), mode="tray"),
        update="", config={"tui_mode": "app"}, run_mod=run_mod, instance=instance, sb=sb,
        in_app=lambda app: None)
    listener = socket.create_server(("127.0.0.1", 0))
    world.listener, world.port = listener, listener.getsockname()[1]

    def _find():
        world.searches += 1
        return world.service
    monkeypatch.setattr(gate, "is_interactive", lambda: world.terminal)
    monkeypatch.setattr(instance, "find_service", _find)
    monkeypatch.setattr(instance, "_vaf_starting", lambda: False)
    monkeypatch.setattr(instance, "read_record", lambda: world.record)
    monkeypatch.setattr(instance, "port_held_by_another", lambda: world.taken)
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: world.alive)
    monkeypatch.setattr(instance, "startup_left", lambda pid: world.left)
    monkeypatch.setattr(instance, "SERVE_GRACE_S", 0.05)
    monkeypatch.setattr(parent_relay, "internal_api_base",
                        lambda: f"http://127.0.0.1:{world.port}")
    monkeypatch.setattr(update_mod, "update_notice", lambda: world.update)
    monkeypatch.setattr(sb, "check_microphone", lambda ui: None)
    real_get = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: world.config.get(key) or real_get(key, default)))
    monkeypatch.setattr(run_mod, "_run_modern", lambda *a, **k: world.boots.append("modern"))
    monkeypatch.setattr(run_mod, "_run_classic", lambda *a, **k: world.boots.append("classic"))
    monkeypatch.setattr(run_mod, "_require_server_extra", lambda: None)
    monkeypatch.setattr("vaf.core.service_stack.start_service_stack_in_background",
                        lambda *a, **k: False)

    class _InProcess(LocalCommands):
        attached, farewell = False, ""

        def __init__(self, events):
            self.events = events

        def request_transcript_replay(self):
            self.say_start_notes()

        def shutdown(self):
            pass

    def _boot(events, theme_key, session_id, verbose):
        world.boots.append(("app", session_id, verbose))
        return _InProcess(events)
    monkeypatch.setattr(agent_bridge, "boot_bridge", _boot)

    class _App:
        def __init__(self, bridge, theme_key="vaf", initial_message=None):
            self.bridge, self.message = bridge, initial_message
            self.exit_requested = False
            self._suggester = SimpleNamespace(flush=lambda: None)

        def run(self):
            world.handlers.append(signal.getsignal(signal.SIGINT))
            heard, self.bridge.events = self.bridge.events, Recorder()
            self.bridge.request_transcript_replay()
            notes = [n for (n,) in self.bridge.events.of("system_note")]
            self.bridge.events = heard
            if self.message and self.bridge.attached:
                self.bridge.submit_turn(self.message)
            world.shown.append((self.bridge.attached, notes, self.message))
            world.in_app(self)
    monkeypatch.setattr(app_mod, "VafApp", _App)

    def invoke(*args):
        world.output = ""
        result = CliRunner().invoke(run_mod.app, list(args))
        world.output = " ".join(click.unstyle(result.output).split())     # `-s` in a terminal
        assert result.exception is None or isinstance(result.exception, SystemExit), (
            result.exception)
        return result
    world.invoke = invoke
    before = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, run_mod.signal_handler)
    yield world
    signal.signal(signal.SIGINT, before)
    listener.close()


def _attached(world):
    return [notes for attached, notes, _m in world.shown if attached]


def _in_process(world):
    return [notes for attached, notes, _m in world.shown if not attached]


# ── which lane ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("args, setup, lane", [
    ((), {}, "attached"),
    (("--attach",), {}, "attached"),
    (("--attach",), {"terminal": False}, "attached"),
    (("--attach",), {"config": {"tui_mode": "modern"}}, "attached"),
    ((), {"service": None}, "app"),
    ((), {"terminal": False}, "app"),
    (("--local",), {}, "app"),
    (("--local",), {"service": None}, "app"),
    (("--web",), {}, "attached"),
    (("--web",), {"config": {"tui_mode": "modern"}}, "attached"),
    (("--classic",), {}, "classic"),
    (("--classic", "--local"), {}, "classic"),
    ((), {"config": {"tui_mode": "modern"}}, "modern"),
    ((), {"config": {"tui_mode": "classic"}}, "classic"),
    (("--local", "--attach"), {}, "refused"),
])
def test_the_lane_table(start, args, setup, lane):
    """MUTATION: attach with `tui_mode: modern`; let `--local` attach - red."""
    for name, value in setup.items():
        setattr(start, name, value)
    result = start.invoke(*args)
    if lane == "refused":
        assert result.exit_code == 1 and start.shown == start.boots == []
        assert ("--local and --attach do not go together: --local runs the agent in this "
                "terminal, --attach uses the running VAF service.") in start.output
        return
    assert result.exit_code == 0, start.output
    if lane == "attached":
        assert len(_attached(start)) == 1 and start.boots == []
        assert start.store.ended == start.store.minted == ["tok-1"]
    else:
        assert _attached(start) == [] and start.store.minted == []
        assert start.boots == ([("app", None, False)] if lane == "app" else [lane])


@pytest.mark.parametrize("args", [(), ("do this",)])
def test_no_terminal_never_attaches(start, args):
    """A script, a pipe or a unit: no search, nothing asked, nothing said. MUTATION: drop the
    condition on the terminal - red."""
    start.terminal, start.taken = False, True
    result = start.invoke(*args)
    assert result.exit_code == 0 and start.output == ""
    assert start.searches == 0 and start.store.minted == []
    assert start.shown == [(False, [], args[0] if args else None)]


def test_stdin_is_no_terminal(request):
    """What the next test runs in a terminal, with and without a stop in the debugger."""
    if request.config.option.trace:
        pytest.skip("the debugger has the terminal while it steps through the test")
    answer = "no"
    if os.environ.get("VAF_TEST_STOPS"):
        breakpoint()
        assert answer == "typed"
    assert not sys.stdin.isatty()
    assert os.name == "nt" or not os.isatty(0)      # Windows calls NUL, its empty device, one too


@_posix
@pytest.mark.parametrize("stops", [False, True])
@pytest.mark.parametrize("capture", ["-s", "--capture=sys", "--capture=tee-sys"])
def test_the_suite_never_has_a_person_at_the_terminal(tmp_path, capture, stops):
    """pytest typed in a terminal hands it to no test and no process a test starts, whatever its
    capture mode: `vaf run` would look for the developer's own service there. `breakpoint()`
    has it while the debugger is open. MUTATION: empty stdin for `-s` alone; keep it from the
    debugger; do not empty it again after the debugger - red."""
    import pty
    main, side = pty.openpty()
    try:
        env = dict(os.environ, **({"VAF_TEST_STOPS": "1"} if stops else {}))
        os.write(main, b"answer = 'typed'\nc\n")
        done = subprocess.run(
            [sys.executable, "-m", "pytest", capture, "-q", "-p", "no:cacheprovider",
             f"--basetemp={tmp_path / 'b'}", f"{__file__}::test_stdin_is_no_terminal"],
            cwd=ROOT, env=env, stdin=side, capture_output=True, text=True, timeout=180)
    finally:
        os.close(side)
        os.close(main)
    assert done.returncode == 0, done.stdout + done.stderr


# ── a start that cannot attach ──────────────────────────────────────────────────────

def _refused_connect(reason):
    def _set(world, monkeypatch):
        from vaf.harness import ws_client

        def _connect(cls, token, **k):
            raise ws_client.ServiceRefused(reason(ws_client))
        monkeypatch.setattr(ws_client.ServiceSocket, "connect", classmethod(_connect))
    return _set


def _store_raises(exc):
    def _set(world, monkeypatch):
        def _db(*a, **k):
            raise exc
        monkeypatch.setattr("vaf.auth.database.get_auth_db", _db)
    return _set


def _another_account(world, monkeypatch):
    """The service's process runs as another user than this one, which reads as root's or as a
    stranger's (`_same_account` itself: tests/test_instance_record.py)."""
    real = world.instance._process

    class _Stranger:
        def uids(self):
            return SimpleNamespace(real=4242, effective=4242)

        def __getattr__(self, name):
            return getattr(real(os.getpid()), name)
    calls = []
    # The first `_process` of each look is the service's, the second this terminal's own.
    monkeypatch.setattr(world.instance, "_process", lambda pid: (
        calls.append(pid), _Stranger() if len(calls) % 2 else SimpleNamespace(
            uids=lambda: SimpleNamespace(real=0, effective=0)))[1])


def _no_websockets(world, monkeypatch):
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "websockets" else real(name, *a, **k))


def _no_account(world, monkeypatch):
    async def _find(db, name):
        return None
    monkeypatch.setattr("vaf.auth.user_admin.find_user", _find)


def _record_changed(world, monkeypatch):
    from vaf.auth import sessions

    async def _mint(db, user, **k):
        raise sessions.ProgramTokenRefused("record_changed", "This account's record changed.")
    monkeypatch.setattr(sessions, "mint_terminal_token", _mint)


def _unforeseen(world, monkeypatch):
    def _mint():
        raise ModuleNotFoundError("No module named 'sqlalchemy'")
    monkeypatch.setattr(world.sb, "mint_token", _mint)


def _other_version(ws_client):
    try:
        ws_client.check_greeting({"type": "auth_state", "authenticated": True,
                                  "protocolVersion": 99})
    except ws_client.ServiceRefused as exc:
        return exc.reason


def _set(**fields):
    return lambda world, monkeypatch: [setattr(world, k, v) for k, v in fields.items()]


_STORE = ("VAF's account database cannot be used for this terminal's sign-in; `vaf repair` checks "
          "the services.")
_REASONS = {
    "port": (_set(service=None, taken=True), "Another program, or a VAF of another account of "
             "this computer, holds VAF's port 8002."),
    "websockets": (_no_websockets, "Attaching to the running VAF service needs the package "
                   "websockets (pip install \"vaf[server]\")."),
    "starting": (lambda w, m: (_set(left=0.1)(w, m), w.listener.close()),
                 "The VAF service is still starting."),
    "web server": (lambda w, m: w.listener.close(), "The VAF service runs, but its web server "
                   "does not answer; `vaf health` shows why."),
    "gone": (_set(alive=False), "The VAF service stopped while this terminal was waiting for it."),
    "account": (_no_account, "There is no active account named 'admin-test' on this machine "
                "(`vaf users list` shows them)."),
    "store down": (_store_raises(ConnectionRefusedError("down")),
                   _STORE),
    "store silent": (_store_raises(TimeoutError("silent")), _STORE),
    "other account": (_another_account, "The VAF that runs on this computer belongs to another "
                      "account, or runs with administrator rights."),
    "other folder": (_set(record=None), "The running VAF service does not use this terminal's data "
                     "folder ({folder}). If it should, `vaf restart` repairs it."),
    "record": (_record_changed, "This account's record changed."),
    "unforeseen": (_unforeseen, "The sign-in to the VAF service failed; the-crash-log has the details."),
    "sign-in": (_refused_connect(lambda c: c.REFUSED_AT_HANDSHAKE), "The VAF service refused this "
                "terminal's sign-in. Run `vaf run` again. If it keeps happening, `vaf users "
                "sessions NAME` shows the account's sign-ins, the terminal's among them (`vaf "
                "users list` names the accounts)."),
    "version": (_refused_connect(_other_version), "The VAF service speaks version 99 of its "
                "connection protocol and this terminal speaks version 1. Update VAF (`vaf "
                "update`) and restart the service (`vaf restart`) so both run the same version."),
    "chat": (lambda w, m: (_store_chat(w), w.store.service.denied.add(CHAT)),
             f"The VAF service refused to open chat {CHAT}."),
}


@pytest.fixture(autouse=True)
def crash_log(monkeypatch):
    """The entries written to the crash log, as (label, text); its path is `the-crash-log`."""
    logged = []
    monkeypatch.setattr("vaf.core.log_helper.append_crash_log",
                        lambda label, text: logged.append((label, text)) or "the-crash-log")
    return logged


def _reason(why):
    from vaf.core.platform import get_vaf_dir
    return _REASONS[why][1].replace("{folder}", str(get_vaf_dir()))


def _store_chat(world):
    from vaf.core.session import Session, SessionManager
    SessionManager().save(Session(id=CHAT))
    world.store.service.chats[CHAT] = []


@pytest.fixture
def stored_chat():
    yield
    from vaf.core.session import SessionManager
    try:
        SessionManager().delete(CHAT)
    except Exception:
        pass


@pytest.mark.parametrize("why", sorted(_REASONS))
def test_each_reason_falls_back(start, monkeypatch, stored_chat, why):
    """The in-process app starts once, with the reason in its transcript; nothing of the reason
    is printed (the app's screen would cover it), and no token stays open. MUTATION: print
    instead of passing the note; let an unforeseen exception out - red."""
    reason = _reason(why)
    _REASONS[why][0](start, monkeypatch)
    result = start.invoke("--session", CHAT)
    assert result.exit_code == 0, start.output
    assert start.boots == [("app", CHAT, False)]
    assert start.shown == [(False, [reason + INSTEAD], None)]
    assert reason not in start.output
    assert start.store.ended == start.store.minted


@pytest.mark.parametrize("why", sorted(_REASONS))
def test_each_reason_ends_attach(start, monkeypatch, stored_chat, why):
    """`--attach` prints the reason and how to go on, exit 1, no agent. MUTATIONS: fall back
    under `--attach`; the same way on for every reason - red."""
    reason = _reason(why)
    _REASONS[why][0](start, monkeypatch)
    result = start.invoke("--attach", "--session", CHAT)
    assert result.exit_code == 1 and start.boots == start.shown == []
    assert reason.replace(" ", "") in start.output.replace(" ", "")       # a path may be wrapped
    # Not where VAF answers and only this chat does not open: an agent here is no way out.
    assert ("`vaf run --local` runs the agent in this terminal." in start.output) is (why != "chat")
    assert start.store.ended == start.store.minted


@pytest.mark.parametrize("why, detail", [("unforeseen", "sqlalchemy"),
                                         ("store down", "ConnectionRefusedError: down"),
                                         ("store silent", "TimeoutError: silent"), ("web server", "")])
def test_what_the_sentence_leaves_out_is_in_the_crash_log(start, monkeypatch, crash_log, why,
                                                          detail):
    """The sentences name no exception; the log does, once. A refusal without one writes
    nothing. MUTATION: drop the entry; log an unforeseen failure only - red."""
    _REASONS[why][0](start, monkeypatch)
    start.invoke()
    assert [label for label, _t in crash_log] == (["attach"] if detail else [])
    assert not detail or detail in crash_log[0][1]


_REAL_STORE = """
    import sys
    HIDE, URL = {hide}, "postgresql://u:p@127.0.0.1:{port}/x"
    if HIDE:
        sys.modules["sqlalchemy"] = None
    import vaf.cli.gate as gate
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.core.config import Config
    gate.require_admin_password = lambda *a, **k: True
    real = Config.get
    Config.get = staticmethod(lambda key, default=None: URL if key == "memory_db_url"
                              else real(key, default))
    try:
        sb.boot_service_bridge(None, "vaf", None)
    except sb.AttachRefused as exc:
        print("REASON", exc.reason)
"""


@pytest.mark.parametrize("hide, reason", [
    (False, _STORE),
    (True, "The sign-in to the VAF service failed; "),
], ids=["down", "no sqlalchemy"])
def test_the_real_account_store(tmp_path, hide, reason):
    """The real `mint_token`: against a database port nobody listens on, and on an install
    without sqlalchemy. MUTATION: mint outside the boot's `try` - red."""
    pytest.importorskip("asyncpg")
    with socket.create_server(("127.0.0.1", 0)) as closed:
        port = closed.getsockname()[1]
    code, _words, text = _child(tmp_path, _REAL_STORE.format(hide=hide, port=port))
    assert code == 0 and f"REASON {reason}" in text, text


# ── a start the person stopped ──────────────────────────────────────────────────────

def _stop_at_the_door(world, monkeypatch):
    monkeypatch.setattr("vaf.cli.gate.require_admin_password",
                        lambda *a, **k: _handler()(signal.SIGINT, None))


def _wrong_password(world, monkeypatch):
    monkeypatch.setattr("vaf.cli.gate.require_admin_password", lambda *a, **k: False)


def _agents_command(world, monkeypatch):
    import vaf.cli.gate as gate
    from vaf.core.processes import AGENT_COMMAND_ENV
    monkeypatch.setenv(AGENT_COMMAND_ENV, "1")
    monkeypatch.setattr(gate, "require_admin_password", world.real_door)


def _stop_in_the_search(world, monkeypatch):
    monkeypatch.setattr(world.instance, "find_service",
                        lambda: _handler()(signal.SIGINT, None))


def _stop_in_the_wait(world, monkeypatch):
    world.listener.close()
    monkeypatch.setattr(world.instance, "is_live_vaf_pid",
                        lambda pid: _handler()(signal.SIGINT, None))


def _stop_in_the_mint(world, monkeypatch):
    world.store.on_mint = lambda: _handler()(signal.SIGINT, None)


def _stop_in_the_connection(world, monkeypatch):
    """The connection is refused after the signal: the refusal must not start an agent."""
    from vaf.harness import ws_client

    def _connect(cls, token, **k):
        _handler()(signal.SIGINT, None)
        raise ws_client.ServiceRefused("no")
    monkeypatch.setattr(ws_client.ServiceSocket, "connect", classmethod(_connect))


def _stop_in_the_chat(world, monkeypatch):
    world.store.service.on_send = lambda frame: _handler()(signal.SIGINT, None)


def _stop_in_the_store_wait(world, monkeypatch):
    world.left = 3.0
    world.asked = []

    def _db(*a, **k):
        world.asked.append(1)
        _handler()(signal.SIGINT, None)
        raise ConnectionRefusedError("down")
    monkeypatch.setattr("vaf.auth.database.get_auth_db", _db)


@pytest.fixture
def real_door():
    """The door itself, read before the store fixture opens it."""
    import vaf.cli.gate as gate
    return gate.require_admin_password


@pytest.mark.parametrize("stop", [
    _wrong_password, _agents_command, _stop_at_the_door, _stop_in_the_search, _stop_in_the_wait,
    _stop_in_the_mint, _stop_in_the_connection, _stop_in_the_chat, _stop_in_the_store_wait],
    ids=lambda f: f.__name__.lstrip("_"))
def test_the_person_stopped(real_door, start, monkeypatch, stop):
    """Exit 1 in the default too, and no agent of its own. MUTATION: fall back on every
    `AttachFailed`; start the agent after a refusal that came with a signal - red."""
    start.real_door = real_door
    stop(start, monkeypatch)
    result = start.invoke()
    assert result.exit_code == 1, start.output
    assert start.boots == start.shown == []
    assert start.store.ended == start.store.minted
    assert getattr(start, "asked", [1]) == [1], "the store was asked again after the stop"


# ── the token goes to the service's process, and to nobody else ─────────────────────

_FOREIGN = """
import socket, sys
srv = socket.create_server(("127.0.0.1", 0))
print(srv.getsockname()[1], flush=True)
srv.settimeout(20)
try:
    conn, _ = srv.accept()
    conn.settimeout(2)
    print("GOT", conn.recv(4096), flush=True)
except TimeoutError:
    pass
"""


def test_a_foreign_web_server_gets_nothing(start, monkeypatch):
    """Another process listens on the web server's port, the service does not: no token is
    made, nothing connects, and the agent runs here. MUTATION: drop the wait; accept any
    listener on the port - red."""
    foreign = subprocess.Popen([sys.executable, "-c", _FOREIGN], stdout=subprocess.PIPE,
                               text=True)
    try:
        start.port = int(foreign.stdout.readline())
        assert start.invoke().exit_code == 0
        assert start.shown == [(False, [_REASONS["web server"][1] + INSTEAD], None)]
        assert start.store.minted == [] and start.store.connects == 0
        foreign.terminate()
        assert foreign.communicate(timeout=20)[0] == ""
    finally:
        foreign.kill()
        foreign.wait()


def test_the_port_is_looked_at_again_after_a_slow_mint(start):
    """The service's web server went away while the account store was asked: the token is ended
    and goes to nobody. MUTATION: check the port only before the mint - red."""
    start.store.on_mint = start.listener.close
    assert start.invoke().exit_code == 0
    assert start.shown == [(False, [_REASONS["web server"][1] + INSTEAD], None)]
    assert start.store.connects == 0
    assert start.store.minted == start.store.ended == ["tok-1"]


def test_a_starting_service_is_waited_for(start, monkeypatch):
    """Its web server opens during the wait, and its account store at the second asking: the
    terminal attaches, and says what it waited for once. MUTATION: use only the grace; ask the
    store once - red."""
    import contextlib
    start.left = 30.0
    start.listener.close()
    opened, asked = [], []
    clock = SimpleNamespace(now=100.0, time=time.time, monotonic=lambda: clock.now)

    def _sleep(seconds):
        clock.now += seconds
        if clock.now >= 105.0 and not opened:
            opened.append(socket.create_server(("127.0.0.1", 0)))
            start.port = opened[0].getsockname()[1]
            monkeypatch.setattr(start.instance, "_listens_on", lambda proc, port: True)
    clock.sleep = _sleep
    monkeypatch.setattr(start.instance, "time", clock)
    monkeypatch.setattr(start.instance, "_listens_on", lambda proc, port: False)

    @contextlib.asynccontextmanager
    async def _db(*a, **k):
        asked.append(1)
        if len(asked) == 1:
            raise ConnectionRefusedError("the database is still coming up")
        yield None
    monkeypatch.setattr("vaf.auth.database.get_auth_db", _db)
    try:
        assert start.invoke().exit_code == 0
        assert len(_attached(start)) == 1 and start.boots == []
        assert start.output.count("The VAF service is starting; waiting for it ...") == 1
        assert start.output.count("Signing this terminal in ...") == 1
        assert start.store.minted == start.store.ended == ["tok-1"]
    finally:
        for sock in opened:
            sock.close()


def test_a_silent_store_is_asked_once(start, monkeypatch):
    """MUTATION: ask again after a TimeoutError (40 s would become minutes) - red."""
    asked = []

    def _db(*a, **k):
        asked.append(1)
        raise TimeoutError("silent")
    start.left = 3.0
    monkeypatch.setattr("vaf.auth.database.get_auth_db", _db)
    start.invoke()
    assert asked == [1] and start.boots == [("app", None, False)]


@pytest.mark.parametrize("args, code", [((), 0), (("--attach",), 1)])
def test_a_refusing_store_is_asked_for_one_limit(start, monkeypatch, args, code):
    """What was left of the service's start when the asking began is the limit, on a clock of its
    own: a process start read again and again can stand still (the time of day set back).
    MUTATION: read what is left anew at every refusal - red."""
    asked = []
    start.left = 2.5                                # `startup_left` answers this every time

    def _db(*a, **k):
        asked.append(1)
        start.left = 2.5 if len(asked) < 12 else 0.0            # ends an asking without a limit
        raise ConnectionRefusedError("down")
    monkeypatch.setattr("vaf.auth.database.get_auth_db", _db)
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(start.sb, "time", SimpleNamespace(
        monotonic=lambda: clock.now, strftime=time.strftime, time=time.time,
        sleep=lambda s: setattr(clock, "now", clock.now + s)))
    assert start.invoke(*args).exit_code == code
    assert len(asked) == 4                          # at 0, 1, 2 and 3 seconds


def test_the_token_goes_to_the_address_that_was_looked_at(start, monkeypatch):
    """The configuration is read once for all of it, and the client is loaded before the look:
    nothing slow stands between it and the connection, which looks once more when the port has
    answered and before the token goes out. MUTATION: let the connection read the address itself;
    import after the look; leave out the last look - red."""
    from vaf.harness import ws_client
    seen = []
    checked = start.sb._check_serving

    def _check(service, base, *, wait):
        seen.append(("look", base, "websockets.sync.client" in sys.modules))
        checked(service, base, wait=wait)
    monkeypatch.setattr(start.sb, "_check_serving", _check)
    monkeypatch.setattr(ws_client.ServiceSocket, "connect", classmethod(
        lambda cls, token, base=None, look=None: (
            seen.append(("connect", base)), look(), start.store.service)[2]))
    for name in [m for m in sys.modules if m.split(".")[0] == "websockets"]:
        monkeypatch.delitem(sys.modules, name)
    start.invoke()
    base = f"http://127.0.0.1:{start.port}"
    assert seen == [("look", base, False), ("look", base, True), ("connect", base),
                    ("look", base, True)]


# ── the chat and the first message ──────────────────────────────────────────────────

@pytest.mark.parametrize("session", ["no-such-chat", "../x"])     # the second: no chat's name
def test_unknown_session_is_a_new_chat(start, session):
    """A chat the store does not hold opens a new one, as in process. MUTATION: leave out the
    look at the store - red."""
    assert start.invoke("--session", session).exit_code == 0
    assert _attached(start) == [[_ATTACHED, f"Session {session} not found; this is a new one."]]
    assert start.store.service.sent[0]["type"] == "new_session"


def test_a_stored_session_opens(start, stored_chat):
    """MUTATION: take every chat for missing - red."""
    _store_chat(start)
    assert start.invoke("--session", CHAT).exit_code == 0
    assert start.store.service.sent[0] == {"type": "load_session", "id": CHAT}
    assert _attached(start) == [[_ATTACHED]]


def test_attach_asks_the_service_for_any_session(start):
    """MUTATION: open a new chat under `--attach` too - red."""
    start.store.service.denied.add("no-such-chat")
    result = start.invoke("--attach", "--session", "no-such-chat")
    assert result.exit_code == 1 and start.shown == []


def test_the_message_is_sent_once(start):
    """MUTATION: drop the message on the attached way - red."""
    assert start.invoke("do this").exit_code == 0
    sent = [f["content"] for f in start.store.service.sent if f["type"] == "chat"]
    assert sent == ["do this"] and start.boots == []


@pytest.mark.parametrize("service", [True, False])
def test_a_restarted_terminal_does_not_send_the_message_again(start, monkeypatch, service):
    """`restart` repeats the command line; the order in it was given already. The mark is
    gone from the environment, so no child inherits it. MUTATION: do not take the variable
    out; keep the message - red."""
    from vaf.cli.reexec import RESTARTED_ENV
    if not service:
        start.service = None
    monkeypatch.setenv(RESTARTED_ENV, "1")
    start.invoke("do this")
    assert [m for _a, _n, m in start.shown] == [None] and RESTARTED_ENV not in os.environ
    start.invoke("do this")
    assert start.shown[1][2] == "do this"


@pytest.mark.parametrize("args, setup, chat", [
    (("--session", CHAT), {}, CHAT),
    (("do this",), {}, "web_chat-new-0001"),
    ((), {}, "1"),                                      # nobody wrote in it
    (("--local", "--session", CHAT), {}, "1"),
    (("do this",), {"service": None}, "1")])
def test_restart_opens_the_chat_on_screen(start, stored_chat, monkeypatch, args, setup, chat):
    """Attached, `restart` hands the chat on to the program it starts; an unused one, and an app
    with an agent of its own, start as they did. MUTATION: pass "1" always; pass the id in
    process - red."""
    from vaf.cli.reexec import RESTARTED_ENV
    _store_chat(start)
    start.store.service.chats[CHAT] = [{"role": "user", "content": "hello"}]
    for name, value in setup.items():
        setattr(start, name, value)
    marks = []
    monkeypatch.setattr(os, "execl", lambda *a: marks.append(os.environ[RESTARTED_ENV]))
    start.in_app = lambda app: setattr(app, "_restart_requested", True)
    start.invoke(*args)
    assert marks == [chat]


@pytest.mark.parametrize("args", [("do this",), ("--session", "web_chat-first-0002", "do this")])
def test_the_started_again_program_opens_that_chat(start, stored_chat, monkeypatch, args):
    """In place of the `--session` of the command line, with no first message, and once. MUTATION:
    keep `--session`; keep the variable - red."""
    from vaf.cli.reexec import RESTARTED_ENV
    _store_chat(start)
    monkeypatch.setenv(RESTARTED_ENV, CHAT)
    start.invoke(*args)
    assert start.store.service.sent == [{"type": "load_session", "id": CHAT},
                                        {"type": "get_maintenance_status"}]
    assert RESTARTED_ENV not in os.environ


# ── what the person reads ───────────────────────────────────────────────────────────

_ATTACHED = ("Attached to the running VAF: a reply goes on after you quit. `vaf run --local` runs "
             "the agent here.")
_BESIDE = ("This terminal runs an agent of its own beside the VAF service. That takes extra "
           "memory, and with a local model it can load the model twice. `vaf run` uses the "
           "service.")
_VERBOSE = ("-v shows what an agent in this terminal does; use it with --local. `vaf top` shows "
            "the service's log.")
_UPDATE = "Update available: 1 -> 2. Run `vaf update`."


@pytest.mark.parametrize("args, service, notes", [
    ((), True, [_ATTACHED]),
    (("-v",), True, [_ATTACHED, _VERBOSE]),
    (("--local",), True, [_BESIDE]),
    (("--local", "-v"), True, [_BESIDE]),
    (("--local",), False, []),
    ((), False, []),
    (("-v",), False, []),
])
def test_each_start_says_its_own_lines(start, args, service, notes):
    """MUTATION: show the `--local` line without a service; say the `-v` line in process -
    red."""
    if not service:
        start.service = None
    start.invoke(*args)
    assert [n for _a, n, _m in start.shown] == [notes]


@pytest.mark.parametrize("which", ["account", "folder"])
def test_local_beside_a_service_this_terminal_cannot_use(start, monkeypatch, which):
    """`sudo vaf run --local` beside a user's service, or another data folder's: `vaf run` would
    not use that service. MUTATION: say that it would - red."""
    if which == "account":
        _another_account(start, monkeypatch)
    else:
        start.record = None
    start.invoke("--local")
    assert start.shown == [(False, [_BESIDE.removesuffix(" `vaf run` uses the service.")], None)]


@pytest.mark.parametrize("args, setup", [((), {}), ((), {"service": None}), (("--local",), {}),
                                         ((), {"alive": False}), ((), {"terminal": False})])
def test_update_line_once(start, monkeypatch, args, setup):
    """In the transcript, last, on every way into the full-screen app, and not printed.
    MUTATION: print it and show it - red."""
    for name, value in setup.items():
        setattr(start, name, value)
    start.update = _UPDATE
    start.invoke(*args)
    (notes,) = [n for _a, n, _m in start.shown]
    assert notes.count(_UPDATE) == 1 and notes[-1] == _UPDATE
    assert "Update available" not in start.output


@pytest.mark.parametrize("mode", ["modern", "classic"])
def test_the_prompt_interfaces_print_the_update_line(start, mode):
    start.config["tui_mode"] = mode
    start.update = _UPDATE
    start.invoke()
    assert start.output.count("Update available: 1 -> 2.") == 1 and start.shown == []


def test_a_running_reply_is_named_when_leaving(start):
    """The one way back is plain `vaf run`. MUTATION: leave the clause out, or say it without
    a reply - red."""
    start.invoke("count to 40")
    assert ("stays with the VAF service (1 message). The reply being written goes on there."
            in start.output)
    assert start.output.endswith(
                                 "To come back to it, in the browser or here: "
                                 "vaf run --session web_chat-new-0001")

    def _ended(app):
        app.bridge.start()
        start.store.service.push({"type": "message_complete", "content": "done",
                                  "sessionId": app.bridge.session.id})
        end = time.monotonic() + 5
        while app.bridge.turn_running and time.monotonic() < end:
            time.sleep(0.01)
    start.store.service = FakeService()
    start.in_app = _ended
    start.invoke("count to 40")
    assert "(2 messages)." in start.output and "goes on there" not in start.output


def test_a_reply_of_a_chat_without_messages_is_named_when_leaving(start):
    """A reply a browser asked for runs in a chat this terminal wrote nothing in and whose
    message the service has not stored: the way back is said all the same. An untouched chat
    leaves nothing to say. MUTATION: ask for messages alone - red."""
    def _seen(app):
        app.bridge.session.messages.clear()
        with app.bridge._lock:
            app.bridge._running_seen[str(app.bridge.session.id)] = "turn-1"
    start.in_app = _seen
    start.invoke()
    assert ("stays with the VAF service. The reply being written goes on there. To come back"
            in start.output)
    start.store.service, start.in_app = FakeService(), lambda app: None
    start.invoke()
    assert "stays with" not in start.output


def test_no_sentence_makes_attach_the_only_way_in():
    """MUTATION: put `vaf run --attach` back into the note about an ended connection - red."""
    import vaf.cli.cmd.run as run_mod
    from vaf.auth import sessions
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.harness import ws_client
    said = [value for module in (sb, ws_client, run_mod, sessions)
            for name, value in vars(module).items()
            if name.isupper() or name.startswith("_NO_")
            if isinstance(value, str)]
    assert len(said) > 40
    assert [s for s in said if "run --attach" in s] == []


# ── whose Ctrl+C ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("args, setup, own", [
    ((), {}, False), ((), {"service": None}, True), ((), {"alive": False}, True),
    (("--local",), {}, True), ((), {"terminal": False}, True)])
def test_whose_ctrl_c(start, args, setup, own):
    """Attached, `vaf run`'s own handler never runs: it sweeps the service's empty chats. With
    an agent of its own it does, also after an attach that failed. MUTATION: keep the lane's
    guard over the in-process app - red."""
    for name, value in setup.items():
        setattr(start, name, value)
    start.invoke(*args)
    assert [h is start.run_mod.signal_handler for h in start.handlers] == [own]


# ── one password question ───────────────────────────────────────────────────────────

@_posix
@pytest.mark.parametrize("web", [False, True])
def test_one_question(tmp_path, web):
    """The real door on a real terminal: the attach fails after it, the in-process start asks
    its own door, and the person types the password once; with `--web` also in front of the
    start of VAF. MUTATION: reset `gate._unlocked` before the fallback, or before the boot -
    red."""
    import pty
    body = textwrap.dedent("""
    import sys
    from types import SimpleNamespace
    import vaf.cli.cmd.run as run_mod
    import vaf.cli.cmd.update as update_mod
    import vaf.cli.gate as gate
    import vaf.cli.tui_app.agent_bridge as agent_bridge
    import vaf.core.instance as instance
    from vaf.auth.crypto import hash_password
    from vaf.cli.tui_app import service_bridge as sb
    stored = hash_password("correct horse")
    gate.owner_password.stored_hash = lambda: (stored, False)
    update_mod.update_notice = lambda: ""
    WEB = __WEB__
    here = [] if WEB else [instance.Instance(pid=1, mode="tray")]
    instance.find_service = lambda: here[0] if here else None
    instance._vaf_starting = instance.port_held_by_another = lambda: False
    import vaf.cli.cmd.service as service
    def _start():
        print("STARTED", gate._unlocked, flush=True)
        here.append(instance.Instance(pid=1, mode="headless"))
        return ""
    service.start_service, service._running_pid = _start, lambda: None
    def _gone(*a, **k):
        return instance.GONE
    instance.wait_until_serving = _gone
    def _boot(events, theme, session, verbose):
        assert gate.require_admin_password()
        print("IN-PROCESS", flush=True)
        raise SystemExit(0)
    agent_bridge.boot_bridge = _boot
    run_mod.run(SimpleNamespace(invoked_subcommand=None), message=None, verbose=False,
                classic=False, theme=None, session=None, web=WEB)
    """).replace("__WEB__", str(web))
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), TERM="dumb",
               XDG_CONFIG_HOME=str(tmp_path / "c"), XDG_DATA_HOME=str(tmp_path / "d"),
               XDG_CACHE_HOME=str(tmp_path / "k"), XDG_STATE_HOME=str(tmp_path / "s"),
               LOCALAPPDATA=str(tmp_path / "d"), APPDATA=str(tmp_path / "c"),
               PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT), os.environ.get("PYTHONPATH")))))
    env.pop("VAF_SKIP_PASSWORD_GATE", None)
    main, side = pty.openpty()
    child = subprocess.Popen([sys.executable, "-c", body], env=env, stdin=side, stdout=side,
                             stderr=side, start_new_session=True, cwd=tmp_path)
    os.close(side)
    seen = b""
    try:
        import select
        answered, end = 0, time.monotonic() + 120
        while time.monotonic() < end:
            ready, _, _ = select.select([main], [], [], 1.0)
            if ready:
                try:
                    data = os.read(main, 4096)
                except OSError:             # Linux: the child closed the terminal
                    break
                if not data:
                    break
                seen += data
            if seen.count(b"VAF admin password:") > answered:
                answered += 1
                os.write(main, b"correct horse\n")
        assert child.wait(30) == 0, seen
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        os.close(main)
    assert seen.count(b"VAF admin password:") == 1 and b"IN-PROCESS" in seen, seen
    assert (b"STARTED True" in seen) is web, seen
