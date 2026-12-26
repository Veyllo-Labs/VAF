# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf.ScriptedBackend`: a whole agent turn answered from a script, offline.

Every test here runs REAL facade turns (`vaf.Agent(backend=...)`) through the real engine,
in a scratch working directory (the engine writes its working context into the current
one). Nothing reaches a network: the backend has no provider to call.

The chunking fuzz runs a seeded 500 draws in the suite; `VAF_FUZZ_DRAWS` and
`VAF_FUZZ_SEED` widen it outside the suite.
"""
import json
import os
import random
import socket

import pytest

import vaf
from vaf.core.completion import is_metadata_frame

SB = vaf.ScriptedBackend
NOTE = "zz_scripted_note"


class _Note(vaf.BaseTool):
    name = NOTE
    description = "Write a note."
    permission_level = "read"
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}}

    def __init__(self):
        self.ran = []

    def run(self, text: str = "", **kwargs) -> str:
        self.ran.append(text)
        return f"noted: {text}"


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # The facade setdefaults this; setting it here makes monkeypatch restore the old state.
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    monkeypatch.delenv("VAF_PROVIDER", raising=False)
    return tmp_path


def _agent(backend, *tools, **kw):
    agent = vaf.Agent(backend=backend, **kw)
    for tool in tools:
        agent.add_tool(tool)
    return agent


# ── no local model beside a scripted one ──────────────────────────────────────

def test_a_test_on_a_scripted_model_runs_no_local_model(workdir):
    """tests/conftest.py sets VAF_NO_LOCAL_INFERENCE for every test module that builds on
    `ScriptedBackend`, so an agent that lost its `backend=` is refused instead of
    downloading and starting a local model. MUTATION: drop that fixture - red."""
    from vaf.core import inference_profile

    assert inference_profile.refused_by_environment()
    assert not inference_profile.local_inference_allowed()


# ── AC 3: a full turn ─────────────────────────────────────────────────────────

def test_a_scripted_turn_runs_a_tool_and_answers(workdir):
    """MUTATION: `_build_api_backend` ignoring the bound backend (the turn fails, "not set
    up"); no `backend_emitter` on the bound backend (no `llm_start`) - red."""
    note = _Note()
    backend = SB([SB.tool_call(NOTE, {"text": "milk"}, text="Writing it down."),
                  "Noted: milk."])
    agent = _agent(backend, note)
    heard = []
    agent.add_event_listener(lambda e: heard.append(e))

    answer = agent.run("note milk")

    assert answer == "Noted: milk."
    assert note.ran == ["milk"]
    assert len(agent.last_turn.rounds) == 2 and not agent.last_turn.failed
    types = [e.type for e in heard]
    for wanted in ("round_start", "tool_update", "tool_start", "tool_end", "llm_start",
                   "llm_end"):
        assert wanted in types, (wanted, types)
    assert {e.data.get("provider") for e in heard if e.type in ("llm_start", "llm_end")} \
        == {"scripted"}
    assert agent.core.provider == "scripted"
    assert agent.core.api_backend is backend


# ── AC 4: rounds take steps, asides take none ─────────────────────────────────

def test_rounds_take_steps_and_asides_take_none(workdir):
    """Streamed rounds take the steps in order; the router, intent and classifier calls and
    `complete()` get `aside` and take none. MUTATION: tell rounds from asides by `tools`
    (the round under `set_allowed_tools([])` offers none) - red; treat `complete()` as a
    round (it takes "second answer") - red."""
    backend = SB(["first answer", "second answer"], aside=lambda request: "on the side")
    agent = _agent(backend)

    assert agent.run("hello one") == "first answer"
    assert agent.complete("a side question") == "on the side"
    assert agent.run("hello two") == "second answer"

    requests = backend.requests
    rounds = [r for r in requests if r.streamed]
    assert len(rounds) == 2
    assert "hello one" in json.dumps(rounds[0].messages)
    assert "hello two" in json.dumps(rounds[1].messages)
    assert any(not r.streamed for r in requests[:requests.index(rounds[0])]), \
        "the turn's asides before its first round were not recorded"
    aside = [r for r in requests if not r.streamed
             and "a side question" in json.dumps(r.messages)]
    assert len(aside) == 1 and aside[0].tools == ()
    assert requests.index(rounds[0]) < requests.index(aside[0]) < requests.index(rounds[1])
    assert all(isinstance(r, SB.Request) for r in requests)

    # A round that offers no tool at all is still a round.
    bare = SB(["with no tools"])
    restricted = _agent(bare)
    restricted.set_allowed_tools([])
    assert restricted.run("anything") == "with no tools"
    assert [r.tools for r in bare.requests if r.streamed] == [()]


# ── AC 5: a callable script ───────────────────────────────────────────────────

def test_a_callable_answers_every_round(workdir):
    """MUTATION: take a callable `replies` as a one-step sequence - the second round fails -
    red."""
    note = _Note()
    seen = []

    def reply(request):
        seen.append(request)
        if len(seen) == 1:
            return SB.tool_call(NOTE, {"text": "eggs"})
        return f"round {len(seen)}"

    agent = _agent(SB(reply), note)
    assert agent.run("first") == "round 2"
    assert agent.run("second") == "round 3"
    assert note.ran == ["eggs"]
    assert all(isinstance(r, SB.Request) and r.streamed for r in seen)


def test_a_callable_step_gets_the_request(workdir):
    """A callable step is resolved when its round comes, with the request of that round:
    here it reads the tool's result out of the messages."""
    def from_the_result(request):
        results = [m["content"] for m in request.messages if m.get("role") == "tool"]
        return f"The tool said: {results[-1]}"

    agent = _agent(SB([SB.tool_call(NOTE, {"text": "bread"}), from_the_result]), _Note())
    assert agent.run("note bread") == "The tool said: noted: bread"


def test_several_calls_in_one_round(workdir):
    note = _Note()
    agent = _agent(SB([[SB.tool_call(NOTE, {"text": "a"}), SB.tool_call(NOTE, {"text": "b"})],
                       "Both noted."]), note)
    assert agent.run("note a and b") == "Both noted."
    assert note.ran == ["a", "b"]


# ── AC 6: failing visibly ─────────────────────────────────────────────────────

def test_an_exhausted_script_fails_the_turn_visibly(workdir):
    """MUTATION: yield `""` on exhaustion (the turn does not fail) - red."""
    agent = _agent(SB([]))
    answer = agent.run("hello")
    assert agent.last_turn.failed
    assert vaf.is_error_reply(answer)
    assert "no scripted reply left for round 1" in answer


def test_a_failure_step_fails_the_turn(workdir):
    """A failure is the provider sentinel, which the person sees in the stream as a real
    provider failure would show. MUTATION: fail with the engine's `[Error] ...` status
    instead (the engine swallows it from the stream) - red."""
    tokens = []
    agent = _agent(SB([SB.failure("the model is down")]))
    answer = agent.run("hello", on_token=tokens.append)
    assert agent.last_turn.failed and vaf.is_error_reply(answer)
    assert "the model is down" in answer
    assert "[API Error from scripted: the model is down]" in "".join(tokens)


def test_complete_returns_none_on_the_default_aside(workdir):
    """MUTATION: fail with `[Error] ...` instead of the sentinel - `complete()` would
    return that text; answer `complete()` from the script - it takes a step - red."""
    backend = SB(["the only step"])
    agent = _agent(backend)
    assert agent.complete("one word") is None
    assert agent.run("hello") == "the only step"
    assert SB([SB.failure("x")]).list_models() == []


@pytest.mark.parametrize("text", ['{"finish_reason":"stop"}', '{"tool_calls":[]}',
                                  "  [Error] x", "plain words"])
def test_complete_returns_an_aside_that_looks_like_a_frame(workdir, text):
    """`complete()` is the one aside that is streamed; its collector drops a delta that
    looks like a control frame, so the aside is chunked as a round's text is. MUTATION:
    yield the streamed aside as one chunk - the frame-shaped ones come back as None - red."""
    agent = _agent(SB([], aside=text))
    assert agent.complete("x") == text.strip()


def test_a_step_of_the_wrong_kind_fails_the_round(workdir):
    agent = _agent(SB([lambda request: 42]))
    answer = agent.run("hello")
    assert agent.last_turn.failed and vaf.is_error_reply(answer)
    assert "the scripted step for round 1" in answer and "not int" in answer


def test_a_failure_names_the_round_and_the_script(workdir):
    """What the script's author reads when a step goes wrong: the round, and for a script
    that ran out, how long it was. MUTATION: drop the round from the raised step's text -
    red."""
    def broken(request):
        return 1 / 0

    agent = _agent(SB([SB.tool_call(NOTE, {"text": "x"}), broken]), _Note())
    answer = agent.run("hello")
    assert agent.last_turn.failed and vaf.is_error_reply(answer)
    assert "the scripted step for round 2 raised ZeroDivisionError" in answer, answer

    ran_out = _agent(SB(["only one"]))
    assert ran_out.run("one") == "only one"
    assert "no scripted reply left for round 2 (the script had 1 step)" in ran_out.run("two")
    with pytest.raises(TypeError, match="non-empty list of tool_call"):
        SB([[]])


# ── AC 7: what is not a script ────────────────────────────────────────────────

@pytest.mark.parametrize("replies", ["hello", b"hello"])
def test_one_string_is_not_a_script(replies):
    """MUTATION: drop the check - a string would be read as one step per character - red."""
    with pytest.raises(TypeError):
        SB(replies)


@pytest.mark.parametrize("step", [42, None, [], ["text in a list"], {"a": 1}])
def test_a_step_must_be_a_step(step):
    with pytest.raises(TypeError):
        SB([step])


@pytest.mark.parametrize("arguments", [{"when": object()}, {"x": float("nan")}, ["a"], "a"])
def test_arguments_must_be_json(arguments):
    """MUTATION: drop the check - the call would fail mid-turn instead - red."""
    with pytest.raises(TypeError):
        SB.tool_call(NOTE, arguments)


def test_aside_must_be_text_or_callable():
    with pytest.raises(TypeError):
        SB([], aside=3)


# ── the pace of a round's text ────────────────────────────────────────────────

@pytest.fixture
def waited(monkeypatch):
    """Every wait of the backend, recorded instead of slept."""
    from types import SimpleNamespace

    import vaf.core.scripted_backend as module
    seconds = []
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=seconds.append))
    return seconds


def _chunks(backend, stream=True):
    return list(backend._chat_completion_impl([{"role": "user", "content": "x"}], stream=stream))


def test_pace_waits_between_the_chunks_of_a_round(waited):
    """Before every chunk but the first, over the texts of all calls of one step, and never
    before a tool call's frames or a failure. MUTATION: wait before the first chunk too; wait
    before the frames - red."""
    call = SB.tool_call(NOTE, {"text": "a"}, text="two words ")
    backend = SB(["one two three", [call, call], SB.failure("gone"), "one"], pace=0.25)
    assert "".join(_chunks(backend)) == "one two three"
    assert waited == [0.25, 0.25]
    waited.clear()
    assert _chunks(backend)[:4] == ["two ", "words ", "two ", "words "]
    assert waited == [0.25] * 3
    waited.clear()
    _chunks(backend), _chunks(backend)
    assert waited == []


def test_an_aside_is_never_slowed_and_no_pace_waits_nowhere(waited):
    """MUTATION: pace the asides, or a default above 0 - red."""
    from vaf.core.scripted_backend import as_aside
    slow = SB(["x"], aside="one two three four", pace=0.25)
    assert _chunks(slow, stream=False) == ["one two three four"]
    with as_aside():
        assert "".join(_chunks(slow)) == "one two three four"
    assert "".join(_chunks(SB(["one two three"]))) == "one two three"
    assert waited == []


@pytest.mark.parametrize("pace, error", [
    (True, TypeError), ("1", TypeError), (None, TypeError), (-0.1, ValueError),
    (float("nan"), ValueError), (float("inf"), ValueError)])
def test_pace_must_be_a_number_of_seconds(pace, error):
    """MUTATION: drop one of the checks - red."""
    with pytest.raises(error):
        SB(["x"], pace=pace)


# ── AC 8: one backend, one engine ─────────────────────────────────────────────

def test_one_backend_one_engine(workdir):
    """MUTATION: drop the bind check - the second agent takes the backend's event sink and
    the first agent's listener no longer hears its own model calls - red."""
    backend = SB(lambda request: "an answer")
    first = _agent(backend)
    heard = []
    first.add_event_listener(lambda e: heard.append(e.type))
    first.run("one")

    second = _agent(backend)
    with pytest.raises(ValueError):
        second.run("two")

    heard.clear()
    assert first.run("three") == "an answer"
    assert "llm_start" in heard and "llm_end" in heard
    with pytest.raises(TypeError):
        vaf.Agent(backend=object())
    with pytest.raises(TypeError):
        vaf.CoreAgent(register_signals=False, backend=object())


# ── AC 9: never a real provider ───────────────────────────────────────────────

@pytest.fixture
def a_configured_provider(tmp_path, monkeypatch):
    """The on-disk configuration names a real provider with a key, and failover to a second
    one, so a backend that fell through to the manager's provider lane would try to call it.
    """
    from vaf.core import api_keys
    from vaf.core.config import Config

    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "provider": "deepseek", "failover_level": "balanced",
        "failover_backup_provider": "openai", "failover_timeout_s": 1,
    }), encoding="utf-8")
    monkeypatch.setattr(Config, "CONFIG_FILE", config)
    monkeypatch.setattr(api_keys, "resolve_api_key",
                        lambda provider, caller_config=None: "sk-test"
                        if provider in ("deepseek", "openai") else "")
    return config


@pytest.fixture
def no_network(monkeypatch):
    tried = []

    def refuse(what):
        def block(*args, **kwargs):
            tried.append((what, args[1:] if what.startswith("socket.") else args))
            raise OSError("network blocked in this test")
        return block

    monkeypatch.setattr(socket.socket, "connect", refuse("socket.connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", refuse("socket.connect_ex"))
    monkeypatch.setattr(socket, "create_connection", refuse("create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", refuse("getaddrinfo"))
    return tried


def test_a_scripted_agent_never_reaches_a_real_provider(workdir, a_configured_provider,
                                                      no_network):
    """MUTATION: remove the `_chat_completion_impl` override (the manager's failover chain
    and provider lane run); build a real manager in `_build_api_backend` - red."""
    backend = SB(lambda request: "offline answer")
    agent = _agent(backend)
    answer = agent.run("hello")
    aside = agent.complete("x")
    assert no_network == []
    assert answer == "offline answer" and aside is None
    assert agent.core.api_backend is backend and agent.core.provider == "scripted"


def test_the_backend_wins_over_a_configured_provider(workdir, no_network):
    """With `backend=`, the provider, model and key in `config=` are not used for the turns.
    MUTATION: build the configured provider's manager in `_build_api_backend` - red."""
    backend = SB(["from the script"])
    agent = vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"},
                      backend=backend)
    assert agent.run("hello") == "from the script"
    assert agent.core.provider == "scripted" and agent.core.api_backend is backend
    assert no_network == []


def test_reload_leaves_the_scripted_backend(workdir, a_configured_provider, monkeypatch):
    """A provider change on disk reaches every agent through these two; a scripted agent
    stays scripted. MUTATION: remove the guard in `reload_api_backend` - it reports a
    change and moves the agent to the configured provider - red."""
    import vaf.core.agent as agent_module

    backend = SB(lambda request: "still scripted")
    agent = _agent(backend)
    core = agent.core
    monkeypatch.setattr(agent_module, "live_agents", lambda: [core])

    assert core.reload_api_backend(force=True) is False
    assert agent_module.reload_all_api_backends(force=True) == 0
    assert core.api_backend is backend and core.provider == "scripted"
    assert agent.run("hello") == "still scripted"


# ── AC 10: no route by name ───────────────────────────────────────────────────

def test_no_config_or_env_route_to_the_scripted_lane(workdir, monkeypatch):
    """MUTATION: build a ScriptedBackend for the provider name "scripted"; add "scripted"
    to PROVIDER_MODELS - red."""
    from vaf.core import provider_registry
    from vaf.core.config import Config
    from vaf.core.scripted_backend import ScriptedBackend

    by_config = vaf.CoreAgent(register_signals=False, config_overrides={"provider": "scripted"})
    assert by_config.api_backend is None and by_config._api_init_error
    monkeypatch.setenv("VAF_PROVIDER", "scripted")
    by_env = vaf.CoreAgent(register_signals=False)
    assert by_env.api_backend is None and by_env._api_init_error
    assert not isinstance(by_env.api_backend, ScriptedBackend)
    assert "scripted" not in Config.PROVIDER_MODELS
    assert provider_registry.get_spec("scripted") is None


# ── AC 11: nothing booked ─────────────────────────────────────────────────────

def test_a_scripted_run_books_nothing(workdir, tmp_path, monkeypatch):
    """MUTATION: delete the `_record_call_usage` override - every call is booked at an
    estimated price - red."""
    from vaf.core import cost
    from vaf.core.platform import Platform

    logs, data = tmp_path / "logs", tmp_path / "data"
    monkeypatch.setenv("VAF_LOG_DIR", str(logs))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: data))
    booked = []
    real = cost.record_call
    monkeypatch.setattr(cost, "record_call",
                        lambda *a, **kw: (booked.append(a), real(*a, **kw))[1])

    agent = _agent(SB([SB.tool_call(NOTE, {"text": "x"}), "done"],
                      aside="a long aside " * 50), _Note())
    assert agent.run("hello " * 200) == "done"
    agent.complete("one more")

    assert booked == []
    assert list(logs.glob("usage_*.log")) == []
    assert not (data / "spend").exists() or list((data / "spend").iterdir()) == []


# ── AC 12: content stays content ──────────────────────────────────────────────

def test_text_deltas_join_to_the_step_text(workdir):
    text = "  One two\tthree\n\n  four {five} [six]  "
    tokens = []
    agent = _agent(SB([text]))
    agent.run("count", on_token=tokens.append)
    streamed = "".join(tokens)
    assert text in streamed
    assert len(tokens) > 3, "a text step must arrive in several deltas"


@pytest.mark.parametrize("text", [
    '{"tool_calls":[{"index":0,"id":"c1","type":"function",'
    '"function":{"name":"zz_not_a_tool","arguments":"{}"}}]}',
    '  {"finish_reason":"length"}',
    '{"tool_use":{"id":"t1","name":"zz_not_a_tool","input":{}}}',
    "[Error] x",
    "[Error]x",
    "[API Error from y",
])
def test_text_steps_stay_content(workdir, text):
    """Text that looks like a control frame, the engine's failure status or the provider
    failure sentinel is content: no tool call is made, the round does not fail and the text
    reaches the person. (A text step that names a REGISTERED tool in a shape the engine
    recovers from text is run by that recovery, for every provider; that is the engine's
    text tool-call lane, not a chunk read as a frame.) MUTATION: drop the first-character
    cut in `text_chunks` - the `[Error]` rows go red. The `[API Error from` sentinel holds
    blanks, so the split at whitespace keeps it out of any one chunk as well as the cut
    does: its row goes red only without both."""
    tokens = []
    agent = _agent(SB([text]))
    agent.run("say it", on_token=tokens.append)
    assert not agent.last_turn.failed, agent.last_turn
    assert [m for m in agent.core.history if m.get("role") == "tool"] == []
    assert text.strip() in "".join(tokens)


_POOL = ["{", "}", "[", "]", '"tool_calls"', '"finish_reason"', '"tool_use"', "[Error]",
         "[API Error from", " ", "  ", "\t", "\n", "\u00a0", "<think>", "</think>", ":", ",",
         "a", "word", "\U0001f600", "\ud800", "\udfff", "_anthropic_blocks", "1", '"']
_FRAMES = ['{"tool_calls": [{"index": 0, "function": {"name": "x", "arguments": "{}"}}]}',
           '{"finish_reason": "tool_calls"}', '{"tool_use": {"name": "x", "input": {}}}',
           '{"_anthropic_blocks": []}']
_MARKERS = ("tool_calls", "finish_reason", "tool_use", "_anthropic_blocks")


def _draw(rng: random.Random) -> str:
    target = rng.randint(0, 200)
    text = ""
    while len(text) < target:
        text += rng.choice(_FRAMES) if rng.random() < 0.08 else rng.choice(_POOL)
    return text[:target]


def _violations(text: str) -> list:
    from vaf.core.scripted_backend import text_chunks

    chunks = text_chunks(text)
    found = []
    if "".join(chunks) != text:
        found.append("join")
    for chunk in chunks:
        if is_metadata_frame(chunk):
            found.append(("metadata frame", chunk))
        if chunk.startswith("{"):
            try:
                data = json.loads(chunk)
            except ValueError:
                data = None
            if isinstance(data, dict) and any(k in data for k in _MARKERS):
                found.append(("control frame", chunk))
        if chunk.startswith(("[Error]", "[API Error from")):
            found.append(("failure", chunk))
    return found


def test_chunking_fuzz():
    """Seeded draws weighted toward the dangerous shapes (frames, the two failure markers,
    whitespace runs incl. NBSP, non-BMP characters, lone surrogates, whole control frames at
    random offsets). Oracle per draw: the chunks join to the text; none is a metadata frame,
    none parses to a control frame, none starts with a failure marker. MUTATION: drop the
    first-character cut, or strip whitespace when chunking - red."""
    seed = int(os.environ.get("VAF_FUZZ_SEED", "56801"))
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "500"))
    rng = random.Random(seed)
    bad = []
    for _ in range(draws):
        text = _draw(rng)
        found = _violations(text)
        if found:
            bad.append((text, found))
    assert bad == [], f"seed {seed}: {len(bad)} of {draws} draws broke the oracle: {bad[:3]}"


def test_chunking_is_linear_in_a_run_of_brackets():
    """A run of brackets with no blank is one chunk per bracket; cutting it must not cost
    O(n^2) (a callable step can stream text the person typed). Best of three, against the
    same work on an eighth of the input: linear is about 8 times, quadratic about 64.
    MUTATION: re-slice the rest of the word for every bracket - red."""
    import time

    from vaf.core.scripted_backend import text_chunks

    def best(n):
        text = "[" * n
        times = []
        for _ in range(3):
            start = time.perf_counter()
            chunks = text_chunks(text)
            times.append(time.perf_counter() - start)
        assert len(chunks) == n
        return min(times)

    small, large = best(50_000), best(400_000)
    assert large < 24 * max(small, 1e-4), (small, large)


@pytest.mark.parametrize("text", [
    "", " ", "{", "[", " {", "{{", "[[Error]", "a {b", '\u00a0{"tool_calls": []}',
    '{"finish_reason": "stop"}', "[API Error from x]", "\n[Error] y",
])
def test_chunking_rows(text):
    assert _violations(text) == []
