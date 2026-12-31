# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A fair waiting queue in front of a scarce resource: one person with many requests no
longer holds up the others, and whoever waits learns where they stand.

Three pieces, stdlib only, exported on the facade (``vaf.ResourceQueue`` and friends):

- :class:`FairOrder` is the ORDER alone: waiting items grouped by a key (a person), FIFO
  within a key, and the next item always taken from the key that was served least
  recently, which is round robin across people. No threads, no clock: kept apart from
  admission so a dispatcher with workers of its own (one that hands tasks out instead of
  holding a caller) can use the same order.
- :class:`ResourceQueue` is admission: ``with queue.slot(key): ...`` holds one of the
  resource's slots for the length of a blocking call. A free slot with nobody waiting is
  granted at once (the fast path); otherwise the caller waits in fair order, is told its
  place (:class:`WaitInfo`), and leaves with :class:`QueueBusy` when the queue is full,
  its deadline passes, or its ``cancelled()`` turns true. Two extensions: ``admit(running)``
  adds a condition of the resource's own to the slot count (free memory), asked again on
  every poll tick of a waiter (a tick that lets nobody in wakes nobody); and
  ``queue.lease(key)`` takes the same admission as a :class:`Lease` object that holds the
  slot across calls and is released once, from any thread, instead of a ``with`` block.
  ``lease.admitted`` is what ``admit`` answered when it let the lease in: a condition that
  decides on a snapshot of its settings returns the snapshot, and the holder runs on
  exactly what was admitted.
- :func:`resource_queue` / :func:`queue_metrics`: one queue per resource name per
  process (a second registration with other numbers is an error, never a silent change
  of the limits the first one declared), and its numbers (length, wait and service time, refusals) for the health
  check. The metrics carry counts only, never a key, and leave out a queue registered
  with ``listed=False`` (one only its one person waits in, named after that person).

Why one slot is right for the speech containers, measured on a 16-core machine with the
containers healthy: three concurrent STT requests each took 1.84-1.94 s against 0.54-0.61 s
alone, and three TTS requests 3.11-3.19 s against 1.05 s, all three finishing together.
Neither container runs anything in parallel; they share the CPU. One after another the
three STT requests finish at 0.6 / 1.2 / 1.8 s: the first caller is answered three times
sooner and the last no later.

The rules a caller relies on:

- ``cancelled`` is consulted only while WAITING. An uncontended call never asks it, so a
  hang-up can only cancel work that has not started.
- A thread may not take a second slot of a queue it already holds (``RuntimeError``):
  with one slot that would wait on itself forever. Slots of DIFFERENT queues nest fine.
- ``on_wait(WaitInfo)`` fires once on entering the queue, again whenever the place
  changes, and with position 0 when the slot is granted after a wait. It never fires on
  the fast path. An exception in it is swallowed: a broken display never stops the wait.
- A :class:`WaitInfo` carries the caller's own place and wait, nothing about anyone else.
- No key (None) is one person: the canonical "default", the local admin's bucket. A lane
  that serves many people (a channel bridge, a server route) must pass each person's scope,
  or they all share that one bucket and its ``max_waiting_per_key``.

Named boundaries, each with the measurement that supports it:

- Per process. A CLI dictation and the web server share the STT container by processor
  sharing, exactly as before (measured 3.0x per request at three concurrent). The server
  process carries every web user, the voice call and the channel bridges, which is where
  contention arises.
- No async admission (``await slot_async``). A waiting speech caller already held an
  executor thread inside its HTTP call before this queue existed; three concurrent STT
  calls held three threads for 1.84 s each (5.5 thread-seconds), in the queue the same
  batch finishes in 3.6. ``max_waiting`` caps the waiters per resource, and
  ``max_waiting_per_key`` caps one person's share of them, so nobody can fill the queue
  and lock the others out (several tabs or sockets of one account would otherwise do it).
- No scale-out of the speech containers and no overflow to an API provider when a queue
  is long: both wait for a pilot that measures the need. The API speech lanes are not
  gated (no local resource), only measured, so that decision has its numbers.
- The admin "test voice" proxy (``/api/tts/synthesize``) is one click by an admin, not a
  product lane, and stays outside.
- Embeddings (ONNX MiniLM) and speaker ID (sherpa-onnx) run in-process in milliseconds,
  with a lock only around the model load.
- llama.cpp slots shared by sub-agents and the coder across processes: llama-server
  queues internally, and no cross-process primitive exists; the server's own chat turns
  wait in TaskQueue (vaf/core/task_queue.py), which takes turns by person on FairOrder.
  vLLM batches with its own scheduler; its waiting count is read for the health row.
  llama-server runs without ``--metrics``, so its waiting count is not read.
- Not in the chat-turn queue: thinking and automation runs (their own Agent in their own
  thread; a thinking run on the local model already yields to every queued or running
  turn, and moving automations in would change their timeout, room binding and tool
  stripping, a change of its own) and the voice call reply (a live call cannot wait
  behind a chat turn; it refuses as busy while the local model is exclusive). Channel
  turns get the fair order but no waiting message, which would be an extra outbound
  message on someone's messenger. TaskQueue has no cap per person and never refuses: a
  dropped chat message is worse than a wait, and the round robin bounds one person's
  cost to another at one turn per round per band.
- The browser agent's runs wait in one queue per browser container
  (``browser:<container>``, in vaf/tools/browser_agent.py) and the document preview in
  ``gotenberg`` (vaf/harness/web_server.py; Gotenberg converts one document at a time,
  measured 0.20 / 0.39 / 0.59 s for three at once against 0.21 s alone). An attachment whose
  pages are made again waits in ``attachment-page`` before its file is read, and holds that
  turn while it waits in ``gotenberg``, never the other way round. A per-user
  browser instance's queue is unlisted: its name is a scope hash. Per process, like every
  queue here: a spawned browser child does not share its parent's queue, and across
  processes the browser's holder record answers busy. No live place is shown for a
  waiting browser run: the browser window opens on the run's first frame, and a console
  line would land in a window that is still closed; the model gets the place in the busy
  text. The browser queues admit one person at a time (``one_key_at_a_time``): the
  shared container has one cookie jar and one Downloads folder, so two people's runs
  side by side would clear each other's browser and mix their downloads; runs of one
  person share the slots only within one group (``slot(group=...)``): the same saved
  login session, while a clean-start run runs alone, because its start clears the jar
  under every other run. The preview upload awaits inline in its socket's loop, as it
  did around the HTTP call, so a disconnect does not cancel it; the 15 s wait bounds it.
- Excel, Word and PowerPoint files are read in a worker process each
  (vaf/core/workbook_pool.py), all admitted in ``workbook``, since they share one memory
  budget: eight slots, 12 waiting, 3 of them per person, a 15 s wait, and an
  ``admit`` that holds the memory reservation of every running worker (the shared rule in
  vaf/core/memory_admission.py). A streamed workbook keeps its worker, and so its slot, in
  a ``lease`` until it is closed. The callers pass the person's scope as ``queue_key``;
  the spreadsheet viewer's route (``/api/file/xlsx-model``) is one, one load per page.
  NAMED BOUNDARY: fairness is among the WAITING. One person may hold every running slot
  (two slow loads of one person with two slots: the next person was refused after the 15 s
  wait, at place 1); on a small host ``auto`` gives one slot. A slot is held for the
  worker's start (its own deadline), each request (each bounded by the worker's timeout,
  60 s) and, for ``read`` and ``edit``, the load repeated in this process afterwards, which
  no timeout bounds; a stream holds its slot until it is closed, each request bounded by the
  timeout and its worker by four times that in CPU. A per-person share of the running slots
  is not built until a host measures the need.
- The browser pool start never waits (admit, or fall back to the shared container);
  sandbox environments are per-person containers; admin jobs (repair, backup, update)
  refuse a second job, which is correct for them; mail and calendar sync run in the
  background where nobody waits live.
"""
from __future__ import annotations

import itertools
import math
import threading
import time
import weakref
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, Hashable, List, Optional, Tuple

__all__ = ["FairOrder", "QueueBusy", "ResourceQueue", "WaitInfo", "queue_metrics",
           "resource_queue"]

# The metrics window: what `vaf health` and the admin endpoint summarize.
METRICS_WINDOW_S = 15 * 60
_MAX_SAMPLES = 500
# Serve stamps kept for keys that wait no longer. Dropping the OLDEST stamps preserves the
# order: a dropped key ranks as never served, which it would have ranked near anyway.
_MAX_STAMPS = 1024


class FairOrder:
    """Waiting items in round-robin order across keys, FIFO within a key.

    ``pop()`` takes the head of the key that was served least recently; a key never
    served comes first, and ties go to the earliest-arrived head. The serve stamp is a
    counter, so no clock is involved and the order is deterministic.

    A dispatcher whose items can be blocked for a while (a chat whose previous turn still
    runs) passes ``pop(eligible=...)``: only eligible items take part, and the blocked
    ones keep their places for later. ``items()`` and ``copy()`` let it compute every
    waiting item's place without touching the real order.

    A KeyboardInterrupt inside a method leaves the order usable: every change of
    ``_queues``, which alone decides who waits, is one step, so a key never stands there
    with nobody behind it. ``_key_of`` is only the way to an item's key: it knows every
    waiting item and, after an interrupt, perhaps one that waits no longer.
    """

    def __init__(self) -> None:
        self._queues: Dict[Hashable, Deque[Tuple[int, Any]]] = {}
        self._key_of: Dict[int, Hashable] = {}
        self._served: Dict[Hashable, int] = {}
        self._arrivals = 0
        self._stamp = 0

    def push(self, key: Hashable, item: Any) -> None:
        if any(waiting is item for _, waiting in self._queue_of(item)):
            raise ValueError("this item is already waiting")
        self._arrivals += 1
        self._key_of[id(item)] = key
        q = self._queues.get(key)
        if q is None:
            self._queues[key] = deque([(self._arrivals, item)])
        else:
            q.append((self._arrivals, item))

    def _queue_of(self, item: Any):
        """The queue of the key this item was pushed under; empty when it never was."""
        return self._queues.get(self._key_of.get(id(item)), ())

    def _rank(self, served: Dict[Hashable, int], queues) -> Hashable:
        return min(queues, key=lambda k: (served.get(k, 0), queues[k][0][0]))

    def head(self) -> Any:
        """The item ``pop()`` would take, left where it is; only while something waits."""
        return self._queues[self._rank(self._served, self._queues)][0][1]

    def pop(self, eligible: Optional[Callable[[Any], bool]] = None) -> Any:
        """The next item in fair order; IndexError when nothing waits.

        With ``eligible``, only the items it accepts take part: among the keys holding one,
        the least recently served wins (ties: whose first eligible item arrived first), and
        that key's first eligible item is taken. The others keep their places, and
        IndexError comes when no waiting item is eligible.
        """
        if not self._queues:
            raise IndexError("nothing waits")
        if eligible is None:
            key = self._rank(self._served, self._queues)
            index = 0
        else:
            found = self._find(eligible)
            if found is None:
                raise IndexError("nothing eligible waits")
            key, index = found
        q = self._queues[key]
        _, item = q[index]
        if len(q) == 1:
            del self._queues[key]
        else:
            del q[index]
        self._key_of.pop(id(item), None)
        self._stamp += 1
        self._served[key] = self._stamp
        self._trim()
        return item

    def _find(self, eligible: Callable[[Any], bool], first: bool = False
              ) -> Optional[Tuple[Hashable, int]]:
        """(key, index) of the item ``pop(eligible)`` would take; with ``first``, of ANY
        eligible item (enough to know one exists). None when no item is eligible."""
        best: Optional[Tuple[Tuple[int, int], Hashable, int]] = None
        for k, q in self._queues.items():
            for i, (arrival, candidate) in enumerate(q):
                if eligible(candidate):
                    if first:
                        return k, i
                    rank = (self._served.get(k, 0), arrival)
                    if best is None or rank < best[0]:
                        best = (rank, k, i)
                    break
        return None if best is None else (best[1], best[2])

    def has_eligible(self, eligible: Optional[Callable[[Any], bool]] = None) -> bool:
        """Whether ``pop(eligible)`` would find an item, without taking it."""
        if eligible is None:
            return bool(self._queues)
        return self._find(eligible, first=True) is not None

    def remove_where(self, predicate: Callable[[Any], bool]) -> List[Any]:
        """Take out every waiting item the predicate accepts, in one pass (a Stop that drops
        all of a chat's turns); returns them in arrival order."""
        taken: List[Tuple[int, Any]] = []
        for key in list(self._queues):
            kept: Deque[Tuple[int, Any]] = deque()
            for entry in self._queues[key]:
                (taken if predicate(entry[1]) else kept).append(entry)
            if kept:
                self._queues[key] = kept
            else:
                del self._queues[key]
        for _, item in taken:
            self._key_of.pop(id(item), None)
        if taken:
            self._trim()
        return [item for _, item in sorted(taken, key=lambda e: e[0])]

    def remove(self, item: Any) -> bool:
        """Take a waiting item out (a timeout, a cancel). False when it is not waiting."""
        q = self._queue_of(item)
        entry = next((e for e in q if e[1] is item), None)
        if entry is not None:
            if len(q) == 1:
                del self._queues[self._key_of[id(item)]]
            else:
                q.remove(entry)
        self._key_of.pop(id(item), None)
        if entry is None:
            return False
        self._trim()
        return True

    def position(self, item: Any) -> int:
        """The 1-based place in the order ``pop()`` would follow; 0 when not waiting."""
        if id(item) not in self._key_of:
            return 0
        queues = {k: deque(v) for k, v in self._queues.items()}
        served = dict(self._served)
        stamp = self._stamp
        place = 0
        while queues:
            key = self._rank(served, queues)
            _, head = queues[key].popleft()
            if not queues[key]:
                del queues[key]
            place += 1
            if head is item:
                return place
            stamp += 1
            served[key] = stamp
        return 0

    def waiting_for(self, key: Hashable) -> int:
        """How many items of this key wait."""
        q = self._queues.get(key)
        return len(q) if q else 0

    def keys_waiting(self) -> int:
        """How many keys have something waiting: a count, never who."""
        return len(self._queues)

    def items(self) -> List[Any]:
        """Every waiting item, in arrival order."""
        entries = [entry for q in self._queues.values() for entry in q]
        return [item for _, item in sorted(entries, key=lambda e: e[0])]

    def copy(self, limit: Optional[int] = None) -> "FairOrder":
        """An independent order with the same items, serve history and counters (the items
        themselves are shared): for working out places without moving anyone. With
        ``limit``, each key keeps only its first ``limit`` items, which is all the next
        ``limit`` pops can reach: the cost of the copy no longer grows with one key's
        backlog."""
        twin = FairOrder()
        if limit is None:
            twin._queues = {k: deque(q) for k, q in self._queues.items()}
            twin._key_of = dict(self._key_of)
        else:
            twin._queues = {k: deque(itertools.islice(q, max(1, int(limit))))
                            for k, q in self._queues.items()}
            twin._key_of = {id(item): k for k, q in twin._queues.items() for _, item in q}
        twin._served = dict(self._served)
        twin._arrivals = self._arrivals
        twin._stamp = self._stamp
        return twin

    def __len__(self) -> int:
        return sum(map(len, self._queues.values()))

    def __bool__(self) -> bool:
        return bool(self._queues)

    def _trim(self) -> None:
        if not self._queues:
            # Nobody waits: every later arrival is new, so the history decides nothing.
            self._served.clear()
            return
        if len(self._served) > _MAX_STAMPS:
            idle = sorted((s, k) for k, s in self._served.items() if k not in self._queues)
            for _, key in idle[:len(self._served) - _MAX_STAMPS]:
                del self._served[key]


@dataclass(frozen=True)
class WaitInfo:
    """Where one caller stands: ``position`` 1 is next, 0 means granted (or no wait).
    ``eta_s`` is None until the queue has three service samples to estimate from."""
    resource: str
    position: int
    eta_s: Optional[float]
    waited_s: float


class QueueBusy(Exception):
    """A queue refused a caller: ``reason`` is ``full`` (too many already wait, or this
    caller's own share is used up: ``own_share``), ``timeout`` (the deadline passed) or
    ``cancelled`` (the caller gave up)."""

    def __init__(self, resource: str, reason: str, *, position: int = 0,
                 waited_s: float = 0.0, eta_s: Optional[float] = None,
                 own_share: bool = False) -> None:
        self.resource = resource
        self.reason = reason
        self.position = position
        self.waited_s = waited_s
        self.eta_s = eta_s
        self.own_share = own_share
        super().__init__(self._sentence())

    def _sentence(self) -> str:
        if self.reason == "full" and self.own_share:
            return (f"{self.resource} is busy: {self.position - 1} of your requests are "
                    "already waiting, try again when they are done.")
        if self.reason == "full":
            return (f"{self.resource} is busy: {max(self.position - 1, 0)} requests are "
                    "already waiting, try again shortly.")
        if self.reason == "timeout":
            return (f"{self.resource} is busy: no free slot after waiting "
                    f"{self.waited_s:.1f} s at place {self.position}, try again shortly.")
        return f"{self.resource}: the wait was cancelled after {self.waited_s:.1f} s."


class _Ticket:
    """One caller of a queue. ``granted`` is the one record of who holds a slot: it is true from
    the grant to the release, and a ticket nobody has any more holds nothing (`_running`)."""
    __slots__ = ("key", "share", "enqueued", "granted", "granted_at", "admitted", "__weakref__")

    def __init__(self, key: str, share: Tuple[str, Any]) -> None:
        self.key = key
        self.share = share
        self.enqueued = 0.0
        self.granted = False
        self.granted_at = 0.0
        self.admitted: Any = True


def _canonical_key(key: Any) -> str:
    """The person a request belongs to, canonical: the admin's aliases are one bucket and
    no key at all is "default" (the same rule as every per-person store)."""
    try:
        from vaf.core.trust import _scope_key
        return _scope_key(None if key is None else str(key))
    except Exception:
        text = str(key or "").strip()
        return text or "default"


def _percentile(values: List[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[rank - 1]


def _ms(value: Optional[float]) -> Optional[int]:
    return None if value is None else int(round(value * 1000))


# Per thread: queue id -> its last ticket of that queue (weakly), for the rule against a second
# slot. The ticket says itself whether it still holds one, so nothing has to be taken back.
_held = threading.local()


class ResourceQueue:
    """Admission to a resource with ``slots`` parallel places (None: unbounded, a
    pass-through that only measures), at most ``max_waiting`` waiters, of them at most
    ``max_waiting_per_key`` from one person (None: no share of their own), in fair order.

    ``one_key_at_a_time=True`` lets the slots be shared only by callers of one key: a
    caller of another key waits until every running caller has left. For a resource
    that keeps state per person (a browser's cookie jar). Only the head of the fair
    order is granted, so a key whose callers keep arriving cannot overtake a waiting
    key: a slot stays free rather than let a later caller past the head.

    ``slot(key, group=...)`` narrows that further (only with ``one_key_at_a_time``):
    callers of one key share the slots only when they also name the same group, and a
    caller of another group waits like a caller of another key. A fresh ``object()``
    as the group makes a caller run alone. The key stays the person for fairness and
    for the per-person share; the group only decides who may run side by side.

    ``admit(running) -> bool`` adds a condition of the resource's own to the slot count:
    may one more start now, with ``running`` callers in? It is asked under the queue's lock
    whenever a caller could be let in, and again on every poll tick of a waiter, so room
    that frees outside the queue (memory) is noticed; only the head of the fair order is
    let in. An exception in it counts as no room, so waiters then time out busy. Its truthy
    answer is what a `Lease` keeps as ``admitted``.

    A Ctrl+C in the main thread never leaves the lock held, a caller in line that nobody is,
    a waiter of another thread without its place, or a slot taken that nobody holds. A slot
    counts for as long as its ``with`` block or its lease has its ticket, so one whose caller an
    interrupt ended while it changed hands is free once that interrupt has been handled (its
    traceback still has the ticket), and a waiter gets it on its next poll tick. So is the slot
    of a lease that is dropped without a release. Named boundary: a second Ctrl+C while the
    first one takes a waiting caller out can leave that caller in line."""

    def __init__(self, name: str, *, slots: Optional[int] = 1, max_waiting: int = 12,
                 max_waiting_per_key: Optional[int] = None,
                 one_key_at_a_time: bool = False,
                 admit: Optional[Callable[[int], bool]] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if slots is not None and slots < 1:
            raise ValueError("slots must be at least 1, or None for unbounded")
        self.name = str(name)
        self.slots = slots
        self.max_waiting = max(0, int(max_waiting))
        self.max_waiting_per_key = (None if max_waiting_per_key is None
                                    else max(0, int(max_waiting_per_key)))
        self.one_key_at_a_time = bool(one_key_at_a_time)
        self.admit = admit
        self._clock = clock
        # Set by the registry (resource_queue): whether queue_metrics() reports it.
        self.listed = True
        # One lock under two names: enter `_mutex`, wait and notify on `_cond`. A Ctrl+C can end
        # `Condition.__exit__`, Python code, before it releases, and the lock stays held; the
        # bare RLock is entered and left in C. Python 3.10 also takes an interrupt between an
        # exception that leaves a `with` body and the release, so nothing raises inside a hold.
        self._mutex = threading.RLock()
        self._cond = threading.Condition(self._mutex)
        self._order = FairOrder()
        # What ``admit`` answered for the caller let in last (see _has_room).
        self._admitted: Any = True
        # Every caller in line or running, by the id of its ticket. Weakly: a ticket that an
        # interrupted caller never got, or never gave back, goes with that call.
        self._tickets: Dict[int, "weakref.ref[_Ticket]"] = {}
        self._waits: Deque[Tuple[float, float]] = deque(maxlen=_MAX_SAMPLES)
        self._services: Deque[Tuple[float, float]] = deque(maxlen=_MAX_SAMPLES)
        self._refusals: Deque[Tuple[float, str]] = deque(maxlen=_MAX_SAMPLES)

    # ── internals (caller holds the condition) ──────────────────────────────

    def _holders(self) -> List[_Ticket]:
        """The callers that hold a slot."""
        found = []
        for number, ref in list(self._tickets.items()):
            ticket = ref()
            if ticket is None:
                # A finalizer that runs in this loop may have been here before.
                if self._tickets.get(number) is ref:
                    self._tickets.pop(number, None)
            elif ticket.granted:
                found.append(ticket)
        return found

    @property
    def _running(self) -> int:
        return len(self._holders())

    def _has_room(self) -> bool:
        """Room for one more; ``admit``'s answer is kept in ``_admitted`` for the caller
        that is let in next, under the same lock."""
        if self.admit is None and self.slots is None:
            self._admitted = True
            return True
        running = self._running
        if self.slots is not None and running >= self.slots:
            return False
        if self.admit is None:
            self._admitted = True
            return True
        try:
            answer = self.admit(running)
        except Exception:
            # Fail closed: a broken condition admits nobody, and the waiters time out busy.
            return False
        if not answer:
            return False
        self._admitted = answer
        return True

    def _fits(self, share: Tuple[str, Any]) -> bool:
        """Whether a caller of this (key, group) may run beside the running ones."""
        return (not self.one_key_at_a_time
                or all(holder.share == share for holder in self._holders()))

    def _start(self, ticket: _Ticket, now: float) -> None:
        """Give this caller a slot, with the last line."""
        ticket.granted_at = now
        ticket.admitted = self._admitted
        ticket.granted = True

    def _check_group(self, group: Any) -> None:
        """Refuse a group this queue cannot honour, before anything in it changes: one
        on a queue without one_key_at_a_time (ValueError), and an unhashable one, which
        would otherwise fail half-way through a grant (TypeError)."""
        if group is None:
            return
        if not self.one_key_at_a_time:
            raise ValueError(f"the {self.name!r} queue admits any key side by side; "
                             "a group needs one_key_at_a_time=True")
        try:
            hash(group)
        except TypeError:
            raise TypeError(f"a group must be hashable, not {type(group).__name__}") from None

    def _grant_waiting(self, quiet: bool = False) -> None:
        """Let in the heads that fit, then wake the waiters. ``quiet``: a poll tick that let
        nobody in wakes nobody, or two waiters whose ``admit`` stays false would wake each
        other at once, again and again, instead of every ``poll_s``."""
        now = self._clock()
        granted = 0
        while self._order and self._has_room():
            # The head is granted when it fits, and nobody behind it is while it does not. It
            # leaves the line last: an interrupt before that costs it neither its place nor,
            # once granted, its slot, the time it began and what it was admitted with.
            head = self._order.head()
            if not head.granted:
                if not self._fits(head.share):
                    break
                self._start(head, now)
                granted += 1
            self._order.pop()
        if granted or not quiet:
            self._cond.notify_all()

    def _eta(self, position: int) -> Optional[float]:
        if self.slots is None or position <= 0:
            return None
        cutoff = self._clock() - METRICS_WINDOW_S
        samples = [v for t, v in self._services if t >= cutoff]
        if len(samples) < 3:
            return None
        return math.ceil(position / self.slots) * _percentile(samples, 50)

    def _refuse(self, reason: str, position: int, waited: float,
                own_share: bool = False) -> QueueBusy:
        self._refusals.append((self._clock(), reason))
        return QueueBusy(self.name, reason, position=position, waited_s=waited,
                         eta_s=self._eta(position), own_share=own_share)

    def _enter(self, ticket: _Ticket) -> Optional[QueueBusy]:
        """A new caller: granted at once (the fast path) or in the fair order; when the queue is
        full for it, the refusal, to raise once the lock is released."""
        key = ticket.key
        now = ticket.enqueued = self._clock()
        self._tickets[id(ticket)] = weakref.ref(ticket)
        if not self._order and self._fits(ticket.share) and self._has_room():
            self._start(ticket, now)
            self._waits.append((now, 0.0))
            return None
        # The person's own share first: one account with many tabs fills its share,
        # never the whole queue, so everybody else is still admitted.
        if (self.max_waiting_per_key is not None
                and self._order.waiting_for(key) >= self.max_waiting_per_key):
            return self._refuse("full", self._order.waiting_for(key) + 1, 0.0,
                                own_share=True)
        if len(self._order) >= self.max_waiting:
            return self._refuse("full", len(self._order) + 1, 0.0)
        self._order.push(key, ticket)
        return None

    def _tick(self, ticket: _Ticket) -> None:
        """A waiter's poll tick: room that came free without a grant is asked for again. With
        ``admit`` that is room the queue does not see (memory); always, a slot whose release
        an interrupt cut short before it let the next one in. Only the head of the fair order
        can be granted."""
        if not ticket.granted:
            self._grant_waiting(quiet=True)

    def _withdraw(self, ticket: _Ticket) -> None:
        """Take a caller out that leaves without its slot (refused, timeout, cancel, failure):
        out of the order, if it stood there, and a slot it was granted in that instant is handed
        on. Called again when an interrupt cut it short, it does what is left."""
        with self._mutex:
            waited, granted = self._order.remove(ticket), ticket.granted
            ticket.granted = False
            self._tickets.pop(id(ticket), None)
            if waited or granted:
                # A head that did not fit may have held back a caller behind it that does
                # (one_key_at_a_time); without it, this only wakes.
                self._grant_waiting()

    def _release(self, ticket: _Ticket) -> None:
        with self._mutex:
            ticket.granted = False
            self._tickets.pop(id(ticket), None)
            now = self._clock()
            self._services.append((now, max(0.0, now - ticket.granted_at)))
            self._grant_waiting()

    # ── public ──────────────────────────────────────────────────────────────

    def estimate(self, key: Any = None, group: Any = None) -> WaitInfo:
        """What a new caller with this key (and group) would face right now."""
        self._check_group(group)
        key = _canonical_key(key)
        with self._mutex:
            if self._has_room() and not self._order and self._fits((key, group)):
                return WaitInfo(self.name, 0, None, 0.0)
            probe = object()
            order = self._order.copy()          # never in the real one: nothing to take back
            order.push(key, probe)
            position = order.position(probe)
            return WaitInfo(self.name, position, self._eta(position), 0.0)

    def slot(self, key: Any = None, *, deadline_s: Optional[float] = None,
             cancelled: Optional[Callable[[], bool]] = None,
             on_wait: Optional[Callable[[WaitInfo], None]] = None,
             poll_s: float = 0.25, group: Any = None) -> "_Slot":
        """Hold one slot for the ``with`` block. Raises :class:`QueueBusy` (full, timeout,
        cancelled) instead of entering, and ``RuntimeError`` when this thread already
        holds a slot of this queue. ``group`` needs ``one_key_at_a_time`` (see the class):
        on a queue without it nobody would honour it, so it raises ``ValueError``; an
        unhashable group raises ``TypeError``. Both before the queue is touched."""
        self._check_group(group)
        return _Slot(self, _canonical_key(key), group, deadline_s, cancelled, on_wait,
                     poll_s)

    def lease(self, key: Any = None, *, deadline_s: Optional[float] = None,
              cancelled: Optional[Callable[[], bool]] = None,
              on_wait: Optional[Callable[[WaitInfo], None]] = None,
              poll_s: float = 0.25, group: Any = None) -> "Lease":
        """The same admission as `slot`, held by the returned `Lease` instead of a ``with``
        block: for a holder that outlives the call that took it (a streamed workbook whose
        worker serves later calls). ``Lease.release()`` gives the slot back, once, from any
        thread, a finalizer's included. The per-thread rule against a second slot of the
        same queue does not apply, because the object holds the slot, not the thread: the
        caller avoids waiting on its own lease. Raises `QueueBusy` like `slot`."""
        self._check_group(group)
        key = _canonical_key(key)
        return Lease(self, self._acquire(key, group, deadline_s, cancelled, on_wait, poll_s,
                                         per_thread=False))

    def _acquire(self, key: str, group: Any, deadline_s: Optional[float],
                 cancelled: Optional[Callable[[], bool]],
                 on_wait: Optional[Callable[[WaitInfo], None]], poll_s: float,
                 per_thread: bool = True) -> _Ticket:
        # The caller's own ticket exists before the queue knows it, and one handler takes it
        # out again from wherever the attempt ends: before it stood in line, in line, granted.
        ticket = _Ticket(key, (key, group))
        if per_thread:              # a lease is held by its object, not by a thread
            mine = _held.__dict__.setdefault("tickets", {})
            last = mine[id(self)]() if id(self) in mine else None
            if last is not None and last.granted:
                raise RuntimeError(
                    f"this thread already holds a slot of the {self.name!r} queue")
            mine[id(self)] = weakref.ref(ticket)
        last_position: Optional[int] = None
        try:
            with self._mutex:
                busy = self._enter(ticket)
                if ticket.granted:
                    return ticket
            while True:
                if busy is not None:
                    # Out of line before it raises: an interrupt during this ends in the
                    # handler below, which does the rest.
                    self._withdraw(ticket)
                    raise busy
                with self._mutex:
                    if ticket.granted:
                        break
                    now = self._clock()
                    waited = now - ticket.enqueued
                    position = self._order.position(ticket)
                    info = WaitInfo(self.name, position, self._eta(position), waited)
                    if deadline_s is not None and waited >= deadline_s:
                        busy = self._refuse("timeout", position, waited)
                if busy is not None:
                    continue
                if position != last_position:
                    last_position = position
                    _call_quietly(on_wait, info)
                if cancelled is not None and _ask_quietly(cancelled):
                    with self._mutex:
                        if ticket.granted:
                            break
                        busy = self._refuse("cancelled", position,
                                            self._clock() - ticket.enqueued)
                    continue
                with self._mutex:
                    self._tick(ticket)
                    if not ticket.granted:
                        step = poll_s
                        if deadline_s is not None:
                            step = min(step, max(0.0, deadline_s - waited))
                        self._cond.wait(max(step, 0.001))
            waited = ticket.granted_at - ticket.enqueued
            with self._mutex:
                if self._order.position(ticket):        # its grant was cut short: finish it,
                    self._order.pop(lambda waiting: waiting is ticket)      # turn included
                self._waits.append((ticket.granted_at, max(0.0, waited)))
            _call_quietly(on_wait, WaitInfo(self.name, 0, None, waited))
            return ticket
        except BaseException:
            # Whatever ends the attempt, an interrupt included, takes the ticket out, and the
            # ones behind it move up: left in line it would be granted a slot nobody takes.
            self._withdraw(ticket)
            raise

    def metrics(self) -> Dict[str, Any]:
        """Counts and durations over the last METRICS_WINDOW_S seconds; no key anywhere."""
        with self._mutex:
            now = self._clock()
            cutoff = now - METRICS_WINDOW_S
            waits = [v for t, v in self._waits if t >= cutoff]
            services = [v for t, v in self._services if t >= cutoff]
            refusals = [(t, r) for t, r in self._refusals if t >= cutoff]
            refused = {"timeout": 0, "full": 0, "cancelled": 0}
            for _, reason in refusals:
                refused[reason] = refused.get(reason, 0) + 1
            last = max((t for t, _ in self._refusals), default=None)
            return {
                "name": self.name,
                "slots": self.slots,
                "running": self._running,
                "waiting": len(self._order),
                "waiting_users": self._order.keys_waiting(),
                "served": len(services),
                "refused": refused,
                "wait_ms": {"p50": _ms(_percentile(waits, 50)),
                            "p95": _ms(_percentile(waits, 95)),
                            "max": _ms(max(waits) if waits else None)},
                "service_ms": {"p50": _ms(_percentile(services, 50)),
                               "p95": _ms(_percentile(services, 95))},
                "last_refusal_age_s": None if last is None else round(now - last, 1),
            }


class _Slot:
    """The context manager ``ResourceQueue.slot`` returns."""

    def __init__(self, queue: ResourceQueue, key: str, group: Any, deadline_s, cancelled,
                 on_wait, poll_s) -> None:
        self._queue = queue
        self._key = key
        self._group = group
        self._args = (deadline_s, cancelled, on_wait, poll_s)
        self._ticket: Optional[_Ticket] = None

    def __enter__(self) -> "_Slot":
        self._ticket = self._queue._acquire(self._key, self._group, *self._args)
        return self

    def __exit__(self, *exc) -> None:
        ticket, self._ticket = self._ticket, None
        if ticket is not None:
            self._queue._release(ticket)


class Lease:
    """One slot of a `ResourceQueue`, held by this object until `release()` (see
    `ResourceQueue.lease`), or until nobody has the object any more. Usable as a context
    manager as well."""

    def __init__(self, queue: ResourceQueue, ticket: _Ticket) -> None:
        self._queue = queue
        self._ticket: Optional[_Ticket] = ticket
        # What the queue's ``admit`` answered when it let this lease in (True without one):
        # a condition that decided on a snapshot of its settings hands that snapshot over.
        self.admitted = ticket.admitted
        self._lock = threading.Lock()

    @property
    def released(self) -> bool:
        return self._ticket is None

    def release(self) -> None:
        """Give the slot back; a second call, from any thread, does nothing."""
        with self._lock:
            ticket, self._ticket = self._ticket, None
        if ticket is not None:
            self._queue._release(ticket)

    def __enter__(self) -> "Lease":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def _call_quietly(fn: Optional[Callable[[WaitInfo], None]], info: WaitInfo) -> None:
    if fn is None:
        return
    try:
        fn(info)
    except Exception:
        pass


def _ask_quietly(fn: Callable[[], bool]) -> bool:
    try:
        return bool(fn())
    except Exception:
        return False


_registry: Dict[str, ResourceQueue] = {}
_registry_lock = threading.Lock()


def resource_queue(name: str, *, slots: Optional[int] = 1, max_waiting: int = 12,
                   max_waiting_per_key: Optional[int] = None,
                   listed: bool = True, one_key_at_a_time: bool = False,
                   admit: Optional[Callable[[int], bool]] = None) -> ResourceQueue:
    """The process-wide queue for ``name``, created on first use. A later call must ask
    for the same numbers: one with others raises ValueError, because handing back the
    existing queue would silently drop the limits one of the two callers relies on (a
    per-person share registered second would simply not exist).

    ``listed=False`` keeps the queue out of :func:`queue_metrics`: for a queue that only
    one person can ever wait in (a per-user instance whose name is derived from that
    person's scope), which has no numbers across people worth a health row, and whose
    name must not reach a numbers payload. It is one of the registration's numbers, and so
    are ``one_key_at_a_time`` and ``admit`` (see :class:`ResourceQueue`), the latter
    compared by identity: register it as one module-level function."""
    wanted = (slots, max(0, int(max_waiting)),
              None if max_waiting_per_key is None else max(0, int(max_waiting_per_key)),
              bool(listed), bool(one_key_at_a_time), admit)
    with _registry_lock:
        queue = _registry.get(name)
        if queue is None:
            queue = ResourceQueue(name, slots=slots, max_waiting=max_waiting,
                                  max_waiting_per_key=max_waiting_per_key,
                                  one_key_at_a_time=one_key_at_a_time, admit=admit)
            queue.listed = bool(listed)
            return _registry.setdefault(name, queue)
        held = (queue.slots, queue.max_waiting, queue.max_waiting_per_key, queue.listed,
                queue.one_key_at_a_time, queue.admit)
        if held[:5] != wanted[:5] or held[5] is not wanted[5]:
            raise ValueError(
                f"the queue {name!r} exists with slots, max_waiting, max_waiting_per_key, "
                f"listed, one_key_at_a_time, admit = {held}; a second registration asked "
                f"for {wanted}")
        return queue


def queue_metrics() -> List[Dict[str, Any]]:
    """``metrics()`` of every listed queue this process registered, sorted by name."""
    with _registry_lock:
        queues = sorted((q for q in _registry.values() if q.listed), key=lambda q: q.name)
    return [q.metrics() for q in queues]
