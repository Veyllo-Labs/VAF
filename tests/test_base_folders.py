# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's data, settings and cache folders lie in the home folder, or where a variable says so by
a full path (`platform.env_folder`). An empty or relative value counts as not set, as the XDG
base directory rules say."""
import re
from pathlib import Path

import pytest

from vaf.core.platform import Platform, env_folder

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = [("config_dir", "XDG_CONFIG_HOME", "APPDATA"), ("data_dir", "XDG_DATA_HOME", "LOCALAPPDATA"),
           ("cache_dir", "XDG_CACHE_HOME", "LOCALAPPDATA")]
VARIABLES = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "APPDATA", "LOCALAPPDATA")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))
    (tmp_path / "here").mkdir()
    monkeypatch.chdir(tmp_path / "here")
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "home"


def _on(monkeypatch, system):
    for name in ("windows", "macos", "linux"):
        monkeypatch.setattr(Platform, f"is_{name}", staticmethod(lambda name=name: name == system))


@pytest.mark.parametrize("system", ["linux", "macos", "windows"])
@pytest.mark.parametrize("folder, xdg, windows", FOLDERS)
@pytest.mark.parametrize("value", ["", ".", "data", "./data", "~/data"])
def test_an_empty_or_relative_value_counts_as_not_set(home, monkeypatch, system, folder, xdg, windows, value):
    """MUTATIONS: take the value as it is in one of the folders; take any that is not empty - red."""
    _on(monkeypatch, system)
    unset = getattr(Platform, folder)()
    assert unset.is_relative_to(home)
    for name in VARIABLES:
        monkeypatch.setenv(name, value)
    assert getattr(Platform, folder)() == unset


@pytest.mark.parametrize("system", ["linux", "macos", "windows"])
@pytest.mark.parametrize("folder, xdg, windows", FOLDERS)
def test_a_full_path_counts(home, tmp_path, monkeypatch, system, folder, xdg, windows):
    """MUTATION: never read the variable - red."""
    _on(monkeypatch, system)
    monkeypatch.setenv(windows if system == "windows" else xdg, str(tmp_path / "set"))
    assert getattr(Platform, folder)().is_relative_to(tmp_path / "set" / "vaf")


def test_the_next_variable_is_asked(home, tmp_path, monkeypatch):
    """Windows' data folder falls back from LOCALAPPDATA to APPDATA. MUTATION: stop at the
    first variable that is set - red."""
    monkeypatch.setenv("LOCALAPPDATA", "")
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    assert env_folder("LOCALAPPDATA", "APPDATA") == str(tmp_path / "roaming")
    assert env_folder("LOCALAPPDATA") is None
    _on(monkeypatch, "windows")
    assert Platform.data_dir() == tmp_path / "roaming" / "vaf"
    assert Platform.cache_dir() == tmp_path / "roaming" / "vaf" / "cache"


def test_the_portable_git_is_not_looked_for_below_a_relative_folder(home, monkeypatch):
    """MUTATION: take LOCALAPPDATA as it is in resolve_git - red."""
    from vaf.core import git_runner
    planted = Path("Veyllo", "git", "cmd", "git.exe")
    planted.parent.mkdir(parents=True)
    planted.write_text("", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", ".")
    monkeypatch.setattr(Platform, "which", lambda name, path=None: None)
    monkeypatch.setattr(git_runner, "_GIT_EXE", None)
    with monkeypatch.context() as pretended:
        pretended.setattr(git_runner.os, "name", "nt")
        assert git_runner.resolve_git() == "git"
    monkeypatch.setattr(git_runner, "_GIT_EXE", None)


def test_a_variable_that_does_not_count_is_named(home, tmp_path, monkeypatch):
    """The start of the service writes one line per variable into its log. MUTATIONS: leave the
    relative one out; drop the line in web_server.py - red."""
    from vaf.core.platform import ignored_env_folders
    assert ignored_env_folders() == []
    monkeypatch.setenv("XDG_DATA_HOME", "data")
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert ignored_env_folders() == ["XDG_DATA_HOME", "XDG_CACHE_HOME"]
    server = (ROOT / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    start = server[server.index("async def _start_process_services()"):]
    assert "for name in ignored_env_folders():\n        log(" in start[:1500]


def test_no_program_comes_from_a_folder_a_missing_variable_names(home, monkeypatch):
    """The portable Node.js and the container programs of Windows are looked for below the
    account's folders. MUTATIONS: join the empty value in node_runtime; ask only whether the
    file is there in service_stack - red."""
    from vaf.core import node_runtime, service_stack
    _on(monkeypatch, "windows")
    monkeypatch.setattr(service_stack.platform, "system", lambda: "Windows")
    monkeypatch.setattr(Platform, "which", lambda name, path=None: None)
    for name in ("LOCALAPPDATA", "USERPROFILE", "ProgramFiles"):
        monkeypatch.setenv(name, "")
    Path("Veyllo", "node", "node-v22.0.0-win-x64").mkdir(parents=True)
    planted = Path("Programs", "Rancher Desktop", "resources", "resources", "win32", "bin", "docker.exe")
    for file in (planted, Path(".rd", "bin", "docker.exe"), Path("Programs", "Rancher Desktop", "Rancher Desktop.exe")):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("", encoding="utf-8")
    assert node_runtime.portable_dirs() == []
    assert service_stack.resolve_docker_exe() == "docker"
    started = []
    monkeypatch.setattr(service_stack.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    monkeypatch.setattr(service_stack, "_is_container_runtime_running", lambda: False)
    assert service_stack.attempt_docker_daemon_start() is False and started == []


def test_every_reader_of_these_variables_asks_for_a_full_path():
    """`workspace_guard` has a rule of its own with the same meaning. MUTATION: read
    XDG_DATA_HOME with os.environ.get in platform.py - red."""
    read = re.compile(r"(?:environ(?:\.get)?|getenv)\s*[\[(]\s*[\"'](?:XDG_\w+_HOME|(?:LOCAL)?APPDATA)[\"']")
    hits = {}
    for path in (ROOT / "vaf").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        count = len(read.findall(path.read_text(encoding="utf-8")))
        if count and not rel.startswith("vaf/vendor/"):
            hits[rel] = count
    # Joined into a path that is used only when it is a full one.
    assert hits == {"vaf/core/service_stack.py": 3}
