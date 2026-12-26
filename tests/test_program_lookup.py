# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The programs VAF starts come from the absolute folders of PATH, not from the current folder.

`programs_from_path_only` (vaf/core/python_start.py) sets that for the process and everything
it starts; `Platform.which` (vaf/core/platform.py) is the one lookup, and the static test at
the end holds it to that. The folder of the local MCP servers is in
tests/test_mcp_server_folder.py.

Windows' rules are read on every system through a pretended one: an `os` with Windows' path
rules and files that exist only there. What Windows itself does with a bare name is measured
in the test for its runner.
"""
import ast
import json
import ntpath
import os
import posixpath
import random
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from vaf.core import platform as platform_module
from vaf.core import python_start
from vaf.core.platform import Platform

ROOT = Path(__file__).resolve().parents[1]
SWITCH = "NoDefaultCurrentDirectoryInExePath"
posix_only = pytest.mark.skipif(os.name == "nt", reason="programs without an ending, and ~ in PATH")
windows_only = pytest.mark.skipif(os.name != "nt", reason="what Windows itself does")


# ── a pretended system ───────────────────────────────────────────────────────

def windows_abspath(path, cwd):
    """`os.path.abspath` as Windows answers it: GetFullPathNameW on the normalised path, which
    drops blanks and dots at the end, and refuses a path of blanks alone, where Python joins it
    to the current folder itself."""
    plain = ntpath.normpath(path)
    full = ntpath.normpath(ntpath.join(cwd, plain))
    if not plain.strip(" "):
        return full
    head, last = ntpath.split(full)
    return full if last.strip(" .") == last else ntpath.join(head, last.rstrip(" ."))


class PretendOs:
    """`os` for one module: the path rules, the separator, the environment and the current folder
    of ``name``, and ``files``, the only programs there are. The rest is the real `os`."""

    def __init__(self, name, environ, files=(), rooted_is_absolute=False, cwd="C:\\here"):
        rules = ntpath if name == "nt" else posixpath
        fold = str.lower if name == "nt" else str
        have = {fold(f) for f in files}
        self.name, self.environ = name, environ
        self.pathsep = ";" if name == "nt" else ":"
        self.defpath = ".;C:\\bin" if name == "nt" else "/bin:/usr/bin"
        self.access = lambda path, mode: fold(path) in have

        def isabs(path):
            if name == "nt" and rooted_is_absolute:        # Python before 3.13
                return ntpath.splitdrive(path)[1][:1] in ("\\", "/")
            if name == "nt":                               # and since
                return path[:2] in ("\\\\", "//") or path[1:3] in (":\\", ":/")
            return posixpath.isabs(path)
        self.path = types.SimpleNamespace(**{n: getattr(rules, n) for n in dir(rules)
                                             if not n.startswith("__")})
        self.path.isabs = isabs
        if name == "nt":
            self.getcwd = lambda: cwd
            self.path.abspath = lambda path: windows_abspath(path, cwd)
        self.path.exists = lambda path: fold(path) in have
        self.path.isdir = lambda path: False

    def __getattr__(self, name):
        return getattr(os, name)


def _pretend(monkeypatch, pretended):
    """`python_start` and `Platform` on the pretended system."""
    monkeypatch.setattr(python_start, "os", pretended)
    monkeypatch.setattr(platform_module, "os", pretended)


# ── PATH after the start ─────────────────────────────────────────────────────

_POSIX_PATHS = [
    ("/a:/b/:/c d:/a", "/a:/b/:/c d:/a"),
    ("", "/bin:/usr/bin"),
    (None, "/bin:/usr/bin"),
    (":", "/bin:/usr/bin"),
    (".:/usr/bin", "/usr/bin"),
    ("/usr/bin:", "/usr/bin"),
    ("/a::rel:./x:../y:/b", "/a:/b"),
    ("~/bin:/a:~", "/home/alice/bin:/a:/home/alice"),
    ("~bob/bin:~x:/a", "/a"),
    ("~+/bin:$HOME/bin:/a", "/a"),
]
_WINDOWS_PATHS = [
    (r"C:\a;D:/b/;C:\c d;C:\a", r"C:\a;D:/b/;C:\c d;C:\a"),
    (r"\\server\share\bin;//server/share/bin;\\server\share", r"\\server\share\bin;//server/share/bin;\\server\share"),
    (r".;C:\a", r"C:\a"),
    (r";C:\a;;rel;..\up;C:\b;", r"C:\a;C:\b"),
    (r"C:tools;\tools;/tools;C:\a", r"C:\a"),
    (r'"C:\a b";"rel";".";"";C:\c', r'"C:\a b";C:\c'),
    (r'"C:\a;b";C:\c', r'"C:\a;b";C:\c'),
    (r'"C:\a;.;C:\b";C:\c', r"C:\c"),
    (r'"C:\a;C:\b;.;rel', r'"C:\a;C:\b'),
    (r"~\bin;~;C:\a", r"C:\a"),
    ("", None),
    (".;", None),
    (None, None),
]


@pytest.mark.parametrize("system, rooted, value, kept",
                         [("posix", False, *case) for case in _POSIX_PATHS]
                         + [("nt", rooted, *case) for case in _WINDOWS_PATHS for rooted in (True, False)])
def test_path_keeps_its_absolute_parts(monkeypatch, system, rooted, value, kept):
    """As written and in order. MUTATIONS: keep the empty part; drop the ~ rule; judge a quoted
    part with its quotes; cut a quoted part at its `;`; take `\\tools`, which is on the current
    drive, for absolute; leave PATH out where nothing is left; do not set the variable - red."""
    environ = {"HOME": "/home/alice", **({} if value is None else {"PATH": value})}
    monkeypatch.setattr(python_start, "os", PretendOs(system, environ, rooted_is_absolute=rooted))
    python_start.programs_from_path_only()
    assert environ.get("PATH") == kept
    assert environ.get(SWITCH) == ("1" if system == "nt" else None)


def test_a_path_that_needs_nothing_is_not_written(monkeypatch):
    """MUTATION: always write it - red."""
    class Written(dict):
        def __setitem__(self, key, value):
            raise AssertionError(key)
    monkeypatch.setattr(python_start, "os", PretendOs("posix", Written(PATH="/usr/bin:/bin")))
    python_start.programs_from_path_only()


@posix_only
@pytest.mark.parametrize("home", [None, "", "rel", "/tmp/a:tools"])
def test_a_home_that_is_no_folder_stands_for_nothing(monkeypatch, home):
    """One with the separator in it would leave two parts behind, the second a relative one.
    MUTATIONS: write `~/bin` out with an empty home, as /bin; with a home that holds a `:` - red."""
    environ = {"PATH": "~/bin:/a", **({} if home is None else {"HOME": home})}
    monkeypatch.setattr(python_start, "os", PretendOs("posix", environ))
    python_start.programs_from_path_only()
    assert environ["PATH"] == "/a"


_AT_THE_END = '''\
import atexit, json, os
atexit.register(lambda: open({out!r}, "w").write(json.dumps(
    [os.environ.get("PATH"), os.environ.get({switch!r})])))
'''


@pytest.mark.parametrize("form", ["the package folder", "-m vaf.main", "-m vaf", "the console script"])
def test_every_start_form_cleans_path(tmp_path, form):
    """A real start per form, with a PATH whose parts are absolute, empty and relative; what
    it left in its environment is written at its end. MUTATIONS: drop the call in
    leave_start_folder (`-m vaf.main`; the two before and after it import main.py as well);
    drop the one in main.py (the console script) - red."""
    out = tmp_path / "environment.json"
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        _AT_THE_END.format(out=str(out), switch=SWITCH), encoding="utf-8")
    script = tmp_path / "vaf-script.py"
    script.write_text("import sys\nfrom vaf.main import main\nsys.exit(main())\n", encoding="utf-8")
    cmd = {"the package folder": [str(ROOT / "vaf")], "-m vaf.main": ["-m", "vaf.main"],
           "-m vaf": ["-m", "vaf"], "the console script": [str(script)]}[form]
    here = tmp_path / "a folder"
    here.mkdir()
    absolute = [str(tmp_path / "one"), *[p for p in os.environ.get("PATH", "").split(os.pathsep)
                                         if p and python_start.fixed_path(p)]]
    home = str(tmp_path / "home")
    done = subprocess.run(
        [sys.executable, *cmd, "--version"], cwd=here, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=180,
        env={**{k: v for k, v in os.environ.items() if k.upper() != SWITCH.upper()},
             "PATH": os.pathsep.join(["", absolute[0], "rel", ".", *absolute[1:], ""]),
             "PYTHONPATH": os.pathsep.join([str(hooks), str(ROOT)]), "VAF_SKIP_DEP_CHECK": "1",
             "HOME": home, "USERPROFILE": home, "XDG_CONFIG_HOME": home, "XDG_DATA_HOME": home,
             "XDG_CACHE_HOME": home, "XDG_STATE_HOME": home, "APPDATA": home, "LOCALAPPDATA": home})
    assert done.returncode == 0, (done.stdout + done.stderr)[-2000:]
    path, switch = json.loads(out.read_text(encoding="utf-8"))
    assert path.split(os.pathsep) == absolute
    assert switch == ("1" if os.name == "nt" else None)


def test_importing_vaf_leaves_the_hosts_environment_alone(tmp_path, monkeypatch):
    """MUTATION: call programs_from_path_only() in vaf/__init__.py - red."""
    monkeypatch.delenv(SWITCH, raising=False)
    probe = ("import os\n"
             f"before = os.environ['PATH'], os.environ.get({SWITCH!r})\n"
             "import vaf, vaf.core.platform, vaf.core.python_start, vaf.core.mcp_registry\n"
             "vaf.BaseTool\n"
             f"assert before == (os.environ['PATH'], os.environ.get({SWITCH!r}))\n")
    path = os.pathsep.join(["", ".", os.environ.get("PATH", "")])
    done = subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, capture_output=True, text=True,
                          env={**os.environ, "PATH": path, "PYTHONPATH": str(ROOT)}, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]


# ── Platform.which ───────────────────────────────────────────────────────────

@posix_only
@pytest.mark.parametrize("first", ["", ".", "rel"])
def test_a_program_of_the_current_folder_is_passed_over(tmp_path, monkeypatch, first):
    """Real files, no switch, as in a host program: the one behind is still found. MUTATIONS:
    answer with shutil.which; keep the empty part - red."""
    for folder in ("here", "here/rel", "real", "folder"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "tool").write_text("", encoding="utf-8")
        (tmp_path / folder / "tool").chmod(0o755)
    (tmp_path / "early" / "tool").mkdir(parents=True)       # a folder is no program
    monkeypatch.chdir(tmp_path / "here")
    real = str(tmp_path / "real")
    value = os.pathsep.join([first, str(tmp_path / "early"), real])
    for call in (lambda name: Platform.which(name, path=value), Platform.which):
        monkeypatch.setenv("PATH", value)
        assert call("tool") == os.path.join(real, "tool")
        assert call("no-such-tool") is None
        monkeypatch.setenv("PATH", first or ":")
    assert Platform.which("tool") is None
    monkeypatch.setenv("PATH", value)
    for name, found in (("./tool", None), ("rel/tool", None),
                        (os.path.join(real, "tool"), os.path.join(real, "tool"))):
        assert Platform.which(name) == found
    assert Platform.which("tool", path=str(tmp_path / "folder")) == str(tmp_path / "folder" / "tool")


@pytest.mark.parametrize("rooted", [True, False], ids=["to 3.12", "from 3.13"])
@pytest.mark.parametrize("given", [False, True], ids=["PATH", "path="])
def test_the_lookup_on_windows(monkeypatch, rooted, given):
    """MUTATIONS: ignore `path=`; take a name as written without its ending in PATHEXT; do not
    take the quotes off; look a full path up as written - red."""
    files = [r".\git.EXE", "git.EXE", r".\npx.CMD", r"rel\git.EXE", r"\tools\git.EXE",
             r"C:\tools\git.EXE", r"C:\node\npx", r"C:\node\npx.CMD", r"C:\node\npx.ps1",
             r"C:\q;r\quoted.EXE", r"C:\q;r\both.EXE", r"C:\tools\both.EXE", r"C:\tools\a.b.EXE"]

    def which(name, value):
        environ = {"PATH": r"C:\elsewhere" if given else value, "PATHEXT": ".COM;.EXE;.BAT;.CMD"}
        _pretend(monkeypatch, PretendOs("nt", environ, files, rooted))
        return Platform.which(name, path=value) if given else Platform.which(name)

    path = r'.;;rel;\tools;C:\node;"C:\q;r";C:\tools'
    for name, found in {
            "git": r"C:\tools\git.EXE", "git.EXE": r"C:\tools\git.EXE",
            "npx": r"C:\node\npx.CMD", "npx.ps1": None, "a.b": r"C:\tools\a.b.EXE",
            "quoted": r"C:\q;r\quoted.EXE", "both": r"C:\q;r\both.EXE",     # in PATH's order
            r".\git": None, r"rel\git.EXE": None, r"\tools\git": None, "C:git": None,
            # A full path, with and without its ending; the script without one is for a shell.
            r"C:\tools\git": r"C:\tools\git.EXE", r"C:\tools\git.EXE": r"C:\tools\git.EXE",
            r"C:\node\npx": r"C:\node\npx.CMD", r"C:\node\npx.ps1": None, r"C:\tools\no": None}.items():
        assert which(name, path) == found, name
    assert which("git", r"C:\node;rel") is None


def test_homebrews_folder_is_added_without_an_empty_part(monkeypatch):
    """The tray on macOS adds it to a PATH that may be missing. MUTATION: `folder:` and
    nothing behind it - red."""
    from vaf.core import service_stack
    monkeypatch.setattr(service_stack.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(service_stack.os.path, "isdir", lambda path: path == "/opt/homebrew/bin")
    for before, after in ((None, ["/opt/homebrew/bin"]), ("", ["/opt/homebrew/bin"]),
                          ("/usr/bin", ["/opt/homebrew/bin", "/usr/bin"])):
        monkeypatch.delenv("PATH") if before is None else monkeypatch.setenv("PATH", before)
        service_stack._ensure_macos_brew_path()
        assert os.environ["PATH"].split(os.pathsep) == after
        monkeypatch.setenv("PATH", "/usr/bin")


def _lookup_draws(count, seed):
    """PATH values of up to six parts and the files that exist, for `count` lookups."""
    draw = random.Random(seed)
    for _ in range(count):
        yield draw, [draw.randrange(9) for _ in range(draw.randrange(7))]


def _fuzz_posix(base: Path, count: int, seed: int) -> int:
    """The oracle: the standard library's own lookup in the absolute parts alone."""
    parts = [str(base / "one"), str(base / "a b"), str(base / "one") + "/", str(base / "none"),
             "", ".", "..", "rel", "./rel/"]
    names = ["tool", "other", "plain", "missing"]
    for folder in ("here", "here/rel", "one", "a b"):
        (base / folder).mkdir(parents=True, exist_ok=True)
    for folder, name in (("here", "tool"), ("here", "other"), ("here/rel", "tool"), (".", "other"),
                         ("one", "plain"), ("one", "other"), ("a b", "tool"), ("a b", "plain")):
        (base / folder / name).write_text("", encoding="utf-8")
        (base / folder / name).chmod(0o644 if (folder, name) == ("one", "plain") else 0o755)
    os.chdir(base / "here")
    before, wrong = os.environ.get("PATH"), 0
    try:
        for draw, picks in _lookup_draws(count, seed):
            chosen, name = [parts[i] for i in picks], draw.choice(names)
            value = ":".join(chosen)
            os.environ["PATH"] = value
            want = shutil.which(name, path=":".join(p for p in chosen if p.startswith("/")))
            wrong += Platform.which(name) != want or Platform.which(name, path=value) != want
            wrong += python_start.absolute_path_parts(value) != [p for p in chosen if p.startswith("/")]
    finally:
        os.environ["PATH"] = before or os.defpath
    return wrong


def _fuzz_windows(monkeypatch, count: int, seed: int) -> int:
    """The oracle: the first hit in the order of the absolute parts, then of PATHEXT."""
    absolute = [r"C:\one", r"C:\a b", r'"C:\q;r"', r"\\srv\share", "D:/x"]
    parts = absolute + ["", ".", "rel", r"\one"]
    endings, names = [".COM", ".EXE", ".BAT", ".CMD"], ["tool", "npx"]
    wrong = 0
    for draw, picks in _lookup_draws(count, seed):
        chosen, name = [parts[i] for i in picks], draw.choice(names)
        everywhere = [p.replace('"', "") for p in parts]
        files = [ntpath.join(folder, n + e) for folder in everywhere + ["."]
                 for n in names for e in endings + ["", ".ps1"] if draw.random() < 0.15]
        have = set(files)
        want = next((ntpath.join(folder, name + e) for folder in    # a quoted one in its place
                     (p.replace('"', "") for p in chosen if p in absolute) for e in endings
                     if ntpath.join(folder, name + e) in have), None)
        value = ";".join(chosen)
        environ = {"PATH": value, "PATHEXT": ";".join(endings)}
        _pretend(monkeypatch, PretendOs("nt", environ, files, draw.random() < 0.5))
        wrong += Platform.which(name) != want
    return wrong


@posix_only
def test_the_lookup_agrees_with_the_standard_library_on_absolute_parts(tmp_path, monkeypatch):
    """2,000 seeded draws of a PATH and a program. MUTATIONS: search the parts backwards; take
    a file that is not executable - red."""
    monkeypatch.chdir(tmp_path)
    assert _fuzz_posix(tmp_path, 2000, 797) == 0


def test_the_lookup_on_a_pretended_windows_finds_the_first_absolute_hit(monkeypatch):
    """MUTATIONS: PATHEXT before the folders; a quoted folder after the others - red."""
    assert _fuzz_windows(monkeypatch, 2000, 798) == 0


# ── what Windows does with a bare name ───────────────────────────────────────

@windows_only
def test_a_bare_name_does_not_run_the_program_of_the_current_folder(tmp_path, monkeypatch):
    """Copies of a program of Windows under the names VAF starts, in the current folder, and
    one that is on PATH as well. MUTATION: do not set the variable - red."""
    source = Path(os.environ["SystemRoot"]) / "System32" / "hostname.exe"
    if not source.exists():
        pytest.skip("no hostname.exe on this Windows")
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()

    def run(command, **kw):
        try:
            return subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=60, **kw).stdout
        except FileNotFoundError:
            return None
    for name in ("git.exe", "docker.exe", "nvidia-smi.exe", "vafprobe.exe"):
        shutil.copy(source, here / name)
    shutil.copy(source, there / "vafonpath.exe")
    planted = run([str(here / "git.exe")])
    assert planted
    monkeypatch.chdir(here)
    monkeypatch.setenv(SWITCH, "")
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(there), os.environ["PATH"]]))
    python_start.programs_from_path_only()
    for name in ("git", "docker", "nvidia-smi"):
        assert run([name]) != planted, name
        assert run(name, shell=True) != planted, name
    assert run(["vafprobe"]) is None and Platform.which("vafprobe") is None
    assert run(["vafonpath"]) == planted
    assert Platform.which("vafonpath").lower() == str(there / "vafonpath.exe").lower()


# ── the one lookup ───────────────────────────────────────────────────────────

def _lookups(source: str) -> list:
    """The lines that look a program up without `Platform.which`: `.which` of anything else,
    under whatever name `shutil` goes, `which` taken out of it, `getattr(x, "which")`, and
    distutils' `find_executable`.

    Not seen: a name put together at run time, and a `which` of VAF's own that is no method of
    `Platform`."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr == "which":
            found = not (isinstance(node.value, ast.Name) and node.value.id == "Platform")
        elif isinstance(node, ast.ImportFrom):
            names = {a.name for a in node.names}
            found = (node.module == "shutil" and names & {"which", "*"}) or "find_executable" in names
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            found = node.func.id == "getattr" and any(
                isinstance(a, ast.Constant) and a.value == "which" for a in node.args)
        else:
            found = isinstance(node, ast.Attribute) and node.attr == "find_executable"
        if found:
            lines.append(node.lineno)
    return sorted(lines)


@pytest.mark.parametrize("spelling", [
    "import shutil\nx = shutil.which('git')",
    "import shutil as sh\nx = sh.which('git', path=p)",
    "from shutil import which\nx = which('git')",
    "from shutil import which as find\nx = find('git')",
    "from shutil import *\nx = which('git')",
    "import shutil\nx = getattr(shutil, 'which')('git')",
    "import shutil\nfind = shutil.which",
    "from distutils.spawn import find_executable\nx = find_executable('git')",
])
def test_the_static_test_knows_the_spellings(spelling):
    """MUTATION: drop one of them from _lookups - red."""
    assert _lookups(spelling)
    assert _lookups("from vaf.core.platform import Platform\nx = Platform.which('git')") == []


def test_every_program_is_looked_up_through_platform_which():
    """There is no list of exceptions on purpose: a lookup past it has another answer on
    another Python. MUTATION: put `shutil.which("git")` back into git_runner.py - red."""
    lookup = next(node for node in ast.walk(ast.parse(
        (ROOT / "vaf/core/platform.py").read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef) and node.name == "which")
    hits, files = [], 0
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(("vaf/vendor/", "vaf/tools/coder_templates/")):
            continue
        files += 1
        for line in _lookups(path.read_text(encoding="utf-8")):
            if rel != "vaf/core/platform.py" or not lookup.lineno <= line <= lookup.end_lineno:
                hits.append(f"{rel}:{line}")
    assert files > 300
    assert hits == [], "ask Platform.which (vaf/core/platform.py): " + ", ".join(hits)
