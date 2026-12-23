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
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from _value_types import assert_conforms
from vaf.core import agent_events
from vaf.core import model_download_state as mds
from vaf.core.model_download_state import MODEL_DOWNLOAD

from timing import wait_until

ROOT = Path(__file__).resolve().parents[1]
_PROGRESS_KEYS = ["repo_id", "progress_pct", "bytes_done", "bytes_total", "speed_str"]
# The one end event off its declared value types, a fixture's: `succeeded` returning 1 proves
# the value goes out as returned, while the one real caller hands `local.is_file` (a bool,
# vaf/core/backend.py).
_FIXTURE_VALUES = ({"success": 1},)


@pytest.fixture
def heard(monkeypatch):
    """The download events this process's listeners hear, the other listeners left out; the
    progress thread polls every 10 ms. Every event heard keeps its declared value types
    (tests/_value_types.py), checked when the test is done (a listener's raise would be logged
    and skipped), except a fixture's value in `_FIXTURE_VALUES`."""
    events = []
    monkeypatch.setattr(agent_events, "_listeners", ())
    agent_events.add_event_listener(
        lambda e: events.append(e) if e.type.startswith("model_download_") else None)
    real = mds.start_download_progress
    monkeypatch.setattr(mds, "start_download_progress", lambda: real(poll_seconds=0.01))
    yield events
    MODEL_DOWNLOAD.finish()
    for event in events:
        if event.data not in _FIXTURE_VALUES:
            assert_conforms(event.data, event.type)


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
    `model_download_done` with `success` and the `models` list; every event machine level (no
    chat, no account); when the `with` is left the progress thread is gone and nothing follows
    the end. MUTATION: drop `models` from the end, skip the join, rename `speed_str`, or
    publish with the thread's declared chat - red."""
    with mds.downloading("org/repo", "m.gguf", models=lambda: ["m.gguf"]) as outcome:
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


class _HeldListener:
    """Listeners for a download whose first progress event one listener holds until
    ``release`` is set (at most 10 s): ``holding`` is set once it holds it, ``let_go`` once it
    has returned, ``after`` lists the download events the listener registered behind it hears,
    ``own`` the events the agent that started the download hears."""

    def __init__(self, monkeypatch, stop_timeout=0.05):
        from types import SimpleNamespace
        monkeypatch.setattr(agent_events, "_listeners", ())
        real = mds.start_download_progress
        monkeypatch.setattr(mds, "start_download_progress",
                            lambda: real(poll_seconds=0.01, stop_timeout=stop_timeout))
        self.holding, self.release, self.let_go = (threading.Event(), threading.Event(),
                                                   threading.Event())
        self.after, self.own = [], []
        agent_events.add_event_listener(self._slow)
        agent_events.add_event_listener(
            lambda e: self.after.append(e.type) if e.type.startswith("model_download_") else None)
        self.agent = SimpleNamespace(current_session_id=None, _current_user_scope_id=None,
                                     _event_listeners=(self.own.append,))

    def _slow(self, event):
        if event.type == "model_download_progress" and not self.holding.is_set():
            self.holding.set()
            self.release.wait(10)
            self.let_go.set()

    def download(self, **kwargs):
        with agent_events.producing(self.agent):
            with mds.downloading("a/b", "b", **kwargs) as outcome:
                MODEL_DOWNLOAD.update(1, 2)
                assert self.holding.wait(2), "no progress event reached the listener"
                outcome["success"] = True

    def close(self):
        self.release.set()
        MODEL_DOWNLOAD.finish()
        wait_until(lambda: not [t for t in threading.enumerate()
                                if t.name in ("model-download-broadcast", "model-download-done")
                                and t.is_alive()], timeout=12)


def test_the_end_follows_a_progress_event_a_listener_still_holds(monkeypatch):
    """A listener that holds a progress event past the progress thread's stop wait: the
    download returns while the listener still holds it (the stop stays bounded), and the end
    reaches the listeners after that progress event, never before it, still heard by the
    agent that started the download. MUTATION: publish the end without waiting for the
    progress thread - red; wait for it on the download's own thread - red (the download
    returns only once the listener let go); publish it outside the caller's context - red."""
    held = _HeldListener(monkeypatch)
    try:
        held.download()
        assert not held.let_go.is_set(), "the download waited for the listener"
        assert "model_download_done" not in held.after
        held.release.set()
        assert wait_until(lambda: "model_download_done" in held.after, timeout=5)
        after = held.after
        assert after[-1] == "model_download_done" and after.count("model_download_done") == 1
        assert "model_download_progress" in after
        assert [e.type for e in held.own] == ["model_download_done"]
    finally:
        held.close()


def test_a_listener_that_never_returns_does_not_hold_the_end_back(monkeypatch):
    """The end waits for a held progress event at most ``end_wait``, then is published anyway,
    once, while the listener still holds it: a listener that never returns must not keep the
    banner open. MUTATION: join the progress thread without a bound - red."""
    held = _HeldListener(monkeypatch)
    try:
        held.download(end_wait=0.05)
        assert wait_until(lambda: "model_download_done" in held.after, timeout=5)
        assert not held.let_go.is_set(), "the end waited for the listener"
        assert held.after.count("model_download_done") == 1
        assert [e.type for e in held.own] == ["model_download_done"]
    finally:
        held.close()


def test_the_end_is_published_when_the_extra_fails(heard):
    """`succeeded` and `models` are optional; the event that closes the banner is not.
    MUTATION: let a raising `models` skip the publish - red."""
    with mds.downloading("a/b", "b", models=lambda: 1 / 0) as outcome:
        outcome["success"] = True
    done = [e.data for e in heard if e.type == "model_download_done"]
    assert done == [{"success": True}]


def _raises():
    raise ValueError("listing failed")


# The end event's bytes, `json.dumps(event.data)`, as `downloading` sent them before its two
# callables replaced the `done_extra` dict: the outcome, then what the callables decide (the
# last row is a case only the two callables can express). Key order is the wire's byte order.
_END_BYTES = [
    ({}, True, '{"success": true}'),
    ({}, None, '{"success": false}'),
    ({"succeeded": lambda: True, "models": lambda: ["m.gguf"]}, None,
     '{"success": true, "models": ["m.gguf"]}'),
    ({"succeeded": lambda: False, "models": lambda: []}, True,
     '{"success": false, "models": []}'),
    ({"models": lambda: ["m.gguf"]}, True, '{"success": true, "models": ["m.gguf"]}'),
    ({"models": _raises}, True, '{"success": true}'),
    ({"succeeded": lambda: False, "models": _raises}, True, '{"success": true}'),
    # `succeeded`'s value goes out as returned, as the dict-building version sent it: a later
    # bool() around it would change these bytes.
    ({"succeeded": lambda: 1}, False, '{"success": 1}'),
]


@pytest.mark.parametrize("kwargs,success,wire", _END_BYTES)
def test_the_end_event_keeps_its_bytes(heard, kwargs, success, wire):
    """The end is a literal at its publish now, so the field guard reads its keys; its bytes
    and key order are what the dict-building version sent. MUTATIONS: `{"models": listed,
    "success": success}` - red; assign `success` before `models` is computed - red on the
    raising-models row; `bool(succeeded())` - red on the non-bool row."""
    with mds.downloading("a/b", "b", **kwargs) as outcome:
        if success is not None:
            outcome["success"] = success
    done = [e for e in heard if e.type == "model_download_done"]
    assert len(done) == 1
    assert json.dumps(done[0].data) == wire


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
    from vaf.harness import web_interface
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
            "print(','.join(m for m in ('vaf.harness.web_interface', 'vaf.harness.web_server',\n"
            "                           'fastapi') if m in sys.modules))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=dict(os.environ), timeout=120, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == "", f"a download loaded: {out.stdout.strip()}"
