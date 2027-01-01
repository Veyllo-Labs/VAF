# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Shared test isolation, plus the one helper eight dispatch tests need.

THE SUITE MUST NOT WRITE INTO THE DEVELOPER'S REAL STORES, and getting that right needs
more than one variable. `Platform` resolves ten directories; seven of them hang off
`Path.home()` and are therefore covered by running with a throwaway HOME. THREE ARE NOT:
`config_dir`, `data_dir` and `cache_dir` read `XDG_CONFIG_HOME` / `XDG_DATA_HOME` /
`XDG_CACHE_HOME`, which desktop sessions set INDEPENDENTLY of HOME. On a machine where
they are set, `HOME=$(mktemp -d) pytest` isolates nothing on those three axes - the runs
go straight into the real store, and both the house rule and the person applying it
believed otherwise.

That is not hypothetical. It produced a false SECURITY finding: 980 rows sat in a
literal-named channel-message store and were reported as user traffic orphaned by a
naming defect. They were suite output - 980 rows carrying two distinct message bodies,
one of them 653 times. The count was correct and answered a question nobody had asked.
Three further synthetic scope directories held ~3600 more rows. Same class as the earlier
incident where suite runs left synthetic security events in the production log and made
the dashboard's "threats blocked today" counter lie.

So the six store axes (`ISOLATED_ENV_AXES`) and, on a developer machine, HOME are
redirected when this file is IMPORTED, before collection and before any vaf module loads,
into one `vaf-test-*` root that is removed at exit. A session fixture is too late, for
three measured reasons: importing `vaf.harness.web_server` at collection appends startup-trace
lines to the caller's XDG data dir; `Config.APP_DIR` and the context archive freeze
`Path.home()` on first import; and a sampled third of the suite projected to about 970
tests that write `~/.vaf` (the sub-agent queue a running app's runner drains, the
learning store, `active_sessions.txt`) or `~/Documents/VAF_Projects`. Running with a
scratch HOME stays the house rule as the outer layer; a caller that already passes one is
left exactly as it is. Tests that need their own log dir still monkeypatch VAF_LOG_DIR
per-test. The counter-proof that this actually holds - including for directories a
future `Platform` axis might add - lives in `tests/test_suite_writes_nowhere_real.py`; it
is the half that makes this docstring more than a claim.

Named boundaries of the HOME redirect:

- Windows gets none: "the account's own home" is read from `pwd`, which Windows lacks.
  The suite runs there only on GitHub runners with a throwaway profile, and the house
  rule (USERPROFILE as well as HOME) stays.
- GitHub Actions keeps its real, throwaway home: only those runners have the checkout
  inside the home, the case scripts/hostile_env.py names under "WHAT IT CANNOT DO".
- No per-test "left a file under ~/Documents" check. Measured: 25 of 4803 sampled tests
  (about 80 suite-wide) write `Documents/VAF_Projects` through product lanes by design
  (the room workspace, the workflow engine, the session workspace). Failing them would
  mean editing about 80 tests or keeping an allowlist; a fresh home per session already
  removes both the risk to real data and the second-run failure.
- The tests that drive a real Chromium run on a developer machine and in ONE job on GitHub,
  `own-interface` in ci.yml. Playwright's browsers pass through the redirect as read-only
  input (see the block before `_SESSION_ROOT`). The jobs of the test matrix install neither
  those browsers nor `web/node_modules`, so there these tests skip: doing it on every one of
  them would repeat the same run. That job and the local gate set VAF_REQUIRE_CHROMIUM=1, with
  which a missing Chromium fails (tests/test_live_view_web.py).
- A run that brings its own XDG_CACHE_HOME (Linux) gets Playwright's rule unchanged: the
  browsers are looked for under that cache only, so such a run sets PLAYWRIGHT_BROWSERS_PATH
  itself or the browser tests skip.

THE SUITE ALSO NEVER CONNECTS TO VAF'S OWN SERVICE PORTS. In every test that drives a turn
the push fallback and the terminal heartbeat post to 127.0.0.1:8001; with the app open on
the same machine, test events reached it. The guard below refuses the ports of
`scripts/hostile_env.py` in every run; see the comment there.

AND NO TEST HAS A PERSON AT A TERMINAL. pytest's own capture gives every test an empty stdin,
its other modes (`-s`, `--capture=sys`, `--capture=tee-sys`) leave the developer's terminal to the
processes a test starts, and `-s` to the test too: a start of VAF then asked it to create an
admin account and waited, and `vaf run` attaches to a running service when a terminal is there.
`pytest_configure` below empties stdin for those modes; the debugger (`breakpoint()`, `--pdb`,
`--trace`) gets the terminal back while it is open.
"""
import pytest


# ── what happens after the summary line ─────────────────────────────────────────
# Measured on the Windows runner, sporadically: every test passed, the summary line was
# printed, about a hundred "[VAF] Stopping server" lines followed (each Agent a test built
# registered an exit handler; a process has one now, vaf/core/agent.py `_exit_cleanup`), and
# the step ended with exit code 1 and no traceback. Python
# does not let an exception in an exit handler change the exit status, so either pytest
# returned 1 or something ended the process from outside while the handlers ran. These two
# lines tell the next occurrence apart: the first is printed when the exit handlers START
# (registered last, so it runs first), the second when they are all done (registered
# first, so it runs last). A run that shows the first and not the second was killed in
# between; one that shows both with status 0 lost its exit code after Python.
import atexit as _atexit
import sys as _sys
import time as _time

_EXIT = {"status": None, "started": None}


def _exit_handlers_done():
    if _EXIT["started"] is None:
        return
    _sys.stderr.write(f"[conftest] exit handlers done after "
                      f"{_time.monotonic() - _EXIT['started']:.1f}s; pytest exit status "
                      f"{_EXIT['status']}\n")
    _sys.stderr.flush()


_atexit.register(_exit_handlers_done)


_TERMINAL = []          # the stdin that was replaced, for the debugger


def _empty_stdin():
    import os
    empty = os.open(os.devnull, os.O_RDONLY)
    os.dup2(empty, 0)
    os.close(empty)


def pytest_configure(config):
    if config.option.capture != "fd":
        import os
        _TERMINAL.append(os.dup(0))         # not inherited by a test's processes
        _empty_stdin()


def pytest_enter_pdb(config, pdb):
    if _TERMINAL:
        import os
        os.dup2(_TERMINAL[0], 0)


def pytest_leave_pdb(config, pdb):
    if _TERMINAL:
        _empty_stdin()


def pytest_sessionfinish(session, exitstatus):
    _EXIT["status"] = int(exitstatus)

    def _exit_handlers_start():
        _EXIT["started"] = _time.monotonic()
        _sys.stderr.write(f"[conftest] exit handlers start; pytest exit status {int(exitstatus)}\n")
        _sys.stderr.flush()

    _atexit.register(_exit_handlers_start)

# The environment axes that decide where VAF writes. VAF_LOG_DIR is VAF's own; the rest are
# the ones a throwaway HOME does NOT cover, and WHICH of them applies depends on the
# platform: Linux reads the XDG names, Windows reads %LOCALAPPDATA%/%APPDATA%, and macOS
# puts all three under Library inside HOME (so it needs none of these). All of them are
# redirected everywhere - a name the platform ignores costs nothing, and leaving it out
# costs a whole operating system.
#
# The Windows half was missing until CI said so. The first version of this isolation was
# measured on Linux and frozen as if the mapping were universal, so `data_dir` on Windows
# followed neither redirected mechanism and the suite kept writing into the real
# %LOCALAPPDATA%. Same shape as the count that started this: measured on one platform, read
# as an answer about all of them.
ISOLATED_ENV_AXES = (
    "VAF_LOG_DIR",
    "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",   # Linux
    "LOCALAPPDATA", "APPDATA",                              # Windows
)


# ── isolation at import, before collection ─────────────────────────────────────
# No vaf import may precede this block (see the module docstring for why a fixture is too
# late). Same shape as the standalone mode of tests/contract/conftest.py, which this file
# cannot import: that directory is vendored without its parent.
import errno as _errno
import importlib.util as _importlib_util
import os as _os
import shutil as _shutil
import socket as _socket
import tempfile as _tempfile
from pathlib import Path as _Path

# ── Playwright's browsers pass through the redirect, read-only ──────────────────
# Playwright finds its browsers in PLAYWRIGHT_BROWSERS_PATH, else in `<cache>/ms-playwright`,
# where `<cache>` is the redirected XDG_CACHE_HOME / LOCALAPPDATA once the block below ran.
# Every run would then look into an empty directory, and the tests that drive a real
# Chromium (`_launch_chromium` in tests/test_live_view_web.py) skipped on every developer
# machine, the CI gate included. So, before the redirect, the directory Playwright would have
# used is named in the variable: first for the home as found, then for the account's own
# home from the passwd entry (the same source as `_home_needs_redirect`), so a scratch HOME
# still reaches the browsers the developer installed. A value the caller set, "0" included,
# is kept; when no candidate exists nothing is set and those tests skip as before.
#
# The directory stays read-only input, so the isolation is as strong as it was:
# - A launch through Playwright's own executable validates the host first and then writes
#   `DEPENDENCIES_VALIDATED` into the browser's directory when that file is missing or older
#   than 30 days (`_validateHostRequirementsForExecutableIfNeeded`). Measured with Playwright
#   1.60 on a disposable copy of an installed headless shell: a missing file was created, one
#   dated 40 days back was rewritten, one dated 10 days back was left alone. So the
#   pass-through also sets PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS, and with it the same
#   runs wrote nothing. A launch by `executable_path` (the fallback in `_launch_chromium`)
#   never validates.
# - PLAYWRIGHT_SKIP_BROWSER_GC turns off the clean-up an install would run, which deletes
#   the browsers no installed Playwright points at. An uninstall ignores it (the driver
#   clears the variable before it deletes), so there the only protection is that nothing in
#   the tree runs Playwright's installer or uninstaller:
#   tests/test_playwright_browsers_pass_through.py refuses a tracked file that does.
# - The two directories Playwright writes into on its own (`ms-playwright/b` and
#   `ms-playwright/daemon`) ignore the variable and stay in the redirected cache.
# A caller who sets PLAYWRIGHT_BROWSERS_PATH chose the directory, and gets none of this.
def _playwright_browsers_dirs(environ, platform, homes) -> list:
    """Playwright's browser directories for each home in `homes`, in order, without
    duplicates; `[]` on a platform Playwright does not support. The rule is
    `defaultCacheDirectory` in Playwright's driver bundle (read in 1.60 and 1.61): Linux
    reads XDG_CACHE_HOME, else `~/.cache`; macOS always `~/Library/Caches`; Windows
    LOCALAPPDATA, else `~/AppData/Local`. An empty variable counts as unset, as in
    JavaScript."""
    dirs = []
    for home in homes:
        home = _Path(home)
        if platform == "linux":
            cache = environ.get("XDG_CACHE_HOME") or home / ".cache"
        elif platform == "darwin":
            cache = home / "Library" / "Caches"
        elif platform == "win32":
            cache = environ.get("LOCALAPPDATA") or home / "AppData" / "Local"
        else:
            return []
        candidate = _Path(cache) / "ms-playwright"
        if candidate not in dirs:
            dirs.append(candidate)
    return dirs


def _pass_playwright_browsers_through() -> bool:
    """True when this set PLAYWRIGHT_BROWSERS_PATH (and the two skips with it)."""
    if _os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return False
    homes = [_Path.home()]
    if _os.name != "nt":
        import pwd
        try:
            homes.append(_Path(pwd.getpwuid(_os.getuid()).pw_dir))
        except KeyError:
            pass
    for candidate in _playwright_browsers_dirs(_os.environ, _sys.platform, homes):
        if candidate.is_dir():
            _os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(candidate)
            _os.environ["PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS"] = "1"
            _os.environ["PLAYWRIGHT_SKIP_BROWSER_GC"] = "1"
            return True
    return False


PLAYWRIGHT_BROWSERS_PASSED = _pass_playwright_browsers_through()

_SESSION_ROOT = _Path(_tempfile.mkdtemp(prefix="vaf-test-"))
# Registered here, so it runs after every exit handler a test registers later (atexit is
# last in, first out): those handlers still write into the session's home and stores.
_atexit.register(_shutil.rmtree, _SESSION_ROOT, ignore_errors=True)

_STORE_ROOT = _SESSION_ROOT / "stores"
for _var in ISOLATED_ENV_AXES:
    (_STORE_ROOT / _var.lower()).mkdir(parents=True, exist_ok=True)
    _os.environ[_var] = str(_STORE_ROOT / _var.lower())
# Exposed so the counter-proof can assert against the same root rather than recomputing
# it - a proof that derives its own expectation is not a proof.
_os.environ["VAF_TEST_STORE_ROOT"] = str(_STORE_ROOT)

# The key store of the operating system is nobody's directory, so no redirect above reaches
# it: a token test wrote its made-up token into the developer's own (Secret Service, Keychain,
# Credential Manager). Four modules of VAF ask for it by themselves, each with a memory of its
# own, so it is taken away from the whole run and its child processes. A test that needs a
# working one puts its own in place of `keyring`.
_os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"


def _home_needs_redirect() -> bool:
    """True when HOME is the account's own home on a developer machine: POSIX, not GitHub
    Actions, and `Path.home()` is the passwd entry's home. A scratch home the caller passed
    (the CI script, the hostile run, a test's child process) is not."""
    if _os.name == "nt" or _os.environ.get("GITHUB_ACTIONS") == "true":
        return False
    import pwd
    try:
        account_home = pwd.getpwuid(_os.getuid()).pw_dir
    except KeyError:
        return True     # no passwd entry: whose home this is cannot be told, so redirect
    return _Path.home().resolve() == _Path(account_home).resolve()


HOME_REDIRECTED = _home_needs_redirect()
if HOME_REDIRECTED:
    _already = sorted(m for m in _sys.modules if m == "vaf" or m.startswith("vaf."))
    if _already:
        raise RuntimeError(
            "the vaf package was imported before tests/conftest.py could move HOME away "
            f"from the account's own home ({_already[:3]}...); Config.APP_DIR and the "
            "context archive already hold the real home. Run pytest in a fresh process "
            "with no plugin that imports vaf, or pass a scratch HOME yourself")
    (_SESSION_ROOT / "home" / ".vaf").mkdir(parents=True)
    _os.environ["HOME"] = _os.environ["USERPROFILE"] = str(_SESSION_ROOT / "home")


# ── VAF's own service ports are refused in every run ────────────────────────────
# Measured over a third of the suite: 4.2 % of the tests dial a VAF port on this machine
# (8001: the push fallback and the terminal heartbeat; 8080: the model health check and
# the backend; 5432: the memory and auth stores), and with the app open those requests
# reached it. Refused here, before a SYN leaves, in every run, CI included: urllib3 turns
# the error into NewConnectionError, so the local API's outage memory pauses exactly as on
# a runner without an app. Blocking and non-blocking `socket.connect`/`connect_ex` are
# wrapped, and so is `sock_connect` of both asyncio loops: the selector loop (Linux, macOS)
# and the proactor loop (Windows' default, which connects through ConnectEx and never calls
# the socket methods); `create_connection` and therefore asyncpg and httpx dial through it.
# The port list and the "is this address local" answer are scripts/hostile_env.py's, one
# copy for both. The guard is never uninstalled: threads that outlived their test and the
# Agent exit handlers (a GET to 8080) dial after the session ended. A test about the guard
# extends `REFUSED_SERVICE_PORTS`, read per call; there is deliberately no switch to turn
# it off, since no test needs a live VAF port.
#
# In the hostile run (scripts/hostile_env.py on POSIX) the guard steps aside: that run's
# sitecustomize refuses the same ports itself and charges each refusal to the test that
# made it, and a refusal here would hide it from that count. Stepping aside is decided by
# the wrappers it installed (they carry the ports they refuse), never by its environment
# variables: a variable inherited without the sitecustomize loaded would leave no guard.
#
# Named boundaries. The same as the hostile run's: a client on uvloop (libuv dials, not
# the asyncio loops), `connect` called on the C base `_socket.socket`, and a literal
# address of one of this machine's own network interfaces. And A CHILD PROCESS of a test:
# this file guards the pytest process only. Measured: 28 test files that start Python
# children (962 tests), with an audit hook carried into every child through PYTHONPATH,
# made no dial to any of the twelve ports from a child. The hostile run covers children
# through the sitecustomize on PYTHONPATH (unless a test strips PYTHONPATH); a plain run
# does not, and a child pytest loads this file again.
_ROOT = _Path(__file__).resolve().parent.parent
_hostile_spec = _importlib_util.spec_from_file_location(
    "vaf_tests_hostile_env", _ROOT / "scripts" / "hostile_env.py")
_hostile = _importlib_util.module_from_spec(_hostile_spec)
_hostile_spec.loader.exec_module(_hostile)

REFUSED_SERVICE_PORTS = frozenset(_hostile._VAF_SERVICE_PORTS)
HOSTILE_COUNTS_REFUSALS = REFUSED_SERVICE_PORTS <= frozenset(
    getattr(_socket.socket.connect, "_vaf_hostile_refuses", ()))

_INET = (_socket.AF_INET, _socket.AF_INET6)


def _service_port(sock, address) -> bool:
    return (sock.family in _INET and sock.type == _socket.SOCK_STREAM
            and isinstance(address, tuple) and len(address) >= 2
            and address[1] in REFUSED_SERVICE_PORTS and _hostile.local_address(address))


def _refusal(address) -> ConnectionRefusedError:
    return ConnectionRefusedError(
        _errno.ECONNREFUSED,
        f"refused under test, never dialed: {address[0]}:{address[1]} (tests/conftest.py)")


def _guard_loop_class(loop_class):
    plain_sock_connect = loop_class.sock_connect

    async def sock_connect(self, sock, address):
        if _service_port(sock, address):
            raise _refusal(address)
        return await plain_sock_connect(self, sock, address)

    sock_connect._vaf_service_port_guard = True
    loop_class.sock_connect = sock_connect


def _install_service_port_guard():
    import asyncio.proactor_events
    import asyncio.selector_events

    plain_connect = _socket.socket.connect
    plain_connect_ex = _socket.socket.connect_ex

    def connect(self, address):
        if _service_port(self, address):
            raise _refusal(address)
        return plain_connect(self, address)

    def connect_ex(self, address):
        if _service_port(self, address):
            return _errno.ECONNREFUSED
        return plain_connect_ex(self, address)

    connect._vaf_service_port_guard = connect_ex._vaf_service_port_guard = True
    _socket.socket.connect = connect
    _socket.socket.connect_ex = connect_ex
    _guard_loop_class(asyncio.selector_events.BaseSelectorEventLoop)
    _guard_loop_class(asyncio.proactor_events.BaseProactorEventLoop)


if not HOSTILE_COUNTS_REFUSALS:
    _install_service_port_guard()


def pytest_report_header(config):
    home = (f"home: redirected to {_SESSION_ROOT / 'home'} (the account's own home was set)"
            if HOME_REDIRECTED else "home: as given")
    ports = ("service ports: refused and counted by scripts/hostile_env.py"
             if HOSTILE_COUNTS_REFUSALS else "service ports: refused (tests/conftest.py)")
    return [home, ports]


# Test ids stay labels: a long parameter value is replaced by a label, and an id over the
# bound stops collection, because Windows refuses PYTEST_CURRENT_TEST over 32767 characters.
# Imported by name so pytest registers both as this conftest's hooks; see tests/param_ids.py.
from param_ids import pytest_collection_modifyitems, pytest_make_parametrize_id  # noqa: E402,F401


@pytest.fixture(autouse=True, scope="session")
def _isolated_config_and_kek(tmp_path_factory):
    """`Config.APP_DIR` and the KEK backends are MACHINE-global. Redirect BOTH.

    The XDG redirection above does not reach either of them: `Config.APP_DIR` is
    `~/.vaf` unless VAF runs in Docker, the KEK file and marker hang off it, and
    `keyring_available()` probes the developer's real OS keyring.

    This is not theoretical - it happened while the keyring was being built, and
    the damage is worth recording because the shape repeats. Key resolution
    ADOPTS a legacy value out of config.json and then BLANKS the plaintext copy.
    Under test, the adoption wrote into a throwaway directory while the blanking
    wrote into the developer's REAL config.json, so one suite run stripped the
    live `secure_store_kek`, the JWT signing secret and an API key out of a
    working installation and put them nowhere. Restoring them needed the
    migration's own pre-keyring backup.

    Two lessons in the fixture, both deliberate: a test must never see the real
    `Config.CONFIG_FILE`, and any code that removes a value from one place after
    writing it to another must be isolated on BOTH sides at once - isolating the
    write alone turns a migration into a deletion.
    """
    import json

    import vaf.core.secure_store as ss
    from vaf.core.config import Config

    root = tmp_path_factory.mktemp("vaf-test-appdir")
    config_file = root / "config.json"
    config_file.write_text("{}", encoding="utf-8")

    orig_app_dir, orig_config_file = Config.APP_DIR, Config.CONFIG_FILE
    Config.APP_DIR, Config.CONFIG_FILE = root, config_file

    # `~/.vaf` itself is the last unredirected axis, and it is the one the
    # SESSION STORE hangs off (SessionManager defaults to Path.home()/".vaf"/
    # "sessions"). Suite runs had been writing synthetic chats straight into the
    # developer's real store for as long as that default existed; it only became
    # visible when those files started being encrypted with a per-test key,
    # leaving 42 unopenable records behind in a live installation. Same lesson as
    # the config axis directly above: redirect the DIRECTORY, not each consumer.
    import vaf.core.session as session_module
    sessions_root = root / "sessions"
    sessions_root.mkdir(parents=True, exist_ok=True)
    orig_sessions_dir = session_module.default_sessions_dir
    session_module.default_sessions_dir = lambda: sessions_root

    # Modules imported during collection already hold a SessionManager that
    # captured the real directory in __init__, so patching the seam alone would
    # leave those singletons pointing at the developer's store.
    def _repoint_existing_managers(target):
        import sys
        for mod_name, attr in (("vaf.harness.web_server", "session_mgr"),
                               ("vaf.core.session", "_manager")):
            mod = sys.modules.get(mod_name)
            existing = getattr(mod, attr, None) if mod else None
            if existing is not None and not hasattr(existing, "storage_dir"):
                # Made while a test had a stand-in in place of the class.
                existing = session_module.SessionManager()
                setattr(mod, attr, existing)
            if existing is not None:
                if str(existing.storage_dir) != str(target):
                    existing.storage_dir = target
                    target.mkdir(parents=True, exist_ok=True)

    _repoint_existing_managers(sessions_root)

    ss._KEYRING_AVAILABLE = False  # never probe or write the real OS keyring
    orig_file, orig_marker = ss._kek_file_path, ss._kek_marker_path
    ss._kek_file_path = lambda: root / "secure_store.kek"
    ss._kek_marker_path = lambda: root / "secure_store.kek.where"
    yield lambda: _repoint_existing_managers(sessions_root)
    session_module.default_sessions_dir = orig_sessions_dir
    _repoint_existing_managers(orig_sessions_dir())
    Config.APP_DIR, Config.CONFIG_FILE = orig_app_dir, orig_config_file
    ss._kek_file_path, ss._kek_marker_path = orig_file, orig_marker
    ss._KEYRING_AVAILABLE = None


@pytest.fixture(autouse=True)
def _no_session_manager_of_an_earlier_test(_isolated_config_and_kek):
    """The web server makes its session manager at import, `vaf.core.session` at first use. A
    test that patches `default_sessions_dir` and is the first to need one made it on its own
    folder, and every later test file of the process had the server on that store. At the start
    of a test, not at its end: every patch of the one before is undone by then, and this runs
    before the test's own fixtures patch anything."""
    _isolated_config_and_kek()


@pytest.fixture
def local_network_on(monkeypatch):
    """Local Network switched on for one test, read the way VAF's two doors read it on every
    request (`Config.get_bool`, vaf/network/admission.py ByLocalNetwork). A test that relays a
    device on the LAN through the HTTPS proxy needs it: with Local Network off the proxy
    serves this machine only."""
    from vaf.core.config import Config
    real_get_bool = Config.get_bool.__func__
    monkeypatch.setattr(Config, "get_bool", classmethod(
        lambda cls, key, default=False: True if key == "local_network_enabled"
        else real_get_bool(cls, key, default)))


@pytest.fixture(autouse=True)
def _isolated_data_keyring(tmp_path, monkeypatch):
    """A data keyring per TEST - same class as the provider-key store below.

    `vaf.core.data_keyring` caches one SecureBlobStore over data_dir; without
    this, a key minted by one test is still there for the next, and a test that
    triggers legacy adoption would blank values in whatever config the test
    happens to see. The pre-migration backup writer is pointed at the test's
    own directory for the same reason.
    """
    import vaf.core.data_keyring as dk
    import vaf.core.secure_store as ss
    from vaf.core.secure_store import SecureBlobStore

    monkeypatch.setattr(dk, "_store", SecureBlobStore("data_keys", tmp_path / "data_keys.enc"))
    # The "a ring existed here" marker belongs to the SAME installation as the
    # ring. It lives beside the config in production so that losing the data
    # directory alone still trips it; per test it has to move with the ring, or
    # the first test to mint a key makes every later one look like a machine
    # whose key store vanished.
    monkeypatch.setattr(dk, "_established_marker", lambda: tmp_path / "data_keys.established")

    def _test_backup() -> None:
        from vaf.core.config import Config
        from pathlib import Path
        src = Path(Config.CONFIG_FILE)
        dst = tmp_path / "config.json.pre-keyring.bak"
        if not dst.exists() and src.exists():
            dst.write_bytes(src.read_bytes())

    monkeypatch.setattr(ss, "ensure_pre_migration_backup", _test_backup)
    monkeypatch.setattr(dk, "ensure_pre_migration_backup", _test_backup)

    # The recovery note is the ONE artifact of the keyring that is deliberately
    # written outside the data directory: `recovery_kit.kit_path()` resolves
    # `Path.home()/"Desktop"`, and HOME was not one of the redirected axes (it is
    # redirected only on a developer machine, never on CI). So
    # minting a key in a test overwrote the developer's REAL
    # Desktop/VAF-BackThisUp.md with a note for a throwaway tmp-dir keyring.
    #
    # That is not clutter, it is destruction: the note is the only copy of the
    # recovery key, the wrap it belongs to lives in the data directory, and the
    # replacement note's key opens neither. It happened on this machine - the
    # real note was overwritten by a suite run and the genuine key was lost, so
    # the machine's own recovery path had to be regenerated from the live data
    # key. A test must never be able to do that again.
    #
    # Redirected here rather than in the session fixture because the note has to
    # follow the per-test ring: a note is only meaningful next to the wrap it
    # opens, and the wrap already moves with `dk._store` above.
    import vaf.core.recovery_kit as rk
    monkeypatch.setattr(rk, "kit_path", lambda: tmp_path / rk.KIT_FILENAME)
    yield


@pytest.fixture(autouse=True)
def _own_working_memory(tmp_path_factory):
    """The agent's working memory per TEST. It lies in the home (`~/.vaf/main`), which the
    suite shares, so two tests with the same chat id would read each other's plan and tasks.
    The folder is only made by the first store a test opens. Its own patcher: a test that
    calls `monkeypatch.undo()` keeps it."""
    from uuid import uuid4

    from vaf.core import main_persistence
    folder = tmp_path_factory.getbasetemp() / "working-memory" / uuid4().hex
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(main_persistence, "store_dir", lambda: folder)
        yield


@pytest.fixture(autouse=True)
def _own_account_folder_names(tmp_path_factory, monkeypatch):
    """Which account holds which short folder name is asked anew in every test.

    `account_names.account_key` records it for the installation, and the suite is one: two tests
    with accounts whose ids begin alike would otherwise decide each other's folder names, by the
    order they run in and by the folders and chats the earlier one left. Here the first account a
    test asks for gets the short name, and a second one of the same test its whole id.
    `real_account_folders` puts the real questions back."""
    from uuid import uuid4

    from vaf.core import account_names
    # Not `mktemp`: it reads the whole folder each time, and there is one per test.
    path = tmp_path_factory.getbasetemp() / "account-folders" / uuid4().hex / "account_folders.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"format": "%s", "holders": {}}' % account_names.FOLDERS_FORMAT,
                    encoding="utf-8")
    questions = {name: getattr(account_names, name) for name in ("_in_use", "_is_project_folder")}
    monkeypatch.setattr(account_names, "_folders_path", lambda: path)
    for name in questions:
        monkeypatch.setattr(account_names, name, lambda part: False)
    return questions


@pytest.fixture
def real_account_folders(_own_account_folder_names, monkeypatch):
    """The questions `_own_account_folder_names` takes away: whether something lies under a
    name already, and what is known of the accounts while there is no file yet. Answers the
    file's path; the test provides its own stores."""
    from vaf.core import account_names
    path = account_names._folders_path()
    path.unlink()
    for name, question in _own_account_folder_names.items():
        monkeypatch.setattr(account_names, name, question)
    return path


@pytest.fixture(autouse=True)
def _no_remembered_vllm_start():
    """No test sees a vLLM start failure another test left in the process.

    `vaf.core.vllm_server` remembers a failed start in module state (the start memory), and
    every reader (the status row, `state`, the tray, the runner's turn refusal) answers from
    it. A test whose fake launch died would otherwise turn a later test's idle vLLM into
    `vllm_failed`. Only when the module is loaded: importing it here would cost every test.
    """
    import sys as _sys
    vs = _sys.modules.get("vaf.core.vllm_server")
    if vs is not None:
        vs.clear_start_failure()
        vs._came_up = None
    yield
    vs = _sys.modules.get("vaf.core.vllm_server")
    if vs is not None:
        vs.clear_start_failure()
        vs._came_up = None


@pytest.fixture(autouse=True)
def _no_remembered_outage():
    """No test sees a local API outage another test remembered, and none leaves one behind.

    The local API's outage memory (`vaf.harness.web_interface.LOCAL_API_DOWN`) lives for the
    process. One refused push in an earlier test paused every later push for ten seconds,
    so a test that expects a dial saw none, and a test that marks the API down hid the next
    test's dials. Only when the module is loaded: importing it here would cost every test.

    The same for the pause of the two questions a token is judged by
    (`vaf.auth.permissions._standing_down`): a test that puts a store in its place asks it.

    Deliberately NOT reset here: the auth store's memory (`vaf.auth.permissions._store_down`).
    It only ever remembers "down", which is the answer the suite's absent store gives anyway,
    and every test that fakes a reachable store calls `invalidate_permissions_cache()`, which
    forgets it. Forgetting it around every test made each later directory lookup dial the
    closed database port again: 266 refused connects to it in the whole suite became 1894.
    Pinned by tests/test_outage_memory_between_tests.py."""
    import sys as _sys

    def _forget():
        for module, name in (("vaf.harness.web_interface", "LOCAL_API_DOWN"),
                             ("vaf.auth.permissions", "_standing_down")):
            memory = getattr(_sys.modules.get(module), name, None)
            if memory is not None and hasattr(memory, "forget"):
                memory.forget()

    _forget()
    yield
    _forget()


@pytest.fixture(autouse=True)
def _no_registered_account_limits():
    """No test meets VAF's own account resolvers because an earlier one imported `vaf.main`.

    That import registers them for the process, and they ask the account store. The suite has
    none, so from then on every call of a made-up account would be refused, depending on the
    file order. Nothing registered is the library's state. A test about the resolvers registers
    them itself, or runs `vaf.main` in a process of its own
    (tests/test_account_allowlist_wiring.py)."""
    import sys as _sys

    def _forget():
        td = _sys.modules.get("vaf.core.tool_dispatch")
        for slot in ("_account_allowlist_resolver", "_workflow_allowlist_resolver"):
            if getattr(getattr(td, slot, None), "__module__", "") == "vaf.auth.permissions":
                setattr(td, slot, None)

    _forget()
    yield
    _forget()


# The listeners of the event port that a module registers once, at its import: VAF's web
# interface, the Veyllo App link, the terminal's narration printer and its agent panels.
_IMPORT_TIME_LISTENERS = (("vaf.harness.web_interface", "_deliver_agent_event"),
                          ("vaf.core.app_link.bridge", "_on_agent_event"),
                          ("vaf.cli.tui", "_print_narration"),
                          ("vaf.cli.agent_panels", "_on_event"))


@pytest.fixture(autouse=True)
def _import_time_listeners_stay():
    """No test loses the event port's import-time listeners for the tests after it.

    The web interface and the app link register their listener when they are imported
    (`agent_events.add_event_listener`), once per process. A test that replaces the process
    list (`monkeypatch.setattr(agent_events, "_listeners", ...)`) while one of them is imported
    for the FIRST time registers it on the replaced list, and the restore drops it: every later
    test then sends the turn's frames nowhere (measured: test_agent_events.py first, then the
    refusal tests of test_inference_profile.py). After each test a listener is put back only in
    that case, its module first imported during the test, or when it was on the list before
    the test and is gone now; a module not loaded is not imported here. That the import itself
    registers is not this fixture's business: tests/test_turn_events.py checks it in a fresh
    interpreter, where nothing can put a listener back."""
    import sys as _sys

    def _listed():
        events = _sys.modules.get("vaf.core.agent_events")
        return tuple(getattr(events, "_listeners", ()) or ())

    loaded_before = {module: module in _sys.modules for module, _ in _IMPORT_TIME_LISTENERS}
    listed_before = _listed()
    yield
    events = _sys.modules.get("vaf.core.agent_events")
    if events is None:
        return
    for module, name in _IMPORT_TIME_LISTENERS:
        listener = getattr(_sys.modules.get(module), name, None)
        if listener is None or listener in events._listeners:
            continue
        if not loaded_before[module] or listener in listed_before:
            events.add_event_listener(listener)


@pytest.fixture(autouse=True)
def _no_queue_left_behind():
    """No test sees a fair queue another test registered.

    `vaf.core.fair_queue` keeps one queue per name for the life of the process, and
    `health.queues_check` turns ANY registered, listed queue into a `queues` row. A test that
    only passed through a lane that registers one (an Office upload reaches the `gotenberg`
    queue whenever the default converter URL is set, a browser run the shared browser's)
    left that row in every later health test (measured: the engine-wiring tests saw a
    `queues` row in the full-suite order). The process's registry dict is put back as it was
    before the test, in place: a test that swapped in a dict of its own (monkeypatch) gets
    the original back from monkeypatch, which this leaves alone. A module first loaded during
    the test starts empty. Only when the module is loaded: importing it here would cost
    every test."""
    import sys as _sys
    fq = _sys.modules.get("vaf.core.fair_queue")
    registry = fq._registry if fq is not None else None
    before = dict(registry) if registry is not None else {}
    yield
    fq = _sys.modules.get("vaf.core.fair_queue")
    if fq is None:
        return
    if registry is None:
        registry = fq._registry
    with fq._registry_lock:
        registry.clear()
        registry.update(before)


@pytest.fixture(autouse=True)
def _no_ended_account_left_behind():
    """No test finds the list of deleted accounts another test wrote.

    Making an account sets aside what an earlier test left under its name, and that writes
    `ended_accounts.json` into the data directory the suite shares, encrypted with the key
    of that moment (`_isolated_data_keyring` has one per test). Once the key had changed, every
    later test that makes an account or asks who owns a record met a list it cannot open, and was
    refused (measured in the full-suite order: five tests in two files). The path is asked before the test patches anything; a test with a
    data directory of its own keeps its list there."""
    from vaf.core.platform import Platform
    path = Platform.data_dir() / "ended_accounts.json"
    yield
    path.unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def _no_real_imap_server(monkeypatch):
    """No test dials a real IMAP server.

    The mail tools deliver a queued send right away and open an IMAP session for it, to the
    account's host or the provider default (a real one, imap.gmail.com). Tests patch the
    sender and forget the session, and the session is optional by design (the send goes out
    without it), so nothing failed - the tests only waited. Where the network half works (an
    address with no route) that is the full connect timeout per address, minutes per test,
    and the suite looked hung; measured twice in one run (send_mail, reply_mail). Refused
    here for every test: the code under test treats it as "no session", which is what these
    tests assume. A test that needs a client patches it itself, which overrides this.

    Plain IMAP is refused at `IMAP4.open`, the dial every IMAP class inherits, and not by
    replacing the class: `imaplib.IMAP4.error` is the exception type the mail code catches
    and imapclient subclasses at import, so a function in its place breaks both."""
    import imaplib

    def _refuse(*args, **kwargs):
        raise ConnectionRefusedError("tests never dial a real IMAP server (tests/conftest.py)")

    monkeypatch.setattr(imaplib, "IMAP4_SSL", _refuse)
    monkeypatch.setattr(imaplib.IMAP4, "open", _refuse)
    try:
        import imapclient
    except ImportError:
        pass
    else:
        monkeypatch.setattr(imapclient, "IMAPClient", _refuse)
    yield


@pytest.fixture(autouse=True)
def _no_real_name_lookup(monkeypatch):
    """No test asks DNS for a machine's FQDN.

    `socket.getfqdn` is a reverse lookup: it waits on the resolver, and its answer is the real
    machine's name. Counted per test over the 25 files that touch TLS, the proxy or HSTS: 26
    real calls, 9 for the local certificate's names (`ssl_utils._collect_sans`), 1 for the
    HSTS scope through the proxy's header path with Host `testserver`, and 16 in
    `http.server`'s bind of the egress tests' local servers. Here it answers the way it does
    for a machine without an FQDN: the name it was asked about, or the host name. A test about
    the FQDN patches it itself, which overrides this.

    The memo of the machine's names (`binding._OWN_LABELS`) is emptied too, so a name one test
    put there never decides another test's HSTS answer."""
    import socket

    def _no_fqdn(name=""):
        name = (name or "").strip()
        if not name or name in ("0.0.0.0", "::"):
            name = socket.gethostname()
        return name

    monkeypatch.setattr(socket, "getfqdn", _no_fqdn)
    binding = _sys.modules.get("vaf.network.binding")
    if binding is not None:
        monkeypatch.setattr(binding, "_OWN_LABELS", {})
    yield


@pytest.fixture(autouse=True)
def _isolated_provider_keys(tmp_path, monkeypatch):
    """A provider-key store per TEST, not per session.

    The store behind `vaf.core.api_keys` is a module-level singleton over one file, and the
    session store dir is shared - so without this, a key written by one test is still there
    for the next. It showed up immediately: a seed that fires only the FIRST time a Veyllo
    key appears stopped firing, because an earlier test had already put one there. Same
    class as the data-dir pollution one level up, one scope smaller.
    """
    import vaf.core.api_keys as api_keys
    from vaf.core.secure_store import SecureBlobStore

    monkeypatch.setattr(
        api_keys, "_store_singleton",
        SecureBlobStore("provider_keys", tmp_path / "provider_keys.enc"),
    )
    yield


# Modules that build agents on `vaf.ScriptedBackend`, by file: read once per module.
_SCRIPTED_MODULES: dict = {}
# Per file, by resolved path: (names the primitive, the suite files it imports). A helper
# imported by many modules is read and parsed once.
_FILE_FACTS: dict = {}


def _module_file(parts, base, suite):
    """The suite file a dotted module name stands for, looked up from ``base`` and, for the
    `tests.` package spelling, from the suite's own directory; None for anything else."""
    candidates = [base.joinpath(*parts).with_suffix(".py")] if parts else []
    if len(parts) > 1 and parts[0] == suite.name:
        candidates.append(suite.joinpath(*parts[1:]).with_suffix(".py"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _local_imports(path, text) -> list:
    """The suite files that the import statements of ``path`` name, at any depth of the
    module: a helper imported inside a test function builds the agent just the same.

    Covered spellings: `import helper`, `from helper import x`, `from tests.helper import x`,
    `from tests import helper`, and the relative `from .helper import x` / `from . import
    helper`. Third-party and `vaf` imports resolve to no file here. A `conftest.py` is never a
    helper: pytest loads it for every module anyway, and it names the primitive in its own
    prose (this guard), which would mark every module that imports one of its helpers."""
    import ast as _ast
    try:
        tree = _ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    here = _Path(path).parent
    suite = _Path(__file__).resolve().parent
    found = []

    def add(parts, base):
        target = _module_file(parts, base, suite)
        if target is not None and target.name != "conftest.py" and target not in found:
            found.append(target)

    for node in _ast.walk(tree):
        if isinstance(node, _ast.Import):
            for alias in node.names:
                add(alias.name.split("."), here)
        elif isinstance(node, _ast.ImportFrom):
            base = here
            for _ in range(max(node.level - 1, 0)):
                base = base.parent
            module = node.module.split(".") if node.module else []
            add(module, base)
            # `from package import module` names a module too, not only an attribute.
            for alias in node.names:
                if alias.name != "*":
                    add(module + [alias.name], base)
    return found


def _file_facts(path):
    try:
        marker = _Path(path).resolve()
    except OSError:
        return False, []
    if marker not in _FILE_FACTS:
        try:
            text = marker.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            _FILE_FACTS[marker] = (False, [])
        else:
            _FILE_FACTS[marker] = ("ScriptedBackend" in text, _local_imports(marker, text))
    return _FILE_FACTS[marker]


def uses_a_scripted_model(path) -> bool:
    """True when the test module at ``path``, or a helper module of the suite it imports
    (followed through the helper's own imports), builds on `vaf.ScriptedBackend`.

    The helpers count because the agent is built where the helper builds it: a module that
    only calls `app_link_env._run_app_turn` never names the primitive itself, and a
    regression in the helper would start the local model for that module."""
    key = str(path or "")
    if key in _SCRIPTED_MODULES:
        return _SCRIPTED_MODULES[key]
    seen = set()
    pending = [_Path(key)] if key else []
    scripted = False
    while pending and not scripted:
        current = pending.pop()
        try:
            marker = current.resolve()
        except OSError:
            continue
        if marker in seen:
            continue
        seen.add(marker)
        scripted, imports = _file_facts(marker)
        pending.extend(imports)
    _SCRIPTED_MODULES[key] = scripted
    return scripted


@pytest.fixture(autouse=True)
def _no_local_model_beside_a_scripted_one(request, monkeypatch):
    """A test that builds its agent on a scripted model runs with VAF_NO_LOCAL_INFERENCE, and
    so do the processes it starts (vaf/core/inference_profile.py).

    Without it, an agent that lost its `backend=` (a regression in the facade, an example, a
    test) falls to the configured provider, which is local here: twice during the change
    that added the scripted model, such a mutation started a real llama-server on
    127.0.0.1:8080, and once downloaded a 6.6 GB model first. With it, that agent's turn is
    refused and the test fails red, starting nothing. Decided per module, by its use of
    `ScriptedBackend` or a suite helper's (`uses_a_scripted_model`), so a new test on the
    primitive needs nothing to opt in.

    Named boundary: not for the whole suite. Measured over the 107 test files that touch the
    profile, the local engines, the speech fallbacks or the model roles (about 4000 tests):
    with the switch set for every test, 211 tests in 30 of those files that pass without it
    fail, because they test the local profile on purpose. An agent a test builds with neither
    a scripted model nor a provider stays this file's general isolation's business."""
    if uses_a_scripted_model(getattr(request.module, "__file__", None)):
        monkeypatch.setenv("VAF_NO_LOCAL_INFERENCE", "1")
    yield


@pytest.fixture(autouse=True, scope="session")
def _isolated_store_dirs():
    """The root the six store axes point into, set at import (top of this file).

    Deliberately not restored at session end: exit handlers and threads that outlived
    their test still write, and restoring would hand them the caller's real dirs."""
    yield _STORE_ROOT


@pytest.fixture(autouse=True, scope="session")
def _no_container_wipe():
    """No test may shell out to DOCKER for the cross-user profile wipe.

    Sibling of `_browser_pool_off` below: that one is about what the suite
    STARTS, this one about what it TALKS TO. Since the handover became a
    verified profile wipe, `verified_profile_wipe` runs `docker exec` against
    the browser container and the handover is fail-CLOSED, so a test that
    builds its own manager outside the `mgr` fixture silently depends on
    whether a vaf-browser container happens to be running on the developer's
    machine: green while the app is up, red minutes later once the tray has
    idle-stopped the stack. Two tests did exactly that, and they were green
    for the wrong reason - the wipe really did run against the live container.
    The stub answers True (the wipe "succeeded"), which is the state every
    test that is not about the wipe itself assumes; the tests that ARE about
    it override this on the module they exercise.
    """
    import vaf.core.browser_interactive as bi

    previous = bi.verified_profile_wipe
    # The real one stays reachable under a second name, for the handful of
    # tests that exercise the wipe protocol itself against a stubbed docker
    # seam rather than assuming its outcome.
    bi._real_verified_profile_wipe = previous
    bi.verified_profile_wipe = lambda *a, **k: True
    try:
        yield
    finally:
        bi.verified_profile_wipe = previous


@pytest.fixture(autouse=True, scope="session")
def _no_give_back_parker():
    """No test may arm the browser's give-back parker thread.

    The parker sleeps UNCLAIMED_PARK_S (20 s) and then parks the browser through its
    DevTools port. In a test it fires inside whatever test runs 20 s later: measured over
    the browser test files, 12 tests left one behind, each dialing 9222 twice after its
    test had ended. The tests about parking call `_park_if_unclaimed` directly.

    Named boundary, the class rather than this instance: a generic "no thread a test
    started is alive at its teardown" guard was measured (402 tests of the browser,
    bounded-run, boot-bridge and local-API files, 6.1 ms in all) and left out. 54 of the
    402 tests (13 %) leave a thread alive, mostly on purpose: abandoned run_bounded
    workers are the behaviour under test, stop watchdogs end within 0.5 s, idle executor
    workers wait for work. Making it pass would take an allowlist of about 30 thread kinds
    or edits to about 50 tests. A thread that keeps DIALING after its test is what the
    refusal axis of scripts/hostile_env.py charges to the test running at that moment,
    with the port it dialed; that axis stays the guard of the class.
    """
    from vaf.core.browser_interactive import InteractiveBrowserManager as manager

    previous = manager._arm_unclaimed_parker
    manager._arm_unclaimed_parker = lambda self: None
    try:
        yield
    finally:
        manager._arm_unclaimed_parker = previous


@pytest.fixture(autouse=True, scope="session")
def _no_connection_tracker_cleanup_thread():
    """No test may start the connection map's cleanup thread.

    `ConnectionTracker` is a process singleton; its first construction starts a daemon that
    runs `while True: time.sleep(30); self._cleanup_stale()` with no way to stop it. In a
    test process the first WebSocket that reaches the web server starts it, and it then lives
    for the whole session. It looks `time.sleep` up on the shared `time` module on every turn,
    so a later test's process-wide sleep fake reaches it: measured with a fake clock's sleep
    installed, it turned about a million times a second and moved the clock 30 s per turn.
    A test about the cleanup calls `_cleanup_stale` directly.
    """
    from vaf.network.connection_tracker import ConnectionTracker

    # A rename must fail here, not leave a stub on a method nothing calls any more.
    assert hasattr(ConnectionTracker, "_start_cleanup_thread")
    previous = ConnectionTracker._start_cleanup_thread
    ConnectionTracker._start_cleanup_thread = lambda self: None
    try:
        yield
    finally:
        ConnectionTracker._start_cleanup_thread = previous


@pytest.fixture(autouse=True, scope="session")
def _no_command_in_a_real_container():
    """No test may run a command INSIDE a real container, or start, stop or remove one.

    Sibling of `_no_container_wipe` above, for the rest of the browser's docker
    traffic: the transfer-folder purge (`rm -rf` of Downloads and Workspace), the
    download sweep (`find`, `cp`, `rm`), the Workspace mirror's `tar -x`, the
    full-scrub marker. A test that reached them without its own fake ran them
    against whatever `vaf-browser` the developer's machine runs - measured: the
    spawn-lane test of the run hook purged the LIVE browser's Workspace and
    Downloads. Two layers:

    - the browser helpers that issue those commands are stubbed for the session
      (the real ones stay reachable as `bi._real_<name>` for the tests about them),
      and so is the stop escalation's `docker restart` of the run's container
      (`BrowserAgentTool._restart_browser_container`, real one as
      `_real_restart_browser_container`), which calls subprocess directly;
    - `containers.docker`, the seam every other container command goes through,
      refuses `exec`, `cp`, `run`, `rm`, `start`, `stop`, `restart` and `kill` while
      `subprocess.run` is the real one. The refusal answers like a docker daemon
      that is not reachable (returncode 1), the state hostile_env already runs the
      suite in, and warns with the command. A test that fakes `containers.docker`
      or `subprocess.run` replaces or passes the guard, as before.
    """
    import subprocess
    import warnings

    import vaf.core.browser_interactive as bi
    import vaf.core.containers as containers
    from vaf.tools.browser_agent import BrowserAgentTool

    real_restart = BrowserAgentTool.__dict__["_restart_browser_container"]
    BrowserAgentTool._real_restart_browser_container = real_restart
    BrowserAgentTool._restart_browser_container = staticmethod(
        lambda container_name="vaf-browser": None)

    stubs = {
        "_purge_container_downloads": lambda name: None,
        "_sweep_container_downloads": lambda name, scope: [],
        "_tar_stream_to_container": lambda name, tar_path: 1,
        "_wipe_exec": lambda name, cmd, timeout=20: 1,
    }
    saved = {name: getattr(bi, name) for name in stubs}
    for name, stub in stubs.items():
        setattr(bi, f"_real{name}" if name.startswith("_") else f"_real_{name}", saved[name])
        setattr(bi, name, stub)

    real_run = subprocess.run
    real_docker = containers.docker
    acting = {"exec", "cp", "run", "rm", "start", "stop", "restart", "kill"}

    def guarded(args, *a, **kw):
        if subprocess.run is real_run and args and str(args[0]) in acting:
            warnings.warn(f"refused under test: docker {' '.join(map(str, args[:3]))}")
            empty = b"" if kw.get("binary") else ""
            message = b"refused under test" if kw.get("binary") else "refused under test"
            return subprocess.CompletedProcess(["docker", *args], 1, empty, message)
        return real_docker(args, *a, **kw)

    containers.docker = guarded
    containers._real_docker = real_docker
    try:
        yield
    finally:
        containers.docker = real_docker
        for name, real in saved.items():
            setattr(bi, name, real)
        BrowserAgentTool._restart_browser_container = real_restart


@pytest.fixture(autouse=True, scope="session")
def _no_service_stack():
    """No test may start the real Docker service stack.

    Sibling of `_no_child_processes`: about what the suite STARTS. `ensure_service_stack`
    bootstraps the container engine (on a Mac it may launch Colima or Docker Desktop) and
    runs `docker compose up` on the compose file of THIS checkout. Since the prompt lanes of
    `vaf run` start the stack in the background, a test that invokes `vaf run --classic`
    with only the lane stubbed reached it: measured, one such test left all seven vaf
    containers running on the developer's machine, created under the test's scratch home,
    so Redis carried a password the real VAF does not know and was recreated at its next
    start; on a Mac it showed as containers that "started by themselves" after the gate.
    The stub answers False, a start that did not happen. Tests that are about the start
    itself fake docker and call `_real_ensure_service_stack`.
    """
    import sys as _sys_mod

    import vaf.core.service_stack as stack

    previous = stack.ensure_service_stack
    stack._real_ensure_service_stack = previous

    def _stub(log=None):
        return False

    stack.ensure_service_stack = _stub
    # Modules that imported the name before this ran keep their own binding.
    bound = [m for m in ("vaf.tray", "vaf.core.service_health")
             if getattr(_sys_mod.modules.get(m), "ensure_service_stack", None) is previous]
    for m in bound:
        setattr(_sys_mod.modules[m], "ensure_service_stack", _stub)
    try:
        yield
    finally:
        stack.ensure_service_stack = previous
        for m in bound:
            setattr(_sys_mod.modules[m], "ensure_service_stack", previous)


@pytest.fixture(autouse=True, scope="session")
def _no_ui_build():
    """No test may build the web interface for real.

    Sibling of `_no_service_stack`: the web server's services start builds VAF's own web
    interface when `web/out` is missing (`vaf.harness.ui_bundle.start_build_if_missing`), which
    is the case in every checkout the CI tests (it builds the web interface in a job of its
    own). A test that reached the real one would run `npm ci` and `next build` in this
    checkout. The stub answers False, a build that did not start. Tests about the build fake
    npm and call `_real_start_build_if_missing`.
    """
    from vaf.harness import ui_bundle

    previous = ui_bundle.start_build_if_missing
    ui_bundle._real_start_build_if_missing = previous
    ui_bundle.start_build_if_missing = lambda: False
    try:
        yield
    finally:
        ui_bundle.start_build_if_missing = previous


@pytest.fixture(autouse=True, scope="session")
def _no_child_processes():
    """No test may start a real sub-agent or workflow PROCESS.

    Sibling of `_browser_pool_off`: about what the suite STARTS. Every lane that runs work in a
    process of its own opens it through `Platform.open_new_terminal` (vaf/core/subagent_spawn.py),
    and `sub_agents_in_separate_terminals` is on by default, so a test that reaches one of
    those lanes with a chat session would launch `vaf subagent run ...` for real - against
    the developer's machine, outside every tmp_path. Since workflows run in the background too
    (vaf/workflows/background.py), `execute_workflow` and `run_temp` are such lanes. The stub
    answers False, a spawn that did not happen: every lane then cancels its IPC task and runs
    the work inline, which is what those tests assert. A test that is about spawning patches
    `open_new_terminal` itself, per test, and records the command instead.
    """
    from vaf.core.platform import Platform

    previous = Platform.__dict__["open_new_terminal"]
    Platform._real_open_new_terminal = previous
    Platform.open_new_terminal = staticmethod(lambda *a, **k: False)
    try:
        yield
    finally:
        Platform.open_new_terminal = previous


# The product's long-running background loops, as (module, qualname suffix) of the thread's
# target. Each is started once per process and then acts on a timer: the thinking runs build
# system prompts (and with them data keys), the scheduler fires reminders, the scan reads the
# skills, the backup schedule writes backups, the connection map forgets idle connections.
_PRODUCT_LOOPS = (
    ("vaf.core.thinking_mode", "_background_loop"),
    ("vaf.core.automation", "scheduler_loop"),
    ("vaf.skills.rescan", "_loop"),
    ("vaf.harness.web_interface", "start_maintenance_broadcast.<locals>._loop"),
    ("vaf.whare_wananga.eager", "_run_scanner"),
    ("vaf.core.backup_schedule", "_loop"),
    ("vaf.network.connection_tracker", "cleanup_loop"),
)


def _product_loop(thread) -> str:
    target = getattr(thread, "_target", None)
    module = getattr(target, "__module__", "") or ""
    qualname = getattr(target, "__qualname__", "") or ""
    for mod, suffix in _PRODUCT_LOOPS:
        if module == mod and qualname.endswith(suffix):
            return f"{mod}.{qualname}"
    return ""


@pytest.fixture(autouse=True)
def _no_product_loop_outlives_its_test():
    """No test may leave one of the product's background loops running.

    Once started, a loop lives for the rest of the session and acts INSIDE the tests after
    it, with their patched clocks, keyrings and HTTP stubs. Measured on the Windows runner:
    a thinking run started by an earlier test minted a data key in the middle of the recovery
    kit test and overwrote its version 1 wrap with a version 2 one, and the readiness test's
    fake clock ran 2.5 s further than it could on its own - both green on Linux, where the
    timing happened to miss. The source was one test that ran the web server's startup
    (`with TestClient(create_app())`), which starts six of them; use `TestClient(create_app())`
    without `with`. A test about a loop arms it with a stub instead of starting it.
    """
    import threading

    before = set(threading.enumerate())
    yield
    leaked = sorted({_product_loop(t) for t in threading.enumerate()
                     if t not in before and t.is_alive() and _product_loop(t)})
    if leaked:
        pytest.fail("This test left the product's background loops running, which then act "
                    "inside every later test: " + ", ".join(leaked) + ". A test that ran the "
                    "web server's startup (`with TestClient(create_app())`) starts them; use "
                    "TestClient(create_app()) without `with`.", pytrace=False)


@pytest.fixture(autouse=True)
def _fresh_step_line_windows():
    """Every test starts with no step-line window taken.

    The web listener keeps the window of each audience as module state
    (`vaf.harness.web_interface._log_windows`, one entry per chat, room and account). Tests
    reuse the same chat and account ids, so a line one test sent would drop the first line of
    the next test for that chat when the two run within 0.35 s. Cleared only when the module is
    already imported: a test that never touched the web interface pays nothing."""
    import sys

    web_interface = sys.modules.get("vaf.harness.web_interface")
    # A thread of the test before can be importing it right now: no window is taken then.
    if hasattr(web_interface, "_log_windows_lock"):
        with web_interface._log_windows_lock:
            web_interface._log_windows.clear()
    yield


@pytest.fixture(scope="session", autouse=True)
def _browser_pool_off():
    """No test may start a browser CONTAINER, so the pool is switched off for the
    whole suite.

    The other isolation fixtures redirect where the suite WRITES; this one is about
    what it STARTS. `browser_pool_max` defaults to "auto" (at least two browsers), and
    any test that reaches a browser resolution path with a docker daemon present will
    therefore create a real container, a docker network and a profile volume on the
    developer's machine - none of which a tmp_path can catch and none of which a test removes.
    It is not hypothetical: the default was flipped from 0 to 2 and
    `test_render_page_never_raises` immediately started `vaf-browser-u-<hash>` and
    rendered the live internet through it, which is also why it stopped failing the
    way it was written to fail.

    The env var is the seam because it is the layer the pool consults FIRST, so
    this holds no matter what the config file or `Config.DEFAULTS` say. A test that
    is about the pool itself (`tests/test_browser_pool.py`) deletes or overrides
    the variable per test and drives the stubbed docker seam instead.
    """
    import os

    previous = os.environ.get("VAF_BROWSER_POOL_MAX")
    os.environ["VAF_BROWSER_POOL_MAX"] = "0"
    yield
    if previous is None:
        os.environ.pop("VAF_BROWSER_POOL_MAX", None)
    else:
        os.environ["VAF_BROWSER_POOL_MAX"] = previous


@pytest.fixture(autouse=True)
def _isolated_browser_jar(tmp_path, monkeypatch):
    """The shared browser's cross-process record, per TEST.

    `vaf.core.browser_jar` keeps whose state the shared container's profile holds
    and who holds it right now, in a file under the VAF data directory, and reads
    the container's identity from docker whenever it decides on an owner. Left
    alone, the suite would read the developer's live container (`docker inspect vaf-browser`)
    and share one record across tests, so a lease in one test would decide whether
    the next test's first start wipes. Each test gets an empty record in its own
    tmp_path and a fixed container identity; the tests about the record itself
    override either.
    """
    import vaf.core.browser_jar as bj

    root = tmp_path / "browser_jar"
    monkeypatch.setattr(bj, "_state_dir", lambda: root)
    monkeypatch.setattr(bj, "container_instance", lambda container: "test-container@test-start")
    yield root


@pytest.fixture(autouse=True, scope="session")
def _not_inside_an_agent_command():
    """The suite may be started by the agent's own shell (a coder running VAF's tests). The
    mark that shell carries would close the terminal door in every CLI test; the tests that
    are about the mark set it themselves."""
    import os

    from vaf.core.processes import AGENT_COMMAND_ENV
    previous = os.environ.pop(AGENT_COMMAND_ENV, None)
    yield
    if previous is not None:
        os.environ[AGENT_COMMAND_ENV] = previous


@pytest.fixture(autouse=True)
def _no_wake_runner_left_over(monkeypatch):
    """Every test starts in a process where no lane runs wake turns, as the terminal does.

    The declaration is process-global (vaf/core/task_queue.py): a test that runs the real
    headless loop declares one, and a later test's background start then passed or was
    refused depending on test order. A test that needs a runner declares one itself."""
    from vaf.core import task_queue
    monkeypatch.setattr(task_queue, "_wake_runners", set())
    monkeypatch.setattr(task_queue, "_wake_runner_threads", {})


@pytest.fixture(autouse=True)
def _usage_label_starts_clean():
    """Every test starts with the usage label a fresh thread has: lane "main", no scope.

    A turn sets the label without a block to leave (vaf/core/cost.py set_usage_context),
    because the next turn overwrites it. In the suite there is no next turn: a test that
    runs a real room turn on the main thread left the lane at "room", and a later test
    that reads the default label failed depending on test order."""
    from vaf.core import cost
    lane_token = cost._LANE.set("main")
    scope_token = cost._SCOPE.set(None)
    yield
    cost._SCOPE.reset(scope_token)
    cost._LANE.reset(lane_token)


@pytest.fixture(scope="session", autouse=True)
def _sandbox_env_housekeeping_off():
    """No reaper, quit stop or revocation stop for sandbox environments in the suite.

    The web server's startup starts the reaper; a test that runs the app's lifespan
    would otherwise start a thread that lists the developer's REAL environments, judges
    them against the suite's scratch state directory, and removes their volumes and
    networks as crash leftovers. Tests of the reaper call reap_once on a manager with
    the stubbed docker seam instead.
    """
    import os

    previous = os.environ.get("VAF_SANDBOX_ENV_HOUSEKEEPING_OFF")
    os.environ["VAF_SANDBOX_ENV_HOUSEKEEPING_OFF"] = "1"
    yield
    if previous is None:
        os.environ.pop("VAF_SANDBOX_ENV_HOUSEKEEPING_OFF", None)
    else:
        os.environ["VAF_SANDBOX_ENV_HOUSEKEEPING_OFF"] = previous


@pytest.fixture(scope="session", autouse=True)
def _workbook_recalc_off():
    """No test recalculates a workbook with a real LibreOffice unless it asks for one.

    Every workbook edit recalculates its formulas after the save (vaf/core/workbook_recalc.py),
    with LibreOffice in a container of the document service's image or a local install.
    Left alone, every edit test would start a container or a LibreOffice on a developer
    machine that has one, take a second longer, and pass or fail by what is installed. The
    tests about the recalculation set the variable themselves and run a fake LibreOffice
    (tests/fake_soffice.py) or, where present, the real one.
    """
    import os

    previous = os.environ.get("VAF_WORKBOOK_RECALC")
    os.environ["VAF_WORKBOOK_RECALC"] = "off"
    yield
    if previous is None:
        os.environ.pop("VAF_WORKBOOK_RECALC", None)
    else:
        os.environ["VAF_WORKBOOK_RECALC"] = previous


@pytest.fixture(autouse=True)
def _workbook_calc_cache_empty():
    """Every test starts with no calculated workbook kept (vaf/core/workbook_calc_cache.py).

    The cache is process-wide and keyed on the bytes' SHA-256: two tests reading the same
    synthetic workbook under the same key would otherwise share a calculation, and a test
    counting LibreOffice starts would count none. Only reset when a test loaded the module.
    """
    import sys

    cache = sys.modules.get("vaf.core.workbook_calc_cache")
    if cache is not None:
        cache.reset()
    yield


@pytest.fixture(scope="session", autouse=True)
def _sandbox_env_image_never_builds():
    """No test may start a build of the sandbox environment image.

    The image is about 1.6 GB and takes minutes; a test that reaches the stack start
    or an environment creation with a docker daemon present would otherwise start
    one on the developer's machine, and nothing a test cleans up removes it.
    `environment_image.builds_disabled()` reads this variable before every build.
    A test about the build itself deletes it and drives the stubbed docker seam.
    """
    import os

    previous = os.environ.get("VAF_SANDBOX_ENV_NO_BUILD")
    os.environ["VAF_SANDBOX_ENV_NO_BUILD"] = "1"
    yield
    if previous is None:
        os.environ.pop("VAF_SANDBOX_ENV_NO_BUILD", None)
    else:
        os.environ["VAF_SANDBOX_ENV_NO_BUILD"] = previous


@pytest.fixture(autouse=True, scope="session")
def _isolated_threat_db(tmp_path_factory):
    """The known-bad hash list is MACHINE-global by design, so it is machine-global
    under test too unless something redirects it.

    It hangs off `Platform.vaf_dir()` (`~/.vaf/security/`), which none of the axes
    above reach on CI: HOME is redirected only on a developer machine (top of this
    file), and the fixtures that do redirect (`Config.APP_DIR`, the XDG vars) do not
    feed that helper. Left alone, any test
    that deletes a quarantined skill - the path that LISTS a digest - would append to
    the developer's real list, and a suite that silently adds entries to a live block
    list is the same class of damage the two fixtures above were written for.

    The seam is `threat_db.threat_db_dir` rather than `Platform.vaf_dir`, so the
    redirect cannot leak into unrelated consumers of the home directory.
    """
    import vaf.core.threat_db as tdb

    root = tmp_path_factory.mktemp("vaf-test-threatdb")
    original = tdb.threat_db_dir
    tdb.threat_db_dir = lambda: root
    tdb.reset_cache()
    yield root
    tdb.threat_db_dir = original
    tdb.reset_cache()


# ── duck-typed agents for the dispatch tests ─────────────────────────────────
#
# Eight tests drive `Agent.execute_tool` against a `SimpleNamespace` instead of a real
# Agent, because building one costs a model, a session store and a tool registry. The
# dispatch pipeline lives in vaf/core/tool_dispatch.py and calls back into the chat turn
# through hooks, so a fake now has to answer for those stages too.
#
# They are BOUND FROM THE REAL CLASS rather than stubbed out. Stubbing would be less work
# and would quietly gut every one of those tests: the plumbing cascade, the duplicate
# guard and the post-dispatch hooks ARE the behaviour under measurement, so a fake that
# answers them with no-ops would be a test agreeing with itself.
#
# `execute_tool` itself is in the list because the dispatcher re-enters itself: the
# `multi_tool_use.parallel` wrapper runs each call it carries through the front door again,
# so a fake that can be dispatched must also be re-enterable. `visible_tools` is the answer
# the stages ask about what the model may see (the python_exec fallback asks it), and the
# real one reads the fake's own registry, exclusions and allowed set.
CHAT_STAGES = (
    "execute_tool", "_execute_tool_outcome", "_dispatch_session_id", "_is_channel_turn",
    "_chat_turn_gates", "_forced_call_gate", "_chat_session_plumbing", "_chat_post_dispatch",
    "_chat_after_dispatch_bookkeeping", "_run_multi_tool_use", "_announce_held_send",
    "_close_turn", "_close_turn_if_declared", "_fanout_for", "visible_tools",
    "_room_file_scope", "_take_tool_advice", "_pin_advised_tools",
)


def bind_chat_stages(fake):
    """Give a duck-typed agent the real chat-turn stages, bound to its own state."""
    from vaf.core.agent import Agent

    for name in CHAT_STAGES:
        setattr(fake, name, getattr(Agent, name).__get__(fake))
    return fake
