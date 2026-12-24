# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The fair queue primitive (vaf/core/fair_queue.py): order, place, refusals, numbers.

Threads are released by Events and every wait is bounded, so the order each test sees is
the queue's, never the scheduler's.
"""
import json
import threading
import time

import pytest

from vaf.core import fair_queue
from vaf.core.fair_queue import FairOrder, QueueBusy, ResourceQueue

from interrupts import interrupted_at


@pytest.fixture(autouse=True)
def _fresh_registry(monkeypatch):
    monkeypatch.setattr(fair_queue, "_registry", {})


def _wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


class _Holder:
    """Holds one slot of `q` under `key` in its own thread until release()."""

    def __init__(self, q, key="holder"):
        self._release = threading.Event()
        self._held = threading.Event()
        self._t = threading.Thread(target=self._run, args=(q, key), daemon=True)
        self._t.start()
        assert self._held.wait(5)

    def _run(self, q, key):
        with q.slot(key):
            self._held.set()
            self._release.wait(10)

    def release(self):
        self._release.set()
        self._t.join(5)


def _waiter(q, key, out, name, **kw):
    def run():
        try:
            with q.slot(key, poll_s=0.01, **kw):
                out.append(name)
        except QueueBusy as busy:
            out.append((name, busy.reason))
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def _enqueue_in_order(q, specs, out, **kw):
    """Start waiters one by one, each only after the previous one is in the queue."""
    threads = []
    for key, name in specs:
        before = q.metrics()["waiting"]
        threads.append(_waiter(q, key, out, name, **kw.get(name, {})))
        assert _wait_until(lambda: q.metrics()["waiting"] == before + 1)
    return threads


def test_round_robin_between_users():
    """A holds the slot and queues A2, A3; then B1 arrives. B waits behind at most one of A's
    items per round. MUTATION: pop the oldest item globally (A2, A3, B1) - red."""
    q = ResourceQueue("rr", slots=1)
    holder = _Holder(q, "A")
    out = []
    threads = _enqueue_in_order(q, [("A", "A2"), ("A", "A3"), ("B", "B1")], out)
    holder.release()
    for t in threads:
        t.join(5)
    assert out == ["A2", "B1", "A3"]


def test_fair_order_alone_is_round_robin_and_never_served_first():
    order = FairOrder()
    for key, item in [("A", "a1"), ("A", "a2"), ("A", "a3"), ("B", "b1"), ("B", "b2")]:
        order.push(key, item)
    assert [order.position(i) for i in ("a1", "a2", "a3", "b1", "b2")] == [1, 3, 5, 2, 4]
    assert [order.pop() for _ in range(5)] == ["a1", "b1", "a2", "b2", "a3"]
    assert len(order) == 0 and order.keys_waiting() == 0


def test_pop_skips_the_ineligible_and_keeps_their_place():
    """A blocked item is passed, and comes out first once it is eligible again.
    MUTATION: ignore `eligible` (the blocked head comes out) - red."""
    order = FairOrder()
    for key, item in (("a", "a1"), ("a", "a2"), ("b", "b1")):
        order.push(key, item)
    assert order.pop(eligible=lambda it: it != "a1") == "a2"
    assert order.items() == ["a1", "b1"]
    assert order.pop() == "b1"          # a was served, b never was
    assert order.pop() == "a1"


def test_pop_ranks_by_the_first_eligible_arrival():
    """Among keys never served, the one whose first ELIGIBLE item arrived first wins.
    MUTATION: rank by the key's head arrival - a wins with a3, red."""
    order = FairOrder()
    for key, item in (("a", "a1"), ("b", "b1"), ("a", "a3")):
        order.push(key, item)
    assert order.pop(eligible=lambda it: it != "a1") == "b1"
    assert order.pop(eligible=lambda it: it != "a1") == "a3"


def test_nothing_eligible_raises():
    order = FairOrder()
    with pytest.raises(IndexError):
        order.pop(eligible=lambda it: True)
    order.push("a", "a1")
    with pytest.raises(IndexError):
        order.pop(eligible=lambda it: False)
    assert len(order) == 1 and order.items() == ["a1"]


def test_items_and_copy():
    """items() lists arrival order; a copy pops on its own, with the same history.
    MUTATION: copy() sharing the deques - the original loses items, red."""
    order = FairOrder()
    for key, item in (("a", "a1"), ("b", "b1"), ("a", "a2"), ("c", "c1")):
        order.push(key, item)
    assert order.pop() == "a1"
    assert order.items() == ["b1", "a2", "c1"]
    twin = order.copy()
    assert [twin.pop() for _ in range(3)] == ["b1", "c1", "a2"]
    assert len(twin) == 0
    assert order.items() == ["b1", "a2", "c1"] and len(order) == 3
    assert [order.pop() for _ in range(3)] == ["b1", "c1", "a2"]


def test_has_eligible_remove_where_and_a_limited_copy():
    """has_eligible() looks without taking; remove_where() takes every match in one pass and
    keeps the order of the rest; copy(limit) keeps each key's first items only, which still
    gives the same first `limit` pops.
    MUTATION: copy(limit) keeping the LAST items of each key - red."""
    order = FairOrder()
    for key, item in (("a", "a1"), ("a", "a2"), ("a", "a3"), ("b", "b1"), ("c", "c1")):
        order.push(key, item)
    assert order.has_eligible() and order.has_eligible(lambda it: it == "c1")
    assert not order.has_eligible(lambda it: it == "zz") and len(order) == 5
    twin = order.copy(limit=2)
    assert [twin.pop() for _ in range(2)] == ["a1", "b1"]
    assert len(order) == 5
    assert order.copy(limit=1).items() == ["a1", "b1", "c1"]
    assert order.remove_where(lambda it: it in ("a2", "b1")) == ["a2", "b1"]
    assert order.items() == ["a1", "a3", "c1"]
    assert [order.pop() for _ in range(3)] == ["a1", "c1", "a3"]
    assert order.remove_where(lambda it: True) == []


def test_positions_follow_the_fair_order():
    """Each waiter's on_wait reports the place it holds in the order of the test above.
    MUTATION: compute the position by arrival index (A3 2, B1 3) - red."""
    q = ResourceQueue("pos", slots=1)
    holder = _Holder(q, "A")
    seen = {"A2": [], "A3": [], "B1": []}
    out = []
    kw = {n: {"on_wait": (lambda info, n=n: seen[n].append(info.position))} for n in seen}
    threads = _enqueue_in_order(q, [("A", "A2"), ("A", "A3"), ("B", "B1")], out, **kw)
    assert _wait_until(lambda: seen["A3"] and seen["A3"][-1] == 3)
    assert seen["A2"][-1] == 1 and seen["B1"][-1] == 2
    holder.release()
    for t in threads:
        t.join(5)
    # Granted after a wait: the last report is position 0.
    assert all(v[-1] == 0 for v in seen.values())


def test_eta_needs_three_samples():
    """ETA is None before three service samples, then ceil(position / slots) * p50.
    MUTATION: drop the ceil(position / slots), use position * p50 - red."""
    now = [100.0]
    q = ResourceQueue("eta", slots=2, clock=lambda: now[0])
    assert q.estimate("x").eta_s is None
    for _ in range(2):
        with q.slot("svc"):
            now[0] += 2.0
    h1, h2 = _Holder(q, "h1"), _Holder(q, "h2")
    assert q.estimate("x").position == 1 and q.estimate("x").eta_s is None   # two samples
    h1.release()
    h1 = _Holder(q, "h1")                     # third sample (0 s), p50 still 2.0
    out = []
    threads = _enqueue_in_order(q, [("w1", "w1"), ("w2", "w2")], out)
    probe = q.estimate("x")
    assert probe.position == 3
    assert probe.eta_s == pytest.approx(4.0)  # ceil(3 / 2) * 2.0
    h1.release()
    h2.release()
    for t in threads:
        t.join(5)


def test_full_refuses_without_waiting():
    """MUTATION: skip the max_waiting check (the caller waits, then times out) - red."""
    q = ResourceQueue("full", slots=1, max_waiting=1)
    holder = _Holder(q)
    out = []
    threads = _enqueue_in_order(q, [("a", "a")], out)
    started = time.monotonic()
    with pytest.raises(QueueBusy) as excinfo:
        with q.slot("b", deadline_s=2.0):
            pass
    assert excinfo.value.reason == "full"
    assert time.monotonic() - started < 0.5
    assert q.metrics()["refused"]["full"] == 1
    holder.release()
    for t in threads:
        t.join(5)


def test_timeout_removes_the_ticket():
    """A waiter whose deadline passes leaves the queue: the one behind it moves up.
    MUTATION: leave the ticket in the order after the timeout (the next one stays at 2) - red."""
    q = ResourceQueue("to", slots=1)
    holder = _Holder(q)
    out = []
    seen = []
    threads = _enqueue_in_order(
        q, [("a", "a"), ("b", "b")], out,
        a={"deadline_s": 0.3}, b={"on_wait": lambda info: seen.append(info.position)})
    assert _wait_until(lambda: ("a", "timeout") in out)
    assert _wait_until(lambda: seen and seen[-1] == 1)
    assert q.metrics()["waiting"] == 1 and q.metrics()["refused"]["timeout"] == 1
    holder.release()
    for t in threads:
        t.join(5)
    assert out == [("a", "timeout"), "b"]


def test_cancel_leaves_the_queue():
    """cancelled() turning true takes the waiter out within poll_s."""
    q = ResourceQueue("cx", slots=1)
    holder = _Holder(q)
    gone = threading.Event()
    out = []
    threads = _enqueue_in_order(q, [("a", "a")], out, a={"cancelled": gone.is_set})
    gone.set()
    started = time.monotonic()
    assert _wait_until(lambda: out == [("a", "cancelled")], timeout=1.0)
    assert time.monotonic() - started < 0.5
    assert q.metrics()["refused"]["cancelled"] == 1 and q.metrics()["waiting"] == 0
    holder.release()
    for t in threads:
        t.join(5)


def test_fast_path_never_asks_cancelled():
    """A free slot with nobody waiting is granted without consulting cancelled - so a
    hang-up can never cancel a turn that did not wait. MUTATION: poll cancelled before
    the fast path - red."""
    q = ResourceQueue("fast", slots=1)
    asked = []

    def cancelled():
        asked.append(1)
        return True

    entered = []
    with q.slot("a", cancelled=cancelled, deadline_s=0.0):
        entered.append(1)
    assert entered == [1] and asked == []


def test_reentrant_slot_raises():
    """Taking a slot of a queue this thread already holds raises instead of waiting on
    itself. MUTATION: remove the held-set check (the thread hangs, the watchdog fires) - red."""
    q = ResourceQueue("re", slots=1)
    result = []

    def run():
        with q.slot("a"):
            try:
                with q.slot("a"):
                    result.append("nested")
            except RuntimeError:
                result.append("refused")

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(2.0)
    assert not t.is_alive(), "a re-entrant slot deadlocked"
    assert result == ["refused"]
    # Different queues nest.
    other = ResourceQueue("re2", slots=1)
    with q.slot("a"):
        with other.slot("a"):
            pass


def test_metrics_shape_and_no_keys():
    """Counts and durations per queue, never a key. MUTATION: add the keys to metrics(), or
    drop refused.cancelled - red."""
    q = fair_queue.resource_queue("shape", slots=1, max_waiting=1)
    secret_a, secret_b, secret_c = "alice-scope-7f3a", "bob-scope-91c2", "carol-scope-55d0"
    with q.slot(secret_a):
        pass
    holder = _Holder(q, secret_a)
    out = []
    threads = _enqueue_in_order(q, [(secret_b, "b")], out)
    with pytest.raises(QueueBusy):
        with q.slot(secret_c):
            pass
    snap = fair_queue.queue_metrics()
    holder.release()
    for t in threads:
        t.join(5)
    assert [m["name"] for m in snap] == ["shape"]
    m = snap[0]
    assert {"name", "slots", "running", "waiting", "waiting_users", "served", "refused",
            "wait_ms", "service_ms", "last_refusal_age_s"} <= set(m)
    assert m["waiting"] == 1 and m["running"] == 1 and m["waiting_users"] == 1
    assert set(m["refused"]) == {"timeout", "full", "cancelled"}
    assert m["refused"]["full"] == 1
    assert set(m["wait_ms"]) == {"p50", "p95", "max"} and set(m["service_ms"]) == {"p50", "p95"}
    serialized = json.dumps(snap)
    for secret in (secret_a, secret_b, secret_c, "alice", "bob", "carol"):
        assert secret not in serialized


def test_the_registry_hands_out_one_queue_per_name():
    q = fair_queue.resource_queue("reg", slots=1, max_waiting=3)
    assert fair_queue.resource_queue("reg", slots=1, max_waiting=3) is q


def test_a_second_registration_cannot_drop_the_share():
    """A caller asking for other numbers gets an error, never the existing queue: in
    either order, a per-person share cannot silently disappear. MUTATION: hand back the
    existing queue whatever was asked - red."""
    q = fair_queue.resource_queue("share-reg", slots=1, max_waiting=12, max_waiting_per_key=3)
    with pytest.raises(ValueError):
        fair_queue.resource_queue("share-reg", slots=1, max_waiting=12)
    assert fair_queue.resource_queue("share-reg", slots=1, max_waiting=12,
                                     max_waiting_per_key=3) is q
    assert q.max_waiting_per_key == 3
    fair_queue.resource_queue("weak-first", slots=1, max_waiting=12)
    with pytest.raises(ValueError):
        fair_queue.resource_queue("weak-first", slots=1, max_waiting=12, max_waiting_per_key=3)


def test_an_unlisted_queue_is_left_out_of_the_numbers():
    """A queue only one person waits in (a per-user browser named after a scope hash)
    is a queue like any other, but its name never reaches the numbers payload.
    MUTATION: queue_metrics() ignores `listed` - red."""
    shared = fair_queue.resource_queue("shared-thing", slots=1)
    private = fair_queue.resource_queue("private-u-0123", slots=1, listed=False)
    assert fair_queue.resource_queue("private-u-0123", slots=1, listed=False) is private
    with private.slot("alice"):
        assert private.metrics()["running"] == 1
    names = [m["name"] for m in fair_queue.queue_metrics()]
    assert names == ["shared-thing"], names
    assert shared.listed is True and private.listed is False


def test_listed_is_part_of_the_registration():
    """Asking for the same queue listed and unlisted is two callers disagreeing, and an
    error: either one would silently lose what it relies on. MUTATION: drop `listed`
    from the compared numbers - red."""
    fair_queue.resource_queue("one-name", slots=1, listed=False)
    with pytest.raises(ValueError, match="listed"):
        fair_queue.resource_queue("one-name", slots=1)
    fair_queue.resource_queue("other-name", slots=1)
    with pytest.raises(ValueError):
        fair_queue.resource_queue("other-name", slots=1, listed=False)


def test_unbounded_queue_never_waits():
    q = ResourceQueue("open", slots=None)
    inside = threading.Barrier(3, timeout=2)

    def run():
        with q.slot("same-person"):
            inside.wait()

    threads = [threading.Thread(target=run, daemon=True) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert q.metrics()["served"] == 3 and q.estimate().eta_s is None


def test_the_admin_aliases_are_one_person(monkeypatch):
    """Fairness keys on the canonical scope: the local admin's scope and no scope at all
    are the same bucket, so the admin cannot skip ahead by alternating them."""
    import vaf.core.config as config
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: "admin-scope-1")
    assert fair_queue._canonical_key("admin-scope-1") == fair_queue._canonical_key(None)
    assert fair_queue._canonical_key(" tenant-b ") == "tenant-b"


def test_one_person_cannot_lock_the_others_out():
    """A fills its own share of the waiters; A's next request is refused as A's own
    "full", and B is still admitted and served before A's second. MUTATION: drop the
    per-key check (A's third request waits, B gets the global "full") - red."""
    q = ResourceQueue("share", slots=1, max_waiting=3, max_waiting_per_key=2)
    holder = _Holder(q, "C")
    out = []
    threads = _enqueue_in_order(q, [("A", "A1"), ("A", "A2")], out)
    with_a = []
    t = _waiter(q, "A", with_a, "A3")
    t.join(2)
    assert with_a == [("A3", "full")]
    threads += _enqueue_in_order(q, [("B", "B1")], out)
    holder.release()
    for th in threads:
        th.join(5)
    assert out == ["A1", "B1", "A2"]
    assert q.metrics()["refused"]["full"] == 1


def test_own_share_says_so():
    busy = QueueBusy("stt", "full", position=3, own_share=True)
    assert "2 of your requests" in str(busy) and busy.own_share


class _Boom(BaseException):
    """Not an Exception: the callbacks' quiet guard lets it through, like an interrupt."""


def test_a_slot_granted_while_the_waiter_fails_is_handed_on():
    """The waiter's callback lets the slot go to it and then dies: the slot it was granted
    in that instant must be handed on, never kept. MUTATION: drop the release in the
    waiter's cleanup (the queue stays occupied) - red."""
    q = ResourceQueue("handover", slots=1)
    holder = _Holder(q)
    calls = []

    def on_wait(info):
        calls.append(info.position)
        if info.position == 1 and len(calls) == 1:
            holder.release()
            assert _wait_until(lambda: q.metrics()["running"] == 1 and not q.metrics()["waiting"])
            raise _Boom()

    caught = []

    def run():
        try:
            with q.slot("a", on_wait=on_wait, poll_s=0.01):
                caught.append("entered")
        except _Boom:
            caught.append("boom")

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(5)
    assert caught == ["boom"]
    assert q.metrics()["running"] == 0
    with q.slot("b", deadline_s=0.0):
        pass


def test_a_failing_grant_report_does_not_leak_the_slot():
    """The report of the grant (position 0) dies: the slot and the thread's hold are
    released. MUTATION: drop the release around the final report - red."""
    q = ResourceQueue("leak", slots=1)
    holder = _Holder(q)

    def on_wait(info):
        if info.position == 0:
            raise _Boom()

    result = []

    def run():
        try:
            with q.slot("a", on_wait=on_wait, poll_s=0.01):
                result.append("entered")
        except _Boom:
            result.append("boom")
        try:
            with q.slot("a", deadline_s=1.0):
                result.append("again")
        except RuntimeError:
            result.append("still held")

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert _wait_until(lambda: q.metrics()["waiting"] == 1)
    holder.release()
    t.join(5)
    assert result == ["boom", "again"]
    assert q.metrics()["running"] == 0


# ── one key at a time (a resource that keeps state per person) ───────────────

def _hold(q, key):
    """A holder of `key` in its own thread; returns it (release() lets go)."""
    return _Holder(q, key)


def test_one_key_at_a_time_shares_slots_within_a_key():
    """Two callers of one key run side by side on two slots."""
    q = ResourceQueue("one-key-share", slots=2, one_key_at_a_time=True)
    a1, a2 = _hold(q, "a"), _hold(q, "a")
    assert q.metrics()["running"] == 2 and q.metrics()["waiting"] == 0
    a1.release()
    a2.release()


def test_another_key_waits_until_the_key_drains():
    """b waits while any caller of a runs, a free slot notwithstanding, and is let in
    when the last a leaves. MUTATION: drop `_fits` from the fast path (b enters at
    once) - red."""
    q = ResourceQueue("one-key-drain", slots=2, one_key_at_a_time=True)
    a1 = _hold(q, "a")
    out = []
    t = _waiter(q, "b", out, "b")
    assert _wait_until(lambda: q.metrics()["waiting"] == 1)
    assert q.metrics()["running"] == 1, "b ran beside a"
    a1.release()
    t.join(5)
    assert out == ["b"]
    assert q.metrics()["running"] == 0


def test_another_key_waits_for_every_caller_of_the_key():
    """With two a running, the first a leaving is not enough: b waits for both."""
    q = ResourceQueue("one-key-both", slots=2, one_key_at_a_time=True)
    a1, a2 = _hold(q, "a"), _hold(q, "a")
    out = []
    t = _waiter(q, "b", out, "b")
    assert _wait_until(lambda: q.metrics()["waiting"] == 1)
    a1.release()
    time.sleep(0.1)
    assert out == [] and q.metrics()["running"] == 1, "b ran beside the second a"
    a2.release()
    t.join(5)
    assert out == ["b"]


def test_no_barging_past_a_waiting_key():
    """a0 and a1 run, b waits, then a2 arrives. a0 leaving frees a slot that a2 would
    fit, but b is ahead of a2 in fair order: the slot stays free, b goes when a1 has
    left, and a2 after b. MUTATION: grant any waiter that fits instead of only the
    head (a2 goes first) - red."""
    q = ResourceQueue("one-key-barge", slots=2, one_key_at_a_time=True)
    a0, a1 = _hold(q, "a"), _hold(q, "a")
    out = []
    threads = _enqueue_in_order(q, [("b", "b"), ("a", "a2")], out)
    a0.release()
    time.sleep(0.1)
    assert out == [] and q.metrics()["waiting"] == 2, f"a2 overtook the waiting b: {out}"
    a1.release()
    for t in threads:
        t.join(5)
    assert out == ["b", "a2"]


def test_a_waiting_key_that_gives_up_lets_the_next_in():
    """b heads the line and does not fit; a2 waits behind it and would. When b times
    out, a2 is granted beside a1 at once. MUTATION: only wake the waiters when one
    leaves, without granting (a2 waits for a1) - red."""
    q = ResourceQueue("one-key-leave", slots=2, one_key_at_a_time=True)
    a1 = _hold(q, "a")
    out = []
    threads = _enqueue_in_order(q, [("b", "b"), ("a", "a2")], out, b={"deadline_s": 0.3})
    # a2 enters while a1 still holds its slot. b's refusal and a2's entry are
    # reported by two threads, so their order in `out` is not the queue's.
    assert _wait_until(lambda: "a2" in out, timeout=3.0), out
    assert a1._t.is_alive(), "a2 entered only after a1 had left"
    for t in threads:
        t.join(5)
    assert sorted(out, key=str) == sorted([("b", "timeout"), "a2"], key=str)
    a1.release()


def test_the_option_off_admits_any_key():
    """The default is today's admission: a and b run together."""
    q = ResourceQueue("one-key-off", slots=2)
    a1, b1 = _hold(q, "a"), _hold(q, "b")
    assert q.metrics()["running"] == 2
    a1.release()
    b1.release()


def test_one_key_at_a_time_is_a_registration_number():
    """A second registration that differs only in the option raises, and the same
    numbers hand back the same queue. MUTATION: drop the flag from `wanted` - red."""
    q = fair_queue.resource_queue("one-key-reg", slots=2, one_key_at_a_time=True)
    assert fair_queue.resource_queue("one-key-reg", slots=2, one_key_at_a_time=True) is q
    assert q.one_key_at_a_time is True
    with pytest.raises(ValueError, match="one_key_at_a_time"):
        fair_queue.resource_queue("one-key-reg", slots=2)
    fair_queue.resource_queue("one-key-reg-off", slots=2)
    with pytest.raises(ValueError):
        fair_queue.resource_queue("one-key-reg-off", slots=2, one_key_at_a_time=True)


def test_the_estimate_knows_another_key_waits():
    """With a running and a slot free, a caller of b would wait, a caller of a would
    not. MUTATION: drop `_fits` from estimate()'s fast path - red."""
    q = ResourceQueue("one-key-estimate", slots=2, one_key_at_a_time=True)
    a1 = _hold(q, "a")
    assert q.estimate("a").position == 0
    assert q.estimate("b").position == 1
    a1.release()
    assert q.estimate("b").position == 0


@pytest.mark.parametrize("where", ["the waiter's cleanup", "the grant report"])
def test_a_failure_after_the_grant_gives_the_key_back(where):
    """A slot handed on through a failing callback also gives its key back: a caller
    of another key is let straight in afterwards. MUTATION: release under another
    key on that path (the key stays counted as running) - red."""
    q = ResourceQueue("one-key-fail", slots=1, one_key_at_a_time=True)
    holder = _Holder(q, "other")
    calls = []

    def on_wait(info):
        calls.append(info.position)
        if where == "the waiter's cleanup" and info.position == 1 and len(calls) == 1:
            holder.release()
            assert _wait_until(lambda: q.metrics()["running"] == 1
                               and not q.metrics()["waiting"])
            raise _Boom()
        if where == "the grant report" and info.position == 0:
            raise _Boom()

    caught = []

    def run():
        try:
            with q.slot("a", on_wait=on_wait, poll_s=0.01):
                caught.append("entered")
        except _Boom:
            caught.append("boom")

    t = threading.Thread(target=run, daemon=True)
    t.start()
    if where == "the grant report":
        assert _wait_until(lambda: q.metrics()["waiting"] == 1)
        holder.release()
    t.join(5)
    assert caught == ["boom"]
    assert q.metrics()["running"] == 0
    with q.slot("b", deadline_s=0.0):
        pass


# ── groups: who of one key may run side by side ──────────────────────────────

def _hold_group(q, key, group):
    """Like _Holder, with a group."""
    release, held = threading.Event(), threading.Event()

    def run():
        with q.slot(key, group=group):
            held.set()
            release.wait(10)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert held.wait(5)
    return release, t


def test_a_group_shares_the_slots_only_with_itself():
    """Callers of one key and one group run together; the same key with another group
    waits until they have left. MUTATION: compare only the key in `_fits` - red."""
    q = ResourceQueue("group-share", slots=3, one_key_at_a_time=True)
    r1, t1 = _hold_group(q, "a", "shop")
    r2, t2 = _hold_group(q, "a", "shop")
    assert q.metrics()["running"] == 2
    out = []

    def other():
        with q.slot("a", group="bank", poll_s=0.01):
            out.append("bank")

    t = threading.Thread(target=other, daemon=True)
    t.start()
    assert _wait_until(lambda: q.metrics()["waiting"] == 1)
    r1.set()
    t1.join(5)
    time.sleep(0.1)
    assert out == [], "another group ran beside the shop callers"
    r2.set()
    t2.join(5)
    t.join(5)
    assert out == ["bank"]


def test_a_fresh_group_runs_alone_both_ways():
    """`group=object()` runs alone: it waits for the running callers of its own key,
    and a caller of that key arriving while it runs waits for it."""
    q = ResourceQueue("group-alone", slots=2, one_key_at_a_time=True)
    r1, t1 = _hold_group(q, "a", None)
    out = []

    def alone():
        with q.slot("a", group=object(), poll_s=0.01):
            out.append("alone")
            time.sleep(0.2)

    t = threading.Thread(target=alone, daemon=True)
    t.start()
    assert _wait_until(lambda: q.metrics()["waiting"] == 1)
    assert out == []
    r1.set()
    t1.join(5)
    assert _wait_until(lambda: out == ["alone"])
    assert q.estimate("a").position == 1, "a caller of the key would run beside it"
    t.join(5)
    assert q.estimate("a").position == 0


def test_a_group_needs_one_key_at_a_time():
    """A queue that admits any key side by side cannot honour a group: asking for one
    there is an error, not a silent no-op."""
    q = ResourceQueue("group-without", slots=2)
    with pytest.raises(ValueError, match="one_key_at_a_time"):
        q.slot("a", group="shop")


@pytest.mark.parametrize("busy", [False, True], ids=["empty queue", "a caller waiting"])
def test_an_unhashable_group_is_refused_before_the_queue_is_touched(busy):
    """A group is compared as a dictionary key. An unhashable one used to raise in the
    middle of the grant, after the running count had gone up, and the slot never came
    back: every later caller waited for it. It is refused on the way in, and the queue
    is as it was. MUTATION: drop the hash check in slot() - red."""
    q = ResourceQueue("group-unhashable", slots=1, one_key_at_a_time=True)
    holder = _Holder(q, "a") if busy else None
    with pytest.raises(TypeError, match="hashable"):
        with q.slot("a", group=[], deadline_s=0.2):
            pass
    with pytest.raises(TypeError, match="hashable"):
        q.estimate("a", group={})
    assert q.metrics()["waiting"] == 0
    if holder is not None:
        holder.release()
    assert q.metrics()["running"] == 0
    with q.slot("b", deadline_s=0.0):
        pass


# ---- admit: a condition of the resource's own ---------------------------------------------

def test_admit_holds_waiters_until_memory_frees():
    """``admit`` refuses a second caller while "memory" is short; nobody leaves the queue,
    the memory frees outside it, and the waiter is let in on its next poll tick. MUTATION:
    ignore ``admit`` on the poll tick - red (the waiter times out)."""
    room = [1]
    q = ResourceQueue("memory", slots=8, admit=lambda running: running < room[0])
    first = q.lease("alice")
    out = []
    t = _waiter(q, "bob", out, "bob", deadline_s=5.0)
    assert _wait_until(lambda: q.metrics()["waiting"] == 1)
    time.sleep(0.1)
    assert out == [] and q.metrics()["running"] == 1
    room[0] = 2
    t.join(5)
    assert out == ["bob"]
    first.release()
    assert q.metrics()["running"] == 0


def test_admit_is_asked_with_the_running_count_and_fails_closed():
    """It is asked with the running count; an exception in it admits nobody, so the caller
    times out busy instead of passing a broken check. MUTATION: count an exception as room
    - red."""
    seen = []

    def admit(running):
        seen.append(running)
        if running >= 1:
            raise RuntimeError("no memory reading")
        return True

    q = ResourceQueue("broken", slots=8, admit=admit)
    with q.slot("alice"):
        with pytest.raises(QueueBusy) as busy:
            q.lease("bob", deadline_s=0.2, poll_s=0.01)
    assert busy.value.reason == "timeout"
    assert seen[0] == 0 and 1 in seen


def test_admit_only_lets_the_head_in():
    """Room that frees outside the queue goes to the head of the fair order, never to a
    caller behind it: alice waits first, so she is let in before bob, and bob only once
    there is room for one more."""
    room = [1]
    q = ResourceQueue("head", slots=8, max_waiting=4, admit=lambda running: running < room[0])
    holder = q.lease("carol")
    granted, leases = [], []

    def wait(key):
        leases.append(q.lease(key, poll_s=0.01, deadline_s=5.0))
        granted.append(key)

    threads = []
    for key in ("alice", "bob"):
        before = q.metrics()["waiting"]
        threads.append(threading.Thread(target=wait, args=(key,), daemon=True))
        threads[-1].start()
        assert _wait_until(lambda: q.metrics()["waiting"] == before + 1)
    room[0] = 2
    assert _wait_until(lambda: granted == ["alice"])
    time.sleep(0.1)
    assert granted == ["alice"]
    room[0] = 3
    for t in threads:
        t.join(5)
    assert granted == ["alice", "bob"]
    for lease in (holder, *leases):
        lease.release()


def test_admit_is_part_of_the_registration():
    """compared by identity: one module-level function registers the same queue again."""
    def admit(running):
        return True

    q = fair_queue.resource_queue("admitted", slots=2, admit=admit)
    assert fair_queue.resource_queue("admitted", slots=2, admit=admit) is q
    with pytest.raises(ValueError, match="admit"):
        fair_queue.resource_queue("admitted", slots=2, admit=lambda running: True)
    with pytest.raises(ValueError, match="admit"):
        fair_queue.resource_queue("admitted", slots=2)


# ---- lease: a slot an object holds ----------------------------------------------------------

def test_a_lease_is_released_from_another_thread():
    """A streamed workbook's lease is released by a finalizer, in whatever thread the
    garbage collector runs. The opening thread must still be able to take a slot of the same
    queue afterwards. MUTATION: record the lease in the taking thread's held set (as a slot
    is) - red."""
    q = ResourceQueue("leased", slots=2)
    lease = q.lease("alice")
    t = threading.Thread(target=lease.release)
    t.start()
    t.join(5)
    assert lease.released and q.metrics()["running"] == 0
    with q.slot("alice"):
        pass
    # And a thread may hold a lease and a slot of the same queue at once: the object holds
    # the lease, not the thread.
    second = q.lease("alice")
    with q.slot("alice"):
        assert q.metrics()["running"] == 2
    second.release()


def test_a_lease_released_twice_counts_once():
    q = ResourceQueue("twice", slots=1)
    lease = q.lease("alice")
    lease.release()
    lease.release()
    metrics = q.metrics()
    assert metrics["running"] == 0 and metrics["served"] == 1
    with q.lease("bob") as held:
        assert q.metrics()["running"] == 1 and not held.released
    assert held.released and q.metrics()["running"] == 0


def test_a_lease_waits_and_refuses_like_a_slot():
    q = ResourceQueue("one", slots=1, max_waiting=0)
    held = q.lease("alice")
    with pytest.raises(QueueBusy) as busy:
        q.lease("bob")
    assert busy.value.reason == "full"
    held.release()
    assert q.lease("bob").released is False


# ---- fuzz: the admission gate, step by step --------------------------------------------------

def _gate_schedule(rng, steps):
    keys = ["a", "b", "c", "d"]
    for _ in range(steps):
        roll = rng.random()
        if roll < 0.45:
            yield ("arrive", rng.choice(keys))
        elif roll < 0.65:
            yield ("release", rng.random())
        elif roll < 0.75:
            yield ("give_up", rng.random())
        elif roll < 0.9:
            yield ("memory", rng.randint(0, 6))
        else:
            yield ("tick",)


def _run_gate(seed, steps=200):
    """One seeded schedule on the queue's own steps (`_enter`, `_tick`, `_leave`,
    `_release`) with a fake clock, checked at every grant: the running count never passes
    what ``admit`` allowed, FIFO within a key, round robin across keys, a lease released twice
    counts once, and at the end every ticket was granted or left, with nothing waiting while
    there is room."""
    import random
    from collections import defaultdict, deque
    rng = random.Random(seed)
    now = [0.0]
    limit = [rng.randint(1, 4)]
    q = ResourceQueue("gate", slots=5, max_waiting=8, max_waiting_per_key=3,
                      admit=lambda running: running < limit[0], clock=lambda: now[0])
    grants = []                    # (key, arrival number), in the order they were granted
    waiting = []                   # (ticket, arrival number)
    held = []                      # leases
    arrivals = 0
    # The grants from the fair order, in the true order the queue made them (recorded where
    # a slot starts), and each waiting ticket's span over them: how many had been made when
    # it began to wait and the index of its own grant (or how many when it left).
    order_grants = []
    unassigned = defaultdict(deque)
    lifetimes = []
    began = {}
    fast = [False]
    real_start = q._start

    def start(ticket, at):
        # Asked under the lock, before the grant: the condition must hold for this one.
        assert q._running < q.slots and q._running < limit[0], (seed, q._running, limit[0])
        if not fast[0]:
            unassigned[ticket.key].append(len(order_grants))
            order_grants.append(ticket.key)
        real_start(ticket, at)

    q._start = start

    def collect():
        for ticket, number in list(waiting):
            if ticket.granted:
                waiting.remove((ticket, number))
                grants.append((ticket.key, number))
                lifetimes.append((ticket.key, began.pop(id(ticket)),
                                  unassigned[ticket.key].popleft()))
                held.append(fair_queue.Lease(q, ticket))

    for event in _gate_schedule(rng, steps):
        now[0] += 0.01
        with q._cond:
            if event[0] == "arrive":
                arrivals += 1
                fast[0] = True
                ticket = fair_queue._Ticket(event[1], (event[1], None))
                refused = q._enter(ticket)
                fast[0] = False
                if refused is not None:
                    continue
                if ticket.granted:
                    grants.append((event[1], arrivals))
                    held.append(fair_queue.Lease(q, ticket))
                else:
                    waiting.append((ticket, arrivals))
                    began[id(ticket)] = len(order_grants)
            elif event[0] == "memory":
                limit[0] = event[1]
            elif event[0] == "tick" and waiting:
                q._tick(waiting[0][0])
            elif event[0] == "give_up" and waiting:
                ticket, number = waiting[int(event[1] * len(waiting))]
                # Taken before it leaves: leaving lets the ones behind it in at once.
                left_at = len(order_grants)
                q._withdraw(ticket)
                waiting.remove((ticket, number))
                lifetimes.append((ticket.key, began.pop(id(ticket)), left_at))
        if event[0] == "release" and held:
            lease = held[int(event[1] * len(held))]
            lease.release()
            lease.release()
            held.remove(lease)
        with q._cond:
            collect()
            assert q._running == len(held), (seed, q._running, len(held))
    # The end: memory frees, everyone is let in or still waits for a slot.
    limit[0] = 99
    with q._cond:
        if waiting:
            q._tick(waiting[0][0])
        collect()
    while held:
        held.pop().release()
        with q._cond:
            collect()
    assert not waiting and not q._order, (seed, len(waiting))
    # FIFO within a key: a key's grants follow its arrival order.
    for key in "abcd":
        numbers = [number for k, number in grants if k == key]
        assert numbers == sorted(numbers), (seed, key, numbers)
    # Round robin: between two grants of one key from the order, no other key that waited
    # through both went without a grant of its own.
    for key in "abcd":
        mine = [i for i, k in enumerate(order_grants) if k == key]
        for first, second in zip(mine, mine[1:]):
            served = set(order_grants[first + 1:second])
            for other, start_at, stop_at in lifetimes:
                assert not (other != key and other not in served and start_at <= first
                            and stop_at > second), (seed, key, first, second, other)
    return grants


def test_fuzz_the_admission_gate():
    """200 seeded schedules in the suite; VAF_FUZZ_DRAWS raises the count. MUTATION: drop
    ``admit`` from ``_has_room`` - red (a grant passes the limit)."""
    import os
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "0")) or 200
    for seed in range(draws):
        _run_gate(514_000 + seed)


def test_the_gate_takes_turns_across_keys():
    """Round robin across keys through the admitted steps: with one place, a key never gets
    a second turn while another key waits."""
    now = [0.0]
    limit = [1]
    q = ResourceQueue("turns", slots=4, max_waiting=8,
                      admit=lambda running: running < limit[0], clock=lambda: now[0])
    order = []
    with q._cond:
        first, *tickets = [fair_queue._Ticket(key, (key, None)) for key in "aaabbc"]
        for ticket in (first, *tickets):
            q._enter(ticket)
    assert first.granted and not any(ticket.granted for ticket in tickets)
    lease = fair_queue.Lease(q, first)
    for _ in tickets:
        lease.release()
        with q._cond:
            granted = [t for t in tickets if t.granted and t not in order]
        assert len(granted) == 1
        order.append(granted[0])
        lease = fair_queue.Lease(q, granted[0])
    lease.release()
    # The fast-path grant is no turn in the order: a's first waiter arrived first.
    assert [t.key for t in order] == ["a", "b", "c", "a", "b"]


def test_waiters_whose_admit_stays_false_do_not_wake_each_other():
    """Two waiters, ``admit`` closed: each poll tick that lets nobody in must not wake the
    other, or they spin (each wake ends the other's wait before ``poll_s``). Bounded: at a
    10 ms poll over 0.6 s, about 120 admission calls (two waiters, sixty ticks each), not
    thousands. MUTATION: notify on every tick - red."""
    calls = [0]

    def admit(running):
        calls[0] += 1
        return running < 1

    q = ResourceQueue("closed", slots=8, max_waiting=4, admit=admit)
    holder = q.lease("carol")
    calls[0] = 0
    out = []
    threads = [_waiter(q, key, out, key, deadline_s=0.6) for key in ("alice", "bob")]
    for t in threads:
        t.join(5)
    holder.release()
    assert sorted(out) == [("alice", "timeout"), ("bob", "timeout")]
    assert calls[0] < 400, calls[0]


def test_a_lease_keeps_what_admit_answered():
    """``admit``'s truthy answer reaches the lease it let in, on the fast path and after a
    wait: a condition deciding on a snapshot hands the snapshot over. MUTATION: keep True
    instead of the answer - red."""
    room = [1]
    seen = []

    def admit(running):
        if running >= room[0]:
            return False
        snapshot = {"cap": 100 + running, "room": room[0]}
        seen.append(snapshot)
        return snapshot

    q = ResourceQueue("snap", slots=8, admit=admit)
    first = q.lease("alice")
    assert first.admitted == {"cap": 100, "room": 1}
    later = []
    t = threading.Thread(target=lambda: later.append(q.lease("bob", poll_s=0.01,
                                                             deadline_s=5)), daemon=True)
    t.start()
    assert _wait_until(lambda: q.metrics()["waiting"] == 1)
    room[0] = 2
    t.join(5)
    assert later[0].admitted == {"cap": 101, "room": 2}
    plain = ResourceQueue("plain", slots=1).lease("dave")
    assert plain.admitted is True
    for lease in (first, later[0], plain):
        lease.release()


def test_a_timeout_says_to_try_again():
    """Every busy sentence ends with what to do; a model reading it retries instead of giving
    up. MUTATION: drop the hint from the timeout sentence - red."""
    busy = QueueBusy("workbook", "timeout", position=1, waited_s=15.0)
    assert str(busy) == ("workbook is busy: no free slot after waiting 15.0 s at place 1, "
                         "try again shortly.")


# ── an interrupt in the middle of a step ─────────────────────────────────────

def _orders():
    """An order whose key `a` holds one item and `b` two, and what can be done to it."""
    order = FairOrder()
    for key, item in (("a", "a1"), ("b", "b1"), ("b", "b2")):
        order.push(key, item)
    return order


@pytest.mark.parametrize("change", [
    lambda order: order.push("c", "c1"), lambda order: order.push("b", "b3"),
    lambda order: order.pop(), lambda order: order.pop(eligible=lambda it: it == "b2"),
    lambda order: order.remove("a1"), lambda order: order.remove("b1"),
    lambda order: order.remove_where(lambda it: it != "b2")])
def test_an_interrupted_change_leaves_the_order_usable(change):
    """An interrupt on any line of a change: the items that still wait are counted, placed and
    taken as before, and an item that left can wait again. MEASURED BEFORE with a timer signal:
    260 of 12,214 interrupts of `estimate` left a key with nobody behind it, and every later
    caller got an IndexError. MUTATIONS: append to a deque made in the step before - red; empty
    the deque before its key goes - red; index an item after it stands in the queue - red."""
    step = 0
    while True:
        step += 1
        order = _orders()
        hit = interrupted_at(lambda: change(order), step, ("fair_queue.py",))
        waiting = order.items()
        assert len(order) == len(waiting) and bool(order) == bool(waiting), step
        assert sorted(order.position(it) for it in waiting) == list(range(1, len(waiting) + 1))
        for item in {"a1", "b1", "b2", "c1", "b3"} - set(waiting):
            assert order.position(item) == 0 and not order.remove(item)
            order.push("late", item)
        taken = [order.pop() for _ in range(len(order))]
        assert sorted(taken) == sorted({"a1", "b1", "b2", "c1", "b3"}), step
        assert not order and order.keys_waiting() == 0
        if not hit:
            break
    assert step > 4, "anchor lost: the change runs almost no line"


def _let_go(q):
    while q._mutex._is_owned():         # see `interrupted_at`: the closing line of a `with`
        q._mutex.release()


@pytest.mark.parametrize("what", ["estimate", "a refused caller", "a full queue",
                                  "a caller that cancels"])
def test_an_interrupted_caller_leaves_nobody_in_line(what):
    """Whatever line of the attempt the interrupt hits, also while the caller already leaves:
    the next one finds the line empty and the slot, once it is free. MEASURED BEFORE with a
    timer signal: 971 of 12,863 interrupts of a refused caller left its ticket in line, and the
    slot went to nobody. MUTATIONS: let the caller stand in line before the handler covers it -
    red; take a refused one out in the handler alone - red; put the estimate's probe into the
    real order - red."""
    step = 0
    while True:
        step += 1
        q = ResourceQueue("line", slots=1, max_waiting=0 if what == "a full queue" else 12)
        holder = q.lease("holder")

        def _call():
            if what == "estimate":
                q.estimate("a")
                return
            with pytest.raises(QueueBusy):
                q.lease("a", poll_s=0.001,
                        deadline_s=0.0 if what == "a refused caller" else None,
                        cancelled=(lambda: True) if what == "a caller that cancels" else None)
        hit = interrupted_at(_call, step, ("fair_queue.py",))
        _let_go(q)
        assert len(q._order) == 0, (what, step)
        holder.release()
        q.lease("next", deadline_s=0.0).release()
        if not hit:
            break
    assert step > 10, "anchor lost: the attempt runs almost no line"


def test_a_slot_granted_to_a_refused_caller_is_given_back_once():
    """The deadline passed, and in the instant before the caller is out of line the holder lets
    go and the slot goes to it: it is handed on once, or one caller too many would get in.
    MUTATION: keep the ticket granted after it was handed on - red."""
    q = ResourceQueue("instant", slots=1)
    holder, withdraw = q.lease("holder"), q._withdraw

    def _late(ticket):
        holder.release()                    # a second time it does nothing
        withdraw(ticket)
    q._withdraw = _late
    with pytest.raises(QueueBusy):
        q.lease("a", deadline_s=0.0)
    assert q._running == 0 and len(q._order) == 0


def test_an_interrupted_release_costs_no_waiter_its_place():
    """The slot's holder is interrupted while it gives the slot back, and two callers of one key
    wait in other threads: both get in, in the order they came. Never more callers in than
    slots. MEASURED BEFORE: of 63 timed interrupts, 20 left the waiter waiting beside a free
    slot, 10 ended it with a KeyError, and 9 counted a caller too few, which lets one too many
    in; and as long as a ticket left the line before its grant and was put back, 13 of 55 lines
    let the second caller in first. MUTATIONS: ask for free room only with `admit` (`_tick`) -
    red; take the head out of line before it is granted - red."""
    step = 0
    while True:
        step += 1
        q = ResourceQueue("handover", slots=1)
        holder, out = q.lease("holder"), []
        waiters = []
        for name in ("first", "second"):
            waiters.append(_waiter(q, "b", out, name, deadline_s=5.0))
            assert _wait_until(lambda: len(q._order) == len(waiters))
        hit = interrupted_at(holder.release, step, ("fair_queue.py",))
        _let_go(q)
        if holder._lock.locked():           # for the same reason
            holder._lock.release()
        holder.release()                    # when `released` says it is still to do
        for waiter in waiters:
            waiter.join(5)
        assert out == ["first", "second"], (step, out)
        assert q._running == 0 and len(q._order) == 0, (step, q._running)
        if not hit:
            break
    assert step > 15, "anchor lost: the release runs almost no line"


def _cut_short(q, give_back):
    """Interrupt the grant that `give_back` makes between the grant itself and the head's leaving
    the line."""
    def _interrupt():
        del q._order.pop
        raise KeyboardInterrupt
    q._order.pop = _interrupt
    with pytest.raises(KeyboardInterrupt):
        give_back()


def test_a_grant_cut_short_is_finished_once():
    """The head was granted and still stands in line. The next grant goes to the one behind it,
    not to it a second time; its own call takes it out of line, with its turn counted like
    after any grant; and one that leaves instead hands the slot on and stands in line no more.
    MUTATIONS: keep it in line in `_acquire` - red; take it out there without its turn
    (`remove`) - red."""
    q = ResourceQueue("cut", slots=2)
    one, two = q.lease("holder"), q.lease("holder")
    first, second = (fair_queue._Ticket(key, (key, None)) for key in "ab")
    with q._mutex:
        assert q._enter(first) is None and q._enter(second) is None
    _cut_short(q, one.release)
    assert first.granted and q._order.position(first) == 1
    two.release()
    assert second.granted and len(q._order) == 0
    assert {holder.key for holder in q._holders()} == {"a", "b"}

    q = ResourceQueue("cut", slots=1)
    holder = q.lease("holder")
    with q.slot("a", on_wait=lambda info: info.position and _cut_short(q, holder.release)):
        assert q._running == 1 and len(q._order) == 0

    # The turn of a: b, who came later than a's next one, is before it.
    holder, order, told = q.lease("holder"), [], []

    def _grant_a(info):
        if info.position:
            for key in "ab":
                order.append(_waiter(q, key, told, key, deadline_s=5.0))
                assert _wait_until(lambda: len(q._order) == len(order) + 1)
            _cut_short(q, holder.release)
    with q.slot("a", on_wait=_grant_a):
        assert q._running == 1 and len(q._order) == 2
    for waiter in order:
        waiter.join(5)
    assert told == ["b", "a"]

    holder, leaving = q.lease("holder"), fair_queue._Ticket("a", ("a", None))
    with q._mutex:
        q._enter(leaving)
    _cut_short(q, holder.release)
    q._withdraw(leaving)
    assert q._running == 0 and len(q._order) == 0


def test_a_grant_cut_short_keeps_its_time_and_what_admitted_it():
    """The head was granted at 2 and still stands in line when another slot comes free at 5: it
    has held its slot since 2, on the snapshot it was let in with. MUTATION: grant the head
    whatever it says - red."""
    now, room = [0.0], [2]
    q = ResourceQueue("kept", slots=9, clock=lambda: now[0],
                      admit=lambda running: running < room[0] and f"at {now[0]}")
    one, two = q.lease("holder"), q.lease("holder")
    first = fair_queue._Ticket("a", ("a", None))
    with q._mutex:
        q._enter(first)
    now[0] = 2.0
    _cut_short(q, one.release)
    now[0], room[0] = 5.0, 9
    two.release()
    assert (first.granted, first.granted_at, first.admitted) == (True, 2.0, "at 2.0")
    assert len(q._order) == 0


def test_a_finalizer_may_ask_the_queue_while_it_counts():
    """A garbage collection in the middle of the count can release another lease of the same
    queue, which counts as well and takes the same dead record off. MEASURED BEFORE: a
    `KeyError` out of an unrelated call at 19 of 199 lines. MUTATION: `del self._tickets[number]`
    - red."""
    q = ResourceQueue("collected", slots=2)
    other = q.lease("a")
    asked = []

    def _dead():
        if not asked:
            asked.append(True)
            other.release()
            q.metrics()
    q._tickets[1] = _dead
    assert q._running <= 1 and other.released and 1 not in q._tickets
    assert q._running == 0


@pytest.mark.parametrize("what", ["slot", "lease"])
@pytest.mark.parametrize("one_key", [False, True])
def test_an_interrupted_caller_leaves_no_slot_taken(what, one_key):
    """Whatever line the interrupt hits, from the request to the release: once it has been
    handled nobody holds a slot, another key gets in, and the interrupted thread may ask again.
    MEASURED BEFORE with a timer signal: a slot stayed taken for good after 438 of 5,999
    interrupts of a `slot`, after 202 of them the thread was refused ever after, and after 560
    of 6,000 of a `lease`. MUTATIONS: keep the tickets themselves (`lambda: ticket` for
    `weakref.ref(ticket)`) - red; remember the thread's queues in a set - red."""
    step = 0
    while True:
        step += 1
        q = ResourceQueue("left", slots=3 if one_key else 1, one_key_at_a_time=one_key)

        def _call():
            if what == "lease":
                q.lease("a").release()
                return
            with q.slot("a"):
                assert q._running == 1
        hit = interrupted_at(_call, step, ("fair_queue.py",))
        _let_go(q)
        assert q.metrics()["running"] == 0, step
        with q.slot("b", deadline_s=0.0):
            assert q._running == 1 and len(q._order) == 0, step
        if not hit:
            break
    assert step > 15, "anchor lost: the call runs almost no line"


def test_a_lease_nobody_has_any_more_holds_nothing():
    """A waiter hears of it on its next poll tick. MUTATION: `lambda: ticket` for
    `weakref.ref(ticket)` - red."""
    q, out = ResourceQueue("dropped", slots=1), []
    lease = q.lease("a")
    waiter = _waiter(q, "b", out, "b", deadline_s=5.0)
    assert _wait_until(lambda: len(q._order) == 1) and q._running == 1
    del lease
    waiter.join(5)
    assert out == ["b"] and q._running == 0
