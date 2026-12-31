# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A tool that is started beside the dispatch funnel asks the same account question first.

Most lanes run a tool through `ToolCaller`. A few cannot: a workflow step whose sub-agent is a
process the engine waits for, the coder's continuation after a workflow, the coder's direct
answer to a history request, a held draft a person sends, the learn button. Each asks `account_refusal` (or, in
the coder, the answer the run already holds) before it starts the tool. The last tests list
every place that calls a tool's `run` itself or starts a sub-agent, with the reason it may."""
import ast
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from account_store import install
from vaf.auth import permissions
from vaf.workflows.engine import SPAWNABLE_STEP_TOOLS

ROOT = Path(__file__).resolve().parents[1]
MEMBER = "ab12cd34-0000-4000-8000-000000000001"
OWNER = "ab12cd34-0000-4000-8000-0000000000aa"
SECOND_ADMIN = "beef5678-0000-4000-8000-000000000002"
UNREADABLE = "could not be read just now"
NOT_ENABLED = "not enabled for your account"


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr("vaf.core.config.get_local_admin_scope_id", lambda: OWNER)
    monkeypatch.delenv("VAF_ALLOWED_TOOLS", raising=False)
    return install(monkeypatch)


class _Step:
    description = "records calls"
    permission_level = "read"
    parameters = {"type": "object", "properties": {}}
    identity_kwargs = ()

    def __init__(self, name, then=None):
        self.name, self.then, self.ran = name, then, 0

    def run(self, **kwargs):
        self.ran += 1
        if self.then:
            self.then()
        return f"{self.name} RAN"


# ── the step of a temporary workflow that runs inline ────────────────────────

def _temporary_workflow(monkeypatch, tools, scope, role):
    """The real builder tool with an agent whose registry holds a tool no background process
    has, so the plan runs inline and its sub-agent steps are spawned and waited for."""
    from vaf.tools.agent_workflow_builder import AgentWorkflowBuilderTool
    for key in ("VAF_IN_SUBAGENT_TERMINAL", "VAF_AGENT_TYPE", "VAF_TASK_ID"):
        monkeypatch.delenv(key, raising=False)
    agent = SimpleNamespace(tools=tools, prompt_manager=None, _current_username="alice",
                            _current_user_scope_id=scope, _current_user_role=role)
    return AgentWorkflowBuilderTool().run(
        action="run_temp", name="Plan", _agent=agent, skip_validation=True,
        steps=[{"tool": "my_custom", "input": "x", "output": "a"},
               {"tool": "librarian_agent", "input": "y", "output": "b"}])


def test_a_spawned_step_needs_the_accounts_permission(store, monkeypatch):
    """MUTATION: drop the `account_refusal` question from the spawn branch - red."""
    store.permissions[MEMBER] = {"tools": ["agent_workflow", "my_custom"]}
    tools = {n: _Step(n) for n in ("my_custom", "librarian_agent")}
    out = _temporary_workflow(monkeypatch, tools, MEMBER, "user")
    assert tools["my_custom"].ran == 1 and tools["librarian_agent"].ran == 0, out
    assert NOT_ENABLED in out


def test_a_spawned_step_is_refused_while_the_permission_cannot_be_read(store, monkeypatch):
    """The store fails after the first step. MUTATION: the same - red."""
    store.permissions[MEMBER] = {"tools": ["agent_workflow", "my_custom", "librarian_agent"]}

    def outage():
        store.down = True
        permissions.invalidate_permissions_cache()
    tools = {"my_custom": _Step("my_custom", outage), "librarian_agent": _Step("librarian_agent")}
    out = _temporary_workflow(monkeypatch, tools, MEMBER, "user")
    assert tools["my_custom"].ran == 1 and tools["librarian_agent"].ran == 0, out
    assert UNREADABLE in out


@pytest.mark.parametrize("down", [True, False])
@pytest.mark.parametrize("name", SPAWNABLE_STEP_TOOLS)
def test_a_refused_spawned_step_is_a_failed_step(store, name, down):
    """Each tool a step can spawn, with the declarations of the real one: it does not start, the
    step has failed, and the refusal is no output for the next step. MUTATION: open the refusal
    with a word no failure rule knows - red."""
    from vaf.workflows.engine import StepStatus, WorkflowEngine, WorkflowStep
    from vaf.tools.browser_agent import BrowserAgentTool
    from vaf.workflows.tool_overlay import workflow_primitives
    store.permissions[MEMBER] = {"tools": ["my_custom"]}
    store.down = down
    real = {"browser_agent": BrowserAgentTool(), **workflow_primitives()}[name]
    started = []
    tool = type("Real", (type(real),), {"run": lambda self, **k: started.append(k)})()
    after = _Step("my_custom")
    steps = [WorkflowStep(tool=name, input_template="x", output_name="a"),
             WorkflowStep(tool="my_custom", input_template="{a}", output_name="b")]
    result = WorkflowEngine({name: tool, "my_custom": after}, user_scope_id=MEMBER, username="alice",
                            user_role="user").execute(steps, variables={}, wait_for_subagents=True)
    assert started == [] and after.ran == 0
    assert steps[0].status == StepStatus.FAILED and not result.success
    assert (UNREADABLE if down else NOT_ENABLED) in str(result.error)
    assert not result.outputs.get("a")


@pytest.mark.parametrize("scope", [MEMBER, OWNER, None])
def test_a_spawned_step_runs_for_who_may_use_it(store, monkeypatch, scope):
    """A list that names it, and the owner while the store is down. MUTATION: refuse every
    spawned step - red."""
    store.permissions[MEMBER] = {"tools": ["my_custom", "librarian_agent"]}
    store.down = scope != MEMBER
    tools = {n: _Step(n) for n in ("my_custom", "librarian_agent")}
    out = _temporary_workflow(monkeypatch, tools, scope, "user" if scope == MEMBER else None)
    assert tools["librarian_agent"].ran == 1 and "librarian_agent RAN" in out, out


@pytest.mark.parametrize("down", [True, False])
def test_an_inline_plan_runs_for_a_second_administrator(store, monkeypatch, down):
    """No list limits an administrator, and a store that is down does not stop one: neither the
    step that goes through the funnel nor the spawned one. MUTATION: leave `user_role` out of the
    builder's engine - red for both."""
    store.permissions[SECOND_ADMIN] = {"tools": ["read_file"]}
    store.down = down
    tools = {n: _Step(n) for n in ("my_custom", "librarian_agent")}
    out = _temporary_workflow(monkeypatch, tools, SECOND_ADMIN, "admin")
    assert [t.ran for t in tools.values()] == [1, 1], out


# ── the coder's continuation after a workflow ────────────────────────────────

def _continue(agent, coder):
    """The question and the block of `Agent._try_workflow` that calls the coder again, run with
    this agent."""
    tree = ast.parse((ROOT / "vaf" / "core" / "agent.py").read_bytes())
    [block] = [n.body[i:i + 2] for n in ast.walk(tree) if isinstance(n, ast.If)
               for i, s in enumerate(n.body)
               if isinstance(s, ast.Assign) and "account_refusal" in ast.unparse(s)
               and "coding_tool.run(" in ast.unparse(ast.Module(n.body[i + 1:i + 2], []))]
    from vaf.core.tool_dispatch import account_refusal, assign_declared_identity
    values = {"self": agent, "coding_tool": coder, "project_path_hint": "/p", "final_output": "x",
              "account_refusal": account_refusal,
              "_assign_declared_identity": assign_declared_identity,
              "_continuation_call": lambda path: f"coding_agent({path})",
              "UI": SimpleNamespace(event=lambda *a, **k: None)}
    exec(compile(ast.Module(block, []), "agent.py", "exec"), values)
    return values


@pytest.mark.parametrize("allowed, down, ran", [
    (["coding_agent"], False, 1), (["read_file"], False, 0), (["coding_agent"], True, 0)])
def test_the_coders_continuation_needs_the_permission(store, allowed, down, ran):
    """Without it the person reads the account's refusal. MUTATIONS: drop the question - red; give
    the advice of a stopped turn instead - red."""
    store.permissions[MEMBER] = {"tools": allowed}
    store.down = down
    coder = _Step("coding_agent")
    agent = SimpleNamespace(_stop_due=lambda: False, _current_user_scope_id=MEMBER,
                            _current_username="alice", _current_user_role="user")
    values = _continue(agent, coder)
    assert coder.ran == ran
    if not ran:
        hint = values["incomplete_tasks_hint"]
        assert (UNREADABLE if down else NOT_ENABLED) in hint and "`/p`" in hint
        assert "coding_agent(/p)" not in hint, "advice to make the call that is refused"


def test_a_stopped_turn_still_says_how_to_go_on(store):
    """MUTATION: drop the stop from the condition - red."""
    coder = _Step("coding_agent")
    agent = SimpleNamespace(_stop_due=lambda: True, _current_user_scope_id=None,
                            _current_username="alice", _current_user_role=None)
    assert "coding_agent(/p)" in _continue(agent, coder)["incomplete_tasks_hint"] and not coder.ran


# ── the coder's direct answer about a project's history ──────────────────────

@pytest.mark.parametrize("task, tool", [
    ("show the history", "project_history"), ("rollback auf a2200c1", "project_rollback"),
    ("mach bitte einen Rollback", "project_history")])
def test_the_coders_history_answer_needs_the_permission(store, monkeypatch, tmp_path, task, tool):
    """MUTATION: drop the `_account_lets` question from the history path - red."""
    import vaf.tools.project_git as project_git
    from vaf.tools import coder
    ran = []
    monkeypatch.setattr(coder, "_project_path_refusal", lambda *a: "")
    for cls in ("ProjectHistoryTool", "ProjectRollbackTool"):
        monkeypatch.setattr(getattr(project_git, cls), "run",
                            lambda self, **k: ran.append(self.name) or "DONE")

    def ask():
        permissions.invalidate_permissions_cache()
        return coder.CodingAgentTool().run(task=task, project_path=str(tmp_path),
                                           user_scope_id=MEMBER, user_role="user")
    store.permissions[MEMBER] = {"tools": ["coding_agent"]}
    assert f"'{tool}' is {NOT_ENABLED}" in ask() and ran == []
    store.permissions[MEMBER] = {"tools": ["coding_agent", tool]}
    assert "DONE" in ask() and ran == [tool]


# ── a held draft that a person sends ─────────────────────────────────────────

@pytest.mark.parametrize("allowed, down, says", [
    (["send_whatsapp"], False, ""), (["read_file"], False, NOT_ENABLED),
    (["send_whatsapp"], True, UNREADABLE)])
def test_a_held_draft_waits_when_the_tool_is_not_allowed(store, monkeypatch, tmp_path, allowed,
                                                         down, says):
    """Nothing leaves, and the draft can be sent later. MUTATION: drop the question from
    `approve_call` - red."""
    from vaf.core import channel_message_store as drafts
    from vaf.core import outbound_hold
    from vaf.core.platform import Platform
    from vaf.tools.send_whatsapp import SendWhatsAppTool
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr("vaf.core.agent_events.announce_change", lambda scope, signal: None)
    monkeypatch.setattr(outbound_hold, "wake_after_send", lambda *a, **k: None)
    sent = []
    tool = SimpleNamespace(delivery_markers=SendWhatsAppTool.delivery_markers,
                           run=lambda **k: sent.append(k) or "Message sent via WhatsApp.")
    store.permissions[MEMBER] = {"tools": allowed}
    store.down = down
    entry = outbound_hold.park_messenger_call("send_whatsapp", {"to_phone": "+1", "message": "x"},
                                              username="alice", user_scope_id=MEMBER)
    before = drafts.held_send(entry, "alice", MEMBER)["state"]
    out = outbound_hold.approve_call(entry, username="alice", user_scope_id=MEMBER,
                                     user_role="user", tools={"send_whatsapp": tool})
    after = drafts.held_send(entry, "alice", MEMBER)["state"]
    if says:
        assert sent == [] and not out["ok"] and says in out["result"] and after == before
    else:
        assert out["ok"] and len(sent) == 1 and after == "sent"


# ── every place that calls a tool's run itself ───────────────────────────────

_KNOWN = {
    # the funnel's own run, and the bounded run every other caller of it shares
    ("vaf/core/tool_dispatch.py", "tool"): 2,
    # ask the account question themselves, tested above
    ("vaf/workflows/engine.py", "tool"): 1,
    ("vaf/core/agent.py", "coding_tool"): 1,
    ("vaf/tools/coder.py", "ProjectHistoryTool()"): 2,
    ("vaf/tools/coder.py", "ProjectRollbackTool()"): 1,
    # the child process of a sub-agent: whoever started it asked
    ("vaf/cli/cmd/subagent.py", "tool"): 5,
    # inside a tool the funnel runs (the git tools' folder, a syntax check after a write)
    ("vaf/tools/coder.py", "self.tool"): 1,
    ("vaf/tools/coder.py", "linter_tool"): 2,
    # a tool's own building block: the permission for the tool covers what it is made of
    ("vaf/tools/filesystem.py", "WriteFileTool()"): 2,
    ("vaf/tools/learn_attached_knowledge.py", "LearnDocumentTool()"): 1,
    ("vaf/tools/repair_report.py", "agent"): 1,
    ("vaf/tools/research_agent.py", "web"): 1,
    ("vaf/tools/research_agent.py", "web_tool"): 1,
}


# Who starts a sub-agent, and the workflow child, without calling a tool's `run`.
_STARTERS = {
    # the sub-agent tools' own `run`: whoever called it asked
    "vaf/tools/browser_agent.py": 1, "vaf/tools/coder.py": 1, "vaf/tools/document_agent.py": 1,
    "vaf/tools/learn_document.py": 1, "vaf/tools/librarian.py": 1, "vaf/tools/research_agent.py": 1,
    # a workflow, whose engine asks for the template and for every step
    "vaf/workflows/background.py": 2,
    # the learn button asks for `learn_document` (tests/test_learn_reads_for_the_account.py)
    "vaf/harness/web_server.py": 1,
}

_GIVES_A_TOOL = re.compile(r"Tool$|tools(\.get)?$|get_tool$|resolve_tool$")


def _is_a_tool(value, held=()):
    """Does this expression hold a tool? By its shape: an entry of a `...tools` mapping, what a
    lookup or a tool class gives, an instance of a class taken from any mapping, or a name that
    holds one of them."""
    if isinstance(value, ast.BoolOp):
        return any(_is_a_tool(v, held) for v in value.values)
    if isinstance(value, ast.IfExp):
        return _is_a_tool(value.body, held) or _is_a_tool(value.orelse, held)
    if isinstance(value, ast.Subscript):
        return bool(re.search(r"tools$", ast.unparse(value.value)))
    if isinstance(value, ast.Call):
        return isinstance(value.func, ast.Subscript) or bool(
            _GIVES_A_TOOL.search(ast.unparse(value.func)))
    name = ast.unparse(value)
    return name in held or bool(re.search(r"(^|[._])tool$", name))


def _direct_runs(tree):
    """The receivers of every `.run(...)` on a tool in this module."""
    held = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if _is_a_tool(node.value):
                held |= {ast.unparse(t) for t in targets}
    return [ast.unparse(n.func.value) for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "run" and _is_a_tool(n.func.value, held)]


def _modules():
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        if "coder_templates" not in path.parts:
            yield path.relative_to(ROOT).as_posix(), ast.parse(path.read_bytes())


def _calls_of(tree, name):
    return sum(isinstance(n, ast.Call) and re.search(rf"(^|\.){name}$", ast.unparse(n.func)) is not None
               for n in ast.walk(tree))


@pytest.mark.parametrize("code, seen", [
    ("tool = self.tools.get(n)\ntool.run()", 1),
    ("handler = self.tools[n]\nhandler.run()", 1),
    ("handler: object = agent.tools[n]\nhandler.run()", 1),
    ("handler = self.tools.get(n) or tools[m]\nhandler.run()", 1),
    ("if (handler := all_tools[n]):\n    handler.run()", 1),
    ("self.tools[n].run()", 1),
    ("registry[n]().run()", 1),
    ("handler = registry[n]()\nhandler.run()", 1),
    ("WriteFileTool().run()", 1),
    ("engine = WorkflowEngine(tools)\nengine.run()", 0),
    ("handler = rows[n]\nhandler.run()\nsubprocess.run([])", 0)])
def test_the_scan_sees_every_shape_of_a_direct_call(code, seen):
    """MUTATION: drop the subscript, or the call on one, from `_is_a_tool` - red."""
    assert len(_direct_runs(ast.parse(code))) == seen


def test_no_unknown_place_runs_a_tool_beside_the_funnel():
    """MUTATION: call a tool's `run` in one more place - red. The way out is `ToolCaller`, or
    `account_refusal` before the call and a line above."""
    found, bounded = {}, set()
    for name, tree in _modules():
        for who in _direct_runs(tree):
            found[name, who] = found.get((name, who), 0) + 1
        if _calls_of(tree, "run_tool_bounded"):
            bounded.add(name)
    assert found == _KNOWN
    # The funnel, the held draft (above) and the engine's rollback lane, which only the
    # machine owner's and the administrators' runs take.
    assert bounded == {"vaf/core/tool_dispatch.py", "vaf/core/outbound_hold.py",
                       "vaf/workflows/engine.py"}


def test_no_unknown_place_starts_a_sub_agent():
    """MUTATION: call `spawn_subagent` in one more place - red. The way out is the tool that
    starts it, or `account_refusal` for that tool before the start and a line above."""
    found = {name: count for name, tree in _modules()
             if (count := _calls_of(tree, "spawn_subagent"))}
    assert found == _STARTERS
