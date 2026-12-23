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

What the walk knows, by syntax and through import aliases: `Path.cwd`, `Path()` and
`Path(".")`, `os.getcwd` and `os.getcwdb`, `os.curdir`, `os.listdir` and `os.scandir` without
a folder, and `PWD` read from an environment.

NAMED BOUNDARY, what it does not see, so an empty result is no proof that nobody asks:
- a relative name (`Path(".vaf/tmp")`, `open("x.json")`, `os.path.abspath(".")`,
  `os.listdir(".")`), which the system resolves against the current folder, also when it is
  the default of a parameter or an option;
- the folder asked for through a value: a class held in another name (`Q = Path`), an instance
  (`Path("x").cwd()`), `getattr`, or this process's own entry in a process library
  (`psutil.Process().cwd()`);
- a program's or Python's own search path, and the folder a started program works in, which
  is the current one unless the call names another. For the Python processes VAF starts,
  tests/test_python_child_starts.py and tests/test_start_folder_imports.py hold that.
"""
import ast
import warnings
from pathlib import Path, PurePosixPath

import pytest

REPO = Path(__file__).resolve().parents[1]

_PATH_CLASSES = {"Path", "PosixPath", "WindowsPath"}
_OS_NAMES = {"getcwd", "getcwdb", "curdir"}
_OS_LISTINGS = {"listdir", "scandir"}       # of the current folder when none is given
_ENV_READS = {"get", "getenv", "pop", "setdefault"}
# Every spelling holds one of these, so a file without them need not be parsed.
_TOKENS = (b"cwd", b"Path", b"curdir", b"listdir", b"scandir", b"PWD")

_STORE = ("the folder of VAF's working memory, .vaf/main: its files are parsed as data, nothing "
          "in them is run")
_EMPTY_PATH = "what an empty path becomes; the tool has already refused one before it asks"

# (file, enclosing function) -> (number of reads, what the folder is used for)
READERS = {
    ("vaf/api/brain_routes.py", "get_brain"): (1, _STORE),
    ("vaf/cli/cmd/automate.py", "detect_package_manager"):
        (1, "which lock file lies there picks one of VAF's fixed install commands, for "
            "`vaf automate install`, the command a person types to install that project"),
    ("vaf/cli/cmd/run.py", "prompt_once"):
        (2, "written into the saved chat as the project it belongs to; nothing there is opened"),
    ("vaf/cli/cmd/server.py", "ui_set"):
        (1, "makes the folder the person typed for `vaf server ui set` absolute"),
    ("vaf/cli/cmd/subagent.py", "run_subagent"): (1, "a line of the sub-agent's debug log"),
    ("vaf/cli/completion.py", "quick_paths"):
        (1, "what `.` and `..` stand for while a path is being typed"),
    ("vaf/cli/tui_app/local_commands.py", "start_folder"):
        (1, "named in the question and the note of `undo`, and asked whether it still exists "
            "before `undo` and an `/export` to a relative path; only the path is returned"),
    ("vaf/core/agent.py", "Agent.__init__"): (1, _STORE),
    ("vaf/core/agent.py", "Agent._project_context_block"):
        (1, "where the search for the project's VAF.md starts, which is text for the prompt"),
    ("vaf/core/agent.py", "Agent._bind_session_persistence"): (1, _STORE),
    ("vaf/core/agent.py", "Agent._execute_tool_outcome"):
        (1, "the location is compared with the folders the person trusted, and named in the "
            "question; nothing there is opened"),
    ("vaf/core/data_stores.py", "sealed_trees"):
        (1, "the working memory of a launch, .vaf/main, whose files the at-rest sweep encrypts; "
            "nothing in them is run"),
    ("vaf/core/garbage_collector.py", "GarbageCollector._clean_old_session_persistence"):
        (1, "the working memory of old chats, .vaf/main/sessions, which is deleted here"),
    ("vaf/core/instance.py", "_safe_cwd"):
        (1, "the folder VAF was started in, recorded; a restart starts it in that folder again, "
            "and a VAF started there takes no module from it (vaf/core/python_start.py)"),
    ("vaf/core/log_helper.py", "get_app_log_dir"):
        (1, "the log folder when none of VAF's own can be created; only written to"),
    ("vaf/core/platform.py", "Platform.open_new_terminal"):
        (2, "the folder a sub-agent or a workflow is started in, which is where its caller works; "
            "the child takes no module from it (vaf_command and child_env)"),
    ("vaf/core/state_providers/sandbox_state.py", "PythonSandboxStateProvider.get_state"):
        (1, "a text field of the sandbox's saved state, when the sandbox names no folder"),
    ("vaf/core/system_prompt.py", "SystemPromptManager.__init__"): (1, _STORE),
    ("vaf/core/tool_dispatch.py", "ToolCaller._call"):
        (1, "the location is compared with the folders the person trusted, when the application "
            "named none; nothing there is opened"),
    ("vaf/core/vllm_server.py", "_absolute"):
        (1, "spells out a relative path the person set (an entry of PATH, the model folder) for a "
            "program that runs in another folder"),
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
    ("vaf/tools/context_tools.py", "_current_store"): (1, _STORE),
    ("vaf/tools/document_viewer.py", "_path_from_string"): (1, _EMPTY_PATH),
    ("vaf/tools/download_file.py", "DownloadFileTool.run"):
        (1, "a placeholder for no target; the chat's workspace replaces it before any use"),
    ("vaf/tools/learn_document.py", "_path_from_string"): (1, _EMPTY_PATH),
    ("vaf/tools/librarian.py", "LibrarianTool._extract_path"):
        (1, "the folder to search or list when the task names none; its files are read as data"),
    ("vaf/whare_wananga/runner.py", "_seed_context"):
        (1, "an example folder and file name for the prompt of a tool probe"),
}


def _aliases(tree):
    """Local name -> what it stands for: a class of pathlib ("Path"), one of the two modules
    ("pathlib", "os"), or a listing taken from os. A class is taken from any module, since a
    file may hand on the one it imported."""
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name in _PATH_CLASSES:
                    names[a.asname or a.name] = "Path"
                elif node.module == "os" and a.name in _OS_LISTINGS:
                    names[a.asname or a.name] = "listing"
        elif isinstance(node, ast.Import):
            names.update({a.asname or a.name: a.name for a in node.names
                          if a.name in ("pathlib", "os")})
    return names


def _is_read(node, names):
    """One spelling of "the current folder". A name is enough, without its call: it can be
    handed on (`default_factory=Path.cwd`)."""
    def stands_for(n, what):
        return isinstance(n, ast.Name) and names.get(n.id) == what

    def path_class(n):
        return stands_for(n, "Path") or (isinstance(n, ast.Attribute) and n.attr in _PATH_CLASSES
                                         and stands_for(n.value, "pathlib"))

    def listing(n):
        return stands_for(n, "listing") or (isinstance(n, ast.Attribute)
                                            and n.attr in _OS_LISTINGS
                                            and stands_for(n.value, "os"))

    def is_pwd(n):
        return isinstance(n, ast.Constant) and n.value in ("PWD", b"PWD")

    if isinstance(node, ast.Attribute):
        return node.attr in _OS_NAMES or (node.attr == "cwd" and path_class(node.value))
    if isinstance(node, ast.ImportFrom):
        return any(a.name in _OS_NAMES for a in node.names)
    if isinstance(node, ast.Subscript):
        return is_pwd(node.slice) and isinstance(node.ctx, ast.Load)
    if not isinstance(node, ast.Call):
        return False
    if listing(node.func):
        return not node.args and not node.keywords
    if path_class(node.func) and not node.keywords:
        parts = [a.value for a in node.args if isinstance(a, ast.Constant)]
        return (len(parts) == len(node.args) and all(isinstance(p, str) for p in parts)
                and str(PurePosixPath(*parts)) == ".")
    called = getattr(node.func, "attr", getattr(node.func, "id", ""))
    return called in _ENV_READS and bool(node.args) and is_pwd(node.args[0])


def _readers_in(source, rel):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")     # an invalid escape in a scanned file is not ours
        tree = ast.parse(source)
    names = _aliases(tree)
    found = {}

    def walk(node, scope):
        for child in ast.iter_child_nodes(node):
            if _is_read(child, names):
                key = (rel, ".".join(scope) or "<module>")
                found[key] = found.get(key, 0) + 1
            inner = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            walk(child, [*scope, child.name] if inner else scope)

    walk(tree, [])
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
])
def test_the_walk_sees_every_spelling(line):
    """MUTATION: drop a spelling from `_is_read` or an alias from `_aliases` - its row is red."""
    assert _readers_in(line, "planted.py") == {("planted.py", "f"): 1}


@pytest.mark.parametrize("line", [
    "from pathlib import Path\ndef f(self): return self.cwd",
    "import psutil\ndef f(p): return psutil.Process(p).cwd()",
    "from pathlib import Path\ndef f(p): return Path(p), Path('a', '.'), Path(__file__)",
    "def f(run): return run('x', cwd='/srv')",
    "import os\ndef f(p): return os.listdir(p), os.scandir(path=p)",
    "def f(ftp): return ftp.listdir()",
    "def f(env): env['PWD'] = '/srv'",
])
def test_the_walk_leaves_other_folders_alone(line):
    """Another process's folder and a named one are no reads of the current folder."""
    assert _readers_in(line, "planted.py") == {}


def test_two_reads_in_one_function_count_as_two():
    """MUTATION: record the function once - a new read inside a listed function stays unseen."""
    source = "import os\nclass C:\n    def f(self):\n        return os.getcwd(), os.getcwd()"
    assert _readers_in(source, "planted.py") == {("planted.py", "C.f"): 2}
