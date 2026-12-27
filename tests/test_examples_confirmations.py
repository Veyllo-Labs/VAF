# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`examples/13_confirmations_in_your_ui.py` runs offline and says what docs/EMBEDDING.md
promises about answering a confirmation in your own UI: a question answered by its id, an
answer from a dialog that is no longer open ignored, and a call with nobody to ask refused at
once with nothing shown.

Executed in a SUBPROCESS, as a reader runs it, under a scratch home and scratch XDG
directories (the example sets its own sandbox too; this makes sure nothing it does before
that reaches a real store)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "13_confirmations_in_your_ui.py"


@pytest.fixture(scope="module")
def output(tmp_path_factory):
    home = tmp_path_factory.mktemp("confirm-example-home")
    env = dict(os.environ)
    env.update({"HOME": str(home), "USERPROFILE": str(home),
                "XDG_DATA_HOME": str(home / "data"), "XDG_CONFIG_HOME": str(home / "config"),
                "XDG_CACHE_HOME": str(home / "cache"), "LOCALAPPDATA": str(home / "data"),
                "APPDATA": str(home / "config"), "PYTHONPATH": str(ROOT)})
    proc = subprocess.run([sys.executable, str(EXAMPLE)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    return proc.stdout


def test_a_question_is_answered_by_its_id(output):
    assert "1. answered: (pretended to empty the trash)" in output


def test_a_stale_answer_is_ignored_and_the_question_then_cancelled(output):
    """MUTATION: make the example's stale answer use the right id - red."""
    assert "2. a stale answer was accepted: False" in output
    assert "still open: True" in output
    assert "cancelled: [CANCELLED] Tool 'empty_trash'" in output


def test_nobody_to_ask_is_refused_and_nothing_is_shown(output):
    assert "3. nobody to ask: [ERROR] Tool 'empty_trash' requires confirmation" in output
    assert "to ask a person instead: agent.set_confirmation_responder(" in output
    # The pointer fits a terminal: two lines. MUTATION: print it on one again - red.
    lines = output.splitlines()
    at = next(i for i, line in enumerate(lines) if "to ask a person instead" in line)
    assert "vaf.wait_for_confirmation" in lines[at + 1]
    assert all(len(line) <= 80 for line in lines[at:at + 2])
    assert "questions the UI was shown in all: 2" in output
