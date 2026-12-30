# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every place in ``vaf/`` that can start a Python process is known, with its reason.

VAF starts itself with ``vaf_command`` and ``child_env`` and every other Python program in
``neutral_folder()``; vaf/core/python_start.py says why. The syntax tree of
``vaf/`` is read, so a new start fails here until it is listed: use one of these, then add the
row.

Left out: ``vaf/vendor`` (third-party code) and the coder's templates (files it writes into a
person's project, never run by VAF).
"""
import ast
import functools
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VAF = ROOT / "vaf"
_LEFT_OUT = ("vaf/vendor/", "vaf/tools/coder_templates/")

#: function -> why it names the interpreter.
INTERPRETER_USES = {
    "vaf/core/python_start.py::vaf_command": "the one command line that starts VAF",
    "vaf/cli/reexec.py::restart_argv": "repeats this process's own start",
    "vaf/cli/cmd/info.py::install_gpu": "pip, in neutral_folder()",
    "vaf/main.py::_install_command": "names install_lock.py's command, for bootstrap and to type",
    "vaf/cli/cmd/update.py::_install_python_deps": "install_lock.py, with -I and whole paths",
    "vaf/cli/cmd/update.py::_packages_by_hand": "names a command to type, starts nothing",
    "vaf/core/agent.py::Agent.load_model": "pip, in neutral_folder()",
    "vaf/core/vllm_server.py::_install_steps": "venv and pip, in neutral_folder()",
    "vaf/core/vllm_server.py::rocm_python": "names an interpreter, starts nothing",
    "vaf/core/workbook_pool.py::_Worker.__init__": "-I -c, in an empty folder of its own",
    "vaf/tools/python_exec.py::PythonExecTool.run": "the agent's code, in the folder on purpose",
    "vaf/harness/desktop_window.py::why_no_window": "tries the window toolkit, in neutral_folder()",
    "vaf/core/platform.py::Platform._tray_command_args": "pythonw.exe beside it, for vaf_command",
    "vaf/cli/cmd/subagent.py::run_subagent": "a recorded value",
    "vaf/core/code_audit.py::_ruff_findings": "looks for ruff beside it",
    "vaf/core/instance.py::register": "a recorded value",
    "vaf/core/mcp_registry.py::local_start": "a server's `python`, looked for beside it on Windows",
    "vaf/startup_logger.py::clear_log": "a log line",
}

#: Every function that starts a VAF process.
VAF_STARTS = {
    "vaf/main.py::_run_tray_with_dashboard",
    "vaf/cli/cmd/service.py::start_instance",
    "vaf/cli/cmd/a2a.py::session",
    "vaf/cli/cmd/update.py::_verify",
    "vaf/core/platform.py::Platform._tray_command_args",
    "vaf/core/subagent_spawn.py::spawn_subagent",
    "vaf/core/update_check.py::spawn_update_process",
    "vaf/core/automation.py::AutomationManager.run_task",
    "vaf/memory/reembed.py::_spawn_worker",
    "vaf/harness/ui_try.py::TryServer.start",
}

_STARTERS = {"run", "Popen", "popen", "call", "check_call", "check_output"}


def _functions(tree):
    """(qualified name, nodes) of every outermost function or method, and of the module's own
    statements. A nested function belongs to the function around it."""
    out = []

    def walk(body, prefix):
        rest = []
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append((prefix + node.name, [node]))
            elif isinstance(node, ast.ClassDef):
                walk(node.body, prefix + node.name + ".")
            else:
                rest.append(node)
        out.append(((prefix + "<body>"), rest))
    walk(tree.body, "")
    return out


def _nodes(roots):
    for root in roots:
        yield from ast.walk(root)


def _sys_names(tree):
    """The names `sys` and `sys.executable` go by in a module."""
    modules, values = {"sys"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == "sys" and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "sys":
            values |= {a.asname or a.name for a in node.names if a.name == "executable"}
    return modules, values


def _names_the_interpreter(node, modules, values):
    if isinstance(node, ast.Attribute) and node.attr in ("executable", "_base_executable"):
        return isinstance(node.value, ast.Name) and node.value.id in modules
    if isinstance(node, ast.Name) and node.id in values:
        return isinstance(node.ctx, ast.Load)
    # getattr(sys, "executable", ...)
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "getattr" and len(node.args) > 1
            and isinstance(node.args[0], ast.Name) and node.args[0].id in modules
            and isinstance(node.args[1], ast.Constant) and node.args[1].value == "executable")


def _docstrings(tree):
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                out.add(id(node.body[0].value))
    return out


def _scan(rel, source):
    """What one file does: functions that name the interpreter, functions that call
    vaf_command, hand-written VAF starts, process pools, pip or venv starts without a cwd."""
    tree = ast.parse(source)
    modules, values = _sys_names(tree)
    docs = _docstrings(tree)
    found = {"interpreter": set(), "vaf": set(), "module_form": [], "pools": [], "no_cwd": [], "no_env": []}
    for name, roots in _functions(tree):
        where = f"{rel}::{name}"
        nodes = list(_nodes(roots))
        python_module = False
        for node in nodes:
            if _names_the_interpreter(node, modules, values):
                found["interpreter"].add(where)
            if (isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))
                    and (getattr(node.func, "id", "") or getattr(node.func, "attr", ""))
                    == "vaf_command"):
                found["vaf"].add(where)
            if isinstance(node, (ast.List, ast.Tuple)):
                texts = [e.value if isinstance(e, ast.Constant) else None for e in node.elts]
                pairs = list(zip(texts, texts[1:]))
                if ("-m", "vaf.main") in pairs or ("-m", "vaf") in pairs:
                    found["module_form"].append(where)
                if ("-m", "pip") in pairs or ("-m", "venv") in pairs:
                    python_module = True
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in docs and "-m vaf.main " in node.value + " "):
                found["module_form"].append(where)
            if isinstance(node, ast.Import):
                found["pools"] += [where for a in node.names
                                   if a.name.split(".")[0] == "multiprocessing"]
            if isinstance(node, ast.ImportFrom):
                if (node.module or "").split(".")[0] == "multiprocessing" or any(
                        a.name == "ProcessPoolExecutor" for a in node.names):
                    found["pools"].append(where)
            if isinstance(node, ast.Attribute) and node.attr == "ProcessPoolExecutor":
                found["pools"].append(where)
        starts = [n for n in nodes if isinstance(n, ast.Call)
                  and (getattr(n.func, "id", "") or getattr(n.func, "attr", "")) in _STARTERS]
        if where in found["vaf"] and starts and not any(
                isinstance(n, ast.Call) and getattr(n.func, "id", "") == "child_env" for n in nodes):
            found["no_env"].append(where)
        if python_module:
            for node in starts:
                if not any(k.arg == "cwd" for k in node.keywords):
                    found["no_cwd"].append(f"{where} line {node.lineno}")
    return found


@functools.lru_cache(maxsize=None)
def _tree():
    total = {"interpreter": set(), "vaf": set(), "module_form": [], "pools": [], "no_cwd": [],
             "no_env": []}
    for path in sorted(VAF.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(_LEFT_OUT):
            continue
        for key, value in _scan(rel, path.read_text(encoding="utf-8")).items():
            if isinstance(value, set):
                total[key] |= value
            else:
                total[key] += value
    return total


def test_every_use_of_the_interpreter_is_listed():
    """MUTATION: start a Python process in a function that is not listed - red; keep a row
    whose function no longer does - red."""
    found = _tree()["interpreter"]
    assert found - set(INTERPRETER_USES) == set(), "a new use of sys.executable: see the module docstring"
    assert set(INTERPRETER_USES) - found == set(), "stale rows"


def test_vaf_starts_itself_only_through_vaf_command():
    """MUTATION: turn one start back into `-m vaf.main` - red."""
    found = _tree()
    assert found["vaf"] == VAF_STARTS
    assert found["module_form"] == ["vaf/core/python_start.py::vaf_command"]


def test_pip_and_venv_never_start_in_the_persons_folder():
    """MUTATION: drop `cwd` at one pip call - red."""
    assert _tree()["no_cwd"] == []


def test_a_vaf_process_gets_the_environment_made_for_it():
    """MUTATION: drop child_env() at one start - red. (The sub-agent and automation windows are
    opened by Platform.open_new_terminal: tests/test_start_folder_imports.py.)"""
    assert _tree()["no_env"] == []


def test_vaf_uses_no_process_pool():
    """Their worker processes are started by Python, not by vaf_command. The one use only
    starts the helper a library would start itself."""
    assert _tree()["pools"] == ["vaf/core/python_start.py::start_library_helper"]


_PLANTED = [
    ("interpreter", "import sys\ndef f():\n    subprocess.run([sys.executable, 'x.py'])\n"),
    ("interpreter", "import sys as _s\ndef f():\n    return _s.executable\n"),
    ("interpreter", "def f():\n    from sys import executable as py\n    return py\n"),
    ("interpreter", "import sys\ndef f():\n    return getattr(sys, 'executable', '')\n"),
    ("module_form", "def f(py):\n    return [py, '-m', 'vaf.main', 'tray']\n"),
    ("module_form", "def f(py):\n    return f'{py} -m vaf.main tray'\n"),
    ("pools", "def f():\n    import multiprocessing as mp\n    return mp.Pool()\n"),
    ("pools", "from multiprocessing import Process\n"),
    ("pools", "import concurrent.futures as cf\ndef f():\n    return cf.ProcessPoolExecutor()\n"),
    ("no_env", "def f():\n    subprocess.Popen(vaf_command('top'))\n"),
    ("no_cwd", "def f(py):\n    subprocess.run([py, '-m', 'pip', 'list'])\n"),
    ("no_cwd", "def f(py):\n    cmd = [py, '-m', 'venv', 'x']\n    subprocess.check_call(cmd)\n"),
]


def test_the_reader_sees_every_shape():
    for key, source in _PLANTED:
        assert _scan("vaf/planted.py", source)[key], source
    clean = '"""python -m vaf.main tray"""\nimport sys\ndef f():\n    return sys.path\n'
    assert not any(_scan("vaf/planted.py", clean).values())
