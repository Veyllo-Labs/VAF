# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The confirmation dialog's frames, as the browser receives them, pinned byte for byte.

A question somebody is asked travels: the funnel's `gate_required` event, the store that
holds the open question, the web module's session push, and `json.dumps` per connection.
Moving the store out of the web module must not change one byte of what `web/app/page.tsx`
reads: the keys, their ORDER, `sessionId` appended last, `command_categories` between
`always_trusts_folder` and `sessionId`, the `gate_decision` frame, and the replay a tab gets
when it opens the chat later (equal to the live frame).

Frames are captured at `WebInterfaceManager.session_event_coroutine`, the last hop before
`json.dumps` per connection. Only `gate_id` (a fresh uuid per question) and `cwd` (the test's
working directory) are normalised.

The two helpers below reach the open question through whichever door the build has: the
public `vaf.pending_confirmation`/`vaf.answer_confirmation` when the facade carries them,
otherwise the web module's own methods. What is pinned is the frames, never the door.
"""
import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from _value_types import assert_conforms
from conftest import bind_chat_stages
from vaf.core.agent import Agent
from vaf.tools.base import BaseTool

SESSION = "web_chat-pin"
SCOPE = "ab12cd34-0000-4000-8000-0000000000e5"

GATE_REQUIRED = (
    '{"type": "gate_required", "gate_id": "<ID>", "tool": "danger_probe", "cwd": "<CWD>", '
    '"reason": "This action is marked as dangerous by the tool contract.", '
    '"args_preview": "{\\"command\\": \\"rm -rf build\\"}", "args_preview_truncated": false, '
    '"args_preview_neutralized": 0, "args_preview_redacted": 0, "offer_standing": true, '
    '"always_trusts_folder": true, "sessionId": "web_chat-pin"}')
GATE_DECISION = ('{"type": "gate_decision", "gate_id": "<ID>", "tool": "danger_probe", '
                 '"decision": "allow_once", "sessionId": "web_chat-pin"}')
GATE_REQUIRED_CATEGORIES = (
    '{"type": "gate_required", "gate_id": "<ID>", "tool": "danger_probe", "cwd": "<CWD>", '
    '"reason": "This action is marked as dangerous by the tool contract.", '
    '"args_preview": "{\\"command\\": \\"git push --force\\"}", "args_preview_truncated": false, '
    '"args_preview_neutralized": 0, "args_preview_redacted": 0, "offer_standing": true, '
    '"always_trusts_folder": true, "command_categories": ["history_rewrite"], '
    '"sessionId": "web_chat-pin"}')


class _Danger(BaseTool):
    name = "danger_probe"
    description = "probe"
    permission_level = "dangerous"
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}}

    def run(self, **kwargs):
        return "RAN"


def _replay(web, session_id):
    import vaf
    if "pending_confirmation" in vaf.__all__:
        return vaf.pending_confirmation(session_id)
    return web.pending_gate(session_id)


def _answer(web, session_id, decision, gate_id):
    import vaf
    if "answer_confirmation" in vaf.__all__:
        return vaf.answer_confirmation(session_id, decision, gate_id=gate_id)
    return web.resolve_gate(session_id, decision, gate_id=gate_id)


def _normalise(frame: str, gate_id: str, cwd: str) -> str:
    return frame.replace(gate_id, "<ID>").replace(json.dumps(cwd)[1:-1], "<CWD>")


@pytest.fixture
def wire(monkeypatch, tmp_path):
    """The real web manager with a live dispatch loop, recording every session frame."""
    from vaf.core import tool_dispatch
    from vaf.core.platform import Platform
    from vaf.harness.web_interface import get_web_interface

    monkeypatch.setattr(Platform, "config_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(tool_dispatch, "_confirmation_bypass_resolver", None)
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    web = get_web_interface()
    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    frames = []

    async def _sent():
        return None

    def _record(session_id, data):
        frames.append((session_id, json.dumps(data)))
        return _sent()

    # On the INSTANCE: the manager is a singleton, and a class patch is shadowed by an
    # instance attribute another test may have left behind.
    monkeypatch.setattr(web, "session_event_coroutine", _record)
    monkeypatch.setattr(web, "_server_loop", loop)
    monkeypatch.setattr(web, "agent_instance", None)
    monkeypatch.setattr(web, "room_route_for_session", lambda sid: None)
    yield web, frames
    loop.call_soon_threadsafe(loop.stop)
    runner.join(timeout=5)
    loop.close()


def _ask_once(web, command):
    """One interactive question through the real chat stages, answered "allow_once" by a
    second thread the way a browser tab answers: it reads the open question (the replay a
    tab gets) and sends back that question's id. Returns (result, replay frame, gate id)."""
    events = []
    fake = bind_chat_stages(SimpleNamespace(
        tools={"danger_probe": _Danger()}, _event_sink=events.append,
        _noninteractive=False,
        _current_turn_thinking_mode=False, _current_chat_source="web",
        current_session_id=SESSION, _current_user_scope_id=SCOPE, _current_user_role="user",
        _current_username="tenant", _run_kind="chat", _ww_training=False,
        _active_tools=set(), _turn_ran_progress_tool=False, _session_workspace=None,
        history=[], main_persistence=None, _record_tool_used=lambda n: None,
        _plan_gate_decision=lambda n, t, tool_args=None: None,
        _working_memory_note_gate=lambda tool_args: None,
        _proactive_reply_gate_decision=lambda n, t, a: None,
        _ask_first_gate_decision=lambda n, t: None,
        _room_mode_gate_decision=lambda n, t, a=None: None,
        get_live_session_subagents=lambda: [], _extract_subagent_goal=lambda a: "",
        model_display_name="probe",
    ))
    box = {}

    def _tab():
        end = time.monotonic() + 10
        while time.monotonic() < end:
            shown = _replay(web, SESSION)
            if shown:
                box["replay"] = json.dumps(shown)
                box["gate_id"] = shown["gate_id"]
                box["answered"] = _answer(web, SESSION, "allow_once", shown["gate_id"])
                return
            time.sleep(0.02)

    tab = threading.Thread(target=_tab, daemon=True)
    tab.start()
    with patch("vaf.core.config.Config.get", side_effect=lambda key, default=None: default):
        result = Agent.execute_tool(fake, "danger_probe", {"command": command})
    tab.join(timeout=10)
    assert box.get("answered") is True, "the question was never open to answer"
    return result, box["replay"], box["gate_id"]


def _settle(frames, count, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and len(frames) < count:
        time.sleep(0.02)


def _gate_frames(frames):
    """The dialog's frames, each read against its declared value types first
    (tests/_value_types.py)."""
    for _sid, f in frames:
        assert_conforms(json.loads(f))
    return [(sid, f) for sid, f in frames
            if json.loads(f).get("type") in ("gate_required", "gate_decision")]


def test_the_dialog_frames_are_unchanged(wire):
    """MUTATION: the web side rebuilds the frame with `sessionId` first, or pushes the
    whole notice instead of its payload."""
    import os
    web, frames = wire
    result, _replayed, gate_id = _ask_once(web, "rm -rf build")
    assert result == "RAN"
    _settle(frames, 2)
    gate = _gate_frames(frames)
    cwd = os.getcwd()
    assert [(sid, _normalise(f, gate_id, cwd)) for sid, f in gate] == [
        (SESSION, GATE_REQUIRED), (SESSION, GATE_DECISION)]


def test_the_replay_equals_the_live_frame(wire):
    """A tab that opens the chat while the dialog waits gets the very frame the live tabs
    got. MUTATION: keep the stored copy without `sessionId`, or keep it in another order."""
    web, frames = wire
    _result, replayed, _gate_id = _ask_once(web, "rm -rf build")
    _settle(frames, 1)
    live = [f for _sid, f in _gate_frames(frames) if json.loads(f)["type"] == "gate_required"]
    assert live == [replayed]


def test_command_categories_keep_their_place(wire):
    """The classifier's categories sit between `always_trusts_folder` and `sessionId`."""
    import os
    web, frames = wire
    _result, replayed, gate_id = _ask_once(web, "git push --force")
    _settle(frames, 2)
    live = [f for _sid, f in _gate_frames(frames) if json.loads(f)["type"] == "gate_required"]
    assert [_normalise(f, gate_id, os.getcwd()) for f in live] == [GATE_REQUIRED_CATEGORIES]
    assert live == [replayed]


def test_the_browsers_dialog_names_the_folder_always_trusts():
    """The page has the question's `cwd` from its frame. It shows it where "Always allow" is
    offered and trusts a folder, the condition of the terminal's screen, and a long path wraps
    and scrolls inside the dialog. MUTATION: drop either half of the condition, or the
    `break-all` - red."""
    page = (Path(__file__).resolve().parents[1] / "web" / "app" / "page.tsx").read_text(
        encoding="utf-8")
    dialog = page[page.index("{gateRequest && ("):page.index("answerGate('allow_always')")]
    shown = dialog[dialog.index("{gateRequest.cwd &&"):dialog.index("{gateRequest.cwd}</code>")]
    condition = shown[:shown.index("&& (")]
    assert "gateRequest.offer_standing !== false" in condition
    assert "gateRequest.always_trusts_folder !== false" in condition
    assert "tMain('gateFolder')" in shown
    assert "break-all" in shown and "overflow-y-auto" in shown
