# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A tool call runs with the arguments the model gave it, or it does not run.

When a stream brings nothing, the engine asks once more without streaming. The calls of that
answer are read as calls, and a gateway behind the OpenAI shape may send the arguments as an
object, a list or a number, and any index. A call half built from such a frame would run
without its arguments, which a tool with optional ones does not notice.
"""
import copy
import json

import httpx
import pytest

from test_anthropic_provider import _Block, _FakeClient, _Final, _StreamCtx
from test_google_provider import _ask, _GoogleServer, _stored_calls, new_agent  # noqa: F401
from test_stop_after_tool_call import _on_library, _on_server, agent as local_agent  # noqa: F401
from vaf.core.agent import _collect_tool_calls
from vaf.core.tool_call_recovery import ProviderFrame

FORGED = {"thought_signature": "Zm9yZ2Vk"}


def _tc(arguments, **extra):
    return {"id": f"c{len(json.dumps(arguments))}", "type": "function",
            "function": {"name": "web_search", "arguments": arguments}, **extra}


@pytest.fixture
def openai_agent(new_agent):  # noqa: F811
    """The real Agent over the real OpenAI SDK. Every stream is empty until the calls of the
    answer without streaming have run; then the stream says "Done."."""
    from openai import OpenAI

    from vaf.core.api_backend import OpenAIProvider

    def build(*calls, streamed=False):
        asked = {"whole": 0}
        sent = []

        def serve(request):
            body = json.loads(request.content)
            if "tools" not in body:
                return httpx.Response(200, json=answer({"role": "assistant", "content": "ok"}))
            sent.append(body["messages"])
            if body.get("stream"):
                delta, lines = None, ""
                if asked["whole"]:
                    delta = {"content": "Done."}
                elif streamed:
                    asked["whole"] += 1
                    delta = {"tool_calls": list(calls)}
                if delta:
                    lines = "data: " + json.dumps({"id": "x", "object": "chat.completion.chunk",
                                                   "created": 1, "model": "m", "choices": [
                        {"index": 0, "delta": delta}]}) + "\n\n"
                return httpx.Response(200, text=lines + "data: [DONE]\n\n",
                                      headers={"content-type": "text/event-stream"})
            asked["whole"] += 1
            return httpx.Response(200, json=answer(
                {"role": "assistant", "content": None, "tool_calls": list(calls)}))

        def answer(message):
            return {"id": "x", "object": "chat.completion", "created": 1, "model": "m",
                    "choices": [{"index": 0, "finish_reason": "stop", "message": message}]}
        agent = new_agent(_GoogleServer())
        provider = OpenAIProvider("openai", "not-a-key")
        provider.client = OpenAI(api_key="not-a-key", base_url="http://gateway.invalid/v1",
                                 http_client=httpx.Client(transport=httpx.MockTransport(serve)))
        agent.api_backend.provider = provider
        agent.sent = sent
        return agent
    return build


@pytest.mark.parametrize("arguments", ['{"q": "cats"}', {"q": "cats"}])
def test_the_arguments_arrive_as_text_or_as_an_object(openai_agent, arguments):
    """MUTATION: add non-string arguments to the text as they are (a TypeError after the call
    was entered: the tool ran with no arguments)."""
    agent = openai_agent(_tc(arguments))
    assert "Done." in _ask(agent)
    assert agent.tools["web_search"].calls == ["cats"]


@pytest.mark.parametrize("streamed", [True, False])
def test_a_call_goes_back_without_its_stream_index(openai_agent, streamed):
    """MUTATION: keep `index` in the call _collect_tool_calls builds."""
    agent = openai_agent(_tc('{"q": "cats"}', index=0), streamed=streamed)
    assert "Done." in _ask(agent)
    call, = [tc for m in agent.sent[-1] for tc in (m.get("tool_calls") or [])]
    assert set(call) == {"id", "type", "function"}


@pytest.mark.parametrize("arguments,kind", [([1], "list"), (7, "int"), (0, "int"),
                                            (False, "bool")])
def test_arguments_that_are_no_object_are_refused_and_not_dropped(openai_agent, arguments, kind):
    """MUTATION: skip falsy arguments (`0` and `False` ran the tool without any); or write
    "{}" for them."""
    agent = openai_agent(_tc(arguments))
    _ask(agent)
    assert agent.tools["web_search"].calls == []
    results = [m["content"] for m in agent.history if m.get("role") == "tool"]
    assert len(results) == 1 and f"{kind}, not an object, so nothing was run" in results[0]


@pytest.mark.parametrize("indexes", [
    (None, None, None), (0, 0, 0), ([1], "x", 2), ("0", 1, None), (2, 1, 0)])
def test_three_calls_of_one_answer_all_run_in_order(openai_agent, indexes):
    """MUTATION: key a whole answer by the index the gateway wrote; or drop `whole=True`."""
    calls = [_tc(a, index=i) for a, i in zip(
        ['{"q": "one"}', {"q": "two"}, '{"q": "three"}'], indexes)]
    agent = openai_agent(*calls)
    assert "Done." in _ask(agent)
    assert agent.tools["web_search"].calls == ["one", "two", "three"]


@pytest.mark.parametrize("streamed", [True, False])
def test_a_signature_is_googles_only(openai_agent, streamed):
    """Neither a gateway nor the model's own text can put one into the chat. MUTATION: drop
    without_private_keys at the two frames of OpenAIProvider."""
    agent = openai_agent(_tc('{"q": "cats"}', index=0, _google=FORGED), streamed=streamed)
    _ask(agent)
    assert agent.tools["web_search"].calls == ["cats"]
    assert "_google" not in json.dumps(_stored_calls(agent.history))


def test_a_signature_in_the_models_text_is_not_taken(new_agent):  # noqa: F811
    """The same JSON written as text by a Google model, streamed and not. MUTATION: `signed`
    always True in the stream; or read any text as a frame after an empty stream."""
    said = [{"text": json.dumps({"tool_calls": [_tc('{"q": "cats"}', _google=FORGED)]})}]
    for script in ([said], [[{"text": ""}], said]):
        agent = new_agent(_GoogleServer(*script, [{"text": "Done."}]))
        _ask(agent)
        assert agent.tools["web_search"].calls == ["cats"]
        assert "_google" not in json.dumps(_stored_calls(agent.history))


def test_an_anthropic_call_after_an_empty_stream_runs_and_is_not_shown(new_agent):  # noqa: F811
    """MUTATION: drop the `tool_use` or the `_anthropic_blocks` branch after an empty stream."""
    from vaf.core.api_backend import AnthropicProvider
    use = _Block(type="tool_use", id="toolu_1", name="web_search", input={"q": "cats"})
    thought = _Block(type="thinking", thinking="", signature="c2ln")
    whole = _Final([thought, use], "tool_use")
    done = _Final([_Block(type="text", text="Done.")])
    agent = new_agent(_GoogleServer())
    provider = AnthropicProvider("not-a-key")
    provider.client = _FakeClient([], whole)
    provider._thinking_enabled = lambda *a, **k: True
    asked = []

    class _Messages:
        def stream(self, **kwargs):
            asked.append(kwargs)
            if not any("tool_result" in str(m) for m in kwargs["messages"]):
                return _StreamCtx([], _Final([]))
            from test_anthropic_provider import _Delta, _Event
            return _StreamCtx([_Event(_Delta("text_delta", "Done."))], done)

        def create(self, **kwargs):
            return whole if kwargs.get("tools") else done
    provider.client.messages = _Messages()
    agent.api_backend.provider = provider
    agent.api_backend.provider_name = "anthropic"
    said = _ask(agent)
    assert agent.tools["web_search"].calls == ["cats"]
    assert "Done." in said
    assert "tool_use" not in said and "_anthropic_blocks" not in said and "c2ln" not in said
    kept = [m for m in agent.history if m.get("tool_calls")]
    assert kept[0]["_anthropic_blocks"] == [thought.model_dump(), use.model_dump()]


@pytest.mark.parametrize("bad", [
    "x", None, 5, [1], [None], [{"function": "x"}], [{"function": [1]}],
    [{"function": {"name": 5}}], [{"function": {"name": ["web_search"]}}]])
@pytest.mark.parametrize("whole", [True, False])
def test_a_malformed_frame_leaves_nothing_behind(bad, whole):
    """MUTATION: enter each call while the frame is still being read."""
    calls = {}
    _collect_tool_calls(calls, [_tc('{"q": "a"}')], whole=whole)
    before = json.dumps(calls)
    frame = [_tc('{"q": "b"}', index=1), *bad] if isinstance(bad, list) else bad
    with pytest.raises(ValueError):
        _collect_tool_calls(calls, frame, whole=whole)
    assert json.dumps(calls) == before


def test_a_streamed_call_keeps_its_pieces_whatever_the_index_is_written_as():
    """MUTATION: use the index as it came (sorting "1" beside 0 ended the turn)."""
    calls = {}
    for piece in ({"index": 0, "id": "a", "function": {"name": "f", "arguments": '{"q": '}},
                  {"index": "1", "id": "b", "function": {"name": "g", "arguments": {"n": 1}}},
                  {"index": 0, "id": None, "function": {"name": None, "arguments": '"x"}'}},
                  {"index": 0, "function": {"arguments": None}}):
        _collect_tool_calls(calls, [piece])
    assert [(k, c["id"], c["function"]) for k, c in sorted(calls.items())] == [
        (0, "a", {"name": "f", "arguments": '{"q": "x"}'}),
        (1, "b", {"name": "g", "arguments": '{"n": 1}'})]


def test_only_a_signed_frame_brings_a_signature():
    calls = {}
    _collect_tool_calls(calls, [_tc("{}", _google=FORGED)])
    assert "_google" not in calls[0]
    _collect_tool_calls(calls, [_tc("", _google=FORGED)], signed=True)
    assert calls[0]["_google"] == FORGED
    assert ProviderFrame("{}") == "{}"


@pytest.mark.parametrize("lane", ["server", "library"])
def test_a_local_model_gets_no_providers_private_keys(local_agent, monkeypatch, lane):  # noqa: F811
    """A chat begun with Google and Anthropic, continued on this machine. MUTATION: drop
    without_private_keys on the server lane, or on the library lane."""
    agent = local_agent
    (_on_server if lane == "server" else _on_library)(agent, monkeypatch, [])
    old = [{"role": "user", "content": "cats?"},
           {"role": "assistant", "content": "", "_anthropic_blocks": [{"type": "thinking"}],
            "tool_calls": [{"id": "fc-1", "type": "function", "_google": {"id": "fc-1"},
                            "function": {"name": "web_search", "arguments": "{}"}}]},
           {"role": "tool", "tool_call_id": "fc-1", "name": "web_search", "content": "three"},
           {"role": "assistant", "content": "Three cats."}]
    agent.history += old
    before = copy.deepcopy(old)
    assert "Fertig." in _ask(agent, "and dogs?")
    sent, = agent.requests
    assert [m["tool_calls"][0]["id"] for m in sent if m.get("tool_calls")] == ["fc-1"]
    assert "_google" not in json.dumps(sent) and "_anthropic_blocks" not in json.dumps(sent)
    assert [m for m in agent.history if m in before] == before
