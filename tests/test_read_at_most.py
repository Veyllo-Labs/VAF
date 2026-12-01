# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`office_package.read_at_most`: a bounded read that allocates for the bytes, not the bound.

``fh.read(limit + 1)`` makes CPython allocate the whole limit before the read. Linux never
touches those pages, so no resident-size check here could see it; a Windows runner's working
set grew 60 to 99 MB per workbook open with a 100 MB limit. The class is guarded statically:
no ``.read(<limit> + 1)`` call in ``vaf/``, with one named exception, an HTTP response capped
at 5 MB in ``vaf/api/mail_routes.py`` (a response object, not a file, and a 5 MB buffer).
"""
import ast
import io
import os
import tracemalloc
from pathlib import Path

import pytest

from vaf.core.office_package import read_at_most

_ROOT = Path(__file__).resolve().parents[1]
_EXCEPTIONS = {"vaf/api/mail_routes.py"}


def _peak(run) -> int:
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    tracemalloc.reset_peak()
    base = tracemalloc.get_traced_memory()[0]
    try:
        run()
        return tracemalloc.get_traced_memory()[1] - base
    finally:
        if not tracing:
            tracemalloc.stop()


def test_a_small_file_under_a_large_limit_allocates_for_its_bytes(tmp_path):
    """MUTATION: read with ``fh.read(limit + 1)`` - red (100 MB peak)."""
    path = tmp_path / "small.bin"
    path.write_bytes(b"x" * 1000)
    got = []
    with open(path, "rb") as fh:
        peak = _peak(lambda: got.append(read_at_most(fh, 100 << 20)))
    assert got == [b"x" * 1000]
    assert peak < (1 << 20), peak


def test_over_the_limit_one_byte_more_is_read(tmp_path):
    path = tmp_path / "big.bin"
    path.write_bytes(bytes(range(256)) * 10)
    with open(path, "rb") as fh:
        assert read_at_most(fh, 100) == (bytes(range(256)) * 10)[:101]
    with open(path, "rb") as fh:
        assert read_at_most(fh, 2560) == bytes(range(256)) * 10


def test_it_reads_from_where_the_handle_stands(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"abcdefghij")
    with open(path, "rb") as fh:
        fh.seek(3)
        assert read_at_most(fh, 100) == b"defghij"
        fh.seek(3)
        assert read_at_most(fh, 2) == b"def"


def test_a_file_that_grew_since_its_size_was_read_is_read_on(tmp_path, monkeypatch):
    """The size from fstat is a hint: a file larger than it by now is read on up to the
    bound. Simulated by an fstat that reports 4 of 10 bytes. MUTATION: return the first
    buffer whatever it held - red."""
    path = tmp_path / "f.bin"
    path.write_bytes(b"0123456789")
    real = os.fstat

    class _Small:
        def __init__(self, st):
            self.st_size = 4
            self._st = st

    monkeypatch.setattr(os, "fstat", lambda fd: _Small(real(fd)))
    with open(path, "rb") as fh:
        assert read_at_most(fh, 100) == b"0123456789"
    with open(path, "rb") as fh:
        assert read_at_most(fh, 6) == b"0123456"


@pytest.mark.parametrize("data, limit, expected", [
    (b"", 5, b""), (b"abc", 5, b"abc"), (b"abcdefgh", 5, b"abcdef"),
    (b"x" * (3 << 20), 5 << 20, b"x" * (3 << 20)),
], ids=["empty", "under", "over", "three pieces"])
def test_a_handle_without_a_size_is_read_in_pieces(data, limit, expected):
    """A handle with no file behind it (a pipe, a buffer) is read in 1 MB pieces up to one
    byte past the bound. MUTATION: stop after the first piece - red (the 3 MB case)."""
    assert read_at_most(io.BytesIO(data), limit) == expected


def _bounded_reads(source: str) -> list:
    """Lines of ``<x>.read(<expr> + 1)`` calls, outside ``read_at_most`` itself (which reads
    the file's own size plus one)."""
    tree = ast.parse(source)
    inside = {id(node) for func in ast.walk(tree)
              if isinstance(func, ast.FunctionDef) and func.name == "read_at_most"
              for node in ast.walk(func)}
    found = []
    for node in ast.walk(tree):
        if id(node) not in inside and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "read" and len(node.args) == 1:
            arg = node.args[0]
            if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add) \
                    and isinstance(arg.right, ast.Constant) and arg.right.value == 1:
                found.append(node.lineno)
    return found


def test_no_read_of_a_bound_plus_one_in_vaf():
    """MUTATION: put ``fh.read(max_bytes + 1)`` back in workbook_recalc.run_soffice - red;
    drop the exception - red."""
    wrong = []
    for path in sorted((_ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(_ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        if ".read(" in text and rel not in _EXCEPTIONS:
            wrong += [f"{rel}:{line}" for line in _bounded_reads(text)]
    assert wrong == [], ("read with office_package.read_at_most(fh, limit): read(limit + 1) "
                         "allocates the whole limit first", wrong)
    for rel in _EXCEPTIONS:
        assert _bounded_reads((_ROOT / rel).read_text(encoding="utf-8")), (
            f"{rel} no longer reads a bound plus one: drop it from the exceptions")


@pytest.mark.parametrize("source, hits", [
    ("data = fh.read(max_bytes + 1)\n", 1),
    ("data = self._fh.read(self.max_bytes + 1)\n", 1),
    ("data = r.read(5 * 1024 * 1024 + 1)\n", 1),
    ("data = fh.read(1 << 20)\n", 0),
    ("data = read_at_most(fh, max_bytes)\n", 0),
    ("data = fh.read(n - 1)\n", 0),
    ("def read_at_most(fh, limit):\n    return fh.read(size + 1)\n", 0),
    ("def other(fh, limit):\n    return fh.read(size + 1)\n", 1),
])
def test_bounded_read_spellings(source, hits):
    assert len(_bounded_reads(source)) == hits
