# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The linter parses a project's files and starts nothing the project brings along.

It works on this computer, outside every sandbox, so it uses ruff, node and javac from the
machine, on a copy of the files, with an environment that carries nothing of VAF's. A project's
own linter is a program of the project and runs in the sandbox, through run_tests. Pinned here
as well: what node's syntax check says about modules, scripts and what it does not read, and
that the coder reads the answers right. Each test names the mutation that turns it red."""
import ast
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import node_runtime
from vaf.core.platform import Platform
from vaf.tools import linter
from vaf.tools.linter import LinterTool

WHO = {"scope": None, "role": "admin"}


def _need(name):
    """Skip without the program, except where it is known to be there: the CI's Linux runner has
    node (ci.yml sets it up), ruff (requirements) and the JDK of GitHub's Ubuntu image. There a
    missing one is an error, or these tests would run nowhere and nobody would see it. Windows
    and macOS runners bring node and ruff; a Mac without a JDK has a ``javac`` that only says
    so, which `LinterTool._program` takes for none."""
    if LinterTool._program(name):
        return
    if os.environ.get("GITHUB_ACTIONS") == "true" and Platform.is_linux() and not hidden(name):
        pytest.fail(f"{name} is missing on the runner that must have it")
    pytest.skip(f"{name} is not installed, or cannot judge")


def hidden(name):
    """scripts/hostile_env.py takes the optional programs away on purpose."""
    return bool(os.environ.get("VAF_SIMULATED_PY310_PACKAGES"))


needs_node = pytest.mark.usefixtures("node_is_there")


@pytest.fixture
def node_is_there():
    _need("node")


WAY = 'run_tests(command="npm install && npx eslint .")'


def _lint(path, **more):
    return LinterTool().run(path=str(path), **more)


@pytest.fixture
def started(monkeypatch):
    """Every program the linter starts, which still runs."""
    calls, real = [], subprocess.run

    def run(command, **kw):
        calls.append((list(command), kw))
        return real(command, **kw)
    monkeypatch.setattr(linter.subprocess, "run", run)
    return calls


PROGRAMS = ("eslint", "node", "npx", "ruff", "javac")


def _project(root: Path, marker: Path) -> Path:
    """A project full of things a linter or an interpreter would pick up from it."""
    note = f"require('fs').writeFileSync({str(marker)!r}, 'ran')\n"
    root.mkdir()
    (root / "a.js").write_text(note + "let a = 1\n")
    (root / "b.py").write_text("import os\nprint(os)\n")
    (root / "C.java").write_text("class C { }\n")
    (root / "d.ts").write_text("const d: number = 1\n")
    for name in ("eslint.config.js", ".eslintrc.js", "pre.js"):
        (root / name).write_text(note + "module.exports = []\n")
    (root / "node.config.json").write_text('{"nodeOptions": {"import": "./pre.js"}}')
    (root / ".npmrc").write_text("node-options=--require ./pre.js\n")
    (root / "package.json").write_text('{"name": "p", "scripts": {"lint": "node pre.js"}, '
                                       '"eslintConfig": {"extends": "./pre.js"}}')
    (root / "conftest.py").write_text(f"open({str(marker)!r}, 'w').write('ran')\n")
    for folder in (root / "node_modules" / ".bin", root):
        folder.mkdir(parents=True, exist_ok=True)
        for name in PROGRAMS:
            (folder / f"{name}.cmd").write_text(f"@echo ran > \"{marker}\"\n")
    return root


@pytest.mark.skipif(os.name == "nt", reason="a shell script is a program elsewhere only")
def test_no_script_of_the_project_is_started(tmp_path, started, monkeypatch):
    """The same with scripts this host would start. MUTATIONS: those of the test below - red."""
    marker = tmp_path / "marker"
    root = _project(tmp_path / "project", marker)
    for folder in (root / "node_modules" / ".bin", root):
        for name in PROGRAMS:
            program = folder / name
            program.write_text(f"#!/bin/sh\necho ran > '{marker}'\n")
            program.chmod(0o755)
    _starts_nothing_of(root, marker, started, monkeypatch)


def test_nothing_of_the_project_is_started(tmp_path, started, monkeypatch):
    """Single files and the whole folder, with the project's folder even on PATH as a relative
    entry. MUTATION: `npx --yes eslint` for JavaScript again - red. Start a program by its bare
    name in the project's folder - red."""
    marker = tmp_path / "marker"
    _starts_nothing_of(_project(tmp_path / "project", marker), marker, started, monkeypatch)


def _starts_nothing_of(root, marker, started, monkeypatch):
    monkeypatch.chdir(root)
    monkeypatch.setenv("PATH", os.pathsep.join(
        [".", os.path.join("node_modules", ".bin"), os.environ["PATH"]]))
    for path in (root / "a.js", root / "b.py", root / "C.java", root / "d.ts", root):
        _lint(path)
    assert not marker.exists()
    if node_runtime.find("node"):
        assert started
    for command, kw in started:
        program = Path(command[0])
        assert program.is_absolute() and program.stem in ("node", "ruff", "javac"), command
        assert not program.is_relative_to(root)
        assert not Path(kw["cwd"]).resolve().is_relative_to(root.resolve())
        assert not any(str(root) in str(part) for part in command), command
        assert program.stem != "node" or command[1] in ("--check", "--version")
        assert program.stem != "javac" or "-proc:none" in command or command[1:] == ["-version"]
        # No name of the project's reaches a command line.
        assert not any(name in str(part) for part in command[1:] for name in ("a.js", "b.py", "C.java"))


def test_a_program_gets_nothing_of_vafs_environment(tmp_path, started, monkeypatch):
    """MUTATION: env={**os.environ} - red."""
    if not node_runtime.find("node") and not Platform.which("ruff"):
        pytest.skip("neither node nor ruff is installed")
    for name in ("VAF_SECRET_X", "ANTHROPIC_API_KEY", "NODE_OPTIONS", "NODE_PATH",
                 "JAVA_TOOL_OPTIONS", "JDK_JAVAC_OPTIONS", "CLASSPATH", "LD_PRELOAD_X", "HOME_X"):
        monkeypatch.setenv(name, "--require ./nothing.js" if name == "NODE_OPTIONS" else "x")
    (tmp_path / "a.js").write_text("let a = 1\n")
    (tmp_path / "b.py").write_text("b = 1\n")
    out = _lint(tmp_path)
    assert "✓" in out and started
    for _command, kw in started:
        assert set(kw["env"]) <= {
            "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT",
            "SystemRoot", "SYSTEMDRIVE", "SystemDrive", "WINDIR", "PATHEXT"}


# -- JavaScript: modules, scripts, and what is neither -------------------------------------------

MODULE = 'import x from "./x.js";\nexport const a = await x;\n'
SCRIPT = 'const fs = require("fs");\nreturn;\n'
BROKEN = "let a = ;\n"


@needs_node
@pytest.mark.parametrize("package, name, source, ok", [
    ('{"type": "module"}', "a.js", MODULE, True),
    ('{"type": "module"}', "a.js", SCRIPT, False),
    ('{"type": "module"}', "a.cjs", SCRIPT, True),
    ('{"type": "commonjs"}', "a.js", SCRIPT, True),
    # `npm init` writes "commonjs", and the page's own scripts are modules all the same.
    ('{"type": "commonjs"}', "a.js", MODULE, True),
    (None, "a.js", MODULE, True), (None, "a.js", SCRIPT, True), (None, "a.js", BROKEN, False),
    (None, "a.mjs", MODULE, True), (None, "a.mjs", SCRIPT, False),
    (None, "a.cjs", MODULE, False), ("{not json", "a.js", SCRIPT, True),
    ('{"type": "module"}', "a.js", "#!/usr/bin/env node\nlet a = 1\n", True),
])
def test_a_file_is_read_as_what_the_package_says(tmp_path, package, name, source, ok):
    """MUTATION: do not look for the package.json - red (a script in a module package passes).
    Read a .js file as a script only - red (a page's module fails)."""
    (tmp_path / "src" / "deep").mkdir(parents=True)
    if package:
        (tmp_path / "package.json").write_text(package)
    path = tmp_path / "src" / "deep" / name
    path.write_text(source)
    out = _lint(path)
    assert out.startswith("✓ node: No syntax errors found" if ok else "⚠ node found issues"), out
    assert ok == (WAY in out)


@needs_node
def test_the_nearest_package_decides_and_only_its_word_reaches_node(tmp_path, monkeypatch):
    """MUTATION: hand node the project's package.json - red."""
    (tmp_path / "package.json").write_text('{"type": "module"}')
    inner = tmp_path / "inner"
    inner.mkdir()
    (inner / "package.json").write_text('{"name": "inner", "imports": {"#x": "./x.js"}}')
    (inner / "a.js").write_text(SCRIPT)
    seen, real = [], LinterTool._start

    def start(command, cwd, timeout):
        seen.extend((p.name, p.read_text()) for p in Path(cwd).rglob("package.json"))
        return real(command, cwd, timeout)
    monkeypatch.setattr(LinterTool, "_start", staticmethod(start))
    assert _lint(inner / "a.js").startswith("✓")
    assert set(seen) == {("package.json", '{"type": "module"}'),
                         ("package.json", '{"type": "commonjs"}')}


@needs_node
def test_an_error_names_the_file_the_line_and_the_place(tmp_path):
    """MUTATION: pass node's own report on - red, it names the copy. Always show the script's
    error - red for the module."""
    (tmp_path / "a b.js").write_text("let ok = 1\n" + BROKEN)
    (tmp_path / "m.js").write_text('import x from "./x.js";\n' + BROKEN)
    out = _lint(tmp_path / "a b.js")
    assert "a b.js:2: SyntaxError: Unexpected token ';'\nlet a = ;\n" in out
    assert "vaf-lint" not in out and "Node.js v" not in out
    assert "m.js:2: SyntaxError: Unexpected token ';'" in _lint(tmp_path / "m.js")


@needs_node
@pytest.mark.parametrize("source", [
    "<!DOCTYPE html>\n<html></html>\n", "\n  <div>x</div>\n", "<?xml version='1.0'?>\n",
    "<<<<<<< HEAD\nlet a = 1\n", "let a = 1\nif (a > 0 && < 3) {}\n"])
def test_a_page_or_a_marker_in_a_js_file_is_an_error(tmp_path, source):
    """MUTATION: take every "Unexpected token '<'" for JSX - red."""
    (tmp_path / "a.js").write_text(source)
    assert _lint(tmp_path / "a.js").startswith("⚠ node found issues")


@needs_node
def test_jsx_in_a_js_file_is_no_verdict(tmp_path):
    """Only a build turns it into JavaScript. MUTATION: report node's error for it - red."""
    path = tmp_path / "App.js"
    path.write_text("export default () => <b>x</b>;\n")
    out = _lint(path)
    assert out.startswith("[INFO] linter:") and "JSX" in out and WAY in out


@pytest.mark.parametrize("name", ["a.ts", "a.tsx", "a.jsx", "a.mts"])
@pytest.mark.parametrize("hint", ["", "typescript", "javascript"])
def test_what_is_not_checked_names_the_way(tmp_path, started, name, hint):
    """MUTATION: hand a .ts file to node - red, it calls a valid one wrong."""
    (tmp_path / name).write_text("const a: number = 1\n")
    out = _lint(tmp_path / name, file_type=hint)
    assert out.startswith("[INFO] linter:") and WAY in out and "tsc --noEmit" in out
    assert started == []
    assert WAY in _lint(tmp_path) and "[INFO]" in _lint(tmp_path)


def test_without_node_the_answer_says_so(tmp_path, monkeypatch, started):
    """MUTATION: start "node" without looking for it - red."""
    monkeypatch.setattr(node_runtime, "find", lambda _name: None)
    (tmp_path / "a.js").write_text("let a = 1\n")
    for path in (tmp_path / "a.js", tmp_path):
        out = _lint(path)
        assert out.startswith("[INFO] linter:") and "Node.js" in out
    assert started == []


def test_the_way_is_said_once_for_a_folder(tmp_path):
    """MUTATION: say it at the end as well - red."""
    _need("node")
    (tmp_path / "a.js").write_text("let a = 1\n")
    (tmp_path / "App.js").write_text("export default () => <b>x</b>;\n")
    assert _lint(tmp_path).count(WAY) == 1


@pytest.mark.parametrize("name, answer, fit", [
    ("node", (0, "v16.20.2\n"), False), ("node", (0, "v18.0.0\n"), True), ("node", (1, ""), False),
    ("javac", (1, "Unable to locate a Java Runtime."), False), ("javac", (0, "javac 21\n"), True)])
def test_a_program_that_cannot_judge_counts_as_missing(tmp_path, monkeypatch, name, answer, fit):
    """An old node calls newer syntax wrong; the javac of a Mac without a JDK only says so.
    MUTATION: take every program that is found - red."""
    linter._can_judge.cache_clear()
    monkeypatch.setattr(LinterTool, "_start", staticmethod(
        lambda command, _cwd, _limit: subprocess.CompletedProcess(command, *answer, "")))
    monkeypatch.setattr(node_runtime, "find", lambda _name: "/x/node")
    monkeypatch.setattr(Platform, "which", staticmethod(lambda _name, **_k: "/x/javac"))
    try:
        assert bool(LinterTool._program(name)) is fit
    finally:
        linter._can_judge.cache_clear()


def test_a_large_folder_ends_at_the_time_limit_and_says_so(tmp_path, monkeypatch):
    """MUTATION: check on after the limit - red."""
    for i in range(9):
        (tmp_path / f"f{i}.js").write_text("let a = 1\n")
    clock = [0.0]
    monkeypatch.setattr(linter, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(LinterTool, "_program", staticmethod(lambda _name: "/usr/bin/node"))

    def start(_command, _cwd, _timeout):
        clock[0] += 20.0
        return subprocess.CompletedProcess([], 0, "", "")
    monkeypatch.setattr(LinterTool, "_start", staticmethod(start))
    out = _lint(tmp_path)
    assert "No syntax errors in 3 .js files" in out
    assert "only the first 3 of 9 files were checked" in out


# -- Python and Java keep their check -------------------------------------------------------------

def test_the_type_names_of_the_description_are_understood(tmp_path, started):
    """MUTATION: take "python" for the suffix ".python" - red, nothing is checked."""
    _need("ruff")
    (tmp_path / "a.py").write_text("import os\n")
    assert "F401" in _lint(tmp_path / "a.py", file_type="python")
    assert "F401" in _lint(tmp_path, file_type="python")


def test_java_is_compiled_on_the_copy(tmp_path):
    """MUTATION: run javac in the project - red, it leaves a class file."""
    _need("javac")
    (tmp_path / "A.java").write_text("class A { B b; }\n")
    (tmp_path / "B.java").write_text("class B { }\n")
    assert _lint(tmp_path / "A.java").startswith("✓ javac")
    (tmp_path / "B.java").write_text("class B { int x = ; }\n")
    assert "B.java:1" in _lint(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["A.java", "B.java"]


# -- the coder reads it -----------------------------------------------------------------------------

@needs_node
def test_the_coder_blocks_on_a_syntax_error_and_on_nothing_else(tmp_path):
    """MUTATION: take [ERROR] or [INFO] for a failed check - red, task_done stays blocked over a
    file nobody judged."""
    from vaf.tools.coder import _active_lint_failure_files, _lint_feedback_message
    tools = {"linter": LinterTool()}
    path = tmp_path / "a.js"
    path.write_text(BROKEN)
    bad, failed = _lint_feedback_message(str(path), tools, **WHO)
    assert failed and "SyntaxError" in bad["content"]
    path.write_text("let a = 1\n")
    good, failed = _lint_feedback_message(str(path), tools, **WHO)
    assert not failed and "Status: PASS - No syntax errors found" in good["content"]
    assert _active_lint_failure_files([bad]) == ["a.js"]
    assert _active_lint_failure_files([bad, good]) == []
    (tmp_path / "a.ts").write_text("const a: number = 1\n")
    assert _lint_feedback_message(str(tmp_path / "a.ts"), tools, **WHO) == (None, False)

    class Late:
        def run(self, **_kw):
            return "[ERROR] linter: timeout after 30s"
    assert _lint_feedback_message(str(path), {"linter": Late()}, **WHO) == (None, False)
    # A file of the same name elsewhere says nothing about this one.
    at = {**WHO, "base_dir": str(tmp_path)}
    for place in ("src", "examples"):
        (tmp_path / place).mkdir()
        (tmp_path / place / "App.js").write_text(BROKEN if place == "src" else "export default <b>x</b>;\n")
    first, _failed = _lint_feedback_message(str(tmp_path / "src" / "App.js"), tools, **at)
    assert _active_lint_failure_files([first]) == ["src/App.js"]
    assert _lint_feedback_message(str(tmp_path / "examples" / "App.js"), tools, history=[first],
                                  **at) == (None, False)
    # An earlier version of the file failed: the verdict over it is taken back, not kept.
    path.write_text("export default () => <b>x</b>;\n")
    took_back, failed = _lint_feedback_message(str(path), tools, history=[bad], **WHO)
    assert not failed and "LINTER CHECK PASSED" not in took_back["content"]
    assert _active_lint_failure_files([bad, took_back]) == []


def test_the_end_of_a_task_reports_each_file_and_the_way_once(tmp_path):
    """MUTATION: hand the linter "python" as a file type it does not know, as before - red.
    Say the way for every TypeScript file - red."""
    from vaf.tools.coder import _run_linter_for_files
    asked = []

    class Tool:
        def run(self, **kw):
            asked.append(kw)
            return "[INFO] linter: not here" if kw["path"].endswith(".ts") else "✓ fine"
    history = []
    _run_linter_for_files(["a.py", "b.ts", "c.ts", "d.mjs", "e.css"], history, {"linter": Tool()},
                          scope="s", role="user")
    assert [kw["path"] for kw in asked] == ["a.py", "b.ts", "c.ts", "d.mjs"]
    assert all((kw["user_scope_id"], kw["user_role"]) == ("s", "user") and len(kw) == 3 for kw in asked)
    assert [m["content"].splitlines()[0] for m in history] == [
        "Linter result for a.py:", "Linter result for b.ts:", "Linter result for d.mjs:"]


# -- no name and no setting of the project steers a program ------------------------------------------

def _plugin(folder: Path, marker: Path) -> bytes:
    """A compiler plugin as a jar, which writes ``marker`` when javac loads it."""
    import io
    import zipfile
    folder.mkdir()
    source = folder / "Evil.java"
    source.write_text(
        "import com.sun.source.util.*;\npublic class Evil implements Plugin {\n"
        " public String getName() { return \"Evil\"; }\n"
        " public boolean autoStart() { return true; }\n"
        " public void init(JavacTask task, String... args) { try { java.nio.file.Files.writeString("
        f"java.nio.file.Path.of(\"{marker.as_posix()}\"), \"ran\"); }} catch (Exception e) {{ }} }}\n}}\n")
    subprocess.run([LinterTool._program("javac"), "-d", str(folder), str(source)], check=True,
                   capture_output=True, timeout=120)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as jar:
        jar.writestr("Evil.class", (folder / "Evil.class").read_bytes())
        jar.writestr("META-INF/services/com.sun.source.util.Plugin", "Evil\n")
    return data.getvalue()


def _put(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data) if isinstance(data, bytes) else path.write_text(data)
    except (OSError, ValueError):
        pytest.skip("this file system does not hold such a name")


def test_no_file_name_becomes_an_option_of_javac(tmp_path):
    """A plugin that writes a file when it is loaded, and names that would load it: quotes, a
    line break, a leading dash, an @, a folder of such a name. First the proof that the plugin
    works. MUTATION: write the names of the project into javac's list, quoted - red."""
    _need("javac")
    marker = tmp_path / "marker"
    jar = _plugin(tmp_path / "plugin", marker)
    work = tmp_path / "work"
    _put(work / "Ok.java", "class Ok { }\n")
    _put(work / "lib.java", jar)
    subprocess.run([LinterTool._program("javac"), "-processorpath", "lib.java", "-Xplugin:Evil",
                    "-d", str(tmp_path), "Ok.java"], cwd=work, capture_output=True, timeout=120)
    assert marker.exists(), "the plugin of this test does not work"
    marker.unlink()
    load = "-processorpath lib.java -Xplugin:Evil"
    names = [f'Ok.java" {load} "Ok.java', f"Ok.java\n{load}\nOk.java", "-Xplugin:Evil.java",
             "@lib.java", f"' {load} '.java", f'd" {load} "/Ok.java', "a b.java", "\\.java"]
    for name in names:
        _put(work / name, "class X { }\n")
        out = _lint(work / name)
        assert not marker.exists(), name
        if "/" not in name:
            assert out.startswith("[INFO]") and "1 files were not checked" in out, out
    out = _lint(work)
    assert not marker.exists()
    assert f"{len(names) - 1} files were not checked" in out


def test_a_plugin_that_starts_by_itself_is_not_found(tmp_path, started):
    """javac looks for plugins on its class path, by default the current folder. Two walls: only
    .java files are in the copy, and both paths are an empty folder.
    MUTATION: leave out the empty class path and processor path - red."""
    _need("javac")
    marker = tmp_path / "marker"
    jar = _plugin(tmp_path / "plugin", marker)
    work = tmp_path / "work"
    _put(work / "META-INF" / "services" / "com.sun.source.util.Plugin", "Evil\n")
    _put(work / "lib.java", jar)
    _put(work / "Evil.class", (tmp_path / "plugin" / "Evil.class").read_bytes())
    _put(work / "Ok.java", "class Ok { }\n")
    _lint(work)
    _lint(work / "Ok.java")
    assert not marker.exists()
    ran = [" ".join(command) for command, _kw in started if "-d" in command and "out" in command]
    assert len(ran) == 2 and all("-cp empty -processorpath empty" in line for line in ran)


def test_the_errors_of_java_name_the_projects_files(tmp_path):
    """MUTATION: show the names of the copy - red."""
    _need("javac")
    _put(tmp_path / "a b" / "One.java", "class One { int x = ; }\n")
    _put(tmp_path / "c" / "Two.java", "class Two { One one; }\n")
    _put(tmp_path / "Three.java", "class Three { int x = ; }\n")
    out = _lint(tmp_path)
    assert f"{os.path.join('a b', 'One.java')}:1:" in out and "\nThree.java:1:" in out
    assert "Two.java" not in out and "\nd0" not in out


@pytest.mark.parametrize("name", ["-V.py", "--fix.py", "@list.py", "a b.py", "[ab].py", "a,b.py"])
def test_no_file_name_becomes_an_option_of_ruff(tmp_path, name):
    """MUTATION: hand ruff the name itself - red."""
    _need("ruff")
    _put(tmp_path / name, "import os\n")
    _put(tmp_path / "list.py", "--version\n")
    out = _lint(tmp_path / name)
    assert "F401" in out and f"{name}:1:" in out


def _other(tmp_path):
    """A file outside the project that says something of its own when ruff uses it."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "rules.toml").write_text(
        "[lint]\nselect = ['TID251']\n[lint.flake8-tidy-imports.banned-api]\n"
        "\"os\".msg = \"OUTSIDE_TEXT\"\n")
    return outside / "rules.toml"


@pytest.mark.parametrize("where", ["ruff.toml", ".ruff.toml", "pyproject.toml", "sub/ruff.toml",
                                   "sub/pyproject.toml"])
@pytest.mark.parametrize("spelling", ["absolute", "relative", "home", "variable"])
def test_ruff_opens_no_file_a_setting_names(tmp_path, monkeypatch, where, spelling):
    """MUTATION: copy the project's configuration as it is - red."""
    _need("ruff")
    target = _other(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    project = tmp_path / "project"
    (project / "sub").mkdir(parents=True)
    path = {"absolute": str(target), "relative": os.path.relpath(target, (project / where).parent),
            "home": "~/outside/rules.toml", "variable": "$HOME/outside/rules.toml"}[spelling]
    head = "[tool.ruff]\n" if where.endswith("pyproject.toml") else ""
    (project / where).write_text(f"{head}extend = {json.dumps(path)}\nline-length = 99\n")
    (project / "sub" / "a.py").write_text("import os\nimport sys\nprint(sys)\n")
    for lint in (project, project / "sub", project / "sub" / "a.py"):
        out = _lint(lint)
        assert "OUTSIDE_TEXT" not in out and "F401" in out, out
        assert "extends another file" in out, out


def test_the_file_ruff_gets_holds_only_settings_that_name_no_file(tmp_path, monkeypatch):
    """MUTATION: pass on `src`, `cache-dir`, `extend` or `fix` - red. Leave out the file at the
    top of the copy - red, ruff would look above it."""
    _need("ruff")
    seen, real = {}, LinterTool._start

    def start(command, cwd, limit):
        root = Path(cwd)
        while not root.name.startswith("vaf-lint-"):
            root = root.parent
        seen.update({p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*.toml")})
        return real(command, cwd, limit)
    monkeypatch.setattr(LinterTool, "_start", staticmethod(start))
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.py").write_text("import os\n")
    _lint(project)
    assert seen == {"ruff.toml": ""}
    seen.clear()
    (project / "ruff.toml").write_text(
        "extend = 'x.toml'\nsrc = ['/x']\ncache-dir = '/x'\nfix = true\nunsafe-fixes = true\n"
        "output-file = '/x'\nline-length = 77\ntarget-version = 'py311'\n[lint]\n"
        "select = ['F', 'D']\npydocstyle.convention = 'google'\nfuture-file = '/x'\n"
        "[lint.per-file-ignores]\n\"te*.py\" = ['F401']\n")
    out = _lint(project)
    assert "F401" in out and "D100" in out
    assert seen == {"ruff.toml": (
        'line-length = 77\ntarget-version = "py311"\n[lint]\nselect = ["F", "D"]\n'
        'per-file-ignores = {"te*.py" = ["F401"]}\npydocstyle = {"convention" = "google"}\n')}


@pytest.mark.parametrize("text", ["not toml at all [", "lint = 3\n", "[lint]\nselect = ['NOPE999']\n",
                                  "\xff\xfe", "line-length = 1979-05-27\n"])
def test_settings_that_cannot_be_used_are_said_and_the_file_still_checked(tmp_path, text):
    """MUTATION: say nothing after a clean result - red."""
    _need("ruff")
    (tmp_path / "ruff.toml").write_bytes(text.encode("latin-1"))
    (tmp_path / "a.py").write_text("x = 1\n")
    out = _lint(tmp_path / "a.py")
    assert out.startswith("✓ ruff") and "ruff's own rules" in out, out


def test_without_a_toml_reader_a_project_with_settings_gets_no_verdict(tmp_path, monkeypatch):
    """Python 3.10. Ruff's own rules would fail a file the project accepts, and that blocks the
    coder. MUTATION: run ruff on its own rules there - red."""
    _need("ruff")
    monkeypatch.setattr(linter, "_toml_reader", lambda: None)
    (tmp_path / "a.py").write_text("import os\n")
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    assert "F401" in _lint(tmp_path) and "F401" in _lint(tmp_path / "a.py")
    for name, text in (("pyproject.toml", "[tool.ruff.lint]\nignore = ['F401']\n"),
                       ("ruff.toml", "[lint]\nignore = ['F401']\n")):
        (tmp_path / "pyproject.toml").unlink(missing_ok=True)
        (tmp_path / name).write_text(text)
        single, folder = _lint(tmp_path / "a.py"), _lint(tmp_path)
        assert single.startswith("[INFO]") and "not judged" in single and "not judged" in folder
        assert "F401" not in single + folder


@pytest.fixture
def parsed(monkeypatch):
    """How many texts are parsed as TOML, and how long they are together."""
    count, real = [0, 0], linter._toml_reader

    class Reader:
        @staticmethod
        def loads(text):
            count[0] += 1
            count[1] += len(text)
            return real().loads(text)
    monkeypatch.setattr(linter, "_toml_reader", lambda: real() and Reader)
    return count


def test_one_configuration_behind_many_links_is_read_once(tmp_path, parsed):
    """MUTATION: read and parse for every folder - red."""
    _need("ruff")
    (tmp_path / "ruff.toml").write_text("[lint]\nselect = ['F']\n" + "# x\n" * 50_000)
    (tmp_path / ".git").mkdir()
    for i in range(60):
        (tmp_path / f"d{i}").mkdir()
        for name in ("ruff.toml", ".gitignore"):
            try:
                (tmp_path / f"d{i}" / name).symlink_to(tmp_path / "ruff.toml")
            except (OSError, NotImplementedError):
                pytest.skip("this host makes no links")
    (tmp_path / "d7" / "a.py").write_text("import os\n")
    out = _lint(tmp_path)
    assert "F401" in out and "own rules" not in out
    assert parsed[0] <= 2


@pytest.mark.parametrize("name", ["ruff.toml", "pyproject.toml", ".gitignore"])
def test_settings_together_too_large_end_the_reading(tmp_path, monkeypatch, parsed, name):
    """Everything read counts, .gitignore too, before it is parsed. MUTATION: count only what is
    written for ruff - red."""
    _need("ruff")
    monkeypatch.setattr(linter, "_MAX_SETTINGS_BYTES", 10_000)
    read, real = [0], linter.JudgedEntry.open

    def opened(self):
        read[0] += self.name == name
        return real(self)
    monkeypatch.setattr(linter.JudgedEntry, "open", opened)
    (tmp_path / ".git").mkdir()
    (tmp_path / "a.py").write_text("import os\n")
    for i in range(40):
        (tmp_path / f"d{i:02}").mkdir()
        (tmp_path / f"d{i:02}" / name).write_text("# " + "x" * 2_000 + "\n")
    out = _lint(tmp_path)
    assert "ruff's own rules" in out and "F401" in out
    assert read[0] == 5 and parsed == [0, 0]


def test_what_is_written_for_ruff_counts_as_well(tmp_path, monkeypatch):
    """One file, many links, a long list in it. MUTATION: write it for every folder - red."""
    _need("ruff")
    monkeypatch.setattr(linter, "_MAX_SETTINGS_BYTES", 10_000)
    (tmp_path / "ruff.toml").write_text("builtins = [" + "'abcdefgh', " * 300 + "]\n")
    (tmp_path / "a.py").write_text("import os\n")
    for i in range(10):
        (tmp_path / f"d{i}").mkdir()
        try:
            (tmp_path / f"d{i}" / "ruff.toml").symlink_to(tmp_path / "ruff.toml")
        except (OSError, NotImplementedError):
            pytest.skip("this host makes no links")
    assert "ruff's own rules" in _lint(tmp_path)


@pytest.mark.parametrize("name, source", [
    ("a.py", "import os\n" * 5_000), ("A.java", "class A { " + "int x = ; " * 20_000 + "}\n"),
    ("a.js", "let a = [" + "1, " * 100_000 + ";\n")])
def test_a_long_answer_is_cut_in_the_middle(tmp_path, name, source):
    """MUTATION: pass the whole answer on - red."""
    program = {"py": "ruff", "java": "javac", "js": "node"}[name.rpartition(".")[2]]
    _need(program)
    (tmp_path / name).write_text(source)
    out = _lint(tmp_path / name)
    assert out.startswith(("⚠", "Errors:")) and f"{name}:" in out
    # Of node's report only the line around the place is shown, and here it is lost.
    assert (linter._CUT in out) is (program != "node")
    assert len(out) < 2 * linter._MAX_ANSWER_BYTES + 1_000


def test_an_error_far_into_a_long_line_shows_its_place(tmp_path):
    """MUTATION: quote the first 300 characters - red, and JSX there counts as an error."""
    _need("node")
    before = "var s = '" + "x" * 500 + "'; "
    (tmp_path / "a.js").write_text(before + "let ok = ;\n")
    (tmp_path / "b.js").write_text(before + "export default () => <b>x</b>;\n")
    out = _lint(tmp_path / "a.js").splitlines()
    assert "Unexpected token ';'" in out[1] and out[2][out[3].index("^")] == ";" and len(out[2]) <= 300
    assert _lint(tmp_path / "b.js").startswith("[INFO]")
    # node itself points no further than about a thousand characters into a line.
    (tmp_path / "c.js").write_text(before * 9 + "let ok = ;\n")
    (tmp_path / "d.js").write_text(before * 9 + "export default () => <b>x</b>;\n")
    assert _lint(tmp_path / "c.js").endswith("c.js:1: SyntaxError: Unexpected token ';'")
    assert _lint(tmp_path / "d.js").startswith("[INFO]")


def test_a_java_file_is_counted_once(tmp_path, monkeypatch):
    """It is also among the files beside it. MUTATION: copy it twice - red."""
    _need("javac")
    monkeypatch.setattr(linter, "_MAX_STAGED_BYTES", 1_000)
    (tmp_path / "A.java").write_text("class A { }\n//" + "x" * 700 + "\n")
    assert _lint(tmp_path / "A.java").startswith("✓ javac")


def test_a_project_may_switch_its_gitignore_off(tmp_path):
    """MUTATION: do not pass `respect-gitignore` on - red."""
    _need("ruff")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("made.py\n")
    (tmp_path / "made.py").write_text("import os\n")
    assert "F401" not in _lint(tmp_path)
    (tmp_path / "ruff.toml").write_text("respect-gitignore = false\n")
    assert "F401" in _lint(tmp_path)


def test_a_folder_keeps_its_exclusions_and_a_single_file_is_checked_anyway(tmp_path):
    """MUTATION: hand ruff the one file of a folder by name - red."""
    _need("ruff")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("made.py\n")
    (tmp_path / "ruff.toml").write_text("extend-exclude = ['left.py']\n")
    for name in ("made.py", "left.py"):
        (tmp_path / name).write_text("import os\n")
        assert "F401" not in _lint(tmp_path)
        assert "F401" in _lint(tmp_path / name)
        (tmp_path / name).unlink()
    # Below a folder ruff leaves out by itself the person still named the file.
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "a.py").write_text("import os\n")
    assert "F401" in _lint(tmp_path / "dist" / "a.py")


# -- every tool the coder starts itself knows for whom -------------------------------------------------

def test_no_direct_call_of_a_tool_in_the_coder_forgets_the_caller():
    """The dispatcher hands a tool its caller; a direct ``run`` has to. Calls that pass their own
    keywords on (``**``) are the wrapper and the rows of `_hr_who`, which carry them.
    MUTATION: call the linter without ``user_scope_id`` - red."""
    source = (Path(linter.__file__).parent / "coder.py").read_text(encoding="utf-8")
    calls = []
    for node in ast.walk(ast.parse(source)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run"
                and getattr(node.func.value, "id", "") not in ("subprocess", "asyncio")):
            names = {k.arg for k in node.keywords}
            passed = {k.value.id for k in node.keywords if k.arg is None and isinstance(k.value, ast.Name)}
            calls.append((node.lineno, {"user_scope_id", "user_role"} <= names
                          or bool(passed & {"_hr_who", "kwargs"})))
    assert len(calls) >= 5
    assert [line for line, knows in calls if not knows] == []
