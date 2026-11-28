# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The shared memory admission rule (vaf/core/memory_admission.py): the browser pool and the
workbook pool size themselves with one rule, one reader of their settings and one parser of
a count."""
import ast
import sys
from pathlib import Path

import pytest

from vaf.core import memory_admission as ma

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("baseline", [1, 2])
def test_the_rule_table(baseline):
    """fixed is floor-only, auto is the larger of the baseline and the reservation, clamped
    to the ceiling, and off admits nothing. MUTATION: hard-code the baseline to 2 - red at
    baseline 1."""
    def room(*args, reserve=2048):
        return ma.admission_room(*args, reserve_mb=reserve, baseline=baseline)
    assert room("off", 0, 0, 99999, 2500) == 0
    assert room("fixed", 4, 1, 2600, 2500) == 3
    assert room("fixed", 4, 1, 2400, 2500) == 0
    assert room("fixed", 4, 1, None, 2500) == 3
    assert room("auto", 16, 0, 2600, 2500) == baseline       # the baseline
    assert room("auto", 16, 0, 2400, 2500) == 0              # below the floor: nothing
    assert room("auto", 16, 0, None, 2500) == baseline       # no reading: the baseline
    assert room("auto", 16, baseline, None, 2500) == 0
    assert room("auto", 16, 1, 2500 + 4 * 2048, 2500) == 3   # four caps, one taken
    assert room("auto", 16, 0, 10_000_000, 2500) == 16       # the ceiling
    assert room("auto", 1, 0, 2600, 2500) == 1               # a ceiling below the baseline
    # The workbook pool's numbers: a cap of 1,024 MB plus 64, a floor of 512, at most 8.
    assert room("auto", 8, 0, 2500, 512, reserve=1088) == max(baseline, 1)
    assert room("auto", 8, 1, 512 + 3 * 1088, 512, reserve=1088) == 2
    assert room("auto", 8, 0, 45_000, 512, reserve=1088) == 8


def test_the_browser_pool_keeps_its_numbers():
    """The browser pool's names delegate: its rule is this rule with a 2 GB reservation and a
    baseline of two."""
    from vaf.core import browser_pool as bp
    assert bp.admission_room("auto", 16, 0, 2600, 2500) == 2
    assert bp.admission_room("auto", 16, 1, 2500 + 4 * 2048, 2500) == 3
    assert bp.admission_room.keywords == {"reserve_mb": bp.INSTANCE_MEMORY_MB,
                                          "baseline": bp.AUTO_BASELINE}
    assert bp.admission_room.func is ma.admission_room


@pytest.mark.parametrize("raw, parsed", [
    (None, ("auto", 8)), ("auto", ("auto", 8)), (" AUTO ", ("auto", 8)), ("x", ("auto", 8)),
    (3, ("fixed", 3)), ("3", ("fixed", 3)), (" 12 ", ("fixed", 12)), (0, ("off", 0)),
    ("0", ("off", 0)), (-2, ("off", 0)), (True, ("fixed", 1)), (2.9, ("fixed", 2)),
])
def test_a_count_setting(raw, parsed):
    assert ma.parse_count(raw, 8) == parsed


def test_the_environment_wins_and_a_zero_stays_zero(monkeypatch):
    """The env var first, then the config key; an explicit 0 is a value, never folded into a
    default; an empty env var does not count."""
    seen = []

    def config(key):
        seen.append(key)
        return 7

    monkeypatch.setenv("VAF_TEST_KNOB", "0")
    assert ma.setting("VAF_TEST_KNOB", "test_knob", config_get=config) == "0"
    assert seen == []
    monkeypatch.setenv("VAF_TEST_KNOB", "  ")
    assert ma.setting("VAF_TEST_KNOB", "test_knob", config_get=config) == 7
    assert seen == ["test_knob"]
    monkeypatch.setattr(ma, "config_get", lambda key: 0)
    assert ma.setting("VAF_TEST_KNOB", "test_knob") == 0


def test_free_memory_on_linux_is_the_containers_reading(monkeypatch):
    """On Linux the reading the browser pool's tests patch; psutil only elsewhere."""
    if not sys.platform.startswith("linux"):
        pytest.skip("the Linux branch")
    monkeypatch.setattr("vaf.core.containers.mem_available_mb", lambda: 4242)
    assert ma.host_mem_available_mb() == 4242


def test_free_memory_off_linux_comes_from_psutil(monkeypatch):
    pytest.importorskip("psutil")
    import psutil
    monkeypatch.setattr(ma.sys, "platform", "darwin")

    class _Memory:
        available = 3 * 1024 * 1024 * 1024

    monkeypatch.setattr(psutil, "virtual_memory", lambda: _Memory())
    assert ma.host_mem_available_mb() == 3072


def test_one_admission_rule():
    """The rule exists once in vaf/: every pool that sizes itself by free memory reads it.
    MUTATION: give browser_pool its own `def admission_room` again - red."""
    defined = []
    for path in sorted((REPO / "vaf").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name == "admission_room":
                defined.append(path.relative_to(REPO).as_posix())
    assert defined == ["vaf/core/memory_admission.py"], defined
