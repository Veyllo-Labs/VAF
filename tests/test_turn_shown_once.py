# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A chat opened at any moment shows each turn exactly once.

The runner ends a turn in four steps on its own thread: the end is published, the chat is
stored, the turn leaves the queue (its live record goes), the chat is free. The server opens a
chat in several steps of its own. MEASURED BEFORE, over the orders of the two: a turn was shown
twice when it was stored and still on record, and not at all when it was stored after the read
of the chat and off the record before the replay was read; a finished helper's summary was
replayed again while the next message ran.

What runs here is real: the chat store, the task queue, the live record, the web listener's
recording and broadcast, and the server's own `_open_chat_view`. Only the schedule is ours. The
server stops at every point where another thread could come between (before each read of the
store, the queue and the record, before the subscription) or where its loop can run something
else (while a frame is sent), and the runner takes the steps the plan gives it there. What the
connection was sent is read the way docs/BUILD_YOUR_OWN_UI.md tells a page to read it, and
compared with what a load says once everything is quiet.

Run as a program for the larger draw: `python tests/test_turn_shown_once.py 20000`.
"""
import itertools
import json
import random
import shutil
import sys
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import agent_events
from vaf.core.session import (CREATED_FILES_KEY, TURN_ID_KEY, TURN_ROUNDS_KEY, Message,
                              SessionManager)
from vaf.core.task_queue import TaskQueue
from vaf.harness.live_view import MAX_STRING, LiveViewLedger

SID = "green123456"
BOB = "ab12cd34-0000-4000-8000-000000000001"


class _Pause:
    """One turn of the server's loop."""

    def __await__(self):
        yield


class _Record(LiveViewLedger):
    """The live record, stopping the server before each read."""
    stop = staticmethod(lambda: None)

    def turn_ids(self, session_id):
        self.stop()
        return super().turn_ids(session_id)

    def snapshot(self, session_id, **kw):
        self.stop()
        return super().snapshot(session_id, **kw)


class _Store(SessionManager):
    stop = staticmethod(lambda: None)

    def load(self, *args, **kw):
        self.stop()
        return super().load(*args, **kw)


class _Connection:
    """The browser: every frame it is sent, and the server's loop running on while it sends.
    `stalls`: after which of its frames it takes nothing for so many turns of the loop. What is
    sent meanwhile is written and waits too, first come first served, as uvicorn does it."""

    def __init__(self, world, stalls=None):
        self.world, self.frames, self.stalls = world, [], stalls or {}
        self.closed, self.sending = None, []

    async def send_text(self, text):
        self.frames.append(json.loads(text))
        if self.world.opening is self:
            self.world.stop(loop=True)
        mine, hold = object(), self.stalls.get(len(self.frames), 0)
        self.sending.append(mine)
        while hold > 0 or self.sending[0] is not mine:
            hold -= self.sending[0] is mine
            await _Pause()
        self.sending.pop(0)

    async def close(self, code=1000, reason=None):
        self.closed = code


# ── the runner's side: a program of steps ──────────────────────────────────────────────────

class Turn:
    """One message of a person. `rounds`: the text of each round, a tool between two of them.
    `ends`: "stored", "dropped" (taken out of the line before it ran) or "failed" (its end is
    published and nothing is stored)."""

    def __init__(self, name, tools=0, files=0, rounds=True, answer=True, ends="stored",
                 split=False, prompt=True, quick=False):
        # Of another channel: the live record holds no message of the person's.
        self.prompt = prompt
        # Over before the loop heard anything of it: taken, answered and ended in one step.
        self.quick = quick
        # Its last text went out before its end, on its own (a quick one says all at once).
        self.split = split and not quick
        self.closing = 3 if ends == "stored" else 2     # the steps behind its end
        self.name, self.tools, self.files, self.rounds = name, tools, files, rounds
        self.answer, self.ends = (f"answer {name}" if answer else ""), ends
        self.id = None

    def text(self, number):
        """The text of a round: before each tool, and the answer behind the last."""
        return self.answer if number > self.tools else f"before {number} {self.name}"

    def _said(self, world, number, text):
        event = {"type": "agent_message_update", "role": "assistant", "content": text}
        if self.rounds:
            event["round"] = number
            world.publish(event, self.id)
        elif number > self.tools:       # one bubble for the whole turn
            world.publish(event, self.id)

    def steps(self, world):
        """(on the server's loop only, step). A tool or a stream that runs is seconds away from
        the end; only the end itself can still wait for the loop while the runner goes on."""
        if self.ends == "dropped":
            yield False, lambda: world.queue.drop_queued_tasks_for_session(SID)
            return
        if not self.quick:
            yield True, lambda: world.take(self)
        for number in range(1, self.tools + 1):
            tool = f"{self.name}-{number}"
            yield True, lambda n=number: self._said(world, n, self.text(n))
            yield True, lambda t=tool: world.publish(
                {"type": "tool_update", "subType": "start", "toolId": t, "name": "read_file",
                 "timestamp": t}, self.id)
            if number <= self.files:
                yield True, lambda t=tool: world.announce(f"/w/{t}.txt", self.id)
            yield True, lambda t=tool: world.publish(
                {"type": "tool_update", "subType": "end", "toolId": t, "name": "read_file",
                 "data": f"result {t}", "timestamp": t + "."}, self.id)
        if self.answer and not self.quick:
            yield True, lambda: self._said(
                world, self.tools + 1, self.answer if self.split else self.answer[:4])

        def end():
            if self.quick:
                world.take(self)
            if self.answer and not self.split:
                self._said(world, self.tools + 1, self.answer)
            world.publish({"type": "message_complete", "content": self.answer}, self.id)
        yield False, end
        if self.ends == "stored":
            yield False, lambda: world.save(self)
        yield False, world.leave
        yield False, world.free


class Words:
    """VAF's own words, about a helper that is done: no turn id, a claim instead of a turn."""

    closing = 2

    def __init__(self, name, tools=0, split=False, says=None):
        self.name, self.tools, self.answer = name, tools, says or f"summary {name}"
        self.split = split

    def steps(self, world):
        yield True, lambda: world.queue.try_claim_session(SID)
        if self.tools:
            yield True, lambda: world.publish(
                {"type": "agent_message_update", "content": self.answer[:3]})
            for sub in ("start", "end"):
                yield True, lambda s=sub: world.publish(
                    {"type": "tool_update", "subType": s, "toolId": f"own-{self.name}",
                     "name": "read_file"})
        yield True, lambda: world.publish(
            {"type": "agent_message_update",
             "content": self.answer if self.split else self.answer[:5]})

        def end():
            if not self.split:
                world.publish({"type": "agent_message_update", "content": self.answer})
            world.publish({"type": "message_complete", "content": self.answer})
        # Named boundary: words without an id that the loop records after the chat was stored AND
        # read cannot be told from new ones, so their end is not held back here. On the lane of a
        # room the runner's thread records them itself.
        yield not world.room, end
        yield False, lambda: world.save_words(self)
        yield False, lambda: world.queue.release_session_claim(SID)


# ── the world both sides share ─────────────────────────────────────────────────────────────

class World:
    def __init__(self, server, folder, program, room=False):
        self.server, self.program, self.room = server, program, room
        self.opening, self.stops, self.plan = None, 0, {}
        self.tasks, self.running = [], []   # what the server's loop has to do, and does now
        self.pending, self._leaving = [], None
        self.time = 1_800_000_000.0         # the clock on the wall: a step takes ten seconds
        TaskQueue._instance = None
        # Its own clock, a millisecond per look: some systems' clocks stand still for longer
        # than a step takes here.
        ticks = itertools.count(1)

        def clock():
            return next(ticks) / 1000
        self.queue = TaskQueue()
        self.queue._clock = clock
        self.store = _Store(storage_dir=str(folder))
        self.record = _Record(owner_of=lambda sid: BOB, clock=clock, wall=lambda: self.time)
        self.store.stop = self.record.stop = self.stop
        manager = server.manager
        manager.live_view, server.session_mgr = self.record, self.store
        manager.active_connections, manager.connection_sessions = [], {}
        manager.connection_users, manager._opening = {}, {}
        manager._spawn = self.tasks.append
        server._ws_session_owner_ok = lambda ws, sid, loaded=None, **kw: (True, loaded)
        chat = self.store.new(user_scope_id=BOB, name="chat")
        chat.id = SID
        chat.messages = [Message(role="user", content="earlier"),
                         Message(role="assistant", content="earlier answer")]
        SessionManager.save(self.store, chat)
        for job in program:                 # every message is in the line from the start
            if isinstance(job, Turn):
                job.id = self.queue.add(SID, f"question {job.name}", metadata={}).turn_id
                if job.prompt:
                    self.record.set_prompt(SID, job.id, {
                        "role": "user", "content": f"question {job.name}", "timestamp": "t"},
                        owner=BOB)
        self.todo = [step for job in program for step in self.told(job)]
        # Whether something runs whose end is not out yet: now, and when the history went out.
        self.runs = self.ran = False

    def told(self, job):
        """The job's steps, with a note of when it runs: from its first step to its end."""
        steps = list(job.steps(self))
        for number, (loop, step) in enumerate(steps):
            def run(step=step, runs=number < len(steps) - 1 - job.closing):
                step()
                self.runs = runs and len(steps) > 1
            yield loop, run

    # The runner's steps.
    def take(self, turn):
        assert self.queue.get(timeout=0, worker_id="w1").turn_id == turn.id

    def publish(self, event, turn_id=None):
        if self.room:           # recorded here and now, sent to the account by the loop
            self.server.manager._push_session_update(SID, dict(event, turnId=turn_id))
        else:
            self.pending.append(dict(event, turnId=turn_id))

    def announce(self, path, turn_id):
        chat = SessionManager.load(self.store, SID)
        chat.runtime_state.setdefault(CREATED_FILES_KEY, []).append(
            {"path": path, "name": path[3:], "turnId": turn_id})
        self.store.save(chat)
        self.publish({"type": "file_created", "filePath": path, "title": path[3:]}, turn_id)

    def save(self, turn):
        chat = SessionManager.load(self.store, SID)
        chat.add_message(role="user", content=f"question {turn.name}",
                         metadata={TURN_ID_KEY: turn.id})
        calls = [f"{turn.name}-{n}" for n in range(1, turn.tools + 1)]
        for call in calls:
            chat.add_message(role="assistant", content="", tool_calls=[
                {"id": call, "type": "function",
                 "function": {"name": "read_file", "arguments": "{}"}}])
            chat.add_message(role="tool", content=f"result {call}", tool_call_id=call,
                             name="read_file")
        if turn.answer:
            rounds = [{"round": n, "text": turn.text(n), "tool_call_ids": calls[n - 1:n],
                       "answer": n > turn.tools} for n in range(1, turn.tools + 2)]
            chat.add_message(role="assistant", content=turn.answer, metadata={
                TURN_ID_KEY: turn.id, **({TURN_ROUNDS_KEY: rounds} if turn.rounds else {})})
        self.store.save(chat)

    def save_words(self, words):
        chat = SessionManager.load(self.store, SID)
        chat.add_message(role="assistant", content=words.answer)
        chat.messages[-1].timestamp = datetime.fromtimestamp(self.time).isoformat()
        self.store.save(chat)

    def leave(self):
        """The queue's own `task_done`, held between its two halves: the turn has left, the
        chat is not free yet."""
        left, self._go = threading.Event(), threading.Event()
        self._told = left

        def done():
            self.queue.task_done(worker_id="w1")
        self._leaving = threading.Thread(target=done, daemon=True)
        self._leaving.start()
        assert left.wait(10)

    def free(self):
        self._go.set()
        self._leaving.join(10)
        self._leaving = None

    def heard(self, event):
        """The web listener's word on `turn_left_queue`: the record first, then the viewers."""
        if event.type != "turn_left_queue":
            return
        self.record.turn_left_queue(event.session_id, event.data["turnId"])
        self.pending.append({"type": "turn_left_queue", **event.data})
        if threading.current_thread() is self._leaving:
            self._told.set()
            self._go.wait(10)

    # The schedule.
    def deliver(self):
        """The server's loop runs one turn: every event that waits is recorded and sent, and
        whoever waited for a slow connection looks again."""
        while self.pending:
            self.tasks.append(self.server.manager.session_event_coroutine(SID, self.pending.pop(0)))
            self.turn(self.tasks[-1:])
        self.turn(self.tasks)

    def turn(self, tasks):
        for task in list(tasks):
            if task in self.running or task not in self.tasks:
                continue
            self.running.append(task)
            try:
                task.send(None)
            except StopIteration as done:
                self.tasks.remove(task)
                self.result = done.value
            finally:
                self.running.remove(task)

    def step(self, loop):
        if not self.todo or (self.todo[0][0] and not loop):
            return False
        self.time += 10
        self.todo.pop(0)[1]()
        return True

    def stop(self, loop=False):
        """The server is at a point where the runner can come between."""
        if self.opening is None:
            return
        number, self.stops = self.stops, self.stops + 1
        self.at.append(loop)
        if loop:
            self.deliver()
        for _ in range(self.plan.get(number, 0)):
            if not self.step(loop):
                break
            if loop:
                self.deliver()

    def finish(self):
        while self.step(True):
            self.deliver()
        self.deliver()
        while self.tasks:
            self.deliver()

    def open(self, plan=None, stalls=None, connection=None):
        """One `load_session`, with `plan`: how many steps the runner takes at which stop."""
        connection = connection or _Connection(self, stalls)
        self.server.manager.connection_users[connection] = BOB
        self.opening, self.stops, self.plan, self.at = connection, 0, plan or {}, []
        self.server.manager.active_connections.append(connection)
        self.stop(loop=True)
        seen = self.record.turn_ids(SID)
        loaded = self.store.load(SID)
        opens = self.server._open_chat_view(connection, SID, loaded, seen)
        self.tasks.append(opens)
        self.turn([opens])
        while opens in self.tasks:          # the connection takes its time
            self.stop(loop=True)
        self.opening = None
        return connection


@contextmanager
def worlds(folder):
    """A maker of worlds over the real server module, everything it changes put back."""
    import vaf.harness.web_server as server
    from vaf.harness import web_interface
    names = [(server, "session_mgr"), (server, "_ws_session_owner_ok"),
             (server, "_session_is_active"), (server.manager, "live_view"),
             (server.manager, "active_connections"), (server.manager, "connection_sessions"),
             (server.manager, "connection_users"), (server.manager, "_session_owner_scope"),
             (server.manager, "subscribe_to_session"), (server.manager, "_opening"),
             (server.manager, "_spawn"), (server.manager, "_get_dispatch_loop"),
             (server.manager, "room_route_for_session"), (web_interface, "asyncio"), (web_interface, "_diag_log"),
             (agent_events, "_listeners"),
             (TaskQueue, "_instance")]
    saved = [(owner, name, vars(owner).get(name, None), name in vars(owner))
             for owner, name in names]
    here = {"world": None, "n": 0}
    active, subscribe = server._session_is_active, server.manager.subscribe_to_session

    def _active(sid, besides=()):
        here["world"].stop()
        return active(sid, besides)

    def _subscribe(ws, sid):
        here["world"].stop()
        here["world"].ran = here["world"].runs
        subscribe(ws, sid)
    web_interface._diag_log = lambda line: None         # a line per event, a quarter of the run
    server._session_is_active = _active
    server.manager.subscribe_to_session = _subscribe
    server.manager._session_owner_scope = lambda sid: None
    agent_events._listeners = (lambda event: here["world"].heard(event),)

    server.manager._get_dispatch_loop = lambda: "the loop"
    server.manager.room_route_for_session = lambda sid: (
        ("room-1", BOB) if here["world"].room else None)
    web_interface.asyncio = SimpleNamespace(
        run_coroutine_threadsafe=lambda work, _loop: here["world"].tasks.append(work),
        get_running_loop=lambda: None)

    def make(program, room=False):
        here["n"] += 1
        place = Path(folder) / str(here["n"])
        place.mkdir()
        here["world"] = World(server, place, program, room)
        return here["world"]
    try:
        yield make
    finally:
        for owner, name, value, there in saved:
            if there:
                setattr(owner, name, value)
            elif name in vars(owner):
                delattr(owner, name)


# ── the page's side ────────────────────────────────────────────────────────────────────────

def shown(frames):
    """What a page built from docs/BUILD_YOUR_OWN_UI.md shows after these frames, as counters:
    each text of the agent, each question, each tool with its state, each file. And the turns
    it saw end."""
    blocks, questions, tools, files, over = {}, {}, {}, Counter(), set()
    twice, own, bubble = Counter(), 0, False

    def say(turn, number, text):
        nonlocal own, bubble
        if turn is None:
            own, bubble = (own if bubble else own + 1), True
            blocks[("own", own)] = text
        else:
            if number is None:      # without a round: the turn's last block, or its first
                mine = [key for key in blocks if key[0] == turn]
                number = mine[-1][1] if mine else 0
            blocks[(turn, number)] = text

    def handle(frame):
        nonlocal bubble
        kind, turn = frame["type"], frame.get("turnId")
        if kind == "agent_message_update":
            say(turn, frame.get("round"), frame["content"])
        elif kind == "message_complete":
            if turn is None:
                bubble = False
            else:
                over.add(turn)
                if frame["content"] and not any(key[0] == turn for key in blocks):
                    say(turn, None, frame["content"])
        elif kind == "turn_left_queue":
            over.add(turn)
            if frame["dropped"]:
                questions.pop(turn, None)
        elif kind == "tool_update":
            tool = frame["toolId"]
            if frame["subType"] == "start":
                if tools.get(tool) == "stored":
                    twice[tool] += 1
                tools.setdefault(tool, "runs")
            elif tool in tools:         # an end without its card shows nothing
                tools[tool] = "over"
        elif kind == "file_created":
            if files[frame["filePath"]] and frame["filePath"] in stored_files:
                twice[frame["filePath"]] += 1
            files[frame["filePath"]] = 1

    history = next(f for f in frames if f["type"] == "history_update")
    stored_files = set()
    for n, message in enumerate(history["messages"]):
        turn = message.get("turnId")
        if message["role"] == "user":
            questions[turn or f"old {n}"] = message["content"]
        elif message["role"] == "tool":
            tools[message["toolId"]] = "stored"
        elif message["content"]:
            blocks[(turn or f"old {n}", message.get("round") or 0)] = message["content"]
        for file in message.get("files") or []:
            files[file["path"]] += 1
            stored_files.add(file["path"])
    for frame in frames[frames.index(history) + 1:]:
        for event in (frame["events"] if frame["type"] == "live_replay" else [frame]):
            handle(event)
    return {"texts": Counter(blocks.values()), "questions": Counter(questions.values()),
            "tools": {t: "over" if state == "stored" else state for t, state in tools.items()},
            "files": +files, "twice": +twice, "over": over}


def wrong(world, plan, second=None, stalls=None, viewer=None):
    """What is wrong with the chat as a connection saw it that opened it with `plan`, or None.
    `second`: another load by the same page afterwards, judged alike. `viewer`: a connection that
    has shown the chat all along, and is judged too."""
    connection = world.open(plan, stalls)
    history = next(f for f in connection.frames if f["type"] == "history_update")
    replays = [f for f in connection.frames if f["type"] == "live_replay"]
    if second is not None:
        world.server.manager.connection_sessions.pop(connection)
        found = wrong(world, second, stalls=stalls, viewer=viewer)
        if found:
            return f"the second load: {found}"
        return None
    ran = world.ran
    world.finish()
    quiet = world.open().frames
    if viewer is not None:
        found = _judged(world, viewer.frames, quiet)
        if found:
            return f"the one who watched: {found}"
    bad = []
    if len(replays) != 1:
        bad.append(f"{len(replays)} replays")
    if connection.frames[connection.frames.index(history) + 1]["type"] != "live_replay":
        bad.append("a live frame between the history and its replay")
    # "Working" has to end: by the end of a turn, or by that of VAF's own words.
    later = connection.frames[connection.frames.index(history) + 1:]
    ends = [e for f in later for e in (f["events"] if f["type"] == "live_replay" else [f])
            if e["type"] in ("message_complete", "turn_left_queue")]
    if history["isActive"] and not ends:
        bad.append("active, and nothing ends it")
    if history["live"] and not history["isActive"]:
        bad.append("live without being active")
    if ran and not history["isActive"]:
        bad.append("something runs, and the chat is not active")
    bad.append(_judged(world, connection.frames, quiet))
    return "; ".join(filter(None, bad)) or None


def _judged(world, frames, later):
    """What a page shows after `frames` against what it shows after a quiet load, or None."""
    view, quiet, bad = shown(frames), shown(later), []
    if view["twice"]:
        bad.append(f"twice: {dict(view['twice'])}")
    failed = {j.id for j in world.program if isinstance(j, Turn) and j.ends == "failed"}
    if not failed:
        # A helper's own steps are never stored, so only a live view knows them.
        own = {t for t in view["tools"] if t.startswith("own-")}
        if any(view["tools"][t] != "over" for t in own):
            bad.append("a step of a helper's summary still runs")
        view["tools"] = {t: s for t, s in view["tools"].items() if t not in own}
        # A stored transcript lays out rounds and files on the answer; a turn without one
        # shows neither.
        if any(isinstance(j, Turn) and not j.answer for j in world.program):
            view["files"] = quiet["files"] = {}
            silent = tuple(j.name for j in world.program if isinstance(j, Turn) and not j.answer)
            view["texts"] = Counter({t: n for t, n in view["texts"].items()
                                     if not (t.startswith("before") and t.endswith(silent))})
        if any(isinstance(j, Turn) and not j.prompt for j in world.program):
            # What a person wrote elsewhere reaches a page with the next load, in no live frame.
            view["questions"] = quiet["questions"] = {}
        for part in ("texts", "questions", "tools", "files"):
            if view[part] != quiet[part]:
                bad.append(f"{part}: {dict(view[part])}, and later {dict(quiet[part])}")
    return "; ".join(bad) or None


def _run_to(world, left):
    """The runner takes all but its last `left` steps."""
    while len(world.todo) > left:
        world.step(True)
        world.deliver()


def _steps(*jobs):
    """How many steps the runner takes for these."""
    nobody = SimpleNamespace(leave=None, free=None, room=False)
    return sum(len(list(job.steps(nobody))) for job in jobs)


def _orders(make, program, last, free=False):
    """Every way the runner's last steps can fall between the stops of one load. Returns
    (orders, [(plan, what is wrong)]). `free`: the last step is the freeing of the chat, which
    comes at once, one stop later or behind the load; the others take every place."""
    probe = make(program())
    _run_to(probe, last)
    probe.open()
    stops = probe.stops + 2             # a load that reads the chat once more has two more
    bad, orders = [], 0
    for places in itertools.combinations_with_replacement(range(stops + 1), last - free):
        for more in ((places[-1],), (places[-1] + 1,), (stops,)) if free else ((),):
            plan = dict(Counter(places + more))
            world = make(program())
            _run_to(world, last)
            found = wrong(world, plan)
            orders += 1
            if found:
                bad.append((plan, found))
    return orders, bad


def _draw(rng, make):
    """A drawn program, a drawn moment to begin with, drawn stops for one or two loads."""
    names, program = iter("abc"), []
    for _ in range(rng.choice((1, 1, 2, 2, 3))):
        name = next(names)
        if rng.random() < 0.35:
            program.append(Words(name, tools=rng.randint(0, 1), split=rng.random() < 0.3,
                                 says=rng.choice((None, None, "Done."))))
        else:
            tools = rng.randint(0, 3)
            # A turn that failed without a prompt or a word leaves no trace in the live record,
            # so nothing remembers that it is over in the moment before its chat is free.
            ends = rng.choice(("stored",) * 8 + ("failed",))
            program.append(Turn(name, tools=tools, files=min(tools, rng.randint(0, 2)),
                                rounds=rng.random() < 0.7, answer=rng.random() < 0.9, ends=ends,
                                split=rng.random() < 0.3,
                                prompt=ends == "failed" or rng.random() < 0.8,
                                quick=tools == 0 and rng.random() < 0.2))
    if rng.random() < 0.15:
        program = [job for job in program if not isinstance(job, Words)]
        program.append(Turn("d", ends="dropped"))
    world = make(program, room=rng.random() < 0.2)

    def stalls():
        return {rng.randint(1, 12): rng.randint(1, 6) for _ in range(rng.choice((0, 0, 1, 2, 4)))}
    viewer = world.open(stalls=stalls()) if rng.random() < 0.5 else None
    _run_to(world, rng.randint(0, len(world.todo)))

    def plan():
        out = {}
        for _ in range(rng.randint(1, 5)):
            out[rng.randint(0, 14)] = rng.randint(1, 6)
        return out
    first, second = plan(), (plan() if rng.random() < 0.3 else None)
    slow = stalls()
    found = wrong(world, first, second, slow, viewer)
    return (found, [vars(job) for job in program], first, second, slow,
            viewer.stalls if viewer else None)


# ── the tests ──────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def make(tmp_path):
    with worlds(tmp_path) as maker:
        yield maker


def _none_wrong(result):
    orders, bad = result
    assert orders > 50
    assert not bad, f"{len(bad)} of {orders} orders are wrong, such as " + "\n".join(
        f"{plan}: {found}" for plan, found in bad[:5])


@pytest.mark.parametrize("turn", [dict(tools=1, files=1), dict(split=True)],
                         ids=["text-and-end", "end-alone"])
def test_every_order_of_a_turn_that_ends(make, turn):
    """Its end, the store, the leaving and the freeing against every stop of a load. The end can
    come alone, its text long since on record: a page that is told the end before the text shows
    the end's words, and then the text once more. MUTATIONS: send the live frames of a chat that
    is being opened at once; drop the frames that wait instead of sending them behind the
    replay - red."""
    _none_wrong(_orders(make, lambda: [Turn("a", **turn)], 4, free=True))


def test_a_turn_without_rounds_and_a_message_behind_it(make):
    """The end of a turn that streams one bubble, while the next message waits: the chat stays
    active by that one, and its question stands in the history."""
    def program():
        return [Turn("a", rounds=False), Turn("b")]
    # Of the second turn's steps only the start: it runs while the load goes on.
    behind = _steps(Turn("b"))
    probe = make(program())
    _run_to(probe, behind + 4)
    probe.open()
    bad, orders = [], 0
    for places in itertools.combinations_with_replacement(range(probe.stops + 3), 2):
        for left in (places[-1], places[-1] + 1):
            world = make(program())
            _run_to(world, behind + 4)
            found = wrong(world, dict(Counter((*places, left, left))))
            orders += 1
            if found:
                bad.append((places, left, found))
    _none_wrong((orders, bad))


@pytest.mark.parametrize("split", [False, True], ids=["text-and-end", "end-alone"])
def test_every_order_of_vafs_own_words(make, split):
    """A helper's summary: its end, the store and the freeing against every stop of a load."""
    _none_wrong(_orders(make, lambda: [Words("w", tools=1, split=split)], 3))


def test_stored_words_are_not_repeated_while_the_next_message_waits_or_runs(make):
    """MEASURED BEFORE: every load replayed the finished summary for half an hour, whenever a
    turn waited or ran."""
    world = make([Words("w"), Turn("b")])
    behind = _steps(Turn("b"))
    _run_to(world, behind)
    waits = world.open()
    _run_to(world, behind - 2)              # it runs and has said its first word
    runs = world.open()
    for frames in (waits.frames, runs.frames):
        history = next(f for f in frames if f["type"] == "history_update")
        assert history["isActive"] is True and history["live"] is True
        assert "summary w" in [m["content"] for m in history["messages"]]
    assert [f for f in waits.frames if f["type"] == "live_replay"][0]["events"] == []
    replayed = [f for f in runs.frames if f["type"] == "live_replay"][0]["events"]
    assert [e["content"] for e in replayed] == ["answ"]


@pytest.mark.parametrize("job", [lambda: Turn("a", split=True), lambda: Words("w")],
                         ids=["turn", "own-words"])
def test_every_order_on_the_lane_of_a_room(make, job):
    """A turn that a room ordered: its events are recorded on the runner's thread and go to every
    screen of the account. MUTATIONS: send them past the chat that is being opened; do not say
    what the record has - red."""
    in_a_room = lambda program: make(program, room=True)        # noqa: E731
    _none_wrong(_orders(in_a_room, lambda: [job()], 3))


def test_two_summaries_in_a_row(make):
    """The older one, stored, is not replayed with the newer one, and two that end while the
    history is being sent stay two messages."""
    _none_wrong(_orders(make, lambda: [Words("v"), Words("w")], 3))


def _frames_of(connection, kind):
    return [f for f in connection.frames if f["type"] == kind]


def test_a_chat_that_opens_while_another_connection_is_slow(make):
    """The first connection takes nothing for a while. The event it is sent was recorded before
    the second one opened the chat, which has it in its replay, and got it once more when the
    first one went on. MUTATION: choose the connections one after the other and compare nothing
    with what the replay had - red."""
    for left in range(1, 8):
        world = make([Words("v"), Words("w", tools=1)])
        viewer = world.open(stalls={n: 3 for n in range(3, 12)})
        _run_to(world, left)
        assert wrong(world, {}, viewer=viewer) is None, left
    world = make([Words("v"), Words("w")])
    viewer = world.open(stalls={5: 50})
    _run_to(world, _steps(Words("v"), Words("w")) - 3)      # the first end is on its way
    opened = world.open()
    world.finish()
    ends = [f for f in opened.frames if f["type"] == "message_complete"]
    assert len(_frames_of(opened, "live_replay")[0]["events"]) == 2 and len(ends) == 1
    assert len(_frames_of(viewer, "message_complete")) == 2


def test_a_slow_connection_does_not_hold_the_next_command(make):
    """What waits behind the replay goes out on its own: the load is done, the connection takes
    nothing yet, and a text that grows waits with its newest value only. A forgotten value goes
    out in none of it. MUTATIONS: send what waits before the load is done; keep every frame;
    send what waited as it was - red."""
    from vaf.core import forget_secrets
    world = make([Turn("a", tools=1)])
    _run_to(world, _steps(Turn("a", tools=1)) - 1)
    opened = world.open(stalls={3: 500}, plan={10: 3})
    assert len(opened.frames) == 2 and world.tasks, "what waits holds the command that opened"
    world.deliver()
    assert len(opened.frames) == 3 and world.tasks, "the third frame is still on its way"
    view = world.server.manager._opening[opened]
    for size in range(200):
        world.publish({"type": "agent_message_update", "round": 9, "content": "s3cret " * size}, "t9")
    world.publish({"type": "tool_update", "subType": "end", "toolId": "k", "name": "n",
                   "data": "x" * (MAX_STRING - 6) + "s3cret [truncated]"}, "t9")
    world.deliver()
    before = len(view.waiting)
    assert before < 12 and view.waiting.bytes < 200_000
    old, forget_secrets.session_env = forget_secrets.session_env, lambda sid: {"KEY": "s3cretvalue"}
    try:
        for _ in range(600):
            world.deliver()
    finally:
        forget_secrets.session_env = old
    assert not world.tasks and view.done
    texts = [f["content"] for f in _frames_of(opened, "agent_message_update") if f.get("round") == 9]
    assert texts == ["s3cret " * 199]
    assert "s3cret" not in _frames_of(opened, "tool_update")[-1]["data"]


def test_a_connection_that_takes_too_little_is_closed(make):
    """The frames that wait have limits. Past them the connection is closed, connects again and
    gets the chat as it is; nothing is left behind. MUTATION: no limit - red."""
    from vaf.harness.live_view import Waiting
    from vaf.harness.web_interface import WAITING_BYTES, WAITING_ENTRIES
    world = make([Turn("a")])
    opened = world.open(stalls={1: 0, 2: 0})
    manager = world.server.manager
    view = manager._opening[opened]
    view.done = False                       # as if its replay were still on its way
    for number in range(WAITING_ENTRIES + 5):
        world.publish({"type": "tool_update", "subType": "start", "toolId": f"k{number}",
                       "name": "n", "data": "x" * 100}, "t9")
        world.deliver()
        assert view.waiting.bytes <= WAITING_BYTES and len(view.waiting) <= WAITING_ENTRIES + 1
    assert opened.closed == 1013 and opened not in manager.active_connections
    assert opened not in manager._opening
    # A console's lines and the pictures of a browser push each other out instead.
    waiting = Waiting()
    for number in range(5_000):
        assert waiting.add({"type": "subagent_output_stream", "line": f"{number} " + "x" * 500})
        assert waiting.add({"type": "browser_frame_update", "frame": "y" * 1_000_000})
    assert len(waiting) == 201 and waiting.take(SID)["line"].startswith("4800 ")


def test_what_waits_keeps_its_order_and_its_newest_values():
    """MUTATIONS: a new place for every text; the place of its first value for a state; keep a
    text that was taken back - red."""
    from vaf.harness.live_view import Waiting
    waiting = Waiting()

    def text(content, turn="t1", number=1):
        return {"type": "agent_message_update", "content": content, "turnId": turn, "round": number}
    own = {"type": "agent_message_update", "content": "own"}
    for event in (text("a"), {"type": "coder_state", "loop": 1, "steps": ["s"]},
                  {"type": "tool_update", "subType": "start", "toolId": "k", "turnId": "t1"},
                  text("ab"), text("b", number=2), {"type": "clear_last_assistant", "round": 2},
                  text("c", number=2), own, {**own, "content": "own words"},
                  {"type": "message_complete", "content": "own words"}, own,
                  {"type": "coder_state", "loop": 2, "steps": []},
                  {"type": "turn_left_queue", "turnId": "t1", "dropped": False}):
        assert waiting.add(event)
    out = []
    while waiting:
        event = waiting.take(SID)
        out.append(event.get("content") or event.get("loop") or event["type"])
    assert out == ["ab", "tool_update", "clear_last_assistant", "c", "own words", "own words",
                   "own", 2, "turn_left_queue"]
    assert waiting.bytes == 0 and waiting.take(SID) is None


@pytest.mark.parametrize("event", [
    {"type": "document_preview_wait", "position": 0},
    {"type": "browser_frame_update", "frame": "x" * 1_600_000},
    {"type": "message_complete", "content": "said"}, {"type": "status_update", "status": "x"}],
    ids=lambda event: event["type"])
def test_a_frame_the_record_does_not_keep_still_arrives(make, event):
    """Sent while the history is on its way. MUTATION: go by the kind of the event - red."""
    world = make([])
    world.todo = [(True, lambda: world.pending.append(dict(event)))]
    connection = world.open({7: 1})
    world.finish()
    late = [f for f in connection.frames if f["type"] == event["type"]]
    assert len(late) == 1, late


def test_a_record_of_unknown_owner_costs_no_live_frame(make):
    """Its events are in no replay. MUTATION: do not ask whose record it is - red."""
    world = make([Words("w")])
    world.record._owner_of = lambda sid: None
    assert wrong(world, {7: 3}) is None


def test_two_summaries_of_the_same_words(make):
    """"Done." twice: the stored first one is no proof that the second one is stored. MUTATION:
    compare the words alone - red."""
    _none_wrong(_orders(make, lambda: [Words("v", says="Done."), Words("w", says="Done.")], 3))
    # Both in the time the history takes, the chat free before and after.
    world = make([Words("u", says="Done."), Words("v", says="Done."), Words("w", says="Done.")])
    _run_to(world, _steps(Words("v"), Words("w")))
    assert wrong(world, {7: 20}) is None
    # And stored long ago, its live record gone.
    world = make([Words("v", says="Done."), Turn("b"), Words("w", says="Done.")])
    _run_to(world, 2)                       # the second has ended and is not stored
    frames = world.open().frames
    assert frames[0]["isActive"] is True
    assert [e.get("content") for e in frames[1]["events"]] == ["Done.", "Done."]
    assert "_saidAt" not in json.dumps(frames)


def test_a_turn_nobody_heard_of_before_it_was_over(make):
    """Of another channel, without a prompt on record, and all of it between two moments of the
    server's loop: its events reach the page behind the subscription."""
    _none_wrong(_orders(make, lambda: [Turn("a", prompt=False, quick=True)], 4, free=True))


def test_the_end_of_vafs_own_words_is_not_said_twice(make):
    """The first summary ends while the history is being sent and the second one has begun: sent
    again behind the replay, that end would close the second one's message, and the record keeps
    an end for each of the two. MUTATIONS: let it wait like the end of a turn; one end for all
    of VAF's own words - red."""
    program = [Words("v", tools=1), Words("w", tools=1)]
    history = 7                                     # the stop at which the history is sent
    for before in range(1, _steps(program[0])):
        for steps in range(1, _steps(*program)):
            world = make(program)
            _run_to(world, _steps(*program) - before)
            assert wrong(world, {history: steps}) is None, (before, steps)


def test_a_second_summary_that_has_said_nothing_yet_keeps_the_chat_active(make):
    """The stored end of the first one is no end of the second. MUTATION: take the stored words
    for the end of whatever claim holds the chat - red."""
    world = make([Words("v"), Words("w")])
    _run_to(world, _steps(Words("w")) + 1)          # stored, and still held by its own claim
    first = next(f for f in world.open().frames if f["type"] == "history_update")
    _run_to(world, _steps(Words("w")) - 1)          # the second claim
    second = next(f for f in world.open().frames if f["type"] == "history_update")
    assert (first["isActive"], second["isActive"]) == (False, True)


def test_words_the_store_never_got_are_replayed_while_something_runs(make):
    """As before: a summary cut at the record's limit matches nothing, and nothing is hidden
    that the transcript does not hold."""
    long = Words("w")
    long.answer = "long " * MAX_STRING
    world = make([long, Turn("b")])
    _run_to(world, _steps(Turn("b")) - 2)
    frames = world.open().frames
    replayed = [f for f in frames if f["type"] == "live_replay"][0]["events"]
    assert [e["type"] for e in replayed] == [
        "agent_message_update", "message_complete", "agent_message_update"]


def test_a_value_forgotten_while_the_chat_is_sent_does_not_come_back(make, monkeypatch):
    """The replay is read from the record behind the history, so it has what the forget left
    there, also of a text that the size limit had cut in the middle of the value. MUTATION:
    build the replay before the history is sent - red."""
    from vaf.core import forget_secrets
    words = Words("w")
    words.answer = "x" * (MAX_STRING - 6) + "s3cretvalue"
    world = make([words])
    _run_to(world, 2)                       # it has ended, nothing is stored
    forgotten = {}
    monkeypatch.setattr(forget_secrets, "session_env", lambda sid: dict(forgotten))

    class _Forgets(_Connection):
        async def send_text(self, text):
            await super().send_text(text)
            if self.frames[-1]["type"] == "history_update":
                forgotten["KEY"] = "s3cretvalue"
                world.record.scrub(SID, forgotten)
    connection = _Forgets(world)
    world.open(connection=connection)
    replay = connection.frames[1]
    assert [e["type"] for e in replay["events"]] == ["agent_message_update", "message_complete"]
    assert "[KEY]" in json.dumps(replay) and "s3cret" not in json.dumps(replay)


def test_a_turn_that_is_not_stored_is_replayed_with_its_end(make):
    """Its prompt, its rounds, its tool cards and its end; the chat is active and live."""
    world = make([Turn("a", tools=1)])
    _run_to(world, 3)                       # the end is out, nothing is stored
    frames = world.open().frames
    history = next(f for f in frames if f["type"] == "history_update")
    assert history["isActive"] is True and history["live"] is True
    assert history["messages"][-1]["content"] == "question a"
    replayed = [f for f in frames if f["type"] == "live_replay"][0]["events"]
    assert [(e["type"], e.get("subType"), e.get("content")) for e in replayed] == [
        ("agent_message_update", None, "before 1 a"), ("tool_update", "start", None),
        ("tool_update", "end", None), ("agent_message_update", None, "answer a"),
        ("message_complete", None, "answer a")]


def test_a_turn_that_ended_without_being_stored_does_not_keep_the_chat_busy(make):
    """It failed: the queue holds it for a moment more, and no end of it can come any more."""
    world = make([Turn("a", ends="failed")])
    _run_to(world, 1)                       # it left, the chat is not free yet
    assert world.queue.is_busy_for_session(SID)
    history = next(f for f in world.open().frames if f["type"] == "history_update")
    assert history["isActive"] is False and history["live"] is False


def test_what_a_view_keeps_of_a_leaving_turn(make):
    """`keep_leaving`: only from a record of the chat's owner, scrubbed with the record, gone
    with the chat, and nothing is kept once the view is sent."""
    record = LiveViewLedger(owner_of=lambda sid: BOB)
    said = {"type": "agent_message_update", "content": "the key is s3cretvalue", "round": 1,
            "turnId": "t1"}
    with record.keep_leaving(SID, BOB) as mine, record.keep_leaving(SID, "somebody") as other:
        record.record(SID, dict(said))
        record.turn_left_queue(SID, "t1")
        assert [e["content"] for e in mine.events] == [said["content"]] and other.events == []
        # A value that the 64 KB limit cut in the middle is found by its start.
        cut = "x" * (MAX_STRING - 6) + "s3cretvalue"
        record.record(SID, dict(said, content=cut, turnId="t0"))
        record.turn_left_queue(SID, "t0")
        assert "s3cret" in mine.events[-1]["content"]
        record.scrub(SID, {"KEY": "s3cretvalue"})
        assert "s3cret" not in json.dumps(mine.events)
        del mine.events[1:]
        record.record(SID, {"type": "message_complete", "content": "late", "turnId": "t1"})
        assert [e["type"] for e in mine.events] == ["agent_message_update", "message_complete"]
        record.forget(SID)
        assert mine.events == []
        # A connection that takes its history slowly cannot make it grow without end.
        for number in range(40):
            record.record(SID, dict(said, content=f"{number:02} " + "x" * 60_000, turnId="t2"))
            record.turn_left_queue(SID, "t2")
        assert mine.events[-1]["content"].startswith("39")
        assert len(json.dumps(mine.events)) < 2_200_000
    assert record._keeping == {}


SEED, DRAWS = 812, 300


def test_drawn_programs_and_moments(make):
    """One to four turns and summaries, one or two loads, each at a drawn moment. A failure
    names its draw. Outside the suite 20,000 draws of the same seed were run."""
    rng = random.Random(SEED)
    for number in range(DRAWS):
        found, *drawn = _draw(rng, make)
        assert not found, f"draw {number}: {found}\n{drawn}"


if __name__ == "__main__":
    draws, seed = int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else SEED
    with tempfile.TemporaryDirectory() as scratch, worlds(scratch) as maker:
        rng, mismatches = random.Random(seed), 0
        for number in range(draws):
            found, *drawn = _draw(rng, maker)
            shutil.rmtree(Path(scratch), ignore_errors=True)
            Path(scratch).mkdir(exist_ok=True)
            if found:
                mismatches += 1
                if mismatches <= 10:
                    print(f"draw {number}: {found}\n{drawn}", flush=True)
        print(f"{draws} draws, seed {seed}: {mismatches} mismatches")
        sys.exit(bool(mismatches))
