# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The librarian's model loop runs a tool call the way each provider sends it.

An OpenAI-shaped provider streams one call in pieces that share an index: the id and the name
first, then the arguments bit by bit. Google sends each call whole, Anthropic's SDK puts its
pieces together itself. The real provider classes and SDKs run here; only the bytes on the
wire are scripted, below httpx.
"""
import json
from unittest.mock import patch

import httpx
import pytest

from vaf.core.helper_answer import person_text
from vaf.core.tool_call_recovery import refuse_unstarted_calls
from vaf.tools.base import BaseTool
from vaf.tools.librarian import LibrarianTool

OPENAI_SHAPED = ("openai", "deepseek", "openrouter", "veyllo")
MODELS = {"openai": "gpt-4o-mini", "deepseek": "deepseek-v4-pro", "openrouter": "x/y",
          "veyllo": "veyllo-chat", "anthropic": "claude-haiku-4-5",
          "google": "gemini-2.5-flash-lite"}
READ = ("read_file", '{"path": "/notes/a.md", "first_page": 2}')
TREE = ("tree", '{"path": "/notes", "depth": 3}')


class _Tool(BaseTool):
    description = "probe"
    permission_level = "read"
    parameters = {"type": "object", "properties": {
        "path": {"type": "string"}, "first_page": {"type": "integer"},
        "depth": {"type": "integer"}}}

    def __init__(self, name, ran):
        super().__init__()
        self.name, self._ran = name, ran

    def run(self, **kwargs):
        self._ran.append((self.name, kwargs))
        return f"output of {self.name}"


# -- The wire ------------------------------------------------------------------------------

def _pieces(*calls, together=False):
    """The deltas of `calls`: name first, then the arguments in bits of seven characters.
    `together` takes turns between the calls instead of finishing one after the other."""
    lanes = []
    for i, (name, args) in enumerate(calls):
        lanes.append([{"index": i, "id": f"call_{i}", "type": "function",
                       "function": {"name": name, "arguments": ""}}]
                     + [{"index": i, "function": {"arguments": args[n:n + 7]}}
                        for n in range(0, len(args), 7)])
    if not together:
        return [[p] for lane in lanes for p in lane]
    longest = max(len(lane) for lane in lanes)
    return [[lane[n]] for n in range(longest) for lane in lanes if n < len(lane)]


def _whole(*calls):
    return [[{"index": i, "id": f"call_{i}", "type": "function",
              "function": {"name": name, "arguments": args}}
             for i, (name, args) in enumerate(calls)]]


def _openai(frames=(), text="", finish="tool_calls", error=False):
    def event(delta, finish=None):
        return "data: " + json.dumps({
            "id": "x", "object": "chat.completion.chunk", "created": 1, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"
    out = event({"role": "assistant", "content": text})
    out += "".join(event({"tool_calls": f}) for f in frames)
    if error:
        return out + 'data: {"error": {"message": "upstream went away"}}\n\n'
    return out + event({}, finish) + "data: [DONE]\n\n" if finish else out


def _anthropic(*calls, text="", stop="tool_use", thinking=False):
    def event(kind, **data):
        return f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n"
    out = event("message_start", message={
        "id": "m", "type": "message", "role": "assistant", "model": "c", "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1}})
    blocks = []
    if thinking:
        blocks.append(({"type": "thinking", "thinking": "", "signature": ""},
                       [{"type": "thinking_delta", "thinking": "hm"},
                        {"type": "signature_delta", "signature": "c2ln"}]))
    if text:
        blocks.append(({"type": "text", "text": ""}, [{"type": "text_delta", "text": text}]))
    for i, (name, args) in enumerate(calls):
        blocks.append(({"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": {}},
                       [{"type": "input_json_delta", "partial_json": args[n:n + 7]}
                        for n in range(0, len(args), 7)]))
    for i, (start, deltas) in enumerate(blocks):
        out += event("content_block_start", index=i, content_block=start)
        out += "".join(event("content_block_delta", index=i, delta=d) for d in deltas)
        out += event("content_block_stop", index=i)
    return (out + event("message_delta", delta={"stop_reason": stop, "stop_sequence": None},
                        usage={"output_tokens": 2}) + event("message_stop"))


def _google(*calls, text="", finish="STOP"):
    parts = [{"text": text}] if text else []
    parts += [{"functionCall": {"name": n, "args": json.loads(a)}} for n, a in calls]
    return "".join("data: " + json.dumps({"candidates": [
        {"content": {"role": "model", "parts": [p]},
         **({"finishReason": finish} if p is parts[-1] else {})}]}) + "\r\n\r\n" for p in parts)


def _done(provider, text="The notes say 42."):
    return {"anthropic": lambda: _anthropic(text=text, stop="end_turn"),
            "google": lambda: _google(text=text)}.get(
        provider, lambda: _openai(text=text, finish="stop"))()


class _Run:
    """One librarian run against scripted answers: the tools it ran, what it said, what it sent."""

    def __init__(self, provider, *answers, broken=False):
        self.ran, self.sent = [], []
        answers = list(answers)

        def serve(_transport, request):
            self.sent.append(json.loads(request.content))
            assert answers, "the librarian asked more often than scripted"
            return httpx.Response(200, text=answers.pop(0),
                                  headers={"content-type": "text/event-stream"}, request=request)

        def key(*_a, **_k):
            if broken:
                raise ValueError("no key")
            return "not-a-key"

        librarian = LibrarianTool()
        librarian.tools = {n: _Tool(n, self.ran) for n in ("read_file", "tree")}
        config = {"provider": provider, "model": MODELS[provider],
                  f"api_model_{provider}": MODELS[provider]}
        with patch("httpx.HTTPTransport.handle_request", serve), \
             patch("vaf.core.api_keys.resolve_api_key", key), \
             patch("vaf.core.config.Config.load", classmethod(lambda cls: dict(config))):
            self.said = librarian._execute_with_llm("what do the notes say?",
                                                    caller=librarian._make_caller())
        self.left = answers

    def results(self):
        """The tool results of the last OpenAI-shaped request, in order."""
        return [m["content"] for m in self.sent[-1]["messages"] if m["role"] == "tool"]


def _as_run(*calls):
    return [(name, json.loads(args)) for name, args in calls]


REPORT = "### Librarian Report\n\nThe notes say 42."


# -- Whole calls, in every provider's shape --------------------------------------------------

@pytest.mark.parametrize("provider", OPENAI_SHAPED)
@pytest.mark.parametrize("shape", ["pieces", "together", "whole"])
def test_an_openai_shaped_call_runs_once_with_its_arguments(provider, shape):
    """MUTATION: take every frame as calls of its own; or order the calls by their last piece."""
    frames = {"pieces": _pieces(READ, TREE), "together": _pieces(READ, TREE, together=True),
              "whole": _whole(READ, TREE)}[shape]
    run = _Run(provider, _openai(frames), _done(provider))
    assert run.ran == _as_run(READ, TREE)
    assert run.said == REPORT
    call_msg, = [m for m in run.sent[-1]["messages"] if m.get("tool_calls")]
    assert [(c["id"], c["function"]) for c in call_msg["tool_calls"]] == [
        (f"call_{i}", {"name": n, "arguments": a}) for i, (n, a) in enumerate((READ, TREE))]
    assert [m["tool_call_id"] for m in run.sent[-1]["messages"] if m["role"] == "tool"] == [
        "call_0", "call_1"]


@pytest.mark.parametrize("provider,wire", [("google", _google), ("anthropic", _anthropic)])
def test_a_call_of_the_native_providers_runs(provider, wire):
    """MUTATION: drop the `tool_use` branch of read_answer, or the index of Google's calls."""
    run = _Run(provider, wire(READ, TREE), _done(provider))
    assert run.ran == _as_run(READ, TREE)
    assert run.said == REPORT


def test_anthropics_thinking_goes_back_with_its_call():
    """The next request of a tool loop has to carry the thinking the call came with.
    MUTATION: do not keep `_anthropic_blocks` on the message."""
    with patch.dict(MODELS, anthropic="claude-sonnet-4-6"):
        run = _Run("anthropic", _anthropic(READ, thinking=True), _done("anthropic"))
    said, = [m for m in run.sent[-1]["messages"] if m["role"] == "assistant"]
    assert [b["type"] for b in said["content"]] == ["thinking", "tool_use"]
    assert said["content"][0]["signature"] == "c2ln"


@pytest.mark.parametrize("provider", MODELS)
def test_the_report_holds_the_models_text_only(provider):
    """MUTATION: send the finish reason as a plain chunk (it stood in the report as JSON)."""
    assert _Run(provider, _done(provider)).said == REPORT


# -- Answers that end early ------------------------------------------------------------------

@pytest.mark.parametrize("frames,ran", [
    (_pieces(READ)[:3], []),                                  # inside the arguments
    (_pieces(READ)[:1], []),                                  # before the first argument
    (_pieces(READ, TREE)[:-2], [READ]),                       # inside the second call
    (_pieces(READ, TREE)[:len(_pieces(READ)) + 1], [READ]),   # before its first argument
])
@pytest.mark.parametrize("ending", [
    {"finish": "length"}, {"finish": "content_filter"}, {"finish": "error"}, {"finish": None},
    {"error": True}], ids=["at the cap", "filter", "error word", "no end", "error"])
def test_a_call_that_did_not_arrive_whole_is_answered_and_not_run(frames, ran, ending):
    """MUTATION: drop refuse_unstarted_calls; or one of the signs of an early end;
    or leave the provider's error in the text."""
    run = _Run("openai", _openai(frames, **ending), _done("openai"))
    assert run.ran == _as_run(*ran)
    results = run.results()
    assert len(results) == len(ran) + 1
    assert results[-1].startswith("Tool Error:") and "nothing was run" in results[-1]
    assert "upstream went away" not in json.dumps(run.sent[-1])     # not the model's words
    assert run.said == REPORT


@pytest.mark.parametrize("stop", ["max_tokens", "model_context_window_exceeded"])
@pytest.mark.parametrize("args", ["", '{"path": "/no', '{"path": "/notes/a.md", "fir'])
def test_anthropics_completed_arguments_are_not_taken_for_whole(args, stop):
    """Its SDK closes cut arguments to an object. MUTATION: hand over the input of a cut call;
    or send the text that stands for it back as the input."""
    run = _Run("anthropic", _anthropic(READ, ("tree", args), stop=stop),
               _done("anthropic"))
    assert run.ran == _as_run(READ)
    said, = [m for m in run.sent[-1]["messages"] if m["role"] == "assistant"]
    assert [b["input"] for b in said["content"]] == [json.loads(READ[1]), {}]
    result = run.sent[-1]["messages"][-1]["content"][-1]
    assert result["tool_use_id"] == "toolu_1" and "nothing was run" in result["content"]


def test_googles_cut_call_shows_no_arguments():
    """MUTATION: let the last call of a cut answer run with `{}`."""
    run = _Run("google", _google(READ, ("tree", "{}"), finish="MAX_TOKENS"), _done("google"))
    assert run.ran == _as_run(READ)


def test_a_call_without_parameters_runs_in_an_answer_that_ended():
    """MUTATION: refuse empty arguments whatever the end was."""
    for args in ("", "{}"):
        run = _Run("openai", _openai(_pieces(("tree", args))), _done("openai"))
        assert run.ran == [("tree", {})]


def test_an_answer_that_failed_without_a_call_is_no_report():
    """MUTATION: report the text of a failed answer."""
    run = _Run("openai", _openai(text="The notes", error=True))
    assert run.ran == [] and "Librarian Report" not in run.said
    assert run.said.startswith("[ERROR]") and "upstream went away" in run.said
    # The provider failed, not the server on this machine.
    assert "OpenAI" in run.said and "127.0.0.1" not in run.said
    assert "connect" not in run.said.lower() and "Main Agent" not in person_text(run.said)


def test_a_request_that_could_not_be_made_names_the_provider():
    """MUTATION: use the local server's wording for an exception on the API lane."""
    run = _Run("openai", broken=True)
    assert "OpenAI" in run.said and "no key" in run.said and "127.0.0.1" not in run.said


def test_a_run_whose_every_call_was_cut_is_no_report():
    """MUTATION: report the last tool message whatever it says."""
    cut = _openai(_pieces(READ)[:3], finish="length")
    run = _Run("openai", *[cut] * 5)
    assert run.ran == [] and run.left == []
    assert run.said.startswith("Error:") and "nothing was run" in run.said
    assert "'read_file' call are not valid JSON" in run.said    # the model reads why
    assert "JSON" not in person_text(run.said)


def test_what_a_whole_call_found_is_still_reported_after_cut_ones():
    """MUTATION: forget the result of the call that ran."""
    run = _Run("openai", _openai(_pieces(READ)), *[_openai(_pieces(TREE)[:3], finish="length")] * 4)
    assert run.said == "### Librarian Report\n\noutput of read_file"


def test_a_call_without_a_name_is_left_out():
    """MUTATION: keep it (the run ended with a KeyError or an unknown tool)."""
    frames = [[{"index": 0, "id": "call_0", "type": "function",
                "function": {"arguments": "{}"}}]] + [
        [{**p[0], "index": 1}] for p in _pieces(READ)]
    run = _Run("openai", _openai(frames), _done("openai"))
    assert run.ran == _as_run(READ) and run.said == REPORT
    call_msg, = [m for m in run.sent[-1]["messages"] if m.get("tool_calls")]
    assert [c["function"]["name"] for c in call_msg["tool_calls"]] == ["read_file"]


def test_a_call_without_an_id_gets_one_and_its_result_carries_it():
    """MUTATION: leave the id empty."""
    frames = [[{k: v for k, v in p[0].items() if k != "id"}] for p in _pieces(READ, TREE)]
    run = _Run("openai", _openai(frames), _done("openai"))
    call_msg, = [m for m in run.sent[-1]["messages"] if m.get("tool_calls")]
    ids = [c["id"] for c in call_msg["tool_calls"]]
    assert len(set(ids)) == 2 and all(i.startswith("call_synth_") for i in ids)
    assert ids == [m["tool_call_id"] for m in run.sent[-1]["messages"] if m["role"] == "tool"]


# -- What the model wrote as text, and the local server ----------------------------------------

def test_a_call_written_as_text_is_recovered_by_name_only():
    """MUTATION: read the model's own text as a frame of the provider."""
    leak = json.dumps({"tool_calls": [{"id": "l1", "function": {
        "name": READ[0], "arguments": READ[1]}}]})
    assert _Run("openai", _openai(text=leak), _done("openai")).ran == _as_run(READ)
    foreign = leak.replace("read_file", "delete_all")
    run = _Run("openai", _openai(text=foreign))
    assert run.ran == [] and "delete_all" in run.said


def test_the_local_servers_cut_call_is_not_run():
    """MUTATION: drop the check on the local lane."""
    answers = [
        {"finish_reason": "length", "message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c0", "type": "function", "function": {"name": n, "arguments": a}}
            for n, a in (READ, ("tree", "{}"))]}},
        {"finish_reason": "stop", "message": {"role": "assistant", "content": "The notes say 42."}}]
    ran = []
    librarian = LibrarianTool()
    librarian.tools = {n: _Tool(n, ran) for n in ("read_file", "tree")}

    class _Answer:
        status_code = 200

        def json(self):
            return {"choices": [answers.pop(0)]}

    with patch("vaf.tools.librarian.requests.post", lambda *a, **k: _Answer()), \
         patch("vaf.core.config.Config.load",
               classmethod(lambda cls: {"provider": "local", "model": "m"})):
        said = librarian._execute_with_llm("read", caller=librarian._make_caller())
    assert ran == _as_run(READ) and said == REPORT


def test_refusing_leaves_a_whole_call_alone():
    """MUTATION: refuse every `{}`, not only the last one."""
    calls = [{"function": {"name": "a", "arguments": a}} for a in ("{}", "", '{"x": 1}', " {} ")]
    refuse_unstarted_calls(calls)
    assert [c["function"]["arguments"] for c in calls] == ["{}", "{", '{"x": 1}', "{"]
