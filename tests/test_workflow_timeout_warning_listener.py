# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`execute_workflow` warns when a step stays silent for too long. The warning comes from a thread
of its own and reaches a listener on the agent that started the workflow, with that agent's
stamp, like every other line of the run.
"""
import threading
import time
import types

from vaf.core import agent_events


def test_the_timeout_warning_reaches_the_agents_own_listener(monkeypatch):
    """The clock of the tool is moved past the limit once the step runs, so the real watchdog
    warns at its next look. MUTATION: start the watchdog on a bare thread - red (only a process
    listener hears it)."""
    import vaf.core.subagent_ipc as ipc_mod
    import vaf.tools.workflow_executor as wfx
    import vaf.workflows.background as background
    import vaf.workflows.engine as engine_mod
    import vaf.workflows.templates as templates_mod
    import vaf.workflows.tool_overlay as overlay_mod

    ahead = [0.0]
    monkeypatch.setattr(wfx, "time", types.SimpleNamespace(
        time=lambda: time.time() + ahead[0], sleep=time.sleep, monotonic=time.monotonic))

    step = types.SimpleNamespace(tool="dummy_tool", description="a step")

    class SilentEngine:
        def __init__(self, tools=None, callback=None, **kw):
            self.callback = callback

        def execute(self, steps, variables=None, check_stop=None, **kw):
            self.callback("start", step, 1, 1)
            ahead[0] = 3600.0
            until = time.monotonic() + 20
            while not check_stop() and time.monotonic() < until:
                threading.Event().wait(0.05)
            return types.SimpleNamespace(success=False, final_output="", error="stopped", paused=False)

    def no_ipc():
        raise RuntimeError("no queue in this test")

    monkeypatch.setattr(ipc_mod, "get_ipc", no_ipc)
    monkeypatch.setattr(background, "enabled", lambda **kw: False)
    monkeypatch.setattr(templates_mod, "get_template",
                        lambda wid: {"name": "Quiet", "variables": {}, "defaults": {}})
    monkeypatch.setattr(engine_mod, "create_workflow", lambda template: [step])
    monkeypatch.setattr(engine_mod, "WorkflowEngine", SilentEngine)
    monkeypatch.setattr(overlay_mod, "workflow_primitives", lambda: {"dummy_tool": object()})

    agent = types.SimpleNamespace(current_session_id="green123456", _current_user_scope_id="scope-a",
                                  tools={}, event_listeners=[])
    heard = []
    agent_events.add_agent_listener(agent, heard.append)
    with agent_events.producing(agent):
        wfx.ExecuteWorkflowTool().run(workflow_id="quiet", _agent=agent)

    lines = [e for e in heard if e.type == "workflow_output_stream"]
    warnings = [e for e in lines if "Step-Timeout" in e.data["line"]]
    assert len(warnings) == 1, [e.data for e in lines]
    others = [e for e in lines if e is not warnings[0]]
    assert others
    for event in (warnings[0], others[0]):
        assert (event.session_id, event.user_scope_id) == ("green123456", "scope-a")
