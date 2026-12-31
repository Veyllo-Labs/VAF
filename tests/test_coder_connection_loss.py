# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A coder run survives a dropped connection to its model, and says honestly when it cannot.

One refused or reset connection used to end the whole run with "Error: VAF Server offline.",
although no VAF server was involved, and that sentence was all the main agent got: it told
the person nothing had been built while two finished files lay in the folder. A stream that
broke off was retried, but its counter was reset by every 200, which a provider sends before
it drops the same stream again, so that retry had no end.

The rig drives the real run() through scripted answers: no network, no model, no real wait.
"""
import json
import socket
import ssl
from types import SimpleNamespace

import pytest
import requests
from urllib3.exceptions import (MaxRetryError, NewConnectionError, ProtocolError,
                                ReadTimeoutError)

import vaf.tools.coder as coder
from fake_clock import only_on_thread
from vaf.core import agent_events
from vaf.core.connection_failure import (ADDRESS, LOST, PROXY, SILENT, TLS,
                                         connection_failure, error_chain)

KEY = "sk-rig-0123456789abcdef"
URL = "https://api.deepseek.com/v1/chat/completions"
LOCAL_URL = "http://127.0.0.1:8080/v1/chat/completions"


# A provider's own words at full length: longer than every cut, with the key it was sent, a
# line break and no full stop.
REFUSAL = f"no for {KEY}\nmaximum context length " + "and so on " * 80


class _Stop(BaseException):
    """The rig's end: raised by the first request past the script."""


def _refused(host="api.deepseek.com"):
    cause = NewConnectionError(None, f"Failed to establish a new connection to {host}")
    return requests.exceptions.ConnectionError(
        MaxRetryError(None, f"/v1/chat/completions?key={KEY}", cause))


def _broken_off():
    return requests.exceptions.ChunkedEncodingError(
        ProtocolError("Connection broken", ConnectionResetError(104, "reset by peer")))


def _bad_certificate():
    return requests.exceptions.SSLError(MaxRetryError(
        None, "/v1", ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED]")))


def _delta(finish=None, **delta):
    return {"choices": [{"delta": delta, "finish_reason": finish}]}


def _call(call_id, name, **arguments):
    return _delta(tool_calls=[{"index": 0, "id": call_id,
                               "function": {"name": name, "arguments": json.dumps(arguments)}}])


def _sse(*chunks, done=True):
    return ([("data: " + json.dumps(c)).encode() for c in chunks]
            + ([b"data: [DONE]"] if done else []))


PLAN = _sse(_call("c1", "set_todos", tasks=["Write style.css with the colours",
                                            "Write script.js with the menu"]))
WRITE = _sse(_call("c2", "write_file", path="style.css", content="body { color: black; }\n"))
READ = _sse(_call("c3", "read_file", path="index.html"))


def _dropping(*chunks, error=None):
    """An answer that starts with a 200 and breaks off after ``chunks``."""
    return (_sse(*chunks, done=False), error or _broken_off())


@pytest.fixture
def rig(monkeypatch, tmp_path):
    for var in ("VAF_USER_SCOPE_ID", "VAF_USER_ROLE", "VAF_SESSION_ID", "VAF_PARENT_CWD",
                "VAF_IN_WORKFLOW_TERMINAL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    monkeypatch.setenv("VAF_PROVIDER", "deepseek")
    monkeypatch.setenv("VAF_NO_LOCAL_INFERENCE", "1")
    import vaf.core.subagent_debug as subagent_debug
    monkeypatch.setattr(subagent_debug, "get_debug_root_dir", lambda: tmp_path / "debug")
    from vaf.core.config import Config
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, *_a, **_k: KEY))

    rec = SimpleNamespace(events=[], requests=[], waits=[], timeouts=[], script=[], opened=[],
                          url=URL, stop_in_wait=False, stopped=False, documents=0)
    monkeypatch.setattr(agent_events, "_listeners", (
        lambda e: rec.events.append(e.data) if e.type == "coder_output" else None,))

    def _get(url, *_a, **_k):
        if url == "http://127.0.0.1:8080/health":
            return SimpleNamespace(status_code=200)
        if url == "http://127.0.0.1:8080/v1/models":
            return SimpleNamespace(status_code=200, json=lambda: {"data": [{"id": "rig-model"}]})
        raise AssertionError(f"unexpected request to {url}")

    def _post(url, *_a, **k):
        assert url == rec.url, f"unexpected request to {url}"
        rec.requests.append(json.loads(json.dumps(k.get("json"))))
        rec.timeouts.append(k.get("timeout"))
        if not rec.script:
            raise _Stop()
        step = rec.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, int):
            return SimpleNamespace(status_code=step, text=REFUSAL, headers={},
                                   json=lambda: {"error": REFUSAL})
        lines, error = step if isinstance(step, tuple) else (step, None)

        def _lines():
            yield from lines
            if error is not None:
                raise error
        return SimpleNamespace(status_code=200, text="", headers={}, iter_lines=_lines)

    def _no_server(*_a, **_k):
        raise AssertionError("a model server start was attempted")

    monkeypatch.setattr(coder.requests, "get", _get)
    monkeypatch.setattr(coder.requests, "post", _post)
    import vaf.core.backend as backend
    monkeypatch.setattr(backend.ServerManager, "start_server", _no_server)
    monkeypatch.setattr(backend.ServerManager, "ensure_server_exists", _no_server)
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "open_path", lambda p: rec.opened.append(p) or False)

    def _document(self, *_a, **_k):
        rec.documents += 1
        return ""
    monkeypatch.setattr(coder.CodingAgentTool, "_run_document_phase", _document)

    def _wait(seconds, stopped):
        rec.waits.append(seconds)
        rec.stopped = rec.stop_in_wait
        return stopped()
    monkeypatch.setattr(coder, "_wait_unless_stopped", _wait)
    from vaf.core.task_queue import TaskQueue
    monkeypatch.setattr(TaskQueue, "should_stop", lambda self, _sid: rec.stopped)

    rec.debug = tmp_path / "debug"
    rec.project = tmp_path / "proj"
    rec.project.mkdir()
    (rec.project / "index.html").write_text("<p>hi</p>\n", encoding="utf-8")   # edit mode

    def run(*script, session="rig-chat", **kwargs):
        import contextvars
        from vaf.core.subagent_ipc import set_current_session_id
        rec.script = list(script)

        def go():
            set_current_session_id(session)
            return coder.CodingAgentTool().run(
                task="Add a style and a menu to index.html", project_path=str(rec.project),
                **kwargs)
        return contextvars.copy_context().run(go)

    def logged(kind):
        lines = [json.loads(line) for path in rec.debug.rglob("events.jsonl")
                 for line in path.read_text(encoding="utf-8").splitlines()]
        return [e for e in lines if e["kind"] == kind]

    rec.run, rec.logged = run, logged
    rec.kinds = lambda kind: [e for e in rec.events if e.get("kind") == kind]
    return rec


def _shown_by_a_workflow(out):
    """What a workflow shows of a failed step."""
    from vaf.workflows.engine import _step_failure_reason
    return _step_failure_reason(out)


def _roles(request):
    return [(m["role"], (m.get("content") or "")[:80]) for m in request["messages"]]


# ── 1. Survived ───────────────────────────────────────────────────────────────────────────

def test_a_refused_connect_is_tried_again_with_the_same_request(rig):
    """MUTATION: drop the `continue` lane (`_wait = None`) - red. MUTATION: append any message
    to `history` before the retry - red (the two requests differ)."""
    with pytest.raises(_Stop):
        rig.run(_refused(), PLAN)
    assert rig.waits == [3.0]
    assert len(rig.requests) == 3
    assert rig.requests[0] == rig.requests[1]
    # The connect is bounded; the read keeps its five minutes.
    assert rig.timeouts[0] == (20.0, 300)


def test_the_wait_is_shown_in_plain_words(rig):
    """MUTATION: drop the set_action or the line - red. MUTATION: quote the exception - red."""
    with pytest.raises(_Stop):
        rig.run(_refused(), PLAN)
    actions = [e["action"] for e in rig.kinds("action")]
    assert "No connection to DeepSeek - next try in 3s (1 of 4)" in actions
    said = [e["line"] for e in rig.kinds("line") if "was lost" in e["line"]]
    assert len(said) == 1 and "Trying again in 3s" in said[0]
    assert KEY not in json.dumps(rig.events)
    # The log says what kind it was. MUTATION: pass it as `kind=`, a name the logger's own
    # parameter has - red (no event at all).
    (event,) = rig.logged("llm_connection_error")
    assert (event["failure"], event["error"], event["mid_stream"]) == (
        LOST, "ConnectionError", False)
    assert KEY not in json.dumps(event)


def test_a_stream_that_breaks_off_leaves_nothing_behind(rig):
    """Half of a write_file call arrived: no file, no message, and the same request again.
    MUTATION: append `msg` or a note to the history in the except branch - red. MUTATION: drop
    the emptied partial line at the drop - red."""
    half = _delta(tool_calls=[{"index": 0, "id": "c2", "function": {
        "name": "write_file", "arguments": '{"path": "style.css", "content": "body {'}}])
    with pytest.raises(_Stop):
        rig.run(PLAN, _dropping(_delta(content="I will wri"), half), WRITE)
    assert len(rig.requests) == 4
    assert rig.requests[1] == rig.requests[2]
    after = _roles(rig.requests[3])
    assert not any("I will wri" in text for _role, text in after)
    assert sum(role == "tool" for role, _t in after) == 1, after
    assert (rig.project / "style.css").read_text(encoding="utf-8") == "body { color: black; }\n"
    # The half line does not stay on the screen while the run waits: it is emptied before the
    # wait is announced.
    shown = [e.get("text", e.get("action", "")) for e in rig.events
             if e.get("kind") in ("partial", "action")]
    half_line = shown.index("I will wri")
    announced = next(i for i, text in enumerate(shown) if text.startswith("No connection to"))
    assert "" in shown[half_line:announced]


def test_the_waits_grow_and_the_count_starts_again_after_an_answer(rig):
    """MUTATION: drop the reset after a whole answer - red (the third outage gets 24 s and
    then the end)."""
    with pytest.raises(_Stop):
        rig.run(_refused(), _refused(), _refused(), PLAN,
                _broken_off(), _refused(), WRITE,
                _refused(), READ)
    assert rig.waits == [3.0, 6.0, 12.0, 3.0, 6.0, 3.0]


def test_a_stream_that_always_breaks_off_comes_to_an_end(rig):
    """Every try gets its 200 first. MUTATION: reset the count at the 200 - red (it asks
    until the script runs out)."""
    out = rig.run(PLAN, *[_dropping(_delta(content="Let me"))] * 9)
    assert rig.waits == [3.0, 6.0, 12.0, 24.0]
    assert len(rig.requests) == 6
    assert out.startswith("Error: DeepSeek could not be reached: the connection failed 5 times")


def test_a_drop_after_a_long_stream_is_not_taken_for_an_idle_model(rig, monkeypatch):
    """The idle watchdog counts from the last answer, and a stream may take minutes.
    MUTATION: drop `loop.record_activity()` before the retry - red."""
    loops = []
    real = coder.AgenticLoop.__init__

    def _init(self, *a, **k):
        real(self, *a, **k)
        loops.append(self)
    monkeypatch.setattr(coder.AgenticLoop, "__init__", _init)
    error = _broken_off()

    def _slow_lines():
        loops[0].last_activity -= 400
        yield from _sse(_delta(content="x"), done=False)
        raise error
    post = coder.requests.post

    def _post(url, *a, **k):
        answer = post(url, *a, **k)
        if len(rig.requests) == 2:
            answer.iter_lines = _slow_lines
        return answer
    monkeypatch.setattr(coder.requests, "post", _post)
    with pytest.raises(_Stop):
        rig.run(PLAN, READ, WRITE)
    assert len(rig.requests) == 4


def test_a_failed_try_is_no_loop_of_the_task(rig):
    """A task may take 15 loops before it counts as stuck; an outage must not use them up.
    MUTATION: count every pass of the loop - red (the log's loops and the panel's)."""
    with pytest.raises(_Stop):
        rig.run(_refused(), _refused(), PLAN)
    sent = [e["line"] for e in rig.kinds("line") if "Sending LLM request" in e["line"]]
    assert [line.split("(Loop ")[1].split(",")[0] for line in sent] == ["1", "1", "1", "2"]
    assert [e["loop"] for e in rig.kinds("loop")] == [1, 2]


def test_the_connection_is_reported_back_once(rig):
    """MUTATION: drop the line - red. MUTATION: say it after every answer - red."""
    with pytest.raises(_Stop):
        rig.run(PLAN, _refused(), _refused(), READ, WRITE)
    said = [e["line"] for e in rig.kinds("line") if "is back" in e["line"]]
    assert len(said) == 1 and said[0].endswith("The connection to DeepSeek is back.")


def test_a_drop_after_the_finish_reason_ends_the_answer(rig):
    """The reply was cut at the length limit, so the run saved the partial file and told the
    model; then the connection broke before [DONE]. Asked again, both would happen twice.
    MUTATION: re-raise in `_stream_lines` without asking `answer_complete` - red."""
    cut = _delta(tool_calls=[{"index": 0, "id": "c2", "function": {
        "name": "write_file",
        "arguments": '{"path": "style.css", "content": "' + "a{} " * 40}}])
    with pytest.raises(_Stop):
        rig.run(PLAN, _dropping(cut, _delta(finish="length")), READ)
    assert rig.waits == []
    notes = [t for _r, t in _roles(rig.requests[2]) if "RESPONSE TRUNCATED" in t]
    assert len(notes) == 1, _roles(rig.requests[2])


# ── 2. Given up ───────────────────────────────────────────────────────────────────────────

def test_the_end_names_the_provider_the_files_and_the_open_tasks(rig):
    """MUTATION: return the bare report instead of `_unfinished(...)` - red. MUTATION: quote
    the exception in `_model_failure_report` - red (the key in the address)."""
    from vaf.core.context import tool_result_is_error
    out = rig.run(PLAN, WRITE, *[_refused()] * 5)
    assert rig.waits == [3.0, 6.0, 12.0, 24.0]
    assert out.startswith(
        "Error: DeepSeek could not be reached: the connection failed 5 times in a row. "
        "The job is not finished, but 1 file was written and kept.\n")
    assert "style.css" in out and str(rig.project) in out
    assert "0/2 tasks completed" in out
    assert "- Write style.css with the colours" in out and "- Write script.js with the menu" in out
    assert "resume=true" in out
    assert "offline" not in out.lower() and KEY not in out and "MaxRetryError" not in out
    # Every lane still reads it as a failed call.
    assert tool_result_is_error(out) and tool_result_is_error(out, content_carrying=True)
    assert "1 file was written and kept." in _shown_by_a_workflow(out)
    # A workflow would start the coder again at once on these words (Agent._try_workflow).
    assert "Task Partially Complete" not in out


def test_giving_up_leaves_the_folder_and_the_plan_as_they_are(rig):
    """No commit, no README, no folder opened: the work stays uncommitted and the plan can be
    continued. MUTATION: leave through the common end (`break`) - red."""
    from vaf.core.git_runner import run_project_git
    from vaf.tools.coder import TaskManager
    rig.run(PLAN, WRITE, *[_refused()] * 5)
    status = run_project_git(["status", "--porcelain"], cwd=str(rig.project),
                             expect_folder=str(rig.project)).stdout
    assert "?? style.css" in status
    assert rig.documents == 0 and rig.opened == []
    assert TaskManager.stored_unfinished_plan(str(rig.project))


def test_nothing_written_is_said_too(rig):
    """The person's own index.html and the plan store under .vaf are no files of the run.
    MUTATION: list `_rescue_edited_outcome(...)` instead of the recorded files - red."""
    out = rig.run(*[_refused()] * 5)
    assert out.startswith("Error: DeepSeek could not be reached")
    assert "wrote no file in this run." in out and "kept" not in out
    assert "index.html" not in out and "tasks.json" not in out
    assert "resume=true" in out


def test_a_swallowed_connect_ends_within_the_time_budget(rig, monkeypatch):
    """A network that swallows every packet costs the connect timeout per try.
    MUTATION: do not count the failed connects (`_spent +=`) - red (four waits). MUTATION:
    give every connect the full 20 seconds - red (101 seconds)."""
    now = [1000.0]
    clock = SimpleNamespace(**{n: getattr(coder.time, n) for n in dir(coder.time)
                               if not n.startswith("_")})
    clock.monotonic = lambda: now[0]
    monkeypatch.setattr(coder, "time", clock)
    post = coder.requests.post

    def _slow(url, *a, **k):
        now[0] += k["timeout"][0]
        return post(url, *a, **k)
    monkeypatch.setattr(coder.requests, "post", _slow)
    out = rig.run(*[requests.exceptions.ConnectTimeout("timed out")] * 9)
    assert rig.waits == [3.0, 6.0, 12.0]
    assert "the connection failed 4 times in a row" in out
    assert [t[0] for t in rig.timeouts] == [20.0, 20.0, 20.0, 9.0]
    assert now[0] - 1000.0 + sum(rig.waits) == coder._RECONNECT_BUDGET


def test_the_budget_leaves_a_second_for_the_connect():
    """MUTATION: drop the `+ 1.0` - red (a connect timeout of 0 is an error in urllib3)."""
    assert coder._reconnect_wait(0, 86.0) == 3.0 and coder._reconnect_wait(0, 86.5) is None
    assert coder._reconnect_wait(4, 0.0) is None
    assert coder._model_timeout(20.0, 0.0) == (20.0, 300)
    assert coder._model_timeout(20.0, 89.0) == (1.0, 300)
    assert coder._model_timeout(120.0, 0.0) == (120.0, 300)      # the first connect is the setting's


@pytest.mark.parametrize("error, said", [
    (_bad_certificate(), "There is no secure connection to DeepSeek."),
    (requests.exceptions.ProxyError("Tunnel connection failed: 407 user:secret@proxy"),
     "DeepSeek could not be reached through the proxy."),
    (requests.exceptions.InvalidURL(f"no host in https://?key={KEY}"),
     "The address set for DeepSeek is not valid"),
    (requests.exceptions.ReadTimeout("read timeout=300"), "sent nothing for 300 seconds"),
], ids=["certificate", "proxy", "address", "silence"])
def test_what_waiting_cannot_cure_is_not_tried_again(rig, error, said):
    """MUTATION: retry on every requests ConnectionError - red (certificate and proxy).
    MUTATION: put 180 back into the silence text - red."""
    out = rig.run(PLAN, WRITE, error)
    assert rig.waits == [] and len(rig.requests) == 3
    shown = _shown_by_a_workflow(out)
    assert out.startswith("Error: ") and said in shown
    assert "The job is not finished, but 1 file was written and kept." in shown
    assert "style.css" in out and KEY not in out and "secret" not in out


def _ends_like_a_refusal(out, cause, step):
    """The cause with the provider's name and the kept files come first, then what to do, then
    the provider's words in quotes, so they run into no sentence of ours."""
    assert out.startswith(
        f"Error: {cause} The job is not finished, but 1 file was written and kept.\n")
    assert "1 file was written and kept." in _shown_by_a_workflow(out)
    assert step in out and KEY not in out and "style.css" in out and "resume=true" in out


@pytest.mark.parametrize("status, cause, step", [
    (401, "DeepSeek refused the API key (HTTP 401).",
     "Check the key under Settings > General > API Keys."),
    (403, "DeepSeek refused access with this API key (HTTP 403).",
     "Check the key under Settings > General > API Keys"),
    (402, "DeepSeek refused the request (HTTP 402).",
     "Check the balance of your account at DeepSeek. DeepSeek said:"),
    (404, "DeepSeek refused the request (HTTP 404).",
     "Check the chosen model under Settings > AI & Model. DeepSeek said:"),
    (413, "DeepSeek refused the request (HTTP 413).",
     "The request was too large. Continuing the job starts with a short history."),
    (422, "DeepSeek refused the request (HTTP 422).", "DeepSeek said:"),
    (503, "DeepSeek has a problem of its own (HTTP 503).",
     "This is usually temporary. Try again later."),
])
def test_a_refusal_is_not_tried_again_and_says_what_to_do(rig, status, cause, step):
    """MUTATION: put the provider's words before the kept files - red. MUTATION: leave out the
    step for any status that has one - red."""
    out = rig.run(PLAN, WRITE, status)
    assert rig.waits == [] and len(rig.requests) == 3
    _ends_like_a_refusal(out, cause, step)
    assert 'DeepSeek said: "no for [API key] maximum context length and so on' in out


def test_a_request_refused_after_every_compression_ends_the_same_way(rig, monkeypatch):
    """MUTATION: the old one-sentence report in front - red."""
    monkeypatch.setattr(coder.time, "sleep", only_on_thread(lambda _s: None))
    out = rig.run(PLAN, WRITE, 400, 400, 400, 400)
    _ends_like_a_refusal(out, "DeepSeek rejected the request 4 times (HTTP 400).",
                         "Compressing the history did not help")
    assert "DeepSeek said: \"{'error': 'no for" in out


def test_a_request_limit_past_its_budget_ends_the_same_way(rig, monkeypatch):
    """MUTATION: call it "the provider" again - red."""
    monkeypatch.setattr(coder, "coder_rate_limit_wait", lambda *_a: 1000.0)
    out = rig.run(PLAN, WRITE, 429)
    _ends_like_a_refusal(out, "DeepSeek's request limit is reached (HTTP 429).",
                         "This is temporary: try again later. DeepSeek said: \"no for")


def test_a_window_that_stays_closed_ends_the_same_way(rig, monkeypatch):
    """MUTATION: call it "the provider" again - red."""
    import vaf.core.rate_limit_gate as rl
    real = rl.send_gated

    def _gated(gate, request_fn, **k):
        if len(rig.requests) == 2:
            raise rl.RateLimitHeld(120.0, "DeepSeek")
        return real(gate, request_fn, **k)
    monkeypatch.setattr(rl, "send_gated", _gated)
    out = rig.run(PLAN, WRITE)
    _ends_like_a_refusal(out, "DeepSeek's request limit is reached for another 120s.",
                         "This is temporary: try again later.")


@pytest.mark.parametrize("provider", ["anthropic", "google", "openrouter", "local"])
def test_every_ending_fits_the_first_200_characters(provider, tmp_path):
    """With the longest names VAF has, and with files of earlier runs, whose sentence is the
    longest. MUTATION: put the detail before the kept files - red."""
    from vaf.core.provider_registry import provider_label_line
    local = provider == "local"
    who = "the local model" if local else provider_label_line(provider)
    ends = [coder._model_failure(who, kind, 4, local) for kind in (LOST, SILENT, TLS, PROXY, ADDRESS)]
    ends += [coder._http_refusal(who, status, REFUSAL, local) for status in (401, 403, 404, 500)]
    (tmp_path / "a.py").write_text("x", encoding="utf-8")
    plan = SimpleNamespace(failed_tasks=lambda: [], todos=[
        {"task": "t", "status": "pending", "files_created": ["a.py"]}])
    for cause, detail in ends:
        assert cause.startswith("Error: ") and cause.endswith(".")
        for files, said in ((["a.py"], "1 file was written and kept."),
                            ([], "1 file of earlier runs was kept in the folder.")):
            out = coder._unfinished_outcome(cause, detail, files, str(tmp_path), plan)
            assert said in _shown_by_a_workflow(out), (cause, len(cause))


def test_silence_in_the_middle_of_a_stream_is_silence(rig):
    """requests raises a ConnectionError for it, not a Timeout.
    MUTATION: drop the ReadTimeoutError check of `connection_failure` - red."""
    quiet = requests.exceptions.ConnectionError(ReadTimeoutError(None, None, "Read timed out."))
    out = rig.run(PLAN, _dropping(_delta(content="Let"), error=quiet))
    assert rig.waits == []
    assert out.startswith("Error: DeepSeek sent nothing for 300 seconds")


def test_an_error_of_another_kind_is_not_called_a_connection(rig):
    """It may be our own fault: nobody is blamed, and the exception stays in the log.
    MUTATION: quote the exception's class - red."""
    out = rig.run(PLAN, _dropping(_delta(content="x"), error=KeyError(KEY)))
    assert rig.waits == []
    assert out.startswith("Error: Something went wrong while VAF read the answer of DeepSeek. "
                          "The job is not finished.")
    assert KEY not in out and "KeyError" not in out
    (event,) = rig.logged("llm_stream_error")
    assert event["error"] == "KeyError" and event["failure"] == ""
    assert KEY not in json.dumps(event)


# ── 2a. The files of an unfinished run ────────────────────────────────────────────────────

def test_a_continued_job_that_wrote_nothing_names_the_files_of_earlier_runs(rig):
    """MUTATION: say only that nothing was written - red."""
    rig.run(PLAN, WRITE, 503)
    out = rig.run(503, resume=True)
    assert "1 file of earlier runs was kept in the folder." in _shown_by_a_workflow(out)
    assert "wrote no file in this run." in out


def test_a_stored_plan_counts_only_files_inside_the_folder(tmp_path):
    """The plan lies in the project, so a project somebody else made can name any path.
    MUTATION: count the recorded names as they stand - red (absolute, upward and linked).
    MUTATION: drop the check for a list - red."""
    import os
    project = tmp_path / "proj"
    project.mkdir()
    for path in (tmp_path / "outside.txt", project / "in.py", project / "abs.py"):
        path.write_text("x", encoding="utf-8")
    names = ["in.py", str(project / "abs.py"), "sub/../in.py",
             str(tmp_path / "outside.txt"), "../outside.txt", "a/../../outside.txt",
             "../proj2/x", "bad\x00name", 7]
    try:
        os.symlink(tmp_path / "outside.txt", project / "link.txt")
        names.append("link.txt")
    except OSError:                       # Windows without the right to make links
        pass
    plan = SimpleNamespace(failed_tasks=lambda: [], todos=[
        {"task": "t", "status": "pending", "files_created": names},
        {"task": "u", "status": "pending", "files_created": 5}])
    out = coder._unfinished_outcome("Error: x.", "", [], str(project), plan)
    assert "but 2 files of earlier runs were kept" in out
    outside = SimpleNamespace(failed_tasks=lambda: [], todos=[
        {"task": "t", "status": "pending", "files_created": names[3:]}])
    out = coder._unfinished_outcome("Error: x.", "", [], str(project), outside)
    assert "earlier runs" not in out


def test_a_plan_that_names_the_real_folder_counts_behind_a_link(tmp_path):
    """MUTATION: ask only the folder's name as given - red."""
    import os
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.py").write_text("x", encoding="utf-8")
    try:
        os.symlink(real, tmp_path / "link", target_is_directory=True)
    except OSError:
        pytest.skip("no right to make links here")
    plan = SimpleNamespace(todos=[{"files_created": [str(real.resolve() / "a.py")]}])
    assert len(coder._stored_plan_files(plan, str(tmp_path / "link"))) == 1


def test_a_link_neither_doubles_a_file_nor_moves_it(rig):
    """The file tools read `..` as text: `alias/../result.py` lands in `result.py`, although
    the file system would follow `alias` first and mean `src/result.py`.
    MUTATION: resolve the name before reading `..` - red (src/result.py). MUTATION: compare
    the files by name only - red (deep.py twice)."""
    import os
    (rig.project / "src" / "nested").mkdir(parents=True)
    (rig.project / "src" / "result.py").write_text("old = 1\n", encoding="utf-8")
    try:
        os.symlink(rig.project / "src" / "nested", rig.project / "alias", target_is_directory=True)
    except OSError:
        pytest.skip("no right to make links here")
    code = "print('hello world')\n"
    out = rig.run(PLAN,
                  _sse(_call("c2", "write_file", path="alias/../result.py", content=code)),
                  _sse(_call("c3", "write_file", path="alias/deep.py", content=code)),
                  _sse(_call("c4", "write_file", path="src/nested/deep.py", content=code + "x = 1\n")),
                  503)
    assert (rig.project / "result.py").read_text(encoding="utf-8") == code
    assert (rig.project / "src" / "result.py").read_text(encoding="utf-8") == "old = 1\n"
    listed = [line.split(" (")[0].split(" ", 2)[2] for line in out.splitlines() if " bytes) " in line]
    assert listed == ["result.py", os.path.join("alias", "deep.py")], out


def test_the_providers_words_are_plain_and_short():
    """MUTATION: drop terminal_text - red. MUTATION: drop the cut - red."""
    said = coder._provider_said("DeepSeek", "bad\nkey\u2028 x\x1b[31mred\u202e")
    assert said == ' DeepSeek said: "bad key xred"'
    long = coder._provider_said("DeepSeek", "start " + "x" * 5000 + " end")
    assert len(long) < coder._PROVIDER_WORDS_SHOWN + 40
    assert "start xx" in long and long.endswith('x end"')
    assert coder._provider_said("DeepSeek", None) == "" == coder._provider_said("DeepSeek", " \n")


def test_the_file_list_is_short_and_tells_equal_names_apart(tmp_path):
    """MUTATION: drop the limit - red. MUTATION: name a file by its last part only - red.
    MUTATION: count the spellings instead of the files - red."""
    names = ["index.html", "docs/index.html"] + [f"src/part{i}.js" for i in range(12)]
    for name in names:
        path = tmp_path.joinpath(*name.split("/"))
        path.parent.mkdir(exist_ok=True)
        path.write_text("x", encoding="utf-8")
    spellings = names + ["./index.html", str(tmp_path / "docs" / ".." / "index.html"),
                         str(tmp_path / "index.html"), "gone.css"]
    plan = SimpleNamespace(todos=[{"task": "t", "status": "pending"}], failed_tasks=lambda: [])
    out = coder._unfinished_outcome("Error: x.", "", spellings, str(tmp_path), plan, "CALL")
    assert "but 14 files were written and kept." in out
    listed = [line for line in out.splitlines() if " bytes) " in line]
    assert len(listed) == coder._UNFINISHED_FILES_SHOWN and "- ... and 4 more" in out
    import os
    assert " index.html (" in listed[0] and f" {os.path.join('docs', 'index.html')} (" in listed[1]
    assert out.endswith("`CALL`\n</for_model>")


def test_one_windows_file_has_one_key():
    """MUTATION: drop normcase - red. MUTATION: drop normpath - red."""
    import ntpath
    import posixpath
    keys = {coder._file_key(p, ntpath) for p in (
        r"C:\Site\style.css", "C:/Site/style.css", r"c:\site\.\STYLE.css", r"C:\Site\x\..\style.css")}
    assert len(keys) == 1
    assert coder._file_key("/p/A.css", posixpath) != coder._file_key("/p/a.css", posixpath)


# ── 3. Stop ───────────────────────────────────────────────────────────────────────────────

def test_a_stop_during_the_wait_ends_the_run_without_another_request(rig):
    """MUTATION: ask the model for the README after such a stop - red. MUTATION: drop the
    stop check at the loop's start - red (another request)."""
    rig.stop_in_wait = True
    out = rig.run(PLAN, _refused(), READ)
    assert len(rig.requests) == 2 and rig.waits == [3.0]
    assert rig.documents == 0
    assert not out.startswith("Error:")


def test_the_wait_asks_for_a_stop_four_times_a_second():
    """MUTATION: sleep the whole wait at once - red."""
    now, slept = [0.0], []

    def _sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    def _wait(seconds, stopped):
        return coder._wait_unless_stopped(seconds, stopped, sleep=_sleep, clock=lambda: now[0])
    assert _wait(24.0, lambda: now[0] >= 1.0) is True
    assert now[0] == 1.0 and max(slept) <= 0.25
    now[0] = 0.0
    assert _wait(3.0, lambda: False) is False
    assert now[0] == 3.0
    slept.clear()
    assert _wait(3.0, lambda: True) is True and slept == []


# ── 4. The local server ───────────────────────────────────────────────────────────────────

def test_a_local_server_that_is_gone_is_said_at_once(rig, monkeypatch):
    """No wait, no server start. MUTATION: drop the `_is_api_mode or stream_response` half of
    the condition - red."""
    monkeypatch.setenv("VAF_PROVIDER", "local")
    rig.url = LOCAL_URL
    out = rig.run(PLAN, WRITE, _refused("127.0.0.1"))
    assert rig.waits == [] and rig.timeouts[0] == 300
    assert out.startswith("Error: The local model is not running. The job is not finished, but")
    assert "1 file was written" in out and "offline" not in out.lower() and "8080" not in out
    assert "VAF starts it with the next chat message." in out and "`vaf restart`" in out


def test_a_local_stream_that_breaks_off_is_tried_again(rig, monkeypatch):
    monkeypatch.setenv("VAF_PROVIDER", "local")
    rig.url = LOCAL_URL
    out = rig.run(PLAN, _dropping(_delta(content="Let")), _refused("127.0.0.1"))
    assert rig.waits == [3.0]
    assert out.startswith("Error: The local model is not running.")


# ── 5. The kinds ──────────────────────────────────────────────────────────────────────────

def _caused(outer, cause):
    outer.__cause__ = cause
    return outer


@pytest.mark.parametrize("error, kind", [
    (_refused(), LOST),
    (_broken_off(), LOST),
    (requests.exceptions.ConnectTimeout("t"), LOST),
    (requests.exceptions.ConnectionError(MaxRetryError(None, "/", NewConnectionError(
        None, "resolve"))), LOST),
    (ConnectionResetError(104, "reset"), LOST),
    (requests.exceptions.SSLError(ssl.SSLEOFError(8, "EOF occurred")), LOST),
    (requests.exceptions.SSLError(ssl.SSLError(1, "[SSL: UNEXPECTED_EOF_WHILE_READING]")), LOST),
    (_caused(requests.exceptions.ConnectionError("x"), socket.gaierror(-3, "try again")), LOST),
    (_bad_certificate(), TLS),
    (requests.exceptions.SSLError("wrong version number"), TLS),
    (requests.exceptions.ProxyError(MaxRetryError(None, "/", OSError("407"))), PROXY),
    (requests.exceptions.InvalidURL("x"), ADDRESS),
    (requests.exceptions.MissingSchema("x"), ADDRESS),
    (requests.exceptions.ReadTimeout("x"), SILENT),
    (requests.exceptions.ConnectionError(ReadTimeoutError(None, None, "x")), SILENT),
    (requests.exceptions.JSONDecodeError("x", "doc", 0), ""),
    (requests.exceptions.ContentDecodingError("x"), ""),
    (KeyError("ConnectionResetError"), ""),
    (RuntimeError("Connection reset"), ""),
])
def test_the_kind_is_read_from_the_exception_not_from_its_words(error, kind):
    """MUTATION: answer LOST for every SSLError - red; TLS for every SSLError - red."""
    assert connection_failure(error) == kind


@pytest.fixture
def one_answer():
    """A loopback server that reads one request and answers it with the given bytes, then
    closes, or first keeps quiet for ``hold`` seconds."""
    import threading
    listeners, threads = [], []

    def serve(answer=b"", hold=0.0):
        listener = socket.create_server(("127.0.0.1", 0))
        listener.settimeout(10)
        listeners.append(listener)

        def go():
            try:
                conn, _peer = listener.accept()
                with conn:
                    conn.settimeout(10)
                    conn.recv(65536)
                    if answer:
                        conn.sendall(answer)
                    done.wait(hold)
            except OSError:
                pass
        thread = threading.Thread(target=go, daemon=True)
        threads.append(thread)
        thread.start()
        return f"127.0.0.1:{listener.getsockname()[1]}"
    done = threading.Event()
    yield serve
    done.set()
    for listener in listeners:
        listener.close()
    for thread in threads:
        thread.join(5)


_CHUNKED = (b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n")


def test_the_kinds_of_real_connections(one_answer):
    """What requests really raises, on loopback: the hand-built exceptions above stand for
    these. MUTATION: drop ChunkedEncodingError from `connection_failure` - red."""
    session = requests.Session()
    session.trust_env = False            # no proxy from the environment

    def kind(url, timeout=5):
        with pytest.raises(requests.exceptions.RequestException) as failed:
            list(session.post(url, json={}, timeout=timeout, stream=True).iter_lines())
        return connection_failure(failed.value)

    with socket.create_server(("127.0.0.1", 0)) as probe:
        closed = probe.getsockname()[1]
    assert kind(f"http://127.0.0.1:{closed}/v1") == LOST
    assert kind(f"http://{one_answer()}/v1") == LOST                    # closed, no answer
    cut = _CHUNKED + b"8\r\ndata: {}\r\n"
    assert kind(f"http://{one_answer(cut)}/v1") == LOST                 # cut in the stream
    assert kind(f"http://{one_answer(cut, hold=30)}/v1", timeout=0.3) == SILENT
    assert kind(f"http://{one_answer(hold=30)}/v1", timeout=0.3) == SILENT
    plain = b"HTTP/1.1 400 Bad Request\r\n\r\n"
    assert kind(f"https://{one_answer(plain)}/v1") == TLS               # no TLS on that port
    assert kind("https://") == ADDRESS


def test_a_destination_the_policy_refuses_is_not_waited_for():
    from vaf.network.egress import EgressRefused
    assert connection_failure(EgressRefused("not allowed")) == ADDRESS


def test_the_chain_ends_on_a_circle_and_ignores_text():
    a, b = ValueError("a"), ValueError("b")
    a.__cause__, b.__context__ = b, a
    a.reason = "a text"
    assert error_chain(a) == [a, b]


# ── What a person reads of a run's end ────────────────────────────────────────────────────

def _done(i):
    return _sse(_call(f"d{i}", "task_done", summary="done"))


def test_a_person_reads_the_finished_run_without_the_notes_for_the_model(rig):
    """The real answers of whole runs. MUTATIONS: write the continuation call without
    `for_model`; keep the status tag in `person_text`."""
    from vaf.core.terminal_text import person_text
    from vaf.core.tool_dispatch import tool_call_failed
    out = rig.run(PLAN, WRITE, _done(1),
                  _sse(_call("c4", "write_file", path="script.js", content="let a = 1;\n")),
                  *[_done(i) for i in range(2, 12)])
    assert out.startswith("[VAF_CODING_AGENT_STATUS: COMPLETE]") and "coding_agent(" in out
    assert not tool_call_failed(None, out, content_carrying=True)
    shown = person_text(out)
    assert shown.startswith("### ✅ Task Completed")
    for fact in (str(rig.project), "Files (2)", "style.css", "script.js", "2/2 tasks completed"):
        assert fact in shown, fact
    for note in ("STATUS:", "coding_agent(", "for_model", "[link=", "To continue"):
        assert note not in shown, note


def test_a_person_reads_the_failed_run_without_the_notes_for_the_model(rig, monkeypatch):
    """A run that ends without a file. MUTATION: write the retry call without `for_model`."""
    from vaf.core.terminal_text import person_text
    from vaf.core.tool_dispatch import tool_call_failed
    monkeypatch.setattr(coder, "_rescue_edited_outcome", lambda *a, **k: [])
    out = rig.run(PLAN, *[_done(i) for i in range(1, 40)])
    assert out.startswith("[VAF_CODING_AGENT_STATUS: FAILED]") and "coding_agent(" in out
    assert tool_call_failed(None, out, content_carrying=True)
    shown = person_text(out)
    assert shown.startswith("### ❌ Task Failed") and "No files were created" in shown
    assert "coding_agent(" not in shown and "STATUS:" not in shown
