# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Seeded fuzz of the calculated read's cache and gates (vaf/core/workbook_calc_cache.py).

The store is a concurrency gate, so its non-blocking steps are drawn in random
interleavings: lookups, requests (a hit, a leader, a joiner, busy), a leader taking or
waiting for the read turn, completions with every outcome (calculated with a drawn size,
each failure code, busy), waiters waking or giving up, and clock jumps, over four accounts,
six revisions and small patched caps. No step blocks: a wait is the store's own
non-blocking half (`take_waited_turn`, a finished flight), a timeout is drawn.

The oracle is the set of invariants, checked after every step: no entry of one account is
ever served for another, and no read gets values of bytes other than its revision (a leader
whose file changed in place keeps its result under the bytes' own revision; its joiners get
busy); at most one running calculation per key; running read
calculations never exceed CALC_READ_CHILDREN and waiters never CALC_WAITERS; kept bytes
within CALC_CACHE_BYTES and CALC_CACHE_KEY_BYTES, entries within CALC_CACHE_ENTRIES; no
entry served after its idle time or its expiry; no failure kept for busy, no_time,
unavailable or off; the rate window's charges equal the starts minus the refunds; the
seconds charged equal the seconds the read turn was held by the passes that ran.

2,000 draws in the suite (seed 524); VAF_FUZZ_DRAWS raises the count outside it.
"""
import os
import random

import pytest

from vaf.core import workbook_calc_cache as cc
from vaf.core.workbook_model import WorkbookCalculation

ACCOUNTS = ("a0", "a1", "a2", "a3")
REVISIONS = ("r0", "r1", "r2", "r3", "r4", "r5")
OUTCOMES = ("calculated", "calculated", "calculated", "timeout", "too_complex", "too_large",
            "refused_copy", "unreadable_file", "unreadable_result", "no_result",
            "not_started", "busy", "no_time", "unavailable", "off")
CAPS = {"CALC_CACHE_BYTES": 100, "CALC_CACHE_KEY_BYTES": 50, "CALC_CACHE_ENTRIES": 5,
        "CALC_READ_CHILDREN": 1, "CALC_WAITERS": 2, "CALC_PER_KEY": 3, "CALC_IDLE_S": 50,
        "CALC_FAILED_S": 20, "CALC_WINDOW_S": 30, "CALC_SWEEP_S": 3600}


class _Clock:
    now = 0.0

    def __call__(self):
        return self.now


def _calc(outcome: str):
    if outcome == "calculated":
        return WorkbookCalculation(state="calculated", engine="host")
    if outcome in ("unavailable", "off"):
        return WorkbookCalculation(state=outcome, reason_code=outcome)
    return WorkbookCalculation(state="failed", reason_code=outcome)


def _draw(rng, store, clock, bad):
    """One interleaving of up to 80 steps; mismatches go to ``bad``."""
    leaders = {}        # key -> {"flight", "phase": "running" | "turn"}
    joiners = []        # (key, flight)
    shadow = {}         # key -> {"data", "used", "expires"}
    charges = {a: [] for a in ACCOUNTS}
    seconds = {a: [] for a in ACCOUNTS}
    counter = [0]

    def key(account, revision):
        return (account, revision, "auto", 1, 1, 1)

    def served(k, got, where):
        data, calc = got
        mirror = shadow.get(k)
        if mirror is None:
            bad.append((where, "served a key never kept", k))
            return
        if data is not None and not data.startswith(f"{k[0]}:{k[1]}:".encode()):
            bad.append((where, "served another key's bytes", k, data[:20]))
        if data != mirror["data"]:
            bad.append((where, "served bytes not the last kept", k))
        if clock.now - mirror["used"] > cc.CALC_IDLE_S or clock.now >= mirror["expires"]:
            bad.append((where, "served an expired entry", k))
        if calc.state == "failed" and calc.reason_code in ("busy", "no_time"):
            bad.append((where, "served a transient failure", k))
        mirror["used"] = clock.now

    def charge(account):
        if store.charge(account):
            charges[account].append(clock.now)
            return True
        return False

    def refund(account):
        store.refund(account)
        charges[account].pop()

    def finish(k, outcome, size=0, moved=None):
        """The leader's result; ``moved``: the bytes it read were that revision instead
        (the file changed in place), so the result belongs under that key."""
        flight = leaders.pop(k)["flight"]
        where = k if moved is None else (k[0], moved) + k[2:]
        data = None
        if outcome == "calculated":
            counter[0] += 1
            data = f"{where[0]}:{where[1]}:{counter[0]}:".encode().ljust(size, b".")
        calc = _calc(outcome)
        if outcome in ("busy", "unavailable", "off"):
            refund(k[0])
        store.finish(k, flight, data, calc, keep_key=where)
        # The shadow follows what the store keeps: a calculation that fits, or a failure that
        # repeats, replaces the entry under ``where``; a calculation too large drops it; any
        # other outcome leaves the entries as they are.
        if outcome == "calculated":
            if len(data) <= min(cc.CALC_CACHE_KEY_BYTES, cc.CALC_CACHE_BYTES):
                shadow[where] = {"data": data, "used": clock.now, "expires": float("inf")}
            else:
                shadow.pop(where, None)
        elif outcome in cc._REMEMBERED:
            shadow[where] = {"data": None, "used": clock.now,
                             "expires": clock.now + cc.CALC_FAILED_S}
        for j in [j for j in joiners if j[1] is flight]:
            joiners.remove(j)
            got = store.wait_flight(flight, 0)
            # A joiner of the old revision never gets the other bytes' values.
            want = (data, calc) if where == k else (None, _calc("busy"))
            if got != want:
                bad.append(("join", "a joiner got another result", k, moved))

    for _step in range(rng.randint(5, 80)):
        k = key(rng.choice(ACCOUNTS), rng.choice(REVISIONS))
        roll = rng.random()
        if roll < 0.2:
            got = store.get(k)
            if got is not None:
                served(k, got, "lookup")
        elif roll < 0.45:
            kind, got = store.claim(k)
            if kind == "hit":
                served(k, got, "claim")
            elif kind == "join":
                if k not in leaders:
                    bad.append(("claim", "joined a key nobody calculates", k))
                joiners.append((k, got))
            elif kind == "busy":
                if k not in leaders:
                    bad.append(("claim", "busy on a key nobody calculates", k))
            else:
                if k in leaders:
                    bad.append(("claim", "a second calculation of one key", k))
                leaders[k] = {"flight": got, "phase": "new"}
                if not charge(k[0]):
                    leaders[k]["phase"] = "running"
                    store.finish(k, got, None, _calc("busy"))
                    leaders.pop(k)
                    shadow.pop(k, None)
                    continue
                turn = store.turn()
                if turn == "got":
                    leaders[k]["phase"] = "running"
                elif turn == "wait":
                    leaders[k]["phase"] = "turn"
                else:
                    refund(k[0])
                    store.finish(k, got, None, _calc("busy"))
                    leaders.pop(k)
                    shadow.pop(k, None)
        elif roll < 0.65:
            running = [x for x, v in leaders.items() if v["phase"] == "running"]
            if running:
                x = rng.choice(running)
                # The seconds the turn was held are charged whatever the outcome.
                held = rng.choice((0.0, 0.25, 1.5, 7.0))
                store.spend_seconds(x[0], held)
                if held > 0:
                    seconds[x[0]].append((clock.now, held))
                store.release_turn()
                moved = rng.choice([r for r in REVISIONS if r != x[1]]) if rng.random() < 0.15 else None
                finish(x, rng.choice(OUTCOMES), rng.randint(1, 60), moved)
        elif roll < 0.75:
            waiting = [x for x, v in leaders.items() if v["phase"] == "turn"]
            if waiting:
                x = rng.choice(waiting)
                if store.take_waited_turn():
                    leaders[x]["phase"] = "running"
        elif roll < 0.8:
            waiting = [x for x, v in leaders.items() if v["phase"] == "turn"]
            if waiting:
                x = rng.choice(waiting)
                store.unwait()
                finish(x, "busy")
        elif roll < 0.85:
            if joiners:
                j = rng.choice(joiners)
                joiners.remove(j)
                store.unwait()
        else:
            clock.now += rng.choice((0.5, 1, 5, 10, 21, 31, 51))

        # ---- the invariants -----------------------------------------------------------------
        sizes = store.sizes()
        if sizes["bytes"] > cc.CALC_CACHE_BYTES or sizes["entries"] > cc.CALC_CACHE_ENTRIES:
            bad.append(("bounds", sizes))
        if any(size > cc.CALC_CACHE_KEY_BYTES for size in sizes["accounts"].values()):
            bad.append(("account bound", sizes))
        running = sum(1 for v in leaders.values() if v["phase"] == "running")
        turn_waiters = sum(1 for v in leaders.values() if v["phase"] == "turn")
        if sizes["running"] != running or running > cc.CALC_READ_CHILDREN:
            bad.append(("running", sizes["running"], running))
        if sizes["waiting"] != turn_waiters + len(joiners) \
                or sizes["waiting"] > cc.CALC_WAITERS:
            bad.append(("waiting", sizes["waiting"], turn_waiters, len(joiners)))
        if sizes["flights"] != len(leaders):
            bad.append(("flights", sizes["flights"], len(leaders)))
        for entry_key, entry in list(store._entries.items()):
            if entry.data is None and entry.calculation.reason_code not in cc._REMEMBERED:
                bad.append(("kept a transient failure", entry_key, entry.calculation))
            if entry.data is not None and not entry.data.startswith(
                    f"{entry_key[0]}:{entry_key[1]}:".encode()):
                bad.append(("an entry under another key", entry_key))
        for account in ACCOUNTS:
            live = sum(1 for t in charges[account] if clock.now - t <= cc.CALC_WINDOW_S)
            if store.charged(account) != live:
                bad.append(("rate", account, store.charged(account), live))
            held = sum(s for t, s in seconds[account] if clock.now - t <= cc.CALC_WINDOW_S)
            if abs(store._seconds.used(account) - held) > 1e-9:
                bad.append(("seconds", account, store._seconds.used(account), held))
        if len(bad) > 5:
            return
    # Drain: every running and waiting leader finishes, every joiner gets its result.
    for x in list(leaders):
        if leaders[x]["phase"] == "turn":
            store.unwait()
        else:
            store.release_turn()
        finish(x, "busy")
    for _k, _f in joiners:
        store.unwait()
    sizes = store.sizes()
    if (sizes["running"], sizes["waiting"], sizes["flights"]) != (0, 0, 0):
        bad.append(("not drained", sizes))


def test_the_cache_and_its_gates_hold_their_invariants_under_fuzz(monkeypatch):
    for name, value in CAPS.items():
        monkeypatch.setattr(cc, name, value)
    draws = int(os.environ.get("VAF_FUZZ_DRAWS") or 2_000)
    rng = random.Random(524)
    bad: list = []
    for draw in range(draws):
        clock = _Clock()
        cc.reset(clock)
        _draw(rng, cc._STORE, clock, bad)
        if bad:
            pytest.fail(f"draw {draw}: {bad[:5]}")
    cc.reset()
