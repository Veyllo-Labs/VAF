# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The compose file VAF runs is the one of its own installation, never the current folder's.

A compose file decides which containers run, what of the machine they mount and which volumes
a prune removes. VAF used to take the one in the current folder when there was one, so a
cloned repository could bring its own. Four actions run compose: the start, the stop, the
prune of `vaf profile api --prune` and the repair. Each one is held here to the checkout the
code runs from, and to nothing at all where there is no checkout (a pip install).

Hermetic: `subprocess.run` is recorded, so no docker command runs; the checkout and the pip
install are folders of the test, reached through the module's `__file__`.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

import vaf.core.service_health as health
import vaf.core.service_stack as stack

OWN_ENV = b"PORT=3000\nREDIS_PASSWORD=the-projects-own\n"
OWN_FILE = "services: {}\n"
# Written out, not imported: the surfaces share one constant, and this is what it must say.
NO_STACK = "This installation carries no compose file, so there is no stack to manage here."


class _Docker:
    """Records every command. `compose config` answers from the folder it ran in, so a prune
    names the volume of whichever compose file it was given."""

    def __init__(self, checkout):
        self.checkout, self.calls = checkout, []

    def run(self, cmd, **kwargs):
        cmd = [str(part) for part in cmd]
        folder = kwargs.get("cwd")
        self.calls.append((cmd, Path(folder).resolve() if folder else None))
        out = ""
        if "config" in cmd:
            volume = "own-models" if self.calls[-1][1] == self.checkout else "somebody-elses-data"
            out = json.dumps({"services": {"tts": {"volumes": [
                {"type": "volume", "source": volume}]}}})
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    @property
    def compose_folders(self):
        return [folder for cmd, folder in self.calls if stack.COMPOSE_FILENAME in cmd]


def _code_in(folder, monkeypatch):
    """The running service_stack.py lies in `folder`/vaf/core, as in a checkout or in
    site-packages."""
    module = folder / "vaf" / "core" / "service_stack.py"
    module.parent.mkdir(parents=True)
    module.write_bytes(b"")
    monkeypatch.setattr(stack, "__file__", str(module))


@pytest.fixture
def docker(monkeypatch, tmp_path):
    checkout = (tmp_path / "checkout").resolve()
    checkout.mkdir()
    fake = _Docker(checkout)
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(stack, "ensure_service_stack", stack._real_ensure_service_stack)
    monkeypatch.setattr(health, "ensure_service_stack", stack._real_ensure_service_stack)
    monkeypatch.setattr(stack, "_ensure_macos_brew_path", lambda: None)
    monkeypatch.setattr(stack, "is_docker_daemon_running", lambda: True)
    monkeypatch.setattr(stack, "resolve_docker_exe", lambda: "docker")
    monkeypatch.setattr(health, "diagnose_docker_daemon",
                        lambda: {"ok": True, "reason": "ok", "detail": ""})
    # Side work of the start that has nothing to do with the compose file.
    monkeypatch.setattr(stack, "_warn_about_default_db_password", lambda *a, **k: False)
    monkeypatch.setattr(stack, "_remove_legacy_sandbox", lambda *a, **k: None)
    monkeypatch.setattr(stack, "_maybe_rebuild_stale_browser_image", lambda *a, **k: None)
    from vaf.core import environment_image
    monkeypatch.setattr(environment_image, "start_background_build", lambda: None)
    # The secrets the start writes stay in the test's folder; the clean-up of a `.env` is real.
    from vaf.core import browser_interactive
    from vaf.memory import cache
    monkeypatch.setattr(stack, "compose_env_file", lambda: tmp_path / "vaf-home" / "compose.env")
    monkeypatch.setattr(cache, "redis_password", lambda: "vaf-redis-secret")
    monkeypatch.setattr(browser_interactive, "browser_vnc_secret", lambda: "")
    yield fake
    stack._start_cancelled.clear()
    stack._start_interrupted.clear()


@pytest.fixture
def checkout(docker, monkeypatch):
    """VAF runs from a source checkout."""
    (docker.checkout / stack.COMPOSE_FILENAME).write_text(OWN_FILE, encoding="utf-8")
    _code_in(docker.checkout, monkeypatch)
    return docker.checkout


@pytest.fixture
def pip_install(docker, monkeypatch, tmp_path):
    """VAF runs from site-packages, which holds no compose file."""
    _code_in(tmp_path / "site-packages", monkeypatch)


@pytest.fixture
def cloned_repo(tmp_path, monkeypatch):
    """The current folder: somebody's repository with a compose file of VAF's name."""
    folder = tmp_path / "cloned"
    folder.mkdir()
    (folder / stack.COMPOSE_FILENAME).write_text(
        "services: {postgres: {image: x}}\n", encoding="utf-8")
    (folder / ".env").write_bytes(OWN_ENV)
    monkeypatch.chdir(folder)
    return folder


def _repair():
    down = {"name": "vaf-redis", "service_key": "redis", "required": True, "exists": False,
            "running": False, "state": "error"}
    up = dict(down, exists=True, running=True, state="ok", health="healthy", probe_ok=True)
    answers = [{"services": [down]}, {"services": [up]}]
    return health.repair_service_stack(
        status_probe=lambda: answers.pop(0) if len(answers) > 1 else answers[0])


ACTIONS = {
    "start": lambda: stack.ensure_service_stack(),
    "stop": lambda: stack.stop_service_stack(),
    "prune": lambda: stack.retire_local_inference_services(prune=True),
    "repair": _repair,
}


@pytest.mark.parametrize("action", ACTIONS)
def test_every_action_runs_compose_only_in_vafs_own_checkout(action, checkout, docker,
                                                             cloned_repo):
    """MUTATION: put the current folder back in front in `find_stack_root` - all four red."""
    ACTIONS[action]()
    assert docker.compose_folders, "the action ran no compose command, so it proves nothing"
    assert set(docker.compose_folders) == {checkout}


def test_a_prune_removes_only_volumes_vafs_own_file_names(checkout, docker, cloned_repo):
    """MUTATION: put the current folder back in front in `find_stack_root` - red."""
    out = stack.retire_local_inference_services(prune=True)
    assert out["removed"] == ["own-models"]
    assert not [cmd for cmd, _ in docker.calls if "somebody-elses-data" in cmd]


@pytest.mark.parametrize("action", ACTIONS)
def test_a_pip_install_runs_no_compose_file_at_all(action, pip_install, docker, cloned_repo):
    """MUTATION: ask the current folder when the installation has no file - all four red,
    while the checkout's tests above stay green."""
    ACTIONS[action]()
    assert docker.calls == []


def test_the_background_start_of_a_pip_install_starts_nothing(pip_install, docker, cloned_repo):
    """MUTATION: ask the current folder when the installation has no file - red."""
    assert stack.find_stack_root() is None
    assert stack.start_service_stack_in_background() is False


def test_the_projects_own_env_file_is_left_alone(checkout, docker, cloned_repo):
    """The start takes a password an earlier VAF wrote out of `.env` beside the compose file.
    In somebody's project that line is theirs. MUTATION: put the current folder back in front
    in `find_stack_root` - red."""
    (checkout / ".env").write_bytes(OWN_ENV)
    assert stack.ensure_service_stack() is True
    assert (cloned_repo / ".env").read_bytes() == OWN_ENV
    # The clean-up ran, in VAF's own checkout: without this the line above proves nothing.
    assert b"REDIS_PASSWORD" not in (checkout / ".env").read_bytes()


@pytest.mark.parametrize("where", ["checkout", "checkout/docs", "elsewhere"])
def test_the_checkouts_file_is_used_from_every_folder(where, checkout, docker, tmp_path,
                                                      monkeypatch):
    """Also when the person edited it: the file of the checkout is theirs to change.
    MUTATION: answer None unless the current folder is the checkout - two of three red."""
    folder = tmp_path / where
    folder.mkdir(exist_ok=True)
    (checkout / stack.COMPOSE_FILENAME).write_text("services: {mine: {image: y}}\n",
                                                   encoding="utf-8")
    monkeypatch.chdir(folder)
    assert stack.find_stack_root() == checkout
    assert stack.ensure_service_stack() is True
    assert set(docker.compose_folders) == {checkout}


@pytest.mark.skipif(os.name == "nt", reason="Windows does not delete a process's current folder")
def test_a_deleted_current_folder_does_not_break_the_lookup(checkout, tmp_path, monkeypatch):
    """MUTATION: put the current folder back in front in `find_stack_root` - red with
    FileNotFoundError."""
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    assert stack.find_stack_root() == checkout


def test_repair_says_why_a_pip_install_has_no_stack(pip_install, docker, cloned_repo):
    """The person may be standing beside a compose file, so "none was found" would read as a
    fault. No fault either: the step passes. MUTATION: the old text, or the step as failed."""
    step = _repair()["steps"][-1]
    assert step["step"] == "stack_root" and step["ok"] is True
    assert step["message"] == (
        f"{NO_STACK} This is normal for a pip install. VAF does not use a compose file from "
        "the current folder. To have VAF start the services of its own source checkout, "
        "install it from there with `pip install -e .`.")


def test_every_other_surface_says_the_same(pip_install, docker, cloned_repo, monkeypatch):
    """`vaf repair --check` (a terminal and the terminal app), and the log line of a stop.
    MUTATION: the old "none found" in any of the three - red."""
    from vaf.cli.cmd import repair
    status = {"docker": {"available": True}, "stack_root": None, "services": []}
    assert repair.format_status(status) == ["Docker: reachable", NO_STACK]
    printed, logged = [], []
    monkeypatch.setattr(repair.UI, "print", lambda text, **kw: printed.append(text))
    repair.print_status(status)
    assert printed[1:] == [NO_STACK]
    assert stack.stop_service_stack(log=logged.append) is False
    assert logged == [NO_STACK]


def test_the_tray_of_a_pip_install_still_starts_the_container_engine(pip_install, docker,
                                                                     cloned_repo, monkeypatch):
    """The sandbox environments need the engine where there is no stack too, and the tray's
    call is what starts it there. MUTATION: ask for the compose file before the engine in
    `_ensure_service_stack` - red."""
    launched = []
    monkeypatch.setattr(stack, "is_docker_daemon_running", lambda: bool(launched))
    monkeypatch.setattr(stack, "attempt_docker_daemon_start",
                        lambda log=None: launched.append(True) or True)
    assert stack.ensure_service_stack() is False
    assert launched == [True] and docker.calls == []


def test_setup_says_that_the_installation_has_no_compose_file(pip_install, docker, cloned_repo,
                                                              monkeypatch):
    """MUTATION: the old text - red."""
    from vaf.cli.cmd import setup
    said = []
    monkeypatch.setattr(setup.UI, "info", said.append)
    setup._start_service_stack()
    assert said == ["This installation carries no Docker compose file - trying the configured "
                    "database directly."]
    assert docker.calls == []
