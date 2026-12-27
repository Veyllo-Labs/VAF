# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An automation belongs to its own context, not to the process.

MEASURED BEFORE, with the real `run_task` on a thread: it wrote a flag into os.environ for its
whole duration. Scheduled runs execute in the server process, so a chat turn running beside one
lost its live updates and matched no workflow, DeepSeek Auto sent it to the pro model, and an
agent built without `run_kind` counted as an automation. Of two overlapping automations the one
that ended first took the flag away from the other.

The run now declares itself in its own context (`subagent_ipc.BackgroundRun`), as a thinking run
does (tests/test_thinking_run_context_isolation.py, whose probes are used here). Every test drives
the real `AutomationManager.run_task`; only its agent is a stand-in that parks until the test lets
it go on.
"""
import contextvars
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.agent as agent_mod
from vaf import ScriptedBackend
from vaf.core import automation
from vaf.core.automation import AutomationManager, AutomationTask
from vaf.core.bounded_run import run_bounded
from vaf.core.processes import agent_env, run_foreground
from vaf.core.session import TurnStatus
from vaf.core.subagent_ipc import (BackgroundRun, get_current_background_run,
                                   in_automation_run, set_current_background_run)
from test_thinking_run_context_isolation import (  # noqa: F401 - iso is a fixture
    _on_thread, _resolve, _spawn_env, iso)

RealAgent = agent_mod.Agent
FLASH, PRO = "deepseek-flash", "deepseek-v4-pro"


def _matches_workflows() -> bool:
    """Whether a turn here gets past the automation check of the workflow routing: the next
    check asks for running sub-agents, and one that runs ends the routing without a model."""
    asked = []
    RealAgent._try_workflow(SimpleNamespace(
        get_live_session_subagents=lambda: asked.append(1) or ["busy"]), "build me a site", None)
    return bool(asked)


def _ask_user_lane(monkeypatch) -> str:
    """Where `ask_user` goes when the call names no agent."""
    from vaf.tools.ask_user import AskUserTool
    tool = AskUserTool()
    tool._run_automation_handoff = lambda **kw: "handoff"
    return tool.run(message="Which one?", user_scope_id="s1", username="u")


def _built_kind():
    """The run kind of an agent built here without one."""
    return RealAgent(backend=ScriptedBackend(["ok"]), register_signals=False)._run_kind


def _observe(lab, tag) -> dict:
    return {"emit": agent_mod._emit_to_web_ui(), "model": _resolve(),
            "matches": _matches_workflows(), "ask": _ask_user_lane(lab.monkeypatch),
            "built": _built_kind(),
            "worker": run_bounded(lambda: (in_automation_run(), agent_mod._emit_to_web_ui(),
                                           _resolve()), timeout=20, label="probe"),
            "child": _spawn_env(lab.iso, tag).get("VAF_BACKGROUND_RUN"),
            "command": agent_env().get("VAF_BACKGROUND_RUN")}


AS_A_CHAT = {"emit": True, "model": FLASH, "matches": True, "ask": "tracked", "built": None,
             "worker": (False, True, FLASH), "child": None, "command": None}
AS_THE_RUN = {"emit": False, "model": PRO, "matches": False, "ask": "handoff",
              "built": "automation", "worker": (True, False, PRO), "child": "automation",
              "command": "automation"}


class _Slot:
    """One run: it parks where the test wants it (`init_chat` or `chat_step`)."""

    def __init__(self, park_at, raises=None):
        self.park_at, self.raises = park_at, raises
        self.entered, self.release = threading.Event(), threading.Event()
        self.seen, self.prompt = {}, None

    def park(self, where):
        if where == self.park_at:
            self.entered.set()
            assert self.release.wait(30)


@pytest.fixture
def lab(iso, monkeypatch, tmp_path):  # noqa: F811 - the imported fixture
    from vaf.core import thinking_mode
    from vaf.core.lock_manager import LockManager
    monkeypatch.setattr(automation, "bind_identity", lambda *a, **k: None)
    monkeypatch.setattr(automation, "resolve_scope_identity", lambda *a, **k: None)
    monkeypatch.setattr(automation, "_push_result_to_web_ui", lambda *a, **k: None)
    monkeypatch.setattr(AutomationManager, "_sync_workspace_automation_state",
                        lambda *a, **k: None)
    monkeypatch.setattr("vaf.memory.rag.turn_memory_context", lambda *a, **k: "")
    monkeypatch.setattr(LockManager, "acquire", lambda lock_id: True)
    monkeypatch.setattr(LockManager, "release", lambda lock_id: None)
    monkeypatch.setattr(thinking_mode, "deliver_tracked_message",
                        lambda *a, **k: {"id": "r1", "delivered": True})
    # The answer of the not-handed-over lane, whatever its wording.
    from vaf.tools.ask_user import AskUserTool
    real_run = AskUserTool.run
    monkeypatch.setattr(AskUserTool, "run", lambda self, **kw: (
        "handoff" if real_run(self, **kw) == "handoff" else "tracked"))

    world = SimpleNamespace(iso=iso, monkeypatch=monkeypatch, slots={}, store=tmp_path / "tasks")

    class _Agent:
        tools = {}
        _clean_reasoning = RealAgent._clean_reasoning
        _sanitize_response = RealAgent._sanitize_response
        last_turn = TurnStatus()

        def __init__(self, *a, **k):
            self.history = []
            self.slot = world.slots[threading.current_thread().name]
            self.slot.seen["build"] = _observe(world, f"{id(self)}-build")
            if self.slot.raises:
                raise self.slot.raises

        def load_model(self):
            pass

        def init_chat(self):
            self.slot.park("init_chat")
            self.history = [{"role": "system", "content": "system"}]

        def chat_step(self, prompt, stream_callback=None, **k):
            self.slot.prompt = self.history[0]["content"]
            self.slot.park("chat_step")
            self.slot.seen["turn"] = _observe(world, f"{id(self)}-turn")
            return "The report."

        def shutdown(self):
            pass

    monkeypatch.setattr(agent_mod, "Agent", _Agent)
    yield world
    for slot in world.slots.values():
        slot.release.set()


def _run_now(lab, name, slot):
    """`run_task` on this thread, the way the scheduler's thread calls it."""
    lab.slots[threading.current_thread().name] = slot
    AutomationManager(storage_dir=str(lab.store)).create(AutomationTask(
        id=name, name=name, prompt="Write the report.", frequency="daily", time="06:00"))
    manager = AutomationManager(storage_dir=str(lab.store))
    return manager.run_task(manager.get(name), new_terminal=False)


def _start(lab, name, park_at="chat_step"):
    slot = _Slot(park_at)
    thread = threading.Thread(target=_run_now, args=(lab, name, slot), daemon=True, name=name)
    thread.start()
    assert slot.entered.wait(30), "the run never reached its agent"
    return slot, thread


def _finish(slot, thread):
    slot.release.set()
    thread.join(30)
    assert not thread.is_alive() and "turn" in slot.seen


def test_a_chat_beside_an_automation_stays_a_chat(lab):
    """The automation is parked in its turn on its thread; the chat runs on another. MUTATION,
    once per reader (`_emit_to_web_ui`, `_try_workflow`, the run kind fallback in
    `Agent.__init__`, `_deepseek_pro_trigger`, `AskUserTool.run`): set an environment flag in
    `run_task` and let that one reader ask it - red."""
    slot, thread = _start(lab, "0c0e0001")
    chat = _on_thread(lambda: _observe(lab, "chat"))
    _finish(slot, thread)
    assert chat == AS_A_CHAT


def test_the_automation_itself_is_one_everywhere(lab):
    """On its own thread, in its turn (which `run_bounded` runs on a worker), in a worker of
    that worker, and in the environment of a sub-agent and of a command it starts. MUTATIONS: do
    not declare the run in `run_task`; leave the run out of `processes.agent_env` - red."""
    slot, thread = _start(lab, "0c0e0001")
    _finish(slot, thread)
    assert slot.seen == {"build": AS_THE_RUN, "turn": AS_THE_RUN}


@pytest.mark.parametrize("park_at", ["init_chat", "chat_step"])
def test_a_run_that_ends_first_takes_nothing_from_the_other(lab, park_at):
    """The other one still waits for its prompt, or for its turn. Both are told that they are
    an automation. MUTATION: declare the run in a module global instead of the context - red."""
    first, first_thread = _start(lab, "0c0e0001")
    second, second_thread = _start(lab, "0c0e0002", park_at)
    _finish(first, first_thread)
    _finish(second, second_thread)
    assert second.seen["turn"] == AS_THE_RUN
    for slot in (first, second):
        assert "## AUTOMATION MODE" in slot.prompt


@pytest.mark.parametrize("raises", [None, ValueError("no agent")])
@pytest.mark.parametrize("prior", [None, BackgroundRun("thinking", "runS0001")])
def test_the_caller_gets_its_own_declaration_back(lab, prior, raises):
    """Also when the run raised. MUTATION: declare None at the end of `run_task` instead of what
    was declared before - red."""
    slot = _Slot(None, raises)

    def _caller():
        set_current_background_run(prior)
        _run_now(lab, "0c0e0001", slot)
        return get_current_background_run()

    assert contextvars.copy_context().run(_caller) == prior
    assert slot.seen["build"]["child"] == "automation"


def test_a_worker_left_behind_at_the_time_limit_stays_quiet(lab, monkeypatch):
    """The run gives up on a turn that takes too long; the abandoned worker goes on. It used to
    lose the process flag with the end of the run and turned audible. MUTATION: do not declare
    the run in `run_task` - red."""
    lab.iso["settings"]["automation_run_timeout_seconds"] = 0.2
    monkeypatch.setattr(automation, "_wait_for_abandoned_run", lambda done: False)
    seen = threading.Event()
    slot, thread = _start(lab, "0c0e0001")
    thread.join(30)
    assert not thread.is_alive() and "turn" not in slot.seen
    real = slot.seen

    class _Seen(dict):
        def __setitem__(self, key, value):
            real[key] = value
            seen.set()

    slot.seen = _Seen()
    slot.release.set()
    assert seen.wait(30)
    assert real["turn"] == AS_THE_RUN


_A_PROGRAM_OF_THE_PERSONS_OWN = """
import json, vaf
from vaf.core.agent_events import runs_in_background
agent = vaf.CoreAgent(backend=vaf.ScriptedBackend(["ok"]), register_signals=False)
print("SEEN" + json.dumps([agent._run_kind, runs_in_background(agent),
                           agent._turn_is_from_the_user("yes, do it")]))
"""


@pytest.mark.parametrize("declared, seen", [
    (BackgroundRun("automation"), ["automation", True, False]),
    (None, [None, False, True]),
])
def test_a_program_an_automation_starts_is_part_of_it(iso, declared, seen):  # noqa: F811
    """A command of the automation's agent, started as `host_bash` and `python_exec` start one,
    that builds an agent of its own and names no run kind: nobody is asked, and its prompt never
    counts as the user's answer to an open question. The same command of a chat is a person's.
    MUTATION: leave the run out of `processes.agent_env` - red."""
    def _call():
        set_current_background_run(declared)
        return run_foreground([sys.executable, "-c", _A_PROGRAM_OF_THE_PERSONS_OWN],
                              timeout=120, shell=False, env=agent_env())

    done = contextvars.copy_context().run(_call)
    lines = [line for line in done.stdout.splitlines() if line.startswith("SEEN")]
    assert lines, done.stderr[-2000:]
    assert json.loads(lines[0][4:]) == seen


def test_a_command_gets_the_run_but_not_its_provider(iso):  # noqa: F811
    """The provider and model a thinking run is pinned to are for VAF's own sub-agents. MUTATION:
    put `child_env` into `processes.agent_env` - red."""
    def _call():
        set_current_background_run(BackgroundRun("thinking", "runS0001", provider="openai",
                                                 model="gpt-4o-mini"))
        return agent_env()

    env = contextvars.copy_context().run(_call)
    assert (env["VAF_BACKGROUND_RUN"], env["VAF_BACKGROUND_RUN_ID"]) == ("thinking", "runS0001")
    assert "VAF_PROVIDER" not in env and "VAF_MODEL_OVERRIDE" not in env


@pytest.mark.parametrize("declared, passed_on", [
    (None, {}),
    (BackgroundRun("automation"), {"VAF_BACKGROUND_RUN": "automation"}),
    (BackgroundRun("thinking", "runS0002"),
     {"VAF_BACKGROUND_RUN": "thinking", "VAF_BACKGROUND_RUN_ID": "runS0002"}),
])
def test_a_command_gets_nothing_of_an_inherited_run(iso, monkeypatch, declared,  # noqa: F811
                                                    passed_on):
    """In a sub-agent of a thinking run, whose own environment names that run: a context that
    declares another run, or none, decides alone. MUTATIONS: keep either inherited name in
    `processes.agent_env` - red."""
    monkeypatch.setenv("VAF_BACKGROUND_RUN", "thinking")
    monkeypatch.setenv("VAF_BACKGROUND_RUN_ID", "runS0001")

    def _call():
        set_current_background_run(declared)
        return agent_env()

    env = contextvars.copy_context().run(_call)
    assert {k: v for k, v in env.items() if k.startswith("VAF_BACKGROUND_RUN")} == passed_on


def test_no_code_asks_the_process_whether_it_is_an_automation():
    """MUTATION: read or set the variable anywhere in vaf/ - red."""
    root = Path(agent_mod.__file__).resolve().parents[1]
    assert (root / "core" / "automation.py").is_file()
    named = [path.relative_to(root).as_posix() for path in root.rglob("*.py")
             if "VAF_IN_AUTOMATION" in path.read_text(encoding="utf-8")]
    assert named == []
