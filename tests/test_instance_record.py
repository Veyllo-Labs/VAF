# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The instance record: the running VAF says which process it is and how it
was started; `vaf stop`, `vaf status`, `vaf restart`, `vaf top` and the
self-updater read it, and fall back to the process table (the singleton-port
owner, else a command line that starts VAF with `tray` first) for a VAF
that kept none.

The record complements the service pid file a launcher writes: that file only
exists for `vaf start` and the tray dashboard, so the app shortcut, run_vaf.sh
and a bare tray were invisible to the updater and could only ever have been
brought back headless.
"""
import json
import os
import sys

import pytest

from vaf.core import instance


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: False)
    return tmp_path


class FakeProc:
    def __init__(self, pid, argv, env=None, status="running", cwd="/work", env_error=None,
                 listens=False):
        self.pid = pid
        self._listens = listens
        self.info = {"pid": pid, "cmdline": list(argv)}
        self._argv = list(argv)
        self._env = env or {}
        self._status = status
        self._cwd = cwd
        self._env_error = env_error

    def cmdline(self):
        return list(self._argv)

    def status(self):
        return self._status

    def environ(self):
        if self._env_error:
            raise self._env_error
        return dict(self._env)

    def cwd(self):
        return self._cwd

    def net_connections(self, kind="tcp"):
        """The process's OWN sockets - readable without root even on macOS."""
        if not self._listens:
            return []
        import psutil
        return [type("C", (), {"status": psutil.CONN_LISTEN,
                               "laddr": type("A", (), {"ip": "127.0.0.1",
                                                       "port": instance.TRAY_SINGLETON_PORT})()})()]


def _fake_table(monkeypatch, procs, port_owner=None, owner_ip="127.0.0.1"):
    """psutil as the finder sees it: the singleton-port owner (when given),
    then the process table."""
    import psutil as real
    by_pid = {p.pid: p for p in procs}

    def process(pid):
        try:
            return by_pid[pid]
        except KeyError:
            raise real.NoSuchProcess(pid)

    conns = []
    if port_owner is not None:
        conns = [type("C", (), {"status": real.CONN_LISTEN, "pid": port_owner,
                                "laddr": type("A", (), {"ip": owner_ip,
                                                        "port": instance.TRAY_SINGLETON_PORT})()})()]
    monkeypatch.setattr(real, "net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr(real, "process_iter", lambda attrs=None: iter(procs))
    monkeypatch.setattr(real, "Process", process)
    return real


_TRAY = [sys.executable, "-m", "vaf.main", "tray", "--no-top"]


# ── the instance's own side ──────────────────────────────────────────────────

def test_register_records_this_process(home):
    path = instance.register(instance.MODE_TRAY)
    assert path == home / ".vaf" / "instance.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    assert data["mode"] == "tray"
    assert data["python"] == sys.executable   # the venv interpreter, not argv[0]
    assert data["cwd"] == os.getcwd()
    assert data["started_at"]


def test_a_wrong_mode_is_a_programming_error(home):
    with pytest.raises(ValueError):
        instance.register("run")


def test_register_survives_an_unwritable_home(monkeypatch, tmp_path):
    """A read-only home must not stop VAF from starting."""
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x")
    monkeypatch.setattr(instance, "record_path", lambda: blocker / "instance.json")
    assert instance.register(instance.MODE_HEADLESS) is None


def test_unregister_removes_only_its_own_record(home):
    path = home / ".vaf" / "instance.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"pid": 999_999, "mode": "tray"}), encoding="utf-8")
    instance.unregister()             # a refused second instance must not erase the first's
    assert path.exists()
    instance.register(instance.MODE_TRAY)
    instance.unregister()
    assert not path.exists()


def test_a_stale_record_never_takes_the_new_one_with_it(home, monkeypatch):
    """A terminal that connects again asks every second while VAF starts after a crash: the new
    instance writes its record between the look at the old one and its removal. MUTATION: remove
    whatever stands there - red."""
    def _dead_and_replaced(pid):
        instance.record_path().write_text(json.dumps(
            {"pid": 777, "mode": instance.MODE_TRAY}), encoding="utf-8")
        return pid == 777
    instance.record_path().parent.mkdir(parents=True, exist_ok=True)
    instance.record_path().write_text(json.dumps(
        {"pid": 4321, "mode": instance.MODE_TRAY}), encoding="utf-8")
    monkeypatch.setattr(instance, "is_live_vaf_pid", _dead_and_replaced)
    assert instance.read_record() is None
    assert instance.read_record().pid == 777


def test_forget_removes_the_record_for_a_killed_pid(home):
    path = home / ".vaf" / "instance.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"pid": 4321, "mode": "headless"}), encoding="utf-8")
    instance.forget(1234)
    assert path.exists()
    instance.forget(4321)
    assert not path.exists()


# ── the tooling side ─────────────────────────────────────────────────────────

def test_read_record_trusts_only_a_live_tray_pid(home, monkeypatch):
    instance.register(instance.MODE_TRAY)
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: True)
    inst = instance.read_record()
    assert inst is not None and inst.pid == os.getpid() and inst.mode == "tray" and inst.recorded
    assert inst.python == sys.executable

    # The process is gone, or the pid now belongs to something else: stale, removed.
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: False)
    assert instance.read_record() is None
    assert not instance.record_path().exists()


def test_one_failed_look_does_not_cost_a_running_service_its_record(home, monkeypatch):
    """While the singleton port answers, the record stays: its process can be alive although this
    look did not see it, and a terminal attaches only to the service its record names. The next
    look finds it again. MUTATION: remove it whenever the look fails - red."""
    import psutil
    instance.register(instance.MODE_TRAY)

    class _Unreadable(FakeProc):
        def cmdline(self):
            raise psutil.AccessDenied(self.pid)

    def _other_namespace(pid):
        raise psutil.NoSuchProcess(pid)
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: True)
    for look in (lambda pid: _Unreadable(pid, _TRAY), _other_namespace):
        monkeypatch.setattr(psutil, "Process", look)
        assert instance.read_record() is None
    monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc(pid, _TRAY))
    found = instance.read_record()
    assert found is not None and found.pid == os.getpid()


_UNUSABLE = ["garbage", "[]", json.dumps({"pid": "x", "mode": "tray"}),
             json.dumps({"pid": 5, "mode": "run"}), json.dumps({"pid": -1, "mode": "tray"})]


@pytest.mark.parametrize("answers", [True, False])
@pytest.mark.parametrize("raw", _UNUSABLE)
def test_an_unusable_record_stays_while_a_vaf_answers_or_replaced_it(home, monkeypatch, raw,
                                                                     answers):
    """One rule for whatever names no running VAF: nothing answers on the port, and it is still
    the same one. MUTATION: drop either half - red."""
    path = home / ".vaf" / "instance.json"
    path.parent.mkdir(parents=True)
    path.write_text(raw, encoding="utf-8")
    new = json.dumps({"pid": 777, "mode": "tray"})

    def _listening(timeout=0.5):
        if not answers:
            path.write_text(new, encoding="utf-8")      # the VAF that starts writes its own
        return answers
    monkeypatch.setattr(instance, "singleton_listening", _listening)
    assert instance.read_record() is None
    assert path.read_text(encoding="utf-8") == (raw if answers else new)


@pytest.mark.parametrize("raw", _UNUSABLE)
def test_an_unusable_record_is_removed(home, monkeypatch, raw):
    path = home / ".vaf" / "instance.json"
    path.parent.mkdir(parents=True)
    path.write_text(raw, encoding="utf-8")
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: True)
    assert instance.read_record() is None
    assert not path.exists()


def test_live_check_wants_a_tray_entry_point(monkeypatch):
    """A reused pid running something else is not VAF, a zombie is not alive,
    and an interactive `vaf run` session is never the service."""
    procs = [FakeProc(1, _TRAY),
             FakeProc(2, ["/usr/bin/sleep", "60"]),
             FakeProc(3, _TRAY, status="zombie"),
             FakeProc(4, [sys.executable, "-m", "vaf.main", "run", "--web"])]
    _fake_table(monkeypatch, procs)
    assert instance.is_live_vaf_pid(1)
    assert not instance.is_live_vaf_pid(2)
    assert not instance.is_live_vaf_pid(3)
    assert not instance.is_live_vaf_pid(4)
    assert not instance.is_live_vaf_pid(5)


@pytest.mark.parametrize("argv, expected", [
    (["/venv/bin/python", "-m", "vaf.main", "tray"], True),
    (["/venv/bin/python", "-m", "vaf.main", "tray", "--no-top"], True),
    (["/venv/bin/python", "/venv/bin/vaf", "tray"], True),                    # console script
    # The package folder, how VAF starts itself.
    (["/home/user/VAF/venv/bin/python", "/home/user/VAF/vaf", "tray"], True),
    (["/home/user/VAF/venv/bin/python", "/home/user/VAF/vaf", "tray", "--no-top"], True),
    (["/venv/bin/python", "-X", "utf8", "-u", "/home/user/VAF/vaf", "tray"], True),
    (["C:\\My Apps\\VAF\\venv\\Scripts\\pythonw.exe", "C:\\My Apps\\VAF\\vaf", "tray"], True),
    (["/venv/bin/python", "/home/user/VAF/vaf", "run", "-p", "tray"], False),
    (["/venv/bin/python", "/home/user/VAF/vaf", "subagent", "run", "coder", "--task", "tray"], False),
    (["/venv/bin/python", "/home/user/VAF/vaf"], False),
    (["/venv/bin/python", "-c", "pass", "/home/user/VAF/vaf", "tray"], False),
    (["/venv/bin/python", "/home/user/other.py", "/home/user/VAF/vaf", "tray"], False),
    (["/bin/bash", "/home/user/VAF/vaf", "tray"], False),
    (["C:\\VAF\\venv\\Scripts\\pythonw.exe", "-m", "vaf.main", "tray"], True),
    (["C:\\VAF\\venv\\Scripts\\vaf.exe", "tray"], True),
    (["/venv/bin/python", "-X", "utf8", "-u", "-m", "vaf.main", "tray", "--no-top"], True),
    (["/venv/bin/python", "-Xutf8", "-OO", "-W", "ignore", "-m", "vaf.main", "tray"], True),
    (["/venv/bin/python", "-mvaf.main", "tray"], True),                       # joined -m
    (["/venv/bin/python", "-um", "vaf.main", "tray"], True),                  # clustered switches
    (["/venv/bin/python", "--check-hash-based-pycs", "always", "-m", "vaf.main", "tray"], True),
    (["/venv/bin/python", "/venv/bin/vaf", "tray", "--no-top"], True),
    (["/venv/bin/python3.13", "/venv/bin/vaf", "tray"], True),
    # The macOS framework binary re-execs with the script still at argv[1].
    (["/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python",
      "/venv/bin/vaf", "tray"], True),
    (["C:\\VAF\\venv\\Scripts\\VAF.EXE", "tray"], True),             # Windows names are case-free
    # pip's vaf.exe launcher starts its Python child with its own path as the script.
    (["C:\\VAF\\venv\\Scripts\\python.exe", "C:\\VAF\\venv\\Scripts\\vaf.exe", "tray"], True),
    # Both words present, neither a tray start: a folder named VAF is no program.
    (["/venv/bin/python", "/venv/bin/pytest", "/home/user/VAF", "-k", "tray"], False),
    (["C:\\Python313\\python.exe", "-m", "pytest", "C:\\Users\\user\\VAF", "-k", "tray"], False),
    (["/venv/bin/python", "-c", "import time; time.sleep(1)", "/home/user/VAF", "tray"], False),
    (["/bin/bash", "-c", "sleep 1", "bash", "/home/user/VAF", "tray"], False),
    (["C:\\VAF\\venv\\Scripts\\vaf.exe", "run", "-p", "tray"], False),    # vaf as the program
    (["/usr/local/bin/vaf", "run", "-p", "tray"], False),
    (["/usr/bin/vim", "/venv/bin/vaf", "tray"], False),                       # argv[0] no interpreter
    (["/venv/bin/python", "/venv/bin/vaf", "run", "-p", "tray"], False),      # a chat about trays
    (["/venv/bin/python", "-m", "vaf.main", "run", "-p", "tray"], False),
    (["/venv/bin/python", "-m", "vaf.main", "subagent", "run", "coder", "--task", "tray",
      "--task-id", "t1"], False),                                              # a sub-agent's task
    (["uv", "run", "vaf", "tray"], False),            # a wrapper; its Python child is the tray
    # vaf.main as an argument of something else, not the module -m runs.
    (["/venv/bin/python", "-c", "import time; time.sleep(600)", "vaf.main", "tray"], False),
    (["/venv/bin/python", "/home/user/script.py", "vaf.main", "tray"], False),
    (["/venv/bin/python", "/home/user/script.py", "-m", "vaf.main", "tray"], False),  # its own -m
    (["/venv/bin/python", "-c", "pass", "-m", "vaf.main", "tray"], False),
    (["/venv/bin/python", "-uc", "pass", "vaf.main", "tray"], False),
    (["/venv/bin/python", "--", "-m", "vaf.main", "tray"], False),
    (["/venv/bin/python", "-m", "pytest", "vaf.main", "tray"], False),
    (["/venv/bin/python", "-m", "pytest", "tray"], False),                  # another module
    (["/venv/bin/python", "-mpytest", "tray"], False),
    (["/venv/bin/python", "-", "-m", "vaf.main", "tray"], False),           # a program from stdin
    (["/venv/bin/python", "-c", "-m", "vaf.main", "tray"], False),          # -c takes "-m" as code
    (["/venv/bin/python", "-m", "vaf.main", "run", "--web"], False),          # somebody's session
    (["/venv/bin/python", "-m", "vaf.main", "update", "--yes"], False),       # the updater itself
    (["/venv/bin/python", "-m", "vaf.main", "top"], False),                   # a viewer
    (["/bin/bash", "-c", "echo vaf.main tray; timeout 40 launch.sh tray"], False),  # quoted words
    (["/venv/bin/python", "-m", "vaf.main"], False),
    ([], False),
    (None, False),
])
def test_is_tray_entry(argv, expected):
    assert instance.is_tray_entry(argv) is expected


@pytest.mark.parametrize("argv, args", [
    (["/venv/bin/python", "/home/user/VAF/vaf", "run", "--web"], ["run", "--web"]),
    (["/venv/bin/python", "/venv/bin/vaf", "stop"], ["stop"]),
    (["C:\\VAF\\venv\\Scripts\\vaf.exe", "top"], ["top"]),
    (["/venv/bin/python", "-u", "-m", "vaf.main", "update", "--yes"], ["update", "--yes"]),
    (["/venv/bin/python", "/home/user/VAF/vaf"], []),
    (["/venv/bin/python", "-m", "vaf.main"], []),
    (["/venv/bin/python", "-m", "pytest", "vaf.main"], None),
    (["/venv/bin/python", "/home/user/VAF/vaf/main.py", "run"], None),
    (["vim", "/home/user/VAF/vaf"], None),
    ([], None),
    (None, None),
])
def test_vaf_arguments(argv, args):
    """What a command line passes to VAF, for any command; None when it is not VAF."""
    assert instance.vaf_arguments(argv) == args


def test_scan_reads_the_mode_from_the_process_environment(monkeypatch):
    procs = [
        FakeProc(30, _TRAY, env={"VAF_NATIVE_WRAPPER": "1"}),
        FakeProc(10, _TRAY, env={}),
        FakeProc(40, [sys.executable, "-m", "vaf.main", "run"], env={}),
        FakeProc(50, _TRAY, env_error=PermissionError()),
        FakeProc(60, ["/usr/bin/sleep", "60"]),
        FakeProc(70, [sys.executable, "-m", "vaf.main", "update", "--yes"]),
    ]
    _fake_table(monkeypatch, procs)
    found = instance.scan_processes()
    assert [(i.pid, i.mode) for i in found] == [
        (30, "headless"),      # the env var that selects run_headless()
        (10, "tray"),          # no env var: the desktop app
        (50, "headless"),      # unreadable environment: the safe default
    ]
    assert all(not i.recorded for i in found)
    # A scanned instance names no interpreter: argv[0] of a macOS venv python is
    # the framework binary, which cannot see the venv. The relaunch uses its own.
    assert all(i.python == "" for i in found)
    assert found[0].cwd == "/work"


def test_scan_prefers_the_singleton_port_owner(monkeypatch):
    """argv cannot tell the service from a dashboard watching it; the port
    can, and the owner's environment still says which mode it runs in."""
    owner = FakeProc(4242, _TRAY, env={})
    viewer = FakeProc(99, [sys.executable, "-m", "vaf.main", "tray"], env={})
    _fake_table(monkeypatch, [viewer, owner], port_owner=4242)
    found = instance.scan_processes()
    assert [(i.pid, i.mode) for i in found] == [(4242, "tray")]


def test_scan_matches_only_a_tray_start(monkeypatch):
    """Without a port owner the scan decides by argv, and only VAF started with
    `tray` counts, in every form it is started in (the running VAF can be older
    than the tool that looks for it): a chat or a sub-agent with the word `tray` among its arguments, or
    a `-c` program that merely carries both words, is somebody's work that
    `vaf stop` must not end. MUTATION: match the module form only - red."""
    procs = [
        FakeProc(81, [sys.executable, "-m", "vaf.main", "run", "-p", "tray"], env={}),
        FakeProc(82, [sys.executable, "-m", "vaf.main", "subagent", "run", "coder",
                      "--task", "tray", "--task-id", "t1"], env={}),
        FakeProc(83, _TRAY, env={}),
        FakeProc(84, [sys.executable, "-c", "import time; time.sleep(600)", "vaf.main", "tray"],
                 env={}),
        FakeProc(85, [sys.executable, "/home/user/VAF/vaf", "tray", "--no-top"], env={}),
        FakeProc(86, [sys.executable, "/venv/bin/vaf", "tray"], env={}),
        FakeProc(87, [sys.executable, "/home/user/VAF/vaf", "run", "-p", "tray"], env={}),
        FakeProc(88, [sys.executable, "/home/user/VAF/vaf", "subagent", "run", "coder",
                      "--task", "tray"], env={}),
    ]
    _fake_table(monkeypatch, procs)
    assert [p.pid for p in instance.locate_processes()] == [83, 85, 86]


def test_the_scan_and_the_record_check_share_one_rule():
    """One rule, not a second hand copy inside the scan."""
    import inspect
    src = inspect.getsource(instance.locate_processes)
    assert "is_tray_entry(" in src
    assert '"vaf.main" in' not in src


def test_scan_without_psutil_is_empty(monkeypatch):
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert instance.scan_processes() == []
    assert instance.locate_processes() == []


def test_find_running_prefers_the_record_then_the_table(home, monkeypatch):
    monkeypatch.setattr(instance, "scan_processes",
                        lambda: [instance.Instance(pid=5, mode="headless", recorded=False)])
    found = instance.find_running()
    assert found is not None and found.pid == 5 and not found.recorded

    instance.register(instance.MODE_TRAY)
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: True)
    found = instance.find_running()
    assert found is not None and found.pid == os.getpid() and found.recorded

    monkeypatch.setattr(instance, "scan_processes", lambda: [])
    instance.unregister()
    assert instance.find_running() is None


def test_the_cli_finder_reads_through_the_framework(monkeypatch):
    """One implementation of the identity rule: the CLI's finder is a name for
    the framework's, not a second copy."""
    import vaf.cli.cmd.service as svc
    sentinel = [object()]
    monkeypatch.setattr(instance, "locate_processes", lambda: sentinel)
    assert svc._find_vaf_processes() is sentinel
    assert svc.TRAY_SINGLETON_PORT == instance.TRAY_SINGLETON_PORT


# ── "is VAF up?": the strict answer ──────────────────────────────────────────

_DASHBOARD = [sys.executable, "-m", "vaf.main", "tray"]


def test_find_service_needs_the_singleton_port(home, monkeypatch):
    """The macOS lockout: the service had exited, a dashboard from its start kept
    running with the same command line, and the wide finder named it. Nothing
    accepts on the port, so nothing runs - whatever the process table holds, and
    even with a record whose pid a dashboard reused."""
    _fake_table(monkeypatch, [FakeProc(45, _DASHBOARD)])
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: False)
    assert instance.locate_processes(), "the wide finder does name the dashboard"
    assert instance.find_service() is None

    instance.register(instance.MODE_TRAY)
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: True)
    assert instance.find_service() is None


def test_find_service_names_the_recorded_instance_while_it_holds_the_port(home, monkeypatch):
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: True)
    instance.register(instance.MODE_TRAY)
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: True)
    _fake_table(monkeypatch, [FakeProc(os.getpid(), _TRAY, listens=True)])
    found = instance.find_service()
    assert found is not None and found.pid == os.getpid() and found.recorded


def test_a_record_alone_is_no_evidence(home, monkeypatch):
    """MUTATION: return the record without asking whether its process listens. A pid
    the dead service left in its record can be reused by a dashboard (same command
    line), and with another program on the port that dashboard would be the service."""
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: True)
    instance.register(instance.MODE_TRAY)
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: True)
    _fake_table(monkeypatch, [FakeProc(os.getpid(), _DASHBOARD, listens=False)])
    assert instance.find_service() is None
    assert instance.port_held_by_another() is True


def test_find_service_without_a_record_names_only_a_vaf_port_owner(home, monkeypatch):
    """Without a record the port's owner names the service - when it IS one."""
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: True)
    _fake_table(monkeypatch, [FakeProc(45, _DASHBOARD), FakeProc(46, _TRAY, listens=True)],
                port_owner=46)
    found = instance.find_service()
    assert found is not None and found.pid == 46 and not found.recorded


def test_another_program_on_the_port_is_not_vaf(home, monkeypatch):
    """MUTATION: fall back to the argv scan (or skip the owner's tray check) and the
    left-over dashboard is named as the service again - the lockout, one step removed."""
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: True)
    stranger = FakeProc(77, ["/usr/bin/some-daemon", "--port", "8002"])
    _fake_table(monkeypatch, [FakeProc(45, _DASHBOARD), stranger], port_owner=77)
    assert instance.find_service() is None


def test_an_owner_that_cannot_be_seen_is_found_by_its_own_sockets(home, monkeypatch):
    """macOS without root: the machine-wide owner lookup is empty, but each process's
    OWN sockets are readable. The one that listens is the service; the dashboard with
    the same command line does not listen."""
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: True)
    _fake_table(monkeypatch, [FakeProc(45, _DASHBOARD), FakeProc(46, _TRAY, listens=True)])
    found = instance.find_service()
    assert found is not None and found.pid == 46


def test_nobody_listening_among_the_candidates_is_not_guessed(home, monkeypatch):
    monkeypatch.setattr(instance, "singleton_listening", lambda timeout=0.5: True)
    _fake_table(monkeypatch, [FakeProc(45, _DASHBOARD), FakeProc(46, _TRAY)])
    assert instance.find_service() is None
    assert instance.port_held_by_another() is True


def test_singleton_listening_connects_and_never_binds(monkeypatch):
    """A real listener on a free port stands in for the tray's: the probe finds
    it, and finds nothing once it is gone."""
    import socket
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    monkeypatch.setattr(instance, "TRAY_SINGLETON_PORT", port)
    try:
        assert instance.singleton_listening() is True
    finally:
        srv.close()
    assert instance.singleton_listening() is False


def test_a_process_can_read_its_own_listener_on_every_platform(monkeypatch):
    """The evidence find_service() relies on, measured on the real OS: a process's OWN
    sockets include its listener. Runs on the macOS CI runner too, where the machine-wide
    owner lookup needs root and this per-process read must work without it."""
    import socket
    import psutil
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    monkeypatch.setattr(instance, "TRAY_SINGLETON_PORT", srv.getsockname()[1])
    try:
        assert instance._listens_on(psutil.Process(), instance.TRAY_SINGLETON_PORT) is True
    finally:
        srv.close()
    assert instance._listens_on(psutil.Process(), instance.TRAY_SINGLETON_PORT) is False


def test_a_listener_on_another_address_is_not_the_probed_one(monkeypatch):
    """MUTATION: match the port alone again and a process on a LAN address at 8002 is
    taken for the owner of the loopback listener the probe reached."""
    lan = FakeProc(88, _TRAY)
    _fake_table(monkeypatch, [lan], port_owner=88, owner_ip="192.0.2.10")
    assert instance._port_owner() is None
    for ip, answers in (("127.0.0.1", True), ("0.0.0.0", True), ("::", True),
                        ("192.0.2.10", False), ("10.0.0.5", False)):
        laddr = type("A", (), {"ip": ip, "port": instance.TRAY_SINGLETON_PORT})()
        assert instance._answers_probe(laddr, instance.TRAY_SINGLETON_PORT) is answers, ip


# ── waiting for the service ──────────────────────────────────────────────────

class _Clock:
    """`instance.time`, with a sleep that only moves the clock on."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        assert seconds > 0
        self.now += seconds


@pytest.fixture
def waiting(monkeypatch):
    """A service (pid 46) that started `age` seconds ago, whose web server listens on port
    8001 from `serves_after` seconds of the wait on and which ends after `ends_after`."""
    from types import SimpleNamespace

    import psutil
    clock = _Clock()
    world = SimpleNamespace(age=0.0, serves_after=None, ends_after=None, told=[], clock=clock,
                            uid=(1000, 1000), recorded=46)

    class _Proc(FakeProc):
        def uids(self):
            real, effective = world.uid if self.pid == 46 else (1000, 1000)
            return SimpleNamespace(real=real, effective=effective)

        def create_time(self):
            return 1000.0 - world.age

        def net_connections(self, kind="tcp"):
            since = clock.now - 1000.0
            if world.serves_after is None or since < world.serves_after:
                return []
            return [SimpleNamespace(status=psutil.CONN_LISTEN,
                                    laddr=SimpleNamespace(ip="127.0.0.1", port=8001))]

    def _process(pid):
        if world.ends_after is not None and clock.now - 1000.0 >= world.ends_after:
            return _Proc(pid, ["something-else"])           # the pid was given out again
        return _Proc(pid, _TRAY)
    monkeypatch.setattr(psutil, "Process", _process)
    # Somebody else listens there all the time: the machine-wide table has it, pid 46 has not.
    monkeypatch.setattr(psutil, "net_connections", lambda kind="tcp": [SimpleNamespace(
        status=psutil.CONN_LISTEN, pid=77, laddr=SimpleNamespace(ip="127.0.0.1", port=8001))])
    monkeypatch.setattr(instance, "time", clock)
    monkeypatch.setattr(instance, "read_record", lambda: world.recorded and instance.Instance(
        pid=world.recorded, mode="tray"))
    world.process = _process
    world.ask = lambda **k: (instance.wait_until_serving(
        instance.Instance(pid=46, mode="tray"), 8001, on_wait=world.told.append, **k),
        round(clock.now - 1000.0, 2))
    return world


@pytest.mark.parametrize("age, serves_after, ends_after, answer, told", [
    (500.0, 0.0, None, (instance.SERVING, 0.0), []),
    (500.0, None, None, (instance.NOT_SERVING, 3.0), [False]),      # the grace, no more
    (500.0, 0.5, None, (instance.SERVING, 0.5), []),
    (10.0, None, None, (instance.STILL_STARTING, 30.0), [True]),    # 40 s after its start
    (39.0, None, None, (instance.STILL_STARTING, 3.0), [True]),     # never less than the grace
    (0.0, 25.0, None, (instance.SERVING, 25.0), [True]),
    (0.0, None, 7.0, (instance.GONE, 7.0), [True]),
])
def test_wait_until_serving(waiting, age, serves_after, ends_after, answer, told):
    """MUTATION: use only the grace; take any process's listener on the port; go on waiting once
    the pid is another program's - red."""
    waiting.age, waiting.serves_after, waiting.ends_after = age, serves_after, ends_after
    assert waiting.ask() == answer
    assert waiting.told == told


def test_looking_once_does_not_wait(waiting):
    """MUTATION: ignore `wait=False` - red."""
    assert waiting.ask(wait=False) == (instance.NOT_SERVING, 0.0)


@pytest.mark.parametrize("uid", [(0, 0), (1001, 1001), (1001, 1000), (1000, 1001)])
def test_another_accounts_service_is_not_this_terminals(waiting, uid):
    """Root's terminal finds a user's service, and may read its sockets: it is refused at once,
    in the wait and in the last look. MUTATION: do not ask whose process it is; compare the
    real user id alone - red."""
    waiting.age, waiting.serves_after, waiting.uid = 500.0, 0.0, uid
    assert waiting.ask() == (instance.OTHER_ACCOUNT, 0.0)
    assert waiting.ask(wait=False) == (instance.OTHER_ACCOUNT, 0.0)


def test_root_uses_roots_service(monkeypatch, waiting):
    """A server whose VAF runs as root. MUTATION: refuse root - red."""
    waiting.age, waiting.serves_after = 500.0, 0.0
    monkeypatch.setattr(instance, "_process",
                        lambda pid: type("P", (type(waiting.process(pid)),), {
                            "uids": lambda s: type("U", (), {"real": 0, "effective": 0})()})(
                                pid, _TRAY))
    assert waiting.ask() == (instance.SERVING, 0.0)


class _Named:
    """A process as psutil shows it on Windows: a user name and no user ids."""

    def __init__(self, name):
        self._name = name

    def username(self):
        if self._name is None:
            raise PermissionError("access denied")
        return self._name


@pytest.mark.parametrize("name, same", [("PC\\ann", True), ("PC\\bob", False), (None, False)])
def test_the_account_on_windows_is_the_user_name(monkeypatch, name, same):
    """One that cannot be read is not ours. MUTATION: take an unreadable owner for the own -
    red."""
    monkeypatch.setattr(instance, "_process", lambda pid: _Named("PC\\ann"))
    assert instance._same_account(_Named(name)) is same


def test_this_process_runs_as_itself():
    """The real psutil, on every platform the suite runs on."""
    import psutil
    assert instance._same_account(psutil.Process()) is True


@pytest.mark.parametrize("recorded", [None, 47])
def test_a_service_of_another_data_folder_is_refused(waiting, recorded):
    """The record in this terminal's data folder does not name it: a terminal with another home
    folder. MUTATION: do not ask the record - red."""
    waiting.age, waiting.serves_after, waiting.recorded = 500.0, 0.5, recorded
    assert waiting.ask() == (instance.OTHER_FOLDER, 0.5)


@pytest.fixture
def starting(monkeypatch, waiting):
    """`await_service` over a process table of (pid, argv, seconds old, uid) that `table()`
    returns, with `find_service` naming pid 46 from `found_after` on and `held` telling whether
    something else holds the port. `ask()` -> (found, seconds waited, lines said)."""
    from types import SimpleNamespace

    import psutil
    clock = waiting.clock
    world = SimpleNamespace(table=lambda: [], found_after=None, held=False, ask=None)

    def _iter(attrs=None):
        for pid, argv, age, uid in world.table():
            proc = FakeProc(pid, argv)
            proc.info = {"create_time": clock.now - age}
            proc.uids = lambda u=uid: SimpleNamespace(real=u, effective=u)
            yield proc
    monkeypatch.setattr(psutil, "process_iter", _iter)
    monkeypatch.setattr(instance, "port_held_by_another", lambda: world.held)
    monkeypatch.setattr(instance, "find_service", lambda: (
        instance.Instance(pid=46, mode="tray") if world.found_after is not None
        and clock.now - 1000.0 >= world.found_after else None))

    def _ask():
        told = []
        found = instance.await_service(on_wait=lambda: told.append(1))
        return found and found.pid, clock.now - 1000.0, len(told)
    world.ask = _ask
    return world


def test_a_vaf_started_a_moment_ago_is_waited_for(starting, waiting):
    """`vaf restart` returns before the new process holds its port. MUTATION: answer with
    `find_service()` alone - red."""
    clock = waiting.clock
    starting.table = lambda: [(46, _TRAY, clock.now - 999.0, 1000)]
    starting.found_after = 4.0
    assert starting.ask() == (46, 4.0, 1)


@pytest.mark.parametrize("row", [
    (45, _DASHBOARD, 500.0, 1000),                         # an old one: a dashboard
    (46, _TRAY, 1.0, 1001),                                # another account's
    (47, ["some-server", "--port", "8002"], 1.0, 1000),    # not VAF
    (46, _TRAY, -3600.0, 1000),                            # started in the future
])
def test_what_is_not_a_starting_vaf_of_ours_is_not_waited_for(starting, row):
    """MUTATION: drop the age, the account or the command line from the rule; take a start time
    in the future for a fresh one - red."""
    starting.table = lambda: [row]
    assert starting.ask() == (None, 0.0, 0)


def test_a_fresh_program_on_the_port_ends_the_wait(starting):
    """Also while a VAF of this account starts beside it: that one cannot get the port.
    MUTATION: do not ask who holds the port - red."""
    starting.table, starting.held = lambda: [(46, _TRAY, 1.0, 1000)], True
    assert starting.ask() == (None, 0.0, 0)


def test_replacements_do_not_prolong_the_wait(starting):
    """A new tray process every moment, each one fresh: one limit for the whole wait. MUTATION:
    count from the youngest process only - red."""
    seen = []

    def _table():
        seen.append(1)
        assert len(seen) < 400, "the wait has no end"
        return [(1000 + len(seen), _TRAY, 0.5, 1000)]
    starting.table = _table
    assert starting.ask() == (None, 40.0, 1)


@pytest.mark.parametrize("age, left", [(0.0, 40.0), (-1.0, 40.0), (10.0, 30.0), (40.0, 0.0),
                                       (500.0, 0.0), (-3600.0, 0.0)])
def test_startup_left(waiting, age, left):
    """A second in the future is how a process of this moment can read; an hour is a clock that
    was set back. MUTATION: count any future start as fresh - red."""
    waiting.age = age
    assert instance.startup_left(46) == left


# ── who else is VAF: the local server is stopped by the last one ─────────────

@pytest.mark.parametrize("argv, counted", [
    # An automation in a terminal of its own, in both forms: it may be using the server.
    (["/venv/bin/python", "/home/user/VAF/vaf", "automation", "run", "ab12cd34"], 1),
    (["/venv/bin/python", "-m", "vaf.main", "automation", "run", "ab12cd34"], 1),
    (["/venv/bin/python", "/home/user/VAF/vaf", "subagent", "run", "coding_agent"], 1),
    (["/venv/bin/python", "/home/user/VAF/vaf", "tray"], 1),
    (["/usr/bin/python3", "/home/user/other.py"], 0),
])
def test_the_exit_check_counts_every_start_form(monkeypatch, capsys, argv, counted):
    """An ending VAF stops the local model server only when no other VAF runs, and names no
    other program on its stdout. MUTATIONS: ask the words of the command line alone - red for
    the automation; print the process it found - red."""
    from vaf.core.agent import Agent
    proc = FakeProc(4242, argv)
    proc.info.update(name="python", ppid=1)
    _fake_table(monkeypatch, [proc])
    assert Agent._check_other_vaf_processes(object()) == counted
    assert capsys.readouterr() == ("", "")
