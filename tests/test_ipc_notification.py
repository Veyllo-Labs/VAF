# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The <ipc-notification> push: a finished sub-agent wakes the main agent immediately.

Instead of relying on the headless runner's ~1s idle poll (which only fires when worker 1
happens to be free), a completed sub-agent PUSHES a signal — in-process it sets a shared
event, from a sub-agent subprocess it relays a POST to the parent
(`vaf.core.parent_relay.relay`), whose handler sets the same event. The runner consumes the event to run the result check at once, with the poll kept
as a fallback.
"""
import pytest

from vaf.core.subagent_ipc import (
    notify_result_ready,
    take_result_notification,
    _push_result_ready,
)


@pytest.fixture(autouse=True)
def _clear_event():
    # The event is module-global; drain it before each test for isolation.
    take_result_notification()
    yield
    take_result_notification()


def test_set_then_consume():
    assert take_result_notification() is False        # starts empty
    notify_result_ready()
    assert take_result_notification() is True          # push consumed
    assert take_result_notification() is False         # cleared


def test_multiple_pushes_collapse_to_one_consume():
    # One consume drains ALL pending results, so N completions -> 1 wake is correct.
    notify_result_ready()
    notify_result_ready()
    notify_result_ready()
    assert take_result_notification() is True
    assert take_result_notification() is False


def test_late_completion_is_not_lost():
    # A completion that lands AFTER a consume re-sets the flag (no missed wake-up).
    notify_result_ready()
    assert take_result_notification() is True
    notify_result_ready()                              # arrives after the read
    assert take_result_notification() is True


@pytest.fixture
def relayed(monkeypatch):
    """What the wake hands the relay, with its path and timeout; nothing leaves the test."""
    from vaf.core import parent_relay
    sent = []
    monkeypatch.setattr(parent_relay, "relay",
                        lambda payload, **kw: sent.append((payload, kw)))
    return sent


@pytest.fixture
def queue(monkeypatch, tmp_path):
    """A real queue in a scratch folder, as the runner's poll reads it."""
    from vaf.core import subagent_ipc
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    ipc = subagent_ipc.SubAgentIPC()
    monkeypatch.setattr(subagent_ipc, "get_ipc", lambda: ipc)
    return ipc


def test_in_process_wake_sets_the_event(monkeypatch, relayed):
    """Not a subprocess -> set the local event directly, relay nothing.
    MUTATION: drop the in-process branch (relay always) - red."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    _push_result_ready("task-1", "sess-1")
    assert take_result_notification() is True
    assert relayed == []


def test_child_wake_relays_once(monkeypatch, relayed, queue):
    """A child's completed task relays exactly one wake to the parent's stream endpoint (the
    relay's default path), and does not set the LOCAL event: the consumer lives in the
    parent. The predicate is the core's, case-insensitive.
    MUTATION: drop the in-process branch's else and set the event in a child too - red."""
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "TRUE")
    task_id = queue.create_task("coding_agent", "write it", session_id="sess-9")
    queue.complete_task(task_id, "done")

    assert relayed == [({"type": "ipc_notification", "event": "subagent_result",
                         "taskId": task_id, "sessionId": "sess-9"}, {})]
    assert take_result_notification() is False


def test_a_failed_relay_leaves_the_poll(monkeypatch, queue):
    """A broken relay must degrade to the poll fallback, never crash completion: nothing
    raises, no wake is pending, and the result waits in the queue for the runner's poll.
    MUTATION: let relay raise through _push_result_ready (drop its try) - red."""
    from vaf.core import parent_relay

    def _boom(*_a, **_k):
        raise RuntimeError("relay down")

    monkeypatch.setattr(parent_relay, "relay", _boom)
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    task_id = queue.create_task("coding_agent", "write it", session_id="sess-7")
    queue.complete_task(task_id, "the result")

    assert take_result_notification() is False
    found = [t for t in queue.get_pending_results() if t.task_id == task_id]
    assert len(found) == 1 and found[0].result == "the result"


# ── Ownership guard: the runner must not steal a result an in-process engine loop awaits ──
from vaf.core.subagent_ipc import mark_engine_owned, is_engine_owned  # noqa: E402


def test_engine_owned_mark_and_query():
    assert is_engine_owned("unmarked") is False
    mark_engine_owned("step-1")
    assert is_engine_owned("step-1") is True


def test_engine_owned_expires_after_ttl():
    import time
    mark_engine_owned("step-2")
    time.sleep(0.05)
    assert is_engine_owned("step-2", ttl=0.01) is False   # stale -> not owned (and cleaned up)
    assert is_engine_owned("step-2") is False             # confirmed removed


def test_engine_owned_empty_is_safe():
    assert is_engine_owned("") is False
    assert is_engine_owned(None) is False
    mark_engine_owned("")   # no-op, must not raise
    mark_engine_owned(None)
