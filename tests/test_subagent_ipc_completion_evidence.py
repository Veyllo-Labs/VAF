# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The process that wrote a task's result remembers it, after the parent consumed the result.

A sub-agent window interrupted inside `complete_task`, after the result was written, asks
whether it delivered. The queue answered that alone, and a parent that consumed the result in
between left it nothing to find: the window then sent an error line after a real delivery.
`SubAgentIPC.completed_here` holds the ids whose result this process wrote, set right after
the write and never before it.
"""
import pytest

from vaf.core import subagent_ipc as ipc_mod

SESSION = "green123456"


@pytest.fixture
def ipc(monkeypatch, tmp_path):
    """A SubAgentIPC with its queue files in a scratch folder (the shape
    tests/test_subagent_fanout.py uses), and no wake-up leaving the process."""
    q = ipc_mod.SubAgentIPC()
    q.queue_dir = tmp_path
    q.pending_file = tmp_path / "pending_tasks.json"
    q.results_file = tmp_path / "completed_results.json"
    q.active_file = tmp_path / "active_tasks.json"
    q.paused_workflows_file = tmp_path / "paused_workflows.json"
    q.task_payloads_dir = tmp_path / "task_payloads"
    q._mutation_lock_file = tmp_path / ".mutation.lock"
    for f in (q.pending_file, q.results_file, q.active_file, q.paused_workflows_file):
        f.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(ipc_mod, "_push_result_ready", lambda task_id, session_id: None)
    return q


def test_the_evidence_outlives_the_consumed_result(ipc, monkeypatch):
    """An interrupt after the write (here: in the wake-up) leaves the id recorded, and the
    parent's consume then empties the queue: the record is the only witness left.
    MUTATION: drop `completed_here.add` from complete_task - red."""
    task_id = ipc.create_task("coding_agent", "build", session_id=SESSION)
    ipc.mark_task_running(task_id)

    def interrupted(*_a, **_k):
        raise KeyboardInterrupt()

    monkeypatch.setattr(ipc_mod, "_push_result_ready", interrupted)
    with pytest.raises(KeyboardInterrupt):
        ipc.complete_task(task_id, "done")
    assert task_id in ipc.completed_here
    assert ipc.consume_result(task_id) is not None
    assert ipc.find_task(task_id) is None
    assert task_id in ipc.completed_here


def test_no_evidence_without_a_written_result(ipc, monkeypatch):
    """A results write that fails records nothing.
    MUTATION: record the id before the results write - red."""
    task_id = ipc.create_task("coding_agent", "build", session_id=SESSION)
    ipc.mark_task_running(task_id)
    real = ipc._write_json

    def refuse_results(path, data, *a, **k):
        if path == ipc.results_file:
            raise OSError("disk full")
        return real(path, data, *a, **k)

    monkeypatch.setattr(ipc, "_write_json", refuse_results)
    with pytest.raises(OSError):
        ipc.complete_task(task_id, "done")
    assert task_id not in ipc.completed_here


def test_a_fresh_queue_has_no_evidence(ipc):
    task_id = ipc.create_task("coding_agent", "build", session_id=SESSION)
    assert ipc.completed_here == set()
    ipc.fail_task(task_id, "broken")
    assert task_id not in ipc.completed_here
