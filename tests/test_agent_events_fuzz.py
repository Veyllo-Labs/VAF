# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Fuzz: the listener registry of the event port under threads that publish while others add
and remove listeners.

Each draw is a seeded schedule of 2 to 4 threads. A publishing thread sends 1 to 20 events,
mixed ``emit`` and ``publish``, on its own agent or on one shared by all; a churning thread
adds and removes process and agent listeners (some raise, some edit their event, some remove
themselves). Every registration and every publish is stamped with a global counter, and the
oracle reads those intervals:

* nothing escapes ``emit`` or ``publish``;
* a listener added before a publish started and not removed before it returned hears that
  event exactly once;
* a listener whose removal returned before a publish started never hears it;
* per publishing thread, a listener sees that thread's events in the order they were sent;
* every event's ``data`` equals what was published, whatever another listener did to its copy;
* the agent's sink never hears a UI-only type.

``VAF_FUZZ_DRAWS`` (default 300) and ``VAF_FUZZ_SEED`` (default 559) size a larger run outside
the suite. A failing draw is reported with its seed and draw number and becomes a row of
``_REGRESSIONS``.
"""
import itertools
import os
import random
import threading
from types import SimpleNamespace

import pytest

from vaf.core import agent_events

_DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
_SEED = int(os.environ.get("VAF_FUZZ_SEED", "559"))

# (seed, draw) pairs that once failed; replayed first on every run.
_REGRESSIONS: list = []

_UI_ONLY = ("tool_update", "context_status", "context_checkpoint")
_SLOT_TYPES = ("tool_start", "tool_end", "round_start")


@pytest.fixture(autouse=True)
def _no_process_listeners(monkeypatch):
    monkeypatch.setattr(agent_events, "_listeners", ())


class _Clock:
    def __init__(self):
        self._lock = threading.Lock()
        self._count = itertools.count(1)

    def tick(self):
        with self._lock:
            return next(self._count)


class _Listener:
    """Records (thread, seq, data) per event; behaviour picked by the draw."""

    def __init__(self, name, kind, clock, scope):
        self.name, self.kind, self.clock, self.scope = name, kind, clock, scope
        self.heard = []
        self.added = None       # tick after add returned
        self.removed = None     # tick before remove was called (self-removal included)
        self.removed_done = None
        self._lock = threading.Lock()

    def __call__(self, event):
        with self._lock:
            self.heard.append((event.data["thread"], event.data["seq"], event.data, event.type))
        if self.kind == "raise":
            raise RuntimeError("listener failure")
        if self.kind == "mutate":
            event.data["nested"]["v"].append("edited")
            event.data["seq"] = -1
        if self.kind == "self_remove" and self.removed is None:
            self.removed = self.clock.tick()
            self.scope.remove(self)
            self.removed_done = self.clock.tick()


class _ProcessScope:
    def add(self, listener):
        agent_events.add_event_listener(listener)

    def remove(self, listener):
        agent_events.remove_event_listener(listener)


class _AgentScope:
    def __init__(self, agent):
        self.agent = agent

    def add(self, listener):
        agent_events.add_agent_listener(self.agent, listener)

    def remove(self, listener):
        agent_events.remove_agent_listener(self.agent, listener)


def _run_draw(seed, draw):
    rng = random.Random(f"{seed}:{draw}")
    clock = _Clock()
    slot_seen = []
    shared = SimpleNamespace(_event_sink=slot_seen.append, current_session_id="shared")
    n_threads = rng.randint(2, 4)
    n_publishers = rng.randint(1, n_threads - 1)
    publishes = []          # (thread, seq, agent, start, end, data)
    listeners = []          # (listener, scope_agent or None)
    errors = []
    plock = threading.Lock()
    llock = threading.Lock()
    agents = {}

    def publisher(t):
        own = SimpleNamespace(_event_sink=slot_seen.append, current_session_id=f"own-{t}")
        agents[t] = own
        local = random.Random(rng.random())
        for seq in range(local.randint(1, 20)):
            agent = shared if local.random() < 0.5 else own
            data = {"thread": t, "seq": seq, "nested": {"v": [seq]}}
            start = clock.tick()
            try:
                if local.random() < 0.5:
                    agent_events.emit(agent, {"type": local.choice(_SLOT_TYPES), **data})
                else:
                    agent_events.publish(agent, local.choice(_UI_ONLY), data)
            except BaseException as exc:          # noqa: BLE001 - the oracle wants all
                errors.append(exc)
            end = clock.tick()
            with plock:
                publishes.append((t, seq, agent, start, end, data))

    def churner(c):
        local = random.Random(rng.random())
        for i in range(local.randint(1, 8)):
            kind = local.choice(("plain", "raise", "mutate", "self_remove"))
            target = local.choice(("process", "shared"))
            scope = _ProcessScope() if target == "process" else _AgentScope(shared)
            lst = _Listener(f"{c}-{i}", kind, clock, scope)
            scope.add(lst)
            lst.added = clock.tick()
            with llock:
                listeners.append((lst, None if target == "process" else shared))
            if local.random() < 0.5 and lst.removed is None:
                lst.removed = clock.tick()
                scope.remove(lst)
                lst.removed_done = clock.tick()

    threads = [threading.Thread(target=publisher, args=(t,)) for t in range(n_publishers)]
    threads += [threading.Thread(target=churner, args=(c,))
                for c in range(n_threads - n_publishers)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)

    problems = []
    if errors:
        problems.append(f"escaped: {errors[:2]}")
    if [e for e in slot_seen if e.get("type") in _UI_ONLY]:
        problems.append("the slot heard a UI-only type")
    by_key = {(p[0], p[1]): p for p in publishes}
    for lst, scope_agent in listeners:
        heard_keys = [(h[0], h[1]) for h in lst.heard]
        if scope_agent is not None:
            foreign = [k for k in heard_keys if by_key[k][2] is not scope_agent]
            if foreign:
                problems.append(f"{lst.name} heard another agent's events {foreign[:3]}")
        for t, seq, agent, start, end, data in publishes:
            if scope_agent is not None and agent is not scope_agent:
                continue
            count = heard_keys.count((t, seq))
            registered_throughout = (lst.added is not None and lst.added < start
                                     and (lst.removed is None or lst.removed > end))
            gone_before = lst.removed_done is not None and lst.removed_done < start
            if registered_throughout and count != 1:
                problems.append(f"{lst.name} heard {t}/{seq} {count} times")
            if gone_before and count:
                problems.append(f"{lst.name} heard {t}/{seq} after its removal")
        for t in range(n_publishers):
            seqs = [h[1] for h in lst.heard if h[0] == t]
            if seqs != sorted(seqs):
                problems.append(f"{lst.name} heard thread {t} out of order: {seqs}")
        for thread, seq, data, _ in lst.heard:
            if data["nested"]["v"][:1] != [seq] or len(data["nested"]["v"]) > 2:
                problems.append(f"{lst.name} saw edited data {data}")
            if lst.kind != "mutate" and data != {"thread": thread, "seq": seq,
                                                  "nested": {"v": [seq]}}:
                problems.append(f"{lst.name} saw another listener's edit {data}")
    return problems


def test_regressions():
    for seed, draw in _REGRESSIONS:
        assert _run_draw(seed, draw) == [], (seed, draw)


def test_the_registry_holds_under_threads():
    failures = []
    for draw in range(_DRAWS):
        problems = _run_draw(_SEED, draw)
        agent_events._listeners = ()
        if problems:
            failures.append((draw, problems[:3]))
            if len(failures) >= 3:
                break
    assert not failures, f"seed {_SEED}: {failures}"
