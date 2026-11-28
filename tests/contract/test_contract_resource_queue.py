# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The embedder contract for `vaf.ResourceQueue` (docs/EMBEDDING.md, "Sharing a scarce
resource fairly").

A stranger puts their own scarce thing (one GPU, one licence, one serial device) behind
the queue, from the FACADE alone: no Agent, no config, no speech stack.
"""
import os
import subprocess
import sys
import textwrap
import threading
import time

import vaf


def test_the_queue_names_resolve_from_the_facade():
    from vaf import QueueBusy, ResourceQueue, WaitInfo, queue_metrics, resource_queue
    import vaf.core.fair_queue as fq  # the re-export source named in EMBEDDING.md

    assert ResourceQueue is fq.ResourceQueue and QueueBusy is fq.QueueBusy
    assert WaitInfo is fq.WaitInfo
    assert resource_queue is fq.resource_queue and queue_metrics is fq.queue_metrics


def test_import_vaf_does_not_load_the_queue(tmp_path):
    """Lazy like every facade name: a fresh process is the only honest probe.
    MUTATION: import fair_queue eagerly in vaf/__init__.py - red."""
    script = textwrap.dedent(
        """
        import sys
        import vaf
        assert "vaf.core.fair_queue" not in sys.modules, "import vaf loaded the queue"
        from vaf import ResourceQueue
        assert "vaf.core.fair_queue" in sys.modules
        """
    )
    env = dict(os.environ)
    result = subprocess.run([sys.executable, "-c", script], cwd=str(tmp_path), env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_a_stranger_shares_one_device_fairly():
    """Two people, one device: alice queues two more jobs, then bob one. Bob is served
    before alice's third job (round robin), learns his place, and the numbers carry no
    names."""
    q = vaf.ResourceQueue("one-printer", slots=1, max_waiting=4)
    order, places = [], []
    release, held = threading.Event(), threading.Event()

    def first_job():
        with q.slot("alice"):
            held.set()
            release.wait(5)
            order.append("alice-1")

    def job(who, name, on_wait=None):
        with q.slot(who, on_wait=on_wait, poll_s=0.01):
            order.append(name)

    t0 = threading.Thread(target=first_job, daemon=True)
    t0.start()
    assert held.wait(5)
    threads = []
    for who, name, cb in (("alice", "alice-2", None), ("alice", "alice-3", None),
                          ("bob", "bob-1", lambda info: places.append(info.position))):
        before = q.metrics()["waiting"]
        threads.append(threading.Thread(target=job, args=(who, name, cb), daemon=True))
        threads[-1].start()
        end = time.monotonic() + 5
        while q.metrics()["waiting"] == before and time.monotonic() < end:
            time.sleep(0.005)
    # alice-2 arrived first and goes first; bob comes next, ahead of alice-3.
    assert places and places[0] == 2
    release.set()
    for t in (t0, *threads):
        t.join(5)
    assert order == ["alice-1", "alice-2", "bob-1", "alice-3"]
    assert places[-1] == 0
    assert "alice" not in repr(q.metrics()) and "bob" not in repr(q.metrics())


def test_a_full_queue_says_busy_with_a_reason():
    q = vaf.ResourceQueue("one-licence", slots=1, max_waiting=0)
    refused = []

    def bob():
        try:
            with q.slot("bob"):
                refused.append("admitted")
        except vaf.QueueBusy as busy:
            refused.append(busy)

    with q.slot("alice"):
        t = threading.Thread(target=bob, daemon=True)
        t.start()
        t.join(5)
    assert len(refused) == 1 and isinstance(refused[0], vaf.QueueBusy)
    assert refused[0].reason == "full" and refused[0].resource == "one-licence"
    assert str(refused[0])


def test_a_stranger_keeps_a_private_queue_unlisted(monkeypatch):
    """A queue that belongs to one person (one per user, named after them) still admits,
    waits and refuses, and stays out of the numbers a health payload carries.
    MUTATION: queue_metrics() ignores `listed` - red."""
    import vaf.core.fair_queue as fq

    monkeypatch.setattr(fq, "_registry", {})
    q = vaf.resource_queue("gpu-of-alice", slots=1, max_waiting=1, listed=False)
    assert vaf.resource_queue("gpu-of-alice", slots=1, max_waiting=1, listed=False) is q
    places, outcome = [], []

    def second():
        with q.slot("alice", on_wait=lambda info: places.append(info.position), poll_s=0.01):
            outcome.append("admitted")

    def third():
        try:
            with q.slot("alice"):
                outcome.append("third admitted")
        except vaf.QueueBusy as busy:
            outcome.append(busy.reason)

    with q.slot("alice"):
        t = threading.Thread(target=second, daemon=True)
        t.start()
        end = time.monotonic() + 5
        while q.metrics()["waiting"] == 0 and time.monotonic() < end:
            time.sleep(0.005)
        refused = threading.Thread(target=third, daemon=True)
        refused.start()
        refused.join(5)
    t.join(5)
    assert outcome == ["full", "admitted"], outcome
    assert places[0] == 1 and places[-1] == 0
    assert "gpu-of-alice" not in [m["name"] for m in vaf.queue_metrics()]


def test_a_stranger_serves_one_tenant_at_a_time():
    """A device that keeps state per tenant (a logged-in session): two slots, but the
    running callers share one key. alice's two jobs run together; bob waits until both
    have left, and a third alice job that arrives after bob goes after him."""
    q = vaf.ResourceQueue("one-session-device", slots=2, one_key_at_a_time=True)
    order = []
    let_go = [threading.Event(), threading.Event()]
    held = [threading.Event(), threading.Event()]

    def alice(i):
        with q.slot("alice"):
            held[i].set()
            let_go[i].wait(5)
            order.append(f"alice-{i + 1}")

    def job(who, name):
        with q.slot(who, poll_s=0.01):
            order.append(name)

    firsts = [threading.Thread(target=alice, args=(i,), daemon=True) for i in (0, 1)]
    for i, t in enumerate(firsts):
        t.start()
        assert held[i].wait(5)
    assert q.metrics()["running"] == 2
    later = []
    for who, name in (("bob", "bob-1"), ("alice", "alice-3")):
        before = q.metrics()["waiting"]
        later.append(threading.Thread(target=job, args=(who, name), daemon=True))
        later[-1].start()
        end = time.monotonic() + 5
        while q.metrics()["waiting"] == before and time.monotonic() < end:
            time.sleep(0.005)
    let_go[0].set()
    firsts[0].join(5)
    time.sleep(0.1)
    assert order == ["alice-1"], f"someone ran beside the second alice job: {order}"
    let_go[1].set()
    for t in (firsts[1], *later):
        t.join(5)
    assert order == ["alice-1", "alice-2", "bob-1", "alice-3"]


def test_the_admit_and_lease_signatures():
    """``admit`` on the constructor and the registration, ``lease`` beside ``slot`` with the
    same waiting options (docs/EMBEDDING.md)."""
    import inspect
    init = inspect.signature(vaf.ResourceQueue).parameters
    assert init["admit"].kind is inspect.Parameter.KEYWORD_ONLY and init["admit"].default is None
    reg = inspect.signature(vaf.resource_queue).parameters
    assert reg["admit"].kind is inspect.Parameter.KEYWORD_ONLY and reg["admit"].default is None
    lease = inspect.signature(vaf.ResourceQueue.lease).parameters
    assert list(lease) == ["self", "key", "deadline_s", "cancelled", "on_wait", "poll_s", "group"]


def test_a_stranger_admits_by_free_memory_and_holds_a_lease_across_calls():
    """A device whose room is memory, not a count: ``admit`` says whether one more fits, a
    session object holds its place with a ``lease`` across calls, and a finalizer in another
    thread gives it back once. MUTATION: ignore ``admit`` in the fast path - red."""
    free = [1]
    q = vaf.ResourceQueue("one-board", slots=4, admit=lambda running: running < free[0])

    class Session:
        def __init__(self, who):
            self.lease = q.lease(who, deadline_s=0.2, poll_s=0.01)

    alice = Session("alice")
    try:
        Session("bob")
    except vaf.QueueBusy as busy:
        assert busy.reason == "timeout"
    else:
        raise AssertionError("bob was let in past the memory")
    t = threading.Thread(target=alice.lease.release)
    t.start()
    t.join(5)
    alice.lease.release()
    assert q.metrics()["running"] == 0
    assert not Session("bob").lease.released
