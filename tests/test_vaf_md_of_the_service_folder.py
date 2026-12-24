# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The VAF.md of the folder a process runs in reaches only an account that may read it.

An automation, a thinking run and an agent of an application have no chat source, so the search
for the VAF.md starts in the process's folder. In the service that folder is the machine
owner's. Every lane is driven for a regular account, for the machine owner and, where the lane
has one, for no account at all: the real `run_task` and the real thinking run with a real agent,
whose model is a script. What counts is what the model was sent.

MUTATION: ask `jail_allows` in `Agent._project_context_block` only for a chat source again - the
rows of the regular account go red, except the room's, which has a source.
MUTATION: refuse every run without a chat source instead - the owner's rows go red.
"""
import time

import pytest

import vaf
from _thinking_run_harness import SCOPE as REGULAR, thinking_run
from vaf import ScriptedBackend
from vaf.core.agent import Agent as RealAgent

OWNER = "0b1c2d3e-0000-4000-8000-000000000002"
RULES = "SERVICE-FOLDER-RULES"


@pytest.fixture
def service_folder(monkeypatch, tmp_path):
    """The process runs in a folder with a VAF.md, below nobody's projects."""
    from vaf.core import config
    from vaf.core.platform import Platform
    folder = tmp_path / "service"
    folder.mkdir()
    (folder / "VAF.md").write_text(RULES, encoding="utf-8")
    monkeypatch.chdir(folder)
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "docs"))
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: OWNER)
    return folder


def _scripted(monkeypatch):
    """Every agent built from here on is a real one with a scripted model. Returns the texts of
    the requests: the whole conversation the model saw, system prompt included."""
    sent = []

    def answer(request):
        sent.append("\n".join(str(m.get("content") or "") for m in request.messages))
        return "Done."

    class Scripted(RealAgent):
        def __init__(self, verbose=False, run_kind=None, **_kw):
            super().__init__(register_signals=False, run_kind=run_kind,
                             backend=ScriptedBackend(answer, aside="no"))

        def load_model(self):
            pass

        def shutdown(self):
            pass

        def _try_workflow(self, *_a, **_k):
            return None

    monkeypatch.setattr("vaf.core.agent.Agent", Scripted)
    return sent


def _automation(monkeypatch, tmp_path, scope, trigger=None):
    from vaf.core import automation
    from vaf.core.lock_manager import LockManager
    monkeypatch.setattr("vaf.memory.rag.turn_memory_context", lambda *a, **k: "")
    monkeypatch.setattr(automation, "_push_result_to_web_ui", lambda *a, **k: None)
    monkeypatch.setattr(LockManager, "acquire", lambda lock_id: True)
    monkeypatch.setattr(LockManager, "release", lambda lock_id: None)
    sent = _scripted(monkeypatch)
    task = automation.AutomationTask(name="report", prompt="Write the report.",
                                     user_scope_id=scope, frequency="daily", time="06:00")
    automation.AutomationManager(storage_dir=str(tmp_path / "tasks")).run_task(
        task, new_terminal=False, trigger=trigger)
    return sent


@pytest.mark.parametrize("scope, reads", [(REGULAR, False), (OWNER, True)])
def test_an_automation(service_folder, monkeypatch, tmp_path, scope, reads):
    sent = _automation(monkeypatch, tmp_path, scope)
    assert sent and {RULES in text for text in sent} == {reads}


@pytest.mark.parametrize("scope", [REGULAR, OWNER])
def test_an_automation_a_room_started(service_folder, monkeypatch, tmp_path, scope):
    """A room's turn has no folder at all: whoever speaks in the room steers it."""
    trigger = {"kind": "room_message", "room_id": "room-x", "label": "x", "frames": [
        {"id": "1", "from": "p-guest", "who": "Bob", "kind": "say", "text": "hello"}]}
    sent = _automation(monkeypatch, tmp_path, scope, trigger=trigger)
    assert sent and not any(RULES in text for text in sent)


@pytest.mark.parametrize("scope, reads", [(REGULAR, False), (OWNER, True)])
def test_a_thinking_run(service_folder, monkeypatch, tmp_path, scope, reads):
    import vaf.core.thinking_mode as tm
    thinking_run(monkeypatch, tmp_path)
    sent = _scripted(monkeypatch)
    tm._run_thinking_for_user(scope, "run00001", time.time())
    assert sent and {RULES in text for text in sent} == {reads}


@pytest.mark.parametrize("scope, reads", [(None, True), (OWNER, True), (REGULAR, False)])
def test_an_agent_of_an_application(service_folder, scope, reads):
    """An agent that names no account works like a terminal; a folder the application declared
    says where the work happens and gives no access."""
    sent = []

    def answer(request):
        sent.append(str(request.messages[0].get("content") or ""))
        return "Done."

    agent = vaf.Agent(backend=ScriptedBackend(answer, aside="no"), user_scope=scope)
    agent.run("hello")
    with vaf.work_folder(service_folder):
        agent.run("hello again")
    assert len(sent) >= 2 and {RULES in text for text in sent} == {reads}


def test_a_regular_account_keeps_its_own_projects_rules(service_folder, tmp_path):
    from vaf.core.session import get_user_projects_root
    project = get_user_projects_root(REGULAR) / "site"
    project.mkdir(parents=True)
    (project / "VAF.md").write_text("OWN-RULES", encoding="utf-8")
    sent = []

    def answer(request):
        sent.append(str(request.messages[0].get("content") or ""))
        return "Done."

    agent = vaf.Agent(backend=ScriptedBackend(answer, aside="no"), user_scope=REGULAR)
    with vaf.work_folder(project):
        agent.run("hello")
    assert "OWN-RULES" in sent[0]
