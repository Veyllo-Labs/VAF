# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every chat turn that was queued ends once, for everybody who listens.

The task queue (vaf/core/task_queue.py) publishes `turn_left_queue` for each chat turn that
leaves it, whichever way: `{"turnId", "dropped"}`, `dropped` for a turn no worker took.
MEASURED BEFORE: the event came from a wrapper in VAF's runner, so a turn a stop dropped, a
missed `task_done`, a dead worker and a reset told nobody, and an embedder's own loop heard
none at all. Three queued turns, one taken, a stop: `dropped` 2, events heard 0.

Four parts: the ways out with their order, locks and stamp; the runner's exits that sent no
`message_complete`; the seeded fuzz over all the ways out at once; and the server's answer to
a `chat` frame, which names the turn a client then waits for. Each test names its mutation.
"""
import contextlib
import contextvars
import json
import os
import queue as queue_module
import random
import re
import threading
import uuid
from collections import Counter
from pathlib import Path

import pytest

from vaf.core import agent_events
from vaf.core.task_queue import AgentTask, TaskQueue, enqueue_system_command

from _value_types import assert_conforms
from interrupts import interrupted_at
from test_runner_turn_binding import (  # noqa: F401 - world is a fixture
    OWNER,
    OWNER_SESSION,
    _heard,
    _Provider,
    _run_loop,
    world,
)
from test_stop_flag_lifetime import _add, _recording, tq  # noqa: F401 - tq is a fixture
from test_tui_service_bridge import live_service  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parents[1]
CHAT = "chat-a"


@pytest.fixture
def ends(monkeypatch):
    """The `turn_left_queue` events heard from now on, by a listener of this test's own."""
    heard = []
    monkeypatch.setattr(agent_events, "_listeners", ())
    agent_events.add_event_listener(
        lambda e: heard.append(e) if e.type == "turn_left_queue" else None)
    return heard


def _told(ends):
    return [(e.session_id, e.data["turnId"], e.data["dropped"]) for e in ends]


# ── the ways out ────────────────────────────────────────────────────────────────────

def _taken(tq, sid=CHAT, worker="w1"):
    task = tq.add(sid, "a turn")
    assert tq.get(timeout=0, worker_id=worker) is task
    return task


def _named(tq):
    task = _taken(tq)
    tq.task_done(task=task, worker_id="w1")
    return [(task, False)]


def _bare(tq):
    task = _taken(tq)
    tq.task_done(worker_id="w1")
    return [(task, False)]


def _twice(tq):
    """The runner's `try: task_done(task) except: task_done()`, and a caller in another thread
    naming the task its holder ends too."""
    task = _taken(tq)
    tq.task_done(task=task, worker_id="another")
    tq.task_done(task=task, worker_id="w1")
    assert tq.get(timeout=0, worker_id="w1") is None
    return [(task, False)]


def _missed(tq):
    task = _taken(tq)
    assert tq.get(timeout=0, worker_id="w1") is None
    assert tq.get(timeout=0, worker_id="w1") is None
    return [(task, False)]


def _dead_worker(tq):
    task = tq.add(CHAT, "a turn")
    worker = threading.Thread(target=lambda: tq.get(timeout=0))
    worker.start()
    worker.join()
    assert tq.get(timeout=0, worker_id="w1") is None
    return [(task, False)]


def _reset(tq):
    task = _taken(tq)
    waiting = tq.add("chat-b", "a turn")
    tq.reset_runtime_state()
    assert tq.has_queued("chat-b")
    tq.reset_runtime_state(include_queued=True)
    return [(task, False), (waiting, True)]


def _stopped(tq):
    running, *waiting = [_taken(tq), tq.add(CHAT, "two"), tq.add(CHAT, "three", priority=1)]
    assert tq.stop_chat(CHAT) == (2, True)
    tq.task_done(worker_id="w1")
    return [(t, True) for t in waiting] + [(running, False)]


def _some_dropped(tq):
    first, second = tq.add(CHAT, "one"), tq.add(CHAT, "two")
    assert tq.drop_queued_tasks_for_session(CHAT, where=lambda t: t is second) == 1
    assert tq.drop_queued_tasks_for_session(CHAT) == 1
    return [(second, True), (first, True)]


@pytest.mark.parametrize("way", [_named, _bare, _twice, _missed, _dead_worker, _reset, _stopped,
                                 _some_dropped])
def test_every_way_out_is_announced_once(tq, ends, way):
    """One event per chat turn, in the order the turns left, `dropped` for the ones no worker
    took; the chat is free afterwards. MUTATIONS: drop the publish in one way out - red for
    it; let `_leaves_now_locked` always answer True - red (twice); swap `dropped` in
    `stop_chat` - red."""
    expected = way(tq)
    assert _told(ends) == [(t.session_id, t.turn_id, dropped) for t, dropped in expected]
    assert all(type(e.data["dropped"]) is bool for e in ends)
    assert not tq.is_busy() and not tq.is_busy_for_session(CHAT)


def test_a_second_task_done_frees_nothing(tq, ends):
    """The chat's next turn is running by the time the first turn's `task_done` is repeated:
    it stays in flight, or a third turn of the chat would start beside it. MUTATION: release
    the chat on every call - red."""
    first = _taken(tq)
    tq.add(CHAT, "two")
    tq.task_done(task=first, worker_id="w1")
    second = tq.get(timeout=0, worker_id="w2")
    tq.task_done(task=first, worker_id="w1")
    assert tq.is_busy_for_session(CHAT) and tq.is_busy()
    assert _told(ends) == [(CHAT, first.turn_id, False)]
    tq.task_done(worker_id="w2")
    assert _told(ends)[1:] == [(CHAT, second.turn_id, False)]


def test_no_chat_turn_no_event(tq, ends):
    """A session command and a task without a chat are nobody's turn, whichever way they
    leave. MUTATION: drop the system-command check - red."""
    enqueue_system_command("RELOAD_CONFIG")
    command = tq.get(timeout=0, worker_id="w1")
    assert command.metadata["system_command"]
    tq.task_done(worker_id="w1")
    enqueue_system_command("NEW_SESSION")
    assert tq.stop_chat("system") == (1, False)
    tq.task_done(AgentTask(session_id="", input_text="x"))
    assert ends == [] and not tq.is_busy()


# ── the order, the lock, a listener that fails ──────────────────────────────────────

def _asks_the_queue(tq, seen):
    """A listener that asks the queue from another thread, as a UI's own thread would, and
    gives up when the answer does not come: the queue's lock is held."""
    def _listener(event):
        if event.type != "turn_left_queue":
            return
        box = {}
        asking = threading.Thread(
            target=lambda: box.update(busy=tq.is_busy_for_session(event.session_id)), daemon=True)
        asking.start()
        asking.join(2)
        seen.append(box.get("busy", "the queue did not answer"))
    return _listener


@pytest.mark.parametrize("way, busy", [
    (_named, [True]), (_bare, [True]), (_missed, [True]), (_dead_worker, [True]),
    # The dropped turns while one of the chat runs, then that one.
    (_stopped, [True, True, True]), (_some_dropped, [True, False])])
def test_the_event_comes_before_the_release_and_outside_the_lock(tq, monkeypatch, way, busy):
    """The chat is still taken when a listener hears that its turn left, so the next turn of
    the chat cannot start before the listener has cleared this one; and the listener may ask
    the queue. MUTATIONS: release before the publish - red; publish under `_mutex` in
    `stop_chat` - red."""
    seen = []
    monkeypatch.setattr(agent_events, "_listeners", (_asks_the_queue(tq, seen),))
    way(tq)
    assert seen == busy


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_a_failing_listener_keeps_no_chat_in_flight(tq, monkeypatch, error):
    """A listener's exception is the port's to skip; a KeyboardInterrupt goes through, and
    either way the chat is free and the other dropped turns were told. MUTATION: release
    outside the `finally` - red; end the announcing at the first interrupt - red."""
    heard = []

    def _listener(event):
        if event.type == "turn_left_queue":
            heard.append(event.data["turnId"])
            raise error("no")
    task = _taken(tq)
    waiting = [tq.add(CHAT, "two"), tq.add(CHAT, "three")]
    monkeypatch.setattr(agent_events, "_listeners", (_listener,))

    def _run(call):
        if error is KeyboardInterrupt:
            with pytest.raises(KeyboardInterrupt):
                call()
        else:
            call()
    _run(lambda: tq.stop_chat(CHAT))
    assert heard == [t.turn_id for t in waiting]
    _run(lambda: tq.task_done(worker_id="w1"))
    assert heard[2:] == [task.turn_id]
    assert not tq.is_busy_for_session(CHAT) and not tq.is_busy()


def _interrupted_at(call, step, files=("task_queue.py",)):
    return interrupted_at(call, step, files)


@pytest.mark.parametrize("ending", ["task_done", "the next get"])
def test_an_interrupt_anywhere_in_the_end_blocks_no_chat(tq, ends, ending):
    """A Ctrl+C on any line between the end of a turn and the release of its chat (a terminal
    whose person answers "Exit?" with no goes on): the worker's next `get` finishes what was
    cut short, the chat's next turn is handed out and not stopped by the first one's stop, and
    both ends are heard, each once. MEASURED BEFORE the holder record: 1,515 of 60,000
    interrupts blocked the chat for good; before an untold task stayed on the record, 19 of 62
    lines lost its event. MUTATIONS: skip a task that is marked but not released
    (`_may_end_locked` only for a fresh one) - red; take an untold task off the record - red;
    disarm the stop only with the release - red."""
    step = 0
    while True:
        step += 1
        ends.clear()
        first, second = tq.add(CHAT, "one"), tq.add(CHAT, "two")
        assert tq.get(timeout=0, worker_id="w1") is first
        tq.request_stop(CHAT)               # a stop nobody consumed
        call = ((lambda: tq.task_done(worker_id="w1")) if ending == "task_done"
                else (lambda: tq._end_previous("w1")))
        hit = _interrupted_at(call, step)
        assert tq.get(timeout=0, worker_id="w1") is second, f"the chat stayed blocked, line {step}"
        assert not tq.should_stop(CHAT), f"the next turn is stopped at once, line {step}"
        tq.task_done(worker_id="w1")
        assert not tq.is_busy() and not tq.is_busy_for_session(CHAT), step
        told = Counter(e.data["turnId"] for e in ends)
        assert told == {first.turn_id: 1, second.turn_id: 1}, step
        if not hit:
            break
    assert step > 20, "anchor lost: the end of a turn runs almost no line of the queue"


def test_an_interrupt_before_a_listener_heard_it_is_made_good(tq, ends):
    """Most of an announcement is the port's preparation (the stamp, the masking, the copy).
    An interrupt there reached no listener, so the event is published again; only on the
    lines that hand it to the listener does it count as told, and it is never told twice.
    MEASURED with a timer signal: 14,156 of 27,499 interrupts lost the event when everything
    inside `publish` counted as told, 189 of 25,411 now. MUTATIONS: count an event as told
    before its delivery begins (call `delivering` first in `publish`) - red."""
    step, unheard = 0, 0
    while True:
        step += 1
        ends.clear()
        task = _taken(tq)
        hit = _interrupted_at(lambda: tq.task_done(worker_id="w1"), step,
                              files=("task_queue.py", "agent_events.py"))
        assert tq.get(timeout=0, worker_id="w1") is None and not tq.is_busy()
        assert len(ends) <= 1, step
        assert all(e.data["turnId"] == task.turn_id for e in ends)
        unheard += not ends
        if not hit:
            break
    print(f"{unheard} of {step} lines lose the event")
    assert step > 80 and unheard <= 1, f"{unheard} of {step} lines lose the event"


def test_an_interrupt_before_the_mark_loses_no_dropped_turn(tq, ends, monkeypatch):
    """The interrupt comes before the announcement could ask whether the turn was told. A turn a
    stop dropped is on no worker's record, so no later call would tell it: the same call does.
    MUTATION: make good only an event whose mark this call had set (`again` behind
    `if mine`) - red."""
    lock, entered = tq._mutex, []

    class _Interrupted:
        def __enter__(self):
            entered.append(True)
            if len(entered) == 1:
                raise KeyboardInterrupt
            return lock.__enter__()

        def __exit__(self, *exc):
            return lock.__exit__(*exc)
    task = AgentTask(session_id=CHAT, input_text="a turn")
    monkeypatch.setattr(tq, "_mutex", _Interrupted())
    with pytest.raises(KeyboardInterrupt):
        tq._announce_left([task], dropped=True)
    assert len(entered) == 2 and _told(ends) == [(CHAT, task.turn_id, True)]


def test_an_interrupted_stop_tells_the_turns_it_dropped(tq, ends):
    """A Ctrl+C on any line of a stop: each queued turn of the chat either still runs or is told
    as dropped, once, and the other chat's turn is untouched. Named boundary: the few lines
    between taking the turns out and announcing them. MEASURED BEFORE: 71 of 141 lines lost
    both ends. MUTATIONS: end the taking out at the interrupt - red; end the announcing there -
    red."""
    step = lost = 0
    while True:
        step += 1
        ends.clear()
        running, first = _taken(tq), tq.add(CHAT, "one", on_wait=lambda info: None)
        other, second = tq.add("chat-b", "other"), tq.add(CHAT, "two")
        hit = _interrupted_at(lambda: tq.stop_chat(CHAT), step, ("task_queue.py", "fair_queue.py"))
        while tq._mutex._is_owned():        # see `interrupted_at`
            tq._mutex.release()
        tq.task_done(worker_id="w1")
        ran = []
        while (task := tq.get(timeout=0, worker_id="w1")) is not None and len(ran) < 9:
            ran.append(task.turn_id)
            tq.task_done(worker_id="w1")
        dropped = [e.data["turnId"] for e in ends if e.data["dropped"]]
        assert other.turn_id in ran and running.turn_id not in ran + dropped, step
        fates = [(ran + dropped).count(turn.turn_id) for turn in (first, second)]
        assert fates in ([1, 1], [0, 0]), (step, fates)
        lost += fates == [0, 0]
        assert not tq.pending_for_session(CHAT) and not tq.should_stop(CHAT), step
        assert not tq._watch and lost <= 8, (step, lost)
        if not hit:
            break
    print(f"{lost} of {step} lines lose the ends")
    assert step > 80, "anchor lost: a stop runs almost no line of the queue"


@pytest.mark.parametrize("stop", [True, False])
def test_an_interrupted_get_blocks_no_chat(ends, monkeypatch, stop):
    """A Ctrl+C on any line of a worker's `get`, then perhaps a Stop in another thread that lives
    on: the worker's next `get` ends what it had, and the chat's next turn runs. MEASURED BEFORE:
    after a Stop the chat stayed in flight for good at 16 of 131 lines, because the Stop had
    ended a turn a worker held; without one it counted as busy at 31. Named boundary: the lines
    in which the turn leaves its order, before the worker has it (and its place report). MUTATIONS: let a Stop take a
    turn a worker has; leave the ended turn in the chat's list - red."""
    asked, answered = queue_module.Queue(), queue_module.Queue()
    other = threading.Thread(target=lambda: [answered.put(call()) for call in iter(asked.get, None)],
                             daemon=True)
    other.start()
    step = busy = 0
    while True:
        step += 1
        ends.clear()
        monkeypatch.setattr(TaskQueue, "_instance", None)
        tq = TaskQueue()  # noqa: F811
        first = tq.add(CHAT, "one", on_wait=lambda info: None)
        hit = _interrupted_at(lambda: tq.get(timeout=0, worker_id="w1"), step,
                              ("task_queue.py", "fair_queue.py"))
        while tq._mutex._is_owned():        # see `interrupted_at`
            tq._mutex.release()
        if stop:
            asked.put(lambda: tq.stop_chat(CHAT))
            answered.get(timeout=5)
        second = tq.add(CHAT, "two")
        ran = []
        while (task := tq.get(timeout=0, worker_id="w1")) is not None and len(ran) < 9:
            ran.append(task.turn_id)
            tq.task_done(worker_id="w1")
        assert second.turn_id in ran, f"the chat stayed blocked, line {step}"
        told = Counter(e.data["turnId"] for e in ends)
        assert told[second.turn_id] == 1 and told[first.turn_id] <= 1, step
        assert not tq.is_busy() or not stop, step
        busy += tq.is_busy_for_session(CHAT)
        tq.stop_chat(CHAT)                  # clears what the boundary left
        assert not tq.is_busy_for_session(CHAT), step
        if not hit:
            break
    asked.put(None)
    print(f"the chat counts as busy after {busy} of {step} lines")
    assert step > 80 and busy <= (0 if stop else 18), (step, busy)


def test_an_interrupted_second_end_tells_no_turn_again(tq, ends):
    """The runner ends a turn twice (`try: task_done(task) except: task_done()`), and the turn
    was told the first time. An interrupt on any line of the second end leaves it told once:
    the mark belongs to the call that set it. MEASURED BEFORE: 4 of 42 lines told it twice.
    MUTATION: take the mark back whoever set it - red."""
    step = 0
    while True:
        step += 1
        ends.clear()
        task = _taken(tq)
        tq.task_done(task=task, worker_id="w1")
        hit = _interrupted_at(lambda: tq.task_done(task=task, worker_id="w1"), step)
        assert tq.get(timeout=0, worker_id="w1") is None and not tq.is_busy()
        assert _told(ends) == [(CHAT, task.turn_id, False)], step
        if not hit:
            break
    assert step > 20, "anchor lost: the second end runs almost no line of the queue"


def test_a_failing_delivering_callback_costs_nobody_the_event(monkeypatch):
    """`publish(delivering=...)` calls it once, before the first listener, and every listener
    hears the event also when it raises; a KeyboardInterrupt from it goes through. MEASURED
    BEFORE: it was called for each listener and none of them heard the event. MUTATION: call
    it inside the listener's own `try` - red."""
    order = []
    monkeypatch.setattr(agent_events, "_listeners", ())
    for name in ("one", "two"):
        agent_events.add_event_listener(lambda e, name=name: order.append((name, e.type)))

    def _fails(error):
        order.append("delivering")
        raise error
    agent_events.publish(None, "session_unread", {}, session_id=CHAT,
                         delivering=lambda: _fails(RuntimeError("no")))
    assert order == ["delivering", ("one", "session_unread"), ("two", "session_unread")]
    order.clear()
    with pytest.raises(KeyboardInterrupt):
        agent_events.publish(None, "session_unread", {}, session_id=CHAT,
                             delivering=lambda: _fails(KeyboardInterrupt()))
    assert order == ["delivering"]


def _during_the_announcement(tq, monkeypatch, turn, act):
    """Run `act` once, from another thread, while the end of `turn` is being announced."""
    done = []

    def _listener(event):
        if event.type == "turn_left_queue" and event.data["turnId"] == turn.turn_id and not done:
            done.append(True)
            other = threading.Thread(target=act)
            other.start()
            other.join(5)
    monkeypatch.setattr(agent_events, "_listeners", (_listener,))
    return done


def test_a_late_release_frees_no_turn_that_started_after_it(tq, monkeypatch):
    """`task_done` still announces its turn when a reset frees the chat and another worker
    takes the chat's next turn: `task_done` then finds that turn in the chat and leaves it, so
    a third turn does not start beside it. MUTATION: release a chat by its name alone - red."""
    first, second = _taken(tq), tq.add(CHAT, "two")
    tq.add(CHAT, "three")
    got = []

    def _reset_and_take():
        tq.reset_runtime_state()
        got.append(tq.get(timeout=0, worker_id="w2"))
    ran = _during_the_announcement(tq, monkeypatch, first, _reset_and_take)
    tq.task_done(worker_id="w1")
    assert ran and got == [second]
    assert tq.is_busy_for_session(CHAT)
    assert tq.get(timeout=0, worker_id="w3") is None, "two turns of the chat run at once"
    tq.task_done(worker_id="w2")
    assert tq.get(timeout=0, worker_id="w3") is not None


def test_a_reset_frees_no_turn_that_started_meanwhile(tq, monkeypatch):
    """A drain's claim ends while the reset still announces another chat's turn, and a worker
    takes the claimed chat's next turn: the reset frees only what it found, the claim, which
    is gone. Nor does the end of a claim free a worker's turn. MUTATION: release a chat by its
    name alone, in the reset or in `release_session_claim` - red."""
    running = _taken(tq, sid="chat-b")
    assert tq.try_claim_session(CHAT)
    mine = tq.add(CHAT, "one")
    tq.add(CHAT, "two")
    got = []

    def _end_claim_and_take():
        tq.release_session_claim(CHAT)
        got.append(tq.get(timeout=0, worker_id="w2"))
    ran = _during_the_announcement(tq, monkeypatch, running, _end_claim_and_take)
    tq.reset_runtime_state()
    assert ran and got == [mine]
    assert tq.get(timeout=0, worker_id="w3") is None, "two turns of the chat run at once"
    tq.release_session_claim(CHAT)
    assert tq.get(timeout=0, worker_id="w3") is None, "the end of a claim freed a worker's turn"


# ── the stamp ───────────────────────────────────────────────────────────────────────

def _stamps(ends):
    return [(e.session_id, e.user_scope_id, e.turn_id, e.tool_call_id, e.room_id, e.run_kind,
             e.background) for e in ends]


def test_the_event_is_stamped_from_the_task_not_the_thread(tq, ends):
    """Two exits of the runner end a turn before it is bound, and a stop is pressed from any
    thread: the thread still names another turn's account, turn, step and room, and the event
    names the task's chat and turn alone. MUTATION: publish through `publish_declared` - red."""
    from vaf.core.log_helper import set_log_scope
    from vaf.core.subagent_ipc import (set_current_room_id, set_current_turn_id,
                                       tool_call_context)
    tasks = []

    def _with_stale_declarations():
        set_log_scope("ef56ab78-bbbb")
        set_current_turn_id("turn-of-b")
        set_current_room_id("room-of-b")
        with tool_call_context("step-of-b"):
            tasks.append(_named(tq)[0][0])
            tasks.append(tq.add(CHAT, "two"))
            tq.stop_chat(CHAT)
    contextvars.copy_context().run(_with_stale_declarations)
    assert _stamps(ends) == [(CHAT, None, t.turn_id, None, None, None, False) for t in tasks]


def test_a_stop_from_inside_a_tool_call_is_not_that_agents_event(tq, ends):
    """A tool that stops another chat: the end is the queue's, so the agent's own listeners do
    not hear it, and it names no account. MUTATION: publish without `producing(None)` - red."""
    from types import SimpleNamespace
    own = []
    agent = SimpleNamespace(current_session_id="chat-of-the-agent", _run_kind="chat",
                            _current_user_scope_id="ab12cd34", _event_listeners=(own.append,))
    task = tq.add(CHAT, "one")
    with agent_events.producing(agent):
        tq.stop_chat(CHAT)
    assert own == []
    assert _stamps(ends) == [(CHAT, None, task.turn_id, None, None, None, False)]


def test_only_the_queue_publishes_it():
    """One publisher: no other file of vaf/ names the type in a call that publishes, and the
    runner uses the queue as it is. MUTATION: publish it from the runner again - red."""
    publishes = re.compile(r"publish(?:_declared)?\(\s*[^()]*?[\"']turn_left_queue[\"']", re.S)
    sites = [path.relative_to(ROOT).as_posix() for path in sorted((ROOT / "vaf").rglob("*.py"))
             for _ in publishes.findall(path.read_text(encoding="utf-8"))]
    assert sites == ["vaf/core/task_queue.py"]
    runner = (ROOT / "vaf" / "core" / "headless_runner.py").read_text(encoding="utf-8")
    assert "tq = TaskQueue()" in runner and "_TurnEndingQueue" not in runner
    assert set(re.findall(r"([\w.\]\)]+)\.task_done\(", runner)) == {"tq"}


# ── the runner's exits without an answer ────────────────────────────────────────────

def _turn_events(heard, task):
    return [(e.type, e.data.get("content")) for e in heard if e.session_id == task.session_id
            and e.turn_id == task.turn_id and e.type in ("message_complete", "turn_left_queue")]


_CLOSED = [("message_complete", ""), ("turn_left_queue", None)]


def _lines(heard, task):
    return [e for e in heard if e.type == "new_log" and e.session_id == task.session_id
            and e.data["entry"]["level"] == "error"]


def test_a_turn_the_runner_drops_unanswered_is_closed(world, monkeypatch, tq):
    """A web message for a messenger's chat, and a message of an account that lost its access:
    neither runs, and each chat is told why and hears one empty end, stamped with that turn
    and no account, although the thread still names the turn before. A compaction of the
    same account showed no turn and hears no end. MUTATIONS: remove either
    `_close_unrun_turn` - red; publish outside its own context - red."""
    import vaf.core.headless_runner as hr
    heard = _heard(monkeypatch)
    agent = world.make()
    calls = _recording(agent, monkeypatch)
    refused = []

    def _bind(agent_, binding, _real=hr.bind_turn):
        if binding.session_id == "web_chat-revoked":
            refused.append(binding.session_id)
            raise hr.TurnRefused("no access")
        return _real(agent_, binding)
    monkeypatch.setattr(hr, "bind_turn", _bind)
    _add(tq, "Eine Frage")
    foreign = _add(tq, "x", session_id="telegram_4711")
    revoked = _add(tq, "x", session_id="web_chat-revoked")
    compaction = tq.add("web_chat-revoked", "__COMPACTION__", metadata={
        "compaction": True, "user_scope_id": "ab12cd34"})
    _run_loop(monkeypatch, agent, [], None, _Provider("Gern."), queue=tq)
    assert calls == ["Eine Frage"] and len(refused) == 2
    for task in (foreign, revoked):
        assert _turn_events(heard, task) == _CLOSED
        [line] = [e for e in _lines(heard, task) if e.turn_id == task.turn_id]
        assert line.user_scope_id is None and line.data["entry"]["message"].startswith(
            "This message was not answered")
    assert _turn_events(heard, compaction) == [("turn_left_queue", None)]


def test_an_error_outside_the_turns_own_handler_closes_it(world, monkeypatch, tq):
    """A chat turn that fails before the chat's own `try`: its chat hears so in a plain
    sentence, the error's own text (a path, an internal) stays in the log, the turn ends once,
    and it is out of the queue at once instead of when this worker asks again. MUTATIONS: drop the end in the loop's handler - red;
    drop its `task_done` - red; put the error's text into the line - red."""
    import vaf.core.headless_runner as hr
    heard = _heard(monkeypatch)

    def _broken(*a, **k):
        raise PermissionError(13, "Permission denied", "/home/user/.vaf/data/x.db")
    monkeypatch.setattr(hr, "_apply_channel_history_window", _broken)
    task = _add(tq, "Eine Frage")
    _run_loop(monkeypatch, world.make(), [], None, _Provider("Gern."), queue=tq, fails=True)
    assert _turn_events(heard, task) == _CLOSED
    [line] = [e.data["entry"]["message"] for e in _lines(heard, task)]
    assert line.startswith("An unexpected error ended this turn.") and "send" in line
    assert "/home/user" not in line and "denied" not in line
    assert not tq.is_busy()


@pytest.mark.parametrize("exit_", ["the turn raised", "the chat did not load",
                                   "outside the turn's own handler"])
def test_the_error_of_a_failed_turn_is_kept_on_disk(world, monkeypatch, tmp_path, tq, exit_):
    """The sentences for these three exits say that the details are in VAF's log. VAF started
    from the Windows shortcut has no console: both streams end in `os.devnull` and nothing
    redirects them, and the debug logs can be off. The crash log then still holds the chat and
    the trace, once, and the person still reads no part of it. MUTATION: drop one of the three
    `_keep_turn_error` calls - red for that exit."""
    import vaf.core.headless_runner as hr
    from vaf.core.config import Config
    logs = tmp_path / "service-logs"
    monkeypatch.setenv("VAF_LOG_DIR", str(logs))
    real_get = Config.get
    monkeypatch.setattr(Config, "get", lambda key, default=None: (
        False if key == "debug_logs_enabled" else real_get(key, default)))
    heard = _heard(monkeypatch)
    agent = world.make()

    def _raises(*a, **k):
        raise PermissionError(13, "Permission denied", "/home/user/.vaf/data/x.db")
    if exit_ == "the turn raised":
        monkeypatch.setattr(agent, "chat_step", _raises)
    elif exit_ == "the chat did not load":
        monkeypatch.setattr(agent, "load_session_context", _raises)
    else:
        monkeypatch.setattr(hr, "_apply_channel_history_window", _raises)
    task = _add(tq, "Eine Frage")
    with (open(os.devnull, "w", encoding="utf-8") as nowhere,
          contextlib.redirect_stdout(nowhere), contextlib.redirect_stderr(nowhere)):
        _run_loop(monkeypatch, agent, [], None, _Provider("Gern."), queue=tq,
                  fails=exit_ == "outside the turn's own handler")
    [line] = [e.data["entry"]["message"] for e in _lines(heard, task)]
    assert line.endswith("the details are in VAF's log.") and "/home/user" not in line
    [crash] = logs.glob("crash_*.log")
    kept = crash.read_text(encoding="utf-8")
    assert kept.count(f"chat turn failed, chat {OWNER_SESSION}") == 1
    assert "Traceback (most recent call last)" in kept and "in _raises" in kept
    assert "/home/user/.vaf/data/x.db" in kept


def _crash_logs(monkeypatch, tmp_path):
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))
    return lambda: "".join(p.read_text(encoding="utf-8")
                           for p in (tmp_path / "logs").glob("crash_*.log"))


@pytest.mark.parametrize("queued", ["a session command", "a compaction"])
def test_an_error_nobody_is_told_of_is_no_failed_chat_turn(tq, monkeypatch, tmp_path, queued):
    """A session command and a compaction are no person's turn: nobody reads that the details
    are in the log, and the log names no failed chat turn for them; the same call for a chat
    turn does. MUTATION: keep the error before asking what the task is - red."""
    import vaf.core.headless_runner as hr
    kept = _crash_logs(monkeypatch, tmp_path)
    error = RuntimeError("no")
    task = (enqueue_system_command("RELOAD_CONFIG") if queued == "a session command"
            else tq.add(CHAT, "__COMPACTION__", metadata={"compaction": True}))
    hr._close_unrun_turn(task, "a line", error=error)
    assert kept() == ""
    hr._close_unrun_turn(AgentTask(session_id=CHAT, input_text="a turn"), "a line", error=error)
    assert kept().count(f"chat turn failed, chat {CHAT}") == 1


def test_a_kept_error_hides_the_chats_credentials(monkeypatch, tmp_path):
    """Five credentials in one exception's text: a value the chat has forgotten and one the
    person typed into it, which no form gives away, a key in a URL, a Bearer key, and a bot token
    in a URL's path. The first four are masked and the trace stays. NAMED BOUNDARY: the bot
    token's form is in no table of VAF's, so it stays unless the chat knows the value.
    MUTATION: write the trace as it is - red."""
    import vaf.core.headless_runner as hr
    from vaf.core import forget_secrets
    monkeypatch.setattr(forget_secrets, "_by_session", {})
    monkeypatch.setattr(forget_secrets, "_held_by_session", {})
    kept = _crash_logs(monkeypatch, tmp_path)
    chat, bot = "chat-with-secrets", "bot123456789:AA" + "Example" * 5
    forget_secrets.remember(chat, {"VAF_SECRET_FTP_PASS": "Wq3-forgotten-Zz"})
    assert forget_secrets.hold_typed(chat, "mein Passwort ist Hh5typedVv9")
    try:
        raise ConnectionError(
            f"login Wq3-forgotten-Zz / Hh5typedVv9 at https://x.example/v1?api_key=Zz8qqLm2Xy "
            f"with Bearer tok-1234567890abcdef, https://api.example.org/{bot}/send")
    except ConnectionError as error:
        hr._keep_turn_error(chat, error)
    text = kept()
    for secret in ("Wq3-forgotten-Zz", "Hh5typedVv9", "Zz8qqLm2Xy", "tok-1234567890abcdef"):
        assert secret not in text, secret
    assert "[VAF_SECRET_FTP_PASS]" in text and "api_key=[redacted]" in text
    assert "in test_a_kept_error_hides_the_chats_credentials" in text and bot in text


def test_a_task_of_a_live_call_ends_under_its_own_turn(world, monkeypatch, tq):
    """The call waits for the turn its reply named (the queued task's): the real runner's
    `message_complete` and the queue's departure both carry that id. MUTATION: bind the queued
    turn without its id (`_task_turn_binding`) - red."""
    heard = _heard(monkeypatch)
    task = tq.add(OWNER_SESSION, "Ruf im Hotel an", source="web", metadata={
        "user_scope_id": OWNER.scope, "origin_channel": "voice_call"})
    _run_loop(monkeypatch, world.make(), [], None, _Provider("Gebucht."), queue=tq)
    ends = [(e.type, e.turn_id) for e in heard if e.session_id == OWNER_SESSION
            and e.type in ("message_complete", "turn_left_queue") and e.turn_id == task.turn_id]
    assert ends == [("message_complete", task.turn_id), ("turn_left_queue", task.turn_id)]


def test_a_failing_release_does_not_end_the_worker(world, monkeypatch, tq):
    """The loop's handler releases the turn; when that raises too, the handler still comes to
    its pause and the loop goes on. MUTATION: call `task_done` bare in the handler - red."""
    import vaf.core.headless_runner as hr

    def _broken(*a, **k):
        raise RuntimeError("no")
    monkeypatch.setattr(hr, "_apply_channel_history_window", _broken)
    _add(tq, "Eine Frage")
    monkeypatch.setattr(tq, "task_done", _broken)
    _run_loop(monkeypatch, world.make(), [], None, _Provider("Gern."), queue=tq, fails=True)


def test_an_error_between_two_turns_ends_no_turn(world, monkeypatch, tq):
    """The loop fails between two turns, before it knows of a next one: the turn before ended
    already and is not ended again. The loop still knows that task, and the task says it left.
    MUTATION: end it without asking whether it left (`left_queue`) - red."""
    heard = _heard(monkeypatch)
    task = _add(tq, "Eine Frage")
    # No compaction behind the turn, so the chat turn is the last task this worker had.
    monkeypatch.setattr(tq, "add", lambda *a, **k: None)
    real_get = tq.get

    def _get(*args, **kwargs):
        if task.left_queue:
            raise RuntimeError("the queue broke")
        return real_get(*args, **kwargs)
    monkeypatch.setattr(tq, "get", _get)
    _run_loop(monkeypatch, world.make(), [], None, _Provider("Gern."), queue=tq, fails=True)
    assert [kind for kind, _ in _turn_events(heard, task)] == ["message_complete",
                                                               "turn_left_queue"]


# ── all the ways out at once ────────────────────────────────────────────────────────

_CHATS = tuple(f"chat-{n}" for n in range(6))


def _storm(queue, seed, operations):
    """Three worker threads and a dying one over the real queue, seeded. Returns the broken
    rules: every added turn announced exactly once, `dropped` exactly when no `get` returned
    it, no event while the chat is free, and nothing in flight or queued at the end."""
    added, taken, told, early = {}, set(), {}, []
    guard = threading.Lock()
    broken = []

    def _listener(event):
        if event.type != "turn_left_queue" or event.session_id not in _CHATS:
            return
        with guard:
            told.setdefault(event.data["turnId"], []).append(event.data["dropped"])
        if not event.data["dropped"] and event.session_id not in queue._session_inflight:
            early.append(event.data["turnId"])

    def _worker(name, rng, count):
        held = None
        for _ in range(count):
            op = rng.random()
            sid = rng.choice(_CHATS)
            if op < 0.4:
                task = queue.add(sid, "a turn", priority=rng.choice((5, 10)))
                with guard:
                    added[task.turn_id] = sid
            elif op < 0.65:
                held = queue.get(timeout=0, worker_id=name)      # a held one is missed
                if held is not None:
                    with guard:
                        taken.add(held.turn_id)
            elif op < 0.72 and held is not None:
                queue.task_done(task=held, worker_id=name)
                if rng.random() < 0.3:
                    queue.task_done(task=held, worker_id=name)
                held = None
            elif op < 0.85:
                queue.task_done(worker_id=name)
                held = None
            elif op < 0.93:
                queue.stop_chat(sid)
            elif op < 0.98:
                queue.drop_queued_tasks_for_session(sid, where=lambda t: t.priority == 5)
            else:
                box = {}
                dying = threading.Thread(target=lambda: box.update(got=queue.get(timeout=0)))
                dying.start()
                dying.join()
                if box.get("got") is not None:
                    with guard:
                        taken.add(box["got"].turn_id)

    agent_events.add_event_listener(_listener)
    try:
        workers = [threading.Thread(target=_worker, args=(
            f"w{n}", random.Random(seed * 10 + n), operations // 3)) for n in range(3)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(300)
        for n in range(3):
            while (task := queue.get(timeout=0, worker_id=f"w{n}")) is not None:
                taken.add(task.turn_id)
                queue.task_done(worker_id=f"w{n}")
        # A worker thread's own id may live on in a later thread, so its task is not reaped.
        queue.reset_runtime_state(include_queued=True)
    finally:
        agent_events.remove_event_listener(_listener)
    counts = Counter({turn: len(told.get(turn, ())) for turn in added})
    if set(counts.values()) != {1} or set(told) != set(added):
        broken.append(f"announced {Counter(counts.values())}, {len(set(told) - set(added))} strange")
    wrong = [t for t, dropped in told.items() if dropped != [t not in taken]]
    if wrong:
        broken.append(f"`dropped` is wrong for {len(wrong)} turns")
    if early:
        broken.append(f"{len(early)} events while the chat was free")
    if queue.is_busy() or queue.get_queue_size() or queue._session_inflight:
        broken.append("something is left in the queue")
    return broken, len(added), len(taken)


@pytest.mark.parametrize("seed", (7741, 7742))
def test_no_turn_leaves_untold_or_twice(tq, seed):
    """The seeded storm, 2,000 operations here; TURN_LEFT_FUZZ=<n> for a larger run outside the
    suite. MUTATIONS: drop the publish for a dead worker's task - red; mark no task - red;
    release before the publish - red."""
    operations = int(os.environ.get("TURN_LEFT_FUZZ", "2000"))
    broken, added, taken = _storm(tq, seed, operations)
    print(f"seed {seed}: {operations} operations, {added} turns, {taken} taken")
    assert broken == []
    assert added > operations // 4 and operations // 20 < taken < added


def test_two_thousand_dropped_turns_load_no_chat(tq, monkeypatch):
    """One Stop can drop thousands of turns: their frames go to the chat's own connections,
    which needs no chat file (the lane of `message_complete` loads one per frame).
    MUTATION: put `turn_left_queue` into TERMINAL_SESSION_EVENTS - red."""
    from test_agent_events_web_sink import CHAT_A, _take, web as web_fixture
    from vaf.core.session import SessionManager
    loads = []
    real = SessionManager.load
    monkeypatch.setattr(SessionManager, "load",
                        lambda self, sid, *a, **k: loads.append(sid) or real(self, sid, *a, **k))
    fixture = getattr(web_fixture, "__wrapped__", None) or web_fixture.__pytest_wrapped__.obj
    running = fixture(monkeypatch)
    web = next(running)
    try:
        for _ in range(2000):
            tq.add(CHAT_A, "a turn")
        assert tq.stop_chat(CHAT_A) == (2000, False)
        sent = _take(web)
    finally:
        next(running, None)
    assert {name: len(raw) for name, raw in sent.items()} == {"a": 2000, "b": 0, "a2": 0}
    assert loads == []


# ── the answer to a message ─────────────────────────────────────────────────────────

def _until_frame(sock, wanted, seen):
    while True:
        frame = sock.recv(timeout=10)
        assert frame is not None, f"the connection ended before {wanted}: {seen}"
        seen.append(frame)
        if wanted(frame):
            return frame


def test_a_message_is_answered_with_its_turn(live_service, monkeypatch):
    """The real `/ws` handler: `chat` is answered on the sending connection alone with
    `chat_queued`, naming the turn and the frame's own `client_id`, and before any frame of
    that turn, also when a worker ends it at once; an id that is no UUID comes back empty; a
    message the server refuses, finds empty or cannot take in gets an error that names `chat`
    instead. MUTATIONS: send the answer after another await - red; broadcast it to the chat -
    red; echo the raw `client_id` - red; answer nothing to an empty message, or to one whose
    handling failed - red."""
    from vaf.harness.ws_client import ServiceSocket
    base, token = live_service
    queue, done = TaskQueue(), threading.Event()

    def _worker():
        while not done.is_set():
            task = queue.get(timeout=0.02, worker_id="w1")
            if task is not None and task.input_text.startswith("message"):
                agent_events.publish(None, "message_complete", {"content": ""},
                                     session_id=task.session_id)
                queue.task_done(worker_id="w1")
    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    sock = ServiceSocket.connect(token, base=base, open_timeout=10)
    other = ServiceSocket.connect(token, base=base, open_timeout=10)
    try:
        seen, watched = [], []
        sock.send("new_session")
        chat = _until_frame(sock, lambda f: f["type"] == "history_update"
                            and not f.get("autoLoad"), seen)["sessionId"]
        other.send("load_session", id=chat)
        _until_frame(other, lambda f: f["type"] == "history_update"
                     and f["sessionId"] == chat and not f.get("autoLoad"), watched)
        named = str(uuid.uuid4())
        for n, client in enumerate((named, "not-a-uuid", 7, None)):
            seen.clear()
            fields = {} if client is None else {"client_id": client}
            sock.send("chat", content=f"message {n}", sessionId=chat, **fields)
            _until_frame(sock, lambda f: f["type"] == "turn_left_queue", seen)
            turns = [f for f in seen if f["type"] in ("chat_queued", "turn_left_queue",
                                                      "message_complete")]
            assert [f["type"] for f in turns] == ["chat_queued", "message_complete",
                                                  "turn_left_queue"], turns
            assert turns[0] == {"type": "chat_queued", "sessionId": chat,
                                "turnId": turns[2]["turnId"],
                                "client_id": named if client == named else ""}
            assert_conforms(turns[0])
            assert_conforms(turns[2])
            assert turns[2] == {"type": "turn_left_queue", "sessionId": chat,
                                "turnId": turns[0]["turnId"], "dropped": False}
        _until_frame(other, lambda f: f["type"] == "turn_left_queue"
                     and f["turnId"] == turns[0]["turnId"], watched)
        assert not [f for f in watched if f["type"] == "chat_queued"]
        assert len([f for f in watched if f["type"] == "turn_left_queue"]) == 4

        from vaf.harness import web_server
        real = web_server._ws_session_owner_ok
        try:
            web_server._ws_session_owner_ok = lambda *a, **k: (False, None)
            seen.clear()
            sock.send("chat", content="message", sessionId=chat, client_id=named)
            _until_frame(sock, lambda f: f["type"] == "error", seen)
        finally:
            web_server._ws_session_owner_ok = real
        # Every other way out of the handler answers too, or a client would wait for good.
        sock.send("chat", content="", sessionId=chat, client_id=named)
        empty = _until_frame(sock, lambda f: f["type"] == "error"
                             and f["code"] != "access_denied", seen)
        assert (empty["code"], empty["command"]) == ("invalid_command", "chat")

        def _damaged(*a, **k):
            raise json.JSONDecodeError("damaged", "", 0)
        monkeypatch.setattr(web_server.session_mgr, "load_or_new", _damaged)
        sock.send("chat", content="message", sessionId=chat, client_id=named,
                  editorDocument={"name": "a", "content": "b"})
        failed = _until_frame(sock, lambda f: f["type"] == "error" and f["code"] == "failed", seen)
        assert failed["command"] == "chat"
        # Once the message is queued nothing turns its answer into an error any more: a client
        # would end a message that runs.
        monkeypatch.setattr(web_server.manager.live_view, "set_prompt", _damaged)
        monkeypatch.setattr(web_server, "is_debug_logging_enabled", _damaged)
        after: list = []
        sock.send("chat", content="message", sessionId=chat, client_id=named)
        _until_frame(sock, lambda f: f["type"] == "turn_left_queue", after)
        assert [f["type"] for f in after if f["type"] in ("chat_queued", "error")] == ["chat_queued"]
        sock.send("get_sessions")
        _until_frame(sock, lambda f: f["type"] == "session_list", seen)
        assert not [f for f in seen if f["type"] == "chat_queued"], json.dumps(seen)[:500]
    finally:
        done.set()
        worker.join(5)
        for one in (sock, other):
            one.close()
