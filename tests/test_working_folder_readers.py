# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The places in vaf/ that ask for the current folder are listed here with their reason.

The current folder is whatever the person was standing in when VAF started, often a
repository somebody else wrote. A file found there may be read as data or edited as the
project; it must not decide what VAF runs on this machine. One line that looks something up
there is easy to miss in a review, so a new one fails this test until it is added below with
what the folder is used for, and an entry whose code is gone fails too. The number is how
many reads the function holds: some of these functions are long, and a second read in one is
a new reader.

What the walk knows, by syntax and through import aliases: `Path.cwd`, `Path()`, a path class
called with a relative literal (`Path(".")`, `Path(".vaf/x")`), `os.getcwd` and
`os.getcwdb`, `os.curdir`, `os.listdir` and `os.scandir` without a folder, and `PWD` read from
`os.environ`, `os.environb` or `os.getenv`. `current_work_folder` counts too
(vaf/core/work_folder.py): the folder a turn declared, in its place the current one, is as often
somebody else's. An import counts for the function it stands in and
those inside it, and it is the uses of an imported name that are counted, not the import. An
attribute named `getcwd`, `getcwdb` or `curdir` counts on any object (`x.getcwd`), so a harmless
one can fail here and then needs a row.

NAMED BOUNDARY, what it does not see, so an empty result is no proof that nobody asks:
- a path joined to the declared folder (`in_work_folder`, `declared_work_folder`), as any
  other relative name;
- any other relative name (`open("x.json")`, `os.path.abspath(".")`, `os.listdir(".")`, a
  path class given a value, as in `Path(".vaf", name)`, an f-string, a concatenation or a
  starred argument), which the system resolves against the current folder, also when it is the
  default of a parameter or an option;
- a literal that starts with `~`: it is taken for the home folder, and without `expanduser` it
  is a name in the current one;
- the folder asked for through a value: a class held in another name (`Q = Path`), an instance
  (`Path("x").cwd()`), an environment held in another name or copied, `getattr`, or this
  process's own entry in a process library (`psutil.Process().cwd()`);
- Python's own search path and the folder a started program works in, which is the current
  one unless the call names another. tests/test_python_child_starts.py and
  tests/test_start_folder_imports.py hold that for the Python processes VAF starts,
  tests/test_program_lookup.py how a program is found, and tests/test_mcp_server_folder.py
  the folder of the local MCP servers.
"""
import ast
import warnings
from pathlib import Path, PurePosixPath

import pytest

REPO = Path(__file__).resolve().parents[1]

_PATH_CLASSES = {"Path", "PosixPath", "WindowsPath"}
_OS_NAMES = {"getcwd", "getcwdb", "curdir", "current_work_folder"}
_OS_LISTINGS = {"listdir", "scandir"}       # of the current folder when none is given
_ENVIRONMENTS = {"environ", "environb"}
_ENV_FUNCTIONS = {"getenv", "getenvb"}
_ENV_READS = {"get", "pop", "setdefault"}       # as methods of an environment
# Every spelling holds one of these, so a file without them need not be parsed.
_TOKENS = (b"cwd", b"current_work_folder", b"Path", b"curdir", b"listdir", b"scandir", b"PWD")

_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

# (file, enclosing function) -> (number of reads, what the folder is used for)
READERS = {
    ("vaf/cli/cmd/automate.py", "detect_package_manager"):
        (1, "which lock file lies there picks one of VAF's fixed install commands, for "
            "`vaf automate install`, the command a person types to install that project"),
    ("vaf/cli/cmd/run.py", "prompt_once"):
        (2, "written into the saved chat as the project it belongs to; nothing there is opened"),
    ("vaf/cli/cmd/server.py", "_served_folder_or_exit"):
        (1, "makes the folder the person typed for `vaf server ui set` or `try` absolute"),
    ("vaf/cli/cmd/subagent.py", "run_subagent"): (1, "a line of the sub-agent's debug log"),
    ("vaf/cli/completion.py", "quick_paths"):
        (1, "what `.` and `..` stand for while a path is being typed"),
    ("vaf/cli/tui_app/local_commands.py", "start_folder"):
        (1, "named in the question and the note of `undo`, and asked whether it still exists "
            "before `undo` and an `/export` to a relative path; only the path is returned"),
    ("vaf/core/agent.py", "Agent._project_context_block"):
        (1, "where the search for the project's VAF.md starts, which is text for the prompt"),
    ("vaf/core/agent.py", "Agent._execute_tool_outcome"):
        (1, "the location is compared with the folders the person trusted, and named in the "
            "question; nothing there is opened"),
    ("vaf/core/instance.py", "_safe_cwd"):
        (1, "the folder VAF was started in, recorded; a restart starts it in that folder again, "
            "and a VAF started there takes no module from it (vaf/core/python_start.py)"),
    ("vaf/core/log_helper.py", "get_app_log_dir"):
        (1, "the log folder when none of VAF's own can be created; only written to"),
    ("vaf/core/main_persistence.py", "MainPersistenceManager.__init__"):
        (1, "names the working memory of an agent without a chat, a hash of the path below "
            "~/.vaf/main; the process's folder also in a turn that declared one, so the agent "
            "has one memory; nothing in the folder is opened"),
    ("vaf/core/platform.py", "Platform.open_new_terminal"):
        (2, "the folder a sub-agent or a workflow is started in, which is where its caller works; "
            "the child takes no module from it (vaf_command and child_env)"),
    ("vaf/core/project_context.py", "<module>"):
        (1, "the name of the hidden VAF.md, joined to each folder that is searched for one"),
    ("vaf/core/state_providers/sandbox_state.py", "PythonSandboxStateProvider.get_state"):
        (1, "a text field of the sandbox's saved state, when the sandbox names no folder"),
    ("vaf/core/tool_dispatch.py", "ToolCaller._call"):
        (1, "the location is compared with the folders the person trusted, when the application "
            "named none; nothing there is opened"),
    ("vaf/core/vllm_server.py", "_absolute"):
        (1, "spells out a relative path the person set (an entry of PATH, the model folder) for a "
            "program that runs in another folder"),
    ("vaf/core/work_folder.py", "current_work_folder"):
        (1, "the folder a turn works in when none was declared for it; who asks for it is listed "
            "in this table as well"),
    ("vaf/core/workbook_pool.py", "_worker_path"):
        (1, "what an empty entry of this process's own import path means, spelled out, so the "
            "worker does not read it as its folder"),
    ("vaf/core/workbook_recalc.py", "run_soffice"):
        (1, "only inside the workbook worker, whose current folder is its own empty one"),
    ("vaf/core/workspace.py", "WorkspaceManager.__init__"):
        (1, "the folder and its project root, by name, as two lines of the prompt"),
    ("vaf/tools/coder.py", "CodingAgentTool._determine_base_dir"):
        (1, "the project the coder is asked to change, when the account may write there"),
    ("vaf/tools/coder.py", "CodingAgentTool.run"): (1, "a line of the coder's debug log"),
    ("vaf/tools/download_file.py", "DownloadFileTool.run"):
        (1, "a placeholder for no target; the chat's workspace replaces it before any use"),
    ("vaf/tools/librarian.py", "LibrarianTool._extract_path"):
        (1, "the folder to search or list when the task names none; its files are read as data"),
    ("vaf/whare_wananga/runner.py", "_seed_context"):
        (1, "an example folder and file name for the prompt of a tool probe"),
}


def _stands_for(module, name):
    """What `from module import name` brings in, or None. A class of pathlib and a name for the
    current folder are taken from any module, since a file may hand on the one it imported."""
    if name in _PATH_CLASSES:
        return "Path"
    if name in _OS_NAMES:
        return "folder"
    if module == "os":
        return ("listing" if name in _OS_LISTINGS else "environ" if name in _ENVIRONMENTS
                else "getenv" if name in _ENV_FUNCTIONS else None)
    return None


def _imported(body):
    """Local name -> what it stands for, for the imports of one scope: "pathlib", "os" or an
    answer of `_stands_for`. None for any other import, so it hides the same name further out.
    A name one branch of the scope knows stays known."""
    names = {}
    queue = list(body)
    for node in queue:
        if isinstance(node, _SCOPES):
            continue
        if isinstance(node, ast.ImportFrom):
            found = [(a.asname or a.name, _stands_for(node.module, a.name)) for a in node.names]
        elif isinstance(node, ast.Import):
            # `import os.path` brings in the name `os`.
            bound = [(a.asname, a.name) if a.asname else (a.name.split(".")[0],) * 2
                     for a in node.names]
            found = [(name, module if module in ("pathlib", "os") else None)
                     for name, module in bound]
        else:
            queue.extend(ast.iter_child_nodes(node))
            continue
        for name, what in found:
            names[name] = what or names.get(name)
    return names


def _is_read(node, names):
    """One spelling of "the current folder". A name is enough, without its call: it can be
    handed on (`default_factory=Path.cwd`)."""
    def stands_for(n, what, module="os", attrs=()):
        return (isinstance(n, ast.Name) and names.get(n.id) == what) or (
            isinstance(n, ast.Attribute) and n.attr in attrs and stands_for(n.value, module))

    def path_class(n):
        return stands_for(n, "Path", "pathlib", _PATH_CLASSES)

    def environ(n):
        return stands_for(n, "environ", attrs=_ENVIRONMENTS)

    def is_pwd(n):
        return isinstance(n, ast.Constant) and n.value in ("PWD", b"PWD")

    if isinstance(node, ast.Attribute):
        return node.attr in _OS_NAMES or (node.attr == "cwd" and path_class(node.value))
    if isinstance(node, ast.Name):
        return stands_for(node, "folder") and isinstance(node.ctx, ast.Load)
    if isinstance(node, ast.Subscript):
        return (is_pwd(node.slice) and isinstance(node.ctx, ast.Load)
                and environ(node.value))
    if not isinstance(node, ast.Call):
        return False
    if stands_for(node.func, "listing", attrs=_OS_LISTINGS):
        return not node.args and not node.keywords
    if path_class(node.func) and not node.keywords:
        parts = [a.value for a in node.args if isinstance(a, ast.Constant)]
        return (len(parts) == len(node.args) and all(isinstance(p, str) for p in parts)
                and not PurePosixPath(*parts).is_absolute()
                and not "".join(parts[:1]).startswith("~"))     # the home folder, spelled out
    reads = stands_for(node.func, "getenv", attrs=_ENV_FUNCTIONS) or (
        isinstance(node.func, ast.Attribute) and node.func.attr in _ENV_READS
        and environ(node.func.value))
    return reads and bool(node.args) and is_pwd(node.args[0])


def _readers_in(source, rel):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")     # an invalid escape in a scanned file is not ours
        tree = ast.parse(source)
    found = {}

    def walk(node, scope, names):
        for child in ast.iter_child_nodes(node):
            if _is_read(child, names):
                key = (rel, ".".join(scope) or "<module>")
                found[key] = found.get(key, 0) + 1
            if isinstance(child, _SCOPES):
                walk(child, [*scope, child.name], {**names, **_imported(child.body)})
            else:
                walk(child, scope, names)

    walk(tree, [], _imported(tree.body))
    return found


def _readers():
    found = {}
    for path in sorted((REPO / "vaf").rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith("vaf/vendor/"):
            continue
        source = path.read_bytes()
        if any(token in source for token in _TOKENS):
            found.update(_readers_in(source, rel))
    return found


def _complaints(found, listed):
    """One sentence per difference between the reads in the code and the list."""
    out = []
    for key in sorted(found.keys() | listed.keys()):
        place = f"{key[0]}, {key[1]}"
        have, want = found.get(key, 0), listed.get(key, 0)
        if have and not want:
            out.append(f"{place}: a new reader of the current folder, not in READERS")
        elif want and not have:
            out.append(f"{place}: listed in READERS, but it no longer reads the current folder")
        elif have != want:
            out.append(f"{place}: the number of reads changed, READERS says {want} and the code "
                       f"has {have}")
    return out


def test_every_reader_of_the_current_folder_is_listed():
    """MUTATION: put the current folder back into `find_stack_root` - red; so is an entry
    left behind here."""
    found = _readers()
    assert found, "the walk found no reader at all"
    wrong = _complaints(found, {key: count for key, (count, _why) in READERS.items()})
    assert not wrong, (
        "\n".join(wrong) + "\nThe current folder can be somebody else's repository. If VAF runs, "
        "loads or starts what it finds there, take it from the running code's folder or the "
        "data folder instead. If not, bring READERS in line, with what the folder is used for.")


def test_the_message_tells_a_new_place_from_a_changed_count():
    """MUTATION: report a changed count as a new reader - red."""
    new, more, gone = ("a.py", "f"), ("b.py", "g"), ("c.py", "h")
    assert _complaints({new: 1, more: 2}, {more: 1, gone: 1}) == [
        "a.py, f: a new reader of the current folder, not in READERS",
        "b.py, g: the number of reads changed, READERS says 1 and the code has 2",
        "c.py, h: listed in READERS, but it no longer reads the current folder"]
    assert _complaints({more: 1}, {more: 1}) == []


def test_every_entry_says_what_the_folder_is_used_for():
    assert [key for key, (_n, why) in READERS.items() if len(why.split()) < 5] == []


@pytest.mark.parametrize("line", [
    "from pathlib import Path\ndef f(): return Path.cwd()",
    "from pathlib import Path as _P\ndef f(): return _P.cwd()",
    "import pathlib\ndef f(): return pathlib.Path.cwd()",
    "import pathlib as pl\ndef f(): return pl.Path()",
    "from vaf.core.platform import Path\ndef f(): return Path.cwd()",
    "from pathlib import Path\ndef f(g): g(default_factory=Path.cwd)",
    "import os\ndef f(): return os.getcwd()",
    "import os as _os\ndef f(): return _os.getcwd()",
    "import os\ndef f(): return os.getcwdb()",
    "def f():\n    from os import getcwd as here\n    return here()",
    "from pathlib import Path\ndef f(): return Path()",
    "from pathlib import Path\ndef f(): return Path('.')",
    "from pathlib import Path\ndef f(): return Path('')",
    "from pathlib import Path\ndef f(): return Path('./')",
    "from pathlib import Path\ndef f(): return Path('.vaf/x')",
    "from pathlib import Path\nasync def f(): return Path.cwd() / 'x'",
    "import os\ndef f(): return os.path.abspath(os.curdir)",
    "def f():\n    from os import curdir\n    return curdir",
    "import os\ndef f(): return os.listdir()",
    "import os as _os\ndef f(): return list(_os.scandir())",
    "from os import listdir as ls\ndef f(): return ls()",
    "import os\ndef f(): return os.environ['PWD']",
    "import os\ndef f(): return os.environ.get('PWD', '')",
    "from os import getenv\ndef f(): return getenv('PWD')",
    "import os\ndef f(): return os.environb[b'PWD']",
    "from os import environ as e\ndef f(): return e.pop('PWD', None)",
    "import os\ndef f(): return os.getenv('PWD')",
    "import os.path\ndef f(): return os.listdir()",
    "from vaf.core.work_folder import current_work_folder\ndef f(): return current_work_folder()",
    "import vaf\ndef f(): return vaf.current_work_folder()",
    "try:\n    from os import scandir\nexcept ImportError:\n    from old import scandir\n"
    "def f(): return scandir()",
])
def test_the_walk_sees_every_spelling(line):
    """MUTATION: drop a spelling from `_is_read` or an alias from `_stands_for` - its row is
    red."""
    assert _readers_in(line, "planted.py") == {("planted.py", "f"): 1}


@pytest.mark.parametrize("line", [
    "from pathlib import Path\ndef f(self): return self.cwd",
    "import psutil\ndef f(p): return psutil.Process(p).cwd()",
    "from pathlib import Path\ndef f(p): return Path(p), Path('/a', '.'), Path(__file__)",
    "from pathlib import Path\ndef f(): return Path('~/.vaf').expanduser()",
    "def f(run): return run('x', cwd='/srv')",
    "import os\ndef f(p): return os.listdir(p), os.scandir(path=p)",
    "def f(ftp): return ftp.listdir()",
    "def f(env): env['PWD'] = '/srv'",
    "def f():\n    data = {'PWD': 'x'}\n    return data['PWD'], data.get('PWD')",
    "import os\ndef f(): os.environ['PWD'] = '/srv'",
    "from os import getcwd\ndef f(): return 1",
    "from pathlib import Path as P\ndef f():\n    import json as P\n    return P.cwd()",
])
def test_the_walk_leaves_other_folders_alone(line):
    """Another process's folder and a named one are no reads of the current folder."""
    assert _readers_in(line, "planted.py") == {}


def test_two_reads_in_one_function_count_as_two():
    """MUTATION: record the function once - a new read inside a listed function stays unseen."""
    source = "import os\nclass C:\n    def f(self):\n        return os.getcwd(), os.getcwd()"
    assert _readers_in(source, "planted.py") == {("planted.py", "C.f"): 2}


def test_two_uses_of_an_imported_name_count_as_two():
    """MUTATION: count the import instead of its uses - red."""
    source = "def f():\n    from os import getcwd as here\n    return here(), here()"
    assert _readers_in(source, "planted.py") == {("planted.py", "f"): 2}
    source = "from os import getcwd as here\ndef f(): return here()\ndef g(): return here()"
    assert _readers_in(source, "planted.py") == {("planted.py", "f"): 1, ("planted.py", "g"): 1}


@pytest.mark.parametrize("other", ["import os as P", "import json as P", "from json import x as P"])
def test_an_import_counts_for_its_own_function(other):
    """Another function's import under the same name neither hides a read nor makes one.
    MUTATION: collect the imports of the whole file in one table - red."""
    source = (f"def g(p):\n    {other}\n    return P(p)\n"
              "def f():\n    from pathlib import Path as P\n    def h(): return P.cwd()\n"
              f"    return h\ndef k():\n    {other}\n    return P.cwd()")
    assert _readers_in(source, "planted.py") == {("planted.py", "f.h"): 1}
