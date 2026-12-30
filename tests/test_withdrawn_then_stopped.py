# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A reply the agent took back, in a terminal chat whose turn is then stopped.

Two things end a round in `_process_agent_message`: the withdrawal empties what was kept of
it, and the stop puts its notice at the end. Together they must leave the kept text, the
notice once, and the same words in the stored message, in `message_complete` and in the
browser's last update.

MUTATIONS, each turns tests here red: run the turn without its listener; leave the notice
out; call `_publish_rest()` before the notice.
"""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import vaf
import vaf.core.agent as agent_mod
from test_tui_agent_bridge import quiet_run_module  # noqa: F401 - a fixture
from test_withdrawn_reply_copies import ANSWER, ECHO, REASONING, _Look, workdir  # noqa: F401
from vaf.core.subagent_ipc import session_context
from vaf.core.task_queue import TaskQueue
from vaf.markers import GENERATION_STOPPED

CHAT = "green123456"
LOOK = vaf.ScriptedBackend.tool_call(_Look.name, {}, text="I will look.")


@pytest.fixture
def stopped_turn(workdir, quiet_run_module, monkeypatch):  # noqa: F811
    """`turn(steps, stop_at)`: one turn of the real engine. `stop_at` gets the types of the
    events so far, the newest last, and answers True where the person presses stop."""
    import vaf.cli.cmd.run as run_mod
    from vaf.core import forget_secrets
    # The last three characters are always held back, so only `_publish_rest` shows them.
    monkeypatch.setattr(forget_secrets, "settled_length",
                        lambda text, sid, floor, agent=None: max(floor, len(text) - 3))

    def turn(steps, stop_at):
        agent = agent_mod.Agent(register_signals=False,
                                backend=vaf.ScriptedBackend(steps, aside="ok"))
        agent.tools[_Look.name] = _Look()
        agent.current_session_id = CHAT
        heard, printed, stored = [], [], []

        def listen(event):
            heard.append(event)
            if stop_at([e.type for e in heard]):
                TaskQueue().request_stop(CHAT)

        agent.add_event_listener(listen)
        tui = SimpleNamespace(
            console=SimpleNamespace(print=lambda *a, **k: printed.append(a[0] if a else "")),
            spinner=lambda *a, **k: nullcontext(), newline=lambda: None,
            error=lambda message: pytest.fail(message), primary="cyan")
        session = SimpleNamespace(id=CHAT, metadata={},
                                  add_message=lambda role, text, **k: stored.append(text))
        # A stop is armed only for a chat whose turn runs.
        with TaskQueue().turn_running(CHAT), session_context(CHAT):
            run_mod._process_agent_message(agent, "Tell me about the sea.", tui, session)

        [kept] = stored
        [complete] = [e.data["content"] for e in heard if e.type == "message_complete"]
        last = [e.data["content"] for e in heard if e.type == "agent_message_update"][-1]
        assert agent.last_turn.stopped
        assert complete == kept and last.strip() == kept.strip(), "the copies differ"
        assert REASONING.strip() not in kept, "the reply that was taken back is stored"
        assert kept.count(GENERATION_STOPPED) == 1 and kept.rstrip().endswith(GENERATION_STOPPED)
        assert "".join(printed).rstrip().endswith(GENERATION_STOPPED)
        assert agent._event_listeners == (listen,), "the turn left its listener on the agent"
        asked = len([r for r in agent.api_backend.requests if r.streamed])
        return kept, asked

    return turn


@pytest.mark.parametrize("steps, before", [([ECHO, ANSWER], ""),
                                           ([LOOK, ECHO, ANSWER], "I will look.\n\n")],
                         ids=["plain", "after-a-tool"])
def test_stopped_before_the_retry(stopped_turn, steps, before):
    kept, asked = stopped_turn(steps, lambda types: types[-1] == "clear_last_assistant")
    assert kept.strip() == (before + GENERATION_STOPPED).strip()
    assert asked == len(steps) - 1, "the stopped turn asked the model for the retry"


def test_stopped_as_the_retry_begins(stopped_turn):
    stopped_turn([ECHO, ANSWER],
                 lambda types: types[-1] == "round_start" and types.count("round_start") == 2)


def test_stopped_inside_the_retrys_text(stopped_turn):
    kept, _ = stopped_turn(
        [ECHO, "The sea is very wide and deep and it goes on for a very long while."],
        lambda types: types[-1] == "agent_message_update" and "clear_last_assistant" in types)
    assert kept.startswith("The")
