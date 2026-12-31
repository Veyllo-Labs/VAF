# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Coder explicit-path handling: FILE paths must never become project directories.

Live incident 2026-07-11 (runs 9db44519 / afb0e5f7): a task text contained the
deliverable FILE path .../marktmodell_juli2026.html; the bare-path regex used it
as base_dir. Run 1 crashed (os.makedirs on an existing file), run 2 created a
DIRECTORY named like the file and nested the real HTML inside it. These tests pin
the fix: extraction keeps file extensions and stops at quotes, file-shaped paths
split into (dirname, target-file hint), and _ensure_git_repo refuses non-dirs.
"""
import os
import tempfile
from pathlib import Path

import pytest

from vaf.tools.coder import (
    CodingAgentTool,
    _extract_explicit_task_path,
    _looks_like_file_path,
    _split_explicit_path,
)


# ── _looks_like_file_path ────────────────────────────────────────────────────

def test_existing_file_is_file_path(tmp_path):
    f = tmp_path / "artifact.bin"  # extension NOT in the allowlist
    f.write_text("x")
    assert _looks_like_file_path(str(f)) is True


def test_existing_directory_wins_even_with_file_like_name(tmp_path):
    d = tmp_path / "marktmodell_juli2026.html"
    d.mkdir()
    assert _looks_like_file_path(str(d)) is False


def test_nonexistent_with_known_extension_is_file():
    assert _looks_like_file_path("/nonexistent/dir/page.html") is True
    assert _looks_like_file_path("/nonexistent/dir/chart.svg") is True


def test_nonexistent_without_known_extension_is_directory():
    assert _looks_like_file_path("/nonexistent/dir/myproject") is False
    assert _looks_like_file_path("/nonexistent/dir/project.v2") is False
    assert _looks_like_file_path("/nonexistent/dir/site.backup") is False


def test_dot_directories_stay_directories():
    # splitext(".vaf") == (".vaf", "") - never a file target
    assert _looks_like_file_path("/nonexistent/.vaf") is False


def test_empty_and_none_are_not_file_paths():
    assert _looks_like_file_path("") is False
    assert _looks_like_file_path(None) is False


# ── _split_explicit_path ─────────────────────────────────────────────────────

def test_split_file_path_into_dirname_and_hint():
    d, hint = _split_explicit_path("/home/user/Documents/VAF_Projects/u1/chat1/marktmodell_juli2026.html")
    assert d == "/home/user/Documents/VAF_Projects/u1/chat1"
    assert hint == "marktmodell_juli2026.html"


def test_split_directory_path_unchanged():
    d, hint = _split_explicit_path("/home/user/Documents/VAF_Projects/u1/myproject")
    assert d == "/home/user/Documents/VAF_Projects/u1/myproject"
    assert hint == ""


def test_split_windows_file_path_on_any_host():
    d, hint = _split_explicit_path(r"C:\Users\alice\Documents\proj\site.html")
    assert d == r"C:\Users\alice\Documents\proj"
    assert hint == "site.html"


def test_split_non_string_is_coerced():
    # str(Path(...)) yields backslashes on Windows - compare separator-neutrally
    # (the coercion itself, not the separator style, is under test here).
    d, hint = _split_explicit_path(Path("/nonexistent/dir/page.html"))
    assert d.replace("\\", "/") == "/nonexistent/dir"
    assert hint == "page.html"


# ── _extract_explicit_task_path ──────────────────────────────────────────────

def test_phrase_form_keeps_file_extension():
    # Pre-fix the phrase char class excluded '.', truncating '/data/proj/site.html'
    # to '/data/proj/site'.
    got = _extract_explicit_task_path("Write it in directory /data/proj/site.html please")
    assert got == "/data/proj/site.html"


def test_bare_unix_path_stops_at_quotes():
    # Pre-fix \S+ swallowed the closing quote: '/home/x/proj/site.html"' survived rstrip.
    got = _extract_explicit_task_path('Speichere unter "/home/user/proj/site.html".')
    assert got == "/home/user/proj/site.html"


def test_bare_windows_path_keeps_extension():
    # Pre-fix the Windows arm excluded '.', truncating the extension away.
    got = _extract_explicit_task_path(r"speichere unter C:\Users\alice\Documents\proj\site.html")
    assert got == r"C:\Users\alice\Documents\proj\site.html"


def test_incident_task_text_extracts_full_file_path():
    # Same shape as the live incident task, but under a guaranteed-nonexistent
    # root: on the incident machine the original path EXISTS as a directory
    # (the bug's leftover), and an existing directory deliberately wins over the
    # extension heuristic (continue-project case).
    task = (
        "Erstelle eine vollständige, standalone HTML-Datei und speichere sie unter "
        "/home/nobody9x/Documents/VAF_Projects/ab12cd34/green123456/marktmodell_juli2026.html"
    )
    got = _extract_explicit_task_path(task)
    assert got == "/home/nobody9x/Documents/VAF_Projects/ab12cd34/green123456/marktmodell_juli2026.html"
    d, hint = _split_explicit_path(got)
    assert d == "/home/nobody9x/Documents/VAF_Projects/ab12cd34/green123456"
    assert hint == "marktmodell_juli2026.html"


def test_trailing_punctuation_is_stripped():
    assert _extract_explicit_task_path("files go to /home/x/proj, thanks") == "/home/x/proj"
    assert _extract_explicit_task_path("save at /home/x/proj/site.html.") == "/home/x/proj/site.html"


def test_directory_phrase_still_works():
    got = _extract_explicit_task_path("arbeite im Verzeichnis /home/x/myproject bitte")
    assert got == "/home/x/myproject"


def test_no_path_returns_none():
    assert _extract_explicit_task_path("Create a new website about dogs") is None
    assert _extract_explicit_task_path("") is None
    assert _extract_explicit_task_path(None) is None


@pytest.mark.parametrize("task, macos, elsewhere", [
    ("make the title blue in /Users/alice/Sites/shop/index.html",
     "/Users/alice/Sites/shop/index.html", None),
    ('save it under "/Volumes/Disk/site/index.html".', "/Volumes/Disk/site/index.html", None),
    ("read (/Volumes/Disk/site/a.html), then go on", "/Volumes/Disk/site/a.html", None),
    # A folder name inside a path is not where that path begins.
    ("change it in /Users/alice/tmp/site", "/Users/alice/tmp/site", "/tmp/site"),
    ("change /private/tmp/site/index.html", "/private/tmp/site/index.html",
     "/tmp/site/index.html"),
    ("fix storage/private/key.txt and app/Users/user/list.php", None, None),
    ("copy https://example.com/Users/alice/page", None, None),
    ("work in ~/private/notes and ../Users/x", None, None),
    # What every system finds is found there too, and the first path in the text wins.
    ("use /tmp/a/x.html and /Users/alice/b", "/tmp/a/x.html", "/tmp/a/x.html"),
    (r"speichere unter C:\Users\alice\site.html", r"C:\Users\alice\site.html",
     r"C:\Users\alice\site.html"),
])
def test_a_macos_path_in_the_task_is_found_on_macos(monkeypatch, task, macos, elsewhere):
    """A path below /Users was not seen as one, so "change this file" started an empty project,
    or, with a folder named tmp or home in it, was cut to its tail and worked there. MUTATIONS: use
    _TASK_PATH_BARE_RE on every system; drop the lookbehind; use the macOS form everywhere -
    red."""
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: True))
    assert _extract_explicit_task_path(task) == macos
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: False))
    assert _extract_explicit_task_path(task) == elsewhere


@pytest.mark.parametrize("task, path", [
    ('save it under "/mnt/My Disk/site/index.html".', "/mnt/My Disk/site/index.html"),
    ("fix the header in '/home/user/My Project' please", "/home/user/My Project"),
    ('look into "/mnt/My Disk - Backup/site"', "/mnt/My Disk - Backup/site"),
    ('work in "/home/user/Bob\'s site/a (old)"', "/home/user/Bob's site/a (old)"),
    (r'open "C:\Users\alice\My Site\index.html"', r"C:\Users\alice\My Site\index.html"),
    ('use /tmp/a.html, not "/mnt/My Disk/b.html"', "/tmp/a.html"),
    # Without a blank, or without the closing quote, as before.
    ('save it as "/home/user/site.html."', "/home/user/site.html"),
    ('see "/home/user/my notes', "/home/user/my"),
    # A command line between quotes is no path.
    ('run "/home/user/run.sh -v" there', "/home/user/run.sh"),
    ('run "/home/user/run.sh --all" there', "/home/user/run.sh"),
    ('run "/home/user/run.sh /tmp/x" there', "/home/user/run.sh"),
])
@pytest.mark.parametrize("mac", [True, False])
def test_a_quoted_path_keeps_its_blanks_on_every_system(monkeypatch, mac, task, path):
    """MUTATIONS: read the quoted form nowhere, or whatever comes first in the text, or a
    command line as one path - red."""
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: mac))
    assert _extract_explicit_task_path(task) == path


def test_a_quoted_disk_of_a_mac_keeps_its_blanks(monkeypatch):
    """MUTATION: use the other systems' quoted form on macOS - red."""
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "is_macos", staticmethod(lambda: True))
    assert _extract_explicit_task_path('save it under "/Volumes/My Disk/site/index.html"') == \
        "/Volumes/My Disk/site/index.html"


# ── _ensure_git_repo guard ───────────────────────────────────────────────────

def test_ensure_git_repo_refuses_file_path(tmp_path):
    # Pre-fix subprocess(cwd=<file>) raised NotADirectoryError (uncaught).
    f = tmp_path / "not_a_dir.html"
    f.write_text("x")
    CodingAgentTool()._ensure_git_repo(str(f))  # must not raise
    assert not (tmp_path / ".git").exists()


def test_ensure_git_repo_refuses_nonexistent_path(tmp_path):
    CodingAgentTool()._ensure_git_repo(str(tmp_path / "missing"))  # must not raise


# ── a file where the project folder should be: run()'s graceful fallback ─────

@pytest.mark.parametrize("handles", [True, False], ids=["handles", "by path"])
def test_a_file_in_the_way_is_a_reason_and_not_a_traceback(tmp_path, monkeypatch, handles):
    """MUTATION: only `OSError` in `_make_project_folder` - red (without folder handles it is a
    `PathEscape`)."""
    from vaf.core import path_jail
    from vaf.tools.coder import _make_project_folder
    monkeypatch.setattr(path_jail, "_DIR_FD", handles and path_jail._DIR_FD)
    root = os.path.realpath(tmp_path)
    blocker = os.path.join(root, "page.html")
    Path(blocker).write_text("placeholder")
    assert _make_project_folder(blocker)
    assert _make_project_folder(os.path.join(blocker, "sub"))
    assert _make_project_folder(os.path.join(root, "new", "deeper")) == ""
    assert sorted(os.listdir(root)) == ["new", "page.html"]
