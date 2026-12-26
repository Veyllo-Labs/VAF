# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Linter Tool

Checks code files for syntax errors and linting issues, and runs nothing of the project it
checks: Python (ruff), JavaScript (node, syntax only), Java (javac).
"""

import json
import os
import re
import subprocess
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from vaf.core.office_package import read_at_most
from vaf.core.path_jail import JudgedEntry, PathEscape
from vaf.core.work_folder import declared_work_folder
from vaf.tools.base import BaseTool
from vaf.core.platform import Platform


# Folders ruff leaves out by itself, so nobody copies them for it first.
_LINT_SKIP = frozenset({
    ".bzr", ".direnv", ".eggs", ".git", ".git-rewrite", ".hg", ".ipynb_checkpoints",
    ".mypy_cache", ".nox", ".pants.d", ".pyenv", ".pytest_cache", ".pytype", ".ruff_cache",
    ".svn", ".tox", ".venv", ".vscode", "__pypackages__", "_build", "buck-out", "build", "dist",
    "node_modules", "site-packages", "venv"})
# In the order ruff prefers them where one folder has several.
_RUFF_CONFIGS = (".ruff.toml", "ruff.toml", "pyproject.toml")
# The settings of a project that ruff gets, in a file written here: which rules, and how they
# judge. None names a file or folder to open. What does stays out: `extend` reads another
# configuration, `src` and `cache-dir` look at and write into folders, `fix` changes the copy
# and calls the original clean. A setting ruff learns later is passed on once it is listed.
_RUFF_TOP = ("line-length", "indent-width", "target-version", "preview", "builtins")
_RUFF_WHICH_FILES = ("exclude", "extend-exclude", "respect-gitignore")
_RUFF_LINT = (
    "select", "extend-select", "ignore", "extend-ignore", "per-file-ignores",
    "extend-per-file-ignores", "preview", "explicit-preview-rules", "external", "task-tags",
    "dummy-variable-rgx", "allowed-confusables", "typing-modules", "logger-objects",
    "flake8-annotations", "flake8-bandit", "flake8-boolean-trap", "flake8-bugbear",
    "flake8-builtins", "flake8-comprehensions", "flake8-copyright", "flake8-errmsg",
    "flake8-gettext", "flake8-implicit-str-concat", "flake8-import-conventions",
    "flake8-pytest-style", "flake8-quotes", "flake8-self", "flake8-tidy-imports",
    "flake8-type-checking", "flake8-unused-arguments", "isort", "mccabe", "pep8-naming",
    "pycodestyle", "pydoclint", "pydocstyle", "pyflakes", "pylint", "pyupgrade", "ruff")
_MAX_CONFIG_BYTES = 256 * 1024
# Everything read as settings of one project, .gitignore included, and once more what is written
# for ruff from it. Reading TOML happens in this process, where no time limit applies, and a
# quarter of a megabyte can take a third of a second.
_MAX_SETTINGS_BYTES = 2 * 1024 * 1024
_OWN_RULES_NOTE = ("The project's ruff configuration could not be used here; these are ruff's "
                   "own rules.")
_EXTEND_NOTE = ("The project's ruff configuration extends another file. That file is not used "
                "here, so its rules are missing.")
_NO_READER_NOTE = ("the Python files are not judged: the project has ruff settings, and this "
                   "Python cannot read them (it needs version 3.11 or the package tomli).")
# A name javac may get: nothing in it can end an entry of its file list or start an option.
_PLAIN_JAVA_NAME = re.compile(r"[A-Za-z0-9_$][A-Za-z0-9_$.\-]*\.java")
_MAX_STAGED_BYTES = 50 * 1024 * 1024
# Of what a program says, the beginning and the end. javac quotes the whole line for every error
# in it: one line of two megabytes made 200 MB.
_MAX_ANSWER_BYTES = 40_000
_CUT = "... (the middle of this answer is left out) ..."
# What JavaScript only becomes after a build: node parses none of it. Measured with 18 to 26:
# `node --check` calls a valid .ts file wrong and refuses the other two.
_NOT_PARSED = (".ts", ".tsx", ".jsx", ".mts", ".cts")
_WAY_TO_OWN_RULES = (
    "The project's own linter or type checker runs in the sandbox, not here: "
    "run_tests(command=\"npm install && npx eslint .\") or "
    "run_tests(command=\"npm install && npx tsc --noEmit\").")
# What node says to code that is a module when it reads it as a script.
_MODULE_SYNTAX = re.compile(r"outside a module|'export'|import\.meta|await is only valid")
_TOO_MUCH = (f"more than {_MAX_STAGED_BYTES // (1024 * 1024)} MB to check; name a smaller folder")
# The names a model writes for a type, and the tool's own description offers.
_TYPE_NAMES = {"python": ".py", "javascript": ".js", "java": ".java", "typescript": ".ts"}


@lru_cache(maxsize=16)
def _can_judge(name: str, program: str) -> bool:
    """Whether the program found can do the job, asked once per process: a node before 18 calls
    newer syntax wrong, and the ``javac`` a Mac has without a JDK only says that there is none.
    Raises when it could not be asked, which is not remembered."""
    if name == 'ruff':
        return True
    proc = LinterTool._start([program, "--version" if name == 'node' else "-version"],
                             Path(program).parent, 20)
    if name != 'node':
        return proc.returncode == 0
    major = re.match(r"v(\d+)\.", proc.stdout)
    return proc.returncode == 0 and bool(major) and int(major[1]) >= 18


def _told(answer) -> str:
    """What a program wrote into the open file ``answer``, at most `_MAX_ANSWER_BYTES`: six
    tenths from its beginning and the rest from its end."""
    size = answer.seek(0, os.SEEK_END)
    head = size if size <= _MAX_ANSWER_BYTES else _MAX_ANSWER_BYTES * 6 // 10
    answer.seek(0)
    text = answer.read(head).decode("utf-8", errors="replace")
    if head < size:
        answer.seek(size - (_MAX_ANSWER_BYTES - head))
        text += f"\n{_CUT}\n" + answer.read().decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n")


def _is_jsx(error: str) -> bool:
    """Whether node's complaint is about a tag: a "<" at the caret with a letter or ">" after it.
    A comparison without its left side has neither."""
    lines = error.split("\n")
    if "Unexpected token '<'" not in lines[0]:
        return False
    if len(lines) < 3:                      # the place is lost: the line was too long to quote
        return True
    return bool(re.match(r"<(?:>|[A-Za-z])", lines[1][max(lines[2].find("^"), 0):]))


def _toml(value: Any) -> str:
    """A plain value as TOML on one line; ValueError for anything else."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and "\x7f" not in value:
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_toml(str(k))} = {_toml(v)}" for k, v in value.items()) + "}"
    raise ValueError("not a plain value")


def _toml_reader():
    """The standard library's TOML reader (Python 3.11 and later), the package it came from
    where that is installed, or None."""
    try:
        import tomllib
        return tomllib
    except ModuleNotFoundError:
        try:
            import tomli
            return tomli
        except ModuleNotFoundError:
            return None


class _NoVerdict(Exception):
    """The files cannot be judged fairly here; the text says why."""


def _ruff_settings(files: Dict[str, bytes], *, which_files: bool) -> Tuple[Optional[bytes], str]:
    """One folder's configuration files as the one ruff is given: (its text or None for none, a
    sentence for the person or ""). Read here and written anew from the settings listed above,
    so nothing in it can name a file for ruff to open. `_NoVerdict` where nothing can read them:
    ruff's own rules would call a file wrong that the project accepts."""
    name = next((n for n in _RUFF_CONFIGS if n in files), "")
    reader = _toml_reader()
    if reader is None:
        if name == "pyproject.toml" and b"ruff" not in files[name]:
            return None, ""
        raise _NoVerdict(_NO_READER_NOTE)
    try:
        project = reader.loads(files.get("pyproject.toml", b"").decode("utf-8"))
        own = reader.loads(files[name].decode("utf-8")) if name != "pyproject.toml" else (
            project.get("tool") or {}).get("ruff")
        if own is None:                     # a pyproject.toml without a word for ruff
            return None, ""
        rules = own.get("lint") or {}
        lines = [f"{key} = {_toml(own[key])}" for key in
                 (*_RUFF_TOP, *(_RUFF_WHICH_FILES if which_files else ())) if key in own]
        needs = re.search(r">=\s*3\.(\d+)", str((project.get("project") or {}).get("requires-python")))
        if "target-version" not in own and needs and 7 <= int(needs[1]) <= 14:
            lines.append(f'target-version = "py3{needs[1]}"')
        lines.append("[lint]")
        # The rules may also stand outside [lint], as they did in older versions.
        lines += [f"{key} = {_toml(rules[key] if key in rules else own[key])}"
                  for key in _RUFF_LINT if key in rules or (key in own and key not in _RUFF_TOP)]
        return ("\n".join(lines) + "\n").encode("utf-8"), _EXTEND_NOTE if "extend" in own else ""
    except (ValueError, AttributeError, TypeError, RecursionError):
        return b"", _OWN_RULES_NOTE         # not TOML, or not shaped like settings


class LinterTool(BaseTool):
    name = "linter"
    category    = "code"
    permission_level = "read"
    identity_kwargs = ("user_scope_id", "user_role")
    # NOTHING HERE STARTS A PROGRAM, A PLUGIN OR A CONFIGURATION THAT IS CODE FROM THE PROJECT,
    # AND NOTHING FETCHES ONE. `file_access` confines this process and no program it starts, so
    # a linter let loose in a project would run on this computer, outside every sandbox, what
    # that project brings along. ESLint is built that way (its configuration is a program, its
    # rules are packages), so it has no place here: it runs in the sandbox, through run_tests.
    #
    # What is left parses: ruff has no plugins and its configuration is data, `node --check`
    # reads the file and the module type of the package.json beside it and runs neither
    # (measured with 18 to 26), javac runs annotation processors only without `-proc:none`.
    # No name from the project reaches a command line: ruff gets the folder of the copy, node a
    # name given here, javac a list of plain names only.
    # Each works on a copy of the files, judged and read here (`walk_allowed`), which also keeps
    # caches and class files out of the project, and gets the environment of a process that
    # parses foreign bytes (`allowlist_env`): no key of VAF's, and no NODE_OPTIONS,
    # JAVA_TOOL_OPTIONS or the like, which name code to load.
    file_access = "read"
    side_effect_class = "none"
    description = (
        "Check code files for syntax errors and linting issues: Python (ruff), JavaScript "
        "(.js, .mjs, .cjs: syntax only) and Java (javac). Returns detailed error messages that "
        "can be used to fix issues. Runs nothing of the project: its own linter, such as "
        "ESLint, and TypeScript checks run in the sandbox with run_tests."
    )
    coder_only = True  # Only available to coding agent

    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Path to file or directory to lint (relative to project root or absolute)"
            },
            "file_type": {
                "type": "string",
                "description": "Optional: File type hint (python, javascript, java). Auto-detected if not provided."
            }
        },
        "required": ["path"]
    }

    # name -> the program, its arguments, the files it judges, what else it reads with them
    # (a stub or a notebook ruff checks too), and how to get it
    LINTERS = {
        'ruff': {
            'command': ['ruff', 'check', '--no-cache', '--output-format=concise'],
            'types': ('.py',),
            'reads': ('.pyi', '.ipynb'),
            'missing': "ruff is not installed. Install: pip install ruff",
        },
        'node': {
            'command': ['node', '--check'],
            'types': ('.js', '.mjs', '.cjs'),
            'reads': (),
            'missing': "checking JavaScript needs Node.js 18 or later. Install: "
                       "https://nodejs.org/ or use your system package manager",
        },
        'javac': {
            'command': ['javac', '-Xlint:all', '-proc:none', '-implicit:none'],
            'types': ('.java',),
            'reads': (),
            'missing': "checking Java needs the Java compiler (javac). Install a JDK from: "
                       "https://adoptium.net/",
        },
    }

    @classmethod
    def _linter_for(cls, ext: str) -> Optional[str]:
        """The name of the linter for a suffix, or None."""
        return next((name for name, row in cls.LINTERS.items() if ext in row['types']), None)

    @staticmethod
    def _program(name: str) -> Optional[str]:
        """The absolute path of a program that can judge, or None. Node also where VAF's
        installers put one."""
        if name == 'node':
            from vaf.core.node_runtime import find
            program = find(name)
        else:
            program = Platform.which(name)
        try:
            return program if program and _can_judge(name, program) else None
        except (OSError, subprocess.SubprocessError):
            return None

    def run(self, **kwargs) -> str:
        path = kwargs.get('path', '').strip()
        file_type_hint = kwargs.get('file_type', '').strip().lower()

        if not path:
            return "[ERROR] linter: missing path parameter"

        # Resolve path (can be relative or absolute)
        if os.path.isabs(path):
            target_path = Path(path)
        else:
            # Relative to the folder this turn works in
            target_path = Path(declared_work_folder(), path).resolve()

        # The shared rule on the RESOLVED path, asked before existence is probed so a refusal
        # cannot double as an existence oracle.
        from vaf.tools.filesystem import is_safe_path
        _safe, _resolved = is_safe_path(str(target_path), read_only=True)
        if not _safe:
            return f"[ERROR] {_resolved}"
        target_path = Path(_resolved)
        if not target_path.exists():
            return f"[ERROR] linter: path does not exist: {path}"

        # Detect file type
        if file_type_hint:
            # Use hint if provided
            ext = _TYPE_NAMES.get(file_type_hint, "." + file_type_hint.lstrip("."))
        else:
            # Auto-detect from extension
            ext = target_path.suffix.lower() if target_path.is_file() else None

        # A name for a type says nothing about the module kinds: the file's own suffix does.
        own = target_path.suffix.lower()
        name = self._linter_for(ext or "")
        if name and self._linter_for(own) == name:
            ext = own
        if target_path.is_dir():
            # For directories, find the files with known extensions, or with the one named
            return self._lint_directory(target_path, only=name)
        if ext in _NOT_PARSED or own in _NOT_PARSED:
            return f"[INFO] linter: {own or ext} files are not checked here. {_WAY_TO_OWN_RULES}"
        if not name:
            return f"[INFO] linter: No linter configured for file type: {ext or 'unknown'}"
        if not self._program(name):
            return f"[INFO] linter: {self.LINTERS[name]['missing']}"

        folder = target_path.parent
        try:
            from vaf.tools.filesystem import list_allowed, walk_allowed
            chosen = [entry for _here, _dirs, files in walk_allowed(str(target_path))
                      for entry in files]
            extra = []
            if name == 'javac':
                # javac looks for the classes a file uses beside it.
                extra = list_allowed(str(folder), wanted=lambda n: n.endswith('.java'))[1]
            code, found, trouble, _count = self._check(name, folder, chosen, extra, timeout=30,
                                                       kind=ext)
            if code == 0:
                more = [_WAY_TO_OWN_RULES] if name == 'node' else []
                return "\n".join([f"✓ {name}: {self._clean(name)}", *filter(None, [trouble]), *more])
            if code is None:
                return f"[INFO] linter: {trouble}"
            output_lines = []
            if found:
                output_lines += [f"⚠ {name} found issues:", found]
            if trouble:
                output_lines += ["Errors:", trouble]
            return "\n".join(output_lines) or f"⚠ {name}: Check failed (exit code {code})"

        except subprocess.TimeoutExpired:
            return "[ERROR] linter: timeout after 30s"
        except PathEscape as e:
            return f"[ERROR] {e}"
        except Exception as e:
            return f"[ERROR] linter: {e}"

    @staticmethod
    def _clean(name: str) -> str:
        return "No syntax errors found" if name == 'node' else "No issues found"

    def _check(self, name: str, folder: Path, chosen: List[JudgedEntry],
               extra: List[JudgedEntry] = (), *, timeout: int, kind: str = ""
               ) -> Tuple[Optional[int], str, str, int]:
        """Run one linter over the judged files ``chosen`` in ``folder``: (exit code, what it
        found, its own trouble, how many files it judged). Code None: it could not tell, and
        the trouble says why. ``kind`` is the suffix a single file is read as."""
        program = self._program(name)
        if not program:
            return None, "", self.LINTERS[name]['missing'], 0
        command = [program, *self.LINTERS[name]['command'][1:]]
        with tempfile.TemporaryDirectory(prefix="vaf-lint-") as scratch:
            scratch = Path(os.path.realpath(scratch))
            if name == 'node':
                return self._check_javascript(command, scratch, folder, chosen, timeout, kind)
            if name == 'javac':
                return self._check_java(command, scratch, folder, chosen, extra, timeout)
            # Always the folder, never a name: explicit names are read as options, lists and
            # patterns by one version or system or another.
            try:
                cwd, note = self._staged(scratch, folder, chosen, extra, single=bool(kind))
            except _NoVerdict as why:
                return None, "", str(why), len(chosen)
            proc = self._start(command + ["."], cwd, timeout)
            trouble = "\n".join(filter(None, [note, proc.stderr.replace(f"{scratch}{os.sep}", "")]))
            if proc.returncode == 2:
                # ruff could not use what was passed on (a rule it does not know).
                proc = self._start(command + ["--isolated", "."], cwd, timeout)
                trouble = _OWN_RULES_NOTE
            return proc.returncode, proc.stdout, trouble, len(chosen)

    def _check_java(self, command: List[str], scratch: Path, folder: Path,
                    chosen: List[JudgedEntry], extra: List[JudgedEntry], timeout: int
                    ) -> Tuple[Optional[int], str, str, int]:
        """javac over copies in folders of its own naming. The class in a file needs the file's
        name, so that stays; a file whose name is more than letters, digits, ``_``, ``$``, ``.``
        and ``-`` is counted and left out. Class path and processor path are an empty folder:
        without them javac takes what lies in the current one."""
        named = [e for e in chosen if _PLAIN_JAVA_NAME.fullmatch(e.name)]
        places: Dict[str, str] = {}
        (scratch / "empty").mkdir()
        (scratch / "out").mkdir()
        listed, total = [], 0
        seen = {e.path for e in named}
        beside = [e for e in extra if _PLAIN_JAVA_NAME.fullmatch(e.name) and e.path not in seen]
        for entry in [*named, *beside]:
            place = places.setdefault(os.path.dirname(entry.path), f"d{len(places)}")
            try:
                with entry.open() as fh:
                    data = read_at_most(fh, _MAX_STAGED_BYTES)
            except (OSError, PathEscape):
                continue
            total += len(data)
            if total > _MAX_STAGED_BYTES:
                raise ValueError(_TOO_MUCH)
            (scratch / place).mkdir(exist_ok=True)
            (scratch / place / entry.name).write_bytes(data)
            if entry.path in seen:
                listed.append(f"{place}/{entry.name}")
        trouble = ""
        if len(named) < len(chosen):
            trouble = (f"{len(chosen) - len(named)} files were not checked: javac takes only names of "
                       "letters, digits, _, $, . and - here.")
        if not listed:
            return None, "", trouble or "the files could not be read", len(chosen)
        # A list file, because a command line ends after 32767 characters on Windows.
        (scratch / "sources").write_text("\n".join(listed), encoding="ascii")
        proc = self._start(command + ["-d", "out", "-cp", "empty", "-processorpath", "empty",
                                      "-sourcepath", "d0", "@sources"], scratch, timeout)
        names = {place: os.path.relpath(real, folder) for real, place in places.items()}

        def _shown(text: str) -> str:
            return re.sub(r"(?m)^(d\d+)[/\\]", lambda m: "" if names.get(m[1], ".") == "."
                          else names[m[1]] + os.sep, text)
        return (proc.returncode, _shown(proc.stdout),
                "\n".join(filter(None, [_shown(proc.stderr), trouble])), len(chosen))

    def _check_javascript(self, command: List[str], scratch: Path, folder: Path,
                          chosen: List[JudgedEntry], timeout: int, kind: str
                          ) -> Tuple[Optional[int], str, str, int]:
        """`node --check` over a copy of each file, one after the other: node takes one per
        start, about 35 ms, so a large folder ends at the time limit and the count says so.

        A .js file is a module where the nearest package.json says ``"type": "module"``, as node
        reads it. Elsewhere it may be either: a page loads modules with no package.json in
        sight, or with the "commonjs" that `npm init` writes. So it is read as a script and, if
        that fails, as a module. Only that one word of the package.json reaches node. JSX in a
        .js file, which only a build turns into JavaScript, is no syntax error here."""
        ends = time.monotonic() + timeout
        for mode, word in (("module", "module"), ("script", "commonjs")):
            (scratch / mode).mkdir()
            (scratch / mode / "package.json").write_text(json.dumps({"type": word}),
                                                         encoding="utf-8")
        types: Dict[str, bool] = {}
        found, unread, done = [], [], 0
        for entry in chosen:
            left = ends - time.monotonic()
            if left <= 0:
                break
            shown = os.path.relpath(entry.path, folder)
            suffix = kind or Path(entry.name).suffix.lower()
            suffix = suffix if suffix in self.LINTERS['node']['types'] else ".js"
            if suffix == ".js":
                modes = (("module",) if self._is_module(Path(entry.path).parent, types)
                         else ("script", "module"))
            else:
                modes = ("module",) if suffix == ".mjs" else ("script",)
            try:
                with entry.open() as fh:
                    source = read_at_most(fh, _MAX_STAGED_BYTES)
            except (OSError, PathEscape):
                continue
            if len(source) > _MAX_STAGED_BYTES:
                continue
            errors = []
            for mode in modes:
                copy = scratch / mode / f"file{suffix}"
                copy.write_bytes(source)
                proc = self._start(command + [str(copy)], scratch,
                                   max(10.0, ends - time.monotonic()))
                if proc.returncode == 0:
                    errors = []
                    break
                errors.append(self._syntax_error(proc.stderr, shown))
            done += 1
            text = source.lstrip(b"\xef\xbb\xbf \t\r\n")
            if not errors:
                continue
            # The script's error, unless it only says that this is a module.
            error = errors[-1] if errors[0] and _MODULE_SYNTAX.search(errors[0]) else errors[0]
            # A tag where a value belongs is JSX. A file that begins with one is a page.
            if not error or (_is_jsx(error) and not text.startswith(b"<")):
                unread.append(shown)
            else:
                found.append(error)
        if not done and chosen:
            return None, "", "the files could not be read", 0
        trouble = ""
        if unread:
            trouble = (f"Not checked: {', '.join(unread[:5])}{' ...' if len(unread) > 5 else ''}. "
                       f"node reads plain JavaScript only, no JSX. {_WAY_TO_OWN_RULES}")
        if not found and len(unread) == done:
            return None, "", trouble, done
        return (1 if found else 0), "\n\n".join(found), trouble, done

    @staticmethod
    def _is_module(folder: Path, known: Dict[str, bool]) -> bool:
        """Whether the nearest package.json at or above ``folder`` says "type": "module"."""
        from vaf.tools.filesystem import open_allowed
        asked, answer = [], False
        for parent in [folder, *folder.parents]:
            if str(parent) in known:
                answer = known[str(parent)]
                break
            asked.append(str(parent))
            try:
                with open_allowed(str(parent / "package.json")) as fh:
                    package = json.loads(fh.read(1_000_000))
            except OSError:
                continue
            except PathEscape:              # none there, or not this caller's to read
                continue
            except ValueError:              # not JSON: it says nothing about its files
                break
            answer = isinstance(package, dict) and package.get("type") == "module"
            break
        known.update(dict.fromkeys(asked, answer))
        return answer

    @staticmethod
    def _syntax_error(stderr: str, shown: str) -> str:
        """node's report as "file:line: SyntaxError: ..." with the line it points at, or "" when
        it reports something else than a syntax error."""
        lines = [line.rstrip() for line in (stderr or "").splitlines()]
        at = next((i for i, line in enumerate(lines) if line.startswith("SyntaxError:")), None)
        if at is None:
            return ""
        where = next((i for i, line in enumerate(lines[:at]) if re.search(r"file\.\w+:\d+$", line)), None)
        if where is None:
            return f"{shown}: {lines[at]}"
        head = f"{shown}:{lines[where].rsplit(':', 1)[1]}: {lines[at]}"
        quoted = [line for line in lines[where + 1:at] if line.strip()]
        caret = quoted[-1].find("^") if len(quoted) > 1 else -1
        if caret < 0 or _CUT in quoted:
            return head
        start = max(caret - 100, 0)         # a long line is shown around the place
        return "\n".join([head, quoted[0][start:start + 300], " " * (caret - start) + "^"])

    @staticmethod
    def _staged(scratch: Path, folder: Path, entries: List[JudgedEntry],
                configs: List[JudgedEntry], *, single: bool) -> Tuple[Path, str]:
        """Copy the judged Python files into ``scratch`` as they lie in the project: (the copy
        of ``folder``, a sentence about its settings or ""). Each folder with a ruff
        configuration, at or above ``folder`` or below it, gets the file `_ruff_settings`
        writes for it. A ``single`` file is checked also where the settings leave it out."""
        settings, ignored, note = LinterTool._settings(folder, configs, single=single)
        in_repo = ignored is not None
        ignored = ignored or {}
        top = min([folder, *settings, *ignored], key=lambda p: len(p.parts))
        total = 0

        def _put(path: Path, data: bytes) -> None:
            nonlocal total
            total += len(data)
            if total > _MAX_STAGED_BYTES:
                raise ValueError(_TOO_MUCH)
            target = scratch / path.relative_to(top)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        # Always one at the top, or ruff looks for one above the copy.
        _put(top / "ruff.toml", b"")
        for place, data in settings.items():
            _put(place / "ruff.toml", data)
        for place, data in ignored.items():
            _put(place / ".gitignore", data)
        for entry in entries:
            try:
                with entry.open() as fh:
                    data = read_at_most(fh, _MAX_STAGED_BYTES)
            except (OSError, PathEscape):
                continue
            path = Path(entry.path)
            if not path.name.endswith((".py", ".pyi", ".ipynb")):
                path = path.with_name(path.name + ".py")
            _put(path, data)
        if in_repo:
            (scratch / ".git").mkdir(exist_ok=True)     # .gitignore counts only in a repository
        cwd = scratch / folder.relative_to(top)
        cwd.mkdir(parents=True, exist_ok=True)
        return cwd, note

    @staticmethod
    def _settings(folder: Path, configs: List[JudgedEntry], *, single: bool
                  ) -> Tuple[Dict[Path, bytes], Optional[Dict[Path, bytes]], str]:
        """What the project says to ruff: (the ``ruff.toml`` for each folder that gets one, the
        ``.gitignore`` of each folder or None outside a repository, a sentence or ""). From the
        folders above and the judged ``configs`` below.

        A file is read once however many links lead to it, and everything read counts toward
        `_MAX_SETTINGS_BYTES`. A project over it gets ruff's own rules, which the sentence says."""
        from vaf.tools.filesystem import walk_allowed
        texts: Dict[str, bytes] = {}
        used = 0

        def _read(entry: JudgedEntry) -> str:
            nonlocal used
            if entry.real not in texts:
                with entry.open() as fh:
                    data = read_at_most(fh, _MAX_CONFIG_BYTES)
                used += len(data)
                if used > _MAX_SETTINGS_BYTES:
                    raise OverflowError
                texts[entry.real] = data
            if len(texts[entry.real]) > _MAX_CONFIG_BYTES:
                raise OSError("too large for a configuration")
            return entry.real

        found: Dict[Path, Dict[str, str]] = {}
        ignored: Dict[Path, str] = {}
        in_repo = False
        written: Dict[Path, bytes] = {}
        notes: List[str] = []
        judged: Dict[tuple, Tuple[Optional[bytes], str]] = {}
        try:
            above: List[JudgedEntry] = []
            for parent in [folder, *folder.parents][:12]:
                for config in (*_RUFF_CONFIGS, ".gitignore"):
                    try:
                        entry = walk_allowed(str(parent / config)).start()
                    except (OSError, ValueError):
                        continue
                    above += [entry] if entry.is_file else []
                in_repo = (parent / ".git").exists()
                if in_repo:
                    break
            for entry in [*above, *configs]:
                try:
                    real = _read(entry)
                except (OSError, ValueError):       # none there, or not to be read
                    continue
                if entry.name == ".gitignore":
                    ignored[Path(entry.path).parent] = real
                else:
                    found.setdefault(Path(entry.path).parent, {})[entry.name] = real
            size = 0
            for place, files in found.items():
                key = tuple(sorted(files.items()))
                if key not in judged:
                    judged[key] = _ruff_settings({name: texts[real] for name, real in files.items()},
                                                 which_files=not single)
                data, note = judged[key]
                notes += [note] if note and note not in notes else []
                if data is not None:
                    size += len(data)
                    if size > _MAX_SETTINGS_BYTES:
                        raise OverflowError
                    written[place] = data
        except OverflowError:
            written, ignored, notes = {}, {}, [_OWN_RULES_NOTE]
        if single:
            ignored = {}
        return (written, {place: texts[real] for place, real in ignored.items()} if in_repo else None,
                "\n".join(notes))

    @staticmethod
    def _start(command: List[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess:
        from vaf.core.workbook_worker import allowlist_env
        kwargs = {"stdin": subprocess.DEVNULL, "timeout": timeout, "cwd": str(cwd),
                  "env": allowlist_env()}
        if Platform.is_windows():
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # Into files and not pipes: what is left out never lies in memory.
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.run(command, stdout=out, stderr=err, **kwargs)
            return subprocess.CompletedProcess(command, proc.returncode, _told(out), _told(err))

    def _lint_directory(self, directory: Path, only: Optional[str] = None) -> str:
        """Lint all files in a directory with known extensions, or with one linter."""
        from vaf.tools.filesystem import left_out_note, walk_allowed
        results = []
        # Every suffix the linters read, in one walk: judged, and read by nobody but VAF.
        configs = (*_RUFF_CONFIGS, ".gitignore")
        kinds = tuple(k for row in self.LINTERS.values() for k in (*row['types'], *row['reads']))
        walk = walk_allowed(
            str(directory), skip=_LINT_SKIP.__contains__,
            wanted=lambda name: name.endswith((*kinds, *_NOT_PARSED)) or name in configs)
        everything = [e for _here, _dirs, found in walk for e in found if e.is_file]
        checked = False

        for name, row in self.LINTERS.items():
            files = [e for e in everything if e.name.endswith(row['types'])]
            if (only and name != only) or not files:
                continue
            if not self._program(name):
                results.append(f"[INFO] linter: {row['missing']}")
                continue
            chosen = [e for e in everything if e.name.endswith((*row['types'], *row['reads']))]
            settings = [e for e in everything if e.name in configs] if name == 'ruff' else []
            kind = " and ".join(sorted({Path(e.name).suffix for e in files}))
            try:
                code, found, trouble, count = self._check(name, directory, chosen, settings,
                                                          timeout=60)
            except Exception as e:
                results.append(f"[ERROR] {name} ({kind}): {e}")
                continue
            checked = True
            if code == 0:
                results.append(f"✓ {name}: {self._clean(name).replace(' found', '')} in "
                               f"{min(count, len(files))} {kind} files")
            elif code is not None and found:
                results += [f"⚠ {name} ({kind}):", found]
            if trouble:
                results += [trouble] if name == 'node' else [f"Errors ({kind}):", trouble]
            if count < len(chosen):
                results.append(f"{name} ({kind}): only the first {count} of {len(chosen)} files "
                               "were checked in the time there is; name a smaller folder.")

        unparsed = [e for e in everything if e.name.endswith(_NOT_PARSED)] if not only else []
        if unparsed:
            kind = ", ".join(sorted({Path(e.name).suffix for e in unparsed}))
            results.append(f"[INFO] linter: {len(unparsed)} {kind} files are not checked here. "
                           + _WAY_TO_OWN_RULES)
        elif (only in (None, 'node') and not any(_WAY_TO_OWN_RULES in r for r in results)
              and any(e.name.endswith(self.LINTERS['node']['types']) for e in everything)):
            results.append(_WAY_TO_OWN_RULES)
        if not results:
            return "[INFO] linter: No lintable files found in directory"
        if walk.left_out and checked:
            results.append(left_out_note(walk.left_out, "checked"))
        return "\n\n".join(results)
