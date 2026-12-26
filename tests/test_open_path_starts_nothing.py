# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`Platform.open_path` shows a folder and starts nothing, whatever it is called.

VAF opens the folder of a finished project, a report or its automations. A model chose the
names in it and wrote the files, and each system has names that "open" runs: a folder ``x.app``
on macOS, a ``.bat`` on Windows, a ``.desktop`` on some Linux desktops."""
import ast
import os
from pathlib import Path

import pytest

from vaf.core.platform import Platform

_VAF = Path(__file__).resolve().parents[1] / "vaf"


@pytest.fixture
def system(monkeypatch):
    """Which system this is, and what it was asked to open."""
    import subprocess
    opened = []
    monkeypatch.setattr(subprocess, "Popen", lambda command, **_kw: opened.append(command))
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(["startfile", path]), raising=False)
    monkeypatch.setattr(Platform, "which", staticmethod(lambda name, **_kw: f"/usr/bin/{name}"))

    def be(name):
        for system in ("macos", "windows", "linux"):
            monkeypatch.setattr(Platform, f"is_{system}", staticmethod(lambda s=system: s == name))
        return opened
    return be


@pytest.mark.parametrize("name", ["site", "Game.app", "Run.workflow", "tool.command", "a.pkg"])
def test_a_mac_selects_the_folder_and_never_opens_it(system, tmp_path, name):
    """MUTATION: `open` without -R - red."""
    opened = system("macos")
    (tmp_path / name).mkdir()
    assert Platform.open_path(tmp_path / name)
    assert opened == [["open", "-R", str(tmp_path / name)]]


@pytest.mark.parametrize("where, command", [("windows", "startfile"), ("linux", "xdg-open")])
def test_the_others_get_the_folder_and_never_a_file(system, tmp_path, where, command):
    """MUTATION: hand the file over - red."""
    opened = system(where)
    for name in ("run.bat", "run.js", "x.desktop", "page.html", "report.pdf", "run.sh"):
        (tmp_path / name).write_text("x")
        assert Platform.open_path(tmp_path / name)
        assert Platform.open_path(tmp_path)
    # With a separator at the end: "demo" beside a "demo.bat" could mean either on Windows.
    shown = os.path.join(str(tmp_path), "") if where == "windows" else str(tmp_path)
    assert opened == [[command, shown]] * 12


def test_without_a_file_manager_nothing_is_opened(system, tmp_path, monkeypatch):
    """A text browser would take over the terminal. MUTATION: hand the folder to the web
    browser - red."""
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    for where in ("macos", "linux"):
        opened = system(where)
        monkeypatch.setattr(Platform, "which", staticmethod(lambda _name, **_kw: None))
        assert not Platform.open_path(tmp_path)
        assert opened == []


def test_nothing_there_is_nothing_shown(system, tmp_path):
    """MUTATION: show the folder above a missing path - red."""
    for where in ("macos", "windows", "linux"):
        assert not Platform.open_path(tmp_path / "gone")
        assert system(where) == []


def test_there_is_one_place_that_opens_a_folder():
    """MUTATION: `subprocess.Popen(["open", folder])` or os.startfile anywhere else - red."""
    found = set()
    for path in _VAF.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            first = node.elts[0] if isinstance(node, ast.List) and node.elts else None
            if (isinstance(first, ast.Constant) and first.value in ("open", "xdg-open", "explorer")
                    or isinstance(node, ast.Attribute) and node.attr == "startfile"):
                found.add(path.relative_to(_VAF).as_posix())
    # service_stack starts Docker Desktop by its own fixed name.
    assert found == {"core/platform.py", "core/service_stack.py"}
