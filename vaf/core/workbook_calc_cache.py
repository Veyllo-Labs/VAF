# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The calculated read's cache and gates: LibreOffice calculates a workbook once per file
revision and account, and every later window of it is read from those bytes.

WHY THIS EXISTS. A workbook written by a program that does not calculate (openpyxl, a
script, another tool) holds its formulas without values, so every reader that does not
calculate showed the amounts empty. The calculator already existed, the recalculation pass
an edit runs (vaf/core/workbook_recalc.py); a read with ``calculate="on"``
(`vaf.read_workbook`, `vaf.workbook_text`) runs that same pass on the file's bytes and
reads the window again from the bytes it returns. Measured with a synthetic workbook of 18
sheets and 942 ``SUMIFS``/``SUM`` formulas: the pass took 3.56 s in the container, every
later page reads from memory in the time of an ordinary read (0.88 s). Without this cache
each page and each sheet of the viewer would start LibreOffice again.

The readers call `lookup` and `calculated_bytes`; the rest is internal.

- **The key**: ``(queue_key, revision, workbook_recalc setting, max_bytes,
  max_unpacked_bytes, max_cells)``. The account is part of it, so an entry, a wait for a
  running calculation and the rate are never shared across accounts; the revision is the
  SHA-256 of the bytes read (`office_package._PackageFile.revision`), so a changed file is
  calculated again and a hit needs the identical bytes.
- **Memory only, never disk**: the calculated bytes are derived private data, and a disk
  cache would be a second, unencrypted copy outside the account's stores. A restart loses
  them; the next read calculates once more.
- **Bounds** (the constants below): at most `CALC_CACHE_ENTRIES` entries, `CALC_CACHE_BYTES`
  of calculated bytes in all and `CALC_CACHE_KEY_BYTES` per account; eviction takes the
  least recently used entry of the account over its share first, then of all. An entry
  unused for `CALC_IDLE_S` is dropped, a remembered failure after `CALC_FAILED_S`: on every
  use of the cache, and by a sweep `CALC_SWEEP_S` apart while anything is kept, so an idle
  server holds calculated figures at most `CALC_IDLE_S` plus one sweep.
- **Gates, in order**: the account's rate (`CALC_PER_KEY` starts per `CALC_WINDOW_S`, a
  `RateWindow`; the unit is given back when no pass ran: ``off``, ``unavailable``,
  ``busy``, a worker that could not start) and its time (`CALC_SECONDS_PER_KEY` seconds of
  the read turn per `CALC_WINDOW_S`, charged by the seconds each request held the turn,
  also when it ended busy after waiting for the queue or for LibreOffice's turn, and checked
  on arrival and again once the turn is held, so one account cannot hold the read turn with
  slow workbooks: 12 starts of up to 60 s each would be 720 s per 600 s), the read turn
  (`CALC_READ_CHILDREN` calculations started by reads at once per process, waited for at
  most `workbook_recalc.RECALC_WAIT_S`), then the unchanged pass
  with its own turn (`workbook_recalc.soffice_slot`, two children per process). With one
  read turn, a read never takes both LibreOffice turns: an edit's pass always finds one.
- **Single flight**: one calculation per key at a time; a read finding its key running
  waits for that result. At most `CALC_WAITERS` requests wait (for the turn or for a
  running key) at once; beyond, the answer is ``busy`` at once, so a flood cannot hold the
  server's threads. No ``workbook`` queue lease is held while waiting: the pass takes its
  own, under the caller's ``queue_key``.
- **What is remembered**: a calculation with its bytes; a failure with a reason that
  repeats on the same bytes (`_REMEMBERED`), so a slow file cannot be opened into a loop.
  ``busy``, ``no_time``, ``unavailable`` and ``off`` are cheap or transient and never kept.
  A result whose source revision is not the one looked up (the file changed in place
  meanwhile) serves the read that calculated it and is kept under its own revision; a read
  that joined that flight for the old revision gets ``busy`` instead (uncharged, nothing
  kept), never values of other bytes.
- **Never writes a file**: the pass gets the opened package and returns bytes; nothing is
  written anywhere but the worker's existing private folder.

NAMED BOUNDARIES: the calculated bytes (up to `CALC_CACHE_BYTES`) live in the server
process outside the workbook memory admission, which counts workers; an account or chat
that is deleted leaves its entries until they idle out or are evicted (at most
`CALC_IDLE_S` plus one sweep); with one read turn per process, a second person's first
calculation waits for the first person's (measured 1.6 to 3.6 s in the container for 6 to
942 formulas) or answers ``busy``. Adversarially, one account holds the read turn for at
most `CALC_SECONDS_PER_KEY` seconds per `CALC_WINDOW_S` plus the one request that crosses
the budget, which holds it for about the queue's wait (`workbook_pool.WORKBOOK_WAIT_S`,
15 s), LibreOffice's turn (`workbook_recalc.RECALC_WAIT_S`, 10 s) and the worker's timeout
(60 s by default): about 120 + 85 = 205 s of every 600 s, so other accounts keep about
65 % of the turn. Not a hard limit: the worker arms its timeout afresh for each step of a
request (its start, the question, the result's raw frame, `workbook_pool._Worker._arm`),
and a killed run adds the worker's end and, in the container lane, a ``docker rm -f``.
With Inbound on, a stranger's workbook read for an account spends that account's budget.
A request's seconds come from ``time.monotonic``, which counts whole 15.6 ms ticks on Windows
before Python 3.13: a request shorter than a tick may be charged nothing there, at most one
tick short per request, so at most `CALC_PER_KEY` ticks (0.19 s, under 0.2 % of
`CALC_SECONDS_PER_KEY`) per window; the count of starts still holds.
``queue_key`` None is one account like any other (the local admin's, and every embedder
caller that passes none): VAF's own lanes name their person (tests/test_workbook_text.py
guards it).

Stdlib at import (the rate window is stdlib only); the model and the pass are imported when
they are used.
"""
from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Hashable, Optional

from vaf.core.rate_window import RateWindow

__all__ = ["CALC_CACHE_BYTES", "CALC_CACHE_ENTRIES", "CALC_CACHE_KEY_BYTES",
           "CALC_ENTRY_MAX_BYTES", "CALC_FAILED_S", "CALC_IDLE_S", "CALC_PER_KEY",
           "CALC_READ_CHILDREN", "CALC_SECONDS_PER_KEY", "CALC_SWEEP_S", "CALC_WAITERS",
           "CALC_WINDOW_S", "calculated_bytes", "lookup", "reset"]

# The calculated bytes of one workbook at most: the output cap handed to the pass. An input
# over it is refused before any work, since the output is at least the input's size.
CALC_ENTRY_MAX_BYTES = 32 << 20
# Calculated bytes kept in all, and per account.
CALC_CACHE_BYTES = 96 << 20
CALC_CACHE_KEY_BYTES = 32 << 20
# Entries kept, calculations and remembered failures together.
CALC_CACHE_ENTRIES = 64
# An entry unused this long is dropped: computed private figures are not kept longer than a
# viewing session.
CALC_IDLE_S = 1_800
# A remembered failure lives this long, so a later try can succeed.
CALC_FAILED_S = 600
# Calculations started by reads at once per process: one of workbook_recalc.RECALC_CHILDREN
# (two), so an edit's pass always finds a turn.
CALC_READ_CHILDREN = 1
# Requests waiting for that turn or for a running calculation of their key, in all.
CALC_WAITERS = 4
# Calculations an account may start per window, and the seconds of passes it may use in it:
# the benign workbooks measured took 1.6 to 3.6 s, so 120 s is about 33 of the large ones.
CALC_PER_KEY = 12
CALC_SECONDS_PER_KEY = 120
CALC_WINDOW_S = 600
# How often a store holding anything drops what idled out, without waiting for a read.
CALC_SWEEP_S = 60

# Failures that would repeat on the same bytes: remembered for CALC_FAILED_S.
_REMEMBERED = frozenset({"timeout", "too_complex", "too_large", "refused_copy",
                         "unreadable_file", "unreadable_result", "no_result", "not_started"})
# Outcomes after which no pass ran: the rate unit goes back.
_REFUNDED = frozenset({"off", "unavailable", "no_container", "no_soffice", "busy"})
# `_oldest` over every account: None is an account of its own (the local admin's).
_ALL = object()


def _calculation(state: str, engine: str = "", reason_code: str = "", formulas: int = 0,
                 calculated: int = 0, not_calculated: int = 0):
    from vaf.core.workbook_model import WorkbookCalculation
    return WorkbookCalculation(state=state, engine=engine, reason_code=reason_code,
                               formulas=formulas, calculated=calculated,
                               not_calculated=not_calculated)


def _busy():
    return _calculation("failed", reason_code="busy")


class _Entry:
    __slots__ = ("data", "calculation", "used", "expires")

    def __init__(self, data: Optional[bytes], calculation, now: float, expires: float):
        self.data = data
        self.calculation = calculation
        self.used = now
        self.expires = expires

    @property
    def size(self) -> int:
        return len(self.data) if self.data is not None else 0


class _Flight:
    """A calculation running for one key; its result once it is ``done``: what the requests
    that joined it get, which is ``busy`` when the leader's bytes were another revision."""
    __slots__ = ("done", "data", "calculation")

    def __init__(self):
        self.done = False
        self.data: Optional[bytes] = None
        self.calculation = None


class _Store:
    """The entries, the running keys, the read turns and the rate, under one lock. Every
    method but the two waits returns at once, which is what the seeded fuzz drives
    (tests/test_workbook_calc_cache_fuzz.py)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._lock = threading.Lock()
        # Waits and notifies only; every method enters `_lock` itself, which a Ctrl+C cannot
        # leave held (`Condition.__exit__` is Python code and can end before it releases).
        self._cond = threading.Condition(self._lock)
        self._clock = clock
        self._entries: "OrderedDict[tuple, _Entry]" = OrderedDict()
        self._bytes = 0
        self._account_bytes: dict = {}
        self._flights: dict = {}
        self.running = 0
        self.waiting = 0
        self._rate = RateWindow(CALC_WINDOW_S, clock=clock)
        self._seconds = RateWindow(CALC_WINDOW_S, clock=clock)
        self._sweeper: Optional[threading.Timer] = None
        self._closed = False

    # ---- entries ----------------------------------------------------------------------------

    def _drop(self, key: tuple) -> None:
        entry = self._entries.pop(key)
        if entry.size:
            self._bytes -= entry.size
            account = key[0]
            left = self._account_bytes.get(account, 0) - entry.size
            if left > 0:
                self._account_bytes[account] = left
            else:
                self._account_bytes.pop(account, None)

    def _purge(self, now: float) -> None:
        for key in [k for k, e in self._entries.items()
                    if now - e.used > CALC_IDLE_S or now >= e.expires]:
            self._drop(key)

    def _get(self, key: tuple) -> Optional[_Entry]:
        now = self._clock()
        self._purge(now)
        entry = self._entries.get(key)
        if entry is not None:
            entry.used = now
            self._entries.move_to_end(key)
        return entry

    def get(self, key: tuple) -> Optional[tuple]:
        """``(bytes or None, calculation)`` kept for ``key``, or None."""
        with self._lock:
            entry = self._get(key)
            return None if entry is None else (entry.data, entry.calculation)

    def _oldest(self, account=_ALL, with_bytes: bool = False) -> Optional[tuple]:
        for key, entry in self._entries.items():
            if (account is _ALL or key[0] == account) and (entry.size or not with_bytes):
                return key
        return None

    def _keep(self, key: tuple, data: Optional[bytes], calculation, failed: bool) -> None:
        now = self._clock()
        self._purge(now)
        if key in self._entries:
            self._drop(key)
        size = len(data) if data is not None else 0
        if size > min(CALC_CACHE_KEY_BYTES, CALC_CACHE_BYTES):
            return
        account = key[0]
        while self._account_bytes.get(account, 0) + size > CALC_CACHE_KEY_BYTES:
            self._drop(self._oldest(account, with_bytes=True))
        while self._bytes + size > CALC_CACHE_BYTES:
            self._drop(self._oldest(with_bytes=True))
        while len(self._entries) >= max(1, CALC_CACHE_ENTRIES):
            self._drop(self._oldest())
        self._entries[key] = _Entry(data, calculation, now,
                                    now + CALC_FAILED_S if failed else math.inf)
        if size:
            self._bytes += size
            self._account_bytes[account] = self._account_bytes.get(account, 0) + size
        self._arm_sweep()

    # ---- the sweep ------------------------------------------------------------------------------

    def _arm_sweep(self) -> None:
        """A sweep `CALC_SWEEP_S` from now while anything is kept (under the lock)."""
        if self._sweeper is not None or self._closed or not self._entries:
            return
        timer = threading.Timer(CALC_SWEEP_S, self.sweep)
        timer.daemon = True
        self._sweeper = timer
        timer.start()

    def sweep(self) -> None:
        """Drop what idled out or expired, and sweep again while anything is left."""
        with self._lock:
            self._sweeper = None
            self._purge(self._clock())
            self._arm_sweep()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._sweeper is not None:
                self._sweeper.cancel()
                self._sweeper = None

    # ---- flights, turns, rate -----------------------------------------------------------------

    def claim(self, key: tuple) -> tuple:
        """``("hit", (bytes, calculation))``, ``("join", flight)`` (counted as a waiter),
        ``("busy", None)`` or ``("lead", flight)``: this request calculates ``key``."""
        with self._lock:
            entry = self._get(key)
            if entry is not None:
                return "hit", (entry.data, entry.calculation)
            flight = self._flights.get(key)
            if flight is not None:
                if self.waiting >= CALC_WAITERS:
                    return "busy", None
                self.waiting += 1
                return "join", flight
            flight = self._flights[key] = _Flight()
            return "lead", flight

    def charge(self, account: Hashable) -> bool:
        return self._rate.take(account, 1, limit=CALC_PER_KEY)

    def refund(self, account: Hashable) -> None:
        self._rate.refund(account, 1)

    def charged(self, account: Hashable) -> float:
        return self._rate.used(account)

    def has_seconds(self, account: Hashable) -> bool:
        """Whether the account's passes used less than `CALC_SECONDS_PER_KEY` in the window."""
        return self._seconds.used(account) < CALC_SECONDS_PER_KEY

    def spend_seconds(self, account: Hashable, seconds: float) -> None:
        """Record the seconds a pass took; always recorded, the check is `has_seconds`."""
        if seconds > 0:
            self._seconds.take(account, seconds, limit=1e18)

    def turn(self) -> str:
        """``got`` (a read turn is held), ``wait`` (counted as a waiter) or ``busy``."""
        with self._lock:
            if self.running < CALC_READ_CHILDREN:
                self.running += 1
                return "got"
            if self.waiting >= CALC_WAITERS:
                return "busy"
            self.waiting += 1
            return "wait"

    def take_waited_turn(self) -> bool:
        """For a waiter: the turn when one is free now (the waiter count drops then)."""
        with self._lock:
            return self._take_waited()

    def _take_waited(self) -> bool:
        if self.running < CALC_READ_CHILDREN:
            self.running += 1
            self.waiting -= 1
            return True
        return False

    def wait_turn(self, timeout: float) -> bool:
        """Wait for a read turn after `turn` answered ``wait``: True when one was got."""
        end = time.monotonic() + timeout
        with self._lock:
            while True:
                if self._take_waited():
                    return True
                left = end - time.monotonic()
                if left <= 0:
                    self.waiting -= 1
                    return False
                self._cond.wait(left)

    def release_turn(self) -> None:
        with self._lock:
            self.running -= 1
            self._cond.notify_all()

    def unwait(self) -> None:
        with self._lock:
            self.waiting -= 1

    def finish(self, key: tuple, flight: _Flight, data: Optional[bytes], calculation, *,
               keep_key: Optional[tuple] = None) -> None:
        """The leader's result: kept by the rules above (under ``keep_key`` when the bytes
        read were another revision), handed to the waiters, and the key free again."""
        with self._lock:
            try:
                where = keep_key or key
                if calculation.state == "calculated" and data is not None:
                    self._keep(where, data, calculation, failed=False)
                elif calculation.state == "failed" and calculation.reason_code in _REMEMBERED:
                    self._keep(where, None, calculation, failed=True)
            finally:
                if where != key:
                    # The leader's file changed in place: its result is other bytes than
                    # the ones the joiners looked up. They get busy, never those values.
                    data, calculation = None, _busy()
                flight.data, flight.calculation, flight.done = data, calculation, True
                if self._flights.get(key) is flight:
                    del self._flights[key]
                self._cond.notify_all()

    def wait_flight(self, flight: _Flight, timeout: float) -> tuple:
        """A joined request's result (the waiter count drops), or ``busy`` past
        ``timeout``."""
        end = time.monotonic() + timeout
        with self._lock:
            try:
                while not flight.done:
                    left = end - time.monotonic()
                    if left <= 0:
                        return None, _busy()
                    self._cond.wait(left)
                return flight.data, flight.calculation
            finally:
                self.waiting -= 1

    # ---- what the bounds hold, for the tests ----------------------------------------------

    def sizes(self) -> dict:
        with self._lock:
            return {"entries": len(self._entries), "bytes": self._bytes,
                    "accounts": dict(self._account_bytes), "flights": len(self._flights),
                    "running": self.running, "waiting": self.waiting}

    def keys(self) -> list:
        with self._lock:
            return list(self._entries)


_STORE = _Store()


def reset(clock: Optional[Callable[[], float]] = None) -> None:
    """Empty the cache and the rate (a new store, the constants read again); for tests."""
    global _STORE
    _STORE.close()
    _STORE = _Store(clock or time.monotonic)


def _key(revision: str, *, queue_key, max_bytes: int, max_unpacked_bytes: int,
         max_cells: int) -> tuple:
    from vaf.core.workbook_recalc import recalc_setting
    return (queue_key, revision, recalc_setting(), int(max_bytes), int(max_unpacked_bytes),
            int(max_cells))


def lookup(revision: str, *, queue_key, max_bytes: int, max_unpacked_bytes: int,
           max_cells: int) -> Optional[tuple]:
    """What is kept for these bytes and this account: ``(calculated bytes, calculation)``,
    ``(None, calculation)`` for a remembered failure, or None. Never starts anything."""
    return _STORE.get(_key(revision, queue_key=queue_key, max_bytes=max_bytes,
                           max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells))


def _from_recalc(recalc) -> Any:
    """The read's `WorkbookCalculation` for the pass's `WorkbookRecalc`."""
    state = recalc.state
    if state in ("calculated", "no_formulas"):
        return _calculation("calculated", recalc.engine, "", recalc.formulas,
                            recalc.calculated, recalc.not_calculated)
    if state in ("unavailable", "off"):
        return _calculation(state, "", recalc.reason_code or state)
    return _calculation("failed", recalc.engine, recalc.reason_code or "no_result",
                        recalc.formulas, recalc.calculated, recalc.not_calculated)


def _wait_s() -> float:
    """How long a joined request waits for a running calculation: the worker's timeout
    and the queue's wait, the longest a calculation's request can take."""
    from vaf.core import workbook_pool
    return float(workbook_pool._settings()["timeout_s"]) + float(workbook_pool.WORKBOOK_WAIT_S)


def _run(store: _Store, package, account, *, max_unpacked_bytes: int, max_cells: int,
         queue_key) -> tuple:
    """The leader's work behind the gates: ``(bytes or None, calculation, source revision)``."""
    from vaf.core import workbook_recalc
    if package.size > CALC_ENTRY_MAX_BYTES:
        return None, _calculation("failed", reason_code="too_large"), None
    if not store.has_seconds(account) or not store.charge(account):
        return None, _busy(), None
    turn = store.turn()
    if turn == "wait":
        turn = "got" if store.wait_turn(workbook_recalc.RECALC_WAIT_S) else "busy"
    if turn != "got":
        store.refund(account)
        return None, _busy(), None
    # Checked again with the turn held: while this request waited, the account's own pass
    # before it may have used up its time, and a queued request must not run past it.
    if not store.has_seconds(account):
        store.release_turn()
        store.refund(account)
        return None, _busy(), None
    started = time.monotonic()
    try:
        recalc = workbook_recalc._recalculate_package(
            package, max_out=CALC_ENTRY_MAX_BYTES, max_unpacked_bytes=max_unpacked_bytes,
            max_cells=max_cells, queue_key=queue_key)
    except MemoryError:
        raise
    except Exception as e:
        from vaf.core.fair_queue import QueueBusy
        from vaf.core.office_package import OfficeFileUnreadable
        from vaf.core.workbook_pool import _NOT_STARTED, ReaderUnavailable
        # Nothing ran: the queue was full, or no worker could start (a transient state of
        # this machine, not of the file).
        if isinstance(e, QueueBusy) or (isinstance(e, ReaderUnavailable)
                                        and str(e) == _NOT_STARTED):
            store.refund(account)
            return None, _busy(), None
        reason = "unreadable_file" if isinstance(e, OfficeFileUnreadable) else "no_result"
        return None, _calculation("failed", reason_code=reason), None
    finally:
        # The seconds the read turn was held, whatever came of it: a request that waited
        # 15 s for the queue or 10 s for LibreOffice's turn and then answered busy held this
        # turn as long as a pass, and every other account waited for it.
        store.spend_seconds(account, time.monotonic() - started)
        store.release_turn()
    calculation = _from_recalc(recalc)
    if calculation.reason_code in _REFUNDED:
        store.refund(account)
    data = recalc.data if calculation.state == "calculated" else None
    return data, calculation, recalc.source_revision


def calculated_bytes(package, revision: str, *, queue_key, max_bytes: int,
                     max_unpacked_bytes: int, max_cells: int) -> tuple:
    """``(calculated bytes or None, calculation)`` for the opened ``package`` whose SHA-256
    is ``revision``: kept ones, a running calculation of the same key waited for, or a new
    one through the gates. None with a ``failed``, ``unavailable`` or ``off`` calculation
    when there are no calculated bytes; the caller then shows the file's own values. Never
    raises for the calculation (out of memory aside), never writes a file."""
    from vaf.core.workbook_recalc import recalc_setting
    if recalc_setting() == "off":
        return None, _calculation("off", reason_code="off")
    key = _key(revision, queue_key=queue_key, max_bytes=max_bytes,
               max_unpacked_bytes=max_unpacked_bytes, max_cells=max_cells)
    store = _STORE
    kind, got = store.claim(key)
    if kind == "hit":
        return got
    if kind == "busy":
        return None, _busy()
    if kind == "join":
        return store.wait_flight(got, _wait_s())
    data, calculation, source = None, _busy(), None
    try:
        data, calculation, source = _run(store, package, key[0],
                                         max_unpacked_bytes=max_unpacked_bytes,
                                         max_cells=max_cells, queue_key=queue_key)
    finally:
        keep_key = key if source in (None, revision) else (key[0], source) + key[2:]
        store.finish(key, got, data, calculation, keep_key=keep_key)
    return data, calculation
