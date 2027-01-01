# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An exception out of the host's stream callback ends the turn like a Stop, on every lane.

MEASURED BEFORE THE FIX, on the real `chat_step` with only the model scripted:

| Lane | A callback that raises once | A callback that keeps raising |
|---|---|---|
| API | taken for a provider failure: `run()` returned `[Error] API backend failure: <the host's text>`, `last_turn.failed`, the reply gone from the history | the exception left the turn, the reply gone |
| local server | swallowed: the turn went on and the answer missed that chunk | the exception left at the round's closing newline, nothing committed |
| library | "Inference Error", None returned, nothing committed | the same |

Now it has one meaning: the callback is called no more, the turn ends at the engine's next
stop check (the text so far committed, open calls answered, no tool started, no request
sent), and `chat_step` raises that same exception.

MUTATIONS, each turns the named tests red:
- hand the host's callback to the engine without the wrapper -> every test here but the
  unstopped one;
- call it again after its first exception
  -> test_a_raising_callback_ends_the_turn_on_every_lane[*-always];
- do not raise the kept exception -> the same test, all cases;
- drop the kept exception from `Agent._stop_due`
  -> test_no_tool_runs_after_a_raising_callback, test_an_agent_on_no_chat_stops_from_its_callback,
     test_a_raising_callback_stops_a_workflow, the fuzz;
- drop the check after the stream -> test_no_guard_asks_a_model_after_the_last_chunk_raised;
- drop the check after the guards' notes -> test_a_note_that_raises_ends_the_round;
- drop the stop question in front of the coder's second run
  -> test_no_second_coder_starts_after_a_workflows_last_line_raised;
- drop either stop check around the non-streamed request
  -> test_a_stop_around_the_second_request_of_an_empty_stream;
- scan think tags inside closed redacted blocks
  -> test_a_quoted_opener_in_a_closed_redacted_block_costs_no_answer, test_the_closer_a_text_needs;
- drop the check after the post-tool clear
  -> test_a_callback_of_the_older_contract_that_raises_on_the_kept_text;
- do not put the outer call's wrapper back -> test_a_nested_turn_leaves_the_outer_callback;
- stop without closing the reasoning -> test_the_notice_stands_outside_open_reasoning.
"""
import copy
import json
import random
from types import SimpleNamespace

import pytest
import requests

import vaf
from test_empty_retry_history import ASK, TASK, assert_adjacent, make_agent
from vaf.core.agent import STOPPED_CALL_RESULT
from vaf.core.completion import open_reasoning_closer
from vaf.core.task_queue import TaskQueue

MARK = "[Generation stopped by user]"
LANES = ["api", "server", "library"]
MAX_REQUESTS = 8          # main requests of one `serve`; more is a runaway turn


class HostGone(Exception):
    """What a host's own callback raises."""


# ── a scripted model on each engine lane ────────────────────────────────────────────────────

def call(cid, args="{}"):
    """A streamed tool call, for `serve`."""
    return {"call": cid, "args": args}


def think(text):
    """A reasoning delta of its own field, for `serve` (the API lane has none: inline tags)."""
    return {"think": text}


def serve(agent, monkeypatch, lane, rounds, *, aside=None, fallback=None):
    """The model of `agent` on one engine lane. `rounds` holds one list per streamed main
    request: a text, `call(...)`, `think(...)`, or a callable run between two deltas. After
    them every main request answers "Fertig.". `aside(messages)` is called while a router or a
    classifier is asked, `fallback()` gives the API lane's non-streamed answer to an empty
    round. Returns the record: `requests` (the main requests' messages), `asides` (every other
    request's) and `fallbacks` (how many of those were the non-streamed main request)."""
    rounds = list(rounds)
    log = SimpleNamespace(requests=[], asides=[], fallbacks=0)

    def _aside(messages):
        log.asides.append(copy.deepcopy(messages))
        if aside is not None:
            aside(messages)

    def _next(messages):
        log.requests.append(copy.deepcopy(messages))
        assert len(log.requests) <= MAX_REQUESTS, "runaway turn"
        n_call = {"n": 0}
        for item in (rounds.pop(0) if rounds else ["Fertig."]):
            if callable(item):
                item()
                continue
            if isinstance(item, str):
                yield {"content": item}
            elif "think" in item:
                yield {"reasoning_content": item["think"]}
            else:
                yield {"tool_calls": [{"index": n_call["n"], "id": item["call"],
                                       "function": {"name": TASK, "arguments": item["args"]}}]}
                n_call["n"] += 1

    if lane == "api":
        def completion(messages=None, **kw):
            if kw.get("tools") and kw.get("stream") is False:
                log.fallbacks += 1
                yield fallback() if fallback is not None else ""
                return
            if not kw.get("tools"):
                _aside(messages)
                yield "no"
                return
            for delta in _next(messages):
                yield delta["content"] if "content" in delta else json.dumps(delta)
        monkeypatch.setattr(agent.api_backend, "chat_completion", completion)
        return log
    monkeypatch.setattr(agent, "api_backend", None)
    # The two local lanes are stubbed below, so a run that forbids local inference
    # (VAF_NO_LOCAL_INFERENCE) can drive them too.
    monkeypatch.setattr(agent, "_no_backend_reason", lambda: "")
    monkeypatch.setattr(agent, "manage_context", lambda *a, **k: None)
    if lane == "server":
        monkeypatch.setattr(agent, "use_server", True)

        class _Stream:
            status_code, text = 200, ""

            def __init__(self, messages):
                self.messages = messages

            def iter_lines(self):
                for delta in _next(self.messages):
                    yield b"data: " + json.dumps({"choices": [{"delta": delta}]}).encode()
                yield b"data: [DONE]"

            def close(self):
                pass

        def post(url, json=None, **kw):
            if isinstance(json, dict) and json.get("stream") and json.get("tools"):
                return _Stream(json["messages"])
            _aside((json or {}).get("messages"))
            raise requests.exceptions.ConnectionError("not stubbed")
        monkeypatch.setattr(requests, "post", post)
        return log
    monkeypatch.setattr(agent, "use_server", False)

    class _Llm:
        def create_chat_completion(self, messages=None, **kw):
            if not kw.get("tools"):
                _aside(messages)
                return iter(())
            return ({"choices": [{"delta": delta}]} for delta in _next(messages))
    monkeypatch.setattr(agent, "llm", _Llm(), raising=False)
    return log


class Host:
    """A stream callback that raises at its `at`-th visible chunk (from 1), once or always."""

    def __init__(self, at=0, always=False):
        self.at, self.always, self.chunks, self.raised, self.late = at, always, [], [], 0

    def __call__(self, text):
        if self.raised:
            self.late += 1
        if str(text).strip():
            self.chunks.append(text)
            if self.at and (len(self.chunks) == self.at
                            or (self.always and len(self.chunks) > self.at)):
                self.raised.append(HostGone(f"chunk {len(self.chunks)}"))
                raise self.raised[-1]


@pytest.fixture
def agent(monkeypatch, tmp_path):
    # Two local dials a turn makes here, refused under test: see the `agent` fixture of
    # tests/test_stop_after_tool_call.py.
    import vaf.core.vision_infer as vision_infer
    from vaf.harness import web_interface
    monkeypatch.setattr(vision_infer, "vision_available", lambda: False)
    monkeypatch.setattr(web_interface.get_web_interface(), "_http_fallback_push",
                        lambda data: None)
    return make_agent(monkeypatch, tmp_path)


def step(agent, host, text=ASK):
    return agent.chat_step(user_input=text, raw_user_input=text, stream_callback=host)


def added(agent, text=ASK):
    """What the newest turn put into the history, its request included."""
    start = max(i for i, m in enumerate(agent.history)
                if m.get("role") == "user" and m.get("content") == text)
    return agent.history[start:]


# ── AC 5: one meaning on every lane ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("at, always", [(3, False), (3, True), (5, False)],
                         ids=["once", "always", "last-chunk"])
def test_a_raising_callback_ends_the_turn_on_every_lane(agent, monkeypatch, lane, at, always):
    words = ["Eins ", "zwei ", "drei ", "vier ", "fuenf"]
    log = serve(agent, monkeypatch, lane, [words])
    host = Host(at, always)
    with pytest.raises(HostGone) as caught:
        step(agent, host)
    assert caught.value is host.raised[0], "another exception came out than the host raised"
    assert host.late == 0, "the callback was called again after it raised"
    assert host.chunks == words[:at]
    assert len(log.requests) == 1
    assert added(agent) == [{"role": "user", "content": ASK},
                            {"role": "assistant", "content": "".join(words[:at]).strip()}]
    assert agent.last_turn.stopped is True
    assert agent.last_turn.failed is False and agent.last_turn.failure == ""
    # The agent goes on: the next turn has a callback of its own.
    after = Host()
    assert step(agent, after, "Und weiter?") == "Fertig."
    assert after.chunks == ["Fertig."] and agent.last_turn == vaf.TurnStatus()


def test_a_keyboard_interrupt_is_no_stop(agent, monkeypatch):
    """Ctrl+C in a host's callback leaves at once, as it always did."""
    serve(agent, monkeypatch, "api", [["Eins ", "zwei"]])

    def interrupted(text):
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        step(agent, interrupted)
    assert agent.last_turn.stopped is False
    assert agent._host_stream is None


@pytest.mark.parametrize("lane", LANES)
def test_an_unstopped_turn_streams_what_the_model_said(agent, monkeypatch, lane):
    """The wrapper changes nothing a callback receives: every chunk, in order, as it came,
    and the callback's own `clear` with its own signature."""
    seen, cleared = [], []

    def callback(text):
        seen.append(text)
    callback.clear = lambda keep="": cleared.append(keep)
    serve(agent, monkeypatch, lane, [["Einen ", "Moment. ", call("c1")], ["Alles ", "fertig."]])
    assert step(agent, callback) == "Alles fertig."
    # What each lane adds of its own around the model's chunks, as before.
    opens, ends = ([], ["\n", "\n"]) if lane == "api" else ([""], ["\n"])
    assert seen == [*opens, "Einen ", "Moment. ", *ends, *opens, "Alles ", "fertig.", *ends]
    assert cleared == [""]


def test_the_classic_terminal_leaves_out_what_it_cannot_print(monkeypatch):
    """The classic terminal lane runs its turns with no handler around them, so a character its
    encoding lacks (cp1252 on a redirected Windows console) must not leave the callback.
    MUTATION: drop the `except UnicodeEncodeError` in `output_stream` - red."""
    from vaf.cli.cmd import run as run_mod
    shown = []

    def cp1252(text, **k):
        text.encode("cp1252")
        shown.append(text)
    monkeypatch.setattr(run_mod.UI, "console", SimpleNamespace(print=cp1252))
    for text in ("Hallo ", "\u6d77 ", "Meer"):
        run_mod.output_stream(text)
    assert shown == ["Hallo ", "Meer"]


# ── AC 6: nothing runs after it ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lane", LANES)
def test_no_tool_runs_after_a_raising_callback(agent, monkeypatch, lane):
    """The text before the calls raises: no call of the round runs, none is committed, and the
    model is not asked again."""
    log = serve(agent, monkeypatch, lane, [["Einen Moment. ", call("c1"),
                                            call("c2", '{"packages": ["numpy"]}')]])
    host = Host(1)
    with pytest.raises(HostGone):
        step(agent, host)
    assert agent.tools[TASK].calls == []
    assert len(log.requests) == 1
    assert added(agent)[1:] == [{"role": "assistant", "content": "Einen Moment."}]


def test_a_later_round_keeps_the_calls_that_ran(agent, monkeypatch):
    """Two rounds: the first round's calls ran and keep their results, the second raises."""
    log = serve(agent, monkeypatch, "api", [
        ["Einen Moment. ", call("c1"), call("c2", '{"packages": ["numpy"]}')],
        ["Noch ", "einer. ", call("c3")]])
    with pytest.raises(HostGone):
        step(agent, Host(2))
    assert len(agent.tools[TASK].calls) == 2 and len(log.requests) == 2
    turn = added(agent)
    assert_adjacent(turn)
    assert [m.get("tool_call_id") for m in turn if m["role"] == "tool"] == ["c1", "c2"]
    assert turn[-1] == {"role": "assistant", "content": "Noch"}


def test_no_guard_asks_a_model_after_the_last_chunk_raised(agent, monkeypatch):
    """The last chunk raises: the answer is whole, and the guards that judge a finished one
    would ask a model once more for a host that is gone."""
    judged = []
    monkeypatch.setattr(agent, "_detect_ungrounded_result_claim",
                        lambda text, res: (judged.append(text), (False, None))[1])
    serve(agent, monkeypatch, "api", [["Alles ist ", "installiert."]])
    with pytest.raises(HostGone):
        step(agent, Host(2))
    assert judged == []
    assert added(agent)[-1]["content"] == "Alles ist installiert."


@pytest.mark.parametrize("note", ["grounding", "model-health"])
def test_a_note_that_raises_ends_the_round(agent, monkeypatch, note):
    """The two notes a guard adds below a finished reply go to the callback after the stream.
    One that raises there: the reply and the note are committed, and nothing below asks a
    model any more (the question classifier did)."""
    from vaf.core import model_health
    if note == "grounding":
        monkeypatch.setattr(agent, "_detect_ungrounded_result_claim", lambda t, res: (True, "x"))
        monkeypatch.setattr("vaf.core.agent._grounding_note", lambda lang: "HINWEIS")
        from vaf.core.config import Config
        real = Config.get
        monkeypatch.setattr(Config, "get", staticmethod(
            lambda key, default=None: 1 if key == "result_grounding_max_retries"
            else real(key, default)))
    else:
        # Stuck, with the turn's one re-run already spent.
        monkeypatch.setattr(agent, "_model_health_begin", lambda *a, **k: vars(agent).update(
            _model_health_turn=object(), _model_health_retried=True))
        monkeypatch.setattr(agent, "_model_health_score", lambda *a, **k: SimpleNamespace(
            level=model_health.HIGH_LEVEL, asks=False, chat_language="de"))
        monkeypatch.setattr(agent, "_model_health_log", lambda *a, **k: None)
        monkeypatch.setattr(model_health, "stuck_note", lambda lang: "HINWEIS")
        monkeypatch.setattr(agent, "_text_tool_calls", lambda *a, **k: [])
    log = serve(agent, monkeypatch, "api", [["Alles ist installiert."]])

    def callback(text):
        if "HINWEIS" in text:
            raise HostGone()
    with pytest.raises(HostGone):
        step(agent, callback)
    assert not [m for m in log.asides if "You decide ONE thing" in json.dumps(m)], (
        "the question classifier was asked for a host that is gone")
    assert len(log.requests) == 1
    assert agent.last_turn.stopped is True
    assert added(agent)[-1] == {"role": "assistant",
                                "content": "Alles ist installiert.\n\nHINWEIS"}


def test_a_callback_of_the_older_contract_that_raises_on_the_kept_text(agent, monkeypatch):
    """A callback whose `clear` takes no argument is handed the turn's kept answer as a chunk
    after a tool round. When THAT raises, the round it was handed for asks nothing."""
    monkeypatch.setattr("vaf.core.agent._kept_answers_text", lambda kept: "Behalten.")
    log = serve(agent, monkeypatch, "api", [["Einen Moment. ", call("c1")]])

    def callback(text):
        if text == "Behalten.":
            raise HostGone()
    callback.clear = lambda: None
    with pytest.raises(HostGone):
        step(agent, callback)
    assert len(log.requests) == 1
    assert_adjacent(added(agent))
    assert added(agent)[-1] == {"role": "assistant", "content": MARK}


def test_a_raising_callback_stops_a_workflow(agent, monkeypatch):
    """The explicit workflow lane streams a line per step: a callback that raises on it keeps
    the later steps from starting, and the model is not asked instead."""
    log = serve(agent, monkeypatch, "api", [])
    ran = []

    def workflow(user_input, stream_callback=None, route_input=None):
        for n in range(3):
            if agent._stop_due():
                return None
            ran.append(n)
            stream_callback(f"Schritt {n} ")
        return "unreached"
    monkeypatch.setattr(agent, "_try_workflow", workflow)
    with pytest.raises(HostGone):
        step(agent, Host(1))
    assert ran == [0] and log.requests == []
    assert added(agent) == [{"role": "user", "content": ASK},
                            {"role": "assistant", "content": MARK}]


@pytest.mark.parametrize("raises", [True, False])
def test_no_second_coder_starts_after_a_workflows_last_line_raised(agent, monkeypatch, tmp_path,
                                                                  raises):
    """The engine asks for a stop before each step, and nothing asks after the last one: a
    coder whose work was left incomplete was started a second time for a host whose callback
    had raised on that step's line. The real `_try_workflow`, the engine's run scripted."""
    from vaf.core.agent import Agent
    from vaf.workflows.engine import WorkflowEngine
    started, shown = [], []

    class Coder(vaf.BaseTool):
        name, description = "coding_agent", "writes code"
        parameters = {"type": "object", "properties": {}}

        def run(self, **kwargs):
            started.append(kwargs)
            return "[VAF_CODING_AGENT_STATUS: COMPLETE] done"

    def execute(self, steps, variables=None, check_stop=None):
        self.callback("success", steps[0], 1, 1)
        return SimpleNamespace(error=None, paused=False, success=True, outputs={},
                               final_output=f"Task Partially Complete\n**Full Path**: `{tmp_path}`")
    template = {"name": "Mini", "description": "", "variables": {}, "defaults": {},
                "steps": [{"tool": "coding_agent", "description": "build", "args": {"task": "x"}}]}
    # The lane shows a finished project in the machine's file manager: never from a test.
    # The agent read VAF_NONINTERACTIVE when it was built, before this test could set it.
    monkeypatch.setattr(agent, "_noninteractive", True)
    monkeypatch.setattr("vaf.core.platform.Platform.open_path",
                        staticmethod(lambda path: shown.append(path)))
    monkeypatch.setattr("vaf.tools.coder.CodingAgentTool", Coder)
    monkeypatch.setattr("vaf.workflows.templates.get_template", lambda wid: template)
    monkeypatch.setattr("vaf.workflows.background.enabled", lambda *a, **k: False)
    monkeypatch.setattr(WorkflowEngine, "execute", execute)
    monkeypatch.setattr(agent, "_extract_explicit_workflow", lambda text: ("mini", text))
    monkeypatch.setattr(agent, "_try_workflow", Agent._try_workflow.__get__(agent))
    log = serve(agent, monkeypatch, "api", [])
    host = Host(1 if raises else 0)
    if raises:
        with pytest.raises(HostGone):
            step(agent, host)
        assert started == []
    else:
        step(agent, host)
        assert len(started) == 1, "the control: the coder continues incomplete work"
    assert host.chunks and "Step 1/1" in host.chunks[0] and log.requests == []
    assert shown == []


def test_an_agent_on_no_chat_stops_from_its_callback(monkeypatch, tmp_path):
    """`vaf.stop_session` needs a stored chat; an exception out of `on_token` does not."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    agent = vaf.Agent(backend=vaf.ScriptedBackend(
        ["Eine lange Antwort, die niemand bis zum Ende liest.", "Kurz."]))
    assert getattr(agent.core, "current_session_id", None) is None
    host = Host(2)
    with pytest.raises(HostGone) as caught:
        agent.run("Erzaehl mir etwas", on_token=host)
    assert caught.value is host.raised[0]
    assert agent.last_turn.stopped is True
    assert agent.core.history[-1] == {"role": "assistant", "content": "Eine lange"}
    assert agent.run("Und kurz?") == "Kurz."
    assert agent.last_turn.stopped is False


def test_a_nested_turn_leaves_the_outer_callback(agent, monkeypatch):
    """A turn started inside a turn (a tool that asks the same engine) has a callback of its
    own; the outer one is in place again afterwards, and still ends its own turn."""
    inner = Host()

    def nested():
        assert agent.chat_step(user_input="Innen", stream_callback=inner) == "Innen fertig."
    log = serve(agent, monkeypatch, "api", [["Einen Moment. ", call("c1")], ["Innen fertig."],
                                            ["Aussen ", "weiter ", "und mehr."]])
    agent.tools[TASK].on_run = nested
    outer = Host(2)
    with pytest.raises(HostGone):
        step(agent, outer)
    assert inner.chunks == ["Innen fertig."]
    assert outer.chunks == ["Einen Moment. ", "Aussen "]
    assert len(log.requests) == 3
    assert agent.last_turn.stopped is True
    assert agent.history[-1] == {"role": "assistant", "content": "Aussen"}
    assert agent._host_stream is None


# ── the engine's notice ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lane, before, closer", [
    ("api", ["<think>erst ", "denken "], "</think>"),
    ("api", ["<redacted_reasoning>erst "], "</redacted_reasoning>"),
    ("api", ["<think>fertig</think>Text "], ""),
    ("server", [think("erst "), think("denken ")], "</think>"),
    ("library", [think("erst "), think("denken ")], "</think>"),
])
def test_the_notice_stands_outside_open_reasoning(agent, monkeypatch, lane, before, closer):
    """A Stop while the model thinks: a reader of the stream takes everything after an opener
    for reasoning, so the notice was hidden with it (and a messenger was sent nothing)."""
    serve(agent, monkeypatch, lane, [[*before, agent.press_stop, "mehr"]])
    host = Host()
    assert step(agent, host) == ("Text" if not closer else MARK)
    streamed = "".join(host.chunks)
    assert streamed.endswith(f"{closer}\n\n{MARK}")
    assert vaf.strip_think_blocks(streamed) == ("Text \n\n" if not closer else "") + MARK
    assert streamed.count(MARK) == 1


@pytest.mark.parametrize("when", ["as-the-stream-ends", "during-the-request"])
@pytest.mark.parametrize("answer", ["Hallo.", "[API Error from openai: 500]"])
def test_a_stop_around_the_second_request_of_an_empty_stream(agent, monkeypatch, when, answer):
    """The API lane asks once more, not streamed, when a stream brought nothing: as long as an
    answer takes. A Stop as the stream ends keeps that request from going out; one during it
    drops what comes back, which nobody saw: no answer, and no failed turn either."""
    rounds = [[agent.press_stop]] if when == "as-the-stream-ends" else [[]]

    def fallback():
        agent.press_stop()
        return answer
    log = serve(agent, monkeypatch, "api", rounds, fallback=fallback)
    host = Host()
    assert step(agent, host) == MARK
    assert log.fallbacks == (0 if when == "as-the-stream-ends" else 1)
    assert "".join(host.chunks).strip() == MARK
    assert agent.last_turn == vaf.TurnStatus(stopped=True)
    assert len(log.requests) == 1 and answer not in json.dumps(agent.history)


def test_an_empty_streams_second_request_still_answers(agent, monkeypatch):
    log = serve(agent, monkeypatch, "api", [[]], fallback=lambda: "Hallo zusammen.")
    host = Host()
    assert step(agent, host) == "Hallo zusammen."
    assert log.fallbacks == 1 and host.chunks == ["Hallo zusammen."]


@pytest.mark.parametrize("text, closer", [
    ("", ""), (None, ""), ("Text", ""), ("<think>a", "</think>"), ("<THINKING>a", "</think>"),
    ("<think>a</think>b", ""), ("<think>a<think>b</think>c", ""), ("a</think>b", ""),
    ("<think>a</think>b<think>c", "</think>"), ("<redacted_reasoning>a", "</redacted_reasoning>"),
    ("<redacted_reasoning>a</redacted_reasoning>b", ""),
    ("<redacted_reasoning>a<think>b</redacted_reasoning>c", ""),
    ("<think>a<redacted_reasoning>b", "</redacted_reasoning></think>"),
    ("<redacted_reasoning>a<think>b", "</redacted_reasoning>"),
])
def test_the_closer_a_text_needs(text, closer):
    """Closed with it, a text hides nothing that is written behind it."""
    assert open_reasoning_closer(text) == closer
    assert vaf.strip_think_blocks(f"{text or ''}{closer} DANACH").endswith("DANACH")


def test_a_quoted_opener_in_a_closed_redacted_block_costs_no_answer():
    """A think opener inside a closed redacted block opened nothing: closed all the same, the
    greedy reading took the answer in front of it for reasoning."""
    text = "<think>a</think>Antwort<redacted_reasoning><think>b</redacted_reasoning>"
    assert open_reasoning_closer(text) == ""
    assert vaf.strip_think_blocks(f"{text}{open_reasoning_closer(text)}\n\n{MARK}",
                                  greedy=True) == f"Antwort\n\n{MARK}"


# ── where the event lands, fuzzed ───────────────────────────────────────────────────────────

_WORDS = ["Pakete ", "werden ", "jetzt ", "installiert ", "numpy ", "Liste "]


def _draw_round(rng, n):
    """One round: texts, whole reasoning blocks and 0 to 3 calls; sometimes nothing visible."""
    items = []
    for _ in range(rng.randint(0, 3)):
        items.append(rng.choice(_WORDS) if rng.random() < 0.75 else "<think>hm</think>")
    items += [call(f"r{n}c{i}", json.dumps({"packages": [f"p{n}-{i}"]}))
              for i in range(rng.randint(0, 3))]
    return items


def _one_draw(agent, monkeypatch, rng, draw, start):
    """One turn with one event at a drawn point: a Stop (between two deltas or inside a
    tool's run) or a callback that raises on a drawn chunk. Returns the case's kind."""
    agent.history[:] = copy.deepcopy(start)
    agent._tool_exec_times = []
    tool = agent.tools[TASK]
    tool.calls, tool.on_run = [], None
    TaskQueue().clear_stop("any")
    lane = rng.choice(LANES)
    rounds = [_draw_round(rng, n) for n in range(rng.randint(1, 3))]
    kind = rng.choice(["callback", "stop-delta", "stop-tool", "none"])
    host = Host(rng.randint(1, 8) if kind == "callback" else 0, rng.random() < 0.5)
    seen = SimpleNamespace(at=None)
    log = None

    def mark():
        seen.at = (len(log.requests), len(tool.calls))
        seen.asides = len(log.asides)
    if kind == "stop-delta":
        target = rng.choice(rounds)
        target.insert(rng.randint(0, len(target)), lambda: (agent.press_stop(), mark()))
    elif kind == "stop-tool":
        nth = rng.randint(1, 4)

        def on_run():
            if len(tool.calls) == nth:
                agent.press_stop()
                mark()
        tool.on_run = on_run
    text = f"Anfrage {draw}"
    log = serve(agent, monkeypatch, lane, rounds)
    out, error = None, None
    real_call = host.__class__.__call__

    def callback(chunk):
        try:
            real_call(host, chunk)
        except HostGone:
            mark()
            raise
    try:
        out = agent.chat_step(user_input=text, raw_user_input=text, stream_callback=callback)
    except HostGone as exc:
        error = exc
    turn = added(agent, text)
    # The request is there once, and every committed call has its result.
    assert [m["content"] for m in agent.history if m["role"] == "user"].count(text) == 1
    assert_adjacent(agent.history)
    for request in log.requests:
        assert_adjacent(request)
    # The host's exception comes out exactly when it was raised, and it is the first one.
    assert error is (host.raised[0] if host.raised else None)
    assert host.late == 0
    status = agent.last_turn
    assert not status.failed
    if seen.at is None:
        assert not status.stopped, "stopped without an event"
        return "none"
    # After the event no request goes out and no tool starts. (A Stop behind the last delta of
    # the last round finds the turn finished, which ends it the same way.)
    assert (len(log.requests), len(tool.calls)) == seen.at, (seen.at, len(log.requests),
                                                             len(tool.calls))
    if kind == "callback":
        assert status.stopped or turn[-1]["role"] == "assistant"
    if status.stopped:
        assert len(log.asides) == seen.asides, "a guard or a router asked a model after it"
        # The text of the stopped round is the return and the last thing committed; without
        # one the return carries the marker (and a round that wrote nothing commits nothing).
        if out is not None and MARK not in out:
            assert turn[-1]["role"] == "assistant"
            assert out == vaf.strip_think_blocks(turn[-1]["content"])
        assert not [m for m in turn if m["role"] == "tool" and m["content"] == STOPPED_CALL_RESULT
                    and any(c.get("packages") == json.loads(a)["packages"]
                            for c in tool.calls for a in _args_of(turn, m["tool_call_id"]))], \
            "a call that ran is recorded as not run"
    return f"{kind}{'' if status.stopped else '-late'}"


def _args_of(turn, cid):
    return [c["function"]["arguments"] for m in turn for c in (m.get("tool_calls") or ())
            if c.get("id") == cid]


def mismatches(agent, monkeypatch, seed, draws):
    """(mismatches, {kind: draws}) for `draws` turns drawn from `seed`; the larger count runs
    outside the suite."""
    rng = random.Random(seed)
    start = copy.deepcopy(agent.history)
    bad, seen = [], {}
    for draw in range(draws):
        with monkeypatch.context() as patch:
            try:
                kind = _one_draw(agent, patch, rng, draw, start)
                seen[kind] = seen.get(kind, 0) + 1
            except AssertionError as exc:
                bad.append(f"seed {seed} draw {draw}: {exc}")
    TaskQueue().clear_stop("any")
    return bad, seen


@pytest.mark.parametrize("seed", [7, 41, 777])
def test_an_event_anywhere_keeps_the_invariants(agent, monkeypatch, seed):
    bad, seen = mismatches(agent, monkeypatch, seed, 200)
    assert not bad, f"{len(bad)} of 200, first: {bad[:3]}"
    assert {"callback", "stop-delta", "stop-tool", "none"} <= set(seen), seen
