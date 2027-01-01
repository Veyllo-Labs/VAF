# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A VAF that runs without a window opens one when `vaf tray` asks for it.

`vaf start` and `vaf run --web` start VAF headless, and `vaf tray` then only attached its
dashboard: no window, no word about it. The request goes over the singleton port, the running
process's main thread opens icon and window, and the caller hears what came of it.

The listener, the port's protocol, the main thread's wait and the shared icon-and-window
function are the real ones here; the GUI toolkit (pywebview, pystray) is a stand-in, so no
test opens a window.
"""
import os
import signal
import socket
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from fake_clock import only_on_thread
from vaf.core import instance
from vaf.harness import desktop_window

ROOT = Path(__file__).resolve().parents[1]
_LONG = 20.0
#: The functions the `vaf` fixture replaces, as they are.
_REAL_WINDOW = {n: getattr(desktop_window, n) for n in ("wait_until_shown", "wait_for_window", "show")}


class _Gui:
    """Stands in for the desktop window and pystray: records who does what on which thread."""

    def __init__(self):
        self.window = False
        self.inits, self.shows, self.icons, self.hidden = [], [], [], threading.Event()
        self.visible = threading.Event()
        self.end = threading.Event()
        self.fails = None
        self.why = ("", "")
        self.tries = 0
        self.htmls, self.icon_paths, self.navigated, self.browsers = [], [], [], []

    def init(self, url, title="VAF", html=None):
        self.inits.append(threading.current_thread())
        self.htmls.append(html)
        self.window = True

    def start(self, icon_path=None):
        self.icon_paths.append(icon_path)
        if self.fails:
            self.window = False
            raise self.fails
        self.visible.set()
        self.end.wait(_LONG)
        self.window = False
        self.visible.clear()

    def why_no_window(self):
        self.tries += 1
        return self.why

    def icon(self, *_a):
        gui = self

        class _Icon:
            visible = False

            def run_detached(self):
                gui.icons.append(threading.current_thread())

            def stop(self):
                gui.hidden.set()
        return _Icon()


@pytest.fixture
def vaf(monkeypatch, tmp_path):
    """A headless VAF with its real listener on a free port. `run(client)` is its main thread:
    it runs `client` beside it and then ends VAF."""
    import vaf.tray as tray
    from vaf.harness import desktop_window as dw
    gui = _Gui()
    for name in ("init", "start", "why_no_window"):
        monkeypatch.setattr(dw, name, getattr(gui, name))
    monkeypatch.setattr(dw, "wait_for_window", lambda t: gui.window)
    monkeypatch.setattr(dw, "wait_until_shown", lambda t: gui.visible.wait(t))
    monkeypatch.setattr(dw, "show", lambda: gui.shows.append(1))
    monkeypatch.setattr(dw, "navigate", gui.navigated.append)
    monkeypatch.setattr("webbrowser.open", gui.browsers.append)
    monkeypatch.setattr(tray, "pystray", types.SimpleNamespace(
        Menu=lambda *a: None, MenuItem=lambda *a, **k: None, Icon=gui.icon))
    monkeypatch.setattr(tray, "create_image", lambda state: None)
    monkeypatch.setattr(tray, "check_activity_loop", lambda update: None)
    monkeypatch.setattr(tray, "_wait_for_web_ui", lambda: "http://127.0.0.1:1")
    monkeypatch.setattr(tray, "_tray_startup_log", lambda *a: None)
    monkeypatch.setattr(tray.tray_context, "should_exit", False)
    # Nothing here depends on the machine's speed; the real values have a test of their own.
    for span in ("_FIRST_WORDS_S", "_FIRST_WORDS_OURS_S", "_LAST_WORDS_S", "_LAST_WORDS_OURS_S",
                 "_ANSWERED_S"):
        monkeypatch.setattr(tray, span, _LONG)
    monkeypatch.setattr(tray, "_window_callers", [])
    monkeypatch.setattr(tray, "_window_callers_lock", threading.Lock())
    monkeypatch.setattr(tray, "_window_wanted", threading.Event())
    for name, value in (("_without_window", True), ("_no_more_window", ""),
                        ("_icon", None), ("_icon_state", None), ("_window_working", False),
                        ("_activity_loop_started", False)):
        monkeypatch.setattr(tray, name, value)
    monkeypatch.delenv(instance.OWN_ICON_ENV, raising=False)
    modes = []
    monkeypatch.setattr(instance, "register", modes.append)
    sigint = signal.getsignal(signal.SIGINT)

    srv = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(instance, "TRAY_SINGLETON_PORT", srv.getsockname()[1])
    listener = threading.Thread(target=tray.command_listener, args=(srv,), daemon=True)
    listener.start()

    def run(client):
        came = []

        def _beside():
            try:
                came.append(client())
            except BaseException as e:      # shown by the caller, not lost with the thread
                came.append(e)
            finally:
                tray.tray_context.should_exit = True
                gui.end.set()
        beside = threading.Thread(target=_beside, daemon=True)
        beside.start()
        tray._wait_without_window()
        beside.join(_LONG)
        assert came, "the client never came back"
        if isinstance(came[0], BaseException):
            raise came[0]
        return came[0]

    yield types.SimpleNamespace(tray=tray, gui=gui, modes=modes, run=run)
    tray.tray_context.should_exit = True
    gui.end.set()
    listener.join(_LONG)
    srv.close()
    signal.signal(signal.SIGINT, sigint)


# ── opening it later ───────────────────────────────────────────────────────────


def test_a_request_opens_icon_and_window_on_the_main_thread_once(vaf):
    """MUTATIONS, each red: open the window in the listener's thread; do not record the mode;
    answer before the window is there; open again for the second request."""
    said = vaf.run(lambda: (instance.ask_for_window(), instance.ask_for_window()))
    assert said == (instance.WINDOW_OPENED, instance.WINDOW_SHOWN)
    assert vaf.gui.inits == [threading.main_thread()] == vaf.gui.icons
    assert vaf.gui.shows and vaf.gui.tries == 1
    assert vaf.modes == [instance.MODE_TRAY], "a restart must bring the window back"


def test_both_starts_use_the_one_icon_and_window_function():
    """`vaf tray` and the later window differ in when, not in how. MUTATION: build an icon or a
    window in run_app or _wait_without_window itself - red."""
    import ast
    tree = ast.parse((ROOT / "vaf" / "tray.py").read_bytes())
    functions = {n.name: ast.unparse(n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    for starter in ("run_app", "_wait_without_window"):
        assert functions[starter].count("_run_icon_and_window(") == 1, starter
    for call in ("_dw.init(", "_dw.start(", "pystray.Icon("):
        assert [n for n, code in functions.items() if call in code] == \
            ["_start_icon" if "Icon" in call else "_run_icon_and_window"], call


def test_an_icon_that_cannot_be_made_leaves_the_window(vaf, monkeypatch):
    """The AppIndicator icon asks the session bus for services that may be missing (measured).
    MUTATION: let the icon's error out - the window never opens."""
    def _refused(*a):
        raise OSError("no notification service")
    monkeypatch.setattr(vaf.tray.pystray, "Icon", _refused)
    assert vaf.run(instance.ask_for_window) == instance.WINDOW_OPENED


# ── when it cannot ─────────────────────────────────────────────────────────────


def test_without_a_display_vaf_stays_headless_and_the_caller_hears_it(vaf):
    """MUTATION: open anyway - red."""
    vaf.gui.why = (instance.WINDOW_NO_SCREEN, "it was started without a display")
    assert vaf.run(instance.ask_for_window) == instance.WINDOW_NO_SCREEN
    assert vaf.gui.inits == [] and vaf.gui.icons == [] and vaf.modes == []


def test_a_late_window_that_fails_opens_no_browser_itself(vaf, monkeypatch):
    """Whoever asked hears that there is none and decides: a second tab from VAF would come on top.
    MUTATION: drop the browser=False branch - red."""
    vaf.gui.fails = RuntimeError("no toolkit")
    ended = threading.Event()
    real = vaf.tray._open_window_when_served

    def _seen(browser):
        real(browser)
        ended.set()
    monkeypatch.setattr(vaf.tray, "_open_window_when_served", _seen)
    monkeypatch.setattr(desktop_window, "wait_for_window", lambda t: False)
    assert vaf.run(lambda: (instance.ask_for_window(), ended.wait(_LONG))) == \
        (instance.WINDOW_GONE, True)
    assert vaf.gui.browsers == []


def test_a_gui_that_fails_leaves_vaf_running_headless(vaf):
    """`run` comes back only because the main thread still waits. MUTATIONS: let the error out of
    _wait_without_window; keep the mode at tray; start the toolkit a second time; keep the
    toolkit's SIGINT handler - each red."""
    vaf.gui.fails = RuntimeError("could not load the Qt platform plugin")
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    assert vaf.run(lambda: (instance.ask_for_window(), instance.ask_for_window())) == \
        (instance.WINDOW_GONE,) * 2
    assert len(vaf.gui.inits) == 1
    assert vaf.modes == [instance.MODE_TRAY, instance.MODE_HEADLESS]
    assert vaf.gui.hidden.wait(_LONG), "the icon must go with its window"
    assert signal.getsignal(signal.SIGINT) == vaf.tray._signal_handler


def test_a_window_loop_that_ends_leaves_vaf_running_headless(vaf):
    """When Qt loses its display the loop returns without an error (measured, Qt 6.11).
    MUTATION: take the end of the loop for a quit - red."""
    def _client():
        first = instance.ask_for_window()
        vaf.gui.end.set()
        assert vaf.gui.hidden.wait(_LONG)
        return first, instance.ask_for_window()
    assert vaf.run(_client) == (instance.WINDOW_OPENED, instance.WINDOW_GONE)
    assert vaf.modes == [instance.MODE_TRAY, instance.MODE_HEADLESS]


def test_a_headless_vaf_is_known_as_one_before_anybody_can_ask(started, monkeypatch):
    """A request can arrive before the main thread waits for one, and must not wait for a window
    nobody opens. MUTATION: set it after the listener started - red."""
    monkeypatch.setattr(started.tray, "_without_window", False)
    known = []
    monkeypatch.setattr(started.tray, "command_listener",
                        lambda s: known.append(started.tray._without_window))
    monkeypatch.setattr(started.tray, "threading", types.SimpleNamespace(
        Thread=lambda target, args=(), daemon=None: types.SimpleNamespace(
            start=lambda: target(*args))))
    monkeypatch.setattr(started.tray.tray_context, "should_exit", True)
    started.tray.run_headless()
    assert known == [True] and started.modes == [instance.MODE_HEADLESS]


def test_a_vaf_of_the_menu_bar_app_gets_no_second_icon(vaf, monkeypatch):
    """MUTATION: drop the check - red."""
    monkeypatch.setenv(instance.OWN_ICON_ENV, "1")
    assert vaf.run(instance.ask_for_window) == instance.WINDOW_OWN_ICON
    assert vaf.gui.icons == [] and vaf.gui.inits == [] and vaf.gui.tries == 0


def test_only_the_menu_bar_app_marks_itself(monkeypatch, tmp_path):
    """The app sets both variables, `vaf start` only the headless one. MUTATION: rename the
    variable on either side, or set it in start_instance - red."""
    import vaf.cli.cmd.service as service
    swift = (ROOT / "scripts" / "macos" / "VAFTray.swift").read_text(encoding="utf-8")
    assert f'env["{instance.OWN_ICON_ENV}"] = "1"' in swift
    assert f'env["{instance.HEADLESS_ENV}"] = "1"' in swift
    envs = []
    monkeypatch.delenv(instance.OWN_ICON_ENV, raising=False)
    monkeypatch.setattr(service, "_log_file", lambda: tmp_path / "vaf_run.log")
    monkeypatch.setattr(service, "_pid_file", lambda: tmp_path / "service.pid")
    monkeypatch.setattr(service.subprocess, "Popen",
                        lambda argv, **kw: envs.append(kw["env"]) or types.SimpleNamespace(pid=1))
    service.start_instance(instance.MODE_HEADLESS)
    assert envs[0][instance.HEADLESS_ENV] == "1" and instance.OWN_ICON_ENV not in envs[0]


# ── who may ask ────────────────────────────────────────────────────────────────


def test_another_account_cannot_open_a_window_in_a_headless_vaf(vaf, monkeypatch):
    """Every account of the computer reaches the port. MUTATION: drop the account check - red."""
    monkeypatch.setattr(instance, "asked_by_this_account", lambda conn: False)
    assert vaf.run(instance.ask_for_window) == instance.WINDOW_OTHER_ACCOUNT
    assert vaf.gui.inits == [] and vaf.gui.tries == 0


def _bounded(tray, times, answer):
    """Ask that often, `answer` each time; the most workers there were and the most of these
    connections that VAF had open at once."""
    taken, real = [], tray._first_words
    tray._first_words = lambda conn: taken.append(conn) or real(conn)
    most = [0, 0]
    try:
        for _ in range(times):
            assert instance.ask_for_window() == answer
            now = (sum(t.name == "WindowWorker" for t in threading.enumerate()),
                   sum(c.fileno() != -1 for c in taken))
            most = [max(pair) for pair in zip(most, now)]
    finally:
        tray._first_words = real
    assert len(taken) >= times
    return most


@pytest.mark.parametrize("phase", ["without a window", "the window is starting", "failed"])
def test_a_stranger_never_gets_a_waiting_thread(vaf, monkeypatch, phase):
    """In no phase, a normal start included: with one thread and one socket for each request a
    stranger used up VAF's open files (measured). MUTATIONS: judge the account only while VAF
    has no window; let strangers wait too - red."""
    monkeypatch.setattr(instance, "asked_by_this_account", lambda conn: False)
    monkeypatch.setattr(vaf.tray, "_without_window", phase == "without a window")
    if phase == "failed":
        monkeypatch.setattr(vaf.tray, "_no_more_window", instance.WINDOW_GONE)
    most = vaf.run(lambda: _bounded(vaf.tray, 40, instance.WINDOW_OTHER_ACCOUNT))
    assert most[0] == 0 and most[1] <= 1 and vaf.gui.tries == 0


def test_a_stranger_brings_a_window_that_exists_to_the_front(vaf, monkeypatch):
    """As before, and by the one worker. MUTATION: turn strangers away here too - red."""
    monkeypatch.setattr(vaf.tray, "_without_window", False)
    monkeypatch.setattr(instance, "asked_by_this_account", lambda conn: False)
    shown = threading.Event()
    monkeypatch.setattr(desktop_window, "show", shown.set)
    vaf.gui.window = True
    vaf.gui.visible.set()
    said, came = vaf.run(lambda: (instance.ask_for_window(), shown.wait(_LONG)))
    assert said == instance.WINDOW_SHOWN and came


@pytest.mark.parametrize("without", [True, False])
def test_many_callers_share_one_try_and_a_few_places(vaf, monkeypatch, without):
    """While the toolkit loads, or the window of a normal start: one worker, eight who wait, and an
    answer at once for the rest. MUTATIONS: a thread for each; no limit; a try for each - red."""
    monkeypatch.setattr(vaf.tray, "_without_window", without)
    inside, go_on = threading.Event(), threading.Event()

    def _slow():
        vaf.gui.tries += 1
        inside.set()
        go_on.wait(_LONG)
        return instance.WINDOW_NO_SCREEN, "none"
    monkeypatch.setattr(desktop_window, "why_no_window", _slow)

    def _starting(t):
        inside.set()
        return go_on.wait(_LONG)
    if not without:
        monkeypatch.setattr(desktop_window, "wait_until_shown", _starting)

    def _client():
        waiting = []
        for _ in range(vaf.tray._WINDOW_CALLERS_MAX):
            c = socket.create_connection(("127.0.0.1", instance.TRAY_SINGLETON_PORT), timeout=5)
            c.sendall(b"ACTIVATE")
            c.settimeout(_LONG)
            assert c.recv(100) == b"wait\n"
            waiting.append(c)
        assert inside.wait(_LONG)
        try:
            most = _bounded(vaf.tray, 30, instance.WINDOW_SLOW)
        finally:
            go_on.set()
        heard = []
        for c in waiting:
            heard.append(c.recv(100))
            c.close()
        return most, heard
    most, heard = vaf.run(_client)
    assert most[0] == 1 and most[1] <= 1
    word = instance.WINDOW_NO_SCREEN if without else instance.WINDOW_SHOWN
    assert heard == [word.encode() + b"\n"] * 8
    assert vaf.gui.tries == int(without) and len(vaf.gui.shows) == int(not without)


def test_an_error_in_the_worker_answers_those_who_wait_and_ends_with_it(vaf, monkeypatch):
    """With the worker's mark left behind, every later request would wait for nobody. MUTATIONS:
    keep the mark; leave those who wait without an answer; say nothing in the log - red."""
    logged, broken, real = [], [1], vaf.tray._answer
    monkeypatch.setattr(vaf.tray, "log", lambda who, what: logged.append(what))
    monkeypatch.setattr(vaf.tray, "_without_window", False)
    vaf.gui.window = True
    vaf.gui.visible.set()

    def _breaks_once(callers, outcome):
        if broken:
            broken.clear()
            raise RuntimeError("it broke")
        real(callers, outcome)
    monkeypatch.setattr(vaf.tray, "_answer", _breaks_once)
    assert vaf.run(lambda: (instance.ask_for_window(), instance.ask_for_window())) == \
        (instance.WINDOW_FAILED, instance.WINDOW_SHOWN)
    assert [w for w in logged if "it broke" in w]


def test_a_window_hidden_by_closing_comes_back(vaf, monkeypatch):
    """Closing hides it, and pywebview's `shown` stays set from the first time on (every backend
    only sets it), so the request finds it. MUTATION: wait for a window that is visible right
    now - it would wait 25 seconds for a hidden one."""
    from vaf.harness import desktop_window as dw
    did = []
    window = types.SimpleNamespace(
        events=types.SimpleNamespace(shown=threading.Event()),
        hide=lambda: did.append("hidden"), show=lambda: did.append("shown"),
        move_to_front=lambda: did.append("in front"))
    window.events.shown.set()
    for name in ("wait_until_shown", "wait_for_window", "show"):
        monkeypatch.setattr(dw, name, _REAL_WINDOW[name])
    monkeypatch.setattr(dw, "_window", window)
    monkeypatch.setattr(vaf.tray, "_without_window", False)
    assert dw._on_closing() is False
    assert vaf.run(instance.ask_for_window) == instance.WINDOW_SHOWN
    assert did == ["hidden", "shown", "in front"]


def test_nothing_is_shown_before_the_window_is_there(vaf, monkeypatch):
    """A window that takes longer than the wait is not in front yet, and the caller then opens the
    browser. MUTATION: say shown without looking - red."""
    monkeypatch.setattr(vaf.tray, "_without_window", False)
    monkeypatch.setattr(vaf.tray, "_WINDOW_OPEN_S", 0.2)
    vaf.gui.window = True       # created, and not on the screen
    assert vaf.run(instance.ask_for_window) == instance.WINDOW_SLOW
    assert vaf.gui.shows == []


@pytest.mark.parametrize("sent", [
    b"GET /ACTIVATE HTTP/1.1\r\nHost: 127.0.0.1:8002\r\n\r\n",
    b"POST / HTTP/1.1\r\nContent-Length: 8\r\n\r\nACTIVATE",
    b"ACTIVATE / HTTP/1.1\r\nHost: 127.0.0.1:8002\r\n\r\n",
    b"ACTIVATE DISPLAY=:7 /bin/sh",
    b"\x16\x03\x01ACTIVATE",
    b"activate",
])
def test_only_the_bare_word_is_a_request(vaf, sent):
    """A web page in the person's browser reaches the port with the person's account, so the
    account check alone lets it in. MUTATIONS: look for the word anywhere; take what begins with
    it - red."""
    def _client():
        with socket.create_connection(("127.0.0.1", instance.TRAY_SINGLETON_PORT), timeout=5) as c:
            c.sendall(sent)
            c.settimeout(_LONG)
            try:
                return c.recv(100)
            except ConnectionError:
                return b""
    assert vaf.run(_client) == b""
    assert vaf.gui.inits == [] and vaf.gui.shows == [] and vaf.gui.tries == 0


def test_the_words_on_the_wire(vaf):
    """Another version reads them. MUTATION: rename one - red."""
    def _client():
        with socket.create_connection(("127.0.0.1", instance.TRAY_SINGLETON_PORT), timeout=5) as c:
            c.sendall(b"ACTIVATE")
            c.settimeout(_LONG)
            heard = b""
            while heard.count(b"\n") < 2 and (part := c.recv(100)):
                heard += part
        return heard
    assert vaf.run(_client) == b"wait\nopened\n"


@pytest.mark.parametrize("system", [sys.platform, "darwin"])
def test_the_caller_is_found_by_its_own_end_of_the_connection(monkeypatch, system):
    """On Linux in the kernel's socket table, elsewhere through psutil. MUTATION: answer True for
    any process - red."""
    if system == "darwin" and sys.platform == "win32":
        pytest.skip("Windows reads the table through psutil already")
    import psutil
    with socket.create_server(("127.0.0.1", 0)) as srv:
        with socket.create_connection(srv.getsockname(), timeout=5) as caller:
            conn, _ = srv.accept()
            with conn:
                assert instance.asked_by_this_account(conn) is True
                monkeypatch.setattr(sys, "platform", system)
                assert instance.asked_by_this_account(conn) is True
                with monkeypatch.context() as other:
                    other.setattr(instance, "_same_account", lambda proc: False)
                    if hasattr(os, "geteuid"):
                        mine = os.geteuid()
                        other.setattr(os, "geteuid", lambda: mine + 1, raising=False)
                    assert instance.asked_by_this_account(conn) is False

                def _denied(kind="tcp"):
                    raise psutil.AccessDenied()
                with monkeypatch.context() as mac:      # macOS without root
                    mac.setattr(psutil, "net_connections", _denied)
                    mac.setattr(psutil, "process_iter", lambda: [psutil.Process()])
                    assert instance.asked_by_this_account(conn) is True
                caller.close()
                if system == "linux":       # a closed socket is listed as user 0's
                    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
                    assert instance.asked_by_this_account(conn) is False
        with socket.socket() as unconnected:
            assert instance.asked_by_this_account(unconnected) is False


@pytest.mark.skipif(sys.platform != "linux", reason="127.0.0.2 is there without setup on Linux only")
@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_the_services_own_end_does_not_vouch_for_the_caller(monkeypatch, system):
    """A caller on 127.0.0.2 with VAF's own port makes the two ends differ in their addresses
    alone, and this side's end always is this account's. The caller's end is taken out of the
    tables here, as another account's would not match. MUTATIONS: compare the ports alone; swap
    the ends - red."""
    import psutil
    with socket.create_server(("127.0.0.1", 0)) as srv:
        here = srv.getsockname()
        with socket.socket() as caller:
            caller.bind(("127.0.0.2", here[1]))
            caller.connect(here)
            conn, peer = srv.accept()
            with conn:
                assert peer == ("127.0.0.2", here[1])
                assert instance._socket_owner(peer, here) == os.geteuid()
                monkeypatch.setattr(sys, "platform", system)
                assert instance.asked_by_this_account(conn) is True
                rows = [c for c in psutil.net_connections(kind="tcp")
                        if not (c.laddr and tuple(c.laddr) == peer)]
                monkeypatch.setattr(psutil, "net_connections", lambda kind="tcp": rows)
                table = [line for line in open("/proc/net/tcp", encoding="ascii")
                         if not line.split()[1].startswith("0200007F")]
                import builtins
                import io
                real = builtins.open
                monkeypatch.setattr(builtins, "open", lambda f, *a, **k: io.StringIO(
                    "".join(table)) if f == "/proc/net/tcp" else real(f, *a, **k))
                assert instance.asked_by_this_account(conn) is False


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="the kernel table is Linux's")
def test_the_owner_of_a_socket_by_the_whole_address(monkeypatch):
    """`_socket_owner` against a plain reading of the same table: 400 tables of near misses
    (seeded). MUTATION: leave out one of the addresses, or the state - red."""
    import builtins
    import io
    import random
    import struct
    rnd = random.Random(870)
    hosts, ports = ["127.0.0.1", "127.0.0.2", "10.0.0.5"], [8002, 40000, 8002 * 2]

    def _hex(a):
        return "%08X:%04X" % (struct.unpack("=I", socket.inet_aton(a[0]))[0], a[1])
    found = 0
    for _ in range(400):
        def _end():
            return rnd.choice(hosts), rnd.choice(ports)
        rows = [(_end(), _end(), rnd.choice(["01", "05", "06"]), rnd.randrange(1, 9))
                for _ in range(rnd.randrange(12))]
        local, remote = _end(), _end()
        text = "  sl  local_address rem_address st\n" + "".join(
            f"  {i}: {_hex(a)} {_hex(b)} {st} 0:0 00:0 0 {uid} 0 1\n"
            for i, (a, b, st, uid) in enumerate(rows))
        with monkeypatch.context() as m:
            m.setattr(builtins, "open", lambda *a, **k: io.StringIO(text))
            got = instance._socket_owner(local, remote)
        want = next((u for a, b, st, u in rows if (a, b, st) == (local, remote, "01")), None)
        assert got == want, (rows, local, remote)
        found += want is not None
    assert found > 5


@pytest.mark.skipif(sys.platform == "win32", reason="Windows binds over TIME_WAIT")
@pytest.mark.parametrize("stays", [False, True])
def test_a_request_leaves_the_port_free_for_the_next_start(monkeypatch, stays):
    """check_singleton() binds without SO_REUSEADDR, so a connection this side closed first would
    refuse a restart for a minute. MUTATIONS: close without waiting for the caller; close a
    caller that stays without the reset - red."""
    import vaf.tray as tray
    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    caller = socket.create_connection(("127.0.0.1", port), timeout=5)
    conn, _ = srv.accept()
    hanging = threading.Thread(target=tray._hang_up, args=(conn, 0.2), daemon=True)
    hanging.start()
    if not stays:
        caller.close()
    hanging.join(_LONG)
    caller.close()
    srv.close()
    # The last packets of a close may still be under way when close() returns, so the port gets a
    # moment. TIME_WAIT lasts at least half a minute and stays red.
    deadline = time.monotonic() + 5
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as again:
            try:
                again.bind(("127.0.0.1", port))
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
        time.sleep(0.05)


def test_the_listener_outlives_every_error_but_its_own_end(monkeypatch):
    """A silent connection is cut off, a stranger's at once, and "too many open files" passes; only
    the closed listening socket ends the thread. MUTATIONS: wait for the silent one to hang up;
    give a stranger time too; end on any error; do not pause after one; change a span - red. The
    sockets and the sleep are stand-ins, so the machine's speed does not matter."""
    import errno

    import vaf.tray as tray
    assert (tray._FIRST_WORDS_S, tray._FIRST_WORDS_OURS_S, tray._LAST_WORDS_S,
            tray._LAST_WORDS_OURS_S, tray._ANSWERED_S) == (0.02, 0.3, 0.02, 0.2, 1.0)
    did, closed = [], []
    conn = types.SimpleNamespace(
        settimeout=did.append, setsockopt=lambda *a: did.append("reset"),
        close=lambda: did.append("closed"), recv=lambda n: (_ for _ in ()).throw(TimeoutError()))
    answers = [OSError(errno.EMFILE, "Too many open files")] * 2 + [(conn, None)] * 2

    def _accept():
        if not answers:
            closed.append(1)
            raise OSError(errno.EBADF, "closed")
        answer = answers.pop(0)
        if isinstance(answer, OSError):
            raise answer
        return answer
    monkeypatch.setattr("time.sleep", only_on_thread(lambda s: did.append(("pause", s))))
    monkeypatch.setattr(tray, "log", lambda who, what: did.append("logged") if "error" in what else None)
    monkeypatch.setattr(tray.tray_context, "should_exit", False)
    ours = iter([False, True])
    monkeypatch.setattr(instance, "asked_by_this_account", lambda c: next(ours))
    tray.command_listener(types.SimpleNamespace(
        settimeout=lambda s: None, accept=_accept, fileno=lambda: -1 if closed else 7))
    cut_off = [0, "reset", "closed"]
    assert did == ["logged", ("pause", 0.5), ("pause", 0.5), 0.02, *cut_off, 0.02, 0.3, *cut_off]


def test_a_stranger_is_given_a_moment_to_read_the_answer(monkeypatch):
    """MUTATION: give a stranger as long as a caller of this account - red."""
    import vaf.tray as tray
    waits = []
    monkeypatch.setattr(tray, "_hang_up", lambda conn, wait_s: waits.append(wait_s))
    monkeypatch.setattr(tray, "_tell", lambda conn, word: waits.append(word))
    monkeypatch.setattr(tray, "_have_the_window_shown", lambda conn=None: conn is None)
    monkeypatch.setattr(desktop_window, "wait_until_shown", lambda t: there)
    for ours, there in ((False, False), (False, True), (True, True)):
        monkeypatch.setattr(instance, "asked_by_this_account", lambda conn: ours)
        tray._take_request("conn", b"ACTIVATE")
    assert waits == ["other-account", 0.02, "shown", 0.02, "wait", "slow", 0.2]


def test_the_port_has_room_for_idle_connections(monkeypatch):
    """Others learn that VAF runs by connecting, and with a queue of five a few idle connections
    made it look stopped. MUTATION: a queue of five again - red."""
    import vaf.tray as tray
    queues = []
    port = types.SimpleNamespace(bind=lambda address: None, listen=queues.append)
    monkeypatch.setattr(tray, "socket", types.SimpleNamespace(
        socket=lambda *a: port, AF_INET=0, SOCK_STREAM=0, error=OSError))
    assert tray.check_singleton() is port and queues == [64]


# ── a VAF of another version at the other end ──────────────────────────────────


@pytest.mark.parametrize("silent", [False, True])
def test_a_service_without_an_answer_does_not_hold_the_caller(monkeypatch, silent):
    """An older VAF reads the request and closes; something else may keep the connection open.
    MUTATION: wait without a limit for the first word - the silent one never comes back."""
    if silent:
        monkeypatch.setattr(instance, "WINDOW_ACK_S", 0.3)
    done, got = threading.Event(), []
    with socket.create_server(("127.0.0.1", 0)) as srv:
        monkeypatch.setattr(instance, "TRAY_SINGLETON_PORT", srv.getsockname()[1])

        def _old_service():
            conn, _ = srv.accept()
            with conn:
                got.append(conn.recv(1024))
                if silent:
                    done.wait(_LONG)
        t = threading.Thread(target=_old_service, daemon=True)
        t.start()
        asked = threading.Thread(target=lambda: got.append(instance.ask_for_window()), daemon=True)
        asked.start()
        asked.join(_LONG)
        assert not asked.is_alive(), "the caller hangs on a service that never answers"
        done.set()
        t.join(_LONG)
    assert got == [b"ACTIVATE", instance.WINDOW_NO_ANSWER if silent else ""]


def test_a_vaf_that_is_gone_is_no_window_in_front(monkeypatch):
    """MUTATION: treat a failed connection as an older VAF's silence - `vaf tray` then says that
    the window is in front."""
    with socket.create_server(("127.0.0.1", 0)) as srv:
        monkeypatch.setattr(instance, "TRAY_SINGLETON_PORT", srv.getsockname()[1])
    from vaf.cli.cmd import service
    there, said = service.show_window(instance.Instance(pid=1, mode="tray"))
    assert there is False and "did not answer" in said


def test_an_older_caller_that_hangs_up_still_gets_its_window(vaf, monkeypatch):
    """It sends the word and closes. That brings a window that exists to the front, as before.
    MUTATION: let the failed answer stop the request - red."""
    shown = threading.Event()

    def _client():
        assert instance.ask_for_window() == instance.WINDOW_OPENED
        # Until the worker has hung up on that first caller, the window it just opened counts as
        # the answer to a caller that is gone.
        until = time.monotonic() + _LONG
        while vaf.tray._window_working and time.monotonic() < until:
            time.sleep(0.01)
        vaf.gui.shows.clear()
        monkeypatch.setattr(desktop_window, "show", shown.set)
        with socket.create_connection(("127.0.0.1", instance.TRAY_SINGLETON_PORT), timeout=5) as c:
            c.sendall(b"ACTIVATE")
        return shown.wait(_LONG)
    assert vaf.run(_client) is True


# ── what the callers do with it ────────────────────────────────────────────────


def test_every_outcome_has_its_sentence(monkeypatch, capsys):
    """Without a window it names the address, and where only a new start helps, what that ends.
    MUTATIONS: leave out a word, the address, the warning, or the line said while waiting - red."""
    from vaf.cli.cmd import service
    windows = {instance.WINDOW_SHOWN, instance.WINDOW_OPENED}
    for answer in instance._WINDOW_OUTCOMES | {"", instance.WINDOW_NO_ANSWER}:
        monkeypatch.setattr(instance, "ask_for_window", lambda: answer)
        there, said = service.show_window(instance.Instance(pid=1, mode="headless"))
        assert "Asking VAF for its window" in capsys.readouterr().out
        assert there is (answer in windows), answer
        assert ("http://localhost:" in said) is not there, said
        assert ("vaf stop" in said) == ("ends replies" in said), said
        assert "headless" not in said and "service" not in said, said
    monkeypatch.setattr(instance, "ask_for_window", lambda: "")
    assert service.show_window(instance.Instance(pid=1, mode="tray"))[0] is True


@pytest.fixture
def join(monkeypatch):
    """`vaf tray` beside a VAF that holds the port, up to the dashboard or the browser."""
    import vaf.cli.cmd.top as top
    import vaf.main as main_mod
    from vaf.cli.cmd import service
    did = []
    state = types.SimpleNamespace(did=did, main=main_mod, service=service, there=True,
                                  running=instance.Instance(pid=4242, mode="headless"))
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: True)
    monkeypatch.setattr(instance, "find_service", lambda: state.running)
    monkeypatch.setattr(service, "show_window",
                        lambda r: did.append(("ask", r.pid)) or (state.there, "it says"))
    monkeypatch.setattr(top, "cmd_top", lambda **kw: did.append(("top", kw["notice"])))
    monkeypatch.setattr("webbrowser.open", lambda url: did.append(("browser", url)))
    monkeypatch.setitem(sys.modules, "vaf.tray", None)      # an import of the tray fails
    monkeypatch.delenv(instance.HEADLESS_ENV, raising=False)
    monkeypatch.delenv("VAF_LOG_TO_JOURNAL", raising=False)
    monkeypatch.setattr(main_mod.os, "isatty", lambda fd: False)
    return state


def test_a_second_start_opens_the_browser_only_without_a_window(join, monkeypatch, capsys):
    """And imports no tray: that arranges for the end of a VAF, whoever started it. MUTATIONS:
    always open the browser; never; ask or browse to what is no VAF of ours - red."""
    join.main.tray_command()
    assert join.did == [("ask", 4242)]
    assert "it says" in capsys.readouterr().out
    join.there = False
    join.main.tray_command()
    assert join.did[1] == ("ask", 4242) and join.did[2][0] == "browser" and len(join.did) == 3
    join.running = None
    join.main.tray_command()
    assert len(join.did) == 3
    assert "is taken by another program" in capsys.readouterr().out.replace("\n", " ")


def test_a_second_headless_start_shows_nothing(join, monkeypatch):
    """Nobody who starts VAF without a window asks to see it. MUTATION: ask all the same - red."""
    monkeypatch.setenv(instance.HEADLESS_ENV, "1")
    join.main.tray_command()
    assert join.did == []


def test_the_terminal_asks_for_the_window_and_still_opens_the_dashboard(join):
    """What the dashboard covers, it says itself. MUTATIONS: attach without asking; ask and leave
    the dashboard out; drop the notice or its Ctrl+C - red."""
    join.main._run_tray_with_dashboard()
    join.there = False
    join.main._run_tray_with_dashboard()
    keeps = "Ctrl+C closes this view; VAF keeps running."
    assert join.did == [("ask", 4242), ("top", keeps), ("ask", 4242), ("top", "it says\n" + keeps)]


def test_ctrl_c_reaches_the_dashboard_and_the_wait(join, monkeypatch, capsys):
    """The handler another command's module sets ended the process at once (measured: "The
    dashboard failed", and VAF was not stopped). A real Ctrl+C, through the command. MUTATION: keep
    that handler - red."""
    import vaf.cli.cmd.run as run_cmd
    import vaf.cli.cmd.top as top
    before = signal.getsignal(signal.SIGINT)
    stopped = []

    def _dashboard(**kw):
        try:
            signal.raise_signal(signal.SIGINT)
        except KeyboardInterrupt:
            pass
    monkeypatch.setattr(join.main.os, "isatty", lambda fd: True)
    monkeypatch.setattr(top, "cmd_top", _dashboard)
    monkeypatch.setattr(run_cmd, "_cleanup_before_exit", lambda: None)
    monkeypatch.setattr(join.main.subprocess, "Popen", lambda *a, **k: types.SimpleNamespace(pid=77))
    monkeypatch.setattr(join.main, "_await_spawned_tray", lambda p, log: instance.Instance(77, "tray"))
    monkeypatch.setattr(join.main, "_reconcile_pid_file", lambda p, started: None)
    monkeypatch.setattr(join.main, "_stop_spawned_tray", stopped.append)
    monkeypatch.setattr(join.service, "_pid_file", lambda: Path(os.devnull))
    monkeypatch.setattr(instance, "port_held_by_another", lambda: False)
    try:
        signal.signal(signal.SIGINT, run_cmd.signal_handler)
        join.running = None
        join.main.tray_command()
        assert len(stopped) == 1, "leaving the dashboard stops the VAF it started"
        signal.signal(signal.SIGINT, run_cmd.signal_handler)
        join.running = instance.Instance(pid=4242, mode="headless")
        monkeypatch.setattr(join.service, "show_window",
                            lambda running: signal.raise_signal(signal.SIGINT))
        join.main.tray_command()
        assert "VAF keeps running." in capsys.readouterr().out
    except SystemExit:
        pytest.fail("Ctrl+C ended the process at once")
    finally:
        signal.signal(signal.SIGINT, before)


def test_ctrl_c_while_waiting_says_that_vaf_runs_on(join, monkeypatch, capsys):
    """MUTATION: let it out - red."""
    def _ctrl_c(running):
        raise KeyboardInterrupt
    monkeypatch.setattr(join.service, "show_window", _ctrl_c)
    try:
        join.main._run_tray_with_dashboard()
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C ends in a bare abort")
    assert join.did == [] and "VAF keeps running." in capsys.readouterr().out


def test_a_start_that_loses_the_port_takes_back_the_end_of_a_vaf(monkeypatch):
    """Two starts at once: the slower one has imported the tray, whose exit and signal handlers
    stop the model server and the services, now the other VAF's. MUTATIONS: keep the exit
    handler; keep a signal handler; look at the port after the log and the observer - red."""
    import vaf.tray as tray
    from vaf.cli.cmd import service
    before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    did, joined = [], []
    monkeypatch.setattr(tray.atexit, "unregister", did.append)
    monkeypatch.setattr(service, "join_running", lambda: joined.append(1))
    monkeypatch.setattr(tray, "_tray_startup_log", lambda *a: None)
    for name in ("clear_log", "_seed_network_config", "_config_file_poll_loop"):
        monkeypatch.setattr(tray, name, lambda *a, n=name: did.append(n))
    monkeypatch.setattr(tray.Config, "add_observer", staticmethod(lambda *a: did.append("observer")))
    busy = socket.create_server(("127.0.0.1", 0))

    class _Taken(socket.socket):
        def bind(self, address):
            super().bind(busy.getsockname())
    monkeypatch.setattr(tray, "socket", types.SimpleNamespace(
        socket=_Taken, AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM, error=OSError))
    try:
        for start in (tray.run_app, tray.run_headless):
            did.clear()
            for s in before:
                signal.signal(s, tray._signal_handler)
            start()
            assert did == [tray._atexit_stop_server], start
            assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
            assert signal.getsignal(signal.SIGINT) == signal.default_int_handler
        assert joined == [1], "only a start with a window asks for it"
    finally:
        busy.close()
        for s, handler in before.items():
            signal.signal(s, handler)


def test_the_dashboard_shows_the_notice(monkeypatch):
    """MUTATION: drop the notice from the view - red."""
    import io

    import vaf.cli.cmd.top as top
    import vaf.core.system_stats as stats
    from rich.console import Console
    from rich.text import Text
    out = io.StringIO()
    monkeypatch.setattr(top.UI, "console", Console(file=out, force_terminal=True, width=100))
    monkeypatch.setattr(top, "_service_pid", lambda: None)
    monkeypatch.setattr(top, "_build_view", lambda snap, services: Text("VIEW"))
    monkeypatch.setattr(top, "_ServicesPoller", lambda: types.SimpleNamespace(
        start=lambda: None, stop=lambda: None, latest=None))
    monkeypatch.setattr(stats, "collect_snapshot", lambda **kw: {"service": 1})

    def _ctrl_c(_s):
        raise KeyboardInterrupt
    monkeypatch.setattr(top.time, "sleep", only_on_thread(_ctrl_c))
    top.cmd_top(interval=2.0, once=False, logs=False, notice="VAF keeps running")
    placeholder, view = out.getvalue().rsplit("Ctrl+C exits the dashboard.", 1)
    assert "VAF keeps running" in placeholder
    assert "VAF keeps running" in view.split("VIEW")[0]


# ── bringing it back ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("system,display,mode", [
    ("Linux", "", "headless"),
    ("Linux", "localhost:10.0", "headless"),
    ("Linux", ":7", "tray"),
    ("Darwin", "", "tray"),
    ("Windows", "", "tray"),
])
def test_a_restart_without_a_screen_keeps_vaf_up(monkeypatch, tmp_path, capsys, system, display,
                                                 mode):
    """`vaf restart` over SSH: a VAF with a window ends at once without a display (measured), so it
    comes back without one, and says so. MUTATION: relaunch in the recorded mode - red."""
    from vaf.cli.cmd import service
    from vaf.harness import display_platform
    started = []
    monkeypatch.setattr(service.platform, "system", lambda: system)
    monkeypatch.setattr(display_platform, "_x_socket_available", lambda d: True)
    monkeypatch.setenv("DISPLAY", display)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(service, "_is_server_mode", lambda: False)
    monkeypatch.setattr(service, "stop_instance", lambda: instance.Instance(pid=9, mode="tray"))
    monkeypatch.setattr(service, "start_instance", lambda m, **kw: started.append(m) or 10)
    service.cmd_restart()
    out = " ".join(capsys.readouterr().out.split())
    assert started == [mode] and f"(PID 10, {mode})" in out
    assert ("starts without its window" in out) == (mode == "headless")


# ── whether this process can open one ──────────────────────────────────────────


@pytest.fixture
def toolkit(monkeypatch):
    """why_no_window() on Linux with pywebview there; its child process is a stand-in."""
    import importlib.util
    import subprocess

    from vaf.harness import desktop_window as dw
    started = []
    from vaf.harness import display_platform
    child = types.SimpleNamespace(returncode=0, stderr=b"")
    monkeypatch.setattr(display_platform, "_x_socket_available", lambda d: d != ":99")

    def _run(argv, **kw):
        started.append((argv, kw))
        return child
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "run", _run)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    return dw, started, child, monkeypatch


def test_the_toolkit_is_tried_in_a_process_of_its_own(toolkit):
    """Qt aborts the process it cannot start in (measured, exit code 134), so the service never
    loads it to find out. MUTATIONS: say yes without trying; ignore the exit code - red."""
    dw, started, child, monkeypatch = toolkit
    monkeypatch.setenv("DISPLAY", ":7")
    assert dw.why_no_window() == ("", "")
    argv, kw = started[0]
    assert argv[:2] == [sys.executable, "-c"] and kw["timeout"] == dw.TRY_TIMEOUT_S
    for code, word in ((-6, instance.WINDOW_FAILED), (3, instance.WINDOW_NO_SCREEN),
                       (4, instance.WINDOW_NOT_INSTALLED)):
        child.returncode, child.stderr = code, b"could not connect to display :7"
        got, why = dw.why_no_window()
        assert got == word and "could not connect to display :7" in why
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert dw.why_no_window()[0] == instance.WINDOW_FAILED, "nothing to try it with: not tried here"


@pytest.mark.parametrize("webview,code", [
    ("def initialize(): return type('m', (), {'__name__': 'webview.platforms.qt'})", 0),
    ("def initialize(): raise RuntimeError('You must have either QT or GTK')", 4),
])
def test_the_try_itself(tmp_path, webview, code):
    """The child's program with a stand-in for pywebview. MUTATION: let the error out (exit code 1,
    which says nothing) - red."""
    import subprocess

    from vaf.harness import desktop_window as dw
    if sys.platform == "darwin":
        pytest.skip("macOS asks Quartz")
    (tmp_path / "webview").mkdir()
    (tmp_path / "webview" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "webview" / "guilib.py").write_text(webview, encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", dw._TRY_THE_TOOLKIT], cwd=tmp_path,
                          env={**os.environ, "PYTHONPATH": str(tmp_path)}, timeout=60)
    assert done.returncode == code


def test_a_child_that_hangs_means_no_window(toolkit):
    import subprocess
    dw, _started, _child, monkeypatch = toolkit
    monkeypatch.setenv("DISPLAY", ":7")

    def _hangs(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    monkeypatch.setattr(subprocess, "run", _hangs)
    word, why = dw.why_no_window()
    assert word == instance.WINDOW_FAILED and "timed out" in why


@pytest.mark.parametrize("env,usable", [
    ({}, False),                                    # a systemd unit, a plain SSH login
    ({"DISPLAY": "localhost:10.0"}, False),         # ssh -X: gone with the connection
    ({"DISPLAY": "server:0"}, False),
    ({"DISPLAY": ":99"}, False),                    # its server has ended
    ({"DISPLAY": ":99", "WAYLAND_DISPLAY": "wayland-0"}, True),
    ({"DISPLAY": ":0"}, True),
    ({"DISPLAY": "unix:0"}, True),
    ({"DISPLAY": "/private/tmp/launch/org.xquartz:0"}, True),
    ({"WAYLAND_DISPLAY": "wayland-0"}, True),
])
def test_what_counts_as_a_display(toolkit, env, usable):
    """MUTATIONS: take any DISPLAY; drop the check - red."""
    dw, started, _child, monkeypatch = toolkit
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert dw.why_no_window()[0] == ("" if usable else instance.WINDOW_NO_SCREEN)
    assert len(started) == int(usable), "without a display nothing is started"


def test_without_pywebview_nothing_is_tried(toolkit):
    import importlib.util
    dw, started, _child, monkeypatch = toolkit
    monkeypatch.setenv("DISPLAY", ":7")
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert dw.why_no_window()[0] == instance.WINDOW_NOT_INSTALLED and started == []


@pytest.mark.parametrize("visible", [True, False])
def test_windows_asks_for_the_desktop_not_for_a_child(toolkit, visible):
    """MUTATION: say yes in a service's session - red."""
    dw, started, _child, monkeypatch = toolkit
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(dw, "_windows_desktop_is_visible", lambda: visible)
    assert dw.why_no_window()[0] == ("" if visible else instance.WINDOW_NO_SCREEN)
    assert started == []


@pytest.mark.skipif(sys.platform != "linux", reason="the choice is Linux's")
def test_the_x11_choice_stands_before_any_toolkit_loads():
    """In a headless VAF too: importing the tray decides it, and no toolkit is loaded then.
    MUTATION: decide it only for a VAF with a window - red."""
    import subprocess

    from vaf.core.python_start import child_env
    env = child_env()
    env.update({instance.HEADLESS_ENV: "1", "DISPLAY": "", "WAYLAND_DISPLAY": "",
                "PYTHONPATH": str(ROOT)})
    env.pop("QT_QPA_PLATFORM", None)
    done = subprocess.run([sys.executable, "-c",
                           "import os, sys; import vaf.tray; "
                           "print(os.environ.get('QT_QPA_PLATFORM'), "
                           "[m for m in ('PySide6', 'gi', 'webview', 'pystray') "
                           "if m in sys.modules])"],
                          env=env, cwd=sys.prefix, capture_output=True, text=True, timeout=120)
    assert done.stdout.strip().splitlines()[-1:] == ["xcb []"], done.stdout + done.stderr


# ── a VAF that started with its window ─────────────────────────────────────────


@pytest.fixture
def started(vaf, monkeypatch):
    """run_app with everything but icon, window and listener left out."""
    import vaf.core.garbage_collector as gc_mod
    import vaf.core.speech as speech
    tray = vaf.tray
    monkeypatch.setattr(tray, "_without_window", False)
    vaf.port, vaf.listened, vaf.loops = object(), [], []
    monkeypatch.setattr(tray, "check_singleton", lambda: vaf.port)
    monkeypatch.setattr(gc_mod.GarbageCollector, "get_instance",
                        staticmethod(lambda: types.SimpleNamespace(start=lambda: None)))
    monkeypatch.setattr(speech.SpeechManager, "get_instance", staticmethod(lambda: None))
    monkeypatch.setattr(tray.Config, "add_observer", staticmethod(lambda *a: None))
    for name in ("clear_log", "_seed_network_config", "_config_file_poll_loop", "start_uvicorn",
                 "ensure_memory_stack_up", "_start_agent_runner"):
        monkeypatch.setattr(tray, name, lambda *a, **k: None)
    monkeypatch.setattr(tray, "command_listener", vaf.listened.append)
    monkeypatch.setattr(tray, "check_activity_loop", vaf.loops.append)
    return vaf


def _then_quit(vaf, ready):
    """Ends the VAF of the test once `ready()` answers true."""
    def _end():
        try:
            ready()
        finally:
            vaf.tray.tray_context.should_exit = True
            vaf.gui.end.set()
    t = threading.Thread(target=_end, daemon=True)
    t.start()
    return t


def test_vaf_tray_starts_with_icon_and_window(started, monkeypatch):
    """Everything an ordinary start brings up. MUTATIONS, each red: leave out the shared function,
    the listener, the thread that sends the window from its splash to the page, the activity loop,
    the splash or the window's icon."""
    sent = threading.Event()
    real = started.tray._open_window_when_served
    monkeypatch.setattr(started.tray, "_open_window_when_served",
                        lambda browser: (real(browser), browser and sent.set()))
    monkeypatch.setattr(desktop_window, "wait_for_window", lambda t: started.gui.visible.wait(_LONG))
    ended = _then_quit(started, lambda: sent.wait(_LONG))
    started.tray.run_app()
    ended.join(_LONG)
    assert sent.is_set(), "a normal start falls back to the browser"
    gui = started.gui
    assert gui.inits == [threading.main_thread()] == gui.icons
    assert started.modes == [instance.MODE_TRAY]
    assert started.listened == [started.port]
    assert started.loops == [started.tray._update_icon]
    assert gui.navigated == ["http://127.0.0.1:1"] and gui.shows and gui.browsers == []
    assert "<html" in gui.htmls[0].lower()
    assert Path(gui.icon_paths[0]).is_file()


def test_a_vaf_whose_window_fails_at_the_start_goes_on(started):
    """MUTATION: let the error out of run_app, which ends VAF - red."""
    started.gui.fails = RuntimeError("no toolkit")
    ended = _then_quit(started, lambda: started.gui.hidden.wait(_LONG))
    started.tray.run_app()
    ended.join(_LONG)
    assert started.modes == [instance.MODE_TRAY, instance.MODE_HEADLESS]
    assert started.tray._no_more_window == instance.WINDOW_GONE


def test_without_pywebview_the_icon_stays(started, monkeypatch):
    """Browser-only mode: the icon stays, and a second `vaf tray` hears at once that there is no
    window. MUTATION: put the icon away for a missing pywebview - red."""
    started.gui.fails = ImportError("webview")
    seen = []

    def _once(_s):
        seen.append(started.tray._show_or_open_window())
        started.tray.tray_context.should_exit = True
    monkeypatch.setattr("time.sleep", only_on_thread(_once))
    started.tray.run_app()
    assert seen == [instance.WINDOW_NOT_INSTALLED]
    assert started.tray._icon is not None and not started.gui.hidden.is_set()
    assert started.modes == [instance.MODE_TRAY]


def test_without_pywebview_the_browser_opens(started, monkeypatch):
    """What install.sh promises where the window's packages are left out: the page opens in the
    browser, about half a minute after the start. MUTATION: open nothing without a window, or wait
    much longer for one - red."""
    started.gui.fails = ImportError("webview")
    waits, opened = [], threading.Event()
    monkeypatch.setattr(desktop_window, "wait_for_window", lambda t: waits.append(t))
    monkeypatch.setattr("webbrowser.open", lambda url: (started.gui.browsers.append(url), opened.set()))
    ended = _then_quit(started, lambda: opened.wait(_LONG))
    started.tray.run_app()
    ended.join(_LONG)
    assert started.gui.browsers == ["http://127.0.0.1:1"]
    assert waits == [30]


def test_a_window_whose_loop_ended_is_forgotten(monkeypatch):
    """show() and wait_for_window() count on the window that is there. MUTATION: keep it after
    its loop ended or failed - red."""
    from vaf.harness import desktop_window as dw
    shown = types.SimpleNamespace(events=types.SimpleNamespace(shown=threading.Event()))
    monkeypatch.setattr(dw, "_window", shown)
    assert dw.wait_until_shown(0.05) is False
    shown.events.shown.set()
    assert dw.wait_until_shown(0.05) is True

    def _fails(icon):
        raise RuntimeError("no display")
    monkeypatch.setattr(dw, "_run_loop", _fails)
    with pytest.raises(RuntimeError):
        dw.start()
    assert dw.wait_for_window(0) is False and dw.wait_until_shown(0) is False
