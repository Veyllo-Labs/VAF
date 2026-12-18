# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Test ids stay labels: a long parameter value never becomes the id, and no id may grow past
a bound. Both hooks are imported by tests/conftest.py; `-p param_ids` loads them on their own.

WHY. pytest writes the id of the running test into PYTEST_CURRENT_TEST at setup, call and
teardown, and Windows refuses an environment variable whose name=value is longer than 32767
UTF-16 units (CPython raises ValueError in putenv). By default pytest builds the id of a
`parametrize` row from the row's strings and bytes, escaped, so an id grows with its payload,
and a test whose row is a 100,000-character frame errors at setup and teardown on the Windows
runner alone. That happened three times, each fixed by hand: named ids for 65 K-character lines
(tests/test_room_residuals.py), an `ids=` list beside a 32768-character cell value
(tests/test_workbook_edit.py), and the deep-nesting rows of tests/test_ws_protocol.py, which
scripts/hostile_env.py's long env value axis refused. Measured over the 25504 collected tests
before these hooks: seven ids over 2000 characters (100057, 50057, 30071, 5098, 5057, 2364,
2245), every one built from a payload; the longest id without a payload in it had 1693.

THE TWO HOOKS.
- `pytest_make_parametrize_id`: a string or bytes value whose escaped form is longer than
  VALUE_ID_CHARS becomes its first LABEL_HEAD_CHARS plus its length, so a row no longer needs
  its own `ids=`. pytest asks this hook only after an explicit `ids=`, which still wins.
- `pytest_collection_modifyitems`: collection stops with a usage error naming every id over
  ID_BOUND UTF-16 units, so an explicit long id, a long `pytest.param(id=...)`, a long name or
  many medium values fail on every OS, in the first lane, instead of on Windows.

Named boundary: a value of another type (an int with thousands of digits, a long enum name)
keeps pytest's own id; the bound still catches it.
"""
from __future__ import annotations

import pytest

# The escaped length above which a value is replaced by a label in its test id.
VALUE_ID_CHARS = 200
# How much of a long value the label keeps.
LABEL_HEAD_CHARS = 24
# The longest test id a collection accepts, in UTF-16 units. Windows' own limit leaves the id
# 32767 - len("PYTEST_CURRENT_TEST=") - len(" (teardown)") = 32736 units; the bound is far
# below that, so an id that grows with a payload fails long before it reaches Windows.
ID_BOUND = 2000


def _escaped(value: str | bytes) -> str:
    """The value as pytest prints it in an id: ASCII, every control character escaped."""
    if isinstance(value, bytes):
        return repr(value)[2:-1]
    return value.encode("unicode_escape").decode("ascii")


def value_id(value: object) -> str | None:
    """A label for a long string or bytes value, or None to keep pytest's own id."""
    if not isinstance(value, (str, bytes)):
        return None
    escaped = _escaped(value)
    if len(escaped) <= VALUE_ID_CHARS:
        return None
    unit = "bytes" if isinstance(value, bytes) else "chars"
    return f"{escaped[:LABEL_HEAD_CHARS]}...{len(value)}{unit}"


def utf16_units(text: str) -> int:
    """The length Windows measures: a character outside the BMP counts twice."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def overlong_ids(nodeids) -> list[tuple[int, str]]:
    """(units, id) for every id longer than ID_BOUND UTF-16 units, in the given order."""
    found = []
    for nodeid in nodeids:
        units = utf16_units(nodeid)
        if units > ID_BOUND:
            found.append((units, nodeid))
    return found


def pytest_make_parametrize_id(config, val, argname):
    return value_id(val)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Runs before `-k` and `-m` deselect, so a long id fails even in a run that skips it."""
    found = overlong_ids(item.nodeid for item in items)
    if not found:
        return
    lines = [f"  {units} units: {nodeid[:160]}" + ("..." if len(nodeid) > 160 else "")
             for units, nodeid in found]
    raise pytest.UsageError(
        f"{len(found)} collected test id(s) longer than {ID_BOUND} characters "
        f"(tests/param_ids.py). pytest writes the running test's id into PYTEST_CURRENT_TEST "
        f"and Windows refuses an environment variable over 32767 characters, so such a test "
        f"errors at setup and teardown on Windows. Give it a short label: `ids=` on the "
        f"parametrize, `pytest.param(..., id=...)`, or a shorter name.\n" + "\n".join(lines))
