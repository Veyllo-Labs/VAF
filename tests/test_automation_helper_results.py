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
import pathlib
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


def _bobs_automation(monkeypatch, tmp_path, raises=None):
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
            if raises:
                raise raises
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


def test_a_turn_that_fails_after_the_start_keeps_its_helper(world, monkeypatch, tmp_path):  # noqa: F811
    """MUTATION: mark only after a turn that answered."""
    _messengers(monkeypatch)
    task_id = _bobs_automation(monkeypatch, tmp_path, raises=RuntimeError("the model is gone"))
    get_ipc().complete_task(task_id, "PAGE7QRESULT")
    [record] = get_ipc().get_pending_results()
    assert record.automation["id"] == MARK["id"] and record.automation["frequency"] == "daily"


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
    assert text == ("❌ **Automation: Morning page**\n\nDie Automation hatte Arbeit "
                    "weitergegeben, die nicht fertig wurde (Coding-Agent).\n\nthe model is gone")


def _answers():
    """What the helpers really answer: name -> (answer, done?, what stays, what goes)."""
    from vaf.core.helper_answer import helper_answer
    from vaf.tools.coder import _continuation_call, _plan_status, _unfinished_outcome
    from vaf.tools.document_agent import DocumentAgentTool
    from vaf.tools.librarian import LibrarianTool
    from vaf.tools.learn_job import LearnOutcome
    from vaf.tools.research_agent import _report_answer
    from types import SimpleNamespace
    learned = LearnOutcome(status="failed", doc_title="Law", error="disk full", batches_done=1,
                           batches_total=3, sections_stored=4, pages_learned=20)
    learned._path_hint = "/srv/law.pdf"
    todos = [{"task": "Write style.css", "status": "completed"},
             {"task": "Write script.js", "status": "pending"}]
    plan = SimpleNamespace(todos=todos, failed_tasks=lambda: [])
    call = _continuation_call("/srv/project")
    return {
        "research": (_report_answer("Solar roofs", "/srv/solar.html", 6, 2400, 12, "Cost; Law"),
                     True, ("Research report finished: Solar roofs", "/srv/solar.html", "6 sections",
                            "12 sources", "Outline: Cost; Law"),
                     ("DO NOT", "Summarize", "TASK COMPLETE")),
        "document": (DocumentAgentTool()._format_success_message(
                         pathlib.Path("/srv/offer.txt"),
                         {"title": "Offer", "document_type": "letter", "sections": [{"title": "A"}]},
                         1200),
                     True, ("Document Created", "offer.txt", "**Sections:** 1"), ("model",)),
        "document failed": ("[ERROR] Document generation failed: boom", False,
                            ("Document generation failed: boom",), ("[ERROR]",)),
        "librarian": (LibrarianTool()._read_file(pathlib.Path.home() / "missing7q.txt"), False,
                      ("missing7q.txt", "This file does not exist."),
                      ("LIBRARIAN_ERROR", "Main Agent", "librarian_agent(")),
        "librarian offline": (LibrarianTool()._format_connection_error("refused", "count"), False,
                              ("**Error:** refused",),
                              ("Main Agent", "alternative approach", "127.0.0.1")),
        "librarian refuses": (LibrarianTool()._try_direct_execution(
                                  "delete the file /srv/a.txt", None), False,
                              ("I cannot delete files", "Nothing was deleted."),
                              ("main agent", "delegate")),
        # Named after its document, so it reads as done by its opening.
        "learning broke off": (learned.message(), True,
                               ("failed at batch 2 of 3: disk full", "will be kept."),
                               ("learn_document(", "resume")),
        "librarian report": ("### Librarian Report\n\n42 files", True, ("42 files",), ("model",)),
        "coder unfinished": (_unfinished_outcome("Error: DeepSeek could not be reached.", "", [],
                                                 "/srv/project", plan, call), False,
                             ("DeepSeek could not be reached", "1/2 tasks completed",
                              "Write script.js", "/srv/project"),
                             ("coding_agent(", "resume=true", "continue with")),
        "coder unfinished, no plan yet": (_unfinished_outcome(
                                              "Error: DeepSeek could not be reached.", "", [],
                                              "/srv/project", None, call), False,
                                          ("DeepSeek could not be reached", "/srv/project"),
                                          ("coding_agent(", "To continue")),
        "coder plan": (helper_answer(("[VAF_CODING_AGENT_STATUS: PARTIAL]\n\n", ""), "Built.",
                                     _plan_status(plan, call)),
                       True, ("Built.", "1/2 tasks completed"), ("STATUS:", "coding_agent(")),
        "a page with the model's marks": (
            "Report\n<for_model>\nHIDDEN7Q\n</for_model>\n[LIBRARIAN_ERROR type=x]", True,
            ("<for_model>\nHIDDEN7Q\n</for_model>\n[LIBRARIAN_ERROR type=x]",), ("fehlgeschlagen",)),
        "unknown": ("  Anything [x]\n\n\n\n  at all <b>", True, ("Anything [x]\n\n\n\n  at all <b>",),
                    ("fehlgeschlagen",)),
    }


@pytest.mark.parametrize("name", [
    "research", "document", "document failed", "librarian", "librarian offline",
    "librarian refuses", "learning broke off", "librarian report", "coder unfinished",
    "coder unfinished, no plan yet", "coder plan", "a page with the model's marks", "unknown"])
def test_the_person_reads_what_was_done_and_nothing_written_for_the_model(
        world, monkeypatch, name):  # noqa: F811
    """A helper that gives up completes its task with the reason as its answer. MUTATIONS:
    report every completed task as a success; send the raw answer; write one of the notes
    for both readers; let an empty part for a person fall back to the model's text."""
    answer, done, stays, goes = _answers()[name]
    if name not in ("unknown", "document", "document failed", "librarian report",
                    "a page with the model's marks"):
        assert all(part in answer for part in goes), "the model lost its part"
    sent = _messengers(monkeypatch)
    get_ipc().mark_automation([_finished(None, answer)], MARK)
    [record] = get_ipc().get_pending_results()
    assert deliver_helper_result(record) is True
    [(_scope, text)] = sent
    assert text.startswith("✅" if done else "❌"), text
    assert ("nicht fertig wurde" in text) is not done
    for part in stays:
        assert part in text, part
    for part in goes:
        assert part not in text, part


@pytest.mark.parametrize("frequency, enabled, hint", [
    ("daily", True, "Die Automation läuft zum nächsten Termin wieder."),
    ("daily", False, ""), ("once", None, "damit verbraucht"), ("daily", None, "")])
def test_a_failed_helper_says_what_comes_next(world, monkeypatch, frequency, enabled, hint):  # noqa: F811
    """`enabled` None: the task is gone. MUTATION: promise a next run whatever the task is now."""
    sent = _messengers(monkeypatch)
    if enabled is not None:
        AutomationManager().create(AutomationTask(
            id=MARK["id"], name=MARK["name"], prompt="p", time="06:00", user_scope_id=BOB_SCOPE))
        AutomationManager().update(MARK["id"], enabled=enabled)
    task_id = _subagent(None)
    get_ipc().mark_automation([task_id], dict(MARK, frequency=frequency))
    get_ipc().fail_task(task_id, "gone")
    assert deliver_helper_result(get_ipc().get_pending_results()[0])
    after = sent[0][1].partition("\n\ngone")[2].strip()
    assert (hint in after) if hint else after == ""


@pytest.mark.parametrize("error, said", [
    ("CRASH", "Er antwortet nicht mehr. Vermutlich wurde er oder VAF unerwartet beendet."),
    ("START", "Er ist nie gestartet, die Arbeit wurde also nicht begonnen.")])
def test_a_helper_that_fell_silent_is_told_in_words(world, monkeypatch, error, said):  # noqa: F811
    """The errors are the queue's own (`check_zombies`), written for a developer. MUTATION: pass
    either on as it is."""
    sent, ipc = _messengers(monkeypatch), get_ipc()
    task_id = _subagent(None) if error == "CRASH" else ipc.create_task("coding_agent", "x")
    ipc.mark_automation([task_id], MARK)
    _silent(ipc, task_id, 3600)
    ipc.check_zombies(timeout_seconds=90)
    [record] = ipc.get_pending_results()
    assert record.error.startswith(error) and deliver_helper_result(record) is True
    text = sent[0][1]
    assert said in text and error not in text and "vaf" not in text.partition(said)[2]


def test_the_hint_is_the_accounts_own_task(world, monkeypatch):  # noqa: F811
    """Two accounts hold a task of the same id: Bob's is off. The machine owner's helper reads
    the owner's task the same way. MUTATIONS: look in the store of every account; do not
    compare the account."""
    sent, ipc = _messengers(monkeypatch), get_ipc()
    for scope in (None, BOB_SCOPE):
        manager = AutomationManager(user_scope_id=scope)
        manager.create(AutomationTask(id=MARK["id"], name="n", prompt="p", frequency="daily",
                                      time="06:00", user_scope_id=scope))
    AutomationManager(user_scope_id=BOB_SCOPE).update(MARK["id"], enabled=False)

    def told(scope):
        task_id = _subagent(None)
        ipc.mark_automation([task_id], dict(MARK, frequency="daily", user_scope_id=scope))
        ipc.fail_task(task_id, "gone")
        assert deliver_helper_result(ipc.get_pending_results()[0])
        return sent.pop()[1].partition("\n\ngone")[2].strip()
    assert told(BOB_SCOPE) == ""
    # The root folder's own task is hidden behind Bob's here: no word instead of a wrong one.
    assert told(None) == ""
    AutomationManager(user_scope_id=BOB_SCOPE).update(MARK["id"], enabled=True)
    third = "0c0e0002-0000-4000-8000-000000000003"
    AutomationManager(user_scope_id=third).create(AutomationTask(
        id=MARK["id"], name="n", prompt="p", frequency="daily", time="06:00", user_scope_id=third))
    # Read last, a third account's task of that id stands in Bob's place in the store of all.
    real = automation._scope_dirs
    monkeypatch.setattr(automation, "_scope_dirs",
                        lambda base: sorted(real(base), key=lambda d: d.name == third))
    assert "nächsten Termin" in told(BOB_SCOPE)
    assert told(None) == "", "a third account's task was named to the machine owner"
    AutomationManager(user_scope_id=third).delete(MARK["id"])
    AutomationManager(user_scope_id=BOB_SCOPE).delete(MARK["id"])
    assert told(BOB_SCOPE) == "", "the machine owner's task was named to Bob"
    assert "nächsten Termin" in told(None)


def test_a_store_that_cannot_be_read_costs_only_the_hint(world, monkeypatch):  # noqa: F811
    """The result has left the queue by then. MUTATION: let the store's error through."""
    sent = _messengers(monkeypatch)
    task_id = _subagent(None)
    get_ipc().mark_automation([task_id], MARK)
    get_ipc().fail_task(task_id, "gone")

    def refused(*a, **k):
        raise PermissionError("read-only")
    monkeypatch.setattr(automation, "AutomationManager", refused)
    assert deliver_helper_result(get_ipc().get_pending_results()[0]) is True
    assert sent[0][1].endswith("gone")


def test_a_directory_that_answers_nothing_keeps_the_result(world, monkeypatch):  # noqa: F811
    """The account store is not up yet. The machine owner's result needs no directory.
    MUTATION: drop the `account_unknown` question."""
    from vaf.core import tool_dispatch
    from vaf.core.config import get_local_admin_scope_id
    sent = _messengers(monkeypatch)
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    ipc = get_ipc()
    ipc.mark_automation([_finished(None, "BOB7Q")], MARK)
    ipc.mark_automation([_finished(None, "OWNER7Q")],
                        dict(MARK, user_scope_id=get_local_admin_scope_id()))
    answers = [deliver_helper_result(r) for r in ipc.get_pending_results()]
    assert answers == [False, True] and "OWNER7Q" in sent[0][1]
    [left] = ipc.get_pending_results()
    assert left.result == "BOB7Q"
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [
        {"username": "bobq7", "user_scope_id": BOB_SCOPE, "active": True}])
    assert deliver_helper_result(left) is True and "BOB7Q" in sent[1][1]


@pytest.mark.parametrize("mark", [["x"], "x", 7, True])
def test_a_mark_that_is_no_record_marks_nothing(world, mark):  # noqa: F811
    """A queue file edited by hand. MUTATION: take the mark as it is in `from_dict`."""
    ipc = get_ipc()
    _finished(None, "PAGE7QRESULT")
    records = ipc._read_json(ipc.results_file)
    records[0]["automation"] = mark
    ipc._write_json(ipc.results_file, records)
    assert [r.automation for r in ipc.get_pending_results()] == [None]
    assert ipc.clear_unfinished()["results_dropped"] == 1


@pytest.mark.parametrize("timed_out, revoked", [(True, False), (False, True)])
def test_a_run_whose_result_nobody_gets_marks_no_helper(
        world, monkeypatch, tmp_path, timed_out, revoked):  # noqa: F811
    """After a timeout the person was told that nothing follows; an account without access gets
    nothing. MUTATIONS: drop either guard before `mark_automation`."""
    import vaf.core.revocation as revocation
    from vaf.core import bounded_run
    _messengers(monkeypatch)
    ended = []
    if timed_out:
        def bounded(fn, **k):
            fn()
            return f"{bounded_run.TIMEOUT_PREFIX} ran past"
        monkeypatch.setattr(bounded_run, "run_bounded", bounded)
        monkeypatch.setattr(automation, "_wait_for_abandoned_run", lambda *a, **k: False)
    if revoked:
        real = bounded_run.run_bounded

        def bounded_then_revoked(fn, **k):
            try:
                return real(fn, **k)
            finally:
                ended.append(1)
        monkeypatch.setattr(bounded_run, "run_bounded", bounded_then_revoked)
        monkeypatch.setattr(revocation, "is_revoked", lambda scope: bool(ended))
    task_id = _bobs_automation(monkeypatch, tmp_path)
    [record] = [r for r in get_ipc()._read_json(get_ipc().pending_file)
                + get_ipc()._read_json(get_ipc().active_file) if r["task_id"] == task_id]
    assert not record.get("automation")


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


def test_a_failed_helper_fails_its_step(in_automation):
    """The next step never runs on the failure's text. MUTATION: answer a failed helper with
    its bare error in `_await_subagent`."""
    from vaf.tools.document_agent import DocumentAgentTool
    assert not DocumentAgentTool.failure_openers, "the step is judged by the shared rule"
    seen, ids = [], []

    def helper():
        marker = _spawned(ids=ids)
        get_ipc().fail_task(ids[0], "the model is gone")
        return marker
    result = in_automation(lambda: _workflow(helper, seen))
    assert not result.success and not result.paused and seen == []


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


def _silent(ipc, task_id, seconds):
    """The helper's last sign of life lies `seconds` back."""
    for file in (ipc.active_file, ipc.pending_file):
        records = ipc._read_json(file)
        for record in records:
            if record["task_id"] == task_id:
                record["last_heartbeat"] = record["created_at"] = (
                    datetime.now() - timedelta(seconds=seconds)).isoformat()
        ipc._write_json(file, records)


@pytest.mark.parametrize("ends", ["late answer", "silence"])
def test_a_helper_that_outlived_the_restart_is_not_called_interrupted(
        world, monkeypatch, ends):  # noqa: F811
    """Its window goes on working while the service starts again. Two of its kind do not: one
    that is silent, one that never started. A chat's own is dropped as before. MUTATIONS: report
    every unfinished task; keep every marked one; keep a chat's too."""
    from vaf.core.subagent_ipc import INTERRUPTED
    sent, ipc = _messengers(monkeypatch), get_ipc()
    alive, dead = _subagent(None), _subagent(None)
    waiting = ipc.create_task("research_agent", "never started")
    chat = _subagent(BOB_SESSION)
    ipc.mark_automation([alive, dead, waiting], MARK)
    _silent(ipc, alive, 60)
    _silent(ipc, dead, 120)
    swept = ipc.clear_unfinished(90)
    assert (swept["still_running"], swept["interrupted_reported"], swept["unfinished"]) == (1, 2, 3)
    assert [t["task_id"] for t in ipc._read_json(ipc.active_file)] == [alive] != [chat]
    assert {r.task_id: r.error for r in ipc.get_pending_results()} == {
        dead: INTERRUPTED, waiting: INTERRUPTED}
    for task_id in (dead, waiting):
        ipc.consume_result(task_id)
    if ends == "silence":
        _silent(ipc, alive, 120)
        ipc.check_zombies(90)
    else:
        ipc.check_zombies(90)
        ipc.complete_task(alive, "LATE7QRESULT")
    [record] = ipc.get_pending_results()
    assert deliver_helper_result(record) is True and len(sent) == 1
    assert ("LATE7QRESULT" if ends == "late answer" else "Er antwortet nicht mehr.") in sent[0][1]


@pytest.mark.parametrize("configured, seconds", [
    (90, 90), (None, 90), (0, 90), ("x", 90), ([], 90), ("45", 45), (5, 20), (9999, 600)])
def test_every_lane_reads_the_heartbeat_limit_the_same_way(configured, seconds):
    """MUTATION: drop the bounds."""
    from vaf.core.subagent_ipc import heartbeat_timeout_seconds
    assert heartbeat_timeout_seconds(configured) == seconds


def test_a_start_keeps_finished_results_for_a_week(world, monkeypatch):  # noqa: F811
    """MUTATIONS: `clear_all()` at the start; drop the age limit; keep results that name neither
    a chat nor an automation; drop every paused workflow; drop an automation's unfinished
    tasks as well."""
    import vaf.workflows.resume as resume
    sent = _messengers(monkeypatch)
    ipc = get_ipc()
    chat = _finished(BOB_SESSION, "CHAT7QRESULT")
    own = _finished(None, "OWN7QRESULT")
    old = _finished(BOB_SESSION, "OLD7QRESULT")
    _finished(None, "NONE7QRESULT")                                      # names nobody
    running = _subagent(BOB_SESSION, description="RUNNING7Q")
    ipc.create_task("coding_agent", "never started", session_id=BOB_SESSION)
    cut, waiting = _subagent(None), ipc.create_task("research_agent", "never started either")
    ipc.mark_automation([cut, waiting], MARK)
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
    _silent(ipc, cut, 700)
    provider = _DrainProvider(agent)
    run = _run_loop(monkeypatch, agent, [], None, provider)

    assert asked == [(chat, ["wf-kept"])], "the kept result found no workflow, or a dropped one did"
    everything = json.dumps(provider.texts) + (_stored(world, BOB_SESSION) or "") + str(sent)
    assert "CHAT7QRESULT" in everything
    assert [t for _s, t in sent if "OWN7QRESULT" in t] and "OWN7QRESULT" in _stored(world, BOB_SESSION)
    # An automation's helper that had not finished: its account hears of it, once.
    told = [t for s, t in sent if "VAF wurde neu gestartet, bevor sein Ergebnis da war." in t]
    assert len(told) == 2 and all(t.startswith("❌") for t in told)
    assert "(Coding-Agent)" in "".join(told) and "(Recherche-Agent)" in "".join(told)
    for gone in ("OLD7QRESULT", "NONE7QRESULT", "RUNNING7Q"):
        assert gone not in everything, gone
    now = get_ipc()
    for file in (now.pending_file, now.active_file, now.results_file, now.paused_workflows_file):
        assert now._read_json(file) == [], file.name
    [line] = [line for line in run.logs if "sub-agent queue of the previous run" in line]
    assert "unfinished=4" in line and "interrupted_reported=2" in line and "results_kept=2" in line and "results_dropped=1" in line


def test_a_helper_that_ran_out_of_time_is_told_after_a_restart_too(world, monkeypatch):  # noqa: F811
    """A clean-up wrote the timeout; a chat's own note stays out of the next start. MUTATIONS:
    drop an automation's timeout in `_deliverable`; keep a chat's; name the raw reason."""
    from vaf.core.subagent_ipc import SubAgentStatus
    sent, ipc = _messengers(monkeypatch), get_ipc()
    own = _finished(None, "")
    _finished(BOB_SESSION, "")
    ipc.mark_automation([own], MARK)
    records = ipc._read_json(ipc.results_file)
    ipc._write_json(ipc.results_file, [
        dict(r, status=SubAgentStatus.TIMEOUT.value, error="timed out after 60 minutes")
        for r in records])
    ipc.clear_unfinished()
    [record] = ipc.get_pending_results()
    assert record.task_id == own and deliver_helper_result(record) is True
    assert sent[0][1].startswith("❌") and "Er wurde nicht rechtzeitig fertig." in sent[0][1]


def _for_two():
    from vaf.core.helper_answer import helper_answer
    return helper_answer(("TAG7Q\n", ""), "The page is ready.", (" Next: call7q()", ""))


def test_the_sub_agent_windows_output_is_the_persons_text(world, monkeypatch):  # noqa: F811
    """The model reads the whole answer. MUTATION: publish the raw result."""
    from test_runner_turn_binding import _heard
    heard = _heard(monkeypatch)
    agent = world.make()
    provider = _DrainProvider(agent)
    _run_loop(monkeypatch, agent, [], lambda: _finished(BOB_SESSION, _for_two()), provider)
    [block] = [e.data["output"] for e in heard if e.type == "subagent_output"]
    assert block == "The page is ready."
    assert "call7q()" in json.dumps(provider.texts)


def test_the_fallback_of_an_empty_summary_is_the_persons_text(world, monkeypatch):  # noqa: F811
    """MUTATIONS: build the fallback from the model's texts; join a result into one plain text
    before the drain asks for the person's."""
    from test_runner_turn_binding import (TELEGRAM_SESSION, _assistant_messages, _Provider,
                                          _summary_turn, _telegram_chat)
    sent = _telegram_chat(monkeypatch)
    agent = world.make()
    _summary_turn(agent, monkeypatch, lambda stream: None)
    _run_loop(monkeypatch, agent, [], lambda: _finished(TELEGRAM_SESSION, _for_two()), _Provider())
    for text in [sent[0][1]] + _assistant_messages(world, TELEGRAM_SESSION)[-1:]:
        assert text.endswith("completed:\nThe page is ready."), text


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
