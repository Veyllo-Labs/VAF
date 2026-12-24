# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A sub-agent, a workflow and an automation start with a list of arguments, and their text
travels through the task store.

`Platform.open_new_terminal` hands the arguments to the program as they are, in every lane; on
macOS, where Terminal takes only a line to type, the line names a launch file. `spawn_subagent`
puts ids, paths and options on that list and the text into `task_payloads`. The
places that use a shell are listed in tests/test_shell_starts.py.
"""
import ast
import ctypes
import json
import os
import random
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from spawn_sites import AWKWARD, ROOT, SITES, prepare, run_site
from test_restart_reexec_argv import crt_parse
from timing import wait_until
from vaf.core.platform import Platform
from vaf.core.python_start import vaf_command
from vaf.core.subagent_spawn import SpawnRefused, spawn_subagent

posix_only = pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell")
HELPER = ROOT / "tests" / "spawn_sites.py"

#: Arguments a shell, cmd.exe, AppleScript or the C runtime each read in a way of their own.
V = ["R & D", 'say "hi" & more', "%USERNAME%", "two\nlines", "back\\", 'a\\" b', "it's", "$HOME `id`",
     "", " ", "-e", "--task", "\x15\x01\x7f\x1b[201~", "ü 日本", "^|<>();*?!~#"]


class _Process:
    pid, stdout, returncode = 4242, None, 0

    def wait(self, timeout=None):
        return 0


@pytest.fixture
def lane(monkeypatch, tmp_path):
    """`lane(system, mode)`: the real opener as on `system`; every start is recorded, none happens."""
    started, real = [], subprocess.Popen

    def _popen(command, **kwargs):
        started.append((command, kwargs))
        return _Process()
    monkeypatch.setattr(subprocess, "Popen", _popen)
    monkeypatch.setattr(Platform, "register_webui_subagent_process", staticmethod(lambda **k: None))
    monkeypatch.setattr(Platform, "unregister_webui_subagent_process", staticmethod(lambda pid: None))
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    folder = tmp_path / 'it\'s "R&D" ü' if os.name != "nt" else tmp_path / "it's R&D ü"
    folder.mkdir()
    monkeypatch.chdir(folder)

    def _open(system, argv, mode="terminal", emulator="xterm", title="VAF Coding Agent [t1]", **env):
        monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: system == "windows"))
        monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: system == "macos"))
        monkeypatch.setattr(Platform, "has_command", staticmethod(lambda name: name == emulator))
        started.clear()
        assert Platform._real_open_new_terminal(
            argv, title=title, extra_env={"VAF_SPAWN_MODE": mode, "VAF_TASK_ID": "t1", **env}) is True
        assert len(started) == 1
        assert "shell" not in started[0][1]
        return started[0]
    return SimpleNamespace(open=_open, folder=str(folder), logs=tmp_path / "logs", started=started, real=real)


# ── the opener, lane by lane ─────────────────────────────────────────────────

@pytest.mark.parametrize("on_windows", [False, True])
def test_a_piped_child_gets_the_list(lane, monkeypatch, on_windows):
    """No console window on Windows, a process group of its own elsewhere. MUTATIONS: add
    `shell=True`; join the arguments; start without own_process_group() - red."""
    import vaf.core.processes as processes
    if on_windows:
        monkeypatch.setattr(processes, "os", SimpleNamespace(name="nt"))
        monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
        monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    argv = [sys.executable, *V]
    command, kwargs = lane.open("windows" if on_windows else "linux", argv, mode="piped")
    assert command == argv
    assert kwargs["env"]["VAF_TASK_ID"] == "t1" and kwargs["env"]["VAF_PARENT_CWD"] == lane.folder
    if on_windows:
        assert kwargs["creationflags"] & 0x08000000 and "start_new_session" not in kwargs
    elif os.name != "nt":
        assert kwargs["start_new_session"] is True


def test_a_windows_console_is_the_childs_own(lane):
    """MUTATIONS: drop CREATE_NEW_CONSOLE; drop cwd; drop the title from the environment; start
    it through `cmd` - red."""
    argv = [sys.executable, *V]
    command, kwargs = lane.open("windows", argv, VAF_SESSION_ID="s 1")
    assert command == argv
    assert kwargs["creationflags"] == 0x10 and kwargs["cwd"] == lane.folder
    env = kwargs["env"]
    assert env["VAF_TERMINAL_TITLE"] == "VAF Coding Agent [t1]" and env["VAF_SESSION_ID"] == "s 1"
    assert env["VAF_PARENT_CWD"] == lane.folder and env["VAF_LOG_DIR"] == os.environ["VAF_LOG_DIR"]
    assert "VAF_TERMINAL_TITLE" not in os.environ


@pytest.mark.parametrize("emulator, before", [
    ("gnome-terminal", ["--title=VAF Coding Agent [t1]", "--"]),
    ("xterm", ["-T", "VAF Coding Agent [t1]", "-e"]),
    ("konsole", ["-e"]),
    ("x-terminal-emulator", ["-e"]),
])
def test_a_linux_window_runs_the_program_itself(lane, emulator, before):
    """MUTATIONS: start `bash -c` in the window; drop one NAME=value - red."""
    argv = [sys.executable, *V]
    command, _kwargs = lane.open("linux", argv, emulator=emulator, VAF_SESSION_ID='s "1" & $x')
    assert command[:len(before) + 2] == [emulator, *before, "env"]
    assert command[-len(argv):] == argv
    values = dict(part.split("=", 1) for part in command[len(before) + 2:-len(argv)])
    assert values["VAF_SESSION_ID"] == 's "1" & $x' and values["VAF_TASK_ID"] == "t1"
    assert values["VAF_PARENT_CWD"] == lane.folder and values["VAF_SPAWN_MODE"] == "terminal"
    assert "PYTHONPATH" in values


@posix_only
@pytest.mark.parametrize("folder", ["v1", "v=1"])
def test_a_linux_window_starts_a_program_in_any_folder(lane, tmp_path, folder):
    """What the window runs, run by the real `env`: it reads every word with a "=" as a value
    until the first without one. MUTATION: hand the program to `env` directly - red (`v=1`)."""
    program = tmp_path / folder / "program"
    program.parent.mkdir()
    program.symlink_to("/bin/sh")
    argv = [str(program), "-c", 'printf "%s\\0" "$VAF_SESSION_ID" "$@"', "x", "A=1", *V]
    command, _ = lane.open("linux", argv, VAF_SESSION_ID="s = 1")
    run = lane.real(command[command.index("env"):], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = run.communicate(timeout=60)
    assert out.split(b"\0")[:-1] == [os.fsencode(w) for w in ("s = 1", "A=1", *V)], err
    assert ("nice" in command) is ("=" in folder)


def test_the_first_terminal_program_found_is_used(lane, monkeypatch):
    """MUTATION: reorder the terminal programs - red."""
    command, _ = lane.open("linux", ["x"], emulator="x-terminal-emulator")
    assert command[0] == "x-terminal-emulator"
    monkeypatch.setattr(Platform, "has_command", staticmethod(lambda name: True))
    lane.started.clear()
    Platform._real_open_new_terminal(["x"], extra_env={"VAF_SPAWN_MODE": "terminal"})
    assert lane.started[0][0][0] == "gnome-terminal"
    monkeypatch.setattr(Platform, "has_command", staticmethod(lambda name: False))
    assert Platform._real_open_new_terminal(["x"], extra_env={"VAF_SPAWN_MODE": "terminal"}) is False


#: What macOS starts for every window, up to the line Terminal types.
_FIXED = ["osascript", "-e", "on run argv", "-e", 'tell application "Terminal"', "-e", "activate",
          "-e", "do script (item 1 of argv)", "-e", "end tell", "-e", "end run"]


@pytest.mark.parametrize("value", V)
def test_terminal_on_macos_gets_a_fixed_script_and_one_short_line(lane, value):
    """MUTATION: put the line, an argument or a value into the script - red."""
    command, _ = lane.open("macos", [sys.executable, value], VAF_SESSION_ID=value)
    assert command[:-1] == _FIXED
    shell, path = shlex.split(command[-1])
    assert shell == "/bin/sh" and command[-1] == f"/bin/sh {shlex.quote(path)}"
    assert Path(path).is_file()
    if os.name != "nt":
        assert Path(path).stat().st_mode & 0o777 == 0o600


def test_a_launch_file_that_is_not_used_is_removed(lane, monkeypatch, tmp_path):
    """osascript missing, a value no program can take, a name that is no variable, a folder
    that cannot be typed. MUTATIONS: drop the unlink after a failed start; drop the check of the
    path; drop the check of the name - red."""
    monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: False))
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: True))

    def _files():
        return list(tmp_path.glob("**/vaf-*.sh"))

    def _open(argv, **env):
        return Platform._real_open_new_terminal(argv, extra_env={"VAF_SPAWN_MODE": "terminal", **env})
    assert _open(["x\0"]) is False and _open(["x"], **{"A;B": "1"}) is False
    assert _files() == [] and lane.started == []

    def _missing(*args, **kwargs):
        raise FileNotFoundError("osascript")
    monkeypatch.setattr(subprocess, "Popen", _missing)
    assert _open(["x"]) is False and _files() == []
    if os.name != "nt":         # Windows allows no such folder name
        monkeypatch.setattr(subprocess, "Popen", lambda command, **k: lane.started.append(command))
        for name in ("a\x15b", "a\nb"):
            (tmp_path / name).mkdir()
            monkeypatch.setattr("tempfile.tempdir", str(tmp_path / name))
            assert _open(["x"]) is False and _files() == [] and lane.started == []


@pytest.mark.parametrize("command", ["vaf run", b"vaf", [], None])
def test_a_line_is_refused(lane, command):
    """MUTATION: drop the check - red."""
    with pytest.raises(TypeError):
        Platform._real_open_new_terminal(command)
    assert lane.started == [] and not lane.logs.exists()


def test_the_log_names_the_start_and_no_text(lane, monkeypatch, tmp_path):
    """MUTATION: put the task on the command line - red."""
    from vaf.core import subagent_ipc
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    ipc = subagent_ipc.SubAgentIPC()
    monkeypatch.setattr(subagent_ipc, "get_ipc", lambda: ipc)
    monkeypatch.setattr(Platform, "open_new_terminal", Platform._real_open_new_terminal)
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: False))
    monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: False))
    monkeypatch.setattr(Platform, "has_command", staticmethod(lambda name: name == "xterm"))
    out = spawn_subagent("coding_agent", "a Kumquat page", extra_env={"VAF_SPAWN_MODE": "terminal"})
    log = "".join(p.read_text(encoding="utf-8") for p in lane.logs.glob("platform_subprocess_*.log"))
    assert out.task_id in log and "coding_agent" in log and "Kumquat" not in log


_SHOW_ARGV = ("import json, os, sys; open(sys.argv[1], 'w', encoding='utf-8').write(json.dumps("
              "[sys.argv[2:], os.getcwd(), os.environ.get('VAF_SESSION_ID'), TITLE]))")


def _await_file(path: Path, seconds: float = 60.0):
    assert wait_until(lambda: path.is_file() and path.read_bytes().endswith(b"]"), timeout=seconds)
    return json.loads(path.read_text(encoding="utf-8"))


def test_a_real_piped_child_reads_the_same_arguments(monkeypatch, tmp_path):
    """On whatever system the suite runs. MUTATION: join them with spaces and use `shell=True` -
    red."""
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))
    real, started = subprocess.Popen, []

    def _popen(*args, **kwargs):
        started.append(real(*args, **kwargs))
        return started[-1]
    monkeypatch.setattr(subprocess, "Popen", _popen)
    out = tmp_path / "argv.json"
    program = _SHOW_ARGV.replace("TITLE", "None")
    assert Platform._real_open_new_terminal(
        [sys.executable, "-c", program, str(out), *V],
        extra_env={"VAF_SPAWN_MODE": "piped", "VAF_SESSION_ID": "s 1"})
    assert started[0].wait(60) == 0
    assert _await_file(out)[:3] == [V, os.getcwd(), "s 1"]


@pytest.mark.skipif(os.name != "nt", reason="a real Windows console")
def test_a_real_windows_console_reads_the_same_arguments(monkeypatch, tmp_path):
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))
    folder = tmp_path / "it's R&D ü"
    folder.mkdir()
    monkeypatch.chdir(folder)
    out = tmp_path / "argv.json"
    program = ("import ctypes, sys; sys.path.insert(0, " + repr(str(ROOT)) + ")\n"
               "from vaf.cli.autoclose import title_window; title_window()\n"
               "title = ctypes.create_unicode_buffer(500)\n"
               "ctypes.windll.kernel32.GetConsoleTitleW(title, 500)\n"
               + _SHOW_ARGV.replace("TITLE", "title.value"))
    assert Platform._real_open_new_terminal(
        [sys.executable, "-c", program, str(out), *V], title="VAF Coding Agent [t1]",
        extra_env={"VAF_SPAWN_MODE": "terminal", "VAF_SESSION_ID": "s 1"})
    argv, cwd, session, title = _await_file(out)
    assert argv == V and Path(cwd) == folder and session == "s 1"
    assert title == "VAF Coding Agent [t1]"


@pytest.mark.skipif(sys.platform != "darwin", reason="needs osascript")
def test_osascript_hands_the_line_over(tmp_path):
    """Terminal itself needs a permission nobody can give here."""
    line = "/bin/sh " + shlex.quote(str(tmp_path / 'it\'s "R&D" \\ ü.sh'))
    done = subprocess.run(["osascript", "-e", "on run argv", "-e", "return item 1 of argv", "-e",
                           "end run", line], capture_output=True, timeout=60)
    assert done.stdout.decode("utf-8") == line + "\n"


# ── the title ────────────────────────────────────────────────────────────────

def test_an_automations_name_is_one_clean_line_in_the_title(lane, monkeypatch, tmp_path):
    """MUTATION: pass the title on as it is - red."""
    from vaf.core import automation
    from vaf.core.lock_manager import LockManager
    manager = automation.AutomationManager(storage_dir=str(tmp_path / "automations"))
    task = automation.AutomationTask(
        id="ab12cd34", name='daily "R & D"\r\nreport \x1b]0;x\x07\x1b[31m%PATH%', prompt="hi")
    monkeypatch.setattr(LockManager, "acquire", lambda lock_id: True)
    monkeypatch.setattr(LockManager, "release", lambda lock_id: None)
    monkeypatch.setattr(manager, "_save_last_run_time", lambda: None)
    title = 'VAF Automation: daily "R & D" report %PATH%'
    monkeypatch.setenv("VAF_SPAWN_MODE", "")
    monkeypatch.setenv("VAF_WEBUI_ACTIVE", "")
    monkeypatch.setattr(Platform, "open_new_terminal", Platform._real_open_new_terminal)
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: False))
    monkeypatch.setattr(Platform, "has_command", staticmethod(lambda name: name == "xterm"))
    for windows in (True, False):
        monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: windows))
        lane.started.clear()
        assert "new terminal window" in manager.run_task(task, new_terminal=True)
        command, kwargs = lane.started[0]
        if windows:
            assert kwargs["env"]["VAF_TERMINAL_TITLE"] == title
        else:
            assert command[:4] == ["xterm", "-T", title, "-e"]
        assert command[-len(vaf_command()) - 3:] == vaf_command("automation", "run", "ab12cd34")


def test_the_child_sets_its_title_once(monkeypatch):
    """MUTATIONS: leave the variable in the environment; call SetConsoleTitleW off Windows; let
    a failure out - red."""
    from vaf.cli import autoclose
    titles = []
    kernel = SimpleNamespace(SetConsoleTitleW=titles.append)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    monkeypatch.setattr(autoclose, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("VAF_TERMINAL_TITLE", "VAF Workflow: x")
    autoclose.title_window()
    assert titles == [] and "VAF_TERMINAL_TITLE" not in os.environ
    monkeypatch.setattr(autoclose, "sys", SimpleNamespace(platform="win32"))
    autoclose.title_window()
    assert titles == [], "no title, nothing to set"
    monkeypatch.setenv("VAF_TERMINAL_TITLE", "VAF Workflow: x")
    autoclose.title_window()
    assert titles == ["VAF Workflow: x"] and "VAF_TERMINAL_TITLE" not in os.environ
    monkeypatch.setattr(ctypes, "windll", None, raising=False)
    monkeypatch.setenv("VAF_TERMINAL_TITLE", "x")
    autoclose.title_window()


def test_every_vaf_process_titles_its_window():
    """Sub-agent, workflow and automation windows all start through vaf.main. MUTATION: drop
    the call - red."""
    tree = ast.parse((ROOT / "vaf" / "main.py").read_text(encoding="utf-8"))
    calls = [n for n in tree.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
             and getattr(n.value.func, "id", "") == "title_window"]
    assert len(calls) == 1


# ── the places that start a sub-agent or a workflow ─────────────────────────

@pytest.fixture
def queue(monkeypatch, tmp_path):
    """A real task store, and an opener that records what it is given."""
    from vaf.core import subagent_ipc
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    ipc = subagent_ipc.SubAgentIPC()
    monkeypatch.setattr(subagent_ipc, "get_ipc", lambda: ipc)
    opened = []
    monkeypatch.setattr(Platform, "open_new_terminal", staticmethod(
        lambda argv, title=None, extra_env=None: opened.append((argv, title, extra_env)) or True))
    for name in ("VAF_IN_SUBAGENT_TERMINAL", "VAF_IN_WORKFLOW_TERMINAL", "VAF_SPAWN_BROWSER_SUBAGENT"):
        monkeypatch.setenv(name, "")
    prepare(monkeypatch.setattr)
    return SimpleNamespace(ipc=ipc, opened=opened)


@pytest.mark.parametrize("site", SITES)
def test_no_place_puts_its_text_on_the_command_line(queue, monkeypatch, tmp_path, site):
    """The task, the topic, the title or the values, through the product code of each place.
    MUTATION: put `--task`, `--topic` or `--variables` back at one of them - red."""
    text = "Kumquat " + AWKWARD
    answer = run_site(site, text, monkeypatch.setattr, tmp_path)
    assert len(queue.opened) == 1, answer
    argv, _title, env = queue.opened[0]
    assert "Kumquat" not in repr(argv) and "Kumquat" not in repr(env)
    task_id = env["VAF_TASK_ID"]
    assert argv[-2:] == ["--task-id", task_id] and task_id in str(answer)
    stored = queue.ipc.get_task_payload(task_id)
    if site == "saved workflow":
        assert json.loads(stored) == {"topic": text} and "--variables-from-task" in argv
    elif site == "temporary workflow":
        assert json.loads(stored)["variables"] == {"topic": text}
    elif site.startswith("learn"):
        assert json.loads(stored)["document_title"].startswith("Kumquat")
    else:
        assert stored.endswith(text.strip()) or stored.endswith(text)


def test_these_are_all_the_places():
    """MUTATION: start a sub-agent somewhere else - red."""
    found = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "spawn_subagent(" in source:
            found += [path.relative_to(ROOT).as_posix() for n in ast.walk(ast.parse(source))
                      if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "spawn_subagent"]
    assert sorted(found) == sorted(source for source, _call in SITES.values())


def test_the_old_ways_are_gone():
    """The switch that kept a text off the line, and the writers of shell lines."""
    gone = ["include_" + "task_arg", "_escape" + "_cmd", "_with_env" + "_prefix"]
    for folder in ("vaf", "tests", "docs", "scripts"):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix in (".py", ".md", ".sh") and "node_modules" not in path.parts:
                text = path.read_text(encoding="utf-8", errors="replace")
                assert [name for name in gone if name in text] == [], path


def _nothing_was_started(queue) -> bool:
    lists = (queue.ipc.pending_file, queue.ipc.active_file)
    return queue.opened == [] and all(queue.ipc._read_json(f) == [] for f in lists)


@pytest.mark.parametrize("failure", ["false", "raises"])
def test_a_text_that_cannot_be_stored_starts_nothing(queue, monkeypatch, failure):
    """The caller then runs the work itself. MUTATION: ignore the answer - red."""
    from vaf.core.narration import Narration
    said = []
    monkeypatch.setattr(Narration, "warning", staticmethod(said.append))

    def _store(task_id, payload):
        if failure == "raises":
            raise OSError("no space left on device")
        return False
    monkeypatch.setattr(queue.ipc, "store_task_payload", _store)
    assert spawn_subagent("coding_agent", "build it") is None
    assert _nothing_was_started(queue)
    assert said == ["The sub-agent was not started: its task's text could not be saved"]


@pytest.mark.parametrize("failure", ["text", "window", "twin"])
def test_a_queue_that_cannot_be_written_does_not_hide_the_failed_start(queue, monkeypatch, failure):
    """A full disk fails the text and the cancel after it. The caller still hears that nothing
    was started. MUTATION: let the cancel's exception out - red."""
    def _full(*args, **kwargs):
        raise OSError("no space left on device")
    monkeypatch.setattr(queue.ipc, "cancel_task", _full)
    if failure == "text":
        monkeypatch.setattr(queue.ipc, "store_task_payload", lambda *a: False)
    elif failure == "window":
        monkeypatch.setattr(Platform, "open_new_terminal", staticmethod(lambda *a, **k: False))
    else:
        monkeypatch.setattr(queue.ipc, "claim_task_slot", lambda *a: False)
        with pytest.raises(SpawnRefused):
            spawn_subagent("coding_agent", "build it", session_id="green123456", exclusive=True)
        return
    assert spawn_subagent("coding_agent", "build it") is None
    assert queue.opened == []


@pytest.mark.parametrize("text", ["\ud800 a page", "x" * 600 + "\ud800"])
def test_a_text_that_cannot_be_written_is_worked_on_here(queue, monkeypatch, text):
    """A lone surrogate, at the start (the queue's record holds it) and behind it (only the
    stored text does). MUTATION: let the record's exception out - red."""
    from vaf.tools.document_agent import DocumentAgentTool
    worked_on = []
    monkeypatch.setattr(DocumentAgentTool, "_generate_document",
                        lambda self, task: worked_on.append(task) or "done")
    assert DocumentAgentTool().run(task=text) == "done"
    assert worked_on == [text] and _nothing_was_started(queue)


def test_a_text_is_stored_once(queue, monkeypatch):
    """MUTATION: store the description in create_task as well - red."""
    from vaf.core import data_files
    real, written = data_files.write_text_atomic, []
    monkeypatch.setattr(data_files, "write_text_atomic",
                        lambda path, text, **k: written.append(text) or real(path, text, **k))
    assert spawn_subagent("coding_agent", "build it")
    assert spawn_subagent("learn_agent", "learn it", payload="{}")
    assert written == ["build it", "{}"]


def test_the_store_says_whether_it_worked(queue, monkeypatch):
    """MUTATIONS: answer nothing on success; swallow the failure; answer "" for a file that
    cannot be read - red."""
    from vaf.core import data_files
    ipc = queue.ipc
    for text in (AWKWARD, "", "x" * 200_000):
        assert ipc.store_task_payload("t1", text) is True and ipc.get_task_payload("t1") == text
    assert ipc.get_task_payload("t2") is None
    (ipc.task_payloads_dir / "t1.txt").write_bytes(data_files.encrypt_bytes(b"\xff\xfe"))
    assert ipc.get_task_payload("t1") is None

    def _full(*args, **kwargs):
        raise OSError("no space left on device")
    monkeypatch.setattr(data_files, "write_text_atomic", _full)
    assert ipc.store_task_payload("t3", "x") is False


# ── the child ────────────────────────────────────────────────────────────────

def _probe(tmp_path, *arguments, timeout=240):
    """Run tests/spawn_sites.py with a scratch home; its report."""
    home = tmp_path / "home"
    probe = tmp_path / "probe"
    probe.mkdir(parents=True)
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("VAF_")}
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_DATA_HOME=str(home / "data"),
               XDG_CONFIG_HOME=str(home / "config"), XDG_CACHE_HOME=str(home / "cache"),
               XDG_STATE_HOME=str(home / "state"), LOCALAPPDATA=str(home / "data"),
               APPDATA=str(home / "config"), VAF_LOG_DIR=str(tmp_path / "logs"),
               VAF_NO_LOCAL_INFERENCE="1", VAF_SKIP_DEP_CHECK="1", VAF_SPAWN_MODE="piped",
               PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", PROBE_DIR=str(probe))
    if arguments[0] == "drive":
        del env["VAF_SPAWN_MODE"]
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(ROOT), env.get("PYTHONPATH", "")) if p)
    spec = probe / "spec.json"
    spec.write_text(json.dumps(arguments[1]), encoding="utf-8")
    done = subprocess.run([sys.executable, str(HELPER), arguments[0], str(spec)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", env=env, timeout=timeout,
                          cwd=str(tmp_path))
    report = probe / "report.json"
    assert report.exists(), (done.returncode, done.stdout[-2000:], done.stderr[-4000:])
    return json.loads(report.read_text(encoding="utf-8"))


_AGENTS = ("coding_agent", "librarian_agent", "research_agent", "document_agent", "browser_agent",
           "learn_agent")
_LONG = AWKWARD + "x" * 200_000
_NO_TEXT = "The task's text could not be read. Start the task again."
_NO_VALUES = "The workflow's values could not be read. Start the workflow again."


@pytest.fixture(scope="module")
def children(tmp_path_factory):
    """`vaf subagent run` and `vaf workflow run` through VAF's command line, in one process of
    their own whose agents only write down what they were handed. Asked for one case by name:
    a case that crashed fails the test that asks for it, not the others."""
    def run(kind):
        return ["subagent", "run", kind]
    workflow = ["workflow", "run", "deep_research"]
    cases = {
        **{agent: {"args": run(agent), "text": _LONG} for agent in _AGENTS},
        "short": {"args": run("document_agent"), "text": "x"},
        "empty": {"args": [*run("coding_agent"), "--resume", "--project-path", "/x"], "text": ""},
        "gone": {"args": run("coding_agent")},
        "task by hand": {"args": [*run("coding_agent"), "--task", 'by "hand"\n&'], "text": "stored"},
        "topic by hand": {"args": [*run("research_agent"), "--topic", 'by "hand"\n&'], "text": "stored"},
        "help": {"args": [*run("coding_agent"), "--help"]},
        "values": {"args": [*workflow, "--variables-from-task"], "text": json.dumps({"topic": _LONG})},
        "values gone": {"args": [*workflow, "--variables-from-task"]},
        "values by hand": {"args": [*workflow, "--variables", '{"topic": "by \\"hand\\" &"}'],
                           "text": '{"topic": "stored"}'},
    }
    report = _probe(tmp_path_factory.mktemp("children"), "batch", list(cases.values()))
    names = list(cases)

    def child(name):
        assert names.index(name) < len(report), f"the process ended in {names[len(report)]!r}"
        row = report[names.index(name)]
        assert row["crash"] is None, f"{name}: {row['crash']}"
        return row
    return child


@pytest.mark.parametrize("agent", _AGENTS)
def test_a_child_works_on_the_stored_text(children, agent):
    """200,000 characters and everything a command line would have changed. MUTATION: drop the
    read of the stored text in `vaf subagent run` - red."""
    row = children(agent)
    assert row["heard"] == [_LONG] and (row["exit"], row["status"]) == (0, "completed")


def test_an_empty_text_is_one_and_a_missing_one_is_a_failure(children):
    """MUTATIONS: treat None like "" - red (`gone` runs with nothing to do); treat "" like
    None - red (`empty` fails)."""
    assert children("short")["heard"] == ["x"]
    empty = children("empty")
    assert empty["heard"] == [""] and empty["status"] == "completed"
    gone = children("gone")
    assert gone["heard"] == [] and gone["exit"] == 1
    assert (gone["status"], gone["error"]) == ("failed", _NO_TEXT)


def test_a_text_given_by_hand_wins(children):
    """`--task` and `--topic` stay for use by hand, and a VAF that was updated on disk but not
    restarted still starts its children with them. MUTATION: read the stored text always - red."""
    assert children("task by hand")["heard"] == ['by "hand"\n&']
    assert children("topic by hand")["heard"] == ['by "hand"\n&']


def test_the_probe_keeps_an_exit_code_that_comes_back_as_a_value(children):
    """Typer returns the code of `typer.Exit` when it does not end the process itself; without
    it a failed command would read as one with no code. MUTATION: drop the value in
    tests/spawn_sites.py - red."""
    assert children("help")["exit"] == 0 and children("help")["heard"] == []


def test_a_workflow_works_on_the_stored_values(children):
    """MUTATIONS: ignore --variables-from-task; run with no values when they cannot be read;
    read them although --variables was given - red."""
    values = children("values")
    assert values["heard"][0]["variables"] == {"topic": _LONG} and values["status"] == "completed"
    gone = children("values gone")
    assert gone["heard"] == [] and gone["exit"] == 1
    assert (gone["status"], gone["error"]) == ("failed", _NO_VALUES)
    assert children("values by hand")["heard"][0]["variables"] == {"topic": 'by "hand" &'}


@posix_only
def test_a_text_travels_whole_from_the_tool_to_its_child(tmp_path):
    """Parent and child as real processes: piped, and as a window's program starts them on Linux,
    macOS and Windows (tests/spawn_sites.py; no window opens). The child finds the
    text by its task id, works where the parent works and answers the parent's task."""
    runs = [["coder", "piped"], ["saved workflow", "linux"], ["research", "macos"], ["document", "windows"]]
    rows = _probe(tmp_path, "drive", {"text": AWKWARD + "x" * 100_000, "runs": runs})
    assert [[r["place"], r["lane"]] for r in rows] == runs
    for row in rows:
        assert row["started"] == 1 and row["exit"] == 0 and row["status"] == "completed", row["answer"]
        assert row["known"] and row["child"]["session"] == "green123456"
        assert row["child"]["cwd"].endswith("a folder it's \"R&D\" ü")
        heard = row["child"]["heard"]
        if row["place"] == "saved workflow":
            assert heard["variables"] == json.loads(row["stored"])
            heard = heard["variables"]["topic"]
        else:
            assert heard == row["stored"]
        assert "line two" in heard and heard.endswith("x" * 100_000)


def test_a_plain_call_gets_the_defaults_of_the_command_line():
    """An argument a Python caller leaves out has the option's default, not typer's option
    object, which is truthy: a workflow then ignored its values, a sub-agent its stored text.
    MUTATION: `= typer.Option(...)` at one parameter - red."""
    import inspect

    import typer

    from vaf.cli.cmd.subagent import run_subagent
    from vaf.cli.cmd.workflow import run_workflow
    for command in (run_subagent, run_workflow):
        for name, parameter in inspect.signature(command).parameters.items():
            assert not isinstance(parameter.default, typer.models.ParameterInfo), (command, name)


# ── the sound on Windows ─────────────────────────────────────────────────────

@pytest.mark.parametrize("suffix", [".wav", ".mp3"])
def test_the_player_gets_a_fixed_text_and_the_path_as_a_value(monkeypatch, suffix):
    """MUTATION: put the path into the PowerShell text - red."""
    from vaf.core import speech
    started = []

    def _popen(command, env=None, creationflags=0):
        started.append((command, env))
        return SimpleNamespace(wait=lambda timeout=None: 0)
    monkeypatch.setattr(speech, "subprocess", SimpleNamespace(Popen=_popen, CREATE_NO_WINDOW=0))
    monkeypatch.setattr(speech.platform, "system", lambda: "Windows")
    paths = ["C:\\it's here\\a" + suffix, "C:\\plain" + suffix]
    for path in paths:
        speech.SpeechManager._play_audio(SimpleNamespace(), path)
    assert [env["VAF_AUDIO_FILE"] for _command, env in started] == paths
    assert started[0][0] == started[1][0] and "$env:VAF_AUDIO_FILE" in started[0][0][-1]
    assert set(os.environ) <= set(started[0][1])


# ── fuzz ─────────────────────────────────────────────────────────────────────

_ALPHABET = ['"', "'", "\\", "$", "`", "%", "&", "!", "^", ";", "*", "~", "#", "=", "-", " ", "\t", "\n",
             "\r", "\x01", "\x07", "\x15", "\x1b", "\x7f", "\x85", "a", "Z", "0", "ü", "日", "\U0001f600"]


def _draw(rng, alphabet, longest=12):
    return "".join(rng.choice(alphabet) for _ in range(rng.randrange(longest + 1)))


def check_launch_file(rng) -> None:
    """One launch file, run by the real /bin/sh; `printf` says what arrived."""
    undecodable = [os.fsdecode(bytes([b])) for b in (0x80, 0xC3, 0xFF)]
    alphabet = _ALPHABET + undecodable
    values = {name: _draw(rng, alphabet) for name in ("VAF_A", "VAF_B")}
    argv = ["/bin/sh", "-c", 'printf "%s\\0" "$VAF_A" "$VAF_B" "$@"', "x"]
    words = [_draw(rng, alphabet) for _ in range(rng.randrange(1, 5))]
    path = Platform._launch_file([*argv, *words], values)
    done = subprocess.run(["/bin/sh", path], capture_output=True, timeout=60)
    assert done.stdout.split(b"\0")[:-1] == [os.fsencode(w) for w in (*values.values(), *words)], (values, words)
    assert not os.path.exists(path)


@posix_only
def test_a_launch_file_repeats_anything(monkeypatch, tmp_path):
    """Seeded. MUTATIONS: drop shlex.quote for a value or an argument; drop the `rm` line - red."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    rng = random.Random(20261224)
    for _ in range(300):
        check_launch_file(rng)


def check_windows_line(rng) -> None:
    """The line Popen writes for CreateProcess, read back by the C runtime's rules."""
    words = ["C:\\R&D (x)\\python.exe", *(_draw(rng, _ALPHABET) for _ in range(rng.randrange(1, 6)))]
    assert crt_parse(subprocess.list2cmdline(words)) == words


def test_the_line_windows_gets_reads_back_as_the_list():
    """Seeded: the one rule that is left on Windows. MUTATION: join the words with spaces - red."""
    rng = random.Random(20261224)
    for _ in range(2000):
        check_windows_line(rng)
