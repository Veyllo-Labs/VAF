# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A tool that is started beside the dispatch funnel asks the same account question first.

Most lanes run a tool through `ToolCaller`. A few cannot: a workflow step whose sub-agent is a
process the engine waits for, the coder's continuation after a workflow, the coder's direct
answer to a history request, a held draft a person sends. Each asks `account_refusal` (or, in
the coder, the answer the run already holds) before it starts the tool. The last test lists
every place that calls a tool's `run` itself, with the reason it may."""
import ast
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from account_store import install
from vaf.auth import permissions

ROOT = Path(__file__).resolve().parents[1]
MEMBER = "ab12cd34-0000-4000-8000-000000000001"
OWNER = "ab12cd34-0000-4000-8000-0000000000aa"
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


@pytest.mark.parametrize("scope", [MEMBER, OWNER, None])
def test_a_spawned_step_runs_for_who_may_use_it(store, monkeypatch, scope):
    """A list that names it, and the owner while the store is down. MUTATION: refuse every
    spawned step - red."""
    store.permissions[MEMBER] = {"tools": ["my_custom", "librarian_agent"]}
    store.down = scope != MEMBER
    tools = {n: _Step(n) for n in ("my_custom", "librarian_agent")}
    out = _temporary_workflow(monkeypatch, tools, scope, "user" if scope == MEMBER else None)
    assert tools["librarian_agent"].ran == 1 and "librarian_agent RAN" in out, out


# ── the coder's continuation after a workflow ────────────────────────────────

def _continue(agent, coder):
    """The block of `Agent._try_workflow` that calls the coder again, run with this agent."""
    tree = ast.parse((ROOT / "vaf" / "core" / "agent.py").read_bytes())
    [block] = [n for n in ast.walk(tree) if isinstance(n, ast.If)
               and any(isinstance(c, ast.Call) and ast.unparse(c.func) == "coding_tool.run"
                       for s in n.body for c in ast.walk(s))
               and "coding_tool" in ast.unparse(n.test)]
    from vaf.core.tool_dispatch import account_refusal, assign_declared_identity
    values = {"self": agent, "coding_tool": coder, "project_path_hint": "/p", "final_output": "x",
              "account_refusal": account_refusal,
              "_assign_declared_identity": assign_declared_identity,
              "_continuation_call": lambda path: f"coding_agent({path})",
              "UI": SimpleNamespace(event=lambda *a, **k: None)}
    exec(compile(ast.Module([block], []), "agent.py", "exec"), values)
    return values


@pytest.mark.parametrize("allowed, down, ran", [
    (["coding_agent"], False, 1), (["read_file"], False, 0), (["coding_agent"], True, 0)])
def test_the_coders_continuation_needs_the_permission(store, allowed, down, ran):
    """Without it the person reads how to go on, as after a stop. MUTATION: drop the question
    from the condition - red."""
    store.permissions[MEMBER] = {"tools": allowed}
    store.down = down
    coder = _Step("coding_agent")
    agent = SimpleNamespace(_stop_due=lambda: False, _current_user_scope_id=MEMBER,
                            _current_username="alice", _current_user_role="user")
    values = _continue(agent, coder)
    assert coder.ran == ran
    assert ran or "coding_agent(/p)" in values["incomplete_tasks_hint"]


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


def test_no_unknown_place_runs_a_tool_beside_the_funnel():
    """MUTATION: call a tool's `run` in one more place - red. The way out is `ToolCaller`, or
    `account_refusal` before the call and a line above."""
    found, bounded = {}, set()
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        if "coder_templates" in path.parts:
            continue
        tree = ast.parse(path.read_bytes())
        held = {ast.unparse(t) for n in ast.walk(tree)
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                and re.search(r"Tool$|tools(\.get)?$|get_tool$|resolve_tool$", ast.unparse(n.value.func))
                for t in n.targets}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("run_tool_bounded"):
                bounded.add(path.relative_to(ROOT).as_posix())
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run":
                who = ast.unparse(node.func.value)
                if who in held or re.search(r"(^|[._])tool$|Tool\(\)$|tools(\[|\.get\()", who):
                    key = (path.relative_to(ROOT).as_posix(), who)
                    found[key] = found.get(key, 0) + 1
    assert found == _KNOWN
    # The funnel, the held draft (above) and the engine's rollback lane, which only the
    # machine owner's and the administrators' runs take.
    assert bounded == {"vaf/core/tool_dispatch.py", "vaf/core/outbound_hold.py",
                       "vaf/workflows/engine.py"}
