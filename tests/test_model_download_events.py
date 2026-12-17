# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A local model download on the event port (``model_download_state.downloading``).

The engine's two downloads (a GGUF in ``backend.ensure_model_available``, a vLLM model in
``vllm_server.ensure_model``) used to push their banner frames through VAF's web interface by
hand. They publish ``model_download_progress`` and ``model_download_done`` now, machine level
(no chat), and any listener sees them: VAF's web interface turns them into its download banner
(tests/test_agent_events_web_sink.py), an application's own UI hears the same events.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from vaf.core import agent_events
from vaf.core import model_download_state as mds
from vaf.core.model_download_state import MODEL_DOWNLOAD

ROOT = Path(__file__).resolve().parents[1]
_PROGRESS_KEYS = ["repo_id", "progress_pct", "bytes_done", "bytes_total", "speed_str"]


@pytest.fixture
def heard(monkeypatch):
    """The download events this process's listeners hear, the other listeners left out; the
    progress thread polls every 10 ms."""
    events = []
    monkeypatch.setattr(agent_events, "_listeners", ())
    agent_events.add_event_listener(
        lambda e: events.append(e) if e.type.startswith("model_download_") else None)
    real = mds.start_download_progress
    monkeypatch.setattr(mds, "start_download_progress", lambda: real(poll_seconds=0.01))
    yield events
    MODEL_DOWNLOAD.finish()


def _wait_for(predicate, seconds=2.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def _alive_progress_threads():
    return [t for t in threading.enumerate()
            if t.name == "model-download-broadcast" and t.is_alive()]


def test_a_download_is_heard_on_the_port(heard):
    """While the download runs, progress with exactly the banner's five fields; at its end one
    `model_download_done` with `success` and the extra's keys; every event machine level (no
    chat, no account); when the `with` is left the progress thread is gone and nothing follows
    the end. MUTATION: drop `**done_extra()`, skip the join, rename `speed_str`, or publish
    with the thread's declared chat - red."""
    with mds.downloading("org/repo", "m.gguf",
                         done_extra=lambda: {"models": ["m.gguf"]}) as outcome:
        assert MODEL_DOWNLOAD.active
        MODEL_DOWNLOAD.update(5, 10)
        assert _wait_for(lambda: any(e.data.get("bytes_done") == 5 for e in heard))
        outcome["success"] = True
    assert not MODEL_DOWNLOAD.active
    assert _alive_progress_threads() == [], "the progress thread outlived the download"
    progress = [e for e in heard if e.type == "model_download_progress"]
    assert progress and all(list(e.data) == _PROGRESS_KEYS for e in progress)
    last = [e for e in progress if e.data["bytes_done"] == 5][-1]
    assert last.data["repo_id"] == "org/repo" and last.data["progress_pct"] == 50.0
    assert last.data["bytes_total"] == 10
    assert heard[-1].type == "model_download_done"
    assert heard[-1].data == {"success": True, "models": ["m.gguf"]}
    assert [e.type for e in heard].count("model_download_done") == 1
    assert {(e.session_id, e.user_scope_id) for e in heard} == {(None, None)}


def test_a_download_a_tool_call_started_stays_the_machines(heard):
    """A chat turn's tool call can start a download (the first local load): the agent's
    listeners hear its end too, but the stamp names neither that agent's chat nor its account,
    because the banner is every connection's. MUTATION: publish the end without the explicit
    `session_id=None, user_scope_id=None` - red."""
    from types import SimpleNamespace
    own = []
    agent = SimpleNamespace(current_session_id="web-chat-a",
                            _current_user_scope_id="ab12cd34-0000-4000-8000-00000000000a",
                            _event_listeners=(own.append,))
    with agent_events.producing(agent):
        with mds.downloading("a/b", "b") as outcome:
            outcome["success"] = True
    done = [e for e in heard if e.type == "model_download_done"]
    assert [(e.session_id, e.user_scope_id) for e in done] == [(None, None)]
    assert [(e.type, e.session_id, e.user_scope_id) for e in own] == [
        ("model_download_done", None, None)]


def test_the_end_is_published_when_the_extra_fails(heard):
    """The extra is optional; the event that closes the banner is not.
    MUTATION: let a raising done_extra skip the publish - red."""
    with mds.downloading("a/b", "b", done_extra=lambda: 1 / 0) as outcome:
        outcome["success"] = True
    done = [e.data for e in heard if e.type == "model_download_done"]
    assert done == [{"success": True}]


def test_a_failed_download_still_closes_the_banner(heard):
    """A download that raises ends as a failure, with the state cleared and one end event."""
    with pytest.raises(OSError):
        with mds.downloading("a/b", "b"):
            raise OSError("network down")
    assert not MODEL_DOWNLOAD.active and _alive_progress_threads() == []
    assert [e.data for e in heard if e.type == "model_download_done"] == [{"success": False}]


def test_the_web_interface_keeps_no_copy_of_the_broadcast():
    """The download lane lives in the engine alone: no re-export, no second loop.
    MUTATION: re-export model_download_broadcast from web_interface - red."""
    from vaf.core import web_interface
    for name in ("model_download_broadcast", "start_model_download_broadcast"):
        assert not hasattr(web_interface, name), name


def test_a_download_publishes_without_the_web_stack():
    """An embedder hears a download with nothing but the base install's modules loaded.
    MUTATION: import the web interface in `downloading` - red."""
    code = ("import sys, vaf\n"
            "heard = []\n"
            "vaf.add_event_listener(heard.append)\n"
            "from vaf.core.model_download_state import downloading\n"
            "with downloading('a/b', 'b') as out:\n"
            "    out['success'] = True\n"
            "assert heard[-1].type == 'model_download_done', heard\n"
            "print(','.join(m for m in ('vaf.core.web_interface', 'vaf.core.web_server',\n"
            "                           'fastapi') if m in sys.modules))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=120, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == "", f"a download loaded: {out.stdout.strip()}"
