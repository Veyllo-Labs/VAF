# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A long turn keeps its request, and the <user_intent> block names the message being answered.

MEASURED LIVE, one 37-round tool turn ("start a client on a virtual display, take a screenshot,
look at it"): the context crossed the compression limit at round 20, and from then on the
compression ran after every tool result, keeping "system + the recent messages". By round ~34
the person's own request had left that window. What remained was the <user_intent> block - and
that block was one message behind in every turn, because the system prompt was built before
the new intent was written (prompt 14:43:29, intent 14:43:32). The model read the previous
message as "the authoritative current task", re-ran it and called the actual task an accident.
The saved chat then had no steps for the turn at all: the save anchors on the request.

Driven through the REAL Agent.chat_step with only the model replaced.

MUTATION: write the intent after the prompt build again and the first test goes red; let a
non-person turn write it and the second goes red; drop the anchor from ContextManager.compress
and the compression and long-turn tests go red.
"""
import contextvars
import re

import pytest

from vaf import ScriptedBackend
from vaf.core.context import CONTEXT_RESTORED_PREFIX, ContextManager, turn_anchor_index
from vaf.core.main_persistence import MainPersistenceManager
from vaf.core.platform import Platform
from vaf.core.session import turn_context_messages_since_last_user
from vaf.core.subagent_ipc import BackgroundRun, set_current_background_run
from vaf.tools.base import BaseTool

SESSION = "green123456"


@pytest.fixture
def make_agent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))

    def _make(run_kind="chat", **overrides):
        from vaf.core.agent import Agent
        # A scripted model: each round asks the turn's `_Model` (set by `_turn`).
        a = Agent(register_signals=False, run_kind=run_kind, config_overrides=overrides or None,
                  backend=ScriptedBackend(lambda request: a.model(request), aside="ok"))
        a.current_session_id = SESSION
        a._current_chat_source = "web"
        a.init_chat()
        a._bind_session_persistence(SESSION)
        return a
    return _make


class _Model:
    """Each round of the turn answers one of `steps` tool rounds, then a final answer; the
    asides say ok. `seen` holds each round's messages."""

    def __init__(self, steps=0, tool="list_files"):
        self.steps, self.tool, self.main, self.seen = steps, tool, 0, []

    def __call__(self, request):
        self.main += 1
        self.seen.append(request.messages)
        if self.main > self.steps:
            return "Fertig."
        return ScriptedBackend.tool_call(self.tool, {"n": self.main}, text="Ich schaue nach.")


def _intent_block(messages):
    head = messages[0]["content"] if messages and messages[0].get("role") == "system" else ""
    m = re.search(r"<user_intent>\s*(.*?)\s*</user_intent>", head, re.S)
    return m.group(1) if m else None


def _turn(agent, text, model, **kw):
    agent.model = model
    agent.chat_step(user_input=text, stream_callback=lambda t: None, **kw)
    return model


# ── the <user_intent> block ──────────────────────────────────────────────────────────

def test_the_intent_block_names_the_message_being_answered(make_agent):
    agent = make_agent()
    _turn(agent, "Aufgabe A: zeig mir die Dateien", _Model())
    seen = _turn(agent, "Aufgabe B: etwas ganz anderes", _Model()).seen[0]
    assert _intent_block(seen) == "Aufgabe B: etwas ganz anderes"


def test_a_turn_nobody_typed_does_not_become_the_goal(make_agent):
    """A wake ("background command finished"), a timer, a drain turn: VAF wrote the text."""
    agent = make_agent()
    _turn(agent, "Aufgabe A: bau das Plugin", _Model())
    agent._turn_is_human = False
    seen = _turn(agent, "Background command finished: mvn package (exit 0)", _Model()).seen[0]
    assert _intent_block(seen) == "Aufgabe A: bau das Plugin"
    assert agent.main_persistence.get_user_intent() == "Aufgabe A: bau das Plugin"


class _StatusReply(_Model):
    """Answers with a status line and nothing about any task: the shape the final-answer check
    sends back when it names nothing of the goal."""

    def __call__(self, request):
        self.main += 1
        self.seen.append(request.messages)
        return "Task completed." if self.main == 1 else "Hier ist die Antwort."


def _in_a_run(call, kind="automation"):
    def _body():
        set_current_background_run(BackgroundRun(kind))
        return call()
    return contextvars.copy_context().run(_body)


@pytest.mark.parametrize("thinking", [False, True])
def test_a_runs_prompt_is_judged_by_itself_and_leaves_the_persons_goal(make_agent, thinking):
    """`vaf prompt` in a background run shares a store with the person's prompts. Its answer was
    held against the goal the person left there and sent back with it. MUTATIONS: never call
    `set_run_goal`; drop the `thinking_mode` clause at the final-answer check - red."""
    agent = make_agent()
    _turn(agent, "Deploy website", _Model())
    model = _StatusReply()
    _in_a_run(lambda: _turn(agent, "Confirm the backup task completed", model,
                            thinking_mode=thinking), "thinking" if thinking else "automation")
    assert model.main == 1, model.seen[-1][-1]
    assert _intent_block(model.seen[0]) == (
        "Deploy website" if thinking else "Confirm the backup task completed")
    # On disk nothing changed, and the next turn nobody typed keeps the chat's goal.
    assert MainPersistenceManager(session_id=SESSION).get_user_intent() == "Deploy website"
    agent._turn_is_human = False
    seen = _turn(agent, "Background command finished", _Model()).seen[0]
    assert _intent_block(seen) == "Deploy website"


def test_a_runs_goal_ends_with_the_run(make_agent):
    """A turn without an input (a drain) of the same agent: inside the run it goes on with the
    run's goal, after it the chat's goal is back, for the answer check too. MUTATION: change the
    goal only in a turn with an input - red."""
    agent = make_agent()
    _turn(agent, "Deploy website", _Model())

    def _the_run():
        _turn(agent, "Confirm the backup task completed", _Model())
        inside = _StatusReply()
        _turn(agent, None, inside)
        assert inside.main == 1 and agent.main_persistence.get_user_intent() \
            == "Confirm the backup task completed"

    _in_a_run(_the_run)
    after = _StatusReply()
    _turn(agent, None, after)
    assert agent.main_persistence.get_user_intent() == "Deploy website"
    assert after.main == 2 and "Deploy website" in str(after.seen[1][-2:])


def test_every_reader_of_the_goal_reads_the_store_the_run_set(make_agent, monkeypatch):
    """The prompt block reads `prompt_manager.mpm`, the answer check and the reminders read
    `main_persistence`: one object, for an agent with a chat and for one without. An automation
    started from a chat in its own process has two (its context names the chat, its agent is bound
    to none), and both are told. MUTATION: tell only `main_persistence` - red."""
    agent = make_agent()
    alone = make_agent()
    alone.current_session_id = None
    alone.main_persistence = MainPersistenceManager()
    alone.init_chat()
    _turn(agent, "Deploy website", _Model())
    started_from_the_chat = make_agent(run_kind="automation")
    started_from_the_chat.main_persistence = MainPersistenceManager()
    started_from_the_chat.prompt_manager.mpm = MainPersistenceManager(session_id=SESSION)
    for a in (agent, alone, started_from_the_chat):
        model = _StatusReply()
        _in_a_run(lambda: _turn(a, "Confirm the backup task completed", model))
        assert (a.prompt_manager.mpm is a.main_persistence) is (a is not started_from_the_chat)
        assert model.main == 1
        assert _intent_block(model.seen[0]) == "Confirm the backup task completed"
        assert a._resolve_user_intent() == "Confirm the backup task completed"


def test_an_agent_built_for_an_automation_is_judged_by_its_own_prompt(make_agent):
    """An application's own scheduler: `run_kind="automation"` and no run declared around it.
    MUTATION: drop `runs_in_background` from `_is_of_a_background_run` - red."""
    _turn(make_agent(), "Deploy website", _Model())
    model = _StatusReply()
    _turn(make_agent(run_kind="automation"), "Confirm the backup task completed", model)
    assert model.main == 1, model.seen[-1][-1]
    assert _intent_block(model.seen[0]) == "Confirm the backup task completed"
    assert MainPersistenceManager(session_id=SESSION).get_user_intent() == "Deploy website"


@pytest.mark.parametrize("goal_before", ["Deploy website", ""])
@pytest.mark.parametrize("thinking", [False, True])
def test_a_runs_prompt_stays_out_of_the_delegation_record(make_agent, monkeypatch, goal_before,
                                                          thinking):
    """The record is a file of the store the run shares with the person, and the workflow check
    of a later turn reads its request first. MUTATIONS in `execute_tool`: write the current goal;
    keep the fallback to the last user message - each red."""
    agent = make_agent()
    if goal_before:
        _turn(agent, goal_before, _Model())
    ran = []
    monkeypatch.setattr(agent.tools["research_agent"], "run", lambda **kw: ran.append(kw) or "found")

    class _Delegates(_Model):
        def __call__(self, request):
            self.main += 1
            return "Fertig." if self.main > 1 else ScriptedBackend.tool_call(
                "research_agent", {"topic": "find the log folder"}, text="Ich schaue nach.")

    _in_a_run(lambda: _turn(agent, "Rotate the logs", _Delegates(), thinking_mode=thinking),
              "thinking" if thinking else "automation")
    assert ran, "premise: the run delegated"
    note = MainPersistenceManager(session_id=SESSION).get_subagent_delegation_intent("research_agent")
    assert (note["intent"], note["goal"]) == ("", "find the log folder")
    _turn(agent, "Paint the fence", _Model())
    assert agent._resolve_user_intent() == "Paint the fence"


def test_a_persons_delegation_keeps_the_request(make_agent):
    """MUTATION: write no request for anybody - red."""
    agent = make_agent()
    _turn(agent, "Deploy website", _Model())
    agent.tools["research_agent"].run = lambda **kw: "found"
    agent.execute_tool("research_agent", {"topic": "find the config"})
    assert agent.main_persistence.get_subagent_delegation_intent("research_agent")["intent"] \
        == "Deploy website"


def test_a_persons_status_reply_is_still_sent_back(make_agent):
    """MUTATION: let the final-answer check pass everything - red."""
    model = _turn(make_agent(), "Deploy website", _StatusReply())
    assert model.main == 2 and "Deploy website" in str(model.seen[1][-2:])


def test_the_goal_is_the_persons_own_words(make_agent):
    agent = make_agent()
    enriched = "[SESSION WORKSPACE] All files for this chat are stored in: /tmp/x\n\nStarte den Server"
    seen = _turn(agent, enriched, _Model(), raw_user_input="Starte den Server").seen[0]
    assert _intent_block(seen) == "Starte den Server"


# ── the compression keeps the request ───────────────────────────────────────────────

def _long_turn(request="Starte den Client und mach einen Screenshot", rounds=30):
    history = [{"role": "system", "content": "SYSTEM"},
               {"role": "user", "content": "Vorige Aufgabe"},
               {"role": "assistant", "content": "Erledigt."},
               {"role": "user", "content": request}]
    for i in range(rounds):
        history.append({"role": "assistant", "content": "",
                        "tool_calls": [{"id": f"c{i}", "function": {"name": "host_bash", "arguments": "{}"}}]})
        history.append({"role": "tool", "name": "host_bash", "tool_call_id": f"c{i}", "content": f"output {i}"})
    return history


def test_the_compression_keeps_the_request_of_the_turn():
    cm = ContextManager(max_tokens=128000)
    cm.recent_memory_size = 12
    request = "Starte den Client und mach einen Screenshot"
    out = cm.compress(_long_turn(request))
    assert any(m.get("role") == "user" and m.get("content") == request for m in out)
    anchor = turn_anchor_index(out)
    assert out[anchor]["content"] == request
    assert out[anchor + 1:] == _long_turn(request)[-12:], "the request sits right before the kept steps"
    assert turn_context_messages_since_last_user(out, request), "the save finds the turn's steps"


def test_a_kept_result_of_this_turn_stays_after_its_request():
    """read_file results are kept across a compression. One from THIS turn sat before the request
    it answers, so the turn-end squash (it starts after the request) left it out of the turn's
    summary and the save did not find it. MUTATION: put the kept results before the request - red."""
    cm = ContextManager(max_tokens=128000)
    cm.recent_memory_size = 12
    request = "Lies die Konfiguration"
    history = [{"role": "system", "content": "SYSTEM"},
               {"role": "user", "content": "Vorige Aufgabe"},
               {"role": "assistant", "content": "",
                "tool_calls": [{"id": "p0", "function": {"name": "read_file", "arguments": "{}"}}]},
               {"role": "tool", "name": "read_file", "tool_call_id": "p0", "content": "alte Datei"},
               {"role": "assistant", "content": "Erledigt."},
               {"role": "user", "content": request}]
    for i in range(10):
        history.append({"role": "assistant", "content": "",
                        "tool_calls": [{"id": f"c{i}", "function": {"name": "read_file", "arguments": "{}"}}]})
        history.append({"role": "tool", "name": "read_file", "tool_call_id": f"c{i}", "content": f"output {i}"})
    out = cm.compress(history)
    at = {str(m.get("content")): i for i, m in enumerate(out)}
    anchor = turn_anchor_index(out)
    assert out[anchor]["content"] == request
    assert at["alte Datei"] < anchor, "a result of the previous turn stays before the request"
    assert all(at[f"output {i}"] > anchor for i in range(10)), "this turn's results follow the request"
    assert [f"output {i}" for i in range(10)] == [m["content"] for m in out if str(m["content"]).startswith("output")]
    steps = turn_context_messages_since_last_user(out, request)
    assert "output 0" in [m.get("content") for m in steps], "the save finds the kept result"


def test_a_checkpoints_restored_context_is_not_a_request():
    history = [{"role": "system", "content": "S"}, {"role": "user", "content": "Die Anfrage"},
               {"role": "user", "content": f"{CONTEXT_RESTORED_PREFIX}\nsummary"},
               {"role": "assistant", "content": "ok"}]
    assert turn_anchor_index(history) == 1
    assert turn_anchor_index([{"role": "system", "content": "S"}]) is None


class _BigOutput(BaseTool):
    name = "big_output"
    description = "Read a long log."
    parameters = {"type": "object", "properties": {"n": {"type": "integer"}}}

    def run(self, **kwargs):
        return f"log part {kwargs.get('n')}: " + "x" * 3000


def test_a_long_turn_keeps_its_request_to_the_end(make_agent):
    """The live incident, small: an 8000-token budget keeps 12 recent messages, so eight rounds
    of large results (sixteen messages) push the request out unless the compression pins it.
    Eight, not more: ten calls within five seconds trip the runaway brake and end the turn early."""
    agent = make_agent(context_compress_tokens=8000)
    agent.tools["big_output"] = _BigOutput()
    agent._active_tools = None
    request = "Lies das ganze Log und fasse es zusammen"
    model = _turn(agent, request, _Model(steps=8, tool="big_output"))
    last = model.seen[-1]
    assert not any("log part 1:" in str(m.get("content")) for m in last), \
        "the setup is real: the compression ran inside the turn and dropped the first result"
    assert any(m.get("role") == "user" and request in str(m.get("content")) for m in last), \
        "the model still sees the request at the end of the turn"
    assert agent.history[-1] == {"role": "assistant", "content": "Fertig."}, "the turn ran to its answer"
    anchor = turn_anchor_index(agent.history)
    assert anchor is not None and agent.history[anchor]["content"] == request
    assert turn_context_messages_since_last_user(agent.history, request), \
        "the saved chat gets the turn's steps (or their summary)"


def test_the_turn_end_squash_starts_after_the_request(make_agent, monkeypatch):
    """The squash took its start from an index noted before the turn's compressions rebuilt the
    list. With context pressure at the final answer it has to fold exactly the steps after the
    request. MUTATION: start at history_snapshot_len + 1 again - red."""
    agent = make_agent(context_compress_tokens=8000)
    agent.tools["big_output"] = _BigOutput()
    agent._active_tools = None
    request = "Lies das ganze Log und fasse es zusammen"
    model = _Model(steps=8, tool="big_output")
    monkeypatch.setattr(agent.context_manager, "should_compress",
                        lambda history: model.main > model.steps)   # pressure at the final answer only
    _turn(agent, request, model)
    anchor = turn_anchor_index(agent.history)
    assert agent.history[anchor]["content"] == request
    assert str(agent.history[anchor + 1]["content"]).startswith("[Context:")
    assert agent.history[anchor + 2]["role"] == "assistant" and agent.history[-1] is agent.history[anchor + 2]
