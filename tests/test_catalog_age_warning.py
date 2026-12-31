# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""scripts/bump_version.py says when the model catalog is stale, and still does its job.

A price page changes without telling anybody: two default models went on being offered for
weeks after their provider had shut them down, and one model was priced up to a third too low.
"""
import datetime as dt
import importlib.util
import re
import shutil
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from vaf.core import model_catalog as mc

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bump_version.py"


@pytest.fixture
def bump(tmp_path, monkeypatch, capsys):
    """Run a copy of the script beside its own vaf/version.py; (output, version after it)."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "vaf").mkdir()
    copy = tmp_path / "scripts" / "bump_version.py"
    shutil.copy(SCRIPT, copy)
    version = tmp_path / "vaf" / "version.py"
    version.write_text('__version__ = "1.2.3"\n', encoding="utf-8")
    spec = importlib.util.spec_from_file_location("bump_version_copy", copy)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def run(*args):
        monkeypatch.setattr(sys, "argv", [str(copy), *args])
        module.main()
        found = re.search(r'"([^"]+)"', version.read_text(encoding="utf-8"))
        return capsys.readouterr().out, found.group(1)
    return run


def _checked(monkeypatch, days_ago):
    monkeypatch.setattr(mc, "CATALOG_AS_OF",
                        (dt.date.today() - dt.timedelta(days=days_ago)).isoformat())


def _default_ends(monkeypatch, in_days):
    prov = mc.CATALOG["google"]
    day = (dt.date.today() + dt.timedelta(days=in_days)).isoformat()
    models = tuple(replace(e, shutdown_on=day) if e.id == prov.default else e
                   for e in prov.models)
    monkeypatch.setitem(mc.CATALOG, "google", replace(prov, models=models))
    return prov.default, day


def test_an_old_table_is_named_and_the_bump_still_happens(bump, monkeypatch):
    """MUTATION: invert the age comparison, or exit after the warning."""
    _checked(monkeypatch, 31)
    out, version = bump("patch")
    assert f"last checked on {mc.CATALOG_AS_OF}, 31 days ago" in out
    assert version == "1.2.4"


def test_a_fresh_table_says_nothing(bump, monkeypatch):
    """Retired models keep their past date and are not offered, so they are no news.
    MUTATION: drop the offered-or-default condition."""
    _checked(monkeypatch, 30)
    out, version = bump("patch")
    assert "Warning" not in out and version == "1.2.4"


@pytest.mark.parametrize("in_days,word", [(-1, "was"), (0, "is"), (30, "is")])
def test_an_offered_model_near_its_shutdown_is_named(bump, monkeypatch, in_days, word):
    """MUTATION: invert the comparison with the days left."""
    _checked(monkeypatch, 0)
    model, day = _default_ends(monkeypatch, in_days)
    out, version = bump("minor")
    assert f"{model} is offered, but its shutdown {word} on {day}." in out
    assert version == "1.3.0"


def test_a_shutdown_far_away_is_no_news(bump, monkeypatch):
    _checked(monkeypatch, 0)
    _default_ends(monkeypatch, 31)
    assert "Warning" not in bump("patch")[0]


def test_check_leaves_the_version_alone(bump, monkeypatch):
    """Pre-release versions (0.1.0a39) are set by hand, so the check has to run alone.
    MUTATION: drop the --check branch (an invalid argument ends the script)."""
    _checked(monkeypatch, 31)
    out, version = bump("--check")
    assert "last checked on" in out and version == "1.2.3"
    _checked(monkeypatch, 0)
    assert "up to date" in bump("--check")[0]
