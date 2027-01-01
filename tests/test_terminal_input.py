# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Who a program may ask: `person_can_type` (vaf/core/terminal_input.py).

On Windows `isatty()` is true for `NUL`, so a start without input waited for a password for ever.
"""
import ast
import io
import os
from pathlib import Path

import pytest

from vaf.core import terminal_input

ROOT = Path(__file__).resolve().parents[1] / "vaf"


class _Stdin:
    def __init__(self, tty=True, fd=7):
        self._tty, self._fd = tty, fd

    def isatty(self):
        if isinstance(self._tty, Exception):
            raise self._tty
        return self._tty

    def fileno(self):
        if isinstance(self._fd, Exception):
            raise self._fd
        return self._fd


def _said(monkeypatch, stdin, console=None, windows=True):
    asked = []

    def _console(fd):
        asked.append(fd)
        if isinstance(console, Exception):
            raise console
        return console
    monkeypatch.setattr(terminal_input, "_is_console", _console)
    monkeypatch.setattr("sys.stdin", stdin)
    return terminal_input.person_can_type(windows), asked


def test_on_windows_the_console_decides(monkeypatch):
    """`NUL` says tty and is no console. When the console cannot be asked, or the stand-in has no
    file number, `isatty` stands. MUTATION: drop the console question - red."""
    assert _said(monkeypatch, _Stdin(), console=False) == (False, [7])
    assert _said(monkeypatch, _Stdin(), console=True) == (True, [7])
    assert _said(monkeypatch, _Stdin(), console=OSError("no handle")) == (True, [7])
    assert _said(monkeypatch, _Stdin(fd=io.UnsupportedOperation("fileno")), console=False) == (True, [])


def test_what_is_no_terminal_asks_nobody(monkeypatch):
    """A pipe, a closed stdin, none at all, a stand-in without the method. Elsewhere than on
    Windows `isatty` is enough. MUTATION: ask the console first - red."""
    for stdin in (_Stdin(tty=False), _Stdin(tty=ValueError("closed")), None, object()):
        assert _said(monkeypatch, stdin, console=True) == (False, [])
    assert _said(monkeypatch, _Stdin(), console=False, windows=False) == (True, [])


def test_the_null_device_is_nobody(monkeypatch):
    """The real one of this system, on the Windows runner `NUL`."""
    with open(os.devnull) as nothing:
        monkeypatch.setattr("sys.stdin", nothing)
        assert terminal_input.person_can_type() is False


def _asks_stdin(source):
    """`sys.stdin.isatty()`, also of a name it was kept under."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr == "isatty":
            if "stdin" in ast.unparse(node.value):
                yield node.lineno


def test_nobody_else_asks_stdin_itself():
    """MUTATION: ask `sys.stdin.isatty()` in one of the doors again - red."""
    assert list(_asks_stdin("import sys\nsys.stdin.isatty()\nsys.stdout.isatty()\n")) == [2]
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if "vendor" in path.parts or name == "core/terminal_input.py":
            continue
        source = path.read_bytes().decode("utf-8")
        if "isatty" in source:
            found += [f"{name}:{line}" for line in _asks_stdin(source)]
    assert found == []
