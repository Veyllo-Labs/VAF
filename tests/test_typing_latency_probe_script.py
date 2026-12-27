# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""scripts/typing_latency_probe.py measures the chat it says it does.

The numbers in docs/web-ui/WEB_UI.md stand for a chat of this shape: the page draws the last
eight turns, so their tool cards set what drawing costs. The probe itself needs a built web
interface and a browser and is no part of the suite.
"""
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _probe(monkeypatch):
    # Importing it needs neither: a machine without a browser can still read its help.
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import typing_latency_probe
    return typing_latency_probe


def _turns(messages):
    turns = []
    for m in messages:
        if m["role"] == "user":
            turns.append(0)
        elif m["role"] == "tool":
            turns[-1] += 1
    return turns


def test_the_fixture_has_the_measured_shape(monkeypatch):
    """MUTATION: change the tool cards of a turn, or the number of older turns - red."""
    probe = _probe(monkeypatch)
    real = probe.fixture_messages("real")
    assert _turns(real)[-8:] == [7, 25, 141, 41, 70, 11, 8, 2]
    assert len(real) == 826
    assert real == probe.fixture_messages("real"), "two runs measure two different chats"


def test_the_large_fixture_is_a_large_chat(monkeypatch):
    probe = _probe(monkeypatch)
    large = probe.fixture_messages("large")
    assert _turns(large)[-8:] == [7, 25, 141, 41, 70, 11, 8, 2]
    assert len(json.dumps(large)) > 5_900_000
    assert sum(len(m.get("images", [])) for m in large) == 2


def test_a_run_without_samples_still_reports(monkeypatch, tmp_path):
    """One key has no gap to a next one. MUTATION: take the median of an empty list - red."""
    probe = _probe(monkeypatch)
    assert probe._spread([]) is None and probe._spread([3.0])["median"] == 3.0
    for wrong in (["--runs", "0"], ["--seconds", "0"], ["--text", ""]):
        with pytest.raises(SystemExit):
            probe.main(["--out", str(tmp_path), *wrong])


def test_a_key_of_any_letter(monkeypatch):
    """The capital form of one letter can be two. MUTATION: `ord(char.upper())` for every
    character - red."""
    keys = {c: _probe(monkeypatch)._key_params(c)[0] for c in "a7 \u00df\u00e9,"}
    assert [keys[c].get("code") for c in "a7 "] == ["KeyA", "Digit7", "Space"]
    assert [keys[c]["windowsVirtualKeyCode"] for c in "a7 "] == [65, 55, 32]
    for c, key in keys.items():
        assert key["text"] == key["key"] == c
    assert all("code" not in keys[c] for c in "\u00df\u00e9,")


def test_no_built_web_interface_is_said_and_not_measured(monkeypatch, tmp_path, capsys):
    assert _probe(monkeypatch).main(["--out", str(tmp_path)]) == 2
    assert "npm run build" in capsys.readouterr().err
