# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import os
from pathlib import Path

import pytest

from vaf.tools.filesystem import _resolve_folder_alias

HOME = str(Path.home())


def test_alias_with_separator_resolves():
    # Legitimate alias use: 'Documents/<file>' must resolve into the home folder.
    out = _resolve_folder_alias("Documents/report.txt")
    assert os.path.isabs(out) and out.startswith(HOME) and out.endswith("report.txt")


def test_alias_exact_resolves():
    # The bare alias resolves to the folder itself.
    out = _resolve_folder_alias("Documents")
    assert os.path.isabs(out) and out.startswith(HOME)


def test_alias_prefix_without_separator_is_not_rerouted():
    # 'Documentsfile.txt' is a relative FILENAME, not the Documents folder.
    # It must NOT be rerouted into ~/Documents/file.txt.
    out = _resolve_folder_alias("Documentsfile.txt")
    assert out == "Documentsfile.txt"


# ── temp exemption from the blocked-dir screen ────────────────────────────

@pytest.mark.skipif(os.name == "nt", reason=(
    "the class is a POSIX temp-dir spelling; on Windows abspath prefixes a "
    "drive letter, so '/var/...' never matches the absolute-root screens at "
    "all and both asserts test nothing real there"))
def test_macos_temp_spelling_passes_the_blocked_prefix_screen(monkeypatch):
    """macOS hands out temp paths in the /var/folders SYMLINK spelling, which
    the absolute /var entry in BLOCKED_DIRS refused - every staging lane
    (upload funnel, sidebar documents) got "Access denied: /var" back, on
    macOS only, so no local gate could see it. The temp roots are exempt from
    the blocked-dir screen; /var OUTSIDE them stays blocked. Pinned through
    the seam so the class is testable on Linux."""
    import vaf.tools.filesystem as fs
    monkeypatch.setattr(fs, "_TEMP_ROOTS", ("/var/folders",))
    ok, msg = fs.is_safe_path("/var/folders/ab/T/upload.txt")
    assert ok, msg
    ok, _ = fs.is_safe_path("/var/log/system.log")
    assert not ok, "/var outside the temp root must stay blocked"
    # Only the LOCATION screens stand down in temp: the name-based tokens
    # describe what a file IS, and a staged .env stays refused.
    ok, _ = fs.is_safe_path("/var/folders/ab/T/.env")
    assert not ok, "name-based blocks must keep applying inside temp"


def _macos_names(name):
    """The other names of a system folder on a Mac."""
    return [f"/private{name}", f"/System/Volumes/Data/private{name}", name.upper(),
            f"/Private{name.title()}", f"/system/volumes/data/PRIVATE{name}"]


@pytest.mark.skipif(os.name == "nt", reason="abspath prefixes a drive letter on Windows")
@pytest.mark.parametrize("read_only", [True, False])
def test_a_system_folder_is_refused_under_every_name_macos_gives_it(monkeypatch, read_only):
    """The screen compares the folder's one name (`data_stores.one_name`). The host is
    simulated through `Platform.is_macos`. MUTATIONS: leave an entry out of _MAC_ROOT_NAMES, or
    compare `norm` with BLOCKED_DIRS - red."""
    import vaf.tools.filesystem as fs
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: True))
    monkeypatch.setattr(fs, "_TEMP_ROOTS", ("/var/folders/ab/T", "/private/var/folders/ab/T"))
    allowed = []
    for name in ("/etc", "/var"):
        for spelled in (name, *_macos_names(name)):
            allowed += [path for path in (spelled, spelled + "/master.passwd")
                        if fs.is_safe_path(path, read_only=read_only)[0]]
    for spelled in ("/usr/local/bin/x", "/USR/local/bin/x", "/System/Volumes/Data/usr/local/x"):
        allowed += [spelled] if fs.is_safe_path(spelled, read_only=read_only)[0] else []
    assert allowed == []
    # What lies outside them stays open: the shared temporary folder, this account's own one
    # (under each of its names), and a folder that merely shares the first letters.
    for path in ("/private/tmp/x.txt", "/private/var/folders/ab/T/x.txt",
                 "/System/Volumes/Data/private/var/folders/ab/T/x.txt", "/private/etcetera/x",
                 "/Volumes/Disk/etc/x", "/Users/alice/private/var/x"):
        ok, answer = fs.is_safe_path(path, read_only=read_only)
        assert (ok, answer) == (True, path)
    # MUTATION: map the temp roots, but not the path, or the other way round - red.
    ok, _ = fs.is_safe_path("/private/var/folders/zz/T/x.txt", read_only=read_only)
    assert not ok, "another account's temporary folder is a /var path like any other"


@pytest.mark.skipif(os.name == "nt", reason="abspath prefixes a drive letter on Windows")
def test_a_link_to_a_system_folder_is_refused_on_macos(monkeypatch, tmp_path):
    """The re-check asks about the resolved path. MUTATION: leave an entry out of
    _MAC_ROOT_NAMES - red."""
    import vaf.tools.filesystem as fs
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: True))
    link = tmp_path / "notes.txt"
    link.symlink_to("/private/etc/master.passwd")
    assert fs.is_safe_path(str(link), read_only=True) == (False, "Access denied: /etc")


@pytest.mark.skipif(os.name == "nt", reason="abspath prefixes a drive letter on Windows")
def test_a_linux_folder_has_one_name(monkeypatch):
    """Only macOS has further names. MUTATION: drop the platform question in one_name - red."""
    import vaf.tools.filesystem as fs
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: False))
    for path in ("/private/etc/x", "/ETC/x", "/System/Volumes/Data/var/x"):
        assert fs.is_safe_path(path) == (True, path)


# Where vaf/ writes down the names of system folders, and why each copes with a Mac.
_SYSTEM_FOLDER_LISTS = {
    "vaf/tools/filesystem.py": "BLOCKED_DIRS: compared with one_name(path)",
    "vaf/core/folder_mount.py": "SYSTEM_DIRS: bwrap's folders, a lane that runs on Linux only",
    "vaf/core/command_policy.py": "_PROTECTED_ROOTS: read with mac_root_parts",
    "vaf/core/command_reading_frozen.py": "the frozen copy of the list above",
}


def test_every_list_of_system_folders_knows_the_macos_names():
    """A list compared with the path itself is wrong on macOS alone, so no run on Linux or
    Windows shows it. A net for the common shape: a list that names /etc or /var. MUTATION: add
    `_ROOTS = ("/etc", "/usr")` to another module below vaf/ - red."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    found = set()
    for path in sorted((root / "vaf").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "/etc" not in source and "/var" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
                items = {e.value for e in node.elts if isinstance(e, ast.Constant)}
                if items & {"/etc", "/var"}:
                    found.add(path.relative_to(root).as_posix())
    assert found == set(_SYSTEM_FOLDER_LISTS), (
        "a list of system folders was added or has gone. A folder has further names on macOS: "
        "compare vaf.core.data_stores.one_name(path) with the list, or ask is_safe_path, then "
        "add the file here with its reason")


def test_this_platforms_real_temp_dir_is_readable():
    """The invariant behind the seam test, on whatever platform runs this."""
    import tempfile
    import vaf.tools.filesystem as fs
    ok, msg = fs.is_safe_path(os.path.join(tempfile.gettempdir(), "vaf-probe.txt"))
    assert ok, msg
