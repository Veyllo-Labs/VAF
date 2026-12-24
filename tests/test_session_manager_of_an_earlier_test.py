# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""No test hands its session folder to the ones after it (tests/conftest.py).

In a process of its own, because the suite's own process has long imported the server. Its
first test patches the session folder and imports the web server for the first time; the second
finds the server, and the process's manager, on the suite's scratch store. MEASURED BEFORE:
tests/test_created_files_persist.py, tests/test_turn_rounds.py or
tests/test_chat_creation_names_its_owner.py run directly before tests/test_tui_shown_chat.py
turned one of its tests red. The third test is the first to need a manager and has a stand-in for
the class: tests/test_tui_agent_bridge.py run on its own ended in 23 errors. The fifth leaves
the web interface half imported, as a thread of a test does that is still at it. MUTATION: drop
`_no_session_manager_of_an_earlier_test`; keep the stand-in; take the lock of a half imported
module in tests/conftest.py - red.
"""
import os
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent

TESTS_IN_A_ROW = '''
import sys
import types

import vaf.core.session as session


def test_one(monkeypatch, tmp_path):
    monkeypatch.setattr(session, "default_sessions_dir", lambda: tmp_path)
    import vaf.harness.web_server as server
    assert str(server.session_mgr.storage_dir) == str(tmp_path)
    assert str(session.get_manager().storage_dir) == str(tmp_path)


def test_two(tmp_path):
    import vaf.harness.web_server as server
    here = str(session.default_sessions_dir())
    assert str(server.session_mgr.storage_dir) == here
    assert str(session.get_manager().storage_dir) == here


def test_three(monkeypatch):
    session._manager = None
    monkeypatch.setattr(session, "SessionManager", type("StandIn", (), {}))
    assert type(session.get_manager()).__name__ == "StandIn"


def test_four():
    assert str(session.get_manager().storage_dir) == str(session.default_sessions_dir())


def test_five():
    sys.modules["vaf.harness.web_interface"] = types.ModuleType("vaf.harness.web_interface")


def test_six():
    del sys.modules["vaf.harness.web_interface"]
'''


def test_the_next_test_finds_the_suites_own_store(tmp_path):
    (tmp_path / "test_two.py").write_text(TESTS_IN_A_ROW, encoding="utf-8")
    path = os.pathsep.join([str(TESTS), str(TESTS.parent), os.environ.get("PYTHONPATH", "")])
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider",
         f"--rootdir={tmp_path}", f"--basetemp={tmp_path / 'tmp'}", str(tmp_path / "test_two.py")],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": path}, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=180)
    said = done.stdout[-3000:] + done.stderr[-1000:]
    assert done.returncode == 0 and "6 passed" in done.stdout, f"exit {done.returncode}\n{said}"
