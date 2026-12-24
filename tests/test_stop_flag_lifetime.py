# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A stop lives only while its chat runs (vaf/core/task_queue.py, `TaskQueue.stop_chat`).

MEASURED BEFORE THE FIX, with the real queue and the facade on a scripted model:
`stop_session` armed the chat's stop flag whether or not anything of the chat ran, and
nothing took an unconsumed flag away. A Stop pressed after the answer had finished (or one
that only dropped waiting messages) stopped the person's NEXT message at once, in the runner
at its start check and in the facade at the first loop top. A stop during the runner's
correction pass was swallowed by the guard's broad handler: no stop notice, flag left armed.
Where a stopped turn is stored: tests/test_stopped_turn_is_stored.py.

The real-runner tests run `run_headless_agent` over a real `TaskQueue` (the loop harness of
tests/test_runner_turn_binding.py with its `queue=` variant); only the model is scripted.

MUTATIONS, each turns the named tests red:
- `stop_chat` arms unconditionally -> test_a_stop_with_nothing_running_arms_nothing,
  test_a_stop_of_only_queued_work_does_not_stop_the_next_message,
  test_a_late_stop_leaves_the_next_run_alone, the sequence fuzz;
- `stop_session` back to `request_stop` + drop ->
  test_a_stop_of_only_queued_work_does_not_stop_the_next_message;
- `_running_locked` ignores `_session_inflight` -> test_a_stop_during_dequeue_still_stops_that_turn;
- the drop and the arm in two lock holds -> test_stop_and_dequeue_never_lose_a_turn;
- no disarm in `task_done` -> test_a_stop_after_the_last_check_dies_with_the_task,
  test_a_stop_armed_during_a_failed_load_does_not_reach_the_next_message;
- no notice for a correction stopped outside its stream ->
  test_a_stop_in_the_correction_pass_ends_with_the_notice[in-a-tool];
- the correction's end only when it streamed, no end after another exception, or a second one ->
  test_the_correction_pass_ends_exactly_once;
- no `_turn_running_self` on `chat_step` and no `run()` registration ->
  test_a_stop_pressed_while_run_is_going_still_stops;
- no `run()` registration -> test_a_stop_while_the_first_run_builds_the_engine_is_kept;
- any single `_disarm_if_idle_locked` call site removed -> the sequence fuzz names the op
  (the stale reap: test_a_dead_workers_task_takes_its_stop_along).
"""
import os
import random
import threading
import time

import pytest

import vaf
from vaf.core.platform import Platform
from vaf.core.task_queue import TaskQueue

from interrupts import interrupted_at
from test_runner_turn_binding import (  # noqa: F401 - world is a fixture
    OWNER,
    OWNER_SESSION,
    _heard,
    _Provider,
    _run_loop,
    world,
)

STOP_MARKER = "[Generation stopped by user]"
STOP_NOTICE = "*[Generation stopped]*"


@pytest.fixture
def tq(monkeypatch):
    """A fresh queue singleton of this test's own; the process's own comes back afterwards.
    The thread's chat declarations come back too: building an engine on a stored chat
    (`new_session`, `load_session_context`) declares that chat on this thread for good, and a
    later test in the same process would read it as its own."""
    import vaf.core.subagent_ipc as ipc
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    tokens = [(var, var.set(ipc._UNSET)) for var in
              (ipc._session_ctx, ipc._turn_ctx, ipc._room_ctx, ipc._conversation_ctx)]
    monkeypatch.setattr(TaskQueue, "_instance", None)
    monkeypatch.setattr(Platform, "stop_webui_subagent_processes",
                        staticmethod(lambda *a, **k: 0))
    yield TaskQueue()
    for var, token in reversed(tokens):
        var.reset(token)


def _add(queue, text, session_id=OWNER_SESSION, identity=OWNER):
    return queue.add(session_id, text, source="web", metadata={
        "user_scope_id": identity.scope, "username": identity.username,
        "role": identity.role, "enqueue_session_id": session_id,
        "task_class": "interactive"})


def _recording(agent, monkeypatch):
    """The person's texts the agent's chat_step was called with, in order (the runner passes
    the enriched input as `user_input` and the typed text as `raw_user_input`)."""
    calls = []
    real = agent.chat_step

    def _chat_step(*args, **kwargs):
        calls.append(kwargs.get("raw_user_input") or kwargs.get("user_input"))
        return real(*args, **kwargs)
    monkeypatch.setattr(agent, "chat_step", _chat_step)
    return calls


def _contents(heard, kind, session_id=OWNER_SESSION):
    return [str(e.data.get("content")) for e in heard
            if e.type == kind and e.session_id == session_id]


# ── the queue: armed only while the chat runs ──────────────────────────────────────────────

def test_a_stop_with_nothing_running_arms_nothing(tq):
    """AC 1: a Stop for a chat with nothing queued or running."""
    result = vaf.stop_session("chat-idle")
    assert result["dropped"] == 0
    assert not tq.should_stop("chat-idle")


def test_a_dead_workers_task_takes_its_stop_along(tq):
    """A worker thread that died holding a task (no task_done) is reaped by the next get();
    the stop armed for its turn goes with it."""
    tq.add("chat-dead", "a turn")
    box = {}
    worker = threading.Thread(target=lambda: box.update(task=tq.get(timeout=0)))
    worker.start()
    worker.join()
    assert box["task"] is not None
    assert tq.stop_chat("chat-dead") == (0, True)
    assert tq.get(timeout=0) is None
    assert not tq.should_stop("chat-dead")


def test_a_released_previous_task_is_released_once(tq):
    """Found by the sequence fuzz: a worker asking for its next task without task_done
    released the previous one but kept it on record, so its next get() released that chat
    AGAIN, also when a drain claim (or another worker) held the chat by then: the claim was
    gone, a stop for the claimed chat disarmed, and `is_busy()` stayed True. MUTATION: keep
    the worker's entry in get()'s release."""
    tq.add("chat-s", "one")
    assert tq.get(timeout=0, worker_id="w1").session_id == "chat-s"
    assert tq.get(timeout=0, worker_id="w1") is None
    assert not tq.is_busy()
    assert tq.try_claim_session("chat-s")
    assert tq.stop_chat("chat-s") == (0, True)
    assert tq.get(timeout=0, worker_id="w1") is None
    assert not tq.try_claim_session("chat-s"), "the drain's claim was released by w1"
    assert tq.should_stop("chat-s")
    tq.release_session_claim("chat-s")
    assert not tq.should_stop("chat-s")


def test_turns_nest_and_the_last_exit_disarms(tq):
    with tq.turn_running("chat-nest"):
        with tq.turn_running("chat-nest"):
            assert tq.stop_chat("chat-nest") == (0, True)
        assert tq.should_stop("chat-nest")
    assert not tq.should_stop("chat-nest")
    with tq.turn_running(None), tq.turn_running(""):
        assert tq.stop_chat("") == (0, False)
    assert tq._turns == {}


def test_an_interrupted_turn_counts_as_running_no_longer(tq):
    """A Ctrl+C on any line of the declaration, also between counting the turn and its `try`:
    a Stop later finds nothing running and arms nothing, and the chat's next turn is stopped
    like any other. MEASURED BEFORE: after 6 of 15 lines the chat counted as running for good.
    With a Stop pressed meanwhile, its flag outlived the turn after 12 of 25 lines; the ones
    left are a named boundary. MUTATIONS: keep the turn itself (`lambda: mine` for
    `weakref.ref(mine)`) - red; end the turn's own end at the interrupt - red."""
    step = kept = 0
    while True:
        step += 1

        def _call():
            with tq.turn_running("chat-int"):
                tq.request_stop("chat-int")
        hit = interrupted_at(_call, step, ("task_queue.py",))
        while tq._mutex._is_owned():        # see `interrupted_at`
            tq._mutex.release()
        kept += tq.should_stop("chat-int")
        tq.clear_stop("chat-int")
        assert tq.stop_chat("chat-int") == (0, False), step
        with tq.turn_running("chat-int"):
            assert tq.stop_chat("chat-int") == (0, True), step
        assert not tq.should_stop("chat-int") and tq._turns == {}, step
        if not hit:
            break
    print(f"the flag outlives the turn after {kept} of {step} lines")
    assert step > 15 and kept <= 4, (step, kept)


# ── the real runner ─────────────────────────────────────────────────────────────────────────

def test_a_stop_of_only_queued_work_does_not_stop_the_next_message(world, monkeypatch, tq):
    """AC 2: a Stop that only dropped a waiting message leaves the next one alone."""
    heard = _heard(monkeypatch)
    agent = world.make()
    calls = _recording(agent, monkeypatch)
    _add(tq, "Erste Frage")
    assert vaf.stop_session(OWNER_SESSION)["dropped"] == 1
    _add(tq, "Zweite Frage")
    _run_loop(monkeypatch, agent, [], None, _Provider("Gern."), queue=tq)
    assert calls == ["Zweite Frage"]
    assert not any(STOP_MARKER in c for c in _contents(heard, "message_complete"))
    assert not tq.should_stop(OWNER_SESSION)


def test_a_stop_during_dequeue_still_stops_that_turn(world, monkeypatch, tq):
    """AC 3: the task is taken (in flight, nothing queued) and its turn has not started; the
    stop still stops it (the engine's first check, before it asks a model), and the chat's
    next message runs."""
    import vaf.core.headless_runner as hr
    heard = _heard(monkeypatch)
    agent = world.make()
    calls = _recording(agent, monkeypatch)
    real_binding = hr._task_turn_binding
    pressed = []

    def _binding(task, session_mgr):
        if not pressed:
            pressed.append(vaf.stop_session(task.session_id))
            _add(tq, "Zweite Frage")
        return real_binding(task, session_mgr)
    monkeypatch.setattr(hr, "_task_turn_binding", _binding)
    _add(tq, "Erste Frage")
    provider = _Provider("Gern.")
    _run_loop(monkeypatch, agent, [], None, provider, queue=tq)
    assert pressed and pressed[0]["dropped"] == 0
    assert calls == ["Erste Frage", "Zweite Frage"]
    assert not any("Erste Frage" in text and "Zweite Frage" not in text for text in provider.texts)
    completes = _contents(heard, "message_complete")
    assert completes[0] == STOP_MARKER
    assert STOP_MARKER not in completes[-1]
    assert not tq.should_stop(OWNER_SESSION)


def test_a_stop_after_the_last_check_dies_with_the_task(world, monkeypatch, tq):
    """AC 5: a stop that lands in the post-processing (after chat_step's last check)
    does not survive task_done."""
    import vaf.core.headless_runner as hr
    heard = _heard(monkeypatch)
    agent = world.make()
    calls = _recording(agent, monkeypatch)
    replies = []

    def _deliver(task, final_text, **kwargs):
        replies.append(task.input_text)
        if len(replies) == 1:
            vaf.stop_session(task.session_id)
            assert tq.should_stop(task.session_id), "the running turn was not armed"
            _add(tq, "Zweite Frage")
    monkeypatch.setattr(hr, "_deliver_channel_reply", _deliver)
    _add(tq, "Erste Frage")
    _run_loop(monkeypatch, agent, [], None, _Provider("Gern."), queue=tq)
    assert calls == ["Erste Frage", "Zweite Frage"]
    assert replies == ["Erste Frage", "Zweite Frage"]
    assert not any(STOP_MARKER in c for c in _contents(heard, "message_complete"))
    assert not tq.should_stop(OWNER_SESSION)


def test_a_stop_armed_during_a_failed_load_does_not_reach_the_next_message(world, monkeypatch,
                                                                          tq):
    """AC 10: a turn whose chat did not load is answered as failed; a stop armed for it ends
    with its task_done, with no clear of the runner's own."""
    import vaf.core.headless_runner as hr
    agent = world.make()
    calls = _recording(agent, monkeypatch)
    real_binding = hr._task_turn_binding
    failed = []

    def _binding(task, session_mgr):
        if not failed:
            failed.append(task.input_text)
            vaf.stop_session(task.session_id)
            assert tq.should_stop(task.session_id)
            _add(tq, "Zweite Frage")
            raise RuntimeError("the chat could not be read")
        return real_binding(task, session_mgr)
    monkeypatch.setattr(hr, "_task_turn_binding", _binding)
    monkeypatch.setattr(hr, "answer_failed_load", lambda task, error, contact=None: None)
    _add(tq, "Erste Frage")
    _run_loop(monkeypatch, agent, [], None, _Provider("Gern."), queue=tq)
    assert failed == ["Erste Frage"]
    assert calls == ["Zweite Frage"]
    assert not tq.should_stop(OWNER_SESSION)


def test_a_later_workers_start_leaves_a_running_turn_alone(world, monkeypatch, tq):
    """With parallel workers, worker 1 spawns workers 2..N, which build their agents and only
    then enter the loop, while worker 1 may already run a turn. Each extra worker's start
    reset the queue's runtime state: the running chat was freed (a second turn of it could
    start) and its armed stop was taken away. MUTATION: reset in every worker again."""
    agent = world.make()
    tq.add(OWNER_SESSION, "Erste Frage")
    running = tq.get(timeout=0, worker_id="worker-1")
    assert running is not None
    assert tq.stop_chat(OWNER_SESSION) == (0, True)
    # Worker 2 finds nothing it may take (the chat is worker 1's): idle once nothing waits.
    _run_loop(monkeypatch, agent, [], None, _Provider("Gern."), queue=tq,
              idle=lambda: tq.get_queue_size() == 0, worker_id=2, total_workers=2)
    assert not tq.try_claim_session(OWNER_SESSION), "worker 2's start freed the running chat"
    assert tq.should_stop(OWNER_SESSION), "worker 2's start took the running turn's stop"
    tq.task_done(task=running, worker_id="worker-1")
    assert not tq.should_stop(OWNER_SESSION)


@pytest.mark.parametrize("where, end", [
    ("in-the-stream", "Ich \n\n" + STOP_MARKER),
    ("in-a-tool", "Ich starte\n\n" + STOP_NOTICE)])
def test_a_stop_in_the_correction_pass_ends_with_the_notice(world, monkeypatch, tq, where, end):
    """AC 6: the first answer claims a helper runs although none does, so the runner asks
    again; a stop during that correction ends it with one stop notice, the main answer is
    still delivered, and the chat's next message runs. The real engine in both passes. The flag
    is armed raw (a Stop through stop_session would also drop the queued second message)."""
    import vaf.core.headless_runner as hr
    from test_empty_retry_history import TASK, _Install
    from test_stream_callback_errors import call, serve
    heard = _heard(monkeypatch)
    agent = world.make()
    calls = _recording(agent, monkeypatch)
    monkeypatch.setattr(agent, "_route_tools", lambda text: [TASK])
    agent.tools[TASK] = _Install()

    def press():
        tq.request_stop(OWNER_SESSION)
    correction = (["Ich ", press, "starte jetzt den Agenten"] if where == "in-the-stream"
                  else ["Ich starte ", call("c1")])
    if where == "in-a-tool":
        agent.tools[TASK].on_run = press
    log = serve(agent, monkeypatch, "api",
                [["The coding agent is running now."], correction, ["Gern."]])
    replies = []
    monkeypatch.setattr(hr, "_deliver_channel_reply",
                        lambda task, final_text, **kw: replies.append(task.input_text))
    _add(tq, "Bau mir eine Seite")
    _add(tq, "Zweite Frage")
    _run_loop(monkeypatch, agent, [], None, _Provider(), queue=tq)
    assert [c[:19] for c in calls] == ["Bau mir eine Seite", "[SYSTEM CORRECTION]", "Zweite Frage"]
    assert len(log.requests) == 3
    completes = [c.strip() for c in _contents(heard, "message_complete")]
    assert completes == ["The coding agent is running now.", end, "Gern."]
    assert replies == ["Bau mir eine Seite", "Zweite Frage"]
    assert not tq.should_stop(OWNER_SESSION)


def _tool_only(stream, tq):
    pass


def _text(stream, tq):
    stream("Ich starte")
    stream(" jetzt.")


def _failure(stream, tq):
    raise RuntimeError("the model went away")


def _failure_after_text(stream, tq):
    stream("Ich starte")
    raise RuntimeError("the model went away")


@pytest.mark.parametrize("correct, end", [
    (_tool_only, ""), (_text, "Ich starte jetzt."),
    (_failure, ""), (_failure_after_text, "Ich starte")])
def test_the_correction_pass_ends_exactly_once(world, monkeypatch, tq, correct, end):
    """The answer claims a helper runs although none does, so the runner lets the agent correct
    it in a second pass of the same turn. That pass's frames say the turn runs again, so it
    ends with exactly one `message_complete` of its own, whatever happens in it, before the
    turn leaves the queue; the answer itself is delivered once and the next message runs. A
    stopped correction is the test above.
    MEASURED BEFORE THE FIX: no end when it only called a tool, was stopped inside the engine
    or raised. MUTATION: send the end only `if _corr_parts` - red; drop the inner
    `except Exception` - red; send the end twice - red."""
    import vaf.core.headless_runner as hr
    heard = _heard(monkeypatch)
    agent = world.make()
    calls = _recording(agent, monkeypatch)
    recorded = agent.chat_step

    def _chat_step(*args, **kwargs):
        if str(kwargs.get("user_input") or "").startswith("[SYSTEM CORRECTION]"):
            calls.append("correction")
            return correct(kwargs["stream_callback"], tq)
        return recorded(*args, **kwargs)
    monkeypatch.setattr(agent, "chat_step", _chat_step)
    replies = []
    monkeypatch.setattr(hr, "_deliver_channel_reply",
                        lambda task, final_text, **kw: replies.append(task.input_text))
    claim = "The coding agent is running now."
    answers = iter([claim, "Gern."])
    provider = _Provider()
    provider.round = lambda request: next(answers)
    first = _add(tq, "Bau mir eine Seite")
    _add(tq, "Zweite Frage")
    _run_loop(monkeypatch, agent, [], None, provider, queue=tq)
    assert calls == ["Bau mir eine Seite", "correction", "Zweite Frage"]
    told = [(e.type, str(e.data.get("content", "")).strip()) for e in heard
            if e.turn_id == first.turn_id and e.type in ("message_complete", "turn_left_queue")]
    assert told == [("message_complete", claim), ("message_complete", end),
                    ("turn_left_queue", "")]
    assert replies == ["Bau mir eine Seite", "Zweite Frage"]
    stored = [m for m in _stored_messages() if m.role == "assistant" and m.content == claim]
    assert len(stored) == 1, "the answer was not stored exactly once"
    assert not tq.should_stop(OWNER_SESSION)


def _stored_messages():
    from vaf.core.session import SessionManager
    return SessionManager().load(OWNER_SESSION, restore_state=False, repoint=False).messages


# ── the facade ──────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def workdir(tmp_path, monkeypatch, tq):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    return tmp_path


SB = vaf.ScriptedBackend
LONG = "Here is a very long story about milk that goes on and on and on for a while."


def test_a_late_stop_leaves_the_next_run_alone(workdir, tq):
    """AC 7: a Stop pressed after run() returned."""
    agent = vaf.Agent(backend=SB(["First answer.", "Second answer."]))
    chat = agent.new_session()
    assert agent.run("one") == "First answer."
    vaf.stop_session(chat)
    assert not tq.should_stop(chat)
    assert agent.run("two") == "Second answer."


def test_a_stop_pressed_while_run_is_going_still_stops(workdir, tq):
    """AC 7b: a Stop from on_token, mid-reply, ends the reply at its next chunk."""
    agent = vaf.Agent(backend=SB([LONG]))
    chat = agent.new_session()
    chunks = []

    def _on_token(delta):
        chunks.append(delta)
        if len(chunks) == 1:
            vaf.stop_session(chat)
    answer = agent.run("tell me", on_token=_on_token)
    # A stop mid-stream keeps the partial answer as the return; the stream ends with the
    # marker (docs/agents/AGENT_LOOP.md, the stop paragraph).
    assert answer and answer != LONG and LONG.startswith(answer)
    assert STOP_MARKER in "".join(chunks)
    assert not tq.should_stop(chat)


def test_a_stop_reaches_a_bare_chat_step(workdir, tq):
    """An embedder driving the engine itself (`vaf.CoreAgent.chat_step`, no facade run()):
    chat_step declares its own turn, so a Stop mid-reply ends it at the next chunk, and a
    Stop after it returned leaves the next chat_step alone. MUTATION: drop
    `@_turn_running_self` from chat_step - red."""
    chat = vaf.Agent(backend=SB([])).new_session()
    core = vaf.CoreAgent(register_signals=False, backend=SB([LONG, "Second answer."]))
    core.load_session_context(chat)
    chunks = []

    def _on_chunk(delta):
        chunks.append(delta)
        if len(chunks) == 1:
            vaf.stop_session(chat)
    answer = core.chat_step("tell me", stream_callback=_on_chunk)
    assert answer and answer != LONG and LONG.startswith(answer)
    assert STOP_MARKER in "".join(c for c in chunks if isinstance(c, str))
    assert not tq.should_stop(chat)
    vaf.stop_session(chat)
    assert core.chat_step("again", stream_callback=lambda d: None) == "Second answer."
    core.shutdown()


def test_a_stop_while_the_first_run_builds_the_engine_is_kept(workdir, tq, monkeypatch):
    """AC 7c: run() is a running turn from its first line, engine build included."""
    import vaf.framework as framework
    first = vaf.Agent(backend=SB([]))
    chat = first.new_session()
    agent = vaf.Agent(backend=SB(["The answer."]), session=chat)
    real_core = framework.Agent.core
    pressed = []

    def _core(self):
        if self is agent and not pressed:
            pressed.append(vaf.stop_session(chat))
        return real_core.fget(self)
    monkeypatch.setattr(framework.Agent, "core", property(_core))
    answer = agent.run("hello")
    assert pressed and STOP_MARKER in answer
    assert not tq.should_stop(chat)


# ── fuzz: the dequeue race (AC 4) ───────────────────────────────────────────────────────────

def _race(queue, rng, attempts):
    """Per attempt one queued task, a worker's get() and a stop at once, each after a seeded
    small sleep. Returns the attempts that broke the oracle."""
    bad = []
    for n in range(attempts):
        task = queue.add("chat-race", f"turn {n}")
        delays = (rng.uniform(0, 0.0002), rng.uniform(0, 0.0002))
        box = {}

        def _worker():
            time.sleep(delays[0])
            box["got"] = queue.get(timeout=0.005, worker_id="w")
        worker = threading.Thread(target=_worker)
        worker.start()
        time.sleep(delays[1])
        dropped, armed = queue.stop_chat("chat-race")
        worker.join()
        got = box.get("got")
        if got is not None:
            queue.task_done(task=got, worker_id="w")
        dropped_case = dropped == 1 and got is None
        taken_case = got is task and armed and dropped == 0
        if not (dropped_case or taken_case) or queue.should_stop("chat-race"):
            bad.append((n, dropped, armed, got is task))
    return bad


def test_stop_and_dequeue_never_lose_a_turn(tq):
    """A stop and a worker's get() racing: the task is dropped (and never runs) or taken
    with the flag armed, never taken and unstopped. Seed 6951, 200 attempts here;
    F695_FUZZ_RACE=<n> for a larger run outside the suite."""
    attempts = int(os.environ.get("F695_FUZZ_RACE", "200"))
    bad = _race(tq, random.Random(6951), attempts)
    assert bad == [], f"{len(bad)} of {attempts} attempts broke the oracle: {bad[:5]}"


# ── fuzz: the flag's lifetime (AC 8) ────────────────────────────────────────────────────────

_SIDS = ("chat-a", "chat-b", "chat-c")
_WORKERS = ("w1", "w2")


class _Model:
    """The reference: queued counts, each worker's chat, the drain claims, the in-process
    turns and the armed flags; a flag lives only while its chat runs."""

    def __init__(self):
        self.queued = {s: 0 for s in _SIDS}
        self.worker = {w: None for w in _WORKERS}
        self.claims = set()
        self.turns = {s: [] for s in _SIDS}
        self.flags = set()

    def inflight(self):
        return {s for s in self.worker.values() if s} | self.claims

    def running(self, sid):
        return sid in self.inflight() or bool(self.turns[sid])

    def settle(self):
        self.flags = {s for s in self.flags if self.running(s)}


def _step(queue, model, rng):
    """One random op on both; returns its name, or raises AssertionError on a mismatch."""
    op = rng.choice(("add", "add", "get", "get", "done", "stop", "stop", "enter", "exit",
                     "claim", "release", "consume", "reset"))
    sid = rng.choice(_SIDS)
    worker = rng.choice(_WORKERS)
    if op == "add":
        queue.add(sid, "turn")
        model.queued[sid] += 1
    elif op == "get":
        model.worker[worker] = None
        model.settle()
        got = queue.get(timeout=0, worker_id=worker)
        eligible = {s for s in _SIDS if model.queued[s] and s not in model.inflight()}
        if got is None:
            assert not eligible, f"get returned nothing while {eligible} could run"
        else:
            assert got.session_id in eligible, f"get returned {got.session_id}"
            model.queued[got.session_id] -= 1
            model.worker[worker] = got.session_id
    elif op == "done":
        queue.task_done(worker_id=worker)
        model.worker[worker] = None
    elif op == "stop":
        dropped, armed = queue.stop_chat(sid)
        assert dropped == model.queued[sid], (dropped, model.queued[sid])
        assert armed == model.running(sid), (armed, sid)
        model.queued[sid] = 0
        if armed:
            model.flags.add(sid)
    elif op == "enter":
        turn = queue.turn_running(sid)
        turn.__enter__()
        model.turns[sid].append(turn)
    elif op == "exit":
        if model.turns[sid]:
            model.turns[sid].pop().__exit__(None, None, None)
    elif op == "claim":
        ok = queue.try_claim_session(sid)
        assert ok == (sid not in model.inflight())
        if ok:
            model.claims.add(sid)
    elif op == "release":
        if sid in model.claims:
            queue.release_session_claim(sid)
            model.claims.discard(sid)
    elif op == "consume":
        if queue.should_stop(sid):
            queue.clear_stop(sid)
        model.flags.discard(sid)
    elif op == "reset":
        queue.reset_runtime_state()
        model.worker = {w: None for w in _WORKERS}
        model.claims.clear()
    model.settle()
    return op


def _sequences(rng, count, length):
    """Run `count` sequences of `length` ops, each on a fresh queue; returns the mismatches."""
    bad = []
    for n in range(count):
        TaskQueue._instance = None
        queue = TaskQueue()
        model = _Model()
        done = []
        for _ in range(length):
            try:
                op = _step(queue, model, rng)
                done.append(op)
                with queue._cv:
                    flags = set(queue._stop_requests)
                    unbacked = {s for s in flags if not queue._running_locked(s)}
                assert not unbacked, f"armed with nothing running: {unbacked}"
                assert flags == model.flags, (flags, model.flags)
            except AssertionError as err:
                bad.append((n, done[-3:], str(err)))
                break
    return bad


def test_the_flag_only_lives_while_the_chat_runs(tq):
    """AC 8, seeded model fuzz (6950): 300 sequences of 60 ops here; F695_FUZZ=<n> for a larger
    run outside the suite."""
    count = int(os.environ.get("F695_FUZZ", "300"))
    bad = _sequences(random.Random(6950), count, 60)
    assert bad == [], f"{len(bad)} of {count} sequences broke the model: {bad[:3]}"
