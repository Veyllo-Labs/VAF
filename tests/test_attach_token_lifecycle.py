# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The attached terminal's token under signals (`vaf run`, service_bridge.py).

The rule under test: while the lane owns anything that must end, a signal handler never
raises; it records, and asks a running app to exit. Only code ends the token, at its points.
Two paths end a token: its owner (`end_token`) and the worker that minted it for nobody
(`_run_auth`'s undo). The handlers stay installed until the store's work has ended, so no
second signal meets `vaf run`'s own SIGINT handler (which sweeps the session store's empty
chats) or the default action of SIGTERM or SIGHUP.

The portable tests call the handler as the interpreter would; real signals are sent only in
child processes on POSIX, where an unhandled one ends that child, never the test runner
(tests/test_windows_path_hygiene.py refuses a signal to the runner's own process outside a
POSIX-only test). Each test names the mutation it catches.
"""
import contextlib
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from attach_harness import FakeService, Recorder

ROOT = Path(__file__).resolve().parents[1]
POSIX = os.name != "nt"


def _until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


@pytest.fixture
def store(monkeypatch):
    """An account store that records each mint and each end. `on_mint` runs inside the mint,
    after the token is committed. `answers_when` makes the store slow: it answers the mint once
    that is true, so a test waits for what has to happen first and never for a span of time,
    which a loaded machine can overrun. A store that is still held at the end answers then."""
    import vaf.auth.database as database
    import vaf.auth.sessions as sessions
    import vaf.auth.user_admin as user_admin
    import vaf.cli.gate as gate
    import vaf.core.config as config_mod
    from vaf.harness import ws_client

    state = SimpleNamespace(minted=[], ended=[], on_mint=None, answers_when=None,
                            service=FakeService(), connects=0, on_connect=None)

    @contextlib.asynccontextmanager
    async def _db(*a, **k):
        yield None

    async def _find_user(db, name):
        return SimpleNamespace(is_active=True)

    async def _mint(db, user, **k):
        import asyncio
        token = f"tok-{len(state.minted) + 1}"
        state.minted.append(token)
        if state.on_mint is not None:
            state.on_mint()
        while state.answers_when is not None and not state.answers_when():
            await asyncio.sleep(0.005)
        return (token, "row")

    async def _end(db, token):
        state.ended.append(token)
        return 1

    monkeypatch.setattr(database, "get_auth_db", _db)
    monkeypatch.setattr(user_admin, "find_user", _find_user)
    monkeypatch.setattr(sessions, "mint_terminal_token", _mint)
    monkeypatch.setattr(sessions, "end_session", _end)
    monkeypatch.setattr(config_mod, "get_local_admin_username", lambda: "admin-test")
    monkeypatch.setattr(gate, "require_admin_password", lambda *a, **k: True)
    def _connect(cls, token, **k):
        state.connects += 1
        if state.on_connect is not None:
            state.on_connect()
        return state.service
    monkeypatch.setattr(ws_client.ServiceSocket, "connect", classmethod(_connect))
    yield state
    state.answers_when = None


@pytest.fixture(autouse=True)
def _fresh_lines(monkeypatch):
    """The lines said once per process start unsaid in every test, and no store work of a
    test outlives it: a slow mint's worker would otherwise end its token through the NEXT
    test's patched store."""
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "_said", set())
    yield
    with sb._INFLIGHT_LOCK:
        pending = list(sb._INFLIGHT)
    for done in pending:
        assert done.wait(10), "a test left the account store's work running"


def _handler():
    return signal.getsignal(signal.SIGTERM)


async def _mint_through_store(db):
    """The store fixture's mint, looked up when called (the fixture patches the module)."""
    from vaf.auth import sessions
    return await sessions.mint_terminal_token(db, None)


# ── the handler, called as the interpreter calls it ───────────────────────────────

def test_before_anything_is_owned_a_signal_ends_the_start():
    """The checks before the start and the door: nothing has to end, so the start ends.
    MUTATION: record instead (Ctrl+C at the password prompt would do nothing) - red."""
    from vaf.cli.tui_app.service_bridge import AttachFailed, exit_on_signals
    with exit_on_signals():
        with pytest.raises(AttachFailed):
            _handler()(signal.SIGTERM, None)


def test_while_the_lane_owns_work_a_signal_never_raises():
    """It records; with an app it sets `exit_requested` first and asks a running loop to exit
    the app (public asyncio, no private attribute). MUTATION: raise while owning; set
    `exit_requested` only without a running loop - red."""
    import asyncio

    from vaf.cli.tui_app.service_bridge import exit_on_signals
    with exit_on_signals() as guard:
        guard.owning = True
        _handler()(signal.SIGTERM, None)
        assert guard.signalled
        asked = []
        app = SimpleNamespace(exit=lambda: asked.append("exit"), exit_requested=False)
        guard.app = app

        async def _in_the_loop():
            _handler()(signal.SIGTERM, None)
            seen = app.exit_requested
            await asyncio.sleep(0)
            return seen
        assert asyncio.run(_in_the_loop()) is True
        assert asked == ["exit"]
        guard.stopping = True
        _handler()(signal.SIGTERM, None)              # tearing down: recorded only


def test_the_guard_is_installed_once_and_given_back(monkeypatch):
    """`vaf run` installs it before anything of the attached lane; `run_tui` takes the same
    one; the previous handlers come back at the end."""
    from vaf.cli.tui_app.service_bridge import exit_on_signals
    before = signal.getsignal(signal.SIGINT)
    with exit_on_signals() as outer:
        inner_handler = signal.getsignal(signal.SIGINT)
        with exit_on_signals() as inner:
            assert inner is outer
        assert signal.getsignal(signal.SIGINT) is inner_handler is not before
    assert signal.getsignal(signal.SIGINT) is before


def test_no_attached_path_meets_vaf_runs_own_sigint_handler(monkeypatch):
    """`vaf run`'s SIGINT handler sweeps every account's empty chats in the shared store: from
    the search for the service on, a Ctrl+C meets the lane's handler. MUTATION: install the
    guard in `run_tui` only (the search meets `vaf run`'s handler) - red."""
    import vaf.cli.cmd.run as run_mod
    import vaf.cli.tui_app.app as app_mod
    import vaf.core.instance as instance_mod
    seen = []
    monkeypatch.setattr(instance_mod, "find_service",
                        lambda: (seen.append(signal.getsignal(signal.SIGINT)),
                                 SimpleNamespace(pid=1))[1])
    monkeypatch.setattr("vaf.cli.cmd.update.update_notice", lambda: "")
    monkeypatch.setattr(app_mod, "run_tui",
                        lambda **k: seen.append(signal.getsignal(signal.SIGINT)))
    run_mod.run(SimpleNamespace(invoked_subcommand=None), message=None, verbose=False,
                classic=False, theme=None, session=None, web=False, attach=True)
    assert len(seen) == 2
    assert all(h is not run_mod.signal_handler and h is not signal.default_int_handler
               for h in seen)


# ── the mint and the boot ───────────────────────────────────────────────────────────

def test_a_name_in_the_settings_that_means_two_accounts_is_said(store, monkeypatch):
    """Another try cannot help, so it is no `StoreRefused`. MUTATION: no `except UserAdminError` in
    `mint_token` - red."""
    import vaf.auth.user_admin as user_admin
    from vaf.cli.tui_app import service_bridge

    async def _two(_db, _name):
        raise user_admin.UserAdminError("name_ambiguous", "More than one account matches", 409)
    monkeypatch.setattr(user_admin, "find_user", _two)
    with pytest.raises(service_bridge.AttachRefused) as refused:
        service_bridge.mint_token()
    assert type(refused.value) is service_bridge.AttachRefused
    assert "More than one account matches" in refused.value.reason and store.minted == []


def test_a_signal_during_the_mint_ends_its_token(store):
    """The signal comes while the mint is in flight, after the token was committed: the mint
    completes, the boot stops at its next point and ends the token, exactly once. The order
    is fixed (the handler is called from inside the mint), so this cannot depend on timing.
    MUTATION: raise while owning (the error crosses the worker and nobody ends the token);
    drop the check right after the mint (a connection is opened after the signal) - red."""
    from vaf.cli.tui_app.service_bridge import AttachFailed, boot_service_bridge, exit_on_signals
    with exit_on_signals() as guard:
        store.on_mint = lambda: _handler()(signal.SIGTERM, None)
        with pytest.raises(AttachFailed):
            boot_service_bridge(Recorder(), "vaf", None, guard=guard)
    assert store.minted == ["tok-1"] and store.ended == ["tok-1"]
    # It stopped at the first point after the mint: no connection was opened.
    assert store.connects == 0 and guard.bridge is None and store.service.sent == []


def test_a_signal_during_the_boots_cleanup_still_ends_the_token(store):
    """The service refuses the chat; a signal arrives while the boot closes the socket: the
    token's end still runs. MUTATION: raise while owning - red."""
    from vaf.cli.tui_app.service_bridge import AttachFailed, boot_service_bridge, exit_on_signals
    store.service.denied.add("web_chat-foreign-0001")
    real_close = store.service.close

    def _close():
        _handler()(signal.SIGTERM, None)
        real_close()
    store.service.close = _close
    with exit_on_signals() as guard:
        with pytest.raises(AttachFailed):
            boot_service_bridge(Recorder(), "vaf", "web_chat-foreign-0001", guard=guard)
    assert store.ended == ["tok-1"]


def test_the_boot_hands_its_bridge_to_the_guard(store):
    """MUTATION: return the bridge without handing it over - red."""
    from vaf.cli.tui_app.service_bridge import boot_service_bridge, exit_on_signals
    with exit_on_signals() as guard:
        bridge = boot_service_bridge(Recorder(), "vaf", None, guard=guard)
        try:
            assert guard.bridge is bridge and guard.owning
        finally:
            bridge.shutdown()
    assert store.ended == ["tok-1"]


def test_a_mint_the_start_stopped_waiting_for_is_ended_by_its_worker(store):
    """The store answers after the wait ran out: the worker that minted the token ends it, in
    its own thread. MUTATION: drop the undo - red."""
    from vaf.cli.tui_app import service_bridge as sb
    given_up = threading.Event()
    store.answers_when = given_up.is_set
    with sb.exit_on_signals():
        with pytest.raises(TimeoutError):
            sb._run_auth(_mint_through_store,
                         timeout=0.05, undo=sb._end_session)
        given_up.set()
    assert store.ended == ["tok-1"]                 # the guard waited for it on its way out


def test_the_handlers_stay_until_the_stores_work_has_ended(store):
    """The worker undoes an abandoned mint during the guard's exit wait, and the lane's
    handlers are still the ones in force then. MUTATION: give the previous handlers back
    before the wait - red."""
    from vaf.cli.tui_app import service_bridge as sb
    # The worker is still at the mint when the guard's exit wait begins.
    store.answers_when = lambda: sb.ENDING_NOTE in sb._said
    seen = []

    async def _undo(db, value):
        seen.append(signal.getsignal(signal.SIGINT))
    before = signal.getsignal(signal.SIGINT)
    with sb.exit_on_signals():
        ours = signal.getsignal(signal.SIGINT)
        with pytest.raises(TimeoutError):
            sb._run_auth(_mint_through_store, timeout=0.05, undo=_undo)
    assert seen == [ours] and ours is not before


def test_the_wait_says_what_it_waits_for(store, monkeypatch):
    """A slow store and a quit that waits for it each say so once. The store answers when the
    line has been said. MUTATION: say no slow line, or no ending line - red."""
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.cli.ui import UI
    said = []
    monkeypatch.setattr(UI, "info", staticmethod(lambda m, *a, **k: said.append(m)))
    monkeypatch.setattr(sb, "SLOW_NOTE_S", 0.01)
    store.answers_when = lambda: bool(said)
    token, _end = sb.mint_token()
    assert said == ["Signing this terminal in ..."] and token == "tok-1"
    store.answers_when = lambda: len(said) > 1
    with sb.exit_on_signals():
        with pytest.raises(TimeoutError):
            sb._run_auth(_mint_through_store, timeout=0.05, undo=sb._end_session)
    assert said == ["Signing this terminal in ...", "Ending this terminal's sign-in ..."]


# ── real signals, in a child process (POSIX) ───────────────────────────────────────

def _child(tmp_path, body):
    """`body` in a Python process of its own (scratch home): a signal that is not handled ends
    that process, never the test runner. Returns (returncode, stdout words)."""
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "c"), XDG_DATA_HOME=str(tmp_path / "d"),
               XDG_CACHE_HOME=str(tmp_path / "k"), XDG_STATE_HOME=str(tmp_path / "s"),
               LOCALAPPDATA=str(tmp_path / "d"), APPDATA=str(tmp_path / "c"),
               PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT), str(ROOT / "tests"),
                                                         os.environ.get("PYTHONPATH")))))
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(body)], env=env,
                          capture_output=True, text=True, timeout=180)
    return done.returncode, done.stdout.split(), done.stdout


def _markers(words):
    """The child's marker words (MINTED, ENDED, EXIT 1, DONE ...), without the lines the lane
    says to the person."""
    return [w for w in words if w.isupper() and w.isalpha() or w.isdigit()]


# The whole attached lane as `vaf run --attach` runs it (`run`, the real boot and
# `run_tui`), with a fake account store, service and app. `ON_MINT` runs inside the mint after
# the commit, `SLOW` holds the store, `IN_APP` runs in the app's loop, `ON_END` inside the
# token's end. `vaf run`'s own SIGINT handler is the real one (run.py installs it at import);
# its sweep prints SWEPT.
_LANE = """
    import asyncio, contextlib, os, signal, sys, threading
    from types import SimpleNamespace
    import vaf.cli.cmd.run as run_mod
    import vaf.core.instance as instance_mod
    import vaf.cli.gate as gate
    import vaf.core.config as config_mod
    import vaf.auth.database as database
    import vaf.auth.user_admin as user_admin
    import vaf.auth.sessions as sessions
    from vaf.harness import ws_client
    from vaf.cli.tui_app import app as app_mod, service_bridge as sb
    from vaf.cli.ui import UI
    from attach_harness import FakeService

    told, info = [], UI.info
    UI.info = staticmethod(lambda line: (info(line), told.append(line)))     # printed first

    run_mod._cleanup_before_exit = lambda: print("SWEPT", flush=True)
    instance_mod.find_service = lambda: SimpleNamespace(pid=1)
    instance_mod.wait_until_serving = lambda *a, **k: instance_mod.SERVING
    import vaf.cli.cmd.update as update_mod
    update_mod.update_notice = lambda: ""
    gate.require_admin_password = lambda *a, **k: True
    config_mod.get_local_admin_username = lambda: "admin"

    @contextlib.asynccontextmanager
    async def _db(*a, **k):
        yield None
    database.get_auth_db = _db

    async def _find(db, name):
        return SimpleNamespace(is_active=True)
    user_admin.find_user = _find

    async def _mint(db, user, **k):
        print("MINTED", flush=True)
        ON_MINT()
        while SLOW and sb.STOPPING_NOTE not in told:     # slow until the stop was said
            await asyncio.sleep(0.005)
        return ("tok", "row")
    sessions.mint_terminal_token = _mint

    async def _end(db, token):
        ON_END()
        print("ENDED", flush=True)
        return 1
    sessions.end_session = _end
    service = FakeService()
    ws_client.ServiceSocket.connect = classmethod(lambda cls, token, **k: service)

    class App:
        def __init__(self, *a, **k):
            self._suggester = SimpleNamespace(flush=lambda: None)
            self.exit_requested = False
            self._done = None

        def exit(self):
            self._done.set()

        def run(self):
            print("RAN", flush=True)
            async def main():
                self._done = asyncio.Event()
                IN_APP()
                await asyncio.wait_for(self._done.wait(), 20)
            asyncio.run(main())
    app_mod.VafApp = App
    try:
        run_mod.run(SimpleNamespace(invoked_subcommand=None), message=None, verbose=False,
                    classic=False, theme=None, session=None, web=False, attach=True)
    except SystemExit as exc:
        print("EXIT", exc.code, flush=True)
    print("DONE", flush=True)
"""


def _lane(tmp_path, *, on_mint="pass", slow=False, in_app="pass", on_end="pass",
          pre="pass"):
    setup = (f"\n    SLOW = {slow}\n"
             f"    def ON_MINT():\n        {on_mint}\n"
             f"    def IN_APP():\n        {in_app}\n"
             f"    def ON_END():\n        {on_end}\n"
             "    import os, signal, threading\n"
             f"    {pre}\n")
    code, words, text = _child(tmp_path, setup + _LANE)
    return code, _markers(words), text


_posix = pytest.mark.skipif(os.name == "nt" or not hasattr(signal, "SIGHUP"),
                            reason="real signal delivery is POSIX; on Windows a SIGTERM to a "
                                   "process ends it without a handler")


@_posix
def test_closing_the_window_ends_the_token(tmp_path):
    """MUTATION: drop the guard from the lane - red."""
    code, out, text = _lane(tmp_path, in_app="os.kill(os.getpid(), signal.SIGHUP)")
    assert code == 0 and out == ["MINTED", "RAN", "ENDED", "DONE"], (code, out)


@_posix
def test_a_second_signal_never_cuts_through_the_tokens_end(tmp_path):
    """The window closes, then a SIGTERM arrives while the token's end runs on a slow store.
    MUTATION: raise while tearing down - red."""
    code, out, text = _lane(tmp_path, in_app="os.kill(os.getpid(), signal.SIGHUP)",
                      on_end="os.kill(os.getpid(), signal.SIGTERM); threading.Event().wait(0.3)")
    assert code == 0 and out == ["MINTED", "RAN", "ENDED", "DONE"], (code, out)


@_posix
def test_a_signal_before_the_app_runs_still_ends_the_token(tmp_path):
    """A SIGTERM after the bridge exists and before the app's loop runs: the app does not
    run, the teardown ends the token. MUTATION: run the app whatever was recorded - red."""
    code, out, text = _lane(tmp_path, pre=(
        "import vaf.cli.tui as _tui; _real = _tui.UI.set_app_mode; "
        "_tui.UI.set_app_mode = lambda on: (on and os.kill(os.getpid(), signal.SIGTERM), "
        "_real(on))"))
    assert code == 0 and out == ["MINTED", "ENDED", "DONE"], (code, out)


@_posix
def test_a_real_signal_during_the_mint_ends_its_token(tmp_path):
    """SIGTERM from inside the mint, while the main thread waits for it: the start ends with
    exit 1, the token is ended once, the app never runs. MUTATION: raise while owning - red."""
    code, out, text = _lane(tmp_path, on_mint="os.kill(os.getpid(), signal.SIGTERM)", slow=True)
    assert code == 0 and out == ["MINTED", "ENDED", "EXIT", "1", "DONE"], (code, out)


@_posix
def test_ctrl_c_twice_during_a_slow_mint_never_sweeps_the_store(tmp_path):
    """Two Ctrl+C while the store is slow: no sweep of the session store, the token ended,
    exit 1. MUTATION: give `vaf run`'s handler back before the store's work has ended, or
    install the guard only in `run_tui` - red."""
    code, out, text = _lane(tmp_path, slow=True, on_mint=(
        "os.kill(os.getpid(), signal.SIGINT); os.kill(os.getpid(), signal.SIGINT)"))
    assert "SWEPT" not in out
    assert code == 0 and out == ["MINTED", "ENDED", "EXIT", "1", "DONE"], (code, out)
    # Answered at once, while the store is still slow; said once for both signals.
    assert text.count("Stopping as soon as the sign-in has finished ...") == 1
    # The slow store is not described a second way once the stop was said.
    assert "Signing this terminal in" not in text


@_posix
def test_sighup_twice_during_a_slow_mint_does_not_kill_the_process(tmp_path):
    """MUTATION: restore the default SIGHUP action before the mint's end - red."""
    code, out, text = _lane(tmp_path, slow=True, on_mint=(
        "os.kill(os.getpid(), signal.SIGHUP); os.kill(os.getpid(), signal.SIGHUP)"))
    assert code == 0 and out == ["MINTED", "ENDED", "EXIT", "1", "DONE"], (code, out)


@_posix
def test_a_mint_the_lane_stopped_waiting_for_is_ended_before_it_exits(tmp_path):
    """The store answers after the start gave up and the process is about to exit: the guard
    waits for the worker, which ends the token in its own thread (no new thread at exit).
    MUTATION: drop the guard's wait - red."""
    code, out, text = _child(tmp_path, """
    import asyncio, contextlib, sys
    import vaf.auth.database as database
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.cli.ui import UI
    told, info = [], UI.info
    UI.info = staticmethod(lambda line: (info(line), told.append(line)))     # printed first

    @contextlib.asynccontextmanager
    async def _db(*a, **k):
        yield None
    database.get_auth_db = _db

    async def slow_mint(db):
        while sb.ENDING_NOTE not in told:     # until the exit waits for this work
            await asyncio.sleep(0.005)
        return ("late-token", "row")

    async def undo(db, value):
        print("ENDED", value[0], flush=True)
    with sb.exit_on_signals():
        try:
            sb._run_auth(slow_mint, timeout=0.05, undo=undo)
        except TimeoutError:
            print("TIMEOUT", flush=True)
    sys.exit(1)
    """)
    # Between the two: the line that says what the exit waits for.
    assert out[0] == "TIMEOUT" and out[-2:] == ["ENDED", "late-token"], (code, out)
    assert "Ending" in out


def test_a_signal_while_the_chat_opens_stops_the_wait_and_ends_the_token(store, capsys):
    """The service has not answered the chat yet when the signal comes: the boot stops at
    once, not after the whole wait, and ends the token. MUTATION: ignore `should_stop` in the
    wait (it ends 10 s later, as "did not open") - red."""
    from vaf.cli.tui_app.service_bridge import AttachFailed, boot_service_bridge, exit_on_signals
    store.service.silent.add("load_session")
    store.service.on_send = lambda frame: (frame["type"] == "load_session"
                                           and _handler()(signal.SIGTERM, None))
    with exit_on_signals() as guard:
        with pytest.raises(AttachFailed):
            boot_service_bridge(Recorder(), "vaf", "web_chat-slow-0001", guard=guard)
    assert store.ended == ["tok-1"]
    # Stopped by the signal, not by the wait running out.
    assert "did not open" not in " ".join(capsys.readouterr().out.split())



# ── round 1: what a stopped start leaves behind, and what it says ──────────────────

def test_a_signal_during_the_connection_asks_the_service_for_nothing(store):
    """The signal comes while the connection opens: no new chat is asked for (the service
    would make one), and the token ends. MUTATION: check for the signal only after the new
    chat was asked for - red."""
    from vaf.cli.tui_app.service_bridge import AttachFailed, boot_service_bridge, exit_on_signals
    store.on_connect = lambda: _handler()(signal.SIGTERM, None)
    with exit_on_signals() as guard:
        with pytest.raises(AttachFailed):
            boot_service_bridge(Recorder(), "vaf", None, guard=guard)
    assert store.service.sent == [] and store.ended == ["tok-1"]


def test_a_new_chat_already_made_is_removed_when_the_start_stops(store):
    """The signal comes after the new chat was asked for: its answer is waited for a moment,
    and the chat is removed again (by the service's untouched rule), the token ended.
    MUTATION: drop the removal in the boot's cleanup, or stop without the moment's wait (the
    chat's id stays unknown) - red."""
    from vaf.cli.tui_app.service_bridge import AttachFailed, boot_service_bridge, exit_on_signals
    store.service.on_send = lambda frame: (frame["type"] == "new_session"
                                           and _handler()(signal.SIGTERM, None))
    with exit_on_signals() as guard:
        with pytest.raises(AttachFailed):
            boot_service_bridge(Recorder(), "vaf", None, guard=guard)
    assert {"type": "delete_session", "id": store.service.new_id} in store.service.sent
    assert store.ended == ["tok-1"]


def test_ctrl_c_at_the_password_prompt_says_so(store, monkeypatch, capsys):
    """MUTATION: let the door's interruption leave in silence - red."""
    import vaf.cli.gate as gate
    from vaf.cli.tui_app.service_bridge import AttachFailed, boot_service_bridge, exit_on_signals
    with exit_on_signals() as guard:
        monkeypatch.setattr(gate, "require_admin_password",
                            lambda *a, **k: _handler()(signal.SIGINT, None))
        with pytest.raises(AttachFailed):
            boot_service_bridge(Recorder(), "vaf", None, guard=guard)
    out = capsys.readouterr().out
    assert out.startswith("\n") and "Authentication failed." in out
    assert store.minted == []


def test_a_store_slower_than_the_exit_wait_says_where_to_end_the_sign_in(store, monkeypatch,
                                                                         capsys):
    """The exit wait runs out with the store's work still running: one ending line (the end's
    own wait and the exit wait would each say it), then where the person ends the sign-in
    themselves. MUTATION: say nothing when the time ran out; say the ending line twice -
    red."""
    from vaf.cli.tui_app import service_bridge as sb
    monkeypatch.setattr(sb, "EXIT_WAIT_S", 0.1)
    monkeypatch.setattr(sb, "SLOW_NOTE_S", 0.01)      # the end's own wait says it too
    store.answers_when = lambda: False
    with sb.exit_on_signals():
        with pytest.raises(TimeoutError):
            sb._run_auth(_mint_through_store, timeout=0.2, undo=sb._end_session,
                         slow_note=sb.ENDING_NOTE)
    out = " ".join(capsys.readouterr().out.split())
    assert out.count(sb.ENDING_NOTE) == 1
    assert sb.STAYS_LISTED_NOTE in out


def test_a_store_that_is_down_at_the_quit_says_where_to_end_the_sign_in(store, monkeypatch, capsys):
    """An update is running, so the database refuses at once: the sign-in stays listed, which is
    said, once. MUTATION: write it to the log only - red."""
    from vaf.cli.tui_app import service_bridge as sb
    with sb.exit_on_signals() as guard:
        bridge = sb.boot_service_bridge(Recorder(), "vaf", None, guard=guard)

        def _down(*a, **k):
            raise ConnectionRefusedError("the database is down")
        monkeypatch.setattr("vaf.auth.database.get_auth_db", _down)
        bridge.shutdown()
        bridge.shutdown()
    out = " ".join(capsys.readouterr().out.split())
    assert out.count(sb.STAYS_LISTED_NOTE) == 1 and store.ended == []


def test_the_tokens_end_and_the_exit_wait_share_one_budget(store, monkeypatch):
    """A failed start: the budget starts at the cleanup's first step, and the token's end
    gets only what is left of it, so a slow store holds the terminal `EXIT_WAIT_S` in all.
    MUTATION: give the token's end a fresh `EXIT_WAIT_S` - red."""
    from vaf.cli.tui_app import service_bridge as sb
    store.service.denied.add("web_chat-foreign-0001")
    timeouts = []
    real_run_auth = sb._run_auth

    def _spy(work, *, timeout=30.0, **kw):
        timeouts.append(timeout)
        return real_run_auth(work, timeout=timeout, **kw)
    monkeypatch.setattr(sb, "_run_auth", _spy)
    real_close = store.service.close

    def _slow_close():
        guard.stopping_at -= 7.0               # as if the cleanup's first steps took 7 s
        real_close()
    store.service.close = _slow_close
    with sb.exit_on_signals() as guard:
        with pytest.raises(sb.AttachFailed):
            sb.boot_service_bridge(Recorder(), "vaf", "web_chat-foreign-0001", guard=guard)
    assert store.ended == ["tok-1"]
    assert timeouts[-1] <= sb.EXIT_WAIT_S - 6.9



# ── round 2: a stopped start removes only what it made, and a load stops at once ─────

def test_a_stopped_boot_never_removes_a_chat_it_did_not_create(store, monkeypatch):
    """`--session X`: the chat opened, then the signal, before the boot handed the bridge
    over. The cleanup asks the service to remove nothing: X was not made by this start.
    MUTATION: remove whatever chat is on screen (`_remove_if_untouched` without its check)
    - red."""
    from vaf.cli.tui_app.service_bridge import AttachFailed, boot_service_bridge, exit_on_signals
    chat = "web_chat-loaded-0001"
    store.service.chats[chat] = []                  # empty: the service would remove it
    real_recv = store.service.recv

    def _recv(timeout=None):
        frame = real_recv(timeout)
        if frame and frame.get("type") == "history_update" and frame.get("sessionId") == chat:
            _handler()(signal.SIGTERM, None)        # right after the chat's answer was read
        return frame
    monkeypatch.setattr(store.service, "recv", _recv)
    with exit_on_signals() as guard:
        with pytest.raises(AttachFailed):
            boot_service_bridge(Recorder(), "vaf", chat, guard=guard)
    assert not [f for f in store.service.sent if f["type"] == "delete_session"]
    assert store.ended == ["tok-1"]


def test_a_stopped_load_stops_at_once(store):
    """A load leaves nothing behind, so it gets no grace: the stop does not read on, and the
    chat's answer is left unread. MUTATION: give a load the new chat's grace - red."""
    from vaf.cli.tui_app.service_bridge import AttachFailed, boot_service_bridge, exit_on_signals
    chat = "web_chat-loaded-0001"
    store.service.chats[chat] = [{"role": "user", "content": "hello"}]
    store.service.on_send = lambda frame: (frame["type"] == "load_session"
                                           and _handler()(signal.SIGTERM, None))
    with exit_on_signals() as guard:
        with pytest.raises(AttachFailed):
            boot_service_bridge(Recorder(), "vaf", chat, guard=guard)
    unread = list(store.service._inbox.queue)
    assert any(isinstance(f, dict) and f.get("sessionId") == chat
               and f.get("type") == "history_update" for f in unread)


def test_after_the_stop_line_the_wait_is_not_described_again(store, monkeypatch):
    """A signal recorded before the store turns slow: the stop line, and no "Signing this
    terminal in ..." after it. MUTATION: say the slow line whatever was said - red."""
    from vaf.cli.tui_app import service_bridge as sb
    from vaf.cli.ui import UI
    said = []
    monkeypatch.setattr(UI, "info", staticmethod(lambda m, *a, **k: said.append(m)))
    monkeypatch.setattr(sb, "SLOW_NOTE_S", 0.01)
    store.answers_when = lambda: bool(said)
    with sb.exit_on_signals() as guard:
        guard.owning = True
        _handler()(signal.SIGTERM, None)
        token, _end = sb.mint_token()
        _end()
    assert said[:1] == [sb.STOPPING_NOTE] and "Signing this terminal in ..." not in said
