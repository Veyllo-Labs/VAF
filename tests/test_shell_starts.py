# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The places in ``vaf/`` where a shell is used in one of the known shapes, each with its reason.

VAF starts a program with a list of arguments, and no shell reads them. A shell is right only
where the text itself is what a person or the agent asked to run, or where the text is fixed.
The syntax tree of ``vaf/`` is read, so a new one in these shapes fails here until it is
listed: use a list of arguments, or add the row with what the text holds and who writes it.

What the reader knows: ``shell`` with anything but False, as an argument or as a key of a
dictionary; ``os.system`` and its relatives; a list, or a call's own arguments, that names a
shell program followed by an option; and a string that starts with a shell program, also with
the path in front of it, followed by an option.

NAMED BOUNDARY, what it does not see, so an empty result is no proof that no shell runs:
- a shell program or an option that comes from a variable or a call of its own, and a list put
  together from parts (``["bash"] + ["-c", text]``);
- a path with spaces in front of the shell when it does not stand in quotes;
- a shell with no option, which reads its commands from its input (``run(["bash"], input=text)``);
- ``os.system`` reached by name (``getattr(os, "system")``), and ``shell`` set by any other way
  than the two above (``dict(options, **more)``, ``options["shell"] = True``);
- a shell program that is not in ``_SHELLS``, and a program that starts a shell of its own.

Left out: ``vaf/vendor`` (third-party code) and the coder's templates (files it writes into a
person's project, never run by VAF).
"""
import ast
import functools
import re
from pathlib import Path

from test_python_child_starts import _LEFT_OUT, _docstrings, _functions, _nodes

ROOT = Path(__file__).resolve().parents[1]
VAF = ROOT / "vaf"

#: function -> what the text holds, and who writes it.
SHELL_USES = {
    # The command itself, which a person or the agent asked to run.
    "vaf/core/processes.py::run_foreground": "host_bash: the command, past the command policy",
    "vaf/core/processes.py::start": "host_bash in the background: the command, past the command policy",
    "vaf/core/platform.py::Platform.shell_args": "options for a command of its caller's; nothing calls it",
    "vaf/core/environments.py::EnvironmentManager.exec": "the command, in a container",
    "vaf/core/environments.py::EnvironmentManager.start_process": "the command, in a container; it travels as a variable",
    "vaf/tools/bash.py::BashTool._run_in_environment": "the command, in a container",
    "vaf/tools/workspace_exec.py::_wrap_timeout": "the command, quoted once for the inner shell",
    "vaf/tools/workspace_exec.py::run_in_workspace": "the command, in the kernel jail",
    "vaf/tools/workspace_exec.py::_run_in_container": "the command, in a container",
    "vaf/tools/sandbox_test_runner.py::run_project_tests": "the project's test command, in a container",
    "vaf/tools/sandbox_test_runner.py::run_tests_in_environment": "the test command, in a container",
    "vaf/tools/python_sandbox.py::PythonSandboxTool._executor": "a line of the sandbox's own, in a container",
    "vaf/tools/python_sandbox.py::PythonSandboxTool._run_with_bridge": "the code as base64, in a container",
    "vaf/tools/python_sandbox.py::PythonSandboxTool.run": "the code as base64, in a container",
    "vaf/tools/python_sandbox.py::PythonSandboxTool._start_background": "fixed, the code comes on stdin, in a container",
    "vaf/cli/cmd/automate.py::run_command": "the test or build command of the project the person runs it for",
    # Fixed text, or text whose only values are checked, quoted or numbers.
    "vaf/cli/cmd/automate.py::run_lint": "fixed",
    "vaf/cli/cmd/run.py::_try_install_git": "fixed: the package manager's command",
    "vaf/cli/tui.py::TUI.clear": "fixed",
    "vaf/cli/tui.py::UI.clear": "fixed",
    "vaf/core/backup.py::_restore_volume": "fixed names, in a container",
    "vaf/core/browser_interactive.py::_purge_container_downloads": "fixed, in a container",
    "vaf/core/browser_interactive.py::_sweep_container_downloads": "fixed, in a container",
    "vaf/core/browser_interactive.py::_wipe_exec": "fixed and a marker of VAF's own, in a container",
    "vaf/core/containers.py::exec_bounded": "fixed with a checked marker (kill_marked_cmd), in a container",
    "vaf/core/environments.py::EnvironmentManager._ensure_proxy": "fixed, the values travel as variables, in a container",
    "vaf/core/environments.py::EnvironmentManager._give_back_workspace": "fixed with numeric ids, in a container",
    "vaf/core/environments.py::EnvironmentManager._proc_status": "fixed, in a container",
    "vaf/core/environments.py::EnvironmentManager._watch_processes": "a checked marker, in a container",
    "vaf/core/environments.py::EnvironmentManager.stop_process": "a checked marker, in a container",
    "vaf/core/environments.py::EnvironmentManager.busy": "fixed, in a container",
    "vaf/core/environments.py::EnvironmentManager.copy_in": "fixed, the folder is an argument, in a container",
    "vaf/core/environments.py::EnvironmentManager.write_file": "fixed, the path is an argument, in a container",
    "vaf/core/workbook_recalc.py::container_argv": "fixed, in a container",
    "vaf/core/folder_mount.py::guard_argv": "fixed, everything else is an argument",
    "vaf/core/gpu_detection.py::detect_amd_gpu": "fixed",
    "vaf/core/gpu_detection.py::detect_intel_gpu": "fixed",
    "vaf/core/platform.py::Platform.is_process_running": "a process number",
    "vaf/core/platform.py::Platform.open_new_terminal": "macOS: fixed, the line it types names a launch file",
    "vaf/core/platform.py::Platform.info": "the shell's name in a list of facts; starts nothing",
    "vaf/core/service_health.py::enable_host_forwarding": "fixed",
    "vaf/core/speech.py::SpeechManager._play_audio": "fixed, the path travels as a variable",
    "vaf/network/firewall.py::_setup_firewall_linux_firewalld": "zones and rules through shlex.quote",
    "vaf/tools/librarian.py::LibrarianTool._detect_windows_drive_type": "one drive letter the system named",
    "vaf/tools/librarian.py::LibrarianTool._get_windows_disk_info": "fixed",
}

_SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "tcsh", "cmd", "powershell", "pwsh",
           "osascript", "wsl"}
_TAKES_A_LINE = {"getoutput", "getstatusoutput", "create_subprocess_shell"}     # and os.system, os.popen
# The path in front may hold spaces when it stands in quotes.
_LINE_RE = re.compile(r'(?:start )?(?:"[^"]*[\\/]|"|\S*[\\/])?(?:%s)(?:\.exe)?"? [-/]\w'
                      % "|".join(sorted(_SHELLS)), re.IGNORECASE)


def _text(node) -> str:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _is_shell(node) -> bool:
    return re.split(r"[\\/]", _text(node))[-1].lower().removesuffix(".exe") in _SHELLS


def _is_option(node) -> bool:
    return re.fullmatch(r"-\w.*|/\w", _text(node)) is not None


def _is_false(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _names_a_shell_and_an_option(words) -> bool:
    shell = next((i for i, e in enumerate(words) if _is_shell(e)), None)
    return shell is not None and any(_is_option(e) for e in words[shell + 1:])


def _os_names(tree):
    """The names `os` goes by in a module, and those of `os.system` and `os.popen`."""
    modules, values = {"os"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == "os" and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            values |= {a.asname or a.name for a in node.names if a.name in ("system", "popen")}
    return modules, values


def _uses_a_shell(node, docs, modules, values) -> bool:
    if isinstance(node, ast.Attribute) and node.attr in ("system", "popen"):
        return isinstance(node.value, ast.Name) and node.value.id in modules
    if isinstance(node, ast.Call):
        name = getattr(node.func, "id", "") or getattr(node.func, "attr", "")
        return (name in _TAKES_A_LINE or getattr(node.func, "id", "") in values
                or any(k.arg == "shell" and not _is_false(k.value) for k in node.keywords)
                or _names_a_shell_and_an_option(node.args))
    if isinstance(node, ast.Dict):
        return any(k is not None and _text(k) == "shell" and not _is_false(v)
                   for k, v in zip(node.keys, node.values))
    if isinstance(node, (ast.List, ast.Tuple)):
        return _names_a_shell_and_an_option(node.elts)
    return id(node) not in docs and _LINE_RE.match(_text(node).strip()) is not None


def _scan(rel, source) -> set:
    tree = ast.parse(source)
    known = (_docstrings(tree), *_os_names(tree))
    return {f"{rel}::{name}" for name, roots in _functions(tree)
            if any(_uses_a_shell(node, *known) for node in _nodes(roots))}


@functools.lru_cache(maxsize=None)
def _tree() -> frozenset:
    found = set()
    for path in sorted(VAF.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if not rel.startswith(_LEFT_OUT):
            found |= _scan(rel, path.read_text(encoding="utf-8"))
    return frozenset(found)


def test_every_use_of_a_shell_is_listed():
    """MUTATION: use a shell in a function that is not listed - red; keep a row whose function
    no longer does - red."""
    assert _tree() - set(SHELL_USES) == set(), "a new use of a shell: see the module docstring"
    assert set(SHELL_USES) - _tree() == set(), "stale rows"


_PLANTED = [
    "def f(c):\n    subprocess.run(c, shell=True)\n",
    "def f(c, s):\n    subprocess.Popen(c, shell=s)\n",
    "import os\ndef f(c):\n    os.system(c)\n",
    "import os as o\ndef f(c):\n    run = o.popen\n    return run(c)\n",
    "def f(c):\n    from os import system as go\n    go(c)\n",
    "def f(c):\n    subprocess.getoutput(c)\n",
    "async def f(c):\n    await asyncio.create_subprocess_shell(c)\n",
    "def f(c):\n    subprocess.run(['bash', '-c', c])\n",
    "def f(c):\n    subprocess.run([find('docker'), 'run', '--entrypoint', '/bin/sh', image, '-c', c])\n",
    "def f(c):\n    subprocess.Popen(['cmd.exe', '/c', c])\n",
    "def f(c):\n    subprocess.Popen(('powershell', '-NoProfile', '-Command', c))\n",
    "def f(c):\n    subprocess.run(['osascript', '-e', c])\n",
    "def f(c):\n    return f'start cmd /c \"{c}\"'\n",
    "def f(c):\n    return 'sh -c ' + c\n",
    "def f(c):\n    options = {'cwd': None, 'shell': True}\n    subprocess.Popen(c, **options)\n",
    "async def f(c):\n    await asyncio.create_subprocess_exec('bash', '-c', c)\n",
    "def f(c):\n    os.execlp('bash', 'bash', '-c', c)\n",
    "def f(c):\n    subprocess.run('C:\\\\Windows\\\\System32\\\\cmd.exe /c ' + c)\n",
    "def f(c):\n    return f'\"C:/Program Files/PowerShell/7/pwsh.exe\" -c {c}'\n",
    "def f(c):\n    return 'CMD /C ' + c\n",
    "def f(c):\n    subprocess.run(['tcsh', '-c', c])\n",
]


def test_the_reader_sees_every_shape():
    """MUTATION: drop one of the shapes from _uses_a_shell - red."""
    for source in _PLANTED:
        assert _scan("vaf/planted.py", source) == {"vaf/planted.py::f"}, source
    clean = ('"""bash -c runs a line"""\nimport platform\ndef f(a):\n    """cmd /c too"""\n'
             "    platform.system()\n    subprocess.run(a, shell=False)\n"
             "    run('bash', a), run(a, '-c'), {'shell': False, 'x': a}, {**a}\n"
             "    return ['bash', 'zsh'], ['git', '-c', a], 'bash runs it', a.popen\n")
    assert _scan("vaf/planted.py", clean) == set()
