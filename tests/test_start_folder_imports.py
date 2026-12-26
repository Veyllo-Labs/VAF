# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's processes take their modules from Python and from VAF, wherever they are started.

The rule and its boundaries are in the docstring of vaf/core/python_start.py. Most tests here
start real processes in a folder that holds modules under names VAF imports. Each one writes
its name into a file and then hands over to the real module, so one run counts all that were
taken. VAF, its sub-agents and its launchers must take none.

The list of the places that start a Python process is in tests/test_python_child_starts.py,
the recognition of a running VAF in tests/test_instance_record.py and tests/test_ui_bundle.py,
and the restart of every start form in tests/test_restart_reexec_argv.py.
"""
import json
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_program_lookup import PretendOs
from vaf.core import python_start
from vaf.version import __version__

ROOT = Path(__file__).resolve().parents[1]
FOLDER_START = [sys.executable, str(ROOT / "vaf"), "--version"]
posix_only = pytest.mark.skipif(os.name == "nt", reason="a shell script")

# Names VAF imports at every start: the standard library's and installed ones.
_NAMES = ("__future__", "typing", "subprocess", "re", "json", "logging", "contextlib", "dataclasses",
            "threading", "typer", "rich", "requests", "psutil")

_STAND_IN = '''\
import _io, sys
with _io.FileIO({mark!r}, "a") as _f:
    _f.write(b"{name}\\n")
_path = list(sys.path)
sys.path[:] = [p for p in _path if p not in {folder!r}]
del sys.modules["{name}"]
try:
    __import__("{name}")
finally:
    sys.path[:] = _path
'''


class StandIns:
    """A folder of stand-in modules, on demand with a `vaf` package, and what ran of it."""

    def __init__(self, base: Path):
        self.folder = base / "a folder"
        self.folder.mkdir()
        self.mark = base / "ran.txt"
        self.add(*_NAMES)

    def add(self, *names):
        spellings = ["", ".", str(self.folder), os.path.realpath(self.folder)]
        for name in names:
            (self.folder / f"{name}.py").write_text(
                _STAND_IN.format(mark=str(self.mark), name=name, folder=spellings), encoding="utf-8")
        return self

    def add_vaf(self):
        """A `vaf` package, by a mark and an exit: there is no going on as another program."""
        package = self.folder / "vaf"
        package.mkdir()
        for name in ("__init__.py", "__main__.py", "main.py"):
            (package / name).write_text(
                f"import _io\n_io.FileIO({str(self.mark)!r}, 'a').write(b'vaf\\n')\n"
                "raise SystemExit(97)\n", encoding="utf-8")
        return self

    def ran(self) -> list:
        return self.mark.read_text(encoding="utf-8").split() if self.mark.exists() else []


@pytest.fixture
def stand_ins(tmp_path):
    return StandIns(tmp_path)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """What a child gets on top of this process's environment, from which PYTHONPATH is gone:
    a scratch home."""
    for name in ("PYTHONPATH", "PYTHONSAFEPATH"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    return dict(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / "config"),
                XDG_DATA_HOME=str(home / "data"), XDG_CACHE_HOME=str(home / "cache"),
                XDG_STATE_HOME=str(home / "state"), APPDATA=str(home / "config"),
                LOCALAPPDATA=str(home / "data"), VAF_SKIP_DEP_CHECK="1",
                PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")


def _run(cmd, cwd, env, **extra):
    return subprocess.run([str(c) for c in cmd], cwd=str(cwd),
                          env={**os.environ, **env, **extra},
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=180)


def _assert_version(done):
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    assert f"Version: {__version__}" in done.stdout, done.stdout[-2000:]


# ── VAF's own start ──────────────────────────────────────────────────────────

def test_the_stand_ins_count(stand_ins, env):
    """The measuring stick: a start that reads the folder takes the stand-ins, and they hand
    over, so one run names more than the first."""
    done = _run([sys.executable, "-c", "import typing, typer; import rich.text; print(typer.Typer)"],
                stand_ins.folder, env)
    assert done.returncode == 0 and "typer" in done.stdout, done.stderr[-2000:]
    assert {"typing", "typer", "rich"} <= set(stand_ins.ran())


def test_the_package_folder_takes_nothing_from_the_current_folder(stand_ins, env):
    """MUTATIONS: import `vaf` in __main__.py without putting its own folder first; leave
    the package folder on the path (the PyGithub half below) - red."""
    stand_ins.add_vaf()
    _assert_version(_run(FOLDER_START, stand_ins.folder, env))
    assert stand_ins.ran() == []


def test_the_package_folder_works_in_safe_path_mode(stand_ins, env):
    """-I (3.10 to 3.13) and PYTHONSAFEPATH (from 3.11) change what Python puts first."""
    stand_ins.add_vaf()
    _assert_version(_run([sys.executable, "-I", *FOLDER_START[1:]], stand_ins.folder, env))
    _assert_version(_run(FOLDER_START, stand_ins.folder, env, PYTHONSAFEPATH="1"))
    assert stand_ins.ran() == []


def test_the_started_process_has_the_package_beside_the_installed_ones(tmp_path, env):
    """After the start the package folder is off the path (`vaf/github` would hide PyGithub)
    and the folder that holds `vaf` is on it. MUTATION: leave sys.path[0] - red."""
    probe = ("import json, runpy, sys\n"
             "import vaf.main\n"
             "vaf.main.main = lambda: print(json.dumps(sys.path))\n"
             f"sys.argv = [{str(ROOT / 'vaf')!r}]\n"
             f"runpy.run_path({str(ROOT / 'vaf')!r}, run_name='__main__')\n")
    (tmp_path / "probe.py").write_text(probe, encoding="utf-8")
    done = _run([sys.executable, tmp_path / "probe.py"], tmp_path, env, PYTHONPATH=str(ROOT))
    assert done.returncode == 0, done.stderr[-2000:]
    path = [os.path.normcase(p) for p in json.loads(done.stdout.strip().splitlines()[-1])]
    assert os.path.normcase(str(ROOT / "vaf")) not in path
    assert os.path.normcase(str(ROOT)) in path


def test_leave_start_folder_puts_the_parent_behind_the_standard_library(monkeypatch):
    """In a checkout that was never installed the parent is on the path through the start
    only. Nothing in it may shadow the standard library, and it goes before the installed
    packages. MUTATION: insert it first; do not insert it - red."""
    package, parent = str(ROOT / "vaf"), str(ROOT)
    stdlib = os.path.dirname(os.__file__)
    site = os.path.join(stdlib, "site-packages")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    for first in (package, parent, os.getcwd()):
        monkeypatch.setattr(sys, "path", [first, stdlib, site])
        python_start.leave_start_folder()
        assert sys.path == [stdlib, parent, site], first
    monkeypatch.setattr(sys, "path", [os.getcwd(), parent, stdlib, site])
    python_start.leave_start_folder()
    assert sys.path == [parent, stdlib, site]


def test_the_form_of_an_older_launcher_gets_the_clean_path_too(stand_ins, env):
    """`-m vaf.main`, as an older launcher or autostart entry has it, with the checkout named
    by PYTHONPATH. MUTATIONS: remove the first statement of main.py; move it below
    `import subprocess`; `from typing import` back in vaf/__init__.py - red."""
    for module in ("vaf.main", "vaf"):
        _assert_version(_run([sys.executable, "-m", module, "--version"], stand_ins.folder, env,
                             PYTHONPATH=str(ROOT)))
        assert stand_ins.ran() == [], module


def test_vaf_loads_nothing_of_its_own_before_the_path_is_right(stand_ins, env, tmp_path):
    """Without `site`, whose hooks (an editable install has one) load modules early and would
    hide it: `-m vaf.main` takes what `-m` takes for an empty module and nothing more.
    MUTATION: `from __future__ import annotations` in python_start.py - red."""
    import sysconfig
    paths = {sysconfig.get_paths()[k] for k in ("purelib", "platlib")}
    # What pywin32's own hook adds on Windows.
    paths |= {str(p) for site in set(paths) for sub in ("win32", "win32/lib", "pythonwin")
              if (p := Path(site) / sub).is_dir()}
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "an_empty_module.py").write_text("", encoding="utf-8")
    pythonpath = os.pathsep.join([str(ROOT), str(tmp_path / "lib"), *sorted(paths)])
    done = _run([sys.executable, "-S", "-m", "an_empty_module"], stand_ins.folder, env,
                PYTHONPATH=pythonpath)
    assert done.returncode == 0, done.stderr[-2000:]
    taken = stand_ins.ran()
    stand_ins.mark.unlink(missing_ok=True)
    _assert_version(_run([sys.executable, "-S", "-m", "vaf.main", "--version"], stand_ins.folder,
                         env, PYTHONPATH=pythonpath))
    assert stand_ins.ran() == taken


def test_the_console_script_drops_a_relative_pythonpath_first(tmp_path, env):
    """Installed packages load after VAF's first statement, with a clean path. MUTATION: drop the call at the top
    of main.py - red."""
    stand_ins = StandIns(tmp_path)
    for name in _NAMES:
        if name not in ("typer", "rich", "requests", "psutil"):
            (stand_ins.folder / f"{name}.py").unlink()
    script = tmp_path / "bin" / "vaf"
    script.parent.mkdir()
    script.write_text("import sys\nfrom vaf.main import main\nsys.exit(main())\n", encoding="utf-8")
    _assert_version(_run([sys.executable, script, "--version"], stand_ins.folder, env,
                         PYTHONPATH=os.pathsep.join([str(ROOT), "."])))
    assert stand_ins.ran() == []


def test_importing_vaf_changes_no_path(tmp_path, env):
    """A host program's sys.path and PYTHONPATH are its own, and `import vaf` loads nothing
    from outside the package, which is what lets an entry point act first. MUTATION: call
    leave_start_folder() in vaf/__init__.py; `from typing import` there - red."""
    probe = ("import os, sys\n"
             "before = (list(sys.path), os.environ['PYTHONPATH'], set(sys.modules))\n"
             "import vaf\n"
             "new = {m for m in set(sys.modules) - before[2] if m.split('.')[0] != 'vaf'}\n"
             "assert not new, new\n"
             "import vaf.core.subagent_spawn, vaf.core.python_start\n"
             "vaf.BaseTool\n"
             "assert before[:2] == (list(sys.path), os.environ['PYTHONPATH']), sys.path\n")
    done = _run([sys.executable, "-c", probe], tmp_path, env,
                PYTHONPATH=os.pathsep.join([str(ROOT), ".", ""]))
    assert done.returncode == 0, done.stderr[-2000:]


def test_no_top_level_name_of_the_package_hides_the_standard_library():
    """On 3.10 `runpy` is loaded while the package folder is first on the path."""
    names = {p.stem for p in (ROOT / "vaf").iterdir() if p.is_dir() or p.suffix == ".py"}
    assert names & set(sys.stdlib_module_names) == set()


# ── children ─────────────────────────────────────────────────────────────────

def test_a_child_runs_the_parents_own_vaf(stand_ins, env, tmp_path):
    """Another `vaf` in the current folder and on PYTHONPATH. MUTATION: return the
    `-m vaf.main` form from vaf_command - red."""
    stand_ins.add_vaf()
    other = tmp_path / "other"
    shutil.copytree(stand_ins.folder / "vaf", other / "vaf")
    done = _run(python_start.vaf_command("--version"), stand_ins.folder, env, PYTHONPATH=str(other))
    _assert_version(done)
    assert stand_ins.ran() == []
    _assert_no_subagent_import(stand_ins, env)


def _assert_no_subagent_import(stand_ins, env):
    """The sub-agent's own command line, up to its help."""
    done = _run(python_start.vaf_command("subagent", "run", "--help"), stand_ins.folder, env)
    assert done.returncode == 0, done.stderr[-2000:]
    assert stand_ins.ran() == []


def test_the_workbook_worker_reads_in_a_checkout_that_was_never_installed(tmp_path, env):
    """The worker is handed the parent's sys.path, and a checkout is on it only because the
    start put it there. MUTATION: do not add the package's parent - red."""
    import openpyxl
    book = tmp_path / "book.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "read by the worker"
    wb.save(book)
    copy = tmp_path / "checkout"
    shutil.copytree(ROOT / "vaf", copy / "vaf", ignore=shutil.ignore_patterns(
        "__pycache__", "media", "vendor", "web_ui", "coder_templates", "knowledge", "vocab"))
    (copy / "vaf" / "main.py").write_text(
        "def main():\n"
        "    import sys\n"
        "    import vaf\n"
        "    print(vaf.__file__)\n"
        "    print(vaf.workbook_text(sys.argv[1]))\n", encoding="utf-8")
    done = _run([sys.executable, copy / "vaf", book], tmp_path, env)
    assert done.returncode == 0, done.stderr[-3000:]
    assert Path(done.stdout.splitlines()[0]) == copy / "vaf" / "__init__.py"
    assert "read by the worker" in done.stdout


def test_vaf_command_of_an_older_version(monkeypatch, tmp_path):
    """`vaf update --tag` to a version without vaf/__main__.py replaces the package folder
    under the running updater, whose version check and restart must still start it. MUTATION:
    drop the fallback - red."""
    (tmp_path / "vaf").mkdir()
    monkeypatch.setattr(python_start, "package_folder", lambda: str(tmp_path / "vaf"))
    assert python_start.vaf_command("--version") == [sys.executable, "-m", "vaf.main", "--version"]
    (tmp_path / "vaf" / "__main__.py").write_text("", encoding="utf-8")
    assert python_start.vaf_command("--version", python="/x/python") == [
        "/x/python", str(tmp_path / "vaf"), "--version"]
    assert python_start.vaf_command("run", 5)[-1] == "5"


def test_the_updaters_version_check_runs_in_the_checkout(monkeypatch):
    """An older version is started in a form that looks for `vaf` there. MUTATION:
    drop `cwd` - red."""
    from vaf.cli.cmd import update
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, f"Version: {__version__}\n", "")
    monkeypatch.setattr(update.subprocess, "run", run)
    update._verify(__version__)
    assert calls[0][0] == FOLDER_START and calls[0][1]["cwd"] == str(ROOT)


# ── the environment of a child, and Python's own library helper ──────────────

def test_a_child_of_a_host_program_gets_the_absolute_parts_only(stand_ins, env, tmp_path):
    """A program that only imported `vaf` keeps its PYTHONPATH as it is; the VAF process it
    starts does not get the relative part. Real processes. MUTATION: return the environment
    unchanged from child_env - red."""
    stand_ins.add_vaf()
    host = tmp_path / "host.py"
    host.write_text(
        "import os, subprocess, sys\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from vaf.core.python_start import child_env, vaf_command\n"
        "os.environ['PYTHONPATH'] = '.' + os.pathsep\n"
        f"os.chdir({str(stand_ins.folder)!r})\n"
        "done = subprocess.run(vaf_command('--version'), env=child_env())\n"
        "assert os.environ['PYTHONPATH'] == '.' + os.pathsep\n"
        "sys.exit(done.returncode)\n", encoding="utf-8")
    _assert_version(_run([sys.executable, host], tmp_path, env))
    assert stand_ins.ran() == []


def test_child_env(monkeypatch):
    absolute = os.path.abspath("x")
    mixed = os.pathsep.join([".", absolute, ""])
    assert python_start.child_env({"A": "1", "PYTHONPATH": mixed}) == {"A": "1", "PYTHONPATH": absolute}
    assert python_start.child_env({"A": "1", "PYTHONPATH": "."}) == {"A": "1"}
    assert python_start.child_env({"A": "1"}) == {"A": "1"}
    monkeypatch.setenv("PYTHONPATH", mixed)
    assert python_start.child_env()["PYTHONPATH"] == absolute
    assert os.environ["PYTHONPATH"] == mixed


@pytest.mark.parametrize("mode, windows", [("piped", False), ("terminal", True), ("terminal", False)])
def test_every_way_to_open_a_sub_agent_carries_the_clean_variable(monkeypatch, tmp_path, mode, windows):
    """The piped child, the Windows console and the command line of a terminal window, which
    has an environment of its own. MUTATION: drop the line in open_new_terminal - red."""
    from vaf.core import platform as platform_mod
    from vaf.core.platform import Platform
    started = []

    class _Process:
        pid, stdout, returncode = 4242, None, 0

        def __init__(self, command, **kw):
            started.append((command, kw))
    monkeypatch.setattr(subprocess, "Popen", _Process)
    monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: windows))
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: False))
    monkeypatch.setattr(Platform, "has_command", staticmethod(lambda name: name == "xterm"))
    monkeypatch.setattr(platform_mod.Platform, "register_webui_subagent_process",
                        staticmethod(lambda **kw: None))
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path))
    absolute = str(tmp_path)
    for value, expected in ((os.pathsep.join([".", absolute]), absolute), (".", ""), (None, "")):
        if value is None:
            monkeypatch.delenv("PYTHONPATH", raising=False)
        else:
            monkeypatch.setenv("PYTHONPATH", value)
        started.clear()
        assert Platform._real_open_new_terminal(["run", "it"], extra_env={"VAF_SPAWN_MODE": mode})
        command, kw = started[0]
        if mode == "terminal" and not windows:
            assert f"PYTHONPATH={expected}" in command
        else:
            assert kw["env"]["PYTHONPATH"] == expected


@posix_only
@pytest.mark.parametrize("start_it_first", [False, True])
def test_the_library_helper_does_not_work_in_the_current_folder(stand_ins, env, tmp_path, start_it_first):
    """Under the `spawn` start method, the macOS default, the first progress bar, here the one
    of VAF's own model download, makes Python start a helper process. Real processes; the
    first case is the measuring stick. MUTATION: start the helper without changing the folder
    in start_library_helper - red."""
    stand_ins.add("multiprocessing", "linecache", "weakref", "signal", "base64")
    program = tmp_path / "program.py"
    program.write_text(
        "import multiprocessing, os, sys\n"
        "multiprocessing.set_start_method('spawn')\n"
        "from vaf.core import python_start\n"
        "real, sys.platform = sys.platform, 'darwin'\n"
        f"if {start_it_first}: python_start.start_library_helper()\n"
        "sys.platform = real\n"
        "from vaf.core.model_download_state import make_state_tqdm\n"
        "make_state_tqdm()(total=1, disable=True).close()\n"
        "print(os.getcwd())\n", encoding="utf-8")
    # The helper holds the output open until it has ended, so everything it loaded is counted.
    done = _run([sys.executable, program], stand_ins.folder, env, PYTHONPATH=str(ROOT))
    assert done.returncode == 0, done.stderr[-2000:]
    assert os.path.samefile(done.stdout.strip(), stand_ins.folder)
    assert (stand_ins.ran() == []) is start_it_first, stand_ins.ran()


@posix_only
def test_start_library_helper_comes_back_to_the_folder(monkeypatch, tmp_path):
    """Only on macOS and not in a bundle, and the current folder is the same afterwards, also
    when the helper does not start. MUTATIONS: do not go back; start it on every platform; in a
    bundle too - red."""
    from multiprocessing import resource_tracker
    monkeypatch.chdir(tmp_path)
    seen = []

    def ensure_running():
        seen.append(os.getcwd())
        raise OSError("no process")
    monkeypatch.setattr(resource_tracker, "ensure_running", ensure_running)
    monkeypatch.setattr(sys, "platform", "linux")
    python_start.start_library_helper()
    assert seen == []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    python_start.start_library_helper()
    assert seen == []
    monkeypatch.delattr(sys, "frozen")
    python_start.start_library_helper()
    assert len(seen) == 1 and os.path.samefile(seen[0], sys.prefix)
    assert os.path.samefile(os.getcwd(), tmp_path)


def test_every_entry_starts_the_helper_before_anything_else(monkeypatch):
    """The console script, the package folder and `-m vaf.main` all run vaf.main.main.
    MUTATION: drop the call, or move it below the terminal's set-up - red."""
    import vaf.core.terminal_text as terminal_text
    import vaf.main as main_mod
    order = []

    class _Stop(Exception):
        pass

    def stop():
        order.append("terminal")
        raise _Stop
    monkeypatch.setattr(main_mod, "start_library_helper", lambda: order.append("helper"))
    monkeypatch.setattr(terminal_text, "install_terminal_logging", stop)
    with pytest.raises(_Stop):
        main_mod.main()
    assert order == ["helper", "terminal"]


# ── the launchers ────────────────────────────────────────────────────────────

# PYTHONPATH as the person has it, and what must arrive.
_PYTHONPATHS = [
    (None, None), ("", None), (":", None), (".", None), ("rel/dir", None), ("..:.", None),
    ("/abs::.", "/abs"), ("/b:/a", "/b:/a"), (":/a b:rel:/c:", "/a b:/c"),
]

_FAKE_PYTHON = '''\
#!/bin/bash
[ "$*" = --version ] && { echo "Python 3.13.0"; exit 0; }
printf '%s\\0' "$PWD" "${PYTHONPATH-<unset>}" "$@" > "$RECORD.tmp"
mv "$RECORD.tmp" "$RECORD"
'''


@pytest.fixture
def checkout(tmp_path, env):
    """The launchers in a checkout with a space in its path, whose python records its
    arguments and PYTHONPATH. curl, lsof and sleep are stand-ins, the docker client is a path
    that does not exist: nothing here looks at a running VAF."""
    if os.name == "nt":
        pytest.skip("shell scripts")
    root = tmp_path / "my checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "vaf").mkdir()
    (root / "venv" / "bin").mkdir(parents=True)
    (root / "venv" / "bin" / "activate").write_text("", encoding="utf-8")
    for name in ("run_vaf.sh", "vaf.sh", "start_vaf.sh", "scripts/tray_supervisor.sh",
                 "scripts/clean_pythonpath.sh"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert name != "vaf.sh" or 'DOCKER="/usr/bin/docker"' in text
        (root / name).write_text(text.replace('DOCKER="/usr/bin/docker"', 'DOCKER="/nonexistent"'),
                                 encoding="utf-8")
    tools = tmp_path / "tools"
    tools.mkdir()
    stand_ins = {root / "venv/bin/python": _FAKE_PYTHON, root / "venv/bin/python3": _FAKE_PYTHON,
                 tools / "curl": "#!/bin/bash\nexit 1\n", tools / "lsof": "#!/bin/bash\nexit 1\n",
                 tools / "sleep": "#!/bin/bash\nexit 0\n"}
    for path, text in stand_ins.items():
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    env["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]
    env["RECORD"] = str(tmp_path / "record")
    return root


def _launch(checkout, env, script, args, pythonpath, cwd):
    """The recorded start: (folder, PYTHONPATH, arguments)."""
    record = Path(env["RECORD"])
    record.unlink(missing_ok=True)
    extra = {} if pythonpath is None else {"PYTHONPATH": pythonpath}
    done = subprocess.run(["bash", str(checkout / script), *args], cwd=str(cwd),
                          env={**os.environ, **env, **extra}, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)
    end = time.monotonic() + 20          # vaf.sh and start_vaf.sh start it in the background
    while not record.exists() and time.monotonic() < end:
        time.sleep(0.02)
    assert record.exists(), done.stdout + done.stderr
    folder, seen, *argv = record.read_text(encoding="utf-8").split("\0")[:-1]
    return folder, None if seen == "<unset>" else seen, argv


# "macOS": without the crash supervisor, which filters PYTHONPATH too. A function, because
# start_vaf.sh puts /usr/bin first on PATH.
_LAUNCHERS = {
    "run_vaf.sh with a command": ("run_vaf.sh", ["run", "-p", "two words"], ["run", "-p", "two words"]),
    "run_vaf.sh alone": ("run_vaf.sh", [], ["tray"]),
    "vaf.sh": ("vaf.sh", ["start"], ["tray"]),
    "start_vaf.sh": ("start_vaf.sh", [], ["tray"]),
    "run_vaf.sh alone, macOS": ("run_vaf.sh", [], ["tray"]),
    "start_vaf.sh, macOS": ("start_vaf.sh", [], ["tray"]),
    "tray_supervisor.sh": ("scripts/tray_supervisor.sh", ["PYTHON"], ["tray"]),
}


@posix_only
@pytest.mark.parametrize("launcher", list(_LAUNCHERS))
def test_every_launcher_starts_the_package_folder(checkout, env, tmp_path, launcher):
    """By its absolute path, from the person's folder, with the absolute parts of PYTHONPATH
    alone. MUTATIONS: `-m vaf.main` in one launcher; the old export back; do not source the
    filter in one; keep a relative part; drop an absolute one - red."""
    script, args, expected = _LAUNCHERS[launcher]
    args = [str(checkout / "venv/bin/python") if a == "PYTHON" else a for a in args]
    env["BASH_FUNC_uname%%"] = f"() {{ echo {'Darwin' if 'macOS' in launcher else 'Linux'}; }}"
    for pythonpath, kept in _PYTHONPATHS:
        _, seen, argv = _launch(checkout, env, script, args, pythonpath, tmp_path)
        assert argv[0] == str(checkout / "vaf"), (launcher, argv)
        assert [a for a in argv[1:] if a != "--no-top"] == expected, (launcher, argv)
        assert seen == kept, (launcher, pythonpath)


@posix_only
@pytest.mark.parametrize("pythonpath", ["", ":", ".", "/nonexistent::"])
def test_run_vaf_sh_cleans_pythonpath_before_python_starts(checkout, stand_ins, env, pythonpath):
    """Python reads the variable before any program runs, so the launcher comes first: a real
    start through it. MUTATION: put the old export back - red."""
    stand_ins.add("encodings", "importlib").add_vaf()
    (checkout / "vaf").rmdir()
    (checkout / "vaf").symlink_to(ROOT / "vaf")
    (checkout / "venv/bin/python").write_text(
        f'#!/bin/bash\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
    done = _run(["bash", checkout / "run_vaf.sh", "--version"], stand_ins.folder, env,
                PYTHONPATH=pythonpath)
    _assert_version(done)
    assert stand_ins.ran() == []


def test_run_vaf_bat_keeps_the_position_of_its_python_line():
    """cmd.exe goes on reading a batch file by byte position after each command, and
    `run_vaf.bat update` replaces the file under itself. The python line ends where it ended
    in the version before (byte 623, line 22), so the running copy goes on at the start of a
    line. The interpreter is the venv's, by its path. MUTATIONS: the old line; one more byte before it - red."""
    data = (ROOT / "run_vaf.bat").read_bytes()
    line = b'"%PROJECT_ROOT%venv\\Scripts\\python.exe" "%PROJECT_ROOT%vaf" %VAF_ARGS%\r\n'
    assert data.count(line) == 1
    end = data.index(line) + len(line)
    assert end == 623 and data[:end].count(b"\r\n") == 22
    assert b"PYTHONPATH=" not in data and b"-m vaf" not in data
    assert data.count(b"\n") == data.count(b"\r\n")
    # vaf.bat waits in its last line for run_vaf.bat, at the end of the file.
    assert len((ROOT / "vaf.bat").read_bytes()) == 405
    # PowerShell and cmd.exe read both files in the console's code page.
    assert data.isascii() and (ROOT / "vaf.bat").read_bytes().isascii()


# ── login autostart and automation windows: whatever is in the paths ─────────

# A space, what cmd.exe, XML, a shell and a desktop entry each act on, and a letter beyond ASCII.
_WIN_ROOT = "C:\\My R&D (50% ^x) ü\\VAF"
_POSIX_ROOT = "/home/user/My R&D <50% \\x> $HOME `id` \"q\" 'ü'/VAF"


def _windows_words(line: str) -> list:
    """The words of a command line whose quotes only group (no quote inside a word)."""
    assert '\\"' not in line
    return [w.replace('"', "") for w in re.findall(r'(?:"[^"]*"|[^\s"])+', line)]


@pytest.fixture
def awkward_paths(monkeypatch, tmp_path):
    from vaf.core.platform import Platform

    def on(system):
        python, package = (
            (_WIN_ROOT + "\\venv\\Scripts\\python.exe", _WIN_ROOT + "\\vaf") if system == "windows"
            else (_POSIX_ROOT + "/venv/bin/python", _POSIX_ROOT + "/vaf"))
        real = os.path.isfile
        monkeypatch.setattr(python_start.os.path, "isfile",
                            lambda p: p == os.path.join(package, "__main__.py") or real(p))
        monkeypatch.setattr(python_start, "package_folder", lambda: package)
        monkeypatch.setattr(sys, "executable", python)
        for name in ("windows", "macos", "linux"):
            monkeypatch.setattr(Platform, f"is_{name}", staticmethod(lambda name=name: name == system))
        return python, package
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr("vaf.core.platform.Platform.which", lambda name: None)     # no launchctl
    return on


def _desktop_entry_words(value: str) -> list:
    """The arguments a desktop environment reads from an Exec value, after the Desktop Entry
    Specification: first the escapes every string value has, then double-quoted arguments with
    `"`, backtick, `$` and backslash escaped, `%%` for a percent sign and no field code."""
    plain, i = "", 0
    while i < len(value):
        if value[i] == "\\":
            plain += {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}[value[i + 1]]
            i += 2
        else:
            plain += value[i]
            i += 1
    words = []
    for word in re.findall(r'"((?:[^"\\`$]|\\["\\`$])*)"(?: |$)', plain):
        word = re.sub(r"\\(.)", r"\1", word)
        assert not re.search(r"%[^%]", word.replace("%%", "")), "a field code"
        words.append(word.replace("%%", "%"))
    assert len(re.sub(r'"(?:[^"\\`$]|\\["\\`$])*"', "", plain).split()) == 0, "text outside the quotes"
    return words


@pytest.mark.parametrize("system", ["windows", "macos", "linux"])
def test_the_autostart_entry_carries_any_path(awkward_paths, tmp_path, system):
    """Read back the way each system reads it. MUTATIONS: quote only the first part of the
    Windows line, or leave its % single; write the paths into the plist as text; shell quoting
    in the desktop entry; leave its %, its $ or its backslash as they are - red."""
    from vaf.core.platform import Platform
    python, package = awkward_paths(system)
    assert Platform.set_tray_autostart(True) is True
    if system == "windows":
        text = next((tmp_path / "roaming").rglob("VAF Tray.cmd")).read_text(encoding="utf-8")
        line = text.splitlines()[1]
        assert line.startswith('start "" ')
        words = [w.replace("%%", "%") for w in _windows_words(line)[2:]]
        assert "%" not in line.replace("%%", "")
    elif system == "macos":
        import plistlib
        entry = tmp_path / "Library" / "LaunchAgents" / "com.vaf.tray.plist"
        words = plistlib.loads(entry.read_bytes())["ProgramArguments"]
    else:
        entry = tmp_path / "config" / "autostart" / "vaf-tray.desktop"
        line = next(x for x in entry.read_text(encoding="utf-8").splitlines() if x.startswith("Exec="))
        words = _desktop_entry_words(line[len("Exec="):])
    # The interpreter as this system's `Path` spells it: on Windows a macOS path gets backslashes.
    assert words == [str(Path(python)), package, "tray"]


@pytest.mark.parametrize("task_id", ["ab12cd34", 123])
@pytest.mark.parametrize("system", ["windows", "linux"])
def test_an_automation_window_carries_any_path(awkward_paths, monkeypatch, tmp_path, system, task_id):
    """Also a numeric task id, which an older record can hold. MUTATION: join the command into
    one string - red."""
    from vaf.core import automation
    from vaf.core.lock_manager import LockManager
    from vaf.core.platform import Platform
    manager = automation.AutomationManager(storage_dir=str(tmp_path / "automations"))
    task = automation.AutomationTask(id="ab12cd34", name="daily report", prompt="hi")
    task.id = task_id
    monkeypatch.setattr(LockManager, "acquire", lambda lock_id: True)
    monkeypatch.setattr(LockManager, "release", lambda lock_id: None)
    monkeypatch.setattr(manager, "_save_last_run_time", lambda: None)
    opened = []
    monkeypatch.setattr(Platform, "open_new_terminal",
                        staticmethod(lambda argv, **kw: opened.append(argv) or True))
    python, package = awkward_paths(system)
    manager.run_task(task, new_terminal=True)
    assert opened[0] == [python, package, "automation", "run", str(task_id)]


# ── the PYTHONPATH rule, fuzzed ──────────────────────────────────────────────

def pythonpath_values(seed: int, count: int, os=os) -> list:
    """`count` values built from absolute, relative, empty, repeated and `..` parts, for the
    system of ``os``."""
    rng = random.Random(seed)
    top = "C:\\" if os.name == "nt" else "/"
    absolute = [top + p for p in ("a", "b c", "a/../b", "x/", "ü", "$HOME", "*", "-m", "a\nb")] + [top]
    relative = ["", "", ".", "..", "./a", "a", "~/a", "a/b", "../a", " ", " a", "-", "*"]
    values = []
    for _ in range(count):
        parts = [rng.choice(rng.choice((absolute, relative))) for _ in range(rng.randrange(1, 9))]
        parts += rng.sample(parts, rng.randrange(0, len(parts) + 1))
        values.append(os.pathsep.join(parts))
    return values


def expected_parts(value: str, os=os) -> list:
    """The oracle: the parts that start at the root, in order."""
    start = "C:\\" if os.name == "nt" else "/"
    return [p for p in value.split(os.pathsep) if p[:len(start)] == start]


def check_python_filter(value: str, os=os) -> None:
    """One value through drop_relative_pythonpath, with a sys.path as Python builds it. The
    caller restores os.environ and sys.path, and gives `python_start` the same ``os``."""
    here, stdlib = os.getcwd(), os.path.dirname(os.__file__)
    parts = value.split(os.pathsep) if value else []
    own = [os.path.join(here, "of its own"), stdlib]
    os.environ["PYTHONPATH"] = value
    sys.path[:] = [os.path.abspath(p) for p in parts] + own
    python_start.drop_relative_pythonpath()
    kept = expected_parts(value, os)
    assert os.environ.get("PYTHONPATH") == (os.pathsep.join(kept) if kept else None), repr(value)
    assert sys.path[-2:] == own
    stays = {os.path.abspath(p) for p in kept}
    assert set(sys.path[:-2]) == stays, (value, sys.path)


def test_the_filter_keeps_the_absolute_parts_in_order(monkeypatch, tmp_path):
    """MUTATIONS: keep a relative part; drop an absolute one; leave the folder on sys.path;
    drop a folder an absolute part names too - red."""
    monkeypatch.setenv("PYTHONPATH", "")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.chdir(tmp_path)
    for value in ["", os.pathsep, ".", os.pathsep.join([str(tmp_path), "."]),
                  *pythonpath_values(796, 200)]:
        if value.startswith(str(tmp_path)):
            os.environ["PYTHONPATH"] = value
            sys.path[:] = [str(tmp_path)]
            python_start.drop_relative_pythonpath()
            assert sys.path == [str(tmp_path)] and os.environ["PYTHONPATH"] == str(tmp_path)
            continue
        check_python_filter(value)


def test_the_filter_under_windows_path_rules(monkeypatch):
    """The same on every system. Windows makes ` ` alone another folder than ` ` at the end of a
    full path. MUTATION: compare the entries only after making them absolute again - red."""
    pretended = PretendOs("nt", {})
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(python_start, "os", pretended)
    for value in [" ", " ;C:\\a", "C:\\here\\ ; ", *pythonpath_values(796, 200, pretended)]:
        check_python_filter(value, pretended)


def test_pythons_own_folders_stay_on_the_path(monkeypatch):
    """A person can stand in the standard library or a site-packages folder with
    PYTHONPATH=. set; Python lists the folder once, and VAF needs it. MUTATION: drop it with
    the rest - red."""
    stdlib = os.path.dirname(os.__file__)
    monkeypatch.chdir(stdlib)
    monkeypatch.setenv("PYTHONPATH", ".")
    monkeypatch.setattr(sys, "path", [os.getcwd(), "/elsewhere"])
    python_start.drop_relative_pythonpath()
    assert sys.path == [os.getcwd(), "/elsewhere"] and "PYTHONPATH" not in os.environ


def test_the_compiled_library_stays_on_the_path(monkeypatch):
    """Named by a relative entry too: Python lists it for its own sake, and `subprocess` cannot
    be imported without it. MUTATION: keep the library's own folder only - red."""
    import sysconfig
    compiled = sysconfig.get_config_var("DESTSHARED") or os.path.join(sys.base_exec_prefix, "DLLs")
    if not os.path.isdir(compiled):
        pytest.skip("this Python has its compiled modules elsewhere")
    monkeypatch.chdir(os.path.dirname(compiled))
    monkeypatch.setenv("PYTHONPATH", os.path.basename(compiled))
    monkeypatch.setattr(sys, "path", [os.path.abspath(os.path.basename(compiled)), "/elsewhere"])
    python_start.drop_relative_pythonpath()
    assert sys.path == [os.path.abspath(os.path.basename(compiled)), "/elsewhere"]


def shell_filter(values: list) -> list:
    """Every value through scripts/clean_pythonpath.sh, in one bash."""
    script = ('source "$1"\nwhile IFS= read -r -d "" value; do\n  export PYTHONPATH="$value"\n'
              '  vaf_clean_pythonpath\n  printf "%s\\0" "${PYTHONPATH-<unset>}"\ndone\n')
    done = subprocess.run(["bash", "-c", script, "bash", str(ROOT / "scripts/clean_pythonpath.sh")],
                          input="\0".join(values + [""]).encode(), capture_output=True, timeout=600)
    assert done.returncode == 0, done.stderr
    return done.stdout.decode().split("\0")[:-1]


@posix_only
def test_the_shell_filter_agrees():
    values = pythonpath_values(797, 50) + ["", ":", "/a\nb:/c"]
    for value, seen in zip(values, shell_filter(values), strict=True):
        assert seen == (":".join(expected_parts(value)) or "<unset>"), repr(value)
