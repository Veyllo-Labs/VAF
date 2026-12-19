# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A terminal start never ends the running service's sub-agent work.

`cleanup_other_sessions` times out every other chat's running task and drops their
undelivered results, pending tasks and paused workflows, in the queue directory the service
shares. Both terminal boots ran it unconditionally, so a `vaf run` while the tray ran ended
the web chats' sub-agent records (Rule 4.3: never silently dropped). Both now go through
`_cleanup_stale_subagent_tasks`, which runs it only while no service is found. Each test
names the mutation it catches.
"""
import pytest

from test_cli_web_lane_queue_tasks import modern_lane  # noqa: F401  (the lane's fixture)
from test_tui_boot_bridge import boot_env  # noqa: F401  (the boot's fixture)

MINE = "web_chat-terminal-0001"
OTHER = "web_chat-browser-0002"


@pytest.fixture
def queue_dir(monkeypatch, tmp_path):
    """A real queue under a scratch VAF directory, holding another chat's active task, its
    undelivered result, a pending task and a paused workflow."""
    import vaf.core.subagent_ipc as ipc_mod
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    ipc = ipc_mod.SubAgentIPC()
    monkeypatch.setattr(ipc_mod, "_ipc_instance", ipc)
    ipc._write_json(ipc.active_file, [{"task_id": "t-active", "session_id": OTHER,
                                       "status": "running", "agent_type": "researcher"}])
    ipc._write_json(ipc.results_file, [{"task_id": "t-done", "session_id": OTHER,
                                        "status": "completed", "result": "found it"}])
    ipc._write_json(ipc.pending_file, [{"task_id": "t-pending", "session_id": OTHER}])
    ipc._write_json(ipc.paused_workflows_file, [{"workflow_name": "wf", "session_id": OTHER,
                                                 "waiting_for_task_id": "t-active"}])
    files = (ipc.active_file, ipc.results_file, ipc.pending_file, ipc.paused_workflows_file)
    before = {f: f.read_bytes() for f in files}
    return ipc, before


def _service(monkeypatch, running: bool):
    import vaf.core.instance as instance_mod
    from vaf.core.instance import Instance
    monkeypatch.setattr(instance_mod, "find_service",
                        lambda: Instance(pid=4242, mode="tray") if running else None)


def test_with_a_service_the_queue_survives_untouched(queue_dir, monkeypatch):
    """MUTATION: invert the condition; call the sweep unconditionally - red."""
    from vaf import session_context
    from vaf.cli.cmd.run import _cleanup_stale_subagent_tasks
    ipc, before = queue_dir
    _service(monkeypatch, running=True)
    with session_context(MINE):
        assert _cleanup_stale_subagent_tasks() is False
    assert {f: f.read_bytes() for f in before} == before


def test_without_a_service_the_leftovers_are_swept_as_before(queue_dir, monkeypatch):
    """No service: the other chat's entries are earlier terminal sessions' leftovers; the
    sweep runs exactly as it always did."""
    from vaf import session_context
    from vaf.cli.cmd.run import _cleanup_stale_subagent_tasks
    ipc, _before = queue_dir
    _service(monkeypatch, running=False)
    with session_context(MINE):
        assert _cleanup_stale_subagent_tasks() is True
    # Through the queue's own reader: the files are sealed at rest.
    assert ipc._read_json(ipc.active_file) == []
    assert ipc._read_json(ipc.pending_file) == []
    assert ipc._read_json(ipc.paused_workflows_file) == []
    results = ipc._read_json(ipc.results_file)
    assert [r["task_id"] for r in results] == ["t-active"]
    assert results[0]["status"] == "timeout"


@pytest.mark.parametrize("running", [True, False])
def test_the_app_boot_asks_first(boot_env, monkeypatch, running):  # noqa: F811
    """`boot_bridge` (the full-screen app's in-process boot). MUTATION: revert its call site
    to the bare `cleanup_other_sessions()` - red."""
    from vaf.cli.tui_app.agent_bridge import boot_bridge
    _service(monkeypatch, running)
    bridge = boot_bridge(type("E", (), {"__getattr__": lambda s, n: (lambda *a, **k: None)})(),
                         "vaf", None, False)
    try:
        assert ("cleanup_others" in boot_env.ipc) is (not running)
    finally:
        bridge.shutdown()


@pytest.mark.parametrize("running", [True, False])
def test_the_prompt_lane_asks_first(modern_lane, monkeypatch, running):  # noqa: F811
    """`_run_modern` (the prompt interface). MUTATION: revert its call site to the bare
    `cleanup_other_sessions()` - red."""
    import vaf.core.subagent_ipc as ipc_mod
    swept = []
    monkeypatch.setattr(ipc_mod, "cleanup_other_sessions", lambda *a, **k: swept.append(1))
    _service(monkeypatch, running)
    modern_lane.run()
    assert bool(swept) is (not running)
