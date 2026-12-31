# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A small VAF checkout with a remote, for the tests that run `vaf update` from end to end.

Both are real git repositories below the test's temporary folder, and git is the only program
that may start: any other one, a VAF that would be started, stopped or looked for, npm and the
network end the test. The package step is written down instead of run (``Checkout.steps``), unless
a test puts a real one in its place."""
import json
import os
import subprocess
import types
from pathlib import Path

import pytest

import vaf.cli.cmd.update as upd
import vaf.core.update_check as uc
from vaf.core import node_runtime

LOCKS = ("requirements.lock", "requirements-headless.lock")
TOOLS = (".github/requirements/pip.lock", "scripts/install_lock.py")


def pyproject(requires: str) -> str:
    return f'[project]\nname = "vaf"\nrequires-python = "{requires}"\n'


def run_git(folder, *args):
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          cwd=folder, capture_output=True, text=True)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout.strip()


def files_of(root) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts[:1]}


def snapshot(root):
    """Everything an untouched installation keeps: files, refs, HEAD and the tree's state."""
    return (files_of(root), run_git(root, "for-each-ref"), run_git(root, "rev-parse", "HEAD"),
            run_git(root, "status", "--porcelain"))


class Checkout:
    """``root`` is the installation, a checkout of 1.0.0, and ``remote`` where it came from."""

    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.remote, self.root = tmp_path / "remote", tmp_path / "installation"
        self.venv = tmp_path / "venv"       # where the downloads lie
        self.venv.mkdir()
        self.result, self.breadcrumb = tmp_path / "update_result.json", tmp_path / "last_update.json"
        self.events, self.said, self.steps = [], [], []
        self.answers = []       # (exit code, output lines) of the next package steps, then success

    def files(self, folder, version, *, requires=">=3.10", without=(), **changed):
        """The files of a version; the text of each package file names the version it belongs to."""
        texts = {"requirements.txt": "", "web/package.json": "{}\n", "web/package-lock.json": "{}\n",
                 "vaf/version.py": f'__version__ = "{version}"\n', "pyproject.toml": pyproject(requires),
                 **{name: f"# {name} of {version}\n" for name in (*LOCKS, *TOOLS)}, **changed}
        for name, text in texts.items():
            path = folder / name
            if name in without:
                path.unlink(missing_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())

    def release(self, version="9.9.9", **files):
        self.files(self.remote, version, **files)
        run_git(self.remote, "add", "-A")
        run_git(self.remote, "commit", "-q", "--allow-empty", "-m", version)
        run_git(self.remote, "tag", "-f", f"v{version}")
        # GitHub shows the same file the remote holds.
        text = (self.remote / "pyproject.toml").read_text()
        self.monkeypatch.setattr(uc, "released_pyproject", lambda tag: text)

    def package_step(self, argv, cwd, env):
        """What `upd._run_shown` would run: written down with what it finds at that moment."""
        assert argv[1] == "-I" and Path(argv[2]).name == "install_lock.py", argv
        options = dict(zip(argv[3::2], argv[4::2])) if "--check" not in argv else \
            dict(zip(argv[3:-1:2], argv[4:-1:2]))
        folder = Path(options["--root"])
        lock = {"desktop": LOCKS[0], "headless": LOCKS[1]}[options["--set"]]
        step = types.SimpleNamespace(
            kind="check" if argv[-1] == "--check" else "install", set=options["--set"],
            python=argv[0], cache=options["--cache-dir"], project=options.get("--project"), env=env,
            lock=(folder / lock).read_text().strip(), script=Path(argv[2]).read_text().strip(),
            pip_lock=(folder / TOOLS[0]).read_text().strip(), folder=folder, env_tmp=env["TMPDIR"],
            breadcrumb=self.breadcrumb.exists(), version=(self.root / "vaf/version.py").read_text())
        self.steps.append(step)
        self.events.append(step.kind)
        return self.answers.pop(0) if self.answers else (0, ["done"])

    @property
    def outcome(self):
        return json.loads(self.result.read_text())

    @property
    def left_downloads(self):
        return list(self.venv.iterdir())


class _OsNamed:
    """`os` with another name, and nothing else of it."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, attribute):
        return getattr(os, attribute)


@pytest.fixture(params=["posix", "nt"])
def typed_vaf(request, monkeypatch):
    """VAF's own command as a person types it in its folder. Under the name of either system: a
    test that writes down one of them fails on the other system alone."""
    monkeypatch.setattr(uc, "os", _OsNamed(request.param))
    return r".\run_vaf.bat" if request.param == "nt" else "vaf"


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    c = Checkout(tmp_path, monkeypatch)
    real_popen = subprocess.Popen

    class OnlyGit(real_popen):
        def __init__(self, args, *rest, **kw):
            program = Path(args[0] if isinstance(args, (list, tuple)) else str(args)).name.lower()
            if program not in ("git", "git.exe"):
                pytest.fail(f"a program was started: {args}")
            super().__init__(args, *rest, **kw)

    monkeypatch.setattr(subprocess, "Popen", OnlyGit)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)

    c.remote.mkdir()
    run_git(c.remote, "init", "-q", "-b", "main")
    c.files(c.remote, "1.0.0")
    run_git(c.remote, "add", ".")
    run_git(c.remote, "commit", "-q", "-m", "1.0.0")
    run_git(tmp_path, "clone", "-q", "-c", "core.autocrlf=false", str(c.remote), str(c.root))

    def refuse(what):
        return lambda *a, **k: pytest.fail(f"{what} was reached")

    for name in ("cmd_stop", "relaunch", "start_instance", "stop_instance"):
        monkeypatch.setattr(upd.service, name, refuse(name))
    monkeypatch.setattr(upd.instance, "find_running", lambda: None)
    monkeypatch.setattr(uc.requests, "get", refuse("the network"))
    monkeypatch.setattr(node_runtime, "find", lambda name: None)
    monkeypatch.setattr(upd, "_repo_root", lambda: c.root)
    monkeypatch.setattr(upd, "_downloads_parent", lambda: str(c.venv))
    monkeypatch.setattr(upd, "_run_shown", c.package_step)
    monkeypatch.setattr(upd, "_stop_service", lambda: c.events.append("stop"))
    monkeypatch.setattr(upd, "_start_service", lambda previous=None: c.events.append("start"))
    for step in ("_install_bridge_deps", "_run_migrations", "_verify"):
        monkeypatch.setattr(upd, step, lambda *a, **k: None)
    monkeypatch.setattr(uc, "last_update_breadcrumb_path", lambda: c.breadcrumb)
    monkeypatch.setattr(uc, "update_result_path", lambda: c.result)
    monkeypatch.setattr(uc, "update_lock_path", lambda: tmp_path / "update.lock")
    monkeypatch.setattr(uc, "_server_mode", lambda: False)
    monkeypatch.setattr(uc, "resolve_latest_release", lambda pre=None: ({
        "tag": "v9.9.9", "version": "9.9.9", "html_url": "", "body": "", "prerelease": False
    }, None))
    for name in ("print", "error", "warning", "info", "success"):
        monkeypatch.setattr(upd.UI, name, lambda m="", *a, **k: c.said.append(str(m)))
    monkeypatch.setattr(upd.UI, "console", types.SimpleNamespace(
        print=lambda m="", **k: c.said.append(str(m))))
    monkeypatch.setattr(upd.UI, "event", lambda title, m="", *a, **k: c.said.append(str(m)))
    monkeypatch.setattr(upd.UI, "prompt", lambda *a, **k: pytest.fail("asked before the check"))
    return c
