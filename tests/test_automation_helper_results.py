# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What an automation's helper finishes reaches the account the automation belongs to.

MEASURED BEFORE: a prompt automation that handed its work to the coding agent answered "started"
and ended; the helper's result named no chat, so the drain left it in the queue and the next
start dropped it. A workflow automation whose step went to a helper paused, and nothing could go
on with it. The start of the service cleared every finished result as well.

Now the run marks the helpers it leaves behind (`SubAgentIPC.mark_automation`), the drain hands
such a result to the automation's own delivery (`automation.deliver_helper_result`), a workflow
step waits for its helper, and a start keeps finished results for seven days. The MUTATIONS that
turn each test red are named in its docstring.
"""
import contextvars
import json
import threading
from datetime import datetime, timedelta

import pytest

from test_runner_turn_binding import (  # noqa: F401  (`world` is the runner's fixture)
    BOB_SCOPE, BOB_SESSION, OWNER, OWNER_SESSION, _DrainProvider, _finished,
    _run_loop, _stored, _subagent, _task, world)
from vaf.core import automation
from vaf.core.automation import AutomationManager, AutomationTask, deliver_helper_result
from vaf.core.platform import Platform
from vaf.core.session import TurnRound, TurnStatus
from vaf.core.subagent_ipc import BackgroundRun, get_ipc, set_current_background_run

MARK = {"id": "0c0e0002", "name": "Morning page", "user_scope_id": BOB_SCOPE}


@pytest.fixture(autouse=True)
def _own_queue(world, monkeypatch):  # noqa: F811
    """The queue of this test's scratch folder, not the one another test opened."""
    import vaf.core.subagent_ipc as ipc_mod
    monkeypatch.setattr(ipc_mod, "_ipc_instance", None)


def _messengers(monkeypatch):
    """What went to a main messenger: (scope, text)."""
    from vaf.core.messaging_connections import Delivery
    sent = []
    monkeypatch.setattr("vaf.core.messaging_connections.deliver_to_main_messenger",
                        lambda scope, name, text, file_path=None, **k:
                        (sent.append((scope, text)), Delivery(True, "telegram"))[1])
    monkeypatch.setattr("vaf.core.user_notifications.append_notification", lambda *a, **k: None)
    monkeypatch.setattr(automation, "_resolve_username", lambda scope: "bobq7")
    return sent


def _bobs_automation(monkeypatch, tmp_path):
    """Runs Bob's prompt automation for real, with a stand-in agent whose turn starts a helper
    and answers "started". Returns the helper's task id."""
    import vaf.core.agent as agent_mod
    from vaf.core.lock_manager import LockManager
    monkeypatch.setattr(automation, "bind_identity", lambda *a, **k: None)
    monkeypatch.setattr(automation, "resolve_scope_identity", lambda *a, **k: None)
    monkeypatch.setattr(LockManager, "acquire", lambda lock_id: True)
    monkeypatch.setattr(LockManager, "release", lambda lock_id: None)
    started = []

    class _Agent:
        tools = {}
        _current_username = "bobq7"
        _tool_authorizer = None
        _clean_reasoning = agent_mod.Agent._clean_reasoning
        _sanitize_response = agent_mod.Agent._sanitize_response
        last_turn = TurnStatus(rounds=(TurnRound(1, (), True),))

        def __init__(self, *a, **k):
            self.history, self._async_subagent_tasks = [], {}

        def load_model(self):
            pass

        def init_chat(self):
            pass

        def chat_step(self, prompt, **k):
            started.append(_subagent(None, description="build the page"))
            self._async_subagent_tasks[started[0]] = {"agent_type": "coding_agent"}
            return "Started the coding agent."

        def shutdown(self):
            pass

    monkeypatch.setattr(agent_mod, "Agent", _Agent)
    manager = AutomationManager(storage_dir=str(tmp_path / "automations"))
    manager.create(AutomationTask(id=MARK["id"], name=MARK["name"], prompt="Build a page.",
                                  frequency="daily", time="06:00", user_scope_id=BOB_SCOPE))
    manager.run_task(manager.get(MARK["id"]), new_terminal=False)
    return started[0]


def test_a_helpers_result_goes_to_the_automations_account_once(world, monkeypatch, tmp_path):  # noqa: F811
    """The machine owner's chat has the last turn. MUTATIONS: do not mark the helpers in
    `run_task`; deliver into the chat the agent holds."""
    agent = world.make()
    sent = _messengers(monkeypatch)
    provider = _DrainProvider(agent)

    def the_automation_and_its_helper():
        get_ipc().complete_task(_bobs_automation(monkeypatch, tmp_path),
                                "<think>hidden</think>PAGE7QRESULT the page is ready")

    run = _run_loop(monkeypatch, agent, [_task(OWNER_SESSION, OWNER, "Und morgen?")],
                    the_automation_and_its_helper, provider)

    assert [s[2] for s in provider.seen] == [OWNER_SESSION], "a turn ran for the result"
    assert (_stored(world, BOB_SESSION) or "").count("PAGE7QRESULT") == 1
    assert "PAGE7QRESULT" not in (_stored(world, OWNER_SESSION) or "")
    helper = [(scope, text) for scope, text in sent if "PAGE7QRESULT" in text]
    assert len(helper) == 1 and helper[0][0] == BOB_SCOPE
    assert "Automation: Morning page" in helper[0][1] and "hidden" not in helper[0][1]
    assert get_ipc().get_pending_results() == []
    assert not [line for line in run.logs if "no chat for this result" in line]


def test_a_failed_helper_is_reported_as_failed(world, monkeypatch):  # noqa: F811
    """MUTATION: report every status as a success."""
    sent = _messengers(monkeypatch)
    ipc = get_ipc()
    task_id = _subagent(None)
    ipc.mark_automation([task_id], MARK)
    ipc.fail_task(task_id, "the model is gone")
    [record] = ipc.get_pending_results()
    assert deliver_helper_result(record) is True
    [(_scope, text)] = sent
    assert text.startswith("❌") and "Der Lauf ist fehlgeschlagen: the model is gone" in text


def test_two_drains_deliver_one_result_once(world, monkeypatch):  # noqa: F811
    """MUTATION: send before the result is taken out of the queue."""
    ipc = get_ipc()
    task_id = _finished(None, "PAGE7QRESULT")
    ipc.mark_automation([task_id], MARK)
    [record] = ipc.get_pending_results()
    pushed = []
    monkeypatch.setattr(automation, "_push_result_to_web_ui",
                        lambda task, status, text, **k: bool(pushed.append((task.name, text))) or True)
    barrier, answers = threading.Barrier(2), []

    def drain():
        barrier.wait()
        answers.append(deliver_helper_result(record))

    threads = [threading.Thread(target=drain) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert pushed == [("Morning page", "PAGE7QRESULT")]
    assert sorted(answers) == [False, True]


def test_an_account_without_access_gets_nothing(world, monkeypatch):  # noqa: F811
    """MUTATION: drop the `account_stands` question."""
    import vaf.core.revocation as revocation
    sent = _messengers(monkeypatch)
    monkeypatch.setattr(revocation, "is_revoked", lambda scope: str(scope) == BOB_SCOPE)
    agent = world.make()

    def finished():
        get_ipc().mark_automation([_finished(None, "PAGE7QRESULT")], MARK)

    _run_loop(monkeypatch, agent, [], finished, _DrainProvider(agent))
    assert sent == [] and "PAGE7QRESULT" not in (_stored(world, BOB_SESSION) or "")
    assert get_ipc().get_pending_results() == [], "it would be asked again at every pass"


# ── a workflow step waits for its helper ─────────────────────────────────────

class _Tool:
    def __init__(self, fn):
        self.run = lambda **kw: fn()


@pytest.fixture
def in_automation(world, monkeypatch):  # noqa: F811
    """Runs a call as an automation does: declared as one, with no chat."""
    from vaf.core.subagent_ipc import set_current_session_id
    monkeypatch.setattr(Platform, "open_new_terminal", staticmethod(lambda *a, **k: True))

    def run(fn):
        def declared():
            set_current_session_id(None)
            set_current_background_run(BackgroundRun("automation"))
            return fn()
        return contextvars.copy_context().run(declared)
    return run


def _workflow(helper, seen, *, check_stop=None, scope=None):
    from vaf.workflows.engine import WorkflowEngine, WorkflowStep
    engine = WorkflowEngine(
        tools={"document_agent": _Tool(helper), "send_note": _Tool(lambda: "")},
        callback=lambda *a, **k: None, user_scope_id=scope)
    engine.tools["send_note"].run = lambda **kw: seen.append(kw) or "sent"
    return engine.execute(
        [WorkflowStep(tool="document_agent", input_template="write it", output_name="doc"),
         WorkflowStep(tool="send_note", input_template="", output_name="note",
                      args_template={"text": "{doc}"})],
        variables={}, check_stop=check_stop)


def _spawned(result=None, ids=None):
    from vaf.core.subagent_spawn import spawn_subagent
    child = spawn_subagent("document_agent", "write it")
    if ids is not None:
        ids.append(child.task_id)
    if result is not None:
        get_ipc().complete_task(child.task_id, result)
    return child.marker


def test_a_step_of_an_automation_waits_for_its_helper(in_automation):
    """MUTATION: drop the `in_automation_run()` branch in `WorkflowEngine.execute`."""
    seen = []
    result = in_automation(lambda: _workflow(lambda: _spawned("DOC7QTEXT"), seen))
    assert result.success and not result.paused, result
    assert [kw["text"] for kw in seen] == ["DOC7QTEXT"]
    assert get_ipc().get_all_paused_workflows() == []


def test_a_step_the_account_may_not_use_stays_refused(in_automation, monkeypatch):
    """The wait comes after the funnel. MUTATION: run the automation's engine with
    `wait_for_subagents=True`, whose lane calls the tool past the account's allowlist."""
    from vaf.core import tool_dispatch
    monkeypatch.setattr(tool_dispatch, "_account_allowlist_resolver", lambda scope: {"send_note"})
    ran, seen = [], []
    result = in_automation(lambda: _workflow(lambda: ran.append(1) or "x", seen, scope=BOB_SCOPE))
    assert ran == [] and not result.success and seen == []


def test_a_stop_while_waiting_ends_that_helper_only(in_automation, monkeypatch):
    """Two helpers run, neither names a chat. MUTATION: stop them all."""
    killed, ids = [], []
    monkeypatch.setattr(Platform, "terminate_process_tree", staticmethod(killed.append))
    monkeypatch.setattr(Platform, "_webui_subagent_processes", {
        900002: {"task_id": "another", "session_id": None}})

    def helper():
        marker = _spawned(ids=ids)
        Platform._webui_subagent_processes[900001] = {"task_id": ids[0], "session_id": None}
        return marker

    seen = []
    result = in_automation(lambda: _workflow(helper, seen, check_stop=lambda: bool(ids)))
    assert not result.success and seen == []
    assert killed == [900001]


# ── what a start keeps ───────────────────────────────────────────────────────

def _aged(ipc, task_id, **age):
    results = ipc._read_json(ipc.results_file)
    for record in results:
        if record["task_id"] == task_id:
            record["completed_at"] = (datetime.now() - timedelta(**age)).isoformat()
    ipc._write_json(ipc.results_file, results)


def test_a_start_keeps_finished_results_for_a_week(world, monkeypatch):  # noqa: F811
    """MUTATIONS: `clear_all()` at the start; drop the age limit; keep results that name neither
    a chat nor an automation; drop every paused workflow."""
    import vaf.workflows.resume as resume
    sent = _messengers(monkeypatch)
    ipc = get_ipc()
    chat = _finished(BOB_SESSION, "CHAT7QRESULT")
    own = _finished(None, "OWN7QRESULT")
    old = _finished(BOB_SESSION, "OLD7QRESULT")
    _finished(None, "NONE7QRESULT")                                      # names nobody
    running = _subagent(BOB_SESSION, description="RUNNING7Q")
    ipc.create_task("coding_agent", "never started", session_id=BOB_SESSION)
    _aged(ipc, chat, days=6, hours=23)
    _aged(ipc, old, days=7, hours=1)
    ipc.mark_automation([own], MARK)
    for wf_id, waits_for in (("wf-kept", chat), ("wf-old", old), ("wf-dead", running)):
        ipc.pause_workflow(_paused(wf_id, waits_for))

    asked = []
    real = resume.try_resume_paused_workflow

    def resumed(agent, task):
        asked.append((task.task_id, [w.workflow_id for w in get_ipc().get_all_paused_workflows()]))
        return real(agent, task)
    monkeypatch.setattr(resume, "try_resume_paused_workflow", resumed)

    agent = world.make()
    provider = _DrainProvider(agent)
    run = _run_loop(monkeypatch, agent, [], None, provider)

    assert asked == [(chat, ["wf-kept"])], "the kept result found no workflow, or a dropped one did"
    everything = json.dumps(provider.texts) + (_stored(world, BOB_SESSION) or "") + str(sent)
    assert "CHAT7QRESULT" in everything
    assert [t for _s, t in sent if "OWN7QRESULT" in t] and "OWN7QRESULT" in _stored(world, BOB_SESSION)
    for gone in ("OLD7QRESULT", "NONE7QRESULT", "RUNNING7Q"):
        assert gone not in everything, gone
    now = get_ipc()
    for file in (now.pending_file, now.active_file, now.results_file, now.paused_workflows_file):
        assert now._read_json(file) == [], file.name
    [line] = [line for line in run.logs if "sub-agent queue of the previous run" in line]
    assert "unfinished=2" in line and "results_kept=2" in line and "results_dropped=1" in line


def _paused(wf_id, waits_for):
    from vaf.core.subagent_ipc import PausedWorkflow
    return PausedWorkflow(
        workflow_id=wf_id, waiting_for_task_id=waits_for, current_step_index=0, outputs={},
        variables={}, steps_data=[{
            "tool": "document_agent", "input_template": "", "output_name": "doc",
            "description": "", "optional": False, "condition": None, "args_template": None,
            "on_success": None, "on_failure": None, "validate": None, "status": "pending",
            "result": None, "error": None, "duration": 0.0}],
        workflow_name="demo", created_at="2026-07-20T16:44:28", session_id=BOB_SESSION)


def test_a_terminal_start_keeps_what_the_service_still_delivers(world, monkeypatch):  # noqa: F811
    """`vaf run` without a service sweeps the queue of the other sessions. MUTATION: keep this
    session's results only."""
    import vaf.core.subagent_ipc as ipc_mod
    ipc = get_ipc()
    chat, own = _finished(BOB_SESSION, "a"), _finished(None, "b")
    _finished(None, "c")                                                 # names nobody
    helper, other = _subagent(None), _subagent(OWNER_SESSION)
    ipc.mark_automation([own, helper], MARK)
    ipc.pause_workflow(_paused("wf-kept", chat))
    ipc.pause_workflow(_paused("wf-dead", other))

    ipc_mod._cleanup_other_sessions_locked(ipc, "web_chat-terminal-0001")

    results = {r["task_id"]: r["status"] for r in ipc._read_json(ipc.results_file)}
    assert results == {chat: "completed", own: "completed", other: "timeout"}
    assert [t["task_id"] for t in ipc._read_json(ipc.active_file)] == [helper]
    assert [w.workflow_id for w in ipc.get_all_paused_workflows()] == ["wf-kept"]
