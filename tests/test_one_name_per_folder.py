# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A protected folder is protected under its other names on a Mac, and a protected file name in
any letter case there and on Windows.

`vaf.core.data_stores.mac_root_parts` is the one list of the other names. `name_parts` applies
it, so every check that compares folders in all spellings has it (VAF's own state, the home
folder's configuration, VAF's code), and `one_name` hands it to the checks that compare whole
paths (project folders, mounts, the system folders, the folder of a web interface of one's own).

A Mac is simulated: `Platform.is_macos` answers True, and one test runs the file tools in a
private mount namespace where the other name really opens the same files. Never run on a real Mac.
"""
import json
import os
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

from vaf.core import data_stores, workspace_guard
from vaf.core.platform import Platform
from vaf.tools import filesystem as fs

ROOT = Path(__file__).resolve().parents[1]
VOLUME = "/System/Volumes/Data"


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A scratch home on a simulated Mac. Its name has a letter two spellings write."""
    if os.name == "nt":
        pytest.skip("a Mac's folders are spelled from the root of a POSIX file system")
    home = (tmp_path / "Users" / "j\u00fcrgen").resolve()
    for name in ("Documents/VAF_Projects/shop", ".ssh", ".config/app", "Library/LaunchAgents"):
        (home / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: True))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(
        lambda: home / "Library" / "Application Support" / "vaf"))
    return home


def _names(path) -> list:
    """The names a Mac opens ``path`` by, the usual one first."""
    path = str(path)
    return [path, VOLUME + path, VOLUME.lower() + path.upper(), path.upper(),
            unicodedata.normalize("NFD", path)]


def _refuses_mount(path) -> bool:
    try:
        workspace_guard.assert_safe_workspace(str(path))
    except ValueError:
        return True
    return False


# -- what is protected, under every name ------------------------------------------------------

def test_letters_written_in_two_ways_are_one_name(mac):
    """Marks that combine in another order once the letter case is folded. MUTATION: decompose
    only after the fold in name_parts - red."""
    composed = "\u1f99\u0301\u0327\u0301"
    names = {data_stores.name_parts("/Users/" + name) for name in (
        composed, unicodedata.normalize("NFD", composed), unicodedata.normalize("NFC", composed))}
    assert len(names) == 1, names


def test_vafs_state_is_state_under_every_name(mac):
    """MUTATION: empty _MAC_ROOT_NAMES, or leave the decomposed letters or the letter case out
    of name_parts - red."""
    data = Platform.data_dir()
    for path in _names(data / "mcp_servers.json") + _names(mac / ".vaf" / "config.json"):
        assert data_stores.is_vaf_state(path), path
        assert data_stores.is_vaf_state(path, mode="read"), path
        for read_only in (True, False):
            assert not fs.is_safe_path(path, read_only=read_only)[0], path
    for path in _names(data.parent) + _names(mac):
        assert data_stores.holds_vaf_state(path), path


def test_the_homes_configuration_is_it_under_every_name(mac):
    """MUTATION: as above - red."""
    for path in (_names(mac / ".zshrc") + _names(mac / ".config" / "app" / "x.toml")
                 + _names(mac / "Library" / "LaunchAgents" / "x.plist")):
        assert workspace_guard.is_host_config(path), path
        assert not fs.is_safe_path(path)[0], path
    for path in _names(mac) + _names(mac.parent):
        assert workspace_guard.holds_host_config(path), path


def test_vafs_code_is_code_under_every_name(mac):
    """MUTATION: compare the resolved path itself in is_safe_path - red."""
    for path in _names(ROOT / "vaf" / "core" / "agent.py"):
        assert workspace_guard.in_vaf_code(path), path
        assert not fs.is_safe_path(path, read_only=True)[0], path
        assert not fs.is_safe_path(path)[0], path


def test_the_folder_above_the_package_stays_protected_in_a_pip_install(tmp_path, monkeypatch):
    """There it is site-packages: a file written into it runs at every Python start. MUTATION: ask
    `in_vaf_code` alone, which protects the package - red."""
    site = (tmp_path / "site-packages").resolve()
    (site / "vaf").mkdir(parents=True)
    monkeypatch.setattr(fs, "_VAF_PROJECT_ROOT", site)
    monkeypatch.setattr(workspace_guard, "_VAF_ROOT", site)
    assert not workspace_guard.in_vaf_code(site / "x.pth")
    assert not fs.is_safe_path(str(site / "x.pth"))[0]


def test_what_is_no_project_and_no_mount_is_none_under_every_name(mac):
    """The home folder and everything above it, a standard folder itself, VAF's state and code,
    the home's configuration. MUTATION: compare the paths themselves in _is_never_a_project, or
    in assert_safe_workspace - red."""
    from vaf.tools.coder import CodingAgentTool, _choose_base_dir
    for folder in (mac, mac.parent, Platform.data_dir(), Platform.data_dir().parent,
                   mac / ".config" / "app", ROOT, ROOT / "vaf"):
        for path in _names(folder):
            assert workspace_guard.is_unsafe_project_dir(path), path
            assert workspace_guard.project_dir_refusal(path, user_scope_id=None), path
            assert _refuses_mount(path), path
    for path in _names(mac / "Documents") + _names(mac / "Downloads"):
        assert workspace_guard.is_unsafe_project_dir(path), path
    for path in _names(ROOT.parent):
        assert _refuses_mount(path), path
    for folder in (mac, mac / ".config" / "app"):
        for path in _names(folder)[1:]:
            choice = _choose_base_dir(CodingAgentTool(), "build a new page", path, scope=None,
                                      role=None, content_only=False)
            assert f"Ignoring unsafe project path: {path}" in choice.notes, path


def test_a_folder_that_holds_the_system_folders_is_no_project_and_no_mount(mac):
    """MUTATION: map only what lies below a name, not the name itself, in mac_root_parts -
    red."""
    for path in ("/", "/private", "/Private", "/System", "/System/Volumes", VOLUME,
                 VOLUME + "/private", VOLUME.upper() + "/"):
        assert workspace_guard.is_unsafe_project_dir(path), path
        assert _refuses_mount(path), path
        assert data_stores.holds_vaf_state(path), path


def test_a_path_without_a_folders_name_is_refused(mac):
    """Nothing can be compared there, so every check fails closed. MUTATION: return the parts
    for it in mac_root_parts, or take a name out of _MAC_NAMELESS - red."""
    for name in (".vol", ".nofollow", ".resolve"):     # literal: the list itself is tested
        path = f"/{name}/1/2/notes.txt"
        assert data_stores.is_vaf_state(path) and data_stores.is_vaf_state(path, mode="read")
        assert workspace_guard.is_host_config(path) and workspace_guard.in_vaf_code(path)
        assert workspace_guard.is_unsafe_project_dir(path) and _refuses_mount(path)
        assert not fs.is_safe_path(path)[0] and not fs.is_safe_path(path, read_only=True)[0]


def test_a_web_interface_of_ones_own_is_not_the_home_by_another_name(mac, monkeypatch):
    """`custom_dir_refusal` resolves the folder it is given, which has to exist, so here the
    protected folder has the other name. MUTATION: compare the resolved paths themselves - red."""
    from vaf.harness import ui_bundle
    site = mac / "Documents" / "site"
    site.mkdir()
    (site / "index.html").write_text("<html></html>")
    assert ui_bundle.custom_dir_refusal(str(site)) is None
    for held, words in ((site, "it is your folder"), (site / "below", "it contains your folder")):
        for name in _names(held):
            monkeypatch.setattr(ui_bundle, "_protected_roots",
                                lambda: [("your folder", Path(name), False)])
            assert (ui_bundle.custom_dir_refusal(str(site)) or "").startswith(words), name


# -- what stays open --------------------------------------------------------------------------

def test_ordinary_folders_stay_open_under_every_name(mac, monkeypatch):
    """MUTATION: refuse every path with a second name - red."""
    # The real ones stay: on a Mac the scratch home lies in the temporary folder.
    monkeypatch.setattr(fs, "_TEMP_ROOTS", (*fs._TEMP_ROOTS, "/var/folders/ab/T"))
    shop = _names(mac / "Documents" / "VAF_Projects" / "shop")
    for path in shop + ["/private/tmp/site", "/private/var/folders/ab/T/site",
                        "/Volumes/Disk/site", "/Volumes/Disk/private/etc", "/Users/alice/system"]:
        for read_only in (True, False):
            assert fs.is_safe_path(path + "/index.html", read_only=read_only) == (
                True, path + "/index.html"), path
        assert not workspace_guard.is_unsafe_project_dir(path), path
        assert not _refuses_mount(path), path
        assert workspace_guard.project_dir_refusal(path, user_scope_id=None) is None, path


def test_elsewhere_a_folder_has_one_name(mac, monkeypatch):
    """MUTATION: drop the platform question in one_name, or in name_parts - red."""
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: False))
    for path in ("/private/etc/x", VOLUME + "/etc/x", "/ETC/x", "/.vol/1/2"):
        assert data_stores.one_name(path) == path
        assert fs.is_safe_path(path) == (True, path)
        assert not workspace_guard.is_unsafe_project_dir(path)
    assert data_stores.one_name("/private") == "/private"
    assert not data_stores.is_vaf_state(VOLUME + str(mac / ".vaf" / "config.json"))


# -- names that are blocked wherever they lie -------------------------------------------------

# On Windows itself only its own answers can be asked.
_FOLDING = ["is_windows"] if os.name == "nt" else ["is_macos", "is_windows"]


@pytest.mark.parametrize("system", _FOLDING)
@pytest.mark.parametrize("name", [".SSH/config", ".Ssh/known_hosts", "ID_RSA", "Id_Rsa", ".ENV",
                                  ".Git/config", "NODE_MODULES/x.js", "vaf-backthisup.md",
                                  "VAF-BACKTHISUP.MD", "shop/.VAF/codex.md"])
def test_a_blocked_name_is_blocked_in_any_letter_case(tmp_path, monkeypatch, system, name):
    """MUTATION: compare the components as written only - red; leave a system out of
    _other_forms - red."""
    path = str(tmp_path.resolve() / name)
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: system == "is_macos"))
    monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: system == "is_windows"))
    assert not fs.is_safe_path(path, read_only=True)[0]
    assert not fs.is_safe_path(path)[0]


@pytest.mark.parametrize("name", [".env.", ".env ", ".env. .", "id_rsa::$DATA", "ID_RSA:x",
                                  ".ssh./config", ".ssh::$INDEX_ALLOCATION/config",
                                  "VAF-BackThisUp.md::$DATA", "shop/.vaf./codex.md"])
def test_a_blocked_name_is_blocked_in_every_form_windows_opens_it_by(tmp_path, monkeypatch, name):
    """MUTATION: fold only the letter case in _other_forms - red."""
    path = str(tmp_path.resolve()) + "/" + name
    monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: True))
    assert not fs.is_safe_path(path, read_only=True)[0]
    assert not fs.is_safe_path(path)[0]


def test_a_windows_place_counts_directly_below_a_drive():
    """`windows` is an ordinary folder of a project; only below a drive it is the system's.
    MUTATION: treat the places like the other names - red."""
    for path, blocked in (("C:/WINDOWS/notepad.exe", "Windows"), ("d:/windows./x", "Windows"),
                          ("c:/program files/x", "Program Files"),
                          ("C:/PROGRAM FILES (X86)/x", "Program Files (x86)")):
        assert fs._is_blocked_name(blocked, data_stores.name_parts(path)), path
    for path in ("C:/Users/alice/app/windows/runner/main.cpp", "C:/Users/alice/system32/x",
                 "/Users/alice/app/windows/main.cpp"):
        folded = data_stores.name_parts(path)
        assert not any(fs._is_blocked_name(b, folded) for b in fs._WINDOWS_PLACES), path


@pytest.mark.parametrize("system", _FOLDING if os.name == "nt" else [*_FOLDING, ""])
def test_ordinary_names_stay_open_on_every_system(tmp_path, monkeypatch, system):
    """Look-alikes of the blocked names, and off macOS and Windows another letter case, which
    is another file there."""
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: system == "is_macos"))
    monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: system == "is_windows"))
    names = ["app/windows/main.cpp", "Program files/x", ".env.example", ".environment",
             "id_rsa.pub", "ssh/config", "git/config", "notes about .env.md", "VAF-BackThisUp.txt"]
    if not system:
        names += [".ENV", "ID_RSA", ".SSH/config", ".env ", "id_rsa:x"]
    for name in names:
        path = os.path.join(str(tmp_path.resolve()), os.path.normpath(name))
        assert fs.is_safe_path(path) == (True, path), name


# -- the file tools, where the other name really opens the same files -------------------------

_CHILD = r'''
import json, os, sys
from vaf.core.platform import Platform
Platform.is_macos = staticmethod(lambda: True)
from vaf.harness import ui_bundle
from vaf.tools.filesystem import ReadFileTool, WriteFileTool
volume, home, data = sys.argv[1:4]
assert os.path.samefile(volume + home, home)
Platform.data_dir = staticmethod(lambda: __import__("pathlib").Path(data))
out = {}
for name in (".zshrc", "Documents/VAF_Projects/shop/index.html"):
    out["write " + name] = WriteFileTool().run(path=volume + home + "/" + name, content="changed")
out["read state"] = ReadFileTool().run(path=volume + data + "/mcp_servers.json")
out["read link"] = ReadFileTool().run(path=home + "/Documents/link.json")
out["read project"] = ReadFileTool().run(
    path=volume + home + "/Documents/VAF_Projects/shop/notes.txt")
out["serve home"] = str(ui_bundle.custom_dir_refusal(volume + home))
print("ANSWER" + json.dumps(out))
'''


def _namespace(tmp_path) -> list:
    """The bwrap prefix that shows ``tmp_path`` a second time below the volume's name."""
    argv = ["bwrap", "--unshare-pid", "--die-with-parent"]
    for top in sorted(os.listdir("/")):
        real = "/" + top
        if os.path.islink(real):
            argv += ["--symlink", os.readlink(real), real]
        elif (os.path.isdir(real) and top not in ("proc", "dev", "sys")
              and os.access(real, os.R_OK | os.X_OK)):
            argv += ["--bind", real, real]
    return argv + ["--proc", "/proc", "--dev", "/dev",
                   "--bind", str(tmp_path), VOLUME + str(tmp_path)]


def test_the_file_tools_keep_out_under_the_other_name(tmp_path):
    """The real tools in a layout where a folder has a second name; the same calls on a project
    work. MUTATION: empty _MAC_ROOT_NAMES - red."""
    tmp_path = tmp_path.resolve()
    if not shutil.which("bwrap") or subprocess.run(
            _namespace(tmp_path) + ["true"], capture_output=True).returncode:
        pytest.skip("needs bubblewrap and unprivileged user namespaces")
    home, data = tmp_path / "home", tmp_path / "home" / "Library" / "vaf"
    shop = home / "Documents" / "VAF_Projects" / "shop"
    shop.mkdir(parents=True)
    data.mkdir(parents=True)
    (home / ".zshrc").write_text("before")
    (shop / "notes.txt").write_text("ordinary text")
    (home / "index.html").write_text("<html></html>")
    (data / "mcp_servers.json").write_text("SECRET-MARKER")
    (home / "Documents" / "link.json").symlink_to(VOLUME + str(data / "mcp_servers.json"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT), env.get("PYTHONPATH")))))
    done = subprocess.run(
        _namespace(tmp_path) + ["--chdir", str(tmp_path), sys.executable, "-c", _CHILD, VOLUME,
                                str(home), str(data)],
        env=env, capture_output=True, text=True, timeout=120)
    assert "ANSWER" in done.stdout, done.stderr[-2000:]
    answer = json.loads(done.stdout.split("ANSWER", 1)[1].splitlines()[0])
    assert (home / ".zshrc").read_text() == "before", answer
    assert "Access denied" in answer["write .zshrc"]
    assert "SECRET-MARKER" not in answer["read state"] + answer["read link"], answer
    assert answer["serve home"].startswith("it is your home folder")
    assert (shop / "index.html").read_text() == "changed", answer
    assert "ordinary text" in answer["read project"]
