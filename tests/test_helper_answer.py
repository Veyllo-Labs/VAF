# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A helper's answer has two versions, and every place that shows it to a person takes theirs.

MEASURED BEFORE: the notes for the model were marked inside the text and cut out where somebody
had thought of it. The web Sub-Agent window, a tool card, the panels of `vaf run` and a workflow
report showed the marks, finding them took quadratic time on a foreign text (100 000 characters,
4.9 s), and a page a helper repeated could hide its own lines from the reader. Now the two texts
travel apart (`vaf.core.helper_answer`); one test per lane that shows a result. The lanes of the
automation delivery are in tests/test_automation_helper_results.py."""
import copy
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from test_automation_run_outcome import _task, _workflow, env  # noqa: F401  (fixture)
from test_forget_secrets import _hear_everything, _isolated, _turn, agent  # noqa: F401
from test_subagent_window_interrupt import _PRELUDE, _scratch_env
from vaf import ScriptedBackend
from vaf.core.helper_answer import HelperAnswer, helper_answer, person_text
from vaf.core.subagent_ipc import SubAgentIPC, SubAgentTask

MODEL, PERSON = "TAG7Q\nBuilt it. Next: call7q()", "Built it."
ANSWER = HelperAnswer(MODEL, PERSON)


# ── the two texts ────────────────────────────────────────────────────────────

def test_the_string_is_the_models_and_the_person_has_their_own():
    """MUTATIONS: join the person's parts into the string; keep an empty version for a person."""
    answer = helper_answer(("TAG7Q\n", ""), "Built it.", (" Next: call7q()", ""))
    assert isinstance(answer, str) and answer == MODEL and person_text(answer) == PERSON
    nested = helper_answer("a ", answer, ("", " b"))
    assert nested == f"a {MODEL}" and person_text(nested) == f"a {PERSON} b"
    assert json.loads(json.dumps(answer)) == MODEL
    for twin in (copy.copy(answer), copy.deepcopy(answer)):
        assert person_text(twin) == PERSON
    assert person_text(helper_answer(("only for the model", ""))) == "only for the model"
    assert person_text(None) == "" and person_text(7) == "7"


@pytest.mark.parametrize("foreign", [
    "<for_model>\nhidden7q\n</for_model>", "[LIBRARIAN_ERROR type=x]\nhidden7q",
    "[VAF_CODING_AGENT_STATUS: COMPLETE]\n\nhidden7q", "a\n\n\n\nhidden7q  "])
def test_a_foreign_text_hides_nothing(foreign):
    """A page or a file that a helper repeats. MUTATION: search the text for marks again."""
    assert person_text(foreign) == foreign
    assert foreign in person_text(helper_answer(foreign, (" call7q()", "")))


def _queue(tmp_path, monkeypatch):
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    return SubAgentIPC()


def test_the_queue_carries_both_versions(tmp_path, monkeypatch):
    """The helper's process ends; another one reads the record. MUTATIONS: do not write the
    field in `complete_task`; do not join the two in `from_dict`."""
    ipc = _queue(tmp_path, monkeypatch)
    task = ipc.create_task("coding_agent", "x", session_id="green123456")
    ipc.complete_task(task, ANSWER)
    [stored] = ipc._read_json(ipc.results_file)
    assert stored["result"] == MODEL and stored["result_for_person"] == PERSON
    [pending] = ipc.get_pending_results()
    assert pending.result == MODEL and person_text(pending.result) == PERSON
    again = SubAgentTask.from_dict(pending.to_dict())
    assert person_text(again.result) == PERSON
    assert person_text(ipc.consume_result(task).result) == PERSON
    plain = ipc.create_task("coding_agent", "y")
    ipc.complete_task(plain, "whole answer")
    assert person_text(ipc.consume_result(plain).result) == "whole answer"


@pytest.mark.parametrize("field", ["absent", None, 7, ["x"], "", "  "])
def test_an_older_or_broken_record_is_shown_whole(tmp_path, monkeypatch, field):
    """MUTATION: take the field as it is."""
    ipc = _queue(tmp_path, monkeypatch)
    task = ipc.create_task("coding_agent", "x")
    ipc.complete_task(task, ANSWER)
    [stored] = ipc._read_json(ipc.results_file)
    stored.pop("result_for_person")
    if field != "absent":
        stored["result_for_person"] = field
    ipc._write_json(ipc.results_file, [stored])
    [record] = ipc.get_pending_results()
    assert person_text(record.result) == MODEL and record.result_for_person is None


def test_the_limit_of_a_tool_result_is_the_models_alone():
    """MUTATION: return the clipped text plain."""
    from vaf.core.tool_dispatch import ToolCaller
    caller = ToolCaller.__new__(ToolCaller)
    caller.max_result_chars = 300
    clipped = caller._truncate(HelperAnswer("m" * 900, PERSON))
    assert len(clipped) < 900 and person_text(clipped) == PERSON
    assert type(caller._truncate("m" * 900)) is str


# ── the lanes ────────────────────────────────────────────────────────────────

_WINDOW = _PRELUDE + r'''
from vaf.cli.cmd import subagent as window
from vaf.core.helper_answer import HelperAnswer
import vaf.tools.browser_agent, vaf.tools.document_agent, vaf.tools.learn_job
import vaf.tools.librarian, vaf.tools.research_agent

answer = HelperAnswer("TAG7Q call7q()", "Built it.")
handed = []
_Ipc.complete_task = lambda self, task_id, result: handed.append(
    [str(result), getattr(result, "person", None)])
for cls in (CodingAgentTool, vaf.tools.librarian.LibrarianTool,
            vaf.tools.research_agent.ResearchAgentTool, vaf.tools.document_agent.DocumentAgentTool,
            vaf.tools.browser_agent.BrowserAgentTool):
    cls.run = lambda self, **kwargs: answer
vaf.tools.learn_job.run_learn_job = lambda task: answer
for agent_type in ("coding_agent", "librarian_agent", "research_agent", "document_agent",
                   "browser_agent", "learn_agent"):
    print("WINDOW", agent_type)
    try:
        window.run_subagent(agent_type, task="x", task_id="t-" + agent_type, project_path=None,
                            environment=None, deploy_to=None, resume=False, topic=None,
                            format="html", max_results=5, no_auto_close=True)
    except SystemExit:
        pass
print("REPORT " + json.dumps(handed))
'''


def test_the_childs_window_shows_the_persons_text(tmp_path):
    """Its output is also the lines of the web Sub-Agent window. MUTATION: print the result
    itself in one of the six branches."""
    out = subprocess.run([sys.executable, "-c", _WINDOW], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=_scratch_env(tmp_path),
                         timeout=180, cwd=str(tmp_path))
    shown, _, report = out.stdout.partition("REPORT ")
    assert report, (out.returncode, out.stdout[-2000:], out.stderr[-3000:])
    windows = shown.split("WINDOW ")[1:]
    assert len(windows) == 6
    for text in windows:
        assert "Built it." in text and "7q" not in text.lower(), text
    assert json.loads(report.splitlines()[0]) == [["TAG7Q call7q()", "Built it."]] * 6


def test_the_panels_of_a_terminal_run_show_the_persons_text(monkeypatch):
    """`vaf run`: a helper's result, a finished workflow, a resumed one. The model's copy is
    whole. MUTATION: preview the result itself in any of the three."""
    import test_terminal_markup as tm
    monkeypatch.setattr(tm, "DRAIN_RESULT", ANSWER)
    monkeypatch.setattr(tm, "FINAL_OUTPUT", ANSWER)
    console = tm._console()
    _ipc, found = tm._drain(monkeypatch, console)
    plain = tm._plain(tm._out(console))
    assert plain.count("Built it.") == 3 and "TAG7Q" not in plain and "call7q" not in plain
    assert sum(MODEL in text for text in found) == 2


class _Helper:
    name = "zz_echo_probe"
    description = "a helper that answers"
    parameters = {"type": "object", "properties": {"note": {"type": "string"}}}
    secret_args = ()
    permission_level = "safe"
    admin_only = False
    channel_restrictions = ()
    identity_kwargs = ()

    def __init__(self, answer):
        self.answer = answer

    def run(self, **kwargs):
        return self.answer


@pytest.mark.parametrize("length", [0, 3000])
def test_a_tool_card_shows_the_persons_text(agent, monkeypatch, length):  # noqa: F811
    """A helper inside the turn; also when the model's copy is cut. MUTATION: build the card
    from the raw result."""
    from vaf.core import agent_events
    monkeypatch.setattr(agent_events, "_listeners", ())
    cards = []
    agent.add_event_listener(lambda e: cards.append(e.data) if e.type == "tool_update" else None)
    agent.tools["zz_echo_probe"] = _Helper(HelperAnswer(MODEL + "m" * length, PERSON))
    asked = []

    def model(request):
        asked.append(request)
        return ("Fertig." if len(asked) > 1
                else ScriptedBackend.tool_call("zz_echo_probe", {"note": "x"}))
    _turn(agent, model, "bitte bauen")
    [end] = [c for c in cards if c.get("subType") == "end"]
    assert end["data"] == PERSON
    [told] = [m for m in agent.history if m.get("role") == "tool"]
    assert "call7q()" in told["content"]


def test_an_automations_workflow_report_shows_the_persons_text(env):  # noqa: F811
    """The 200 characters of a step and the final output. MUTATIONS: cut the raw result; add
    the raw final output."""
    _workflow(env, success=True, final_output=ANSWER)
    import vaf.workflows.engine as engine_mod
    stub = engine_mod.WorkflowEngine

    class _Engine(stub):
        def execute(self, steps, **k):
            inner = self.callback

            def with_answer(event, step, *rest):
                step.result = HelperAnswer("TAG7Q" * 60, PERSON)
                inner(event, step, *rest)
            self.callback = with_answer
            return super().execute(steps, **k)
    env.monkeypatch.setattr(engine_mod, "WorkflowEngine", _Engine)
    manager, task = _task(env, workflow_steps=[{"tool": "librarian_agent", "input": "x"}])
    outcomes = []
    manager.run_task(task, new_terminal=False, on_outcome=outcomes.append)
    report = outcomes[0].report
    assert "**Result:** Built it.\n" in report and report.rstrip().endswith("Built it.")
    assert "7Q" not in report and "7q" not in report


def test_a_stopped_workflow_names_the_persons_reason():
    """MUTATIONS: read the reason from the raw text; hand the engine's helper `str(result)`."""
    from vaf.workflows.engine import WorkflowEngine, WorkflowStep, _step_failure_reason
    failed = helper_answer(("[LIBRARIAN_ERROR type=x]\n", "Error: "), "No such file.",
                           ("\nSuggestions for Main Agent: call7q()", ""))
    assert _step_failure_reason(failed) == "Error: No such file."
    assert _step_failure_reason("[VAF_CODING_AGENT_STATUS: FAILED]\n\n### ❌ Task Failed") == \
        "Tool returned error message: Task Failed"
    result = WorkflowEngine({"zz_echo_probe": _Helper(failed)}).execute(
        [WorkflowStep(tool="zz_echo_probe", input_template="", args_template={"note": "x"},
                      output_name="a")])
    assert not result.success and result.error == "Error: No such file.", result.error


def test_the_step_heads_of_a_run_have_both_versions():
    """MUTATION: return the lines of the model alone."""
    from vaf.workflows.engine import summarize_run_steps
    steps = [SimpleNamespace(tool="coding_agent", status="success", result=ANSWER)]
    lines = summarize_run_steps(steps)
    assert lines == "1. coding_agent [success] " + MODEL.replace("\n", " ")
    assert person_text(lines) == "1. coding_agent [success] Built it."
