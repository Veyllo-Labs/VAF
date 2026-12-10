# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The store of open questions under concurrent answers: one question, one answer.

Seeded draws of one or two chats. Per chat one thread waits on its question
(`wait_for_confirmation`) while one to three threads answer at random moments with a mix of:
the right id with one of the four decisions or a garbage decision, a wrong id, an empty id,
the OTHER chat's id, and `cancel_gate`. In about a quarter of the draws a listener
registered before the recorder answers every question on the asking thread while it is being
told (an auto-approver). Every draw ends with one right-id answer or a `cancel_gate` once the
question is open, so no draw waits for a deadline.

The oracle, per question: the wait returns one of the four decisions; at most one answer is
accepted, and the wait returns exactly its decision; a wrong, empty, foreign or garbage
answer is never accepted; after the wait the question is no longer shown; the listeners hear
it asked exactly once, answered exactly once when it was answered, asked before answered,
and only under its own chat.

300 draws run in the suite (a few seconds). More, outside it:
``VAF_FUZZ_DRAWS=20000 nice -n 19 taskset -c 0-3 venv/bin/python -m pytest -q
tests/test_confirmation_store_fuzz.py``; ``VAF_FUZZ_SEED`` picks another seed. A failing draw
prints its seed and draw number; it becomes a fixed row in ``_REGRESSIONS`` before the code
is fixed.
"""
import os
import random
import threading
import time

from vaf.core import confirmation_store as store

DECISIONS = ("allow_once", "allow_chat", "allow_always", "cancel")
SEED = int(os.environ.get("VAF_FUZZ_SEED", "556"))
DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
# (seed, draw) pairs a fuzz run once failed on, replayed on every run.
_REGRESSIONS = ()


def _draw(seed: int, draw: int) -> list:
    """Run one draw; return the list of broken invariants (empty when it holds)."""
    rng = random.Random(seed * 1_000_003 + draw)
    sessions = [f"fuzz-{seed}-{draw}-{i}" for i in range(rng.randint(1, 2))]
    gids = {sid: f"g-{seed}-{draw}-{i}" for i, sid in enumerate(sessions)}
    heard, heard_lock = [], threading.Lock()

    def _listen(notice):
        if notice.session_id in gids:
            with heard_lock:
                heard.append((notice.type, notice.session_id, notice.gate_id,
                              notice.payload.get("decision")))

    accepted = {sid: [] for sid in sessions}       # (kind, decision) of every True answer
    accepted_lock = threading.Lock()
    returned = {}

    def _record(sid, kind, decision, ok):
        if ok:
            with accepted_lock:
                accepted[sid].append((kind, decision))

    def _op(sid, op):
        kind, decision = op
        other = next((s for s in sessions if s != sid), None)
        if kind == "right":
            ok = store.answer_confirmation(sid, decision, gate_id=gids[sid])
        elif kind == "wrong":
            ok = store.answer_confirmation(sid, decision, gate_id="not-" + gids[sid])
        elif kind == "empty":
            ok = store.answer_confirmation(sid, decision, gate_id="")
        elif kind == "foreign":
            ok = store.answer_confirmation(sid, decision, gate_id=gids[other])
        else:
            ok = store.cancel_gate(sid)
            decision = "cancel"
        _record(sid, kind, decision, ok)

    def _ops():
        kinds = ["right", "right", "wrong", "empty", "cancel"]
        if len(sessions) > 1:
            kinds.append("foreign")
        out = []
        for _ in range(rng.randint(1, 4)):
            kind = rng.choice(kinds)
            decision = rng.choice(DECISIONS + ("approve", "", "ALLOW_ONCE"))
            out.append((kind, decision, rng.random() * 0.002))
        return out

    def _approve(notice):
        if notice.type == "gate_required" and notice.session_id in gids:
            decision = rng_auto.choice(DECISIONS)
            _record(notice.session_id, "auto", decision, store.answer_confirmation(
                notice.session_id, decision, gate_id=notice.gate_id))

    rng_auto = random.Random(rng.random())
    auto = rng.random() < 0.25
    if auto:
        store.add_confirmation_listener(_approve)
    store.add_confirmation_listener(_listen)
    try:
        waiters, answerers = {}, []
        for sid in sessions:
            def _wait(sid=sid):
                returned[sid] = store.wait_for_confirmation(
                    "fuzz_tool", "why", gate_id=gids[sid], session_id=sid, timeout=30)
            waiters[sid] = threading.Thread(target=_wait, daemon=True)
            for _ in range(rng.randint(1, 3)):
                plan = _ops()

                def _answer(sid=sid, plan=plan):
                    for kind, decision, gap in plan:
                        time.sleep(gap)
                        _op(sid, (kind, decision))
                answerers.append(threading.Thread(target=_answer, daemon=True))
        threads = list(waiters.values()) + answerers
        rng.shuffle(threads)
        for t in threads:
            t.start()
        for t in answerers:
            t.join(10)
        # The closing answer, once the question is open: no draw waits for a deadline.
        for sid, waiter in waiters.items():
            closing = ("right", rng.choice(DECISIONS)) if rng.random() < 0.5 else ("cancel", "")
            end = time.monotonic() + 10
            while waiter.is_alive() and time.monotonic() < end:
                if store.pending_confirmation(sid):
                    _op(sid, closing)
                waiter.join(0.005)
    finally:
        store.remove_confirmation_listener(_listen)
        store.remove_confirmation_listener(_approve)

    broken = []
    for sid in sessions:
        gid = gids[sid]
        if waiters[sid].is_alive():
            broken.append(f"{sid}: the wait never ended")
            store.cancel_gate(sid)
            continue
        answer = returned.get(sid)
        if answer not in DECISIONS:
            broken.append(f"{sid}: the wait returned {answer!r}")
        if any(kind in ("wrong", "empty", "foreign") for kind, _ in accepted[sid]):
            broken.append(f"{sid}: a wrong, empty or foreign id was accepted: {accepted[sid]}")
        if any(d not in DECISIONS for _, d in accepted[sid]):
            broken.append(f"{sid}: a garbage decision was accepted: {accepted[sid]}")
        if len(accepted[sid]) != 1:
            broken.append(f"{sid}: {len(accepted[sid])} answers accepted: {accepted[sid]}")
        elif accepted[sid][0][1] != answer:
            broken.append(f"{sid}: the wait returned {answer!r}, the accepted answer was "
                          f"{accepted[sid][0][1]!r}")
        if store.pending_confirmation(sid) is not None:
            broken.append(f"{sid}: the question is still shown after the wait")
        mine = [(kind, g, d) for kind, s, g, d in heard if s == sid]
        if [k for k, _g, _d in mine] != ["gate_required", "gate_decision"]:
            broken.append(f"{sid}: the listeners heard {mine}")
        elif any(g != gid for _k, g, _d in mine) or mine[1][2] != answer:
            broken.append(f"{sid}: the listeners heard another question or answer: {mine}")
    return broken


def test_the_draws_that_once_failed():
    assert [(seed, draw, broken) for seed, draw in _REGRESSIONS
            if (broken := _draw(seed, draw))] == []


def test_one_question_one_answer_under_concurrent_answers():
    failures = []
    for draw in range(DRAWS):
        broken = _draw(SEED, draw)
        if broken:
            failures.append(f"seed={SEED} draw={draw}: {broken}")
            if len(failures) >= 3:
                break
    assert failures == [], "\n".join(failures)
