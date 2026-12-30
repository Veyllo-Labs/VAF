# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The sitecustomize scripts/hostile_env.py writes, run in a child interpreter.

A child, because the snippet patches the import system, platform, email.utils,
posixpath.expanduser and the socket layer for the whole process it runs in. Every
child gets an environment without this script's own variables and PYTHONPATH, so
the tests mean the same thing when the suite itself runs under hostile_env.
"""
import ast
import importlib.util
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from process_wait import still_running

_ROOT = Path(__file__).resolve().parent.parent

_CHILD = r'''
import os, sys
snippet, target, listing = sys.argv[1:4]
# Windows' normcase lowercases; posixpath's is the identity, which hid the mismatch.
os.path.normcase = lambda s: os.fspath(s).lower()
with open(listing, "w", encoding="utf-8") as f:
    f.write(os.path.normcase(os.path.realpath(target)))
os.environ["VAF_HOSTILE_CRLF_FILES"] = listing
with open(snippet, encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
import pathlib
sys.stdout.write(pathlib.Path(target).read_bytes().hex())
'''


def _module():
    spec = importlib.util.spec_from_file_location("hostile_env", _ROOT / "scripts" / "hostile_env.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _blocker() -> str:
    return _module().sitecustomize_source(set())


def test_crlf_checkout_converts_a_mixed_case_name_under_a_lowercasing_normcase(tmp_path):
    """The CRLF CHECKOUT axis compares normcase'd paths, so its name prefilter must
    normcase the name too, or a tracked README.md is skipped on a Windows host.
    MUTATION: test `self.name` raw against the name set - red."""
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    target = tmp_path / "ReadMe.TXT"
    target.write_bytes(b"one\ntwo\n")
    out = subprocess.run(
        [sys.executable, "-c", _CHILD, str(snippet), str(target), str(tmp_path / "list.txt")],
        capture_output=True, text=True, check=True, timeout=60, env=_clean_env())
    assert bytes.fromhex(out.stdout) == b"one\r\ntwo\r\n"


def _clean_env(**extra) -> dict:
    """The whole environment minus what a surrounding hostile run injected."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("VAF_HOSTILE_")
           and key not in ("PYTHONPATH", "PYTEST_CURRENT_TEST")}
    env.update(extra)
    return env


# Which test runs where. On a Windows host the generated sitecustomize installs no
# refusal counter (the real wait is paid there), so every test that needs the counter
# carries this mark and is skipped on Windows; test_on_windows_the_axis_installs_nothing
# runs everywhere, on a POSIX host with os.name forced to "nt" in its child, and
# test_every_counter_test_is_skipped_on_windows keeps the mark from being forgotten.
# The verdict, main() and port-list tests are pure and run on every OS.
needs_counter = pytest.mark.skipif(
    os.name == "nt", reason="the refusal counter is not installed on a Windows host")


# The SLOW REFUSAL axis. `pre` runs before the snippet is installed, `post` after;
# `closed_port()` is a port nothing holds: bound, read and closed again. A socket kept
# bound without listen() is refused at once on Linux but times out on macOS (the
# UNLISTENED PORT axis), so it is no closed port on every host.
_REFUSAL_CHILD = r'''
import asyncio, errno, json, os, socket, subprocess, sys, time
snippet, pre, post = sys.argv[1:4]


def closed_port():
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    port = holder.getsockname()[1]
    holder.close()
    return None, port


def refused(sock, address):
    return reason(sock, address) is not None


def reason(sock, address):
    """The refusal's message, or None when the connect went through."""
    try:
        sock.connect(address)
    except ConnectionRefusedError as exc:
        return str(exc)
    return None


exec(pre)
with open(snippet, encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
exec(post)
'''

_TEST_NAME = "tests/test_example.py::test_pays (call)"


def _refusal_run(tmp_path, post, pre="", **env):
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    log = tmp_path / "refusals.log"
    env.setdefault("VAF_HOSTILE_REFUSAL_LOG", str(log))
    out = subprocess.run(
        [sys.executable, "-c", _REFUSAL_CHILD, str(snippet), pre, post],
        capture_output=True, text=True, timeout=60,
        env=_clean_env(PYTEST_CURRENT_TEST=_TEST_NAME, **env))
    assert out.returncode == 0, out.stderr
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return out.stdout, [line.split("\t") for line in lines]


@needs_counter
def test_a_refused_local_connect_is_charged_what_windows_waits(tmp_path):
    """A blocking refusal costs about 2 s on a Windows runner, or the caller's shorter
    connect timeout; it is counted, not slept, and a connect that succeeds costs nothing.
    ::1 counts like 127.0.0.1 ("localhost" is tried on ::1 first).
    MUTATION: drop the min() with the timeout - red (0.5 charged 2.0); drop the connect
    wrapper - red (no line); sleep the charge - red (elapsed); count IPv4 loopback
    only - red (no ::1 line)."""
    stdout, lines = _refusal_run(tmp_path, r'''
holder, port = closed_port()
started = time.monotonic()
for timeout in (None, 0.5):
    s = socket.socket()
    s.settimeout(timeout)
    assert refused(s, ("127.0.0.1", port))
    s.close()
assert socket.socket().connect_ex(("127.0.0.1", port)) == errno.ECONNREFUSED
server = socket.socket()
server.bind(("127.0.0.1", 0))
server.listen(1)
socket.create_connection(server.getsockname(), timeout=5).close()
print(time.monotonic() - started)
try:
    holder6 = socket.socket(socket.AF_INET6)
    holder6.bind(("::1", 0))
except OSError:
    print("no ipv6")
else:
    port6 = holder6.getsockname()[1]
    holder6.close()
    assert refused(socket.socket(socket.AF_INET6), ("::1", port6))
''')
    elapsed, *ipv6 = stdout.split()
    assert float(elapsed) < 1.0
    expected = [(_TEST_NAME, "2.0"), (_TEST_NAME, "0.5"), (_TEST_NAME, "2.0")]
    if not ipv6:
        expected.append((_TEST_NAME, "2.0"))
        assert lines[-1][1].startswith("::1:")
    assert [(who, cost) for who, _addr, cost in lines] == expected
    assert all(addr.startswith("127.0.0.1:") for _who, addr, _cost in lines[:3])


@needs_counter
def test_an_asyncio_refusal_is_charged_once(tmp_path):
    """asyncio dials a non-blocking socket inside sock_connect: one refusal, one line,
    whether the kernel reports it later (Linux, through SO_ERROR) or at once from the
    non-blocking connect itself (the stand-in plain connect of the second run).
    MUTATION: drop the gettimeout() != 0.0 guard - red (two lines in the second run);
    drop the sock_connect wrapper - red (none)."""
    dial = r'''
holder, port = closed_port()


async def dial():
    try:
        await asyncio.open_connection("127.0.0.1", port)
    except ConnectionRefusedError:
        return
    raise SystemExit("connected to a closed port")


asyncio.run(dial())
'''
    _stdout, lines = _refusal_run(tmp_path, dial)
    assert [(who, cost) for who, _addr, cost in lines] == [(_TEST_NAME, "2.0")]

    at_once = tmp_path / "at-once"
    at_once.mkdir()
    _stdout, lines = _refusal_run(at_once, dial, pre=r'''
def _refuse_at_once(self, address):
    raise ConnectionRefusedError(errno.ECONNREFUSED, "refused")


socket.socket.connect = _refuse_at_once
''')
    assert [(who, cost) for who, _addr, cost in lines] == [(_TEST_NAME, "2.0")]


@needs_counter
@pytest.mark.parametrize("setup", ["as found", "no dual-stack", "ipv6 listener fails"])
def test_a_vaf_service_port_is_refused_without_a_dial(tmp_path, setup):
    """A port on the service list is refused before any SYN leaves, in every spelling of
    a local address: a listener of the test's own on it accepts nothing, blocking,
    through connect_ex or through asyncio. (A free port of the test's own stands in for
    the list; the real ports are never dialed here.) The alias comes from a hosts file of
    the test's own, so no name is looked up. The listener is dual-stack only where the
    host really offers it; the two other setups take that away (the runtime probe says
    no, or the IPv6 listener fails) and the IPv4 spellings must still be refused.
    MUTATION: drop the forced check in the connect or connect_ex wrapper - red; drop
    the numeric parse of "0"/"127.1", the IPv4-mapped form (judged with the older
    ipaddress answer), the wildcard, the trailing dot, the hosts-file names, the host
    name, the .localhost suffix, "" or bytes - red (that spelling connects, or is looked
    up); decide the listener by socket.has_ipv6, or let its failure escape - red."""
    hosts = tmp_path / "hosts"
    hosts.write_text("# a comment\n127.0.0.1 vaf-hostile-alias.example\n"
                     "192.0.2.1 vaf-remote.example\n", encoding="utf-8")
    stdout, lines = _refusal_run(tmp_path, VAF_HOSTILE_HOSTS_FILE=str(hosts),
                                 pre=f"SETUP = {setup!r}\n" + r'''
if SETUP == "no dual-stack":
    socket.has_dualstack_ipv6 = lambda: False
elif SETUP == "ipv6 listener fails":
    _create_server = socket.create_server

    def _no_ipv6(address, *, family=socket.AF_INET, **options):
        if family == socket.AF_INET6:
            raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
        return _create_server(address, family=family, **options)

    socket.create_server = _no_ipv6
dual = False
if socket.has_dualstack_ipv6():
    try:
        server = socket.create_server(("::", 0), family=socket.AF_INET6, backlog=32,
                                      dualstack_ipv6=True)
        dual = True
    except OSError:
        pass
if not dual:
    server = socket.create_server(("127.0.0.1", 0), backlog=32)
server.settimeout(0.5)
port = server.getsockname()[1]
os.environ["VAF_HOSTILE_REFUSE_PORTS"] = "1," + str(port)
# The answer of older patch releases: an IPv4-mapped loopback is not loopback. Current
# 3.12 and 3.13 say it is, which would hide a missing mapped-address branch.
import ipaddress
ipaddress.IPv6Address.is_loopback = property(lambda self: self._ip == 1)
''', post=r'''
spellings = ["127.0.0.1", "localhost", "localhost.", "LOCALHOST", "0", "0.0.0.0", "127.1",
             "", b"127.0.0.1", socket.gethostname(), "vaf.localhost",
             "vaf-hostile-alias.example", "vaf-hostile-alias.example."]
for host in spellings:
    assert refused(socket.socket(), (host, port)), host
v6 = ["::1", "::1%1", "::ffff:127.0.0.1", "::ffff:7f00:1", "::"] if dual else []
for host in v6:
    assert refused(socket.socket(socket.AF_INET6), (host, port)), host
assert socket.socket().connect_ex(("localhost", port)) == errno.ECONNREFUSED


async def dial():
    try:
        await asyncio.open_connection("127.0.0.1", port)
    except ConnectionRefusedError:
        return
    raise SystemExit("asyncio reached the service port")


asyncio.run(dial())
try:
    server.accept()
except TimeoutError:
    print("nothing arrived", len(spellings) + len(v6) + 2, "dual" if dual else "ipv4")
''')
    word1, word2, attempts, listener = stdout.split()
    assert (word1, word2) == ("nothing", "arrived")
    if setup != "as found":
        assert listener == "ipv4"
    assert [cost for _who, _addr, cost in lines] == ["2.0"] * int(attempts)


@needs_counter
def test_unix_udp_and_remote_refusals_are_not_charged(tmp_path):
    """Only a TCP refusal to a local address is a Windows wait. A plain connect and
    connect_ex that refuse everything stand in for the network, so a remote refusal needs
    no network; the local TCP controls prove the stand-ins reach the counter. A remote
    host on a service port reaches the plain connect (it is no service of this machine),
    a non-blocking connect_ex is asyncio's business, and asyncio's own remote refusal is
    not charged either. Without the log variable nothing is wrapped at all.
    MUTATION: drop the family/type check - red; treat every host as local - red;
    refuse a service port without the local check - red (the remote one gets the forced
    message); count a non-blocking connect_ex - red; charge a remote sock_connect - red;
    install the wrappers without the log - red; keep a hosts-file name whatever its
    address - red (the remote name gets the forced message); read the hosts file
    without the size limit - red (the name past it is charged)."""
    hosts = tmp_path / "hosts"
    hosts.write_text("192.0.2.1 vaf-remote.example\n" + ("#" + "x" * 99 + "\n") * 11000
                     + "127.0.0.1 vaf-past-the-limit.example\n", encoding="utf-8")
    _stdout, lines = _refusal_run(tmp_path, VAF_HOSTILE_HOSTS_FILE=str(hosts), pre=r'''
os.environ["VAF_HOSTILE_REFUSE_PORTS"] = "80"


def _refuse_all(self, address):
    raise ConnectionRefusedError(errno.ECONNREFUSED, "stand-in refusal")


socket.socket.connect = _refuse_all
socket.socket.connect_ex = lambda self, address: errno.ECONNREFUSED
''', post=r'''
assert reason(socket.socket(), ("192.0.2.1", 80)) == "[Errno %d] stand-in refusal" % errno.ECONNREFUSED
assert refused(socket.socket(), ("example.invalid", 81))
assert reason(socket.socket(), ("vaf-remote.example", 80)) == "[Errno %d] stand-in refusal" % errno.ECONNREFUSED
assert refused(socket.socket(), ("vaf-past-the-limit.example", 81))
assert refused(socket.socket(socket.AF_INET, socket.SOCK_DGRAM), ("127.0.0.1", 81))
if hasattr(socket, "AF_UNIX"):
    assert refused(socket.socket(socket.AF_UNIX), "/nonexistent/vaf.sock")
nonblocking = socket.socket()
nonblocking.setblocking(False)
assert nonblocking.connect_ex(("127.0.0.1", 82)) == errno.ECONNREFUSED


async def dial():
    try:
        await asyncio.open_connection("192.0.2.1", 83)
    except ConnectionRefusedError:
        return
    raise SystemExit("connected")


asyncio.run(dial())
assert refused(socket.socket(), ("127.0.0.1", 80))
assert socket.socket().connect_ex(("127.0.0.1", 81)) == errno.ECONNREFUSED
''')
    assert [addr for _who, addr, _cost in lines] == ["127.0.0.1:80", "127.0.0.1:81"]

    unlogged = tmp_path / "unlogged"
    unlogged.mkdir()
    stdout, lines = _refusal_run(unlogged, VAF_HOSTILE_REFUSAL_LOG="", pre=r'''
import asyncio.selector_events as se
plain = (socket.socket.connect, socket.socket.connect_ex, se.BaseSelectorEventLoop.sock_connect)
''', post=r'''
print((socket.socket.connect, socket.socket.connect_ex,
       se.BaseSelectorEventLoop.sock_connect) == plain)
''')
    assert stdout.strip() == "True" and lines == []


@needs_counter
def test_the_hosts_file_is_read_only_for_a_name(tmp_path):
    """Every interpreter of the run loads the snippet, so the hosts file (megabytes on a
    blocklist machine) is read only when a name that is no literal address is judged.
    MUTATION: read the hosts file when the snippet installs - red."""
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 vaf-hostile-alias.example\n", encoding="utf-8")
    stdout, _lines = _refusal_run(tmp_path, VAF_HOSTILE_HOSTS_FILE=str(hosts), pre=r'''
import builtins
opened = []
_open = builtins.open


def _recording_open(file, *args, **kwargs):
    opened.append(os.fspath(file) if not isinstance(file, int) else file)
    return _open(file, *args, **kwargs)


builtins.open = _recording_open
socket.socket.connect = lambda self, address: None
''', post=r'''
hosts = os.environ["VAF_HOSTILE_HOSTS_FILE"]
socket.socket().connect(("127.0.0.1", 9))
socket.socket().connect(("0", 9))
print(hosts in opened)
socket.socket().connect(("vaf-hostile-alias.example", 9))
print(hosts in opened)
''')
    assert stdout.split() == ["False", "True"]


@needs_counter
def test_a_name_cut_by_the_read_limit_is_not_local(tmp_path):
    """When the read limit of the hosts file falls inside a record, the cut record is
    dropped: "127.0.0.1 api" cut from api.internal must not make "api" local, while the
    complete rows before it still count.
    MUTATION: keep the text up to the limit as it is - red ("api" is force-refused)."""
    limit = _blocker().split("_HOSTS_READ_LIMIT = ", 1)[1].split("\n", 1)[0]
    limit = eval(limit, {})        # the literal expression in the snippet, e.g. 1 << 20
    head = "127.0.0.1 vaf-before.example\n"
    cut = "127.0.0.1 api"
    room = limit - len(head) - len(cut)
    padding = ("#" + "x" * 98 + "\n") * (room // 100)
    padding += "#" + "x" * (room - len(padding) - 2) + "\n"
    hosts = tmp_path / "hosts"
    hosts.write_text(head + padding + cut + ".internal\n", encoding="utf-8", newline="\n")
    assert len(head + padding + cut) == limit
    stdout, lines = _refusal_run(tmp_path, VAF_HOSTILE_HOSTS_FILE=str(hosts), pre=r"""
os.environ["VAF_HOSTILE_REFUSE_PORTS"] = "80"


def _refuse_all(self, address):
    raise ConnectionRefusedError(errno.ECONNREFUSED, "stand-in refusal")


socket.socket.connect = _refuse_all
""", post=r"""
print(reason(socket.socket(), ("api", 80)))
print(reason(socket.socket(), ("vaf-before.example", 80)))
""")
    cut_reason, before_reason = stdout.splitlines()
    assert cut_reason.endswith("stand-in refusal")
    assert "never dialed" in before_reason
    assert [addr for _who, addr, _cost in lines] == ["vaf-before.example:80"]


def test_on_windows_the_axis_installs_nothing(tmp_path):
    """A Windows host pays the real wait, so the generated sitecustomize installs no
    counter there and writes no log; main() then judges an empty log, which passes.
    Runs on every OS: on a POSIX host the child forces os.name to "nt" before the
    snippet runs, so the Windows branch is exercised here and not first on the runner.
    MUTATION: drop the os.name check from the install condition - red."""
    force_nt = "" if os.name == "nt" else "os.name = 'nt'\n"
    stdout, lines = _refusal_run(tmp_path, pre=force_nt + r'''
import asyncio.selector_events as se
plain = (socket.socket.connect, socket.socket.connect_ex, se.BaseSelectorEventLoop.sock_connect)
''', post=r'''
print((socket.socket.connect, socket.socket.connect_ex,
       se.BaseSelectorEventLoop.sock_connect) == plain)
''')
    assert stdout.strip() == "True" and lines == []
    assert _module()._refusal_verdict([]) == (
        ["  0 refused local connects, 0.0 s on a Windows runner"], [])


def test_every_counter_test_is_skipped_on_windows():
    """A test that needs the counter fails on the Windows runner, where nothing is
    installed, unless it carries needs_counter. Static, so it fails on any OS.
    MUTATION: remove the mark from one counter test - red; recognise a counter test
    only by _refusal_run or "sitecustomize.py" - red (the synthetic one passes)."""
    assert _unmarked_counter_tests(Path(__file__).read_text(encoding="utf-8")) == []
    # A test that builds its own child from _blocker() and sets the log is one too.
    assert _unmarked_counter_tests(
        "def test_own_child(tmp_path):\n"
        "    env = {'VAF_HOSTILE_REFUSAL_LOG': str(tmp_path)}\n"
        "    run(_blocker(), env)\n") == ["test_own_child"]


def _unmarked_counter_tests(source):
    tree = ast.parse(source)
    missing = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
            continue
        if node.name in ("test_on_windows_the_axis_installs_nothing",
                         "test_every_counter_test_is_skipped_on_windows"):
            continue
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        texts = {n.value for n in ast.walk(node) if isinstance(n, ast.Constant)
                 and isinstance(n.value, str)}
        texts |= {k.arg for k in ast.walk(node) if isinstance(k, ast.keyword)}
        runs_counter = ("_refusal_run" in names or "sitecustomize.py" in texts
                        or ("_blocker" in names and "VAF_HOSTILE_REFUSAL_LOG" in texts))
        marked = any(isinstance(d, ast.Name) and d.id == "needs_counter"
                     for d in node.decorator_list)
        if runs_counter and not marked:
            missing.append(node.name)
    return missing


@needs_counter
def test_the_axis_survives_monkeypatches_children_and_finished_tests(tmp_path):
    """The real sitecustomize, loaded by the interpreter from PYTHONPATH: a test that
    patches socket.socket.connect and restores it leaves the counter in place, a child
    process charges the test that started it, and a refusal after the test ended is
    charged "after" the last finished test; with neither name it is "outside any test".
    MUTATION: pop VAF_HOSTILE_REFUSAL_LOG from the environment after reading it - red
    (the child charges nothing); empty the plugin's hook - red ("outside any test");
    drop the fallback key - red."""
    module = _module()
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(_blocker(), encoding="utf-8")
    (site / "vaf_hostile_refusals.py").write_text(module._LAST_TEST_PLUGIN, encoding="utf-8")
    log = tmp_path / "refusals.log"
    child = r'''
import os, socket, subprocess, sys
assert "sitecustomize" in sys.modules
holder = socket.socket()
holder.bind(("127.0.0.1", 0))
port = holder.getsockname()[1]
holder.close()                  # nothing holds it: refused on every host
counted = socket.socket.connect
socket.socket.connect = lambda self, address: None
socket.socket.connect = counted
assert socket.socket().connect_ex(("127.0.0.1", port)) != 0
assert subprocess.run([sys.executable, "-c",
    "import socket, sys; sys.exit(socket.socket().connect_ex(('127.0.0.1', %d)) == 0)" % port],
    env=dict(os.environ)).returncode == 0
import vaf_hostile_refusals
del os.environ["PYTEST_CURRENT_TEST"]
vaf_hostile_refusals.pytest_runtest_logfinish(nodeid="tests/test_example.py::test_pays", location=None)
assert socket.socket().connect_ex(("127.0.0.1", port)) != 0
bare = dict(os.environ)
del bare["VAF_HOSTILE_LAST_TEST"]
assert subprocess.run([sys.executable, "-c",
    "import socket, sys; sys.exit(socket.socket().connect_ex(('127.0.0.1', %d)) == 0)" % port],
    env=bare).returncode == 0
'''
    out = subprocess.run(
        [sys.executable, "-c", child], capture_output=True, text=True, timeout=60,
        env=_clean_env(PYTHONPATH=str(site), VAF_HOSTILE_REFUSAL_LOG=str(log),
                       PYTEST_CURRENT_TEST=_TEST_NAME))
    assert out.returncode == 0, out.stderr
    who = [line.split("\t")[0] for line in log.read_text(encoding="utf-8").splitlines()]
    assert who == [_TEST_NAME, _TEST_NAME, "after tests/test_example.py::test_pays",
                   "outside any test"]


@needs_counter
@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="the axis simulates macOS on Linux; elsewhere the host's own timeout "
                           "applies (a 0.5 s deadline raises TimeoutError without an errno)")
def test_a_bound_port_that_does_not_listen_times_out_as_on_macos(tmp_path):
    """A socket that holds a port bound without listen(): macOS lets a connect to it time
    out, blocking, through connect_ex and through asyncio, and nothing is charged (it is no
    refusal). A holder that set SO_REUSEADDR is a holder too, and a short form names its own
    address (127.2 is 127.0.0.2). A port nothing holds is refused and charged as before, and
    so is one a TIME_WAIT reserves.
    MUTATION: drop the held-port check in the connect wrapper - red (refused); in
    connect_ex - red (ECONNREFUSED); in sock_connect - red (refused); probe with
    SO_REUSEADDR - red (the reusing holder is refused); drop the kernel-table check - red
    (the TIME_WAIT times out); drop the inet_aton reading - red (127.2 probes 127.0.0.1)."""
    stdout, lines = _refusal_run(tmp_path, r'''
def times_out(sock, address):
    try:
        sock.connect(address)
    except TimeoutError as exc:
        return exc.errno == errno.ETIMEDOUT
    return False


holder = socket.socket()
holder.bind(("127.0.0.1", 0))
port = holder.getsockname()[1]
s = socket.socket()
s.settimeout(0.5)
assert times_out(s, ("127.0.0.1", port))
assert socket.socket().connect_ex(("127.0.0.1", port)) == errno.ETIMEDOUT


async def dial():
    try:
        await asyncio.open_connection("127.0.0.1", port)
    except TimeoutError:
        return "timed out"
    except ConnectionRefusedError:
        return "refused"


print(asyncio.run(dial()))
holder.close()
assert refused(socket.socket(), ("127.0.0.1", port))

reusing = socket.socket()
reusing.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
reusing.bind(("127.0.0.1", 0))
assert times_out(socket.socket(), ("127.0.0.1", reusing.getsockname()[1])), "reusing holder"
reusing.close()

two = socket.socket()
two.bind(("127.0.0.2", 0))
assert times_out(socket.socket(), ("127.2", two.getsockname()[1])), "short form"
two.close()

server = socket.socket()                # no SO_REUSEADDR: its TIME_WAIT conflicts with a bind
server.bind(("127.0.0.1", 0))
server.listen(1)
waiting = server.getsockname()[1]
client = socket.create_connection(("127.0.0.1", waiting))
accepted, _ = server.accept()
accepted.close()                        # the server's end closes first and goes to TIME_WAIT
client.close()
server.close()
assert refused(socket.socket(), ("127.0.0.1", waiting)), "a TIME_WAIT is no holder"
''')
    assert stdout.split() == ["timed", "out"]
    assert [(who, cost) for who, _addr, cost in lines] == [(_TEST_NAME, "2.0")] * 2


@needs_counter
@pytest.mark.skipif(not os.path.exists("/proc/net/tcp"), reason="needs the kernel's tables")
def test_a_time_wait_on_another_address_hides_no_holder(tmp_path):
    """The kernel's tables are read by address and port: a TIME_WAIT that a finished test left on
    127.0.0.1 says nothing about a socket that holds the same number on 127.0.0.2. One on the
    asked address stays a refusal, in its IPv6 spelling and through the wildcard as well.
    MUTATION: compare the port only; read the address in the wrong byte order; drop the IPv4
    reading of a mapped address; drop the wildcard - red."""
    _refusal_run(tmp_path, r'''
server = socket.socket()
server.bind(("127.0.0.1", 0))
server.listen(1)
port = server.getsockname()[1]
client = socket.create_connection(("127.0.0.1", port))
accepted, _ = server.accept()
accepted.close()                        # the server's end closes first and goes to TIME_WAIT
client.close()
server.close()
holder = socket.socket()
holder.bind(("127.0.0.2", port))
for address in ("127.0.0.2", "127.2"):
    code = socket.socket().connect_ex((address, port))
    assert code == errno.ETIMEDOUT, (address, errno.errorcode.get(code))
holder.close()
assert refused(socket.socket(), ("127.0.0.1", port)), "the TIME_WAIT's own address"
assert refused(socket.socket(), ("0.0.0.0", port)), "the wildcard"
try:
    mapped = socket.socket(socket.AF_INET6)
    mapped.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
except OSError:
    pass                                # a host without IPv6
else:
    assert refused(mapped, ("::ffff:127.0.0.1", port)), "the mapped spelling"
''')


def test_the_verdict_sums_phases_and_names_the_test():
    """setup + call + teardown of one test add up; each key over the budget is named,
    the most expensive first; a thread that outlived its test is judged as well.
    MUTATION: key on the raw name with its phase - red (no test reaches 61 s); rank by
    name - red; cut the top list at 11 - red."""
    verdict = _module()._refusal_verdict
    lines = (["t.py::a (setup)\t127.0.0.1:5432\t2.0\n"] * 15
             + ["t.py::a (call)\t::1:5432\t2.0\n"] * 15
             + ["t.py::a (teardown)\t127.0.0.1:8001\t0.5\n"] * 2
             + ["t.py::b (call)\t127.0.0.1:5432\t2.0\n"] * 29 + ["t.py::b (call)\t127.0.0.1:5432\t1.0\n"]
             + ["after t.py::c\t127.0.0.1:8001\t2.0\n"] * 40
             + ["t.py::d (call)\t127.0.0.1:9222\t2.0\n"]
             + ["cut short\n"])
    report, offenders = verdict(lines, budget=60.0)
    assert offenders == [
        "after t.py::c would wait 80.0 s on a Windows runner (40 refused connects to 8001)",
        "t.py::a would wait 61.0 s on a Windows runner (32 refused connects to 5432, 8001)",
    ]
    assert report[0] == "  103 refused local connects, 202.0 s on a Windows runner"
    assert report[1] == "  by port: 5432: 60, 8001: 42, 9222: 1"
    assert "t.py::d would wait 2.0 s on a Windows runner (1 refused connect to 9222)" in report[-1]
    assert "t.py::b would wait 59.0 s" in report[-2]
    assert verdict([], budget=60.0) == (["  0 refused local connects, 0.0 s on a Windows runner"], [])

    # Ranked by cost, not by name, and cut at ten: k11 is the dearest and sorts last.
    many = [f"t.py::k{i:02d} (call)\t127.0.0.1:5432\t{i + 1}.0\n" for i in range(12)]
    report, offenders = verdict(many, budget=10.5)
    ranked = [line.split()[0] for line in report[3:]]
    assert ranked == [f"t.py::k{i:02d}" for i in range(11, 1, -1)]
    assert [line.split()[0] for line in offenders] == ["t.py::k11", "t.py::k10"]


def test_main_fails_a_green_run_over_budget(tmp_path, monkeypatch, capsys):
    """A test over the budget fails a run pytest called green and is named; pytest's own
    failure is passed through unchanged; under the budget, or with no log at all, the
    run stays green.
    MUTATION: return pytest's code regardless of the offenders - red; read the log
    without the missing-file fallback - red; drop the asyncio deadline hint - red."""
    module = _module()
    monkeypatch.setattr(module, "_crlf_checkout_files", lambda: [])
    monkeypatch.setattr(module, "_venv_launcher", _no_launcher)
    monkeypatch.setattr(module, "_caseless_temp", _no_caseless)
    monkeypatch.setattr(sys, "argv", ["hostile_env.py", "tests/test_example.py"])
    seen = []

    def run(pytest_rc, n_lines):
        def fake_run(argv, cwd, env):
            seen.append(argv)
            site = Path(env["PYTHONPATH"].split(os.pathsep)[0])
            assert (site / "vaf_hostile_refusals.py").is_file()
            assert "8443" in env["VAF_HOSTILE_REFUSE_PORTS"].split(",")
            if n_lines is not None:     # None: the run left no log at all
                with open(env["VAF_HOSTILE_REFUSAL_LOG"], "a", encoding="utf-8") as log:
                    log.write("tests/test_example.py::test_pays (call)\t127.0.0.1:5432\t2.0\n"
                              * n_lines)
            return SimpleNamespace(returncode=pytest_rc)
        monkeypatch.setattr(module.subprocess, "run", fake_run)
        return module.main()

    assert run(0, 31) == 1
    out = capsys.readouterr().out
    assert ("FAILED slow refusal: tests/test_example.py::test_pays would wait 62.0 s"
            in out)
    assert "asyncio.wait_for" in out          # the deadline the count cannot see
    assert seen[-1][-3:] == ["-p", "vaf_hostile_refusals", "tests/test_example.py"]
    assert run(2, 31) == 2
    capsys.readouterr()
    assert run(0, 30) == 0
    assert "FAILED slow refusal" not in capsys.readouterr().out
    assert run(0, 0) == 0
    capsys.readouterr()
    assert run(0, None) == 0
    assert "  0 refused local connects" in capsys.readouterr().out


def _no_launcher(directory, real):
    return None, "not available here (stubbed)"


def _no_caseless(directory):
    return None, None, "not available here (stubbed)"


def _child_env(module, monkeypatch, platform, tunables, launcher=_no_launcher, argv=None,
               caseless=_no_caseless, returncode=0):
    """The environment main() hands pytest, on `platform`, with GLIBC_TUNABLES set to
    `tunables` in this process (None: unset); subprocess.run is faked, nothing runs. The
    venv launcher comes from `launcher` (a stand-in for _venv_launcher), the caseless temp
    from `caseless` (one for _caseless_temp); `argv`, a list, receives the command main()
    ran, which answers `returncode`."""
    monkeypatch.setattr(module, "_crlf_checkout_files", lambda: [])
    monkeypatch.setattr(module, "_venv_launcher", launcher)
    monkeypatch.setattr(module, "_caseless_temp", caseless)
    monkeypatch.setattr(sys, "argv", ["hostile_env.py", "tests/test_example.py"])
    monkeypatch.setattr(module.sys, "platform", platform)
    # A surrounding hostile run exports these; main() must be seen setting them itself.
    monkeypatch.delenv("VAF_HOSTILE_VENV_LAUNCHER", raising=False)
    monkeypatch.delenv("VAF_HOSTILE_REAL_PYTHON", raising=False)
    if tunables is None:
        monkeypatch.delenv("GLIBC_TUNABLES", raising=False)
    else:
        monkeypatch.setenv("GLIBC_TUNABLES", tunables)
    seen = []

    def fake_run(command, cwd, env):
        seen.append(dict(env))
        if argv is not None:
            argv[:] = command
        return SimpleNamespace(returncode=returncode)
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    assert module.main() == returncode
    return seen[-1]


def test_the_large_allocs_axis_pins_the_mmap_threshold_on_linux(monkeypatch, capsys):
    """On Linux the child pytest runs with glibc's mmap threshold pinned at 32 KiB, and a
    GLIBC_TUNABLES already set is kept, the threshold appended after glibc's ':'.
    MUTATION: drop the axis - red; overwrite the value already set instead of appending -
    red; drop its line from the announcement - red."""
    module = _module()
    env = _child_env(module, monkeypatch, "linux", None)
    assert env["GLIBC_TUNABLES"] == "glibc.malloc.mmap_threshold=32768"
    assert "  large allocs    glibc mmap threshold pinned at 32 KiB" in capsys.readouterr().out
    env = _child_env(module, monkeypatch, "linux", "glibc.foo=1")
    assert env["GLIBC_TUNABLES"] == "glibc.foo=1:glibc.malloc.mmap_threshold=32768"
    capsys.readouterr()


def test_the_packages_3_10_does_not_have_are_hidden_and_said_to_be(monkeypatch, capsys):
    """browser_use needs Python 3.11 and brings cdp_use along: render_check's tests import
    cdp_use, which was not hidden, and failed on the 3.10 runner alone. MUTATION: take cdp_use
    out of OPTIONAL_PACKAGES - red; do not set the variable tests/platform_gaps.py reads -
    red."""
    module = _module()
    assert {"browser_use", "cdp_use"} <= set(module.OPTIONAL_PACKAGES)
    monkeypatch.delenv("VAF_SIMULATED_PY310_PACKAGES", raising=False)
    env = _child_env(module, monkeypatch, "linux", None)
    assert env["VAF_SIMULATED_PY310_PACKAGES"] == "1"


def test_the_old_unparse_axis_writes_what_3_10_writes(tmp_path, monkeypatch, capsys):
    """The texts are the ones a real 3.10.22 gives. Applied when ast is imported after the
    snippet ran, and at once when it was there before. MUTATION: age no tuple, no starred
    subscript or no lambda in _age_ast; leave ast out of _AGED; skip a module already
    imported - red; drop its line from the announcement - red."""
    import ast
    if not hasattr(ast, "_Unparser"):
        pytest.skip("Python 3.14 moved the unparser out of ast; the axis says so")
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    child = """
import sys
if sys.argv[2] == "1":
    import ast
else:
    sys.modules.pop("ast", None)
with open(sys.argv[1], encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
import ast
for text in ("a, b = f(c, d)", "{k: v for k, v in p}", "x[a, b]", "x[(*a, b)]", "f(lambda: 1)",
             "f(lambda a, b=1: a)", "x = (1, 2)"):
    print(ast.unparse(ast.parse(text)))
"""
    for early in ("0", "1"):
        out = subprocess.run([sys.executable, "-c", child, str(snippet), early],
                             capture_output=True, text=True, timeout=60, env=_clean_env())
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines() == [
            "(a, b) = f(c, d)", "{k: v for (k, v) in p}", "x[a, b]", "x[(*a, b)]",
            "f(lambda : 1)", "f(lambda a, b=1: a)", "x = (1, 2)"], early
    _child_env(_module(), monkeypatch, "linux", None)
    assert ("  old unparse     ast.unparse writes tuples as Python 3.10 does"
            in capsys.readouterr().out)


def test_the_old_resolve_axis_keeps_the_realpath_found_at_import(tmp_path, monkeypatch, capsys):
    """A realpath replaced later is not the one Path.resolve asks, as on a real 3.10.22, and
    an ordinary path is resolved as before. MUTATION: look os.path.realpath up at every call;
    leave pathlib out of _AGED - red; drop its line from the announcement - red."""
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    child = """
import os, sys
with open(sys.argv[1], encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
from pathlib import Path
here, real = Path(sys.argv[1]).parent, os.path.realpath
assert (here / "x" / "..").resolve() == Path(real(here))
assert type(here.resolve()) is type(here)
try:
    (here / "missing").resolve(strict=True)
except FileNotFoundError:
    print("strict")
os.path.realpath = lambda path, **kwargs: "/replaced"
print(here.resolve() == Path(real(here)))
"""
    out = subprocess.run([sys.executable, "-c", child, str(snippet)],
                         capture_output=True, text=True, timeout=60, env=_clean_env())
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines() == ["strict", "True"]
    _child_env(_module(), monkeypatch, "linux", None)
    assert "  old resolve     Path.resolve keeps the realpath" in capsys.readouterr().out


def test_the_forced_colour_axis_sets_what_every_runner_sets(monkeypatch, capsys):
    """MUTATION: drop GITHUB_ACTIONS from the child's environment - red; drop its line from the
    announcement - red."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    env = _child_env(_module(), monkeypatch, "linux", None)
    assert env["GITHUB_ACTIONS"] == "true"
    assert "  forced colour   GITHUB_ACTIONS=true" in capsys.readouterr().out


def test_the_large_allocs_axis_is_linux_only(monkeypatch, capsys):
    """macOS has its own allocator and Windows no glibc: there the variable is left as the
    caller had it, and the axis says the host is real.
    MUTATION: set the variable on every platform - red."""
    module = _module()
    for platform in ("darwin", "win32"):
        env = _child_env(module, monkeypatch, platform, None)
        assert "GLIBC_TUNABLES" not in env, platform
        assert "  large allocs    real host, not simulated" in capsys.readouterr().out
    env = _child_env(module, monkeypatch, "darwin", "glibc.foo=1")
    assert env["GLIBC_TUNABLES"] == "glibc.foo=1"
    capsys.readouterr()


def test_one_local_address_predicate_serves_the_snippet_and_the_conftest():
    """tests/conftest.py refuses the service ports through `local_address`, and the generated
    sitecustomize through `_local`; both are the one `_LOCAL_ADDRESS_SOURCE`, so the snippet
    tests above pin the conftest's answer too. Every spelling here is numeric or the
    wildcard, so no name is looked up.
    MUTATION: format a different predicate into the template than the one local_address
    is built from - red (the generated text no longer holds the shared source)."""
    module = _module()
    local = module.local_address
    for host in ("127.0.0.1", "127.1", "0", "", "::1", "::ffff:127.0.0.1", b"127.0.0.1"):
        assert local((host, 1)), host
    for host in ("192.0.2.1", "2001:db8::1"):
        assert not local((host, 1)), host
    assert not local("/run/vaf.sock")
    shared = "\n".join(("    " + line) if line.strip() else ""
                       for line in module._LOCAL_ADDRESS_SOURCE.strip("\n").splitlines())
    assert "def _local(address):" in shared
    assert shared in _blocker()


def test_every_port_the_door_harness_avoids_is_refused():
    """tests/door_harness.py names the ports a running VAF may listen on; the hostile
    run must refuse each of them without a dial.
    MUTATION: remove 8443 from _VAF_SERVICE_PORTS - red."""
    text = (_ROOT / "tests" / "door_harness.py").read_text(encoding="utf-8")
    named = re.search(r"Nothing here dials ([0-9, or]+), where", text).group(1)
    ports = {int(port) for port in re.findall(r"[0-9]+", named)}
    assert ports == {3000, 8001, 8005, 8443}
    assert ports | {5432, 8080, 9222} <= set(_module()._VAF_SERVICE_PORTS)


# The LONG ENV VALUE axis.

# Runs the snippet, then sets variables of a given size through os.environ (the path pytest's
# PYTEST_CURRENT_TEST takes) and os.putenv with bytes (what os.environ hands it on POSIX).
_ENV_CHILD = r'''
import os, subprocess, sys
snippet, force_nt = sys.argv[1:3]
plain = os.putenv
if force_nt == "1":
    os.name = "nt"
with open(snippet, encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
if force_nt == "1":
    print(os.putenv is plain)
    raise SystemExit(0)
NAME = "VAF_X"
ROOM = 32767 - len(NAME) - 1            # value length that makes name=value 32767 units


def refused(value):
    try:
        os.environ[NAME] = value
    except ValueError as exc:
        assert str(exc) == "the environment variable is longer than 32767 characters", exc
        return "refused"
    return "set"


print(refused("a" * ROOM))                              # 32767 units
seen = subprocess.run([sys.executable, "-c", "import os; print(len(os.environ['VAF_X']))"],
                      capture_output=True, text=True).stdout.strip()
print(seen)                                             # the real environment holds it
print(refused("a" * (ROOM + 1)))                        # 32768 units
print(refused("a" * (ROOM - 1) + "\U0001F600"))         # 32766 + a pair = 32768 units
print(refused("a" * (ROOM - 2) + "\U0001F600"))         # 32765 + a pair = 32767 units
print(refused("\u200b" * ROOM))                    # BMP: one unit each, 32767
try:
    os.putenv(NAME.encode(), b"a" * (ROOM + 1))
except ValueError:
    print("refused")
else:
    print("set")
'''


def _env_child(tmp_path, force_nt=False):
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    out = subprocess.run(
        [sys.executable, "-c", _ENV_CHILD, str(snippet), "1" if force_nt else "0"],
        capture_output=True, text=True, timeout=60, env=_clean_env())
    assert out.returncode == 0, out.stderr
    return out.stdout.split()


@pytest.mark.skipif(os.name == "nt", reason="a Windows host has the real limit, nothing is installed")
def test_the_long_env_axis_refuses_what_windows_refuses(tmp_path, monkeypatch, capsys):
    """Windows' putenv refuses name=value above 32767 UTF-16 code units with this text
    (CPython's win32_putenv), pytest's PYTEST_CURRENT_TEST included: a test id over the
    limit errored at setup and teardown on the Windows runner alone. 32767 is set, and
    really reaches the environment; 32768 is refused; a character outside the BMP counts
    twice, one inside it once; bytes from os.environ's POSIX path are measured decoded.
    MUTATION: drop the wrapper - red; `>=` for `>` - red (32767 refused); count code points
    instead of UTF-16 units - red (the pair passes); drop the announcement line - red."""
    assert _env_child(tmp_path) == ["set", "32761", "refused", "refused", "set", "set",
                                    "refused"]
    _child_env(_module(), monkeypatch, "linux", None)
    assert ("  long env value  a variable whose name=value exceeds 32767 UTF-16 units is "
            "refused") in capsys.readouterr().out


def test_the_long_env_axis_is_not_installed_on_windows(tmp_path):
    """On a Windows host the real limit applies, so os.putenv stays the host's own. Runs on
    every OS: the child forces os.name to "nt" before the snippet runs.
    MUTATION: drop the os.name check from the install condition - red."""
    assert _env_child(tmp_path, force_nt=True) == ["True"]



# The LONG COMMAND axis.

_COMMAND_CHILD = r'''
import os, sys
snippet, force_nt, early = sys.argv[1:4]
if early == "1":
    import subprocess
if force_nt == "1":
    os.name = "nt"
with open(snippet, encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
if force_nt == "1":
    print("subprocess" in _AGED)
    raise SystemExit(0)
import subprocess
from pathlib import Path
base = len(subprocess.list2cmdline([sys.executable, "-c", "pass", ""])) - 2     # without the quotes


def started(*command, **kw):
    try:
        return subprocess.run(command[0] if kw else command, **kw).returncode
    except FileNotFoundError as exc:
        return exc.strerror.replace(" ", "_")


room = 32766 - base
print(started(sys.executable, "-c", "pass", "a" * room))
print(started(sys.executable, "-c", "pass", "a" * (room + 1)))
print(started(sys.executable, "-c", "pass", "a" * (room - 1) + "\U0001F600"))    # two units
print(started(sys.executable, "-c", "pass", chr(34) * (room // 2 + 1)))         # each escaped
print(started("true " + "a" * 32766, shell=True))
print(subprocess.run(iter([Path(sys.executable), b"-c", "pass"])).returncode)
'''


@pytest.mark.skipif(os.name == "nt", reason="a Windows host has the real limit, nothing is installed")
@pytest.mark.parametrize("early", ["0", "1"], ids=["imported after", "imported before"])
def test_the_long_command_axis_refuses_what_windows_refuses(tmp_path, monkeypatch, capsys, early):
    """32766 units start, one more does not, a quote counts with its backslash, and a pair as
    two. MUTATION: drop the wrapper; `>=` for `>`; count the characters of the arguments alone;
    drop the announcement line - red."""
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")

    def child(force_nt):
        out = subprocess.run([sys.executable, "-c", _COMMAND_CHILD, str(snippet), force_nt, early],
                             capture_output=True, text=True, timeout=60, env=_clean_env())
        assert out.returncode == 0, out.stderr
        return out.stdout.split()

    refused = "The_filename_or_extension_is_too_long"
    assert child("0") == ["0", refused, refused, refused, refused, "0"]
    assert child("1") == ["False"], "a Windows host has the real limit"
    _child_env(_module(), monkeypatch, "linux", None)
    assert "  long command    a program started with more than 32766 UTF-16 units" in \
        capsys.readouterr().out


# The LONG LINK TEXT axis.

_LINK_CHILD = r'''
import errno, os, sys
import pathlib                      # before the wrapper, as a .pth file can have it
snippet, folder, host = sys.argv[1:4]
plain = os.symlink
if host == "darwin":
    sys.platform = "darwin"
if host == "nt":
    os.name = "nt"
with open(snippet, encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
if host != "linux":
    print(os.symlink is plain)
    raise SystemExit(0)
from pathlib import Path


def made(name, text):
    try:
        Path(folder, name).symlink_to(text)
    except OSError as exc:
        return errno.errorcode[exc.errno]
    return str(len(os.readlink(os.path.join(folder, name))))


print(made("a", "x" * 1023))
print(made("b", "x" * 1024))
print(made("c", "\u00fc" * 512))            # 1024 bytes in UTF-8
print(os.path.lexists(os.path.join(folder, "b")))
'''


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="macOS has the real limit, Windows none")
def test_the_long_link_axis_refuses_what_macos_refuses(tmp_path, monkeypatch, capsys):
    """1023 bytes make a link, one more does not, and they are bytes, not characters.
    MUTATION: drop the wrapper; `>=` for `>`; count characters; install it on a real macOS or
    Windows; drop the announcement line - red."""
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")

    def child(host):
        out = subprocess.run([sys.executable, "-c", _LINK_CHILD, str(snippet), str(tmp_path), host],
                             capture_output=True, text=True, timeout=60, env=_clean_env())
        assert out.returncode == 0, out.stderr
        return out.stdout.split()

    assert child("linux") == ["1023", "ENAMETOOLONG", "ENAMETOOLONG", "False"]
    assert child("darwin") == ["True"] and child("nt") == ["True"]
    _child_env(_module(), monkeypatch, "linux", None)
    assert "  long link text  a symlink with more than 1023 bytes" in capsys.readouterr().out


# The C PATH TESTS axis.

_PATH_CHILD = r'''
import genericpath, json, os, sys
snippet, folder, host = sys.argv[1:4]
plain = [getattr(os.path, name) for name in ("exists", "lexists", "isfile", "isdir", "islink")]
if host == "nt":
    os.name = "nt"
with open(snippet, encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
if host == "nt":
    print([getattr(os.path, name) for name in ("exists", "lexists", "isfile", "isdir", "islink")]
          == plain)
    raise SystemExit(0)
asked = []


def recording(real):
    def look(path, *args, **kwargs):
        asked.append(str(path))
        return real(path, *args, **kwargs)
    return look


os.stat, os.lstat = recording(os.stat), recording(os.lstat)
said = dict()
for entry in ("file", "folder", "dead", "nothing", "a\0b"):
    path = os.path.join(folder, entry)
    said[entry.replace("\0", "-")] = [name for name in ("exists", "lexists", "isfile", "isdir", "islink")
                                      if getattr(os.path, name)(path)]
said["fd"] = os.path.exists(1)
said["same"] = genericpath.exists is os.path.exists and genericpath.isfile is os.path.isfile
said["asked"] = asked
print(json.dumps(said))
'''


@pytest.mark.skipif(os.name == "nt", reason="Windows has the C functions themselves")
def test_the_c_path_axis_answers_past_a_replaced_stat(tmp_path, monkeypatch, capsys):
    """The five questions answer as before for a file, a folder, a dead link, nothing and a name no
    system has, and a replacement of os.stat or os.lstat sees none of them.
    MUTATION: leave out one of the five; ask the os.stat of the moment; let a null byte raise;
    install it on Windows; drop the announcement line - red."""
    snippet, lab = tmp_path / "sitecustomize_snippet.py", tmp_path / "lab"
    snippet.write_text(_blocker(), encoding="utf-8")
    (lab / "folder").mkdir(parents=True)
    (lab / "file").write_text("x", encoding="utf-8")
    (lab / "dead").symlink_to(lab / "gone")

    def child(host):
        out = subprocess.run([sys.executable, "-c", _PATH_CHILD, str(snippet), str(lab), host],
                             capture_output=True, text=True, timeout=60, env=_clean_env())
        assert out.returncode == 0, out.stderr
        return out.stdout

    assert json.loads(child("posix")) == {
        "file": ["exists", "lexists", "isfile"], "folder": ["exists", "lexists", "isdir"],
        "dead": ["lexists", "islink"], "nothing": [], "a-b": [], "fd": True, "same": True,
        "asked": []}
    assert child("nt").split() == ["True"]
    _child_env(_module(), monkeypatch, "linux", None)
    assert "  c path tests    os.path.exists, isfile, isdir, islink and lexists" in capsys.readouterr().out


# The LATE WORKER axis.

_WORKER_CHILD = r'''
import asyncio, sys, threading, time
with open(sys.argv[1], encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
from textual.app import App
shown = []


def worker(app):
    shown.append(app.call_from_thread(lambda: (time.perf_counter(), "first")))
    shown.append((time.perf_counter(), "back"))
    shown.append(app.call_from_thread(lambda: (time.perf_counter(), "second")))


async def main():
    app = App()
    async with app.run_test():
        time.sleep = None           # as a test that replaced it
        thread = threading.Thread(target=worker, args=(app,))
        thread.start()
        while thread.is_alive():
            await asyncio.sleep(0.01)


asyncio.run(main())
print(*[word for _at, word in shown], shown[1][0] - shown[0][0] >= 0.09)
'''


def test_the_late_worker_axis_parts_two_updates_of_one_thread(tmp_path, monkeypatch, capsys):
    """The calls answer as before and the thread is back 0.1 s after the first. MUTATION:
    leave `textual.app` out of `_AGED`; wait before the call; drop its result; call
    `time.sleep` by its name; drop the announcement line - red."""
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    out = subprocess.run([sys.executable, "-c", _WORKER_CHILD, str(snippet)],
                         capture_output=True, text=True, timeout=60, env=_clean_env())
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["first", "back", "second", "True"]
    _child_env(_module(), monkeypatch, "linux", None)
    assert "  late worker     a thread that updated the terminal app" in capsys.readouterr().out


# The OLD TARFILE axis, checked in a child that ran the snippet: the filter functions are
# gone, a filter keyword is a TypeError, and a call without one unpacks every member as it
# is, a member that climbs out of the target included, without a warning.
_TAR_CHILD = r'''
import os, sys
snippet, target, early = sys.argv[1:4]
if early == "1":
    import tarfile
with open(snippet, encoding="utf-8") as f:
    exec(compile(f.read(), "sitecustomize", "exec"))
import io, tarfile, warnings
warnings.simplefilter("error")
out = [str(hasattr(tarfile, name)) for name in ("data_filter", "tar_filter", "fully_trusted_filter")]
buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w") as tar:
    for name in ("inner.txt", "../climbed.txt"):
        info = tarfile.TarInfo(name)
        info.size = 2
        tar.addfile(info, io.BytesIO(b"ok"))
inner = os.path.join(target, "into")
for call in ("extractall", "extract"):
    buf.seek(0)
    with tarfile.open(fileobj=buf) as tar:
        try:
            if call == "extractall":
                tar.extractall(inner, filter="data")
            else:
                tar.extract("inner.txt", inner, filter="data")
            out.append("accepted")
        except TypeError as e:
            out.append("refused:filter" if "'filter'" in str(e) else "refused:" + str(e))
buf.seek(0)
with tarfile.open(fileobj=buf) as tar:
    tar.extractall(inner)
    tar.extract("inner.txt", os.path.join(target, "one"))
out += [str(os.path.isfile(os.path.join(inner, "inner.txt"))),
        str(os.path.isfile(os.path.join(target, "climbed.txt"))),
        str(os.path.isfile(os.path.join(target, "one", "inner.txt")))]
print(" ".join(out))
'''


def test_the_old_tarfile_axis_ages_tarfile_as_3_10_11(tmp_path, monkeypatch, capsys):
    """tarfile as 3.10.11 (the last macOS and Windows installer of 3.10) and Debian 12's
    3.11.2 ship it: no filter functions, a `filter` keyword refused with a TypeError, and a
    plain unpack unfiltered (a climbing member lands outside) and silent (warnings are
    errors in the child: 3.12 and 3.13 warn on an unpack without a filter). The install
    tests stopped at VAF's refusal on exactly that Python on the macos-3.10 nightly job.
    The axis is applied when tarfile is first imported, or at once when it already was.
    MUTATION: never install the import hook - red; skip the module already imported - red;
    let the wrapper accept `filter` - red; call the
    real method without filter="fully_trusted" - red (DeprecationWarning on 3.12 and 3.13);
    drop its line from the announcement - red."""
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    for early in ("0", "1"):         # tarfile imported after the snippet ran, or before it
        target = tmp_path / f"t{early}"
        target.mkdir()
        out = subprocess.run([sys.executable, "-c", _TAR_CHILD, str(snippet), str(target), early],
                             capture_output=True, text=True, timeout=60, env=_clean_env())
        assert out.returncode == 0, out.stderr
        assert out.stdout.split() == ["False", "False", "False", "refused:filter",
                                      "refused:filter", "True", "True", "True"], early
    _child_env(_module(), monkeypatch, "linux", None)
    assert ("  old tarfile     tarfile without the data filter (3.10.11, Debian 12's 3.11.2)"
            in capsys.readouterr().out)


def test_the_last_test_plugin_survives_an_id_over_the_limit(tmp_path):
    """The hostile run's own plugin writes each finished test's id into the environment;
    an id over Windows' limit stopped the whole session there (INTERNALERROR) under the
    long env value axis. The start of the id is kept instead, with a digest of the whole
    id, so two long ids that share their start are charged apart; an id that fits is kept
    as it is.
    MUTATION: set the full id without the fallback - red; drop the digest - red (the two
    long ids merge)."""
    module = _module()
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    plugin = tmp_path / "plugin.py"
    plugin.write_text(module._LAST_TEST_PLUGIN, encoding="utf-8")
    code = r'''
import os, sys
exec(compile(open(sys.argv[1], encoding="utf-8").read(), "sitecustomize", "exec"))
namespace = {}
exec(compile(open(sys.argv[2], encoding="utf-8").read(), "plugin", "exec"), namespace)
namespace["pytest_runtest_logfinish"](nodeid="t.py::test_a[" + "x" * 40000 + "]", location=None)
first = os.environ["VAF_HOSTILE_LAST_TEST"]
print(first.startswith("t.py::test_a[" + "x" * 4083 + " [sha256:") and first.endswith("]"))
namespace["pytest_runtest_logfinish"](nodeid="t.py::test_a[" + "x" * 40000 + "y]", location=None)
print(os.environ["VAF_HOSTILE_LAST_TEST"] != first)
namespace["pytest_runtest_logfinish"](nodeid="t.py::test_b", location=None)
print(os.environ["VAF_HOSTILE_LAST_TEST"])
'''
    out = subprocess.run([sys.executable, "-c", code, str(snippet), str(plugin)],
                         capture_output=True, text=True, timeout=60, env=_clean_env())
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["True", "True", "t.py::test_b"]


# The VENV LAUNCHER axis.

needs_launcher = pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which("cc") is None,
    reason="the venv launcher is built with a C compiler (cc), on Linux only")

# Inside a hostile run sys.executable is that run's own launcher; these tests build theirs
# around the real interpreter.
_REAL_PYTHON = os.environ.get("VAF_HOSTILE_REAL_PYTHON") or sys.executable


@pytest.fixture(scope="module")
def launcher(tmp_path_factory):
    # A space in its path, as a temp dir or a profile can have: the path is baked into the C
    # source as a literal and handed to the child whole.
    path, why = _module()._venv_launcher(tmp_path_factory.mktemp("venv") / "with space",
                                         _REAL_PYTHON)
    assert path is not None, why
    return str(path)


def _wait_for(check, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return check()


def _stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()


# Writes a line, closes its output, says so through a file and lives on until released.
_CLOSE_AND_WAIT = r'''
import os, sys, time
os.write(1, b"x\n")
os.close(1)
open(sys.argv[1], "w").close()
while not os.path.exists(sys.argv[2]):
    time.sleep(0.02)
'''

# Writes its pid to a file (whole, through a rename) and sleeps.
_SLEEPER = r'''
import os, sys, time
with open(sys.argv[1] + ".part", "w") as f:
    f.write(str(os.getpid()))
os.rename(sys.argv[1] + ".part", sys.argv[1])
time.sleep(60)
'''


def _holds_output(python, tmp_path):
    """Whether the reader still saw no end of output once the child had closed its own."""
    ready, release = tmp_path / "ready", tmp_path / "release"
    proc = subprocess.Popen([python, "-c", _CLOSE_AND_WAIT, str(ready), str(release)],
                            stdout=subprocess.PIPE, env=_clean_env())
    try:
        # Every read has a deadline: a stalled start or a pipe held past the release fails
        # the test, and the cleanup below runs, instead of a read blocking the suite.
        assert select.select([proc.stdout], [], [], 20)[0], "the child wrote nothing"
        assert proc.stdout.readline() == b"x\n"
        assert _wait_for(ready.exists), "the child did not start"
        held = not select.select([proc.stdout], [], [], 0.5)[0]
        release.touch()
        out, _err = proc.communicate(timeout=10)
        assert out == b""
        assert proc.returncode == 0
        return held
    finally:
        release.touch()
        _stop(proc)


def _sleeper(python, tmp_path, *args):
    """(the Popen, the pid of the interpreter that runs the sleeper)."""
    pid_file = tmp_path / "pid"
    proc = subprocess.Popen([python, "-c", _SLEEPER, str(pid_file), *args], env=_clean_env())
    if not _wait_for(pid_file.exists):
        _stop(proc)
        raise AssertionError("the sleeper did not start")
    return proc, int(pid_file.read_text(encoding="utf-8"))


@needs_launcher
def test_the_launcher_holds_the_output_its_child_closed(launcher, tmp_path):
    """A Windows venv's python.exe keeps the child's standard handles until the child is
    gone, so a reader sees no end of output while the child lives on; the interpreter run
    directly gives it at once.
    MUTATION: execv without the fork (no launcher process) - red."""
    (tmp_path / "direct").mkdir()
    (tmp_path / "launched").mkdir()
    assert _holds_output(_REAL_PYTHON, tmp_path / "direct") is False
    assert _holds_output(launcher, tmp_path / "launched") is True


@needs_launcher
def test_a_killed_launcher_takes_its_child_along(launcher, tmp_path):
    """Windows' job object ends the interpreter with its launcher; without that a killed
    launcher left a child holding a lock.
    MUTATION: drop PR_SET_PDEATHSIG - red (the child survives)."""
    proc, pid = _sleeper(launcher, tmp_path)
    child = psutil.Process(pid)
    try:
        assert child.ppid() == proc.pid
        proc.kill()
        proc.wait(timeout=10)
        assert still_running([child]) == [], "the child outlived its killed launcher"
    finally:
        _stop(proc)
        if psutil.pid_exists(pid):
            try:
                child.kill()
            except psutil.Error:
                pass


@needs_launcher
def test_the_launcher_ends_as_its_child_did(launcher, tmp_path):
    """An exit code passes through; a SIGTERM to the launcher reaches the child, and the
    child's death by a signal is re-raised, so POSIX `returncode == -SIGTERM` keeps its
    meaning; so is a signal the child sent itself.
    MUTATION: exit(1) instead of re-raising - red; do not forward SIGTERM - red (hangs to
    the deadline)."""
    assert subprocess.run([launcher, "-c", "raise SystemExit(7)"], env=_clean_env(),
                          timeout=60).returncode == 7
    proc, _pid = _sleeper(launcher, tmp_path)
    try:
        proc.terminate()
        assert proc.wait(timeout=10) == -signal.SIGTERM
    finally:
        _stop(proc)
    assert subprocess.run([launcher, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"],
                          env=_clean_env(), timeout=60).returncode == -signal.SIGKILL


@needs_launcher
def test_a_child_reports_the_launcher_as_its_interpreter(launcher, tmp_path):
    """A Windows interpreter started by the launcher reports the launcher as sys.executable,
    so a Python child spawned from it goes through the launcher again. The launcher hands
    its own path to its child alone, and the child clears it once read, as Windows does with
    __PYVENV_LAUNCHER__: an interpreter started any other way (another venv's, which a
    restart test re-executes) reports itself, even as a grandchild that inherits the rest of
    the environment.
    MUTATION: drop the sys.executable line from the snippet - red; read the variable
    without removing it - red (the grandchild reports the launcher); the launcher does not
    set it - red."""
    snippet = tmp_path / "sitecustomize_snippet.py"
    snippet.write_text(_blocker(), encoding="utf-8")
    load = ("import os, subprocess, sys; exec(compile(open(sys.argv[1], encoding='utf-8')"
            ".read(), 'sitecustomize', 'exec')); ")
    grandchild = (f"import sys; exec(compile(open({str(snippet)!r}, encoding='utf-8').read(), "
                  "'sitecustomize', 'exec')); print(sys.executable)")
    code = load + ("print(sys.executable); sys.stdout.flush(); "
                   f"subprocess.run([sys.argv[2], '-c', {grandchild!r}])")

    def reported(python):
        out = subprocess.run([python, "-c", code, str(snippet), _REAL_PYTHON],
                             capture_output=True, text=True, timeout=60, env=_clean_env())
        assert out.returncode == 0, out.stderr
        return out.stdout.splitlines()
    assert reported(launcher) == [launcher, _REAL_PYTHON]
    assert reported(_REAL_PYTHON) == [_REAL_PYTHON, _REAL_PYTHON]


@needs_launcher
def test_the_launcher_shows_its_given_argv(launcher, tmp_path):
    """Both processes carry the same arguments in the process table, as on Windows, where
    a scan by command line finds the launcher and its interpreter.
    MUTATION: execv without the fork - red (the Popen's pid is the interpreter)."""
    proc, pid = _sleeper(launcher, tmp_path, "an argument")
    try:
        shown = psutil.Process(proc.pid)
        assert shown.cmdline() == [launcher, "-c", _SLEEPER, str(tmp_path / "pid"), "an argument"]
        assert [c.pid for c in shown.children()] == [pid]
        assert psutil.Process(pid).cmdline() == [_REAL_PYTHON, *shown.cmdline()[1:]]
    finally:
        _stop(proc)


@needs_launcher
@pytest.mark.parametrize("failure", ["refused exec", "interpreter missing"])
def test_a_launcher_that_cannot_run_is_not_installed(monkeypatch, tmp_path, failure):
    """A temp dir on a noexec mount builds the launcher and then refuses to start it. It is
    tried once before the run, so the axis says it is not available and pytest runs on
    the real interpreter, rather than the run failing at its first exec, or a failed run
    being retried with no way to tell the launcher from a test.
    MUTATION: drop the trial run - red (the path is returned)."""
    module = _module()
    real = _REAL_PYTHON if failure == "refused exec" else str(tmp_path / "no-python")
    real_run = module.subprocess.run

    def run(command, **kwargs):
        done = real_run(command, **kwargs)
        if failure == "refused exec" and command[0] == shutil.which("cc"):
            # What a noexec mount does to the file the compiler just wrote.
            Path(command[command.index("-o") + 1]).chmod(0o644)
        return done
    monkeypatch.setattr(module.subprocess, "run", run)
    assert module._venv_launcher(tmp_path, real) == (
        None, "not available here (the launcher cannot run)")


@needs_launcher
def test_a_refused_parent_death_signal_stops_the_child(tmp_path):
    """Where a syscall filter refuses PR_SET_PDEATHSIG, the interpreter would run on
    unbound to its launcher: the child stops with a message instead. Forced here with a
    signal number prctl refuses (EINVAL).
    MUTATION: ignore prctl's result - red (the interpreter runs)."""
    module = _module()
    folder = tmp_path / "refused"
    folder.mkdir()
    built = folder / "python"
    (folder / "launcher.c").write_text(module._launcher_source(_REAL_PYTHON, built),
                                       encoding="utf-8")
    subprocess.run([shutil.which("cc"), "-DVAF_PDEATHSIG=1000", "-o", str(built),
                    str(folder / "launcher.c")], check=True, capture_output=True, timeout=120)
    ran = tmp_path / "ran"
    out = subprocess.run([str(built), "-c", "import sys; open(sys.argv[1], 'w').close()",
                          str(ran)], capture_output=True, text=True, timeout=60, env=_clean_env())
    assert out.returncode == 127
    assert "venv launcher: prctl(PR_SET_PDEATHSIG)" in out.stderr
    assert not ran.exists(), "the interpreter ran without the parent-death signal"


def test_the_launcher_is_built_on_linux_only(monkeypatch, tmp_path):
    """macOS has no PR_SET_PDEATHSIG and Windows the real launcher; without a C compiler
    the axis is not installed, and the announcement says why.
    MUTATION: build it on darwin or win32 - red; drop the compiler check - red."""
    module = _module()
    for platform, reason in (("darwin", "not available here (Linux only"),
                             ("win32", "real host")):
        monkeypatch.setattr(module.sys, "platform", platform)
        path, why = module._venv_launcher(tmp_path, sys.executable)
        assert path is None and why.startswith(reason), (platform, why)
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    assert module._venv_launcher(tmp_path, sys.executable) == (
        None, "not available here (no C compiler)")
    assert not (tmp_path / "venv-launcher").exists()


def test_main_runs_pytest_through_the_launcher(monkeypatch, capsys, tmp_path):
    """With a launcher, pytest itself starts through it (on the Windows runner `python -m
    pytest` has the launcher as its parent too), which hands its path to pytest itself, and a
    Linux-only test that inspects its own child finds the real interpreter; without one,
    the interpreter runs pytest and the announcement gives the reason.
    MUTATION: run pytest with sys.executable regardless - red; drop the exported real
    interpreter - red; drop the announcement line - red."""
    module = _module()
    fake = str(tmp_path / "venv-launcher" / "python")
    argv = []
    env = _child_env(module, monkeypatch, "linux", None,
                     launcher=lambda directory, real: (Path(fake), None), argv=argv)
    assert argv[0] == fake
    # The launcher hands its path to its own child; exported, it would reach interpreters
    # it never started.
    assert "VAF_HOSTILE_VENV_LAUNCHER" not in env
    assert env["VAF_HOSTILE_REAL_PYTHON"] == sys.executable
    assert (f"  venv launcher   Python runs as two processes through {fake}"
            in capsys.readouterr().out)
    env = _child_env(module, monkeypatch, "linux", None, argv=argv)
    assert argv[0] == sys.executable
    assert "VAF_HOSTILE_VENV_LAUNCHER" not in env and "VAF_HOSTILE_REAL_PYTHON" not in env
    assert "  venv launcher   not available here (stubbed)" in capsys.readouterr().out


# ---- the caseless-temp axis ------------------------------------------------------------------

def test_the_caseless_axis_wraps_the_run(monkeypatch, capsys, tmp_path):
    """Where the host can make a case-insensitive folder, pytest runs behind the axis's
    command with TMPDIR and its basetemp in that folder, and the announcement says so; a
    run stopped by the self-check is named. MUTATION: run pytest without the prefix - red;
    leave TMPDIR as it was - red; drop the basetemp - red."""
    module = _module()
    folder = tmp_path / "caseless" / "t"

    def caseless(directory):
        return ["unshare-stand-in"], folder, None

    argv = []
    env = _child_env(module, monkeypatch, "linux", None, argv=argv, caseless=caseless)
    assert argv[0] == "unshare-stand-in" and argv[2:4] == ["-m", "pytest"]
    assert f"--basetemp={folder / 'pt'}" in argv
    assert argv[-3:] == ["-p", "vaf_hostile_refusals", "tests/test_example.py"]
    assert env["TMPDIR"] == str(folder)
    assert f"  caseless temp   TMPDIR and pytest's basetemp in {folder}" in \
        capsys.readouterr().out
    _child_env(module, monkeypatch, "linux", None, caseless=caseless,
               returncode=module._CASELESS_NOT_FOLDED)
    assert "FAILED caseless temp: the folder did not fold case" in capsys.readouterr().out


def test_without_the_caseless_axis_the_run_is_unchanged(monkeypatch, capsys):
    """Where no case-insensitive folder can be made, pytest runs as before and the
    announcement gives the reason; off Linux the host is real. MUTATION: set TMPDIR without
    the axis - red; report macOS as simulated - red."""
    module = _module()
    monkeypatch.delenv("TMPDIR", raising=False)
    argv = []
    env = _child_env(module, monkeypatch, "linux", None, argv=argv)
    assert "TMPDIR" not in env
    assert not any(arg.startswith("--basetemp") for arg in argv)
    assert "  caseless temp   not available here (stubbed)" in capsys.readouterr().out
    fresh = _module()
    monkeypatch.setattr(fresh.sys, "platform", "darwin")
    assert fresh._caseless_temp("unused") == (None, None, "real host, not simulated")


def _caseless_or_skip(module, tmp_path):
    prefix, folder, why = module._caseless_temp(tmp_path)
    if prefix is None:
        pytest.skip(f"caseless temp {why}")
    return prefix, folder


_CASE_PROBE = r"""
import os, pathlib, sys
folder = pathlib.Path(sys.argv[1])
(folder / "Ab").mkdir()
st = os.statvfs(folder)
print(int((folder / "aB").is_dir()), os.path.basename(os.path.realpath(folder / "aB")),
      os.getuid(), os.stat(sys.argv[2]).st_uid, st.f_blocks * st.f_frsize)
"""


def test_the_caseless_folder_ignores_case_as_apfs_does(tmp_path):
    """The axis's folder answers to another spelling, ``realpath`` keeps the typed one (as
    on APFS), and a file of this account keeps its owner inside. Runs the real namespace
    where the host allows it (Linux 6.13 or later, unprivileged user namespaces). The
    tmpfs is bounded at 8 GiB, never the kernel's default of half the RAM, and its use is
    reported once the command ended.
    MUTATION: drop ``chattr +F`` - red (the self-check stops it); drop the nested
    ``--map-user`` - red (the owner reads as root); mount without ``size=`` - red."""
    module = _module()
    prefix, folder = _caseless_or_skip(module, tmp_path)
    mine = tmp_path / "mine"
    mine.write_bytes(b"")
    out = subprocess.run(prefix + [sys.executable, "-I", "-c", _CASE_PROBE, str(folder),
                                   str(mine)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["1", "aB", str(os.getuid()), str(os.getuid()),
                                  str(8 << 30)]
    assert "KiB of 8g in use after the run" in out.stderr


def test_a_caseless_folder_that_does_not_fold_stops_the_run(tmp_path, monkeypatch):
    """A tmpfs that was mounted but whose folder does not ignore case (no ``chattr +F``)
    must not pass for the axis: the probe stops the run with a message, and the run's own
    command exits with the script's code. MUTATION: drop the self-check - red."""
    module = _module()
    for name in ("real", "plain", "probe"):
        (tmp_path / name).mkdir()
    _caseless_or_skip(module, tmp_path / "real")
    broken = module._CASELESS_SCRIPT.replace('chattr +F "$dir/t"', "true")
    assert broken != module._CASELESS_SCRIPT
    monkeypatch.setattr(module, "_CASELESS_SCRIPT", broken)
    out = subprocess.run(module._caseless_command(tmp_path / "plain") + ["true"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == module._CASELESS_NOT_FOLDED, out.stderr
    assert "does not fold case" in out.stderr
    with pytest.raises(SystemExit, match="does not fold case"):
        module._caseless_temp(tmp_path / "probe")


def test_a_basetemp_of_the_callers_is_refused_under_the_caseless_axis(monkeypatch, capsys,
                                                                     tmp_path):
    """A caller's --basetemp would put pytest's folders outside the folder that ignores
    case: with the axis active the run is refused before pytest starts; without the axis
    the option passes through. MUTATION: drop the refusal - red."""
    module = _module()
    folder = tmp_path / "caseless" / "t"
    ran = []
    monkeypatch.setattr(module, "_crlf_checkout_files", lambda: [])
    monkeypatch.setattr(module, "_venv_launcher", _no_launcher)
    monkeypatch.setattr(module.subprocess, "run",
                        lambda command, cwd, env: (ran.append(command),
                                                   SimpleNamespace(returncode=0))[1])
    for spelling in (["--basetemp=/elsewhere"], ["--basetemp", "/elsewhere"]):
        monkeypatch.setattr(module, "_caseless_temp",
                            lambda directory: (["unshare-stand-in"], folder, None))
        monkeypatch.setattr(sys, "argv", ["hostile_env.py", "tests/test_example.py",
                                          *spelling])
        assert module.main() == 2
        assert "--basetemp is set by the caseless temp axis" in capsys.readouterr().out
        assert ran == []
    monkeypatch.setattr(module, "_caseless_temp", _no_caseless)
    assert module.main() == 0
    assert ran[-1][-1] == "/elsewhere"
    capsys.readouterr()


def test_a_basetemp_inside_an_argfile_is_refused_too(monkeypatch, capsys, tmp_path):
    """pytest reads ``@file`` as one argument per line, nested files too: a --basetemp in
    one is refused under the caseless axis like one on the command line, and an argfile
    that only selects tests runs. MUTATION: check the command line without expanding
    argfiles - red."""
    module = _module()
    folder = tmp_path / "caseless" / "t"
    ran = []
    monkeypatch.setattr(module, "_crlf_checkout_files", lambda: [])
    monkeypatch.setattr(module, "_venv_launcher", _no_launcher)
    monkeypatch.setattr(module, "_caseless_temp",
                        lambda directory: (["unshare-stand-in"], folder, None))
    monkeypatch.setattr(module.subprocess, "run",
                        lambda command, cwd, env: (ran.append(command),
                                                   SimpleNamespace(returncode=0))[1])
    inner = tmp_path / "inner.args"
    inner.write_text("-q\n--basetemp=/elsewhere\n", encoding="utf-8")
    outer = tmp_path / "outer.args"
    outer.write_text(f"tests/test_example.py\n@{inner}\n", encoding="utf-8")
    selects = tmp_path / "selects.args"
    selects.write_text("tests/test_example.py\n-k\nfast\n", encoding="utf-8")
    for argfile in (inner, outer):
        monkeypatch.setattr(sys, "argv", ["hostile_env.py", f"@{argfile}"])
        assert module.main() == 2
        assert "--basetemp is set by the caseless temp axis" in capsys.readouterr().out
    assert ran == []
    monkeypatch.setattr(sys, "argv", ["hostile_env.py", f"@{selects}"])
    assert module.main() == 0
    assert ran[-1][-3:] == ["tests/test_example.py", "-k", "fast"]
    capsys.readouterr()


def _argfile_main(module, monkeypatch, argv):
    """main() with `argv` and the axis on, subprocess.run faked: (its code, the commands)."""
    ran = []
    monkeypatch.setattr(module, "_crlf_checkout_files", lambda: [])
    monkeypatch.setattr(module, "_venv_launcher", _no_launcher)
    monkeypatch.setattr(module, "_caseless_temp",
                        lambda directory: (["unshare-stand-in"], Path(directory) / "t", None))
    monkeypatch.setattr(module.subprocess, "run",
                        lambda command, cwd, env: (ran.append(command),
                                                   SimpleNamespace(returncode=0))[1])
    monkeypatch.setattr(sys, "argv", ["hostile_env.py", *argv])
    return module.main(), ran


def test_an_argfile_is_read_once_and_pytest_gets_its_lines(monkeypatch, capsys, tmp_path):
    """A pipe or /dev/stdin cannot be read twice: the check and pytest share one reading,
    and pytest gets the lines, never the @file again. MUTATION: hand pytest the original
    arguments - red."""
    module = _module()
    argfile = tmp_path / "selects.args"
    argfile.write_text("tests/test_example.py\n-k\nfast\n", encoding="utf-8")
    reads = []
    real = module._read_argfile
    monkeypatch.setattr(module, "_read_argfile", lambda path: (reads.append(path), real(path))[1])
    code, ran = _argfile_main(module, monkeypatch, [f"@{argfile}"])
    assert code == 0 and len(reads) == 1
    assert ran[-1][-3:] == ["tests/test_example.py", "-k", "fast"]
    assert not any(arg.startswith("@") for arg in ran[-1])
    capsys.readouterr()


def test_argfiles_nest_to_any_depth_and_a_cycle_is_refused(monkeypatch, capsys, tmp_path):
    """Twelve nested argfiles are all read, so a --basetemp in the last is refused; a file
    that names itself again is refused with a message instead of reading forever.
    MUTATION: stop expanding after ten levels - red; drop the cycle check - red."""
    module = _module()
    files = [tmp_path / f"a{i}.args" for i in range(12)]
    for here, nxt in zip(files, files[1:]):
        here.write_text(f"@{nxt}\n", encoding="utf-8")
    files[-1].write_text("--basetemp=/elsewhere\n", encoding="utf-8")
    code, ran = _argfile_main(module, monkeypatch, [f"@{files[0]}"])
    assert code == 2 and ran == []
    assert "--basetemp is set by the caseless temp axis" in capsys.readouterr().out
    files[-1].write_text(f"@{files[0]}\n", encoding="utf-8")
    code, ran = _argfile_main(module, monkeypatch, [f"@{files[0]}"])
    assert code == 2 and ran == []
    assert "names itself" in capsys.readouterr().out


def _argparse_reads(argfile, version=None):
    """Whether pytest could read ``argfile`` under the current error handler: the oracle of
    the argfile tests. From Python 3.12 on that is argparse itself, as pytest configures it
    (``fromfile_prefix_chars="@"``), which decodes with the file-system encoding and its
    handler. Before 3.12 argparse opened the file with the locale encoding and strict
    errors, and the script keeps 3.12's reading there (`_read_argfile`, deliberate), so the
    oracle is that reading itself. ``version`` stands in for ``sys.version_info``."""
    if (version or sys.version_info) < (3, 12):
        try:
            with open(argfile, encoding=sys.getfilesystemencoding(),
                      errors=sys.getfilesystemencodeerrors()) as fh:
                fh.read()
        except UnicodeDecodeError:
            return False
        return True
    import argparse
    parser = argparse.ArgumentParser(fromfile_prefix_chars="@")
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--basetemp")
    try:
        parser.parse_known_args([f"@{argfile}"])
    except UnicodeDecodeError:
        return False
    return True


def _strict_utf8_open(path, *args, **kwargs):
    """argparse 3.10 and 3.11's ``open(path)`` on a UTF-8 locale: strict UTF-8."""
    return open(path, encoding="utf-8", errors="strict")


@pytest.mark.parametrize("argparse_of", ["this python", "3.11"])
@pytest.mark.parametrize("handler", ["host", "surrogatepass", "strict"])
def test_an_undecodable_argfile_is_read_as_argparse_reads_it(monkeypatch, capsys, tmp_path,
                                                             handler, argparse_of):
    """argparse of Python 3.12 and later decodes an argfile with the file-system encoding and
    its error handler, and the script does what it does under each: where it reads a line
    that is not valid there (POSIX, surrogateescape), its --basetemp is refused and its
    other lines reach pytest unchanged; where it raises (Windows, surrogatepass; or strict),
    the run is refused with exit 2 and a message naming the argfile, never a traceback.

    The non-host handlers are the simulated Windows branch: the handler is read at call
    time by argparse and the script alike, so a test that assumed Linux's handler (the
    undecodable line is read) failed here under surrogatepass the way it failed on the
    Windows runner. ``3.11`` emulates the argparse of Python 3.10 and 3.11 (``open(path)``,
    strict UTF-8): the script keeps 3.12's reading there, so the oracle is that reading and
    the outcome is the same as on 3.12.
    MUTATION: decode strictly and pass the file through when that fails - red (host);
    hardcode errors="surrogateescape" - red (surrogatepass, strict); let the
    UnicodeDecodeError escape main() - red (surrogatepass, strict); drop the version gate
    of the oracle - red (host, 3.11)."""
    module = _module()
    version = None
    if argparse_of == "3.11":
        import argparse
        monkeypatch.setattr(argparse, "open", _strict_utf8_open, raising=False)
        version = (3, 11)
    if handler != "host":
        monkeypatch.setattr(sys, "getfilesystemencodeerrors", lambda: handler)
    argfile = tmp_path / "odd.args"
    argfile.write_bytes(b"tests/test_\xff.py\n--basetemp=/elsewhere\n")
    reads = _argparse_reads(argfile, version)
    if handler == "host" and sys.platform.startswith("linux"):
        assert reads, "Linux's handler is surrogateescape: the line is read"
    code, ran = _argfile_main(module, monkeypatch, [f"@{argfile}"])
    out = capsys.readouterr().out
    assert code == 2 and ran == []
    if not reads:
        assert f"the argfile @{argfile} is not valid" in out, out
        assert "so the check cannot read it" in out and "save it as" in out, out
        assert "pytest" not in out.replace(f"@{argfile}", "@F"), out
        assert "Traceback" not in out, out
        return
    assert "--basetemp is set by the caseless temp axis" in out, out
    argfile.write_bytes(b"tests/test_\xff.py\n")
    code, ran = _argfile_main(module, monkeypatch, [f"@{argfile}"])
    assert code == 0
    assert os.fsencode(ran[-1][-1]) == b"tests/test_\xff.py"
    capsys.readouterr()


def test_the_undecodable_argfile_message_fits_a_terminal(monkeypatch, capsys, tmp_path):
    """The refusal is split into lines of at most 80 columns besides the argfile's own path,
    and says what to do. MUTATION: print it on one line - red."""
    module = _module()
    monkeypatch.setattr(sys, "getfilesystemencodeerrors", lambda: "strict")
    argfile = tmp_path / "odd.args"
    argfile.write_bytes(b"tests/test_\xff.py\n")
    code, _ran = _argfile_main(module, monkeypatch, [f"@{argfile}"])
    out = capsys.readouterr().out
    assert code == 2
    lines = out.replace(f"@{argfile}", "@F").splitlines()
    assert len(lines) == 3 and all(len(line) <= 80 for line in lines), lines
    assert lines[-1].strip().startswith("save it as"), lines


def test_the_caseless_axis_passes_the_commands_exit_code_on(tmp_path):
    """The axis waits for pytest to report the folder's use, so pytest's own exit code must
    come out unchanged, or a red run would read green. MUTATION: exit 0 after the command -
    red."""
    module = _module()
    prefix, _folder = _caseless_or_skip(module, tmp_path)
    out = subprocess.run(prefix + [sys.executable, "-I", "-c", "raise SystemExit(3)"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 3, out.stderr


# Ends with its own code on TERM, so the axis's exit code shows whether it waited for the
# command's real end after passing the signal on. A repeat of the signal is ignored: under
# hostile_env's venv launcher a group's signal reaches the interpreter twice.
_TERM_SLEEPER = ("import os, signal, sys, time\n"
                 "def end(*a):\n"
                 "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                 "    sys.exit(3)\n"
                 "signal.signal(signal.SIGTERM, end)\n"
                 "print(os.getpid(), flush=True)\n"
                 "time.sleep(60)\n")


def _pid_alive(pid: int) -> bool:
    """Whether ``pid`` runs (a zombie has ended)."""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_ending_the_caseless_axis_ends_the_run_inside(tmp_path):
    """The axis waits for its command instead of becoming it: a TERM to the axis ends the
    command too (no pytest left running without its runner), and the axis exits with the
    command's own code. MUTATION: drop the trap - red (the command outlives the axis);
    stop waiting once the signal interrupted the wait - red (143 instead of 3)."""
    import signal
    module = _module()
    prefix, _folder = _caseless_or_skip(module, tmp_path)
    runner = subprocess.Popen(prefix + [sys.executable, "-I", "-c", _TERM_SLEEPER],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    inner = None
    try:
        inner = int(runner.stdout.readline())
        runner.send_signal(signal.SIGTERM)
        runner.wait(timeout=20)
        end = time.monotonic() + 10
        while _pid_alive(inner) and time.monotonic() < end:
            time.sleep(0.05)
        assert not _pid_alive(inner), "the command outlived the axis"
        assert runner.returncode == 3, runner.stderr.read()[-2000:]
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait(5)
        if inner is not None:
            try:
                os.kill(inner, signal.SIGKILL)
            except OSError:
                pass


# Starts a child of its own, then sleeps; an INT is its teardown (exit 4), a repeat of it
# ignored (under hostile_env's venv launcher a group's signal arrives twice).
_INT_SLEEPER = ("import signal, subprocess, sys, time\n"
                "def end(*a):\n"
                "    signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                "    sys.exit(4)\n"
                "signal.signal(signal.SIGINT, end)\n"
                "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                "print(kid.pid, flush=True)\n"
                "time.sleep(60)\n")


def test_an_interrupt_to_the_caseless_axis_tears_the_run_down(tmp_path):
    """Ctrl-C reaches the axis's shell: the command (pytest) gets an INT of its own, where
    pytest tears down after its KeyboardInterrupt (here: its INT handler), and the children
    it started go with its process group; the axis exits with the command's code.
    MUTATION: drop ``set -m`` - red (the command's child is left running); pass the INT on
    as TERM - red (no teardown)."""
    import signal
    module = _module()
    prefix, _folder = _caseless_or_skip(module, tmp_path)
    runner = subprocess.Popen(prefix + [sys.executable, "-I", "-c", _INT_SLEEPER],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    kid = None
    try:
        # Printed after its INT handler is in place: from here an INT is its teardown.
        kid = int(runner.stdout.readline())
        runner.send_signal(signal.SIGINT)
        runner.wait(timeout=20)
        end = time.monotonic() + 10
        while _pid_alive(kid) and time.monotonic() < end:
            time.sleep(0.05)
        assert not _pid_alive(kid), "the command's child outlived the interrupt"
        assert runner.returncode == 4, runner.stderr.read()[-2000:]
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait(5)
        if kid is not None:
            try:
                os.kill(kid, signal.SIGKILL)
            except OSError:
                pass


@pytest.mark.parametrize("host", ["here", "windows"])
def test_the_caseless_axis_runs_under_bash_and_needs_it(monkeypatch, tmp_path, host):
    """The axis's script runs under bash, never ``sh``: dash, Ubuntu's sh, turns job
    control off without a terminal. Without bash the axis is not available. The command
    line is built with stand-ins for the ids, so the test runs on every host; the
    ``windows`` case removes ``os.getuid`` and ``os.getgid``, which Windows lacks (the
    platform name is left alone: set process-wide, it would send ``shutil.which`` into its
    Windows-only branch). MUTATION: run the script with ``sh`` - red; drop the bash check
    - red; build the command line with the real ids - red (the ``windows`` case)."""
    module = _module()
    if host == "windows":
        monkeypatch.delattr(module.os, "getuid", raising=False)
        monkeypatch.delattr(module.os, "getgid", raising=False)
    monkeypatch.setattr(module.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(module.os, "getgid", lambda: 1000, raising=False)
    argv = module._caseless_command(tmp_path / "mount")
    shell = os.path.splitext(os.path.basename(argv[2]))[0].lower()
    assert shell == "bash" and argv[3] == "-c", argv[:4]
    real_which = module.shutil.which
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module.shutil, "which",
                        lambda name, *a, **k: None if name == "bash" else
                        (real_which(name, *a, **k) or f"/usr/bin/{name}"))
    prefix, folder, why = module._caseless_temp(tmp_path)
    assert (prefix, folder) == (None, None)
    assert why.startswith("not available here (no bash"), why


# Whether the command runs in a process group other than its caller's (under hostile_env's
# venv launcher the interpreter is the launcher's child, so it need not lead that group),
# and whether it started with SIGINT not ignored.
_JOB_PROBE = ("import os, signal, sys\n"
              "print(os.getpgrp() != int(sys.argv[1]), "
              "signal.getsignal(signal.SIGINT) is signal.default_int_handler)\n")


def test_job_control_is_on_inside_the_caseless_axis(tmp_path):
    """Inside the axis the command runs in a process group of its own, not its caller's,
    and starts with SIGINT not ignored (Python installs its handler only then), which is
    what an INT to the axis needs to reach pytest's teardown. MUTATION: ``set +m`` after
    ``set -m``, as dash leaves it without a terminal - red."""
    module = _module()
    prefix, _folder = _caseless_or_skip(module, tmp_path)
    out = subprocess.run(prefix + [sys.executable, "-I", "-c", _JOB_PROBE, str(os.getpgrp())],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.split() == ["True", "True"], out.stdout + out.stderr[-2000:]
