# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The test-id hooks of tests/param_ids.py: a long parameter value becomes a label, an id over
the bound stops collection, and the suite's conftest has both wired."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import param_ids
from param_ids import ID_BOUND, overlong_ids, value_id

TESTS = Path(__file__).resolve().parent


def test_a_long_value_becomes_its_head_and_its_length():
    """MUTATION: return None for every value - red; keep the whole escaped value - red."""
    assert value_id("[" * 100000) == "[" * 24 + "...100000chars"
    assert value_id(b"\xd0\xcf" + b"\0" * 518) == "\\xd0\\xcf" + "\\x00" * 4 + "...520bytes"
    assert value_id("x" * 200) is None and value_id(b"x" * 200) is None
    # The escaped length decides, not the written one: 34 characters escape to 204.
    assert value_id("\u4e00" * 33) is None
    assert value_id("\u4e00" * 34) == "\\u4e00" * 4 + "...34chars"
    assert value_id(10 ** 400) is None and value_id(["x" * 5000]) is None
    assert value_id("a\nb" * 100).isascii() and "\n" not in value_id("a\nb" * 100)


def test_the_bound_counts_what_windows_counts():
    """MUTATION: `>=` for `>` - red (2000 refused); count code points - red (the emoji row)."""
    assert overlong_ids(["a" * ID_BOUND]) == []
    assert overlong_ids(["a" * (ID_BOUND + 1), "b"]) == [(ID_BOUND + 1, "a" * (ID_BOUND + 1))]
    surrogates = "\U0001F600" * (ID_BOUND // 2) + "a"       # 1001 code points, 2001 units
    assert overlong_ids([surrogates]) == [(ID_BOUND + 1, surrogates)]


def test_the_suites_conftest_wires_the_collection_hook(request):
    """MUTATION: import only the id hook in tests/conftest.py - red."""
    impls = request.config.pluginmanager.hook.pytest_collection_modifyitems.get_hookimpls()
    assert any(impl.function is param_ids.pytest_collection_modifyitems for impl in impls)


@pytest.mark.parametrize("payload", ["y" * 5000])
def test_a_payload_row_in_this_suite_has_a_short_id(request, payload):
    """MUTATION: drop the id hook from the conftest - red (collection refused at 5000+)."""
    assert request.node.nodeid.endswith("[" + "y" * 24 + "...5000chars]")


def _collect(tmp_path, source):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_sample.py").write_text(source, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(TESTS), env.get("PYTHONPATH")) if p)
    env.pop("PYTEST_ADDOPTS", None)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "param_ids", "-p", "no:cacheprovider",
         "--collect-only", "-q", "-c", str(tmp_path / "pytest.ini"), "--rootdir", str(tmp_path),
         str(tmp_path / "test_sample.py")],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=120)


def test_a_run_refuses_an_overlong_explicit_id_and_names_it(tmp_path):
    """An explicit id is the hook-proof way to a long id; the run stops at collection with exit
    code 4 and names the test, its length and the fix. MUTATION: return without raising - red."""
    run = _collect(tmp_path, (
        "import pytest\n\n"
        "@pytest.mark.parametrize('x', [1], ids=['z' * 3000])\n"
        "def test_row(x):\n    pass\n\n"
        "def test_other():\n    pass\n"))
    out = run.stdout + run.stderr
    assert run.returncode == 4, out
    assert "1 collected test id(s) longer than 2000 characters" in out, out
    assert "3026 units: test_sample.py::test_row[zzz" in out, out
    assert "PYTEST_CURRENT_TEST" in out and "ids=" in out, out


def test_a_run_labels_a_long_row_and_collects_it(tmp_path):
    """The same hooks loaded on their own: a 100,000-character row is collected under a label.
    MUTATION: drop `pytest_make_parametrize_id` from param_ids.py - red (exit 4)."""
    run = _collect(tmp_path, (
        "import pytest\n\n"
        "@pytest.mark.parametrize('text,code', [('[' * 100000, 'bad'), ('ok', None)])\n"
        "def test_rows(text, code):\n    pass\n"))
    out = run.stdout + run.stderr
    assert run.returncode == 0, out[:2000]
    assert "test_sample.py::test_rows[" + "[" * 24 + "...100000chars-bad]" in out, out[:2000]
    assert "test_sample.py::test_rows[ok-None]" in out, out[:2000]
