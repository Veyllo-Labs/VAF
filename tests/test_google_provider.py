# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""GoogleProvider compatibility tests (native google-genai SDK).

Pins the migration off the deprecated google-generativeai package: the OpenAI<->Gemini
tool roundtrip (tool_calls -> function_call parts, role:"tool" -> function_response),
system-message consolidation, thinking gating, tool_config mapping, streaming with
thought parts, and usage accounting. Builds REAL google.genai types but fakes the client
(no network, no API key).
"""
import base64
import copy
import json
import random
import sys

import httpx
import pytest

from vaf.core import api_backend
from vaf.core import subagent_ipc as ipc
from vaf.core.api_backend import GoogleProvider
from google.genai import types


# ── Fake genai client (captures model/contents/config; returns canned parts) ───

class _FC:
    def __init__(self, name, args, id=None):
        self.name = name
        self.args = args
        self.id = id


class _Part:
    def __init__(self, text=None, function_call=None, thought=False):
        self.text = text
        self.function_call = function_call
        self.thought = thought


class _Usage:
    prompt_token_count = 5
    candidates_token_count = 7
    thoughts_token_count = 3


class _Resp:
    def __init__(self, parts):
        cand = type("C", (), {"content": type("Ct", (), {"parts": parts})()})()
        self.candidates = [cand]
        self.usage_metadata = _Usage()


class _Models:
    def __init__(self, parts):
        self._parts = parts
        self.kwargs = None

    def generate_content(self, **kw):
        self.kwargs = kw
        return _Resp(self._parts)

    def generate_content_stream(self, **kw):
        self.kwargs = kw
        return iter([_Resp(self._parts)])


class _Client:
    def __init__(self, parts):
        self.models = _Models(parts)


@pytest.fixture
def cfg(monkeypatch):
    state = {}
    monkeypatch.setattr(api_backend.Config, "get",
                        staticmethod(lambda k, d=None: state.get(k, d)))
    return state


def _provider(parts=None):
    p = GoogleProvider("dummy-key")
    p.client = _Client(parts if parts is not None else [_Part(text="ok")])
    return p


def _drive(p, messages, model, stream=True, tools=None, tool_choice=None, temperature=0.7):
    out = list(p.chat_completion(messages, temperature, 2048, stream, model, tools, tool_choice))
    return out, p.client.models.kwargs


# ── Thinking-model detection ──────────────────────────────────────────────────

def test_supports_thinking_matrix():
    assert GoogleProvider._supports_thinking("gemini-2.5-flash-lite")
    assert GoogleProvider._supports_thinking("gemini-3.5-flash")
    assert not GoogleProvider._supports_thinking("gemini-2.0-flash")
    assert not GoogleProvider._supports_thinking("gemini-1.5-pro")


# ── Tool roundtrip in _build_contents (pure, real types) ──────────────────────

def test_build_contents_tool_roundtrip():
    import base64
    p = _provider()
    msgs = [
        {"role": "user", "content": "search cats"},
        {"role": "assistant", "content": "ok", "tool_calls": [
            {"id": "c1", "function": {"name": "web_search", "arguments": '{"q": "cats"}'}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "name": "web_search", "content": "3 hits"},
    ]
    contents = p._build_contents(msgs, types, base64)

    assert contents[0].role == "user"
    # assistant turn -> model role, function_call part
    assert contents[1].role == "model"
    fc_parts = [pt for pt in contents[1].parts if pt.function_call]
    assert fc_parts and fc_parts[0].function_call.name == "web_search"
    assert dict(fc_parts[0].function_call.args) == {"q": "cats"}
    # tool result -> user role, function_response part
    assert contents[2].role == "user"
    fr = contents[2].parts[0].function_response
    assert fr.name == "web_search"
    assert fr.response == {"result": "3 hits"}


def test_build_contents_skips_empty_assistant():
    import base64
    p = _provider()
    contents = p._build_contents(
        [{"role": "user", "content": "hi"}, {"role": "assistant", "content": ""}],
        types, base64,
    )
    assert all(c.role != "model" for c in contents)


def test_build_contents_image_part():
    import base64
    p = _provider()
    data_uri = "data:image/png;base64," + base64.b64encode(b"hello").decode()
    contents = p._build_contents(
        [{"role": "user", "content": [
            {"type": "text", "text": "what is this"},
            {"type": "image_url", "image_url": {"url": data_uri}},
        ]}],
        types, base64,
    )
    parts = contents[0].parts
    assert any(getattr(pt, "inline_data", None) for pt in parts)


# ── System consolidation ──────────────────────────────────────────────────────

def test_system_consolidation(cfg):
    p = _provider()
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "system", "content": "NUDGE"},   # mid-run -> user turn
        {"role": "user", "content": "again"},
    ]
    _, kw = _drive(p, messages, "gemini-2.5-flash-lite")
    assert kw["config"].system_instruction == "SYS"
    # mid-run nudge survives as a user content
    texts = [pt.text for c in kw["contents"] if c.role == "user" for pt in c.parts if pt.text]
    assert "NUDGE" in texts


# ── Thinking gating ───────────────────────────────────────────────────────────

def test_thinking_config_for_supported_model(cfg):
    p = _provider()
    _, kw = _drive(p, [{"role": "user", "content": "hi"}], "gemini-2.5-flash-lite")
    tc = kw["config"].thinking_config
    assert tc is not None and tc.include_thoughts is True


def test_thinking_absent_for_unsupported_model(cfg):
    p = _provider()
    _, kw = _drive(p, [{"role": "user", "content": "hi"}], "gemini-2.0-flash")
    assert kw["config"].thinking_config is None


def test_thinking_disabled_by_config(cfg):
    cfg["google_thinking"] = False
    p = _provider()
    _, kw = _drive(p, [{"role": "user", "content": "hi"}], "gemini-2.5-flash-lite")
    assert kw["config"].thinking_config is None


# ── tool_config mapping ───────────────────────────────────────────────────────

def test_tool_choice_required_maps_to_any(cfg):
    p = _provider()
    tools = [{"type": "function", "function": {"name": "t", "parameters": {"type": "object"}}}]
    _, kw = _drive(p, [{"role": "user", "content": "hi"}], "gemini-2.5-flash-lite",
                   tools=tools, tool_choice="required")
    fcc = kw["config"].tool_config.function_calling_config
    assert str(fcc.mode).endswith("ANY")


def test_tool_choice_auto_omits_tool_config(cfg):
    p = _provider()
    tools = [{"type": "function", "function": {"name": "t", "parameters": {"type": "object"}}}]
    _, kw = _drive(p, [{"role": "user", "content": "hi"}], "gemini-2.5-flash-lite",
                   tools=tools, tool_choice="auto")
    assert kw["config"].tool_config is None
    assert kw["config"].tools  # tools still declared


# ── Streaming: thought parts wrapped, function calls emitted, usage recorded ───

def test_streaming_thought_and_tool_and_usage(cfg):
    parts = [
        _Part(text="thinking hard", thought=True),
        _Part(function_call=_FC("web_search", {"q": "x"}, id="fc1")),
        _Part(text="final answer"),
    ]
    p = _provider(parts)
    out, _ = _drive(p, [{"role": "user", "content": "hi"}], "gemini-2.5-flash-lite")
    blob = "".join(out)
    assert "<think>thinking hard</think>" in blob
    assert "final answer" in blob
    payloads = [json.loads(o) for o in out if o.startswith("{")]
    tool = [d for d in payloads if "tool_calls" in d]
    assert tool and tool[0]["tool_calls"][0]["function"]["name"] == "web_search"
    # usage: output = candidates(7) + thoughts(3)
    # Asserted per key rather than against a whole-dict literal: the per-call
    # usage record carries the prompt-cache counts too, and a literal would have
    # to be widened again by whoever adds the next field, which is how the
    # brittleness got here in the first place.
    assert p.last_request_usage["input_tokens"] == 5
    assert p.last_request_usage["output_tokens"] == 10


# ── Tool turns against a server that applies Google's rules ───────────────────
# From Gemini 3 on Google validates the current turn: a function call has to come back with
# the thought signature it arrived with, and all results of one answer together after it.
# The server below is a transport under the real SDK: it answers from a script, remembers
# which signature it gave to which call, and refuses what Google refuses, in its words.

import vaf  # noqa: E402
from vaf.core.platform import Platform  # noqa: E402
from vaf.core.tool_call_recovery import without_private_keys  # noqa: E402

GEMINI = "gemini-3.8-flash"
OLD_GEMINI = "gemini-2.5-flash-lite"
STAND_IN = "skip_thought_signature_validator"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


class _GoogleServer:
    def __init__(self, *answers):
        self.answers = list(answers)      # each a list of parts, one part per streamed chunk
        self.issued = {}                  # signature -> the functionCall it was sent with
        self.requests = []

    def refusal(self, contents):
        prev = None
        for c in contents:
            calls = [p for p in c["parts"] if "functionCall" in p]
            results = [p["functionResponse"] for p in c["parts"] if "functionResponse" in p]
            if calls and "thoughtSignature" not in calls[0]:
                return ("Function call is missing a thought_signature in functionCall parts. "
                        "This is required for tools to work correctly")
            for p in calls:
                sig = p.get("thoughtSignature")
                if sig in (None, STAND_IN):
                    continue
                if self.issued.get(sig) != p["functionCall"]:
                    return "Thought signature is not valid"
            if prev and [r.get("id") for r in results] != [p["functionCall"].get("id")
                                                           for p in prev]:
                return ("Please ensure that the number of function response parts is equal to "
                        "the number of function call parts of the function call turn.")
            if results and not prev:
                return "function response turn comes immediately after a function call turn"
            prev = calls
        return "" if not prev else "a function call without its response"

    @staticmethod
    def _answer(parts):
        return {"candidates": [{"content": {"role": "model", "parts": parts}}],
                "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 7}}

    def __call__(self, request):
        body = json.loads(request.content)
        if "tools" not in body and body["generationConfig"]["maxOutputTokens"] <= 64:
            # A side question of the engine (a yes or no), not a round of the turn.
            return httpx.Response(200, json=self._answer([{"text": "ok"}]))
        self.requests.append(body)
        said = self.refusal(body["contents"])
        if said:
            return httpx.Response(400, json={"error": {
                "code": 400, "message": said, "status": "INVALID_ARGUMENT"}})
        parts = self.answers.pop(0)
        for p in parts:
            if "thoughtSignature" in p:
                self.issued[p["thoughtSignature"]] = copy.deepcopy(p["functionCall"])
        if "streamGenerateContent" not in str(request.url):
            return httpx.Response(200, json=self._answer(parts))
        lines = "".join("data: " + json.dumps(self._answer([p])) + "\r\n\r\n" for p in parts)
        return httpx.Response(200, text=lines, headers={"content-type": "text/event-stream"})


def _client(server):
    from google import genai
    return genai.Client(api_key="not-a-key", http_options=types.HttpOptions(
        httpx_client=httpx.Client(transport=httpx.MockTransport(server))))


def _call(name, args, signature=None, id=None):
    call = {"name": name, "args": args}
    if id:
        call["id"] = id
    part = {"functionCall": call}
    if signature:
        part["thoughtSignature"] = _b64url(signature)
    return part


# Bytes whose base64 differs between the standard and the URL-safe alphabet, and not a
# multiple of three long: a signature decoded or re-encoded the wrong way does not survive.
SIG_A = bytes([251, 255, 254, 0]) * 40
SIG_B = b"\xff\xfesecond answer" * 9


class _Look(vaf.BaseTool):
    __module__ = "vaf.tools.web_search"
    name = "web_search"
    description = "Search."
    permission_level = "read"
    side_effect_class = "none"
    parameters = {"type": "object", "properties": {"q": {"type": "string"}}}

    def __init__(self):
        self.calls = []

    def run(self, **kwargs):
        self.calls.append(kwargs.get("q"))
        return f"three hits for {kwargs.get('q')}"


@pytest.fixture
def new_agent(monkeypatch, tmp_path):
    """The real Agent over the real manager, provider and SDK; only the wire is ours."""
    import vaf.core.session as session_module
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_module, "_manager", None)
    for var in ("VAF_IN_SUBAGENT_TERMINAL", "VAF_THINKING_MODE", "VAF_IN_AUTOMATION"):
        monkeypatch.delenv(var, raising=False)
    from vaf.core.agent import Agent

    def build(server, model=GEMINI):
        a = Agent(register_signals=False, run_kind="chat", config_overrides={
            "provider": "google", "api_key_google": "not-a-key", "api_model_google": model,
            "inference_profile": "api"})
        a.api_backend.provider.client = _client(server)
        monkeypatch.setattr(a, "_try_workflow", lambda *x, **k: None)
        monkeypatch.setattr(a, "_route_tools", lambda text: ["web_search"])
        monkeypatch.setattr(a, "analyze_intent", lambda *x, **k: 0.7)
        monkeypatch.setattr(a, "_detect_ungrounded_result_claim", lambda text, res: (False, None))
        a.tools["web_search"] = _Look()
        return a
    # Loading a stored chat declares its session for this whole thread, the next test included.
    chat = ipc._session_ctx.set(ipc._session_ctx.get())
    yield build
    ipc._session_ctx.reset(chat)


def _ask(agent, text="look up cats and dogs"):
    said = []
    agent.chat_step(user_input=text, raw_user_input=text, stream_callback=said.append)
    return "".join(said)


TWO_CALLS = [_call("web_search", {"q": "cats"}, SIG_A, id="fc-1"),
             _call("web_search", {"q": "dogs"}, id="fc-2")]


def _wire_calls(body):
    return [p for c in body["contents"] for p in c["parts"] if "functionCall" in p]


def _stored_calls(history):
    return [tc for m in history for tc in (m.get("tool_calls") or [])]


def test_two_calls_of_one_answer_stay_two(new_agent):
    """MUTATION: a constant `index` 0 in _tool_call_payload (the arguments of both land in one
    call and nothing runs)."""
    # Without ids, as the Gemini API sends them: VAF makes them up, one per call.
    server = _GoogleServer([_call("web_search", {"q": "cats"}, SIG_A),
                            _call("web_search", {"q": "dogs"})], [{"text": "Both found."}])
    agent = new_agent(server)
    assert "Both found." in _ask(agent)
    assert agent.tools["web_search"].calls == ["cats", "dogs"]
    calls = _stored_calls(agent.history)
    assert [json.loads(c["function"]["arguments"]) for c in calls] == [{"q": "cats"}, {"q": "dogs"}]
    ids = [c["id"] for c in calls]
    assert len(set(ids)) == 2 and all(i.startswith("call_synth_") for i in ids)
    assert "id" not in _wire_calls(server.requests[-1])[0]["functionCall"], "an id Google never sent"


def test_two_calls_with_one_google_id_stay_two(new_agent):
    """MUTATION: drop the `taken` check in _tool_call_payload."""
    twins = [_call("web_search", {"q": "cats"}, SIG_A, id="fc-1"),
             _call("web_search", {"q": "dogs"}, id="fc-1")]
    server = _GoogleServer(twins, [{"text": "Both found."}])
    agent = new_agent(server)
    assert "Both found." in _ask(agent)
    assert agent.tools["web_search"].calls == ["cats", "dogs"]
    ids = [c["id"] for c in _stored_calls(agent.history)]
    assert ids[0] == "fc-1" and ids[1].startswith("call_synth_")
    # Each result answers its own call, and Google gets its ids back as it sent them.
    assert [m["tool_call_id"] for m in agent.history if m.get("role") == "tool"] == ids
    call, result = server.requests[-1]["contents"][-3:-1]
    assert [p for p in call["parts"] if "functionCall" in p] == twins
    assert [(p["functionResponse"]["id"], w in str(p)) for p, w in zip(
        result["parts"], ("cats", "dogs"))] == [("fc-1", True)] * 2


def test_the_signature_goes_back_on_its_own_call(new_agent):
    """MUTATIONS: drop `_google` in _collect_tool_calls; copy it to the second call; one
    content per tool result; drop the id of the function response - each red (a 400)."""
    server = _GoogleServer(TWO_CALLS, [{"text": "Both found."}])
    agent = new_agent(server)
    said = _ask(agent)
    assert "Both found." in said
    assert len(server.requests) == 2
    # The engine's own turn block follows them as the last content.
    call, result = server.requests[-1]["contents"][-3:-1]
    assert [p for p in call["parts"] if "functionCall" in p] == TWO_CALLS
    assert [p["functionResponse"]["id"] for p in result["parts"]] == ["fc-1", "fc-2"]
    assert "cats" in str(result["parts"][0]) and "dogs" in str(result["parts"][1])
    # Kept beside the call, and shown to nobody.
    first, second = _stored_calls(agent.history)
    assert first["_google"] == {"id": "fc-1",
                                "thought_signature": base64.b64encode(SIG_A).decode()}
    assert second["_google"] == {"id": "fc-2"}
    assert base64.b64encode(SIG_A).decode()[:40] not in said


def _store(agent, session_id):
    """The chat as the lanes write it, saved."""
    from vaf.core.session import Session, SessionManager
    session = Session(id=session_id, name="Cats")
    for m in agent.history[1:]:
        session.add_message(m["role"], m.get("content") or "", tool_calls=m.get("tool_calls"),
                            tool_call_id=m.get("tool_call_id"), name=m.get("name"))
    SessionManager().save(session, sync_state=False)
    return session


def test_the_signature_survives_the_stored_chat(new_agent):
    """The next question comes after a restart. MUTATION: drop `_google` in
    _collect_tool_calls, or strip private keys in Session.get_history."""
    agent = new_agent(_GoogleServer(TWO_CALLS, [{"text": "Both found."}]))
    _ask(agent)
    # What the terminal app replays is the same.
    assert _stored_calls(_store(agent, "green123456").get_history()) == _stored_calls(agent.history)

    server = _GoogleServer([{"text": "Cats are first."}])
    later = new_agent(server)
    server.issued = {_b64url(SIG_A): TWO_CALLS[0]["functionCall"]}
    later.load_session_context("green123456")
    assert "Cats are first." in _ask(later, "which one came first?")
    assert _wire_calls(server.requests[-1]) == TWO_CALLS


def test_the_signature_is_in_no_export_and_no_handoff(new_agent):
    """MUTATION: drop without_private_keys in SessionManager.export, in _export_markdown or in
    the bundle's _sanitize_history."""
    from vaf.core.handoff_bundle import _sanitize_history
    from vaf.core.session import SessionManager
    agent = new_agent(_GoogleServer(TWO_CALLS, [{"text": "Both found."}]))
    _ask(agent)
    session = _store(agent, "green123456")
    out = [SessionManager().export(session, "json"), SessionManager().export(session, "markdown"),
           json.dumps(_sanitize_history(agent.history))]
    for text in out:
        assert "cats" in text
        assert "_google" not in text and "thought_signature" not in text
    assert _stored_calls([m.to_dict() for m in session.messages])[0]["_google"]


def test_a_compressed_chat_keeps_the_signatures_of_what_it_keeps(new_agent, monkeypatch):
    """MUTATION: drop `_google` in _collect_tool_calls."""
    from vaf.core.context import ContextManager
    server = _GoogleServer(TWO_CALLS, [{"text": "Both found."}], [{"text": "Dogs."}])
    agent = new_agent(server)
    _ask(agent)
    # An old part to compress away, in front of the turn above.
    old = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"earlier {i} " + "x" * 400}
           for i in range(60)]
    manager = ContextManager(8192)
    monkeypatch.setattr(manager, "_archive_history", lambda h: None)
    before = agent.history
    agent.history = manager.compress([before[0], *old, *before[1:]])
    assert len(agent.history) < len(before) + len(old)
    assert _stored_calls(agent.history) == _stored_calls(before)
    assert "Dogs." in _ask(agent, "and the other one?")
    assert _wire_calls(server.requests[-1])[-2:] == TWO_CALLS


def test_after_a_provider_switch_each_side_gets_only_its_own(new_agent):
    """Google -> OpenAI -> Google. MUTATION: drop without_private_keys in OpenAIProvider, or
    the stand-in in _build_contents."""
    from vaf.core.api_backend import OpenAIProvider
    server = _GoogleServer(TWO_CALLS, [{"text": "Both found."}], [{"text": "Birds too."}])
    agent = new_agent(server)
    _ask(agent)

    sent = {}
    openai = OpenAIProvider("openai", "not-a-key")
    openai.client = type("C", (), {"chat": type("H", (), {"completions": type("P", (), {
        "create": staticmethod(lambda **kw: sent.update(kw) or iter([]))})()})()})()
    before = copy.deepcopy(agent.history)
    list(openai.chat_completion(agent.history, 0.7, 100, True, "gpt-5.6-terra", None))
    assert "_google" not in json.dumps(sent["messages"])
    assert _b64url(SIG_A)[:40] not in json.dumps(sent["messages"])
    assert agent.history == before

    agent.history += [
        {"role": "user", "content": "birds?"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_other", "type": "function",
             "function": {"name": "web_search", "arguments": '{"q": "birds"}'}}]},
        {"role": "tool", "tool_call_id": "call_other", "name": "web_search", "content": "two"},
        {"role": "assistant", "content": "Two birds."}]
    assert "Birds too." in _ask(agent, "sum up")
    *own, foreign = _wire_calls(server.requests[-1])
    assert own == TWO_CALLS
    assert foreign["thoughtSignature"] == STAND_IN
    assert "id" not in foreign["functionCall"]


OLD_CHAT = [
    {"role": "user", "content": "cats and dogs"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "a", "function": {"name": "web_search", "arguments": '{"q": "cats"}'}},
        {"id": "b", "function": {"name": "read_file", "arguments": '{"path": "x"}'}}]},
    # Results that finished out of order, one without its name.
    {"role": "tool", "tool_call_id": "b", "content": "second"},
    {"role": "tool", "tool_call_id": "a", "name": "web_search", "content": "first"},
    {"role": "user", "content": "go on"}]


@pytest.mark.parametrize("model", [GEMINI, "gemini-3.5-flash-lite", "gemini-4-carbon",
                                   "gemini-helium", "models/gemini-3.8-flash",
                                   # Switched off: Google answers with a Gemini 3 model.
                                   "gemini-2.5-flash", "models/gemini-2.5-pro"])
def test_a_call_without_a_signature_goes_out_with_the_stand_in(model, cfg):
    """A chat from before, or a call read out of text. MUTATION: no stand-in; the stand-in on
    every call; results in the order they came; read the version of a switched-off id itself."""
    server = _GoogleServer([{"text": "ok"}])
    p = GoogleProvider("not-a-key")
    p.client = _client(server)
    assert "".join(p.chat_completion(OLD_CHAT, 0.7, 100, True, model, None)) == "ok"
    first, second = _wire_calls(server.requests[0])
    assert first["thoughtSignature"] == STAND_IN and "thoughtSignature" not in second
    results = server.requests[0]["contents"][2]["parts"]
    assert [(r["functionResponse"]["name"], r["functionResponse"]["response"]["result"])
            for r in results] == [("web_search", "first"), ("read_file", "second")]


@pytest.mark.parametrize("model", [OLD_GEMINI, "gemini-2.0-flash", "gemma-3"])
def test_an_older_model_gets_no_stand_in(model, cfg):
    """Gemini 2.5 knows no such rule. MUTATION: `_needs_signature` returns True."""
    sent = []
    p = GoogleProvider("not-a-key")
    p.client = _client(lambda r: sent.append(json.loads(r.content)) or httpx.Response(
        200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]}))
    assert "".join(p.chat_completion(OLD_CHAT, 0.7, 100, False, model, None)) == "ok"
    assert "thoughtSignature" not in json.dumps(sent)


def test_a_whole_answer_numbers_its_calls_too(cfg):
    server = _GoogleServer(TWO_CALLS)
    p = GoogleProvider("not-a-key")
    p.client = _client(server)
    out = [json.loads(c)["tool_calls"][0] for c in p.chat_completion(
        [{"role": "user", "content": "x"}], 0.7, 100, False, GEMINI, None)]
    assert [(c["index"], c["id"]) for c in out] == [(0, "fc-1"), (1, "fc-2")]


def test_a_call_after_an_empty_stream_runs_and_is_not_shown(new_agent):
    """The stream brought nothing, so the engine asks once more without streaming, and that
    answer is a call; its signature goes back with the next request. MUTATION: join the
    fallback's chunks as text again; or collect them without `signed=True`."""
    server = _GoogleServer([{"text": ""}], TWO_CALLS, [{"text": "Both found."}])
    agent = new_agent(server)
    said = _ask(agent)
    assert agent.tools["web_search"].calls == ["cats", "dogs"]
    assert "Both found." in said and "tool_calls" not in said and "_google" not in said
    assert _b64url(SIG_A) in json.dumps(server.requests[-1])


@pytest.mark.parametrize("carrier", [0, 1])
def test_a_forgotten_credential_takes_the_signature_of_its_answer_along(carrier):
    """The signature records the thinking behind the whole answer and stands on the first call,
    also when the value was in the second. MUTATION: keep `_google` in scrub_obj; or drop it
    only from the call that carried the value; or from every message."""
    from vaf.core.forget_secrets import scrub_messages, scrub_obj

    def answer(*texts):
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": str(n), "function": {"name": "f", "arguments": json.dumps({"k": text})},
             "_google": {"id": f"g{n}", **({} if n else {"thought_signature": "c2ln"})}}
            for n, text in enumerate(texts)]}
    hit = answer(*[("hunter2-hunter2" if n == carrier else "plain") for n in (0, 1)])
    history = [hit, answer("plain", "also plain")]
    env = {"KEY": "hunter2-hunter2"}
    # The stored chat is scrubbed field by field, the live one message by message.
    for calls in (scrub_obj(hit["tool_calls"], env), scrub_obj(history, env)[0]["tool_calls"]):
        assert "hunter2" not in json.dumps(calls) and "_google" not in json.dumps(calls)
        assert [c["id"] for c in calls] == ["0", "1"]
    untouched = copy.deepcopy(history[1])
    assert scrub_obj(history, env)[1] == untouched
    scrub_messages(history, env, drop_replay_cache=True)
    assert "_google" not in json.dumps(history[0]) and history[1] == untouched


def test_private_keys_are_taken_off_a_copy():
    """MUTATION: delete the keys in place."""
    history = [{"role": "user", "content": "x"},
               {"role": "assistant", "_anthropic_blocks": [1], "tool_calls": [
                   {"id": "a", "_google": {"id": "g"}, "function": {"name": "f"}}]}, None]
    before = copy.deepcopy(history)
    out = without_private_keys(history)
    assert out == [history[0], {"role": "assistant", "tool_calls": [
        {"id": "a", "function": {"name": "f"}}]}, None]
    assert history == before and out[0] is history[0]


# ── Any history converts ──────────────────────────────────────────────────────

def random_history(rng, size):
    """Parallel calls, calls with and without a signature, broken ones, results that are
    missing, doubled, out of order or answer nothing."""
    out, n = [], 0
    for _ in range(size):
        kind = rng.random()
        if kind < 0.35:
            calls = []
            for _ in range(rng.randint(1, 4)):
                n += 1
                tc = {"id": rng.choice([f"c{n}", f"c{n}", "same", None]),
                      "function": {"name": f"tool{n}", "arguments": rng.choice(
                          [json.dumps({"n": n}), "{broken", "", None, "[1]", {"n": n}])}}
                own = rng.random()
                if own < 0.5:
                    tc["_google"] = {"id": f"g{n}", "thought_signature":
                                     base64.b64encode(f"sig{n}".encode()).decode()}
                elif own < 0.6:
                    tc["_google"] = rng.choice([None, {}, "x", {"thought_signature": "%%%"},
                                                {"id": 7}, {"thought_signature": 5}])
                calls.append(tc)
            out.append({"role": "assistant", "content": rng.choice(["", None, "ok"]),
                        "tool_calls": calls})
            ids = [c["id"] for c in calls]
            rng.shuffle(ids)
            for i in ids[:rng.randint(0, len(ids))] + rng.choice([[], ["nobody"], ids[:1]]):
                out.append({"role": "tool", "tool_call_id": i, "content": f"r-{i}"})
        elif kind < 0.7:
            out.append({"role": "user", "content": rng.choice(["hi", "", [{"type": "text",
                                                                         "text": "t"}]])})
        else:
            out.append({"role": "assistant", "content": rng.choice(["fine", "", None])})
    return out


def check_conversion(history, model):
    contents = GoogleProvider._build_contents(history, types, base64, model)
    stand_in = base64.urlsafe_b64decode(STAND_IN)
    asked = [tc for m in history for tc in (m.get("tool_calls") or [])]
    got = [p for c in contents for p in c.parts if p.function_call]
    assert [p.function_call.name for p in got] == [tc["function"]["name"] for tc in asked]
    for part, tc in zip(got, asked):
        n = part.function_call.name[4:]
        own = tc.get("_google")
        signed = isinstance(own, dict) and own.get("id") == f"g{n}"
        if signed:
            assert part.thought_signature == f"sig{n}".encode()
            assert part.function_call.id == f"g{n}"
        else:
            assert part.thought_signature in (None, stand_in)
            assert part.function_call.id is None
    seen = set()
    for before, c in zip([None, *contents], contents):
        assert c.parts
        for i, p in enumerate(q for q in c.parts if q.function_call):
            seen.add(p.function_call.id)
            assert i or p.thought_signature or model == OLD_GEMINI
        if any(p.function_response for p in c.parts):
            assert c.role == "user" and all(p.function_response for p in c.parts)
            assert before is None or not any(p.function_response for p in before.parts)
            for p in c.parts:       # no result before its call
                assert p.function_response.id is None or p.function_response.id in seen
    results = sum(1 for m in history if m["role"] == "tool")
    assert results == sum(1 for c in contents for p in c.parts if p.function_response)


@pytest.mark.parametrize("arguments", ["[1]", "7", '"text"', "null", "{broken", "", None])
def test_arguments_that_are_no_object_do_not_end_the_chat(arguments):
    """Found by the draws below: valid JSON that is no object failed in the SDK, and since the
    call stays in the history every later turn failed with it. MUTATION: drop the
    `isinstance(parsed, dict)` line."""
    contents = GoogleProvider._build_contents([{"role": "assistant", "tool_calls": [
        {"id": "a", "function": {"name": "f", "arguments": arguments}}]}], types, base64, GEMINI)
    assert contents[0].parts[0].function_call.args == {}


def test_any_history_converts():
    """Seeded. MUTATION: drop the `isinstance(own, dict)` check."""
    rng = random.Random(165)
    for _ in range(300):
        check_conversion(random_history(rng, rng.randint(0, 12)), rng.choice([GEMINI, OLD_GEMINI]))


def test_the_conversion_costs_in_proportion_to_the_history():
    """Counted in executed lines, so a busy machine changes nothing. MUTATION: search all
    earlier calls for each result."""
    def cost(size):
        history = [m for n in range(size // 2) for m in (
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{n}", "function": {"name": "t", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"c{n}", "content": "x"})]
        lines = 0

        def trace(frame, event, arg):
            nonlocal lines
            if frame.f_code.co_filename != api_backend.__file__:
                return None
            lines += event == "line"
            return trace
        before = sys.gettrace()
        sys.settrace(trace)
        try:
            GoogleProvider._build_contents(history, types, base64, GEMINI)
        finally:
            sys.settrace(before)
        return lines
    small, large = cost(100), cost(400)
    assert small > 100, "nothing was counted"
    assert large <= 4.5 * small
