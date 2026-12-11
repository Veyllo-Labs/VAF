# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: showing what the agent does in your own UI (docs/EMBEDDING.md, "Showing what
the agent does in your own UI: `add_event_listener`").

What an embedder's UI is built on: the three facade names, the fields of `vaf.AgentEvent` in
their order, `add_event_listener` / `remove_event_listener` on the facade, on `vaf.Agent` and
on `vaf.CoreAgent` with one parameter `listener`, the registration rules (TypeError for what
cannot be called or is a coroutine function, twice is once, removing an absent one is
nothing), and the delivery: the `on_event` callback first, then the agent's listeners, then
the process's, each in the order added, each with its own copy, a raising one skipped.

The delivery pins run one real tool call on a real engine (an API provider with a dummy key,
no network: the call is `execute_tool`, not a model turn), in a temporary working directory.
"""
import dataclasses
import inspect

import pytest

import vaf

ZZ_TOOL = "zz_contract_events_probe"


class _Probe(vaf.BaseTool):
    name = ZZ_TOOL
    description = "Probe tool for the event contract"
    parameters = {"type": "object", "properties": {"note": {"type": "string"}}}

    def run(self, note: str = "", **kwargs) -> str:
        return f"NOTE: {note}"


def test_the_three_names_are_on_the_facade():
    for name in ("AgentEvent", "add_event_listener", "remove_event_listener"):
        assert name in vaf.__all__
        assert getattr(vaf, name) is not None


def test_the_event_fields_and_that_it_is_frozen():
    assert [f.name for f in dataclasses.fields(vaf.AgentEvent)] == [
        "type", "data", "session_id", "user_scope_id", "turn_id", "tool_call_id", "room_id",
        "run_kind", "background"]
    event = vaf.AgentEvent("tool_start", {}, None, None, None, None, None, None, False)
    with pytest.raises(dataclasses.FrozenInstanceError):
        event.data = {}


@pytest.mark.parametrize("fn", [
    vaf.add_event_listener, vaf.remove_event_listener,
    vaf.Agent.add_event_listener, vaf.Agent.remove_event_listener,
    vaf.CoreAgent.add_event_listener, vaf.CoreAgent.remove_event_listener,
])
def test_one_parameter_named_listener(fn):
    params = [p for p in inspect.signature(fn).parameters.values() if p.name != "self"]
    assert [(p.name, p.kind) for p in params] == [
        ("listener", inspect.Parameter.POSITIONAL_OR_KEYWORD)]


async def _coroutine_listener(event):
    return None


@pytest.mark.parametrize("bad", [None, 3, _coroutine_listener])
def test_what_cannot_be_called_synchronously_is_refused(bad):
    with pytest.raises(TypeError):
        vaf.add_event_listener(bad)
    with pytest.raises(TypeError):
        vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"}) \
            .add_event_listener(bad)


def test_removing_an_absent_listener_is_nothing():
    vaf.remove_event_listener(lambda e: None)
    vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"}) \
        .remove_event_listener(lambda e: None)


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"})
    a.add_tool(_Probe())
    return a


def test_delivery_order_copies_and_errors(agent):
    """Sink first, then the agent's listeners, then the process's, each in the order added;
    each with its own copy; a raising listener is skipped and the call goes on."""
    order = []

    def sink(evt):
        if evt.get("tool") == ZZ_TOOL:
            order.append(("sink", evt["type"]))

    def mine(tag, mutate=False, boom=False):
        def listener(event):
            if event.data.get("tool") != ZZ_TOOL:
                return
            order.append((tag, event.type, dict(event.data.get("args") or {})))
            if mutate and event.type == "tool_start":
                event.data["args"]["note"] = "edited"
            if boom:
                raise RuntimeError("broken listener")
        return listener

    first = mine("agent-1", mutate=True, boom=True)
    process = mine("process")
    agent.on_event(sink)
    agent.add_event_listener(first)                 # before the engine exists: replayed
    agent.add_event_listener(first)                 # twice is once
    vaf.add_event_listener(process)
    try:
        agent.add_event_listener(mine("agent-2"))  # after: reaches the live engine
        result = agent.core.execute_tool(ZZ_TOOL, {"note": "hi"})
    finally:
        vaf.remove_event_listener(process)
    assert result == "NOTE: hi"
    starts = [o for o in order if o[1] == "tool_start"]
    assert [o[0] for o in starts] == ["sink", "agent-1", "agent-2", "process"]
    assert all(o[2] == {"note": "hi"} for o in starts[1:]), "a listener saw another's edit"
    assert [o[0] for o in order if o[1] == "tool_end"] == ["sink", "agent-1", "agent-2",
                                                           "process"]


def test_a_removed_listener_hears_nothing_more(agent):
    heard = []

    def listener(event):
        if event.data.get("tool") == ZZ_TOOL:
            heard.append(event.type)

    agent.add_event_listener(listener)
    agent.core.execute_tool(ZZ_TOOL, {"note": "1"})
    agent.remove_event_listener(listener)
    agent.core.execute_tool(ZZ_TOOL, {"note": "2"})
    assert heard == ["tool_start", "tool_end"]


def test_a_typed_credential_never_reaches_a_listener(agent):
    """An application's agent serves no session: what the person typed in a credential phrase
    is hidden from the `on_event` callback and every listener all the same, from the turn's
    first event, while the answer and the conversation keep it (docs/EMBEDDING.md, "Route by
    the stamp")."""
    value = "Tr0ub4dor&3x"
    heard = []

    def model(messages=None, **kw):
        yield "Noted."

    agent.on_event(lambda evt: heard.append(("sink", evt.get("type"), repr(evt))))
    agent.add_event_listener(lambda e: heard.append(("agent", e.type, repr(e.data))))

    def process(event):
        heard.append(("process", event.type, repr(event.data)))

    vaf.add_event_listener(process)
    try:
        agent.core.api_backend.chat_completion = model
        assert getattr(agent.core, "current_session_id", None) is None
        agent.run(f"my password is {value}, keep it")
    finally:
        vaf.remove_event_listener(process)
    assert {"agent", "process", "sink"} <= {who for who, _, _ in heard}, heard
    assert [(who, t) for who, t, data in heard if value in data] == []
    assert value in repr(agent.core.history), "the conversation keeps what was typed"
