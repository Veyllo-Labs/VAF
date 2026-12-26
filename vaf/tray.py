# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF System Tray – persistent background service with platform-specific implementations.

Platform split:
  - macOS (Darwin): Uses rumps for native Cocoa menu bar. Requires main-thread run loop.
  - Windows/Linux: Uses pystray for system tray. Icon must be shown only after event loop is ready.

Key platform considerations (see docs/platform/SYSTEM_TRAY.md):
  - Windows: Icon size 32x32; CREATE_NO_WINDOW for subprocesses; os.startfile() for URLs.
  - macOS: rumps.VafTrayApp; signal handlers for Cmd+Q; delayed_init for RunLoop readiness.
"""
import os
import sys

# CRITICAL: hide the GPU from PyTorch BEFORE any torch import: PyTorch pre-allocates GPU
# memory even for CPU-only models. This MUST happen at the very beginning of the process.
# The GPU engines VAF starts get the GPU back (gpu_detection.gpu_child_env). Stdlib-only
# module, and vaf/core/__init__.py is empty - no import cascade here.
from vaf.core.gpu_detection import hide_gpu_from_inprocess_torch as _hide_gpu
_hide_gpu()

# Linux: point BOTH toolkits at X11/XWayland. Native Wayland causes GTK protocol errors and
# an EGL/GLX conflict in Qt WebEngine - and with the GPU in-process it can deadlock the
# Chromium compositor against the Qt scene graph (SIGABRT, live incident 2026-07-20).
# force_x11 OVERRIDES a session-exported QT_QPA_PLATFORM=wayland; the previous
# os.environ.setdefault() silently failed to, because KDE/GNOME Wayland sessions export it.
# VAF_ALLOW_WAYLAND=1 opts out. Runs here, before any heavy import and long before Qt loads.
_DISPLAY_PLATFORM_STATUS = ""
if sys.platform == "linux":
    # stdlib-only module, and vaf/core/__init__.py is empty - no import cascade here.
    from vaf.harness.display_platform import force_x11 as _force_x11
    _DISPLAY_PLATFORM_STATUS = _force_x11()
    # Disable DMA-buf renderer — causes GBM buffer errors under XWayland with many GPU drivers.
    # Compositing stays enabled so CSS animations and custom cursors render correctly.
    os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
    _typelib_path = "/usr/lib64/girepository-1.0:/usr/lib/girepository-1.0"
    _existing = os.environ.get("GI_TYPELIB_PATH", "")
    if _typelib_path not in _existing:
        os.environ["GI_TYPELIB_PATH"] = f"{_typelib_path}:{_existing}".strip(":")

import socket
import struct
import subprocess
from pathlib import Path

# CRITICAL FIX: Patch stdout/stderr/stdin IMMEDIATELY for pythonw (no console)
# This prevents crashes in logging/uvicorn which assume sys.stdout exists.
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w')
if sys.stdin is None:
    sys.stdin = open(os.devnull, 'r')

# Force a stable log location inside the repo unless explicitly overridden.
try:
    repo_log_dir = Path(__file__).resolve().parents[1] / "logs"
    repo_log_dir.mkdir(parents=True, exist_ok=True)
    # Only when the developer asked for checkout-local logs; otherwise the shared
    # resolver picks the data dir (see log_helper.get_app_log_dir).
    if os.environ.get("VAF_DEV_LOGS"):
        os.environ.setdefault("VAF_LOG_DIR", str(repo_log_dir))
except Exception:
    pass

# Capture HARD crashes that leave no Python traceback — a native segfault/abort (e.g. the Qt WebEngine
# renderer dying) terminates the process before any `except` runs, so a silent death looks like "the log
# just stops". faulthandler dumps every thread's Python stack to a file on SIGSEGV/SIGABRT/SIGFPE/SIGBUS,
# so the NEXT occurrence is diagnosable (which thread was where) instead of a guess.
try:
    import faulthandler as _faulthandler
    _fh_log = open(Path(os.environ.get("VAF_LOG_DIR", str(repo_log_dir))) / "faulthandler.log", "a", buffering=1)
    _faulthandler.enable(file=_fh_log, all_threads=True)
except Exception:
    pass


def _tray_startup_log(msg: str, error: str = ""):
    """Always write to tray_startup_YYYY-MM-DD.txt for diagnostics (even when Debug Logs is off)."""
    try:
        fpath = get_dated_log_path("tray_startup", "txt")
        fpath.parent.mkdir(parents=True, exist_ok=True)
        ts = __import__("datetime").datetime.now().isoformat()
        with open(fpath, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}")
            if error:
                f.write(f" | ERROR: {error}")
            f.write("\n")
    except Exception:
        pass

import atexit
import time
from datetime import datetime, timezone
import threading
import signal
import platform
import webbrowser
from vaf.core.config import Config, NETWORK_ADMISSION_KEYS, NETWORK_RESTART_KEYS
from vaf.core import local_engine
from vaf.core.log_helper import get_dated_log_path
from vaf.core.backend import ServerManager
from vaf.core.tray_context import TrayContext
import uvicorn
from vaf.startup_logger import log, clear_log

# Report the Linux display-server decision taken at the top of this module (before any Qt
# import). Logged here because _tray_startup_log needs get_dated_log_path, imported above.
if _DISPLAY_PLATFORM_STATUS:
    _tray_startup_log(f"display platform: {_DISPLAY_PLATFORM_STATUS}")
try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


import logging

# Configure Logging (only write tray_debug_YYYY-MM-DD.log when Debug Logs is enabled)
logger = logging.getLogger("VAF_Tray")
logger.setLevel(logging.DEBUG)
if Config.get("debug_logs_enabled", True):
    try:
        log_file = str(get_dated_log_path("tray_debug", "log"))
        fh = logging.FileHandler(log_file)
        fh.setLevel(logging.DEBUG)
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        fh.setFormatter(formatter)
        logger.addHandler(fh)
        logging.getLogger().addHandler(fh)
    except Exception:
        pass

# Global state
server_mgr = ServerManager()
tray_context = TrayContext()
server_thread = None
uvicorn_server = None  # Global reference for restart capability
uvicorn_loop = None    # Event loop for the uvicorn server
internal_api_server = None  # 8005 internal HTTP channel server (TLS mode) — stoppable on restart/disable


def _atexit_stop_server():
    """Ensure llama-server is stopped when the process exits (e.g. killed from outside)."""
    try:
        server_mgr.stop_server(force_external=True)
    except Exception:
        pass


atexit.register(_atexit_stop_server)


# Signal Handler for Clean Shutdown (Cmd+Q, Dock Quit, Terminal Ctrl+C)
def _signal_handler(sig, frame):
    """Handle termination signals and ensure clean shutdown."""
    print(f"\n[Signal] Received signal {sig}, initiating clean shutdown...")
    logger.info(f"[Signal] Received signal {sig}, initiating clean shutdown...")
    quit_app(None)

# Register signal handlers for ALL termination scenarios
signal.signal(signal.SIGTERM, _signal_handler)  # Dock Quit, kill command
signal.signal(signal.SIGINT, _signal_handler)   # Terminal Ctrl+C
if platform.system() == "Darwin":
    # macOS-specific: Handle Cmd+Q
    try:
        signal.signal(signal.SIGHUP, _signal_handler)
    except:
        pass

def check_singleton():
    """The listening socket on the singleton port, or None when another instance holds it."""
    log("Tray", "Checking singleton status...")
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # STRICT SINGLETON: do NOT use SO_REUSEADDR. The bind must FAIL while another runs.
        s.bind(("127.0.0.1", 8002))
        s.listen(64)    # connecting is how others ask whether VAF runs: a few idle ones must not fill it
        log("Tray", "Singleton check passed (Port 8002 bound)")
        return s
    except socket.error as e:
        log("Tray", f"Singleton check failed: {e}")
        logger.warning(f"[Tray] Singleton check failed: {e}")
        _leave_the_other_vaf_alone()
        return None


def _leave_the_other_vaf_alone() -> None:
    """Take back what importing this module arranged for the end of this process: stopping the
    model server at exit, and the whole quit on a signal (model server, sandbox environments,
    service stack). They now belong to the VAF that holds the port."""
    atexit.unregister(_atexit_stop_server)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    if platform.system() == "Darwin":
        signal.signal(signal.SIGHUP, signal.SIG_DFL)


# The stack lifecycle moved to the engine (vaf/core/service_stack.py): the
# tray carried the only complete implementation while `vaf run` started
# nothing, so a terminal-only start left the memory DB down and memory reads
# looked empty. Both launchers call the same primitive now; the tray keeps
# only its voice (the log prefix) and its call sites.
from vaf.core.service_stack import (
    ensure_service_stack,
    is_docker_daemon_running as _is_docker_daemon_running,
    stop_service_stack,
)


def ensure_memory_stack_up():
    """Start the Docker service stack (engine bootstrap + two-phase compose
    up). The whole behavior lives in vaf/core/service_stack.py now."""
    ensure_service_stack(log=lambda m: log("Tray", m))


def _wait_for_db_ready(max_wait: float = 25.0) -> bool:
    """Block up to max_wait seconds until PostgreSQL accepts queries; True when it does.

    The memory stack is started in a parallel thread, and on a normal restart Postgres needs
    a few seconds between "container up" and "accepting queries". A short wait here lets the
    web server's auth-DB init succeed on its FIRST attempt, so the first page render always
    shows the correct login/setup state. This is only a head start, not the correctness fix:
    when the wait times out (e.g. a first Rancher/WSL2 provision taking minutes) the web
    server's background retry creates the auth tables later. Skips immediately when no
    container engine is running - nothing is coming up soon and a DB-less install must not
    pay a startup delay.
    """
    try:
        import asyncpg
    except ImportError:
        return False
    import asyncio as _asyncio
    from urllib.parse import urlsplit

    # Same normalizer as the app itself (handles the bare user:pass@host/db config form);
    # strip SQLAlchemy-only query params, which asyncpg.connect would reject.
    from vaf.memory.database import get_database_url
    dsn = get_database_url().replace("postgresql+asyncpg://", "postgresql://", 1)
    dsn = urlsplit(dsn)._replace(query="").geturl()

    async def _probe() -> bool:
        conn = await asyncpg.connect(dsn, timeout=3)
        try:
            await conn.execute("SELECT 1")
        finally:
            await conn.close()
        return True

    async def _wait() -> bool:
        deadline = time.monotonic() + max_wait
        first = True
        while time.monotonic() < deadline:
            try:
                # wait_for bounds the WHOLE probe (a WSL2 port proxy can accept TCP and
                # then stall mid-query, which the connect timeout alone would not cover).
                if await _asyncio.wait_for(_probe(), 5.0):
                    if not first:
                        log("Tray", "Database is ready - starting web server")
                    return True
            except (asyncpg.InvalidPasswordError,
                    asyncpg.InvalidAuthorizationSpecificationError,
                    asyncpg.InvalidCatalogNameError):
                # A PostgreSQL answered but rejects our credentials/database: that is not
                # VAF's DB still booting, waiting longer cannot fix it.
                log("Tray", "A PostgreSQL is answering on the configured port but rejects VAF's credentials/database - not waiting (auth init retries in background)")
                return False
            except Exception:
                pass
            if first:
                first = False
                if not _is_docker_daemon_running():
                    log("Tray", "No container engine running - not waiting for the database (auth init retries in background)")
                    return False
                log("Tray", f"Waiting for the database to accept connections (max {int(max_wait)}s)...")
            await _asyncio.sleep(1.0)
        log("Tray", f"Database not ready after {int(max_wait)}s - starting web server anyway (auth init retries in background)")
        return False

    try:
        return _asyncio.run(_wait())
    except Exception as e:
        log("Tray", f"DB readiness pre-check skipped: {e}")
        return False


def stop_memory_stack(still_ours=None):
    """Stop the stack with 'stop' (containers and data survive) - see
    vaf/core/service_stack.py."""
    stop_service_stack(log=lambda m: log("Tray", m), still_ours=still_ours)


def _no_other_instance_serves() -> bool:
    """True unless ANOTHER VAF instance holds the service port: the referee for the
    stack stop's second pass. Asked by process, not by container start time: our own
    start, cut short by this quit, can bring a container up after the quit began, and a
    start-time referee reads that as a new instance and stands down."""
    try:
        from vaf.core.instance import find_service
        other = find_service()
        return other is None or other.pid == os.getpid()
    except Exception:
        return True

def command_listener(lock_socket):
    """Listens for another start that asks for the window (`instance.ask_for_window`).

    Every account of this computer can connect to the port, and a web page in the person's browser
    can too, so a request is exactly the one word: an HTTP request, whatever its method, path and
    body, is none, and nothing else is read from the port. A window that exists comes to the front
    for anybody. Opening one in a VAF without takes a caller of the same account, because it
    changes this VAF for good (hundreds of MB, an icon, the mode the next restart brings back) and
    puts a window on its account's screen."""
    log("Tray", "Starting command listener thread")
    failing = False
    while not tray_context.should_exit:
        try:
            lock_socket.settimeout(1.0)
            conn, addr = lock_socket.accept()
        except socket.timeout:
            continue
        except Exception as e:
            # Only the LISTENING socket being closed ends the thread. Anything else passes
            # ("too many open files"), and without a listener VAF counts as not running.
            if lock_socket.fileno() == -1:
                break
            if not failing:
                failing = True
                logger.error(f"[Tray] Command listener error: {e}")
                log("Tray", f"Command listener error: {e}")
            time.sleep(0.5)
            continue
        failing = False
        # One client's trouble is that client's alone. A reset connection used to
        # end this thread for good, and a client that connected and sent nothing held
        # it forever in a blocking recv (an accepted socket does not inherit the
        # listener's timeout); either way every later ACTIVATE was lost and a second
        # start fell back to the browser. The port is also asked "is VAF up?" by
        # instance.find_service(), so it sees connections that send nothing.
        try:
            _take_request(conn, _first_words(conn))
        except Exception:
            _hang_up(conn, 0)       # silent: cut off, so that the next one is heard


# How long the listener, which serves one connection after the other, stays with one of them:
_FIRST_WORDS_S = 0.02           # for the request, which a caller sends as it connects
_FIRST_WORDS_OURS_S = 0.3       # more for that, for a caller of this account
_LAST_WORDS_S = 0.02            # for a stranger to read the answer and hang up
_LAST_WORDS_OURS_S = 0.2        # the same for a caller of this account
# How long the worker gives the callers it answers, all of them together.
_ANSWERED_S = 1.0


def _first_words(conn) -> bytes:
    """What the other end sent. A caller sends as it connects; only one of this account is given
    more time for it, so that strangers who connect and stay silent hold up nobody."""
    from vaf.core import instance as _instance
    conn.settimeout(_FIRST_WORDS_S)
    try:
        return conn.recv(64)
    except socket.timeout:
        if not _instance.asked_by_this_account(conn):
            raise
    conn.settimeout(_FIRST_WORDS_OURS_S)
    return conn.recv(64)


def _take_request(conn, said: bytes) -> None:
    """Deal with one connection of the listener without waiting for a window: this account's
    callers join those the worker answers, a stranger is answered here and cut off. A stranger
    never gets a thread, a place or more than a moment, so a flood of them keeps nobody else from
    an answer."""
    from vaf.core import instance as _instance
    from vaf.harness import desktop_window as _dw
    if said != _instance.ACTIVATE:
        _hang_up(conn, 0)
    elif _instance.asked_by_this_account(conn):
        _tell(conn, _instance.WINDOW_WAIT)
        if not _have_the_window_shown(conn):
            _tell(conn, _instance.WINDOW_SLOW)
            _hang_up(conn, _LAST_WORDS_OURS_S)
    elif _dw.wait_until_shown(0):
        _have_the_window_shown()
        _tell(conn, _instance.WINDOW_SHOWN)
        _hang_up(conn, _LAST_WORDS_S)
    else:
        _tell(conn, _instance.WINDOW_OTHER_ACCOUNT)
        _hang_up(conn, _LAST_WORDS_S)


# ── the window of a VAF that runs without one ────────────────────────────────

# The callers waiting for the window. One worker thread shows or opens it, and whoever asks
# meanwhile hears the same outcome: the toolkit is tried once, and a flood keeps few sockets open.
_window_callers = []
_window_callers_lock = threading.Lock()
_window_working = False
_WINDOW_CALLERS_MAX = 8
# Set by a request, answered by the main thread (_wait_without_window): a GUI loop must own it.
_window_wanted = threading.Event()
# Whether this VAF runs without a window and its main thread waits for one to be asked for.
_without_window = False
# Why no window opens in this process any more, as the answer to a request: without pywebview, or
# when the toolkit ran and ended. It is not started a second time: a second Qt loop in one
# process opened a window that never loaded a page (measured, Qt 6.11).
_no_more_window = ""
# How long a window may take from the request to being on the screen. Together with
# desktop_window.TRY_TIMEOUT_S below instance.WINDOW_ANSWER_S, the time the caller waits.
_WINDOW_OPEN_S = 25.0


def _tell(conn, word: str) -> None:
    """One line of the answer. An older caller has hung up already; that is no reason not to do
    what it asked."""
    try:
        conn.sendall(word.encode("ascii") + b"\n")
    except OSError:
        pass


def _hang_up(conn, wait_s: float) -> None:
    """Close `conn`, the other end first if it does so within `wait_s`. The side that closes first
    keeps the port busy for a minute (TIME_WAIT), and on this side that is the singleton port:
    check_singleton(), which has to fail on a busy port, would refuse the next start (measured:
    `vaf tray`, then a restart). A caller that stays is cut off with a reset, which leaves
    nothing behind."""
    try:
        conn.settimeout(wait_s)
        if conn.recv(1024):
            raise OSError("still talking")
    except OSError:
        try:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                            struct.pack("HH" if os.name == "nt" else "ii", 1, 0))
        except OSError:
            pass
    try:
        conn.close()
    except OSError:
        pass


def _have_the_window_shown(conn=None) -> bool:
    """Start the worker unless it runs, and let `conn` wait for its outcome. False when too many
    wait already."""
    global _window_working
    with _window_callers_lock:
        if conn is not None and len(_window_callers) >= _WINDOW_CALLERS_MAX:
            return False
        if not _window_working:
            threading.Thread(target=_window_worker, name="WindowWorker", daemon=True).start()
            _window_working = True
        if conn is not None:
            log("Tray", "Another start asks for the window")
            _window_callers.append(conn)
    return True


def _window_worker() -> None:
    """Show or open the window and tell everybody who waits, until nobody does. Whatever goes
    wrong, those who wait are answered and the next request gets a new worker."""
    global _window_working
    from vaf.core import instance as _instance
    callers = []
    try:
        while True:
            outcome = _show_or_open_window()
            with _window_callers_lock:
                callers = _window_callers[:]
                _window_callers.clear()
            _answer(callers, outcome)
            callers = []
            with _window_callers_lock:
                # Under the lock that lets callers in: one that comes later starts a new worker,
                # whose mark a `finally` here would take away.
                if not _window_callers:
                    _window_working = False
                    return
    except BaseException as e:
        logger.warning("[Tray] The window could not be shown: %s", e)
        log("Tray", f"The window could not be shown: {e}")
        with _window_callers_lock:
            callers += _window_callers
            _window_callers.clear()
            _window_working = False
        _answer(callers, _instance.WINDOW_FAILED)


def _answer(callers, outcome: str) -> None:
    """Tell them all, then give them a moment to read it: on Windows a reset drops what was not
    read yet."""
    for conn in callers:
        _tell(conn, outcome)
    until = time.monotonic() + _ANSWERED_S
    for conn in callers:
        _hang_up(conn, max(0.0, until - time.monotonic()))


def _show_or_open_window() -> str:
    """Bring this VAF's window to the front, or have the main thread open one when it runs
    without; the outcome, one of instance.WINDOW_*. "Shown" and "opened" only once the window is
    on the screen."""
    from vaf.core import instance as _instance
    from vaf.harness import desktop_window as _dw
    opening = _without_window and not _no_more_window
    if opening:
        if os.environ.get(_instance.OWN_ICON_ENV) == "1":
            return _instance.WINDOW_OWN_ICON
        outcome, why = _dw.why_no_window()
        if outcome:
            log("Tray", f"No window: {why}")
            return outcome
        log("Tray", "This VAF runs without a window; opening one")
        _window_wanted.set()
    deadline = time.monotonic() + _WINDOW_OPEN_S
    while time.monotonic() < deadline and not _no_more_window:
        if _dw.wait_until_shown(0.2):
            if opening:
                return _instance.WINDOW_OPENED
            _dw.show()
            return _instance.WINDOW_SHOWN
    return _no_more_window or _instance.WINDOW_SLOW


def _wait_without_window() -> None:
    """The main thread of a VAF without a window: wait for the end, or for a request to open one
    and then run it here. When that window's loop fails or ends by itself, VAF goes on without
    it: chats, runs and connections never depended on it.

    NAMED BOUNDARY: when the X server goes away (a logout), the first library to notice decides.
    Qt ends its loop and VAF goes on; GTK, which draws the icon, ends the whole process. Both
    were measured. A VAF with a window has always ended with its desktop session."""
    global _without_window
    from vaf.core import instance as _instance
    while not tray_context.should_exit:
        # In slices: Python on Windows runs no signal handler during a wait without an end.
        if not _window_wanted.wait(1.0):
            continue
        _window_wanted.clear()
        _instance.register(_instance.MODE_TRAY)     # a restart brings the window back from here on
        _without_window = False
        try:
            _run_icon_and_window(browser=False)
            why = "its loop ended"
        except Exception as e:
            why = str(e) or type(e).__name__
        if tray_context.should_exit:
            return
        _go_on_without_window(why)
        _without_window = True


def _go_on_without_window(why: str) -> None:
    """The window is gone and VAF is not quitting: put the icon away and be headless again."""
    global _no_more_window
    from vaf.core import instance as _instance
    _no_more_window = _instance.WINDOW_GONE
    log("Tray", f"The window is gone ({why}); VAF goes on without it")
    _tray_startup_log("The window is gone; VAF goes on without it", why)
    _put_the_icon_away()
    _instance.register(_instance.MODE_HEADLESS)
    # The toolkits put a SIGINT handler of their own in place that only ends their loop.
    signal.signal(signal.SIGINT, _signal_handler)

def start_uvicorn(wait_for_db: bool = True):
    """Start uvicorn server in a separate thread.

    wait_for_db: boot paths keep the default (short DB head start for a correct first
    render); the network-settings restart path passes False - the stack is already up
    there, and a down DB must not add a 25s backend outage per config change.
    """
    global uvicorn_server, uvicorn_loop
    log("Tray", "start_uvicorn thread started")
    try:
        import asyncio
        import sys
        import os

        # The web server is imported lazily here (not at module level) so that
        # `import vaf.tray` does not pull in fastapi/uvicorn/web_server. Only the
        # tray path, which actually serves it, needs it.
        from vaf.harness.web_server import AppSettings, create_app, mark_webui_process

        # This process serves the web UI, so its sub-agents must run PIPED into the browser
        # panel rather than opening host terminal windows. Declared once, for as long as the
        # process lives: a flag that a transient WebSocket drop used to clear is how a host
        # terminal window appeared for a web-launched sub-agent (live incident 2026-07-20).
        mark_webui_process()

        # Ensure UTF-8 output for background threads (prevents Unicode log crashes)
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")

        # CRITICAL FIX: Patch stdout/stderr/stdin if running in pythonw (no console)
        # Uvicorn crashes if sys.stdout is None because it checks .isatty()
        if sys.stdout is None:
            sys.stdout = open(os.devnull, 'w')
        if sys.stderr is None:
            sys.stderr = open(os.devnull, 'w')
        if sys.stdin is None:
            sys.stdin = open(os.devnull, 'r')

        # Windows-specific: Initialize COM for this thread
        if platform.system() == "Windows":
            try:
                import pythoncom
                pythoncom.CoInitialize()
            except ImportError:
                pass  # pythoncom not available, skip COM init

        # Give PostgreSQL (started in a parallel thread) a short head start so the auth-DB
        # init in the server's lifespan succeeds on the first attempt and the first page
        # render shows the correct login/setup state. Bounded; must run BEFORE the uvicorn
        # event loop is created (asyncio.run would unset it otherwise).
        if wait_for_db:
            _wait_for_db_ready(max_wait=25.0)

        # Create a new event loop for this thread
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        uvicorn_loop = loop
        log("Tray", "Event loop created for Uvicorn")

        # --- THE PAIR TO SERVE, BEFORE ANY LISTENER STARTS ---
        # ensure_ssl_certificates() decides it (the person's own certificate, or VAF's own,
        # issued when needed) and both TLS listeners below take what it returns. With Local
        # Network off no TLS listener starts, whatever the configuration names.
        ssl_cert, ssl_key = None, None
        if Config.get("local_network_enabled", False) and Config.get("local_network_tls_enabled", False):
            try:
                from vaf.network.ssl_utils import ensure_ssl_certificates
                ssl_cert, ssl_key = ensure_ssl_certificates()
                if ssl_cert and ssl_key:
                    log("Tray", f"TLS certificate ready: {ssl_cert}")
            except Exception as ssl_err:
                log("Tray", f"Pre-startup SSL setup failed: {ssl_err}")

        # Check if port 8001 is available
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        result = sock.connect_ex(('127.0.0.1', 8001))
        sock.close()
        if result == 0:
            log("Tray", "CRITICAL WARNING: Port 8001 is ALREADY IN USE! Server will likely fail.")
        else:
            log("Tray", "Port 8001 is free.")

        # 8001's own instance, built anew on every call (a settings restart calls this again).
        # The default settings: the backend instance, which starts the process services. The
        # internal 8005 channel below gets an instance of its own that does not, so nothing
        # runs twice and its end stops nothing.
        app = create_app()

        # When network is on, bind to 127.0.0.1; access via integrated HTTPS proxy (0.0.0.0:port).
        local_network_enabled = Config.get("local_network_enabled", False)
        host = "127.0.0.1" if local_network_enabled else "127.0.0.1"
        tls_enabled = Config.get("local_network_tls_enabled", False)
        # Mask the /ws?token=<jwt> query param out of uvicorn's access log.
        from vaf.core.log_helper import WS_MAX_SIZE_BYTES, redacted_uvicorn_log_config
        # The WebSocket implementation the door names, on 8001 and 8005 as well, rather than
        # uvicorn's own default (ws="auto"): that default moved once already to a protocol
        # that never made a sender wait (uvicorn 0.50.0 to 0.52.0), and 8005 is the backend
        # leg of every device WebSocket the HTTPS proxy relays, so a default that moved again
        # would let a socket to a device that reads nothing grow this process.
        from vaf.network.door import WS_PROTOCOL
        _log_cfg = redacted_uvicorn_log_config()
        if tls_enabled and ssl_cert and ssl_key:
            print(f"[Tray] Starting Uvicorn with TLS (HTTPS/WSS) on port 8001 ({host})...")
            log("Tray", f"Initializing Uvicorn Config with TLS ({host}:8001)...")
            # The TLS policy every listener shares. The door limits of the HTTPS proxy
            # (vaf/network/door.py) stay off this port and 8005: only this machine
            # reaches them, and they keep uvicorn's forwarded-header defaults.
            from vaf.network.ssl_utils import register_tls_listener, server_tls_options
            config = uvicorn.Config(
                app, host=host, port=8001, log_level="info", use_colors=False,
                log_config=_log_cfg,
                **server_tls_options(ssl_cert, ssl_key),
                ws_max_size=WS_MAX_SIZE_BYTES, ws=WS_PROTOCOL,
            )
            server = uvicorn.Server(config)
            # A changed certificate is loaded into this listener without a restart.
            register_tls_listener("desktop", server, loop)
        else:
            if tls_enabled:
                log("Tray", "TLS enabled but no certificate to serve; starting without TLS")
            print(f"[Tray] Starting Uvicorn thread on port 8001 ({host})...")
            log("Tray", f"Initializing Uvicorn Config ({host}:8001)...")
            config = uvicorn.Config(app, host=host, port=8001, log_level="info", use_colors=False, log_config=_log_cfg,
                                    ws_max_size=WS_MAX_SIZE_BYTES, ws=WS_PROTOCOL)
            server = uvicorn.Server(config)
        uvicorn_server = server

        # --- START INTEGRATED HTTPS PROXY (single entry point for HTTPS, no Nginx required) ---
        # When TLS is on, proxy listens on 0.0.0.0:local_network_https_port and forwards to 127.0.0.1:8005.
        # run_https_proxy tries that port and transparently falls back to 8443 when it is privileged
        # (<1024, e.g. 443) and cannot be bound without admin/root — on EVERY platform, not just Windows.
        # The effective port + bind result land in vaf.network.runtime_status so the UI shows the real URL.
        if tls_enabled and ssl_cert and ssl_key:
            try:
                from vaf.network.https_proxy import run_https_proxy
                https_port = Config.get("local_network_https_port", 443)
                def _run_https_proxy():
                    def _log(msg: str, _style: str = "info"):
                        log("HTTPS-Proxy", msg)
                    run_https_proxy("0.0.0.0", https_port, ssl_cert, ssl_key, log_callback=_log)
                threading.Thread(target=_run_https_proxy, daemon=True).start()
                log("Tray", f"Starting integrated HTTPS proxy (configured port {https_port}, auto-fallback to 8443 if privileged)")
            except Exception as px:
                log("Tray", f"HTTPS proxy failed to start: {px}")

        # --- START INTERNAL NON-SSL API CHANNEL (Port 8005) only when TLS is on ---
        # 8001 speaks HTTPS then; the desktop window, the HTTPS proxy and the subprocesses reach the
        # backend (and the web interface it serves) over this plain channel instead
        # (binding.frontend_port, parent_relay.internal_api_base).
        if tls_enabled:
            def _start_internal_api():
                global internal_api_server
                try:
                    import asyncio
                    log("Tray", "Starting internal API channel on port 8005...")
                    # ws_max_size also HERE: the HTTPS proxy relays browser WS
                    # frames into this channel, so a smaller ceiling on 8005
                    # would re-cap uploads the front door already accepted.
                    internal_app = create_app(AppSettings(label="internal", starts_services=False))
                    internal_cfg = uvicorn.Config(internal_app, host="127.0.0.1", port=8005, log_level="warning", use_colors=False,
                                                  log_config=redacted_uvicorn_log_config(),
                                                  ws_max_size=WS_MAX_SIZE_BYTES, ws=WS_PROTOCOL)
                    internal_srv = uvicorn.Server(internal_cfg)
                    internal_srv.install_signal_handlers = lambda: None
                    internal_api_server = internal_srv  # track so restart/disable can stop it
                    internal_loop = asyncio.new_event_loop()
                    internal_loop.run_until_complete(internal_srv.serve())
                except Exception as ie:
                    log("Tray", f"Internal API channel failed: {ie}")
                finally:
                    internal_api_server = None
            threading.Thread(target=_start_internal_api, daemon=True).start()

        # Manually disable signal handlers to prevent main thread interference
        server.install_signal_handlers = lambda: None

        # Force reset exit flag in case it was set by signal handlers during init
        server.should_exit = False

        log("Tray", "Running Uvicorn server (serve)...")
        try:
            loop.run_until_complete(server.serve())
        except Exception as serve_error:
            log("Tray", f"Uvicorn serve() failed: {serve_error}")
            raise serve_error

        log("Tray", "Uvicorn server stopped gracefully (loop ended)")
        log("Tray", "Uvicorn server stopped gracefully")

    except Exception as e:
        print(f"Web server thread failed: {e}")
        logger.error(f"Web server failed: {e}")
        log("Tray", f"CRITICAL: Web server thread crashed: {e}")
        import traceback
        log("Tray", traceback.format_exc())


def _start_agent_runner() -> None:
    """The headless agent loop, through the web server's helper: one runner thread, and its
    worker 1 agent becomes the web UI's control agent. A web server that does not import (a
    broken install, a missing `vaf[server]` extra) is logged, and the tray goes on to its
    window and its icon, as the uvicorn thread does with the same failure: under pythonw an
    exception here would end the tray before anything showed why."""
    try:
        from vaf.harness.web_server import _ensure_headless_agent_runner
        _ensure_headless_agent_runner(origin="tray")
    except Exception as e:
        print(f"[Tray] Agent thread not started: {e}")
        log("Tray", f"CRITICAL: Agent thread not started: {e}")


def restart_backend_server():
    """Restart the backend uvicorn server with new network binding settings."""
    global uvicorn_server, uvicorn_loop, server_thread
    log("Tray", "Backend server restart requested")

    global internal_api_server
    try:
        # Stop the integrated HTTPS proxy + internal 8005 channel FIRST. They run in their own daemon
        # threads with no other handle, so without this they keep listening on the LAN port (8443) and
        # 8005 even after hosting is disabled — i.e. "turn network off" would NOT actually close LAN
        # access. start_uvicorn re-creates them only when TLS is on, so stopping them here is correct for
        # both restart and disable.
        try:
            from vaf.network.https_proxy import stop_https_proxy
            stop_https_proxy()
            log("Tray", "Stopped integrated HTTPS proxy (8443)")
        except Exception as _pe:
            log("Tray", f"Stopping HTTPS proxy failed: {_pe}")
        if internal_api_server is not None:
            try:
                internal_api_server.should_exit = True
                log("Tray", "Stopped internal API channel (8005)")
            except Exception:
                pass
            internal_api_server = None

        # Stop the current server
        if uvicorn_server:
            log("Tray", "Stopping current uvicorn server...")
            uvicorn_server.should_exit = True
            # Give it a moment to shut down
            time.sleep(1)

        # Wait for old thread to finish
        if server_thread and server_thread.is_alive():
            log("Tray", "Waiting for old server thread to finish...")
            server_thread.join(timeout=5)

        # Start new server thread (no DB gate: the stack is already up on a settings
        # restart, and a down DB must not add a 25s backend outage per config change)
        log("Tray", "Starting new server thread with updated settings...")
        server_thread = threading.Thread(target=start_uvicorn, kwargs={"wait_for_db": False}, daemon=True)
        server_thread.start()
        log("Tray", "Backend server restart completed")
        return True
    except Exception as e:
        log("Tray", f"Backend server restart failed: {e}")
        logger.error(f"Backend server restart failed: {e}")
        return False


# --- Serialized + coalesced network restart -------------------------------------------------------
# Enabling LAN mode writes SEVERAL config keys in one save (local_network_enabled + local_network_tls_
# enabled + …). The config observer fires once per changed key, and the file-poll loop can fire too — so
# without coordination we spawned MULTIPLE restart threads that raced on the global uvicorn server (and,
# while the web interface had a server process of its own, on its manager). Two threads tearing down +
# restarting the same servers at the same millisecond is the untraceable hard crash seen on "Apply
# Change". This lock makes at most ONE restart run at a time;
# a burst of key changes collapses into a single restart that reads the latest config.
_network_restart_lock = threading.Lock()
_network_restart_pending = threading.Event()
_network_restart_reason = {"key": None, "value": None}


def _do_network_restart(key, value):
    """Perform ONE network restart: restart the backend (which serves the web interface too), then
    bring the webview back to the web interface's new address. Only ever called by the single
    serialized worker in _schedule_network_restart."""
    target_host = "127.0.0.1"  # network on => bind localhost, LAN access goes via the integrated proxy

    msg = f"Config change detected: {key}={value}. Restarting servers with host={target_host}..."
    log("Tray", msg)
    try: logger.info(f"[Tray] {msg}")
    except Exception: pass

    # Audit log
    try:
        from vaf.core.user_notifications import append_notification
        from vaf.core.config import get_local_admin_scope_id
        append_notification(
            user_scope_id=str(get_local_admin_scope_id()),
            kind="system",
            title="Network restart triggered",
            status="success",
            summary=f"Changed {key} to {value}.\nRestarting the backend for network binding: {target_host}",
        )
    except Exception:
        pass

    # NOTE: do NOT navigate the webview during the teardown. Navigating it while the server behind
    # its page is being stopped raced inside QtWebEngine and took the whole app down (SIGKILL, no
    # Python traceback). The webview stays on its current page for the brief restart; it is sent to
    # the web interface once the new backend answers (below), the same ordering the boot path uses.

    # Restart the backend (Uvicorn); it serves the web interface as well.
    try: logger.info("[Tray] Restarting backend...")
    except Exception: pass
    restart_backend_server()

    # The address may have changed with the setting (8005 with TLS on, 8001 without): wait until the
    # new backend serves it, then bring the webview there. The page's own reconnect overlay covers
    # the moment before.
    url = _wait_for_web_ui()
    try:
        from vaf.harness import desktop_window
        desktop_window.navigate(url)
    except Exception:
        pass


def _schedule_network_restart(key, value):
    """Coalesce + serialize network restarts. Safe to call from the config observer AND the file-poll
    loop; concurrent/duplicate calls collapse into a single restart instead of racing."""
    _network_restart_reason["key"] = key
    _network_restart_reason["value"] = value
    _network_restart_pending.set()
    if not _network_restart_lock.acquire(blocking=False):
        # A restart worker is already running; it will pick up the pending flag (and latest config).
        log("Tray", f"Network restart already in progress; coalescing change {key}={value}")
        return

    def _worker():
        try:
            while _network_restart_pending.is_set():
                # Debounce FIRST so the whole burst of key changes from one 'enable LAN' save settles,
                # then clear — so everything that arrived up to now is consumed by this single restart.
                # (Clearing before the sleep would let mid-sleep keys trigger a redundant second pass.)
                time.sleep(1.0)
                _network_restart_pending.clear()
                try:
                    _do_network_restart(_network_restart_reason["key"], _network_restart_reason["value"])
                except Exception as e:
                    log("Tray", f"Network restart failed: {e}")
                    try: logger.exception("[Tray] Network restart failed")
                    except Exception: pass
        finally:
            _network_restart_lock.release()

    threading.Thread(target=_worker, daemon=True).start()


def get_icon_path(status):
    """Generate and return path to an icon for the given status using the VAF logo."""
    if not Image: return None
    
    # Define colors
    colors = {
        "active": (46, 204, 113),  # Green
        "idle": (241, 196, 15),    # Yellow
        "persistent": (231, 76, 60) # Red
    }
    color = colors.get(status, (128, 128, 128))
    
    # Ensure dir exists
    vaf_dir = Path(Config.load().get("vaf_dir", os.path.expanduser("~/.vaf")))
    icon_dir = vaf_dir / "icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    
    filename = icon_dir / f"tray_v2_{status}.png"
    
    # Base logo path
    base_dir = Path(__file__).parent.parent
    logo_path = base_dir / "vaf" / "media" / "logo_original.png"

    if not filename.exists():
        try:
            if not logo_path.exists():
                logger.warning(f"[Tray] Logo not found at {logo_path}, using default icon behavior.")
                return None

            if logo_path.exists():
                # Load logo
                img_src = Image.open(logo_path).convert("RGBA")
                
                # Autocrop: Remove transparent borders
                # We use a small threshold to catch nearly-transparent pixels
                bbox = img_src.getbbox()
                if bbox:
                    img_src = img_src.crop(bbox)
                
                # Resize logo to fit standard Menu Bar height (22px) -> use 22x22 (or 44x44 for Retina)
                # We use 44x44 to look good on Retina, macOS will downscale if needed
                target_size = 44 
                img = Image.new('RGBA', (target_size, target_size), (0, 0, 0, 0))
                
                img_src.thumbnail((target_size, target_size), Image.Resampling.LANCZOS)
                
                # Center the logo
                offset = ((target_size - img_src.width) // 2, (target_size - img_src.height) // 2)
                img.paste(img_src, offset, img_src)
            else:
                # Fallback to High Contrast Circle (White)
                # This ensures visibility in Dark Mode (and usually Light Mode too)
                target_size = 44
                img = Image.new('RGBA', (target_size, target_size), (0, 0, 0, 0))
                draw = ImageDraw.Draw(img)
                # Draw white background circle (visible on dark menu bar)
                draw.ellipse((4, 4, 40, 40), fill=(200, 200, 200, 255))
            
            draw = ImageDraw.Draw(img)
            
            # Draw status indicator (Bottom Right)
            # Coordinates for 44x44
            draw.ellipse((28, 28, 42, 42), fill=(255, 255, 255, 255)) 
            draw.ellipse((30, 30, 40, 40), fill=color)
            
            # Atomic write: never let a concurrent reader (pystray) observe a
            # half-written PNG. Write to a temp file, then rename into place.
            # format="PNG" is required because Pillow would otherwise infer the
            # format from the .tmp extension and fail ("unknown file extension").
            tmp = filename.with_name(filename.name + ".tmp")
            img.save(tmp, format="PNG")
            os.replace(tmp, filename)
        except Exception as e:
            print(f"Failed to create icon: {e}")
            return None
        
    return str(filename)

def _work_in_flight():
    """Is the machine doing something on the user's behalf right now?

    Returns (busy, reason). The idle watchdog uses this to decide whether the local model may
    be unloaded, and it is the signal that was missing entirely: the watchdog only knew "is a
    browser attached" and "has the user typed lately", both of which describe the USER. On
    2026-07-20 a tool call was in flight while the user had been quiet for a while, the model
    was unloaded underneath it, and the retry storm that followed is what looked like the app
    hanging.

    Three sources, all cheap and already maintained elsewhere:
      - the task queue: a chat turn being processed, or one waiting to be
      - the sub-agent IPC registry: a coder/research/document/workflow child at work
      - an open live voice call

    FAILS TOWARDS KEEPING THE MODEL. If a probe raises we cannot know, and the damage of
    guessing wrong differs by orders of magnitude: a needlessly warm model costs VRAM until
    the next check, while a wrong unload destroys work in progress. The reason is logged, so
    a permanently failing probe is visible instead of silently pinning the model forever.
    """
    try:
        from vaf.core.task_queue import TaskQueue
        tq = TaskQueue()
        if tq.is_busy():
            return True, "Task running"
        if tq.get_queue_size() > 0:
            return True, "Task queued"
    except Exception as e:
        log("Tray", f"work-in-flight probe (queue) failed, keeping model loaded: {e}")
        return True, "Busy probe failed"

    try:
        from vaf.core.subagent_ipc import get_ipc
        if get_ipc().get_active_tasks():
            return True, "Sub-agent running"
    except Exception as e:
        log("Tray", f"work-in-flight probe (sub-agents) failed, keeping model loaded: {e}")
        return True, "Busy probe failed"

    try:
        # A live call holds the model even when nothing is queued: the next utterance must
        # not wait for a reload. Read the registry the call handler maintains; importing
        # web_server here is free, the tray already serves it.
        #
        # Intersect with the LIVE sockets instead of trusting the dict's non-emptiness. The
        # teardown paths pop their entry, but a wedged-but-not-yet-disconnected socket could
        # still leave one behind, and this term is uniquely dangerous: unlike the others it
        # can be permanently true, which would pin the model forever and silently switch off
        # idle unloading altogether. Found in review before it shipped.
        from vaf.harness.web_server import _VOICE_CALLS, manager as _ws_manager
    except Exception:
        # No call registry in this build: not an error, just nothing to report.
        _VOICE_CALLS = _ws_manager = None
    if _VOICE_CALLS is not None:
        try:
            if _VOICE_CALLS:
                live = {id(ws) for ws in getattr(_ws_manager, "active_connections", [])}
                if any(key in live for key in _VOICE_CALLS):
                    return True, "Voice call"
        except Exception as e:
            # The registry EXISTS but could not be read. Fail towards keeping the model, like
            # the two probes above: since the separate voice-lane term was removed from the
            # cloud unload, this is the only thing between a live call and losing its model
            # mid-sentence. A build without the registry still reports nothing (above).
            log("Tray", f"work-in-flight probe (voice) failed, keeping model loaded: {e}")
            return True, "Busy probe failed"

    return False, ""


# The remembered vLLM start failure the tray last logged, so it is said once, not each tick.
_logged_engine_failure = None


def _engine_start_refusal() -> str:
    """Why the tray must not start the local model now, or "": the engine is vLLM and its
    start failed this way before (``vllm_server.remembered_failure``). The activity loop asks
    on every tick while the model is not loaded, and each start of a failing vLLM costs about
    40 s of load and compile; a switch (Settings, `vaf engine vllm`) clears it."""
    global _logged_engine_failure
    try:
        from vaf.core import local_engine, vllm_server
        if not local_engine.is_vllm():
            return ""
        failure = vllm_server.remembered_failure()
    except Exception:
        return ""
    if failure is None:
        return ""
    if _logged_engine_failure is not failure:
        _logged_engine_failure = failure
        log("Tray", f"Not starting vLLM again: {failure.text} (switch to vLLM again to retry).")
    return failure.text


def check_activity_loop(update_icon_callback):
    """Monitor activity and manage model state."""
    last_loaded = None
    last_persistent = None
    last_provider = Config.get("provider", "local")  # track provider to react to a local<->API switch
    last_log_ts = 0.0
    loading_lock = threading.Lock()
    loading_in_progress = False

    def start_model_async(reason: str, announce: str = ""):
        nonlocal loading_in_progress
        if _engine_start_refusal():
            return
        with loading_lock:
            if loading_in_progress or tray_context.model_loaded:
                return
            loading_in_progress = True
        if announce:
            print(announce)
            log("Tray", announce)

        def _runner():
            nonlocal loading_in_progress
            try:
                model = Config.get("model")
                # Fix: Retrieve context window and gpu layers from config
                n_ctx = Config.get("n_ctx", 8192)
                gpu_layers = Config.get("gpu_layers", 99)
                # -1 = AUTO: keep it -1 so the backend omits -ngl and llama.cpp auto-fits layers to VRAM
                # (offload overflow to CPU) instead of forcing all layers and aborting when it won't fit.
                
                started = server_mgr.start_server(
                    model_path=server_mgr.ensure_model_present(model),
                    port=8080,
                    n_ctx=n_ctx,
                    n_gpu_layers=gpu_layers
                )
                log("Tray", f"{reason} start_server result: {started}")
                if started:
                    tray_context.set_model_loaded(True)
                    log("Tray", f"Model loaded ({reason}).")
                else:
                    log("Tray", f"Failed to start server ({reason}).")
            finally:
                with loading_lock:
                    loading_in_progress = False
        threading.Thread(target=_runner, daemon=True).start()

    def emit_model_state():
        try:
            from vaf.harness.web_interface import get_web_interface
            provider = Config.get("provider", "local")
            loaded_for_ui = tray_context.model_loaded if provider == "local" else True
            get_web_interface().push_update({
                "type": "model_state",
                "loaded": loaded_for_ui,
                "persistent": tray_context.is_persistent(),
                "provider": provider
            })
        except Exception:
            pass

    while not tray_context.should_exit:
        is_loaded = tray_context.model_loaded
        is_persistent = tray_context.is_persistent()
        is_active = tray_context.is_active()
        time_since_last = time.time() - tray_context.last_heartbeat
        time_since_disconnect = time.time() - tray_context.last_websocket_disconnect
        time_since_ws_activity = time.time() - tray_context.last_websocket_activity
        has_websocket = tray_context.active_websockets > 0
        telegram_grace = tray_context.has_recent_telegram_activity()

        # Unified "user really away" signal = the local user is idle past the unload window, using the
        # SAME alias-merged per-user idle logic the thinking run uses (the local admin is logical None).
        # NOTE: do NOT read a single scope key here — get_last_interaction(None) only reads "default",
        # which missed the real admin scope and unloaded the model while the user was actively chatting.
        unload_idle_min = float(Config.get("model_unload_idle_minutes", 30) or 30)
        try:
            from vaf.core.thinking_mode import get_idle_user_scope_ids as _idle_ids
            really_away = None in _idle_ids(unload_idle_min)
        except Exception:
            really_away = False   # fail safe: keep the model loaded
        # Never unload while a thinking run is active or imminently due (think first, then unload).
        try:
            from vaf.core.thinking_mode import should_defer_model_unload as _sdmu
            thinking_defer = bool(_sdmu())
        except Exception:
            thinking_defer = False

        # Is actual WORK running right now? This is the one thing the idle watchdog never
        # asked. Its signals were "is a browser attached" (is_active) and "has the user typed
        # lately" (really_away) - both are about the USER, not about the machine. On
        # 2026-07-20 a long tool call was in flight while the user had not typed for a while,
        # so really_away won, the model was unloaded mid-run, and the request storm that
        # followed is what the user saw as the app being stuck.
        # Work is the opposite of idle: while it runs, nothing may pull the model out.
        work_busy, work_reason = _work_in_flight()

        # Collect any llama-server child a previous stop gave up waiting for. Unreaped killed
        # children linger as zombies for the life of this long-running process (two were left
        # behind by the 2026-07-20 incident); poll() is non-blocking, so this is free.
        try:
            from vaf.core.backend import reap_abandoned_children
            _reaped = reap_abandoned_children()
            if _reaped:
                log("Tray", f"Reaped {_reaped} abandoned llama-server child process(es)")
        except Exception:
            pass

        # Check provider type - any non-local provider is an API/cloud provider and needs no local model.
        # Kept provider-agnostic on purpose: a hardcoded allowlist used to omit newer providers (e.g.
        # `veyllo`), which made the tray load a phantom local model while in API mode.
        provider = Config.get("provider", "local")
        # An installation without local models (inference_profile = api) never wants the
        # local model loaded: the same unload, and no load, as with an API provider.
        from vaf.core.inference_profile import local_inference_allowed
        is_cloud_provider = provider != "local" or not local_inference_allowed()

        # Provider switched at runtime -> manage the local model directly. The steady-state unload branch
        # below is gated on `not is_cloud_provider`, so a model loaded BEFORE a switch to a cloud/API
        # provider would otherwise stay warm forever. Free it here (level-triggered: retried each tick, and
        # deferred only while a thinking run is active), and (re)load it when switching back to local.
        # work_busy is checked here for the same reason the idle branch below checks it: a task,
        # a sub-agent or a live call may still be using this model, and "the main provider is
        # cloud" says nothing about that. It was survivable while the thinking deferral happened
        # to block this branch almost permanently; now that the deferral correctly steps aside for
        # a cloud run, this branch actually fires and needs the guard its sibling already had.
        #
        # It also REPLACES a separate "dedicated local voice lane" term that used to sit here
        # (voice_agent_provider == "local" AND a websocket is connected). That term was both
        # redundant and harmful. Redundant, because an actually running call is what
        # _work_in_flight reports as "Voice call", from the call registry, intersected with the
        # live sockets. Harmful, because a connected websocket is not a call: it is true for as
        # long as the app is open, so the model was pinned permanently - the exact shape the
        # review of the _VOICE_CALLS term called "uniquely dangerous ... would pin the model
        # forever and silently switch off idle unloading altogether". A call that has NOT started
        # needs no reservation: voice_call_start loads the voice GGUF itself
        # (voice_model.ensure_voice_model_async) and the window shows a loading state and
        # re-sends the start once the model reports ready. See docs/agents/VOICE_AGENT.md.
        if (is_cloud_provider and tray_context.model_loaded
                and not thinking_defer and not work_busy):
            why = f"Cloud provider '{provider}' active" if provider != "local" else "Profile api"
            log("Tray", f"{why} - unloading local model to free memory.")
            try:
                server_mgr.stop_server(force_external=True)
            except Exception as e:
                log("Tray", f"Model unload error: {e}")
            tray_context.set_model_loaded(False)
            update_icon_callback("active" if has_websocket else "idle")
            emit_model_state()
            last_provider = provider
            time.sleep(1)
            continue
        if (not is_cloud_provider) and provider != last_provider and not tray_context.model_loaded:
            log("Tray", "Provider switched to local — loading model...")
            start_model_async("Provider->local")
        last_provider = provider

        # For cloud providers, "ready" means we have a WebSocket connection
        # For local providers, "ready" means model is loaded
        is_ready = has_websocket if is_cloud_provider else is_loaded
        
        if is_persistent:
            if not is_loaded and not is_cloud_provider:
                start_model_async("Persistent", "Persistent mode enabled. Loading model...")
            update_icon_callback("persistent")
        else:
            # Keep the local model warm while a thinking run is active/due (think first, then unload), OR
            # while the app is actively used — UNLESS the user is REALLY away (no message for
            # model_unload_idle_minutes), in which case "active" (e.g. WebUI just sitting open) no longer
            # keeps it warm.
            # work_busy is unconditional on purpose: it is NOT gated on really_away, because
            # "the user has not typed for a while" says nothing about whether the machine is
            # busy on their behalf.
            keep_warm = thinking_defer or work_busy or ((not really_away) and (is_active or telegram_grace))
            if keep_warm:
                if not is_loaded and not is_cloud_provider:
                    reason = ("Thinking" if (thinking_defer and not (is_active or telegram_grace))
                              else (work_reason or "Activity") if work_busy else "Activity")
                    start_model_async(reason, f"{reason} detected. Loading model...")
                update_icon_callback("active")
            elif is_loaded and not is_cloud_provider:
                # Not warm and thinking has nothing to do -> consider unloading the local model.
                # Trigger: the user is REALLY away (last message), or the legacy ws-idle fallback. Server/
                # headless never reaches here (the unload watchdog only runs in the desktop tray).
                no_web = tray_context.active_websockets == 0
                had_web = tray_context.last_websocket_disconnect > 0 or tray_context.last_websocket_activity > 0
                ws_idle = (
                    (had_web and time_since_ws_activity > tray_context.idle_timeout and time_since_disconnect > tray_context.idle_timeout)
                    or (not had_web and time_since_last > tray_context.idle_timeout)
                )
                if really_away or (no_web and ws_idle and not telegram_grace):
                    why = f"user away >{unload_idle_min:.0f}min" if really_away else f"ws idle {tray_context.idle_timeout}s"
                    print(f"Idle ({why}) reached. Unloading model...")
                    log("Tray", f"Idle ({why}) reached. Unloading model (loaded={is_loaded}).")
                    server_mgr.stop_server(force_external=True) # We own it effectively here
                    tray_context.set_model_loaded(False)
                    log("Tray", "Model unloaded.")
                    update_icon_callback("idle")
                else:
                    update_icon_callback("active" if is_ready else "idle")
            else:
                # Show "active" if ready (cloud: websocket connected, local: model loaded)
                update_icon_callback("active" if is_ready else "idle")

        if time.time() - last_log_ts >= 60:
            last_log_ts = time.time()
            state_line = (
                f"IdleCheck state: loaded={tray_context.model_loaded} "
                f"persistent={is_persistent} ws={tray_context.active_websockets} "
                f"lastHeartbeat={time_since_last:.1f}s lastWs={time_since_ws_activity:.1f}s "
                f"lastDisconnect={time_since_disconnect:.1f}s telegramGrace={telegram_grace} "
                # Without this the busy term is invisible: it only ever prints when it causes
                # a LOAD, so a term stuck at True would keep the model pinned and leave no
                # trace in the very log this incident was reconstructed from.
                f"work={work_reason or '-'}"
            )
            log("Tray", state_line)
            try:
                logger.info(state_line)
            except Exception:
                pass

        if last_loaded is None or last_loaded != tray_context.model_loaded or last_persistent != is_persistent:
            emit_model_state()
            last_loaded = tray_context.model_loaded
            last_persistent = is_persistent
                
        time.sleep(1)


def open_webui(icon_or_item=None, item=None):
    """Show the VAF desktop window (or bring it to the front if already open)."""
    logger.info("[Tray] open_webui called")
    try:
        from vaf.harness import desktop_window as _dw
        _dw.show()
        return
    except Exception as e:
        logger.warning("[Tray] open_webui: desktop_window unavailable (%s), falling back to browser", e)

def toggle_persistence(icon=None, item=None):
    """Pystray passes (icon, item); Rumps passes (sender). Accept both."""
    new_state = not tray_context.is_persistent()
    tray_context.set_persistent(new_state)
    if item is not None and hasattr(item, "state"):
        item.state = new_state

def _own_children() -> list:
    """This process's direct children (psutil.Process objects), or [] without psutil. Not
    Python's own library helper: it ignores SIGTERM and ends with this process, so stopping it
    would only hold up the quit for the grace period."""
    try:
        import psutil
        from vaf.core.python_start import library_helper_pid
        helper = library_helper_pid()
        return [c for c in psutil.Process().children(recursive=False) if c.pid != helper]
    except Exception:
        return []


def _stop_what_we_started(children) -> None:
    """Stop each child this instance started, with its whole tree and group.

    Replaces `pkill -f "python.*vaf.main"` and `pkill -f "node.*VAF"`, which
    matched by NAME: they also ended a `vaf run` chat in another terminal,
    `vaf a2a session` processes, any shell whose command line mentioned
    vaf.main, and `vaf stop` itself - while missing the WhatsApp bridge
    whenever the install path had no upper-case "VAF" (every pip install).
    Parentage cannot be faked: what we started is ours. Each tree is stopped
    in parallel with Platform.terminate_process_tree (SIGTERM, grace, SIGKILL,
    the process group included), so the wait is one grace period, not one per
    child. Never raises."""
    from vaf.core.platform import Platform
    workers = []
    for child in children or []:
        try:
            if not child.is_running():
                continue
            t = threading.Thread(target=Platform.terminate_process_tree,
                                 args=(int(child.pid),), kwargs={"grace": 1.5}, daemon=True)
            t.start()
            workers.append(t)
        except Exception:
            continue
    deadline = time.monotonic() + 5.0
    for t in workers:
        t.join(timeout=max(0.0, deadline - time.monotonic()))


def _end_the_dashboard_that_started_us() -> None:
    """Close the terminal dashboard (`vaf tray` in a terminal) that started this
    instance, so it ends with the service instead of watching nothing. Only our
    own PARENT, and only when it is that dashboard (the tray entry point without
    --no-top): a shell, systemd, the `vaf start` launcher or a dashboard merely
    attached from another terminal is left alone. SIGTERM, as the old sweep
    sent: NOT SIGINT, because the dashboard answers Ctrl+C by stopping the
    tray's whole process group (main._stop_spawned_tray), and that group holds
    the Docker stop still running in the background. Never raises."""
    try:
        import psutil
        from vaf.core.instance import is_tray_entry
        parent = psutil.Process().parent()
        if parent is None:
            return
        argv = parent.cmdline()
        if not is_tray_entry(argv) or "--no-top" in argv:
            return
        parent.terminate()
    except Exception:
        pass


def quit_app(icon=None, item=None):
    """Handle quit action. Pystray passes (icon, item)."""
    # Disarm signal handlers so that a SIGTERM arriving during cleanup (a
    # `vaf stop` racing this quit, say) does not re-enter quit_app().
    # signal.signal() only
    # works in the main thread, and pystray invokes quit_app() from a worker
    # thread (notably on Windows), so guard against that to avoid a ValueError.
    import signal as _signal
    if threading.current_thread() is threading.main_thread():
        try:
            _signal.signal(_signal.SIGTERM, _signal.SIG_IGN)
            _signal.signal(_signal.SIGINT, _signal.SIG_IGN)
        except (ValueError, OSError):
            pass

    quit_began = time.monotonic()

    # Hard timeout: if cleanup hangs longer than 25s, force exit.
    # 25s gives Docker enough time to stop containers (can take 10-20s).
    def force_exit():
        time.sleep(25)
        print("Force quitting after timeout...")
        os._exit(1)
    threading.Thread(target=force_exit, daemon=True).start()

    print("Shutting down...")
    tray_context.should_exit = True

    # Cancel our own stack start before anything else looks at the stack: a start
    # still running would otherwise bring containers up behind the stop, and a
    # container it starts after this point would read as a NEW instance to the
    # StartedAt referee below (vaf/core/service_stack.py cancel_start).
    try:
        from vaf.core.service_stack import cancel_start
        cancel_start()
    except Exception:
        pass

    # What this instance started, taken NOW: the Docker stop below runs as a child
    # too and must outlive this process, so it must not be on the list.
    started_by_us = _own_children()

    # The record is this process's; a clean exit takes it along. (A killed
    # process cannot, which is why readers verify the pid and the stopper
    # removes the record for the pid it killed.)
    try:
        from vaf.core import instance as _instance
        _instance.unregister()
    except Exception:
        pass

    # Stop pystray icon so the tray menu disappears immediately.
    if icon is not None:
        try:
            icon.stop()
        except Exception:
            pass

    # Docker stop is slow (10-20s) — run it in the background so it does not
    # block the rest of the cleanup sequence.  The 25s force_exit gives it
    # enough headroom to finish before we call os._exit(0).
    #
    # REFEREE against the restart race: a person stopping and quickly
    # restarting VAF races this background stop against the NEW instance's
    # startup - the new instance brings the stack up, then this thread from
    # the dying process pulls every container down again, and the user finds
    # the whole stack "mysteriously" dead minutes later (measured live three
    # times in one evening, startup_trace: stack up 06:00:57, stopped
    # 06:06:54 by the old instance, never restarted). The container's own
    # StartedAt is the referee: (re)started AFTER this shutdown began means a
    # new instance owns the stack now, and this stop stands down.
    _shutdown_began_utc = datetime.now(timezone.utc)

    def _stack_restarted_since_shutdown() -> bool:
        try:
            from vaf.core.service_stack import resolve_docker_exe
            r = subprocess.run(
                [resolve_docker_exe(), "inspect", "vaf-memory-db",
                 "--format", "{{.State.StartedAt}}"],
                capture_output=True, text=True, timeout=10,
            )
            raw = (r.stdout or "").strip()
            if r.returncode != 0 or not raw:
                return False
            from vaf.core.containers import parse_docker_time
            return parse_docker_time(raw) > _shutdown_began_utc
        except Exception:
            return False

    def _stop_docker():
        try:
            if _stack_restarted_since_shutdown():
                print("Docker stack stop skipped: a new VAF instance restarted the stack")
                return
            # The per-user browser containers are created with `docker run`, so the
            # compose stop never sees them; this process's pool stops the ones it
            # started or adopted (vaf/core/browser_pool.py stop_known_instances).
            # CONCURRENTLY with the stack stop: the browsers may take their full
            # budget, and the stack must not wait behind them past this quit's bound.
            def _stop_browsers():
                try:
                    from vaf.core.browser_pool import stop_known_instances
                    stop_known_instances()
                except Exception as e:
                    print(f"Error stopping browser instances: {e}")

            # The sandbox environments are `docker run` containers too, invisible to
            # compose stop; one still running keeps its memory for days. A busy one (a
            # `vaf env exec` in another terminal) is left running. A thread of their
            # own: behind the browsers they would start only after those used up their
            # budget, and the os._exit below would cut them off.
            def _stop_environments():
                try:
                    from vaf import get_environment_manager
                    get_environment_manager().stop_all_at_quit()
                except Exception as e:
                    print(f"Error stopping sandbox environments: {e}")
            browsers = threading.Thread(target=_stop_browsers, daemon=True)
            environments = threading.Thread(target=_stop_environments, daemon=True)
            browsers.start()
            environments.start()
            stop_memory_stack(still_ours=_no_other_instance_serves)
            for worker in (browsers, environments):
                worker.join(timeout=max(0.0, 18.0 - (time.monotonic() - quit_began)))
        except Exception as e:
            print(f"Error stopping memory stack: {e}")
    docker_stop = threading.Thread(target=_stop_docker, daemon=True)
    docker_stop.start()

    # Stop uvicorn Web Server (API Backend on port 8001)
    global uvicorn_server
    if uvicorn_server:
        try:
            uvicorn_server.should_exit = True
            print("Web server (uvicorn) shutdown signal sent")
        except Exception as e:
            print(f"Error stopping web server: {e}")

    # Stop local llama-server
    try:
        server_mgr.stop_server(force_external=True)
    except Exception as e:
        print(f"Error stopping llama-server: {e}")

    # Close the desktop window (causes webview.start() to return on main thread)
    try:
        from vaf.harness import desktop_window as _dw
        _dw.destroy()
    except Exception:
        pass

    # The agent's background host commands end with VAF (vaf/core/processes.py). Their
    # atexit hook would do it, but this function leaves through os._exit below, which runs
    # no atexit hooks at all.
    try:
        from vaf.core.processes import terminate_all as _terminate_background
        _terminate_background()
    except Exception:
        pass

    # What is still running of what this instance started (the WhatsApp bridge,
    # sub-agent and workflow children, MCP servers), and the dashboard that
    # started this instance.
    _stop_what_we_started(started_by_us)
    _end_the_dashboard_that_started_us()

    # Wait for the Docker stop, bounded well inside the 25 s force_exit. It used to be
    # left to a 2 s sleep, which was enough only because the `compose stop` child
    # outlives this process: a step after it in the same thread (the second pass, the
    # browser instances) would have been cut off by os._exit. A stop still running at
    # the bound keeps going as its own process, as before.
    docker_stop.join(timeout=max(2.0, 18.0 - (time.monotonic() - quit_began)))

    os._exit(0)


def on_config_changed(key, value, old_value=None):
    """Handle dynamic config changes."""
    if key in local_engine.ENGINE_KEYS:
        # Seen here already: the file poll must not report the same change a second time
        # (a second restart is a second vLLM load).
        _last_network_config[key] = value
    # The engine, its model, the context size or the GPU layers changed -> restart the local
    # engine with the new values. Only for a key the RUNNING engine reads (a GGUF choice
    # means nothing to vLLM, a vllm_ key nothing to llama.cpp): a restart costs a model load.
    if key in local_engine.RESTART_KEYS and local_engine.restarts_running_engine(key):
        def _restart_llama():
            time.sleep(1)  # let config save finish
            from vaf.core.config import Config
            provider = Config.get("provider", "local")
            if provider != "local":
                return  # cloud providers don't use the local engine
            n_ctx = Config.get("n_ctx", 8192)
            gpu_layers = Config.get("gpu_layers", 99)
            # -1 = AUTO: keep it -1 so the backend omits -ngl and llama.cpp auto-fits layers to VRAM
            # (offload overflow to CPU) instead of forcing all layers and aborting when it won't fit.
            model = Config.get("model")
            msg = f"Config changed ({key}={value}). Restarting the local engine ({local_engine.current()})"
            if key == "model":
                msg += f" with model {model}"
            msg += f" (n_ctx={n_ctx}, gpu_layers={gpu_layers})..."
            log("Tray", msg)
            
            # Audit log
            try:
                from vaf.core.user_notifications import append_notification
                from vaf.core.config import get_local_admin_scope_id
                append_notification(
                    user_scope_id=str(get_local_admin_scope_id()),
                    kind="system",
                    title="AI Model reload triggered",
                    status="success",
                    summary=f"Configuration change: {key}={value}\nRestarting local inference engine."
                )
            except: pass

            try:
                server_mgr.stop_server(force_external=True)
                tray_context.set_model_loaded(False)
                time.sleep(1)
                model_path = server_mgr.ensure_model_present(model)
                started = server_mgr.start_server(model_path=model_path, port=8080, n_ctx=n_ctx, n_gpu_layers=gpu_layers)
                if started:
                    tray_context.set_model_loaded(True)
                    log("Tray", "llama-server restarted successfully with new settings.")
                else:
                    log("Tray", "llama-server restart failed.")
            except Exception as e:
                log("Tray", f"llama-server restart error: {e}")
        threading.Thread(target=_restart_llama, daemon=True).start()

    # Network binding changes → restart uvicorn (which serves the web interface too).
    # Enabling LAN flips several of these keys in one save; _schedule_network_restart coalesces the burst
    # into a SINGLE serialized restart (no concurrent teardown of uvicorn).
    elif key in NETWORK_RESTART_KEYS:
        _schedule_network_restart(key, value)

    # Who is admitted changed (an admin's VPN settings). The access check reads the
    # settings on every request, so nothing restarts; only the OS firewall is re-applied
    # for the new networks. Off the observer's thread: it may wait for a password dialog.
    elif key in NETWORK_ADMISSION_KEYS:
        def _reapply_firewall():
            time.sleep(0.5)  # let the config save finish
            try:
                from vaf.network.firewall import apply_lan_firewall
                apply_lan_firewall(log=lambda msg: log("Tray", msg))
            except Exception as e:
                log("Tray", f"Firewall re-apply error: {e}")
        threading.Thread(target=_reapply_firewall, daemon=True, name="vaf-firewall-reapply").start()

    # Provider or API key changed -> apply to the already-running agents live (no VAF
    # restart), so finishing onboarding with a cloud key (or switching provider in
    # Settings) takes effect immediately and no local GGUF is downloaded. The key VALUE
    # is never logged.
    #
    # EVERY agent, not `web_interface.agent_instance`. That pointer is the harness's
    # CONTROL channel and is assigned by the headless runner's worker 1 only; with
    # `parallel_main_workers = 5` the other four kept the old key until a restart, which
    # is exactly how a wrong key could be saved while the previous one kept answering.
    elif key == "provider" or key.startswith("api_key_"):
        def _apply_provider():
            time.sleep(0.5)  # let the config save finish
            try:
                from vaf.core.agent import reload_all_api_backends
                n = reload_all_api_backends(force=key.startswith("api_key_"))
                if n:
                    log("Tray", f"Provider/key change applied to {n} running agent(s).")
            except Exception as e:
                log("Tray", f"Provider apply error: {e}")
        threading.Thread(target=_apply_provider, daemon=True).start()

# Last known network config (read from file by poll thread) so CLI changes in another process are picked up
_last_network_config = {}
# Watched by the same poll: `vaf engine` in a terminal switches the engine, and the tray is
# what restarts the server for it.
_POLLED_KEYS = (*NETWORK_RESTART_KEYS, *NETWORK_ADMISSION_KEYS, *local_engine.ENGINE_KEYS)

def _seed_network_config():
    """Remember the network settings as they are at start, so the poll reports only changes."""
    cfg = Config.load()
    for key in _POLLED_KEYS:
        _last_network_config[key] = cfg.get(key, Config.DEFAULTS.get(key))


def _config_file_poll_loop():
    """Poll config file every 25s; if a network setting changed in another process (e.g. 'vaf server on'
    or 'vaf server networks allow' in the CLI), hand it to on_config_changed like a save in this one."""
    while True:
        time.sleep(25)
        try:
            cfg = Config.load()
            for key in _POLLED_KEYS:
                new_val = cfg.get(key, Config.DEFAULTS.get(key))
                old_val = _last_network_config.get(key)
                if new_val != old_val:
                    on_config_changed(key, new_val, old_val)
                    _last_network_config[key] = new_val
        except Exception as e:
            logger.debug("Config poll failed: %s", e)

# ==========================================
# Cross-Platform Implementation (Pystray)
# ==========================================
# NOTE: rumps (macOS-only) was removed — it conflicts with pywebview for main-thread ownership.
# pystray runs detached (background thread); pywebview owns the main thread on all platforms.

pystray = None


def _load_pystray() -> None:
    """Import pystray, which connects to the display while it is imported: a VAF without a
    window does that only when it opens one. A machine without a display raises more than
    ImportError there (Xlib.error.DisplayNameError), so everything is caught; VAF then has no
    icon."""
    global pystray
    if pystray is not None:
        return
    try:
        import pystray as _pystray
        pystray = _pystray
        logger.info("[Tray] Using pystray for tray icon")
    except Exception as e:
        logger.warning("[Tray] pystray not available (%s) - tray icon disabled", e)


if os.environ.get("VAF_NATIVE_WRAPPER") != "1":
    _load_pystray()

def create_image(color_name):
    """Create PIL Image for pystray icon."""
    path = get_icon_path(color_name)
    if path:
        # Eagerly decode and detach from the file. pystray resizes this image
        # lazily from its own setup thread; a bare Image.open() stays bound to the
        # PNG file, and that deferred cross-thread read can race a concurrent icon
        # rewrite -> "AssertionError: self.png is None" and no tray icon.
        # convert("RGBA") forces the decode now and returns an in-memory copy.
        img = Image.open(path).convert("RGBA")
        # Windows: taskbar expects 16x16 or 32x32 (see docs/platform/SYSTEM_TRAY.md)
        if platform.system() == "Windows" and (img.width > 32 or img.height > 32):
            img = img.resize((32, 32), Image.Resampling.LANCZOS)
        return img
    return Image.new('RGBA', (32, 32), (255, 0, 0, 255))  # Fallback


def _web_ui_url() -> str:
    """The web interface's address in the desktop window: the backend's plain local port
    (binding.frontend_port: 8005 with TLS on, else 8001), never the HTTPS proxy, whose port is
    for other devices and whose certificate QtWebEngine refuses."""
    from vaf.network.binding import frontend_port
    return f"http://127.0.0.1:{frontend_port()}"


def _wait_for_web_ui(timeout_s: float = 60.0) -> str:
    """The web interface's address, once the backend there answers ``GET /api/version`` (or
    when ``timeout_s`` has passed: the window then shows the page's own error or reconnect)."""
    import urllib.request
    deadline = time.monotonic() + timeout_s
    while True:
        url = _web_ui_url()
        try:
            with urllib.request.urlopen(f"{url}/api/version", timeout=2) as answer:
                if getattr(answer, "status", 200) < 500:
                    return url
        except Exception:
            pass
        if time.monotonic() >= deadline:
            log("Tray", f"The backend did not answer on {url} within {timeout_s:.0f}s; opening it anyway")
            return url
        time.sleep(0.5)


# How long the window opener waits for run_app to create the desktop window. Without
# pywebview there is none, and the browser opens instead.
WINDOW_WAIT_S = 30.0


def _open_window_when_served(browser: bool = True) -> None:
    """Send the desktop window from its splash to the web interface once the backend serves it,
    and show it, when ``web_ui_enabled`` is on. While VAF's own web interface is still being
    built (a fresh checkout, right after an update) the backend answers its pages with the
    splash and a reload every 5 seconds, so the window needs no second wait for that. Without a
    window the browser opens instead, unless ``browser`` is off (whoever asked for the window
    then hears that there is none)."""
    url = _wait_for_web_ui()
    log("Tray", f"Web interface served at {url}")
    if not Config.get("web_ui_enabled", True):
        return
    try:
        from vaf.harness import desktop_window as _dw
        # The backend can answer before run_app has created the window, and navigate() and
        # show() do nothing before that.
        if not _dw.wait_for_window(WINDOW_WAIT_S):
            raise RuntimeError(f"no desktop window after {WINDOW_WAIT_S:.0f}s")
        _dw.navigate(url)
        _dw.show()
        log("Tray", f"Desktop window navigated to {url}")
    except Exception as _dw_err:
        if not browser:
            log("Tray", f"Desktop window unavailable ({_dw_err})")
            return
        log("Tray", f"Desktop window unavailable ({_dw_err}), opening the browser")
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception as _wb_err:
            log("Tray", f"The browser could not be opened either: {_wb_err}")


def run_headless():
    """Run VAF's backend (which serves the web interface) without a window and tray icon: `vaf
    start`, the systemd unit, the macOS menu-bar app. A window can be asked for later
    (_wait_without_window)."""
    # Started from a terminal a finished sub-agent ran in, the service would take itself for one.
    from vaf.core.platform import scrub_inherited_subagent_env
    scrub_inherited_subagent_env()
    # Before anything of this start takes effect, as in run_app.
    lock_socket = check_singleton()
    if not lock_socket:
        print("[VAF] Singleton check failed (another instance running)")
        return
    clear_log()
    log("Tray", "run_headless called")
    print("[VAF] Running headless (no window, no tray icon)")
    
    # Register config observer
    Config.add_observer(on_config_changed)
    _seed_network_config()
    threading.Thread(target=_config_file_poll_loop, daemon=True).start()

    # This process is the instance now: record it for `vaf stop`, `vaf status`
    # and the updater's restart (vaf/core/instance.py). After the singleton
    # check, so a refused second instance never overwrites the first's record.
    from vaf.core import instance as _instance
    _instance.register(_instance.MODE_HEADLESS)
    
    # Start Memory stack
    threading.Thread(target=ensure_memory_stack_up, daemon=True).start()

    # Start Garbage Collector
    from vaf.core.garbage_collector import GarbageCollector
    GarbageCollector.get_instance().start()

    # Start Web Server
    print("[VAF] Starting Web Server thread...")
    t = threading.Thread(target=start_uvicorn, daemon=True)
    t.start()
    
    # Start Headless Agent Loop
    print("[VAF] Starting Agent thread...")
    _start_agent_runner()
    
    # Start command listener. Known before it: this VAF has no window to wait for, so a request
    # that comes before the main thread waits below is one to open it.
    global _without_window
    _without_window = True
    t_cmd = threading.Thread(target=command_listener, args=(lock_socket,), daemon=True)
    t_cmd.start()
    
    print("[VAF] Headless mode active. Waiting for termination signal...")
    try:
        _wait_without_window()
    except (KeyboardInterrupt, SystemExit):
        print("[VAF] Shutting down headless mode...")
        quit_app(None)


# The tray icon while there is one, and the state it shows.
_icon = None
_icon_state = None
_activity_loop_started = False


def _update_icon(state: str) -> None:
    """Show `state` (idle, active, persistent) in the tray icon."""
    global _icon_state
    icon = _icon
    if icon is None or state == _icon_state or state not in ("idle", "active", "persistent"):
        return
    _icon_state = state
    icon.icon = create_image(state)
    logger.info("[Tray] Icon state -> %s", state)


def _start_icon() -> None:
    """The tray icon and, once per process, the loop that keeps the local model loaded or
    unloads it and shows that in the icon."""
    global _icon, _icon_state, _activity_loop_started
    print("[Tray] Initializing Pystray icon...")
    log("Tray", "Initializing System Tray Icon...")
    if not pystray:
        log("Tray", "pystray not available - skipping tray icon, starting desktop window only")
        return
    if not _activity_loop_started:
        _activity_loop_started = True
        threading.Thread(target=check_activity_loop, args=(_update_icon,), daemon=True).start()
    try:
        menu = pystray.Menu(
            pystray.MenuItem("Status: Idle", lambda icon, item: None, enabled=False),
            pystray.MenuItem("Open WebUI", open_webui, default=True),
            pystray.MenuItem("Persistent Server", toggle_persistence, checked=lambda item: tray_context.is_persistent()),
            pystray.MenuItem("Quit", quit_app)
        )
        icon = pystray.Icon("VAF", create_image("idle"), "VAF", menu)
        # Detached: the main thread belongs to pywebview.
        _tray_startup_log("Tray icon.run_detached() starting")
        print("[Tray] Starting Tray Icon detached (background thread)...")
        log("Tray", "Starting pystray detached (background thread)")
        icon.run_detached()
        icon.visible = True
    except Exception as e:
        # The icon asks the desktop's services, which can refuse (measured: no notification
        # service on the session bus). The window does not need it.
        logger.warning("[Tray] no tray icon: %s", e)
        log("Tray", f"No tray icon: {e}")
        return
    _icon_state = "idle"
    _icon = icon


def _put_the_icon_away() -> None:
    """Take the icon off the desktop after its window failed. In a thread, and nobody waits for
    it: with the display gone pystray's X11 icon waits for its dead loop forever. NAMED BOUNDARY:
    the AppIndicator icon is served by the GUI loop that just ended, so when only the window
    failed it can stay, dead, until VAF ends."""
    global _icon
    icon, _icon = _icon, None
    if icon is None:
        return

    def _away():
        try:
            icon.visible = False
            icon.stop()
        except Exception:
            pass
    threading.Thread(target=_away, daemon=True).start()


def _run_icon_and_window(browser: bool = True) -> None:
    """The tray icon and the desktop window, for a VAF that starts with them (run_app) and for
    one asked for them later (_wait_without_window). On the main thread; blocks until the GUI
    loop ends and raises what it raises. The display platform was decided when this module was
    imported, before any toolkit could load, and desktop_window.init() asks it again.
    `browser`: open the browser when no window comes."""
    # Sends the window from its splash to the web interface once the backend serves it (it serves
    # the pages itself, vaf/harness/ui_bundle.py; there is no frontend process to start).
    print("[Tray] Starting window thread...")
    threading.Thread(target=_open_window_when_served, args=(browser,), daemon=True).start()

    _load_pystray()
    _start_icon()

    # The window opens on a self-contained SPLASH (loading screen), not the web interface's URL:
    # the backend may not be listening yet.
    media = Path(__file__).parent / "media"
    try:
        splash = (media / "splash.html").read_text(encoding="utf-8")
    except Exception:
        splash = None
    from vaf.harness import desktop_window as _dw
    _dw.init(_web_ui_url(), title="VAF", html=splash)
    _tray_startup_log("pywebview window created, starting GUI loop")
    log("Tray", "Starting pywebview GUI loop (main thread)")
    # Window/taskbar icon: prefer a .ico on Windows (the native window icon wants one),
    # fall back to the high-res PNG (Linux/macOS). vaf_icon_v6.ico is generated from the
    # logo at install time; app_icon.ico is the committed fallback.
    candidates = [media / "logo_original.png"]
    if platform.system() == "Windows":
        candidates = [media / "vaf_icon_v6.ico", media / "app_icon.ico", *candidates]
    _dw.start(icon_path=next((str(p) for p in candidates if p.exists()), None))


def run_app():
    global _no_more_window
    # The tray IS the main app's process: launched from a contaminated shell
    # (e.g. a finished coder's terminal), inherited child markers make the
    # backend believe it is a sub-agent and kill every spawn silently.
    from vaf.core.platform import scrub_inherited_subagent_env
    scrub_inherited_subagent_env()
    _tray_startup_log("Tray run_app started (Pystray)")
    # Singleton check, before anything of this start takes effect: the startup log, the settings
    # observer and the poll belong to the VAF that runs.
    lock_socket = check_singleton()
    if not lock_socket:
        _tray_startup_log("Tray singleton failed (another instance running) - exiting")
        from vaf.cli.cmd.service import join_running
        join_running()
        return
    clear_log()
    log("Tray", "run_app called (Pystray)")
    # Register config observer
    Config.add_observer(on_config_changed)
    # So CLI "vaf server on" (other process) is picked up: poll config file every 25s
    _seed_network_config()
    threading.Thread(target=_config_file_poll_loop, daemon=True).start()

    print("[Tray] Singleton check passed")
    log("Tray", "Singleton check passed")

    # This process is the instance now: record it for `vaf stop`, `vaf status`
    # and the updater's restart, which brings a windowed VAF back windowed
    # (vaf/core/instance.py). After the singleton check, so a refused second
    # instance never overwrites the first's record.
    from vaf.core import instance as _instance
    _instance.register(_instance.MODE_TRAY)

    # Start the service stack (Postgres, Redis, STT, Gotenberg, ...) automatically if Docker is available
    threading.Thread(target=ensure_memory_stack_up, daemon=True).start()

    # Start Garbage Collector
    from vaf.core.garbage_collector import GarbageCollector
    GarbageCollector.get_instance().start()

    # Initialize SpeechManager on Main Thread to avoid COM issues
    try:
        log("Tray", "Initializing SpeechManager (Main Thread)...")
        from vaf.core.speech import SpeechManager
        SpeechManager.get_instance()
        log("Tray", "SpeechManager initialized")
    except Exception as e:
        log("Tray", f"SpeechManager init failed: {e}")

    # Start Web Server
    print("[Tray] Starting Web Server thread...")
    log("Tray", "Spawning Web Server thread...")
    t = threading.Thread(target=start_uvicorn, daemon=True)
    t.start()

    # Start Headless Agent Loop (for Web UI processing)
    print("[Tray] Starting Agent thread...")
    log("Tray", "Spawning Agent thread...")
    _start_agent_runner()

    # Start command listener (a second start asks it for the window)
    threading.Thread(target=command_listener, args=(lock_socket,), daemon=True).start()

    try:
        _run_icon_and_window()
    except ImportError:
        # pywebview not installed: the icon stays, the browser shows the web interface
        _tray_startup_log("pywebview not installed, running in browser-only mode")
        log("Tray", "pywebview not available - browser mode (main thread waiting)")
        _no_more_window = _instance.WINDOW_NOT_INSTALLED
        while not tray_context.should_exit:
            time.sleep(1)
    except Exception as e:
        _go_on_without_window(str(e) or type(e).__name__)
        _wait_without_window()      # nothing opens another one; it waits for the end
    # A loop that ends without an error ends VAF here, unlike one opened later: Ctrl+C on a VAF
    # started in a terminal ends the loop this way.
    _tray_startup_log("Tray main loop ended (normal quit)")

if __name__ == "__main__":
    run_app()
