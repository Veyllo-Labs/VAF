# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`office_package.read_at_most`: a bounded read that allocates for the bytes, not the bound.

``fh.read(limit + 1)`` makes CPython allocate the whole limit before the read. Linux never
touches those pages, so no resident-size check here could see it; a Windows runner's working
set grew 60 to 99 MB per workbook open with a 100 MB limit (this allocation is the inferred
cause, until a Windows run confirms it). The class is guarded statically:
no ``read``, ``read1`` or ``pread`` call in ``vaf/`` whose size is a sum with 1
(``fh.read(limit + 1)``, ``fh.read(1 + limit)``, ``os.read(fd, limit + 1)``,
``fh.read1(limit + 1)``, ``os.pread(fd, limit + 1, offset)``, as a keyword too), with one
named exception counted exactly: the one read of an HTTP response capped at 5 MB in
``vaf/api/mail_routes.py`` (a response object, not a file, and a 5 MB buffer). The helper
itself, which reads a file's own size plus one, is exempt in ``vaf/core/office_package.py``
only. Named boundary: a bound computed into a name first (``want = limit + 1;
fh.read(want)``), any other addend than 1, and ``readinto`` are not seen.
"""
import ast
import io
import os
import tracemalloc
from pathlib import Path

import pytest

from vaf.core.office_package import read_at_most

_ROOT = Path(__file__).resolve().parents[1]
# file -> how many such reads it may hold, exactly.
_EXCEPTIONS = {"vaf/api/mail_routes.py": 1}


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


def test_a_file_over_the_limit_peaks_at_the_limit(tmp_path):
    """The refused case: a file larger than the limit is read as one buffer of the limit
    plus one byte, never as pieces joined into a second copy. MUTATION: read it in pieces
    and join them - red (twice the limit)."""
    limit = 8 << 20
    path = tmp_path / "big.bin"
    path.write_bytes(b"y" * (limit + 4096))
    got = []
    with open(path, "rb") as fh:
        peak = _peak(lambda: got.append(read_at_most(fh, limit)))
    assert len(got[0]) == limit + 1
    assert peak < limit * 5 // 4, peak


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


def _plus_one(node) -> bool:
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and any(
        isinstance(side, ast.Constant) and side.value == 1 for side in (node.left, node.right))


_HELPER_HOME = "vaf/core/office_package.py"


def _bounded_reads(source: str, helper_home: bool = False) -> list:
    """Lines of ``read``/``read1`` calls whose size (the last positional argument, or a
    keyword) and ``pread`` calls whose size (the second argument) is a sum with 1; with
    ``helper_home``, outside ``read_at_most`` itself, which reads the file's own size plus
    one."""
    tree = ast.parse(source)
    inside = {id(node) for func in ast.walk(tree)
              if helper_home and isinstance(func, ast.FunctionDef)
              and func.name == "read_at_most"
              for node in ast.walk(func)}
    found = []
    for node in ast.walk(tree):
        if id(node) in inside or not isinstance(node, ast.Call) \
                or not isinstance(node.func, ast.Attribute) \
                or node.func.attr not in ("read", "read1", "pread"):
            continue
        if node.func.attr == "pread":
            sizes = node.args[1:2] + [kw.value for kw in node.keywords if kw.arg == "n"]
        else:
            sizes = node.args[-1:] + [kw.value for kw in node.keywords]
        if any(_plus_one(size) for size in sizes):
            found.append(node.lineno)
    return found


def _offenders(sources) -> list:
    """``file:line`` of every bounded read in ``(relative path, text)`` pairs, the named
    exceptions left to their count. The text filter only skips files that cannot hold any
    ``read``, ``read1`` or ``pread`` call."""
    wrong = []
    for rel, text in sources:
        if "read" in text and rel not in _EXCEPTIONS:
            wrong += [f"{rel}:{line}" for line in _bounded_reads(text, rel == _HELPER_HOME)]
    return wrong


def test_the_scan_sees_a_file_whose_only_bounded_read_is_read1_or_pread():
    """A file without any ``.read(`` still holds ``read1`` or ``pread``. MUTATION: filter
    files on ``.read(`` - red."""
    assert _offenders([("vaf/x.py", "data = os.pread(fd, limit + 1, 0)\n"),
                       ("vaf/y.py", "data = fh.read1(limit + 1)\n")]) == ["vaf/x.py:1",
                                                                         "vaf/y.py:1"]


def test_no_read_of_a_bound_plus_one_in_vaf():
    """MUTATION: put ``fh.read(max_bytes + 1)`` back in workbook_recalc.run_soffice - red;
    drop the exception - red; a second such read in mail_routes.py - red."""
    wrong = _offenders(
        (path.relative_to(_ROOT).as_posix(), path.read_text(encoding="utf-8", errors="replace"))
        for path in sorted((_ROOT / "vaf").rglob("*.py")))
    assert wrong == [], ("read with office_package.read_at_most(fh, limit): read(limit + 1) "
                         "allocates the whole limit first", wrong)
    for rel, allowed in _EXCEPTIONS.items():
        found = len(_bounded_reads((_ROOT / rel).read_text(encoding="utf-8")))
        assert found == allowed, (f"{rel} holds {found} reads of a bound plus one, {allowed} "
                                  "allowed: use read_at_most, or lower the exception")


@pytest.mark.parametrize("source, hits", [
    ("data = fh.read(max_bytes + 1)\n", 1),
    ("data = self._fh.read(self.max_bytes + 1)\n", 1),
    ("data = r.read(5 * 1024 * 1024 + 1)\n", 1),
    ("data = fh.read(1 << 20)\n", 0),
    ("data = read_at_most(fh, max_bytes)\n", 0),
    ("data = fh.read(n - 1)\n", 0),
    ("def read_at_most(fh, limit):\n    return fh.read(size + 1)\n", 1),
    ("def other(fh, limit):\n    return fh.read(size + 1)\n", 1),
    ("data = fh.read(1 + limit)\n", 1),
    ("data = os.read(fd, limit + 1)\n", 1),
    ("data = fh.read(size=limit + 1)\n", 1),
    ("data = os.read(fd + 1, 4096)\n", 0),
    ("want = limit + 1\ndata = fh.read(want)\n", 0),
    ("data = fh.read1(limit + 1)\n", 1),
    ("data = os.pread(fd, limit + 1, 0)\n", 1),
    ("data = os.pread(fd, 4096, offset + 1)\n", 0),
])
def test_bounded_read_spellings(source, hits):
    """Outside the helper's own module every spelling counts, a function named
    ``read_at_most`` included. MUTATION: stop matching read1 - red; read pread's offset as
    its size - red; exempt ``read_at_most`` in every file - red."""
    assert len(_bounded_reads(source)) == hits


def test_only_the_helpers_own_module_exempts_it():
    """MUTATION: drop the exemption in office_package.py - red (the tree test)."""
    helper = "def read_at_most(fh, limit):\n    return fh.read(size + 1)\n"
    assert _bounded_reads(helper, helper_home=True) == []
    assert _bounded_reads(helper, helper_home=False) == [2]
