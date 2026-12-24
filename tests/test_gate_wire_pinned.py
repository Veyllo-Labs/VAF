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
import shutil
import subprocess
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


_WEB = Path(__file__).resolve().parents[1] / "web"


def _node(script):
    """What a line of JavaScript prints, as JSON."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed here")
    done = subprocess.run(["node", "-e", f"console.log(JSON.stringify({script}))"],
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _dialog():
    page = (_WEB / "app" / "page.tsx").read_text(encoding="utf-8")
    start = page.index("{gateRequest && (")
    return page[start:page.index("</main>", start)]


def test_the_browsers_dialog_names_the_folder_always_trusts():
    """The page has the question's `cwd` from its frame and shows it where "Always allow" is
    offered AND trusts a folder, the condition of the terminal's screen; a frame from before the
    two flags offers both. MUTATION: drop either flag, or join them with `||` - red."""
    dialog = _dialog()
    start = dialog.index("{gateRequest.cwd &&") + 1
    condition = dialog[start:dialog.index("&& (", start)]
    cases = [{"cwd": cwd, "offer_standing": offers, "always_trusts_folder": trusts}
             for cwd in ("/srv/site", "") for offers in (True, False) for trusts in (True, False)]
    shown = _node(f"{json.dumps(cases)}.map(gateRequest => Boolean({condition}))")
    assert shown == [True] + [False] * 7
    assert _node(f"[{{cwd: '/srv'}}].map(gateRequest => Boolean({condition}))") == [True]


def test_a_long_folder_keeps_its_end():
    """The folder itself tells two apart, so the middle is what goes, and the whole path is the
    tooltip. A character outside the basic plane is never cut in half. MUTATION: cut the end
    off in `clipMiddle` - red; cut the string and not its characters - red."""
    source = (_WEB / "lib" / "utils.ts").read_text(encoding="utf-8")
    start = source.index("export function clipMiddle")
    function = source[start:source.index("\n}\n", start) + 2]
    for typed, plain in (("export ", ""), ("text: string, limit: number): string", "text, limit)")):
        assert typed in function
        function = function.replace(typed, plain)
    path = "/home/user/" + "deep/" * 100 + "website"
    wide = "\U00020000" * 300
    short, long, cut, whole = _node(
        f"(() => {{ {function} return [clipMiddle('/srv/site', 240), "
        f"clipMiddle({json.dumps(path)}, 240), clipMiddle({json.dumps(wide)}, 240), "
        f"clipMiddle({json.dumps(wide[:200])}, 240)]; }})()")
    assert cut == wide[:117] + " ... " + wide[:118] and whole == wide[:200]
    assert short == "/srv/site" and len(long) == 240
    assert long.startswith("/home/user/deep/") and long.endswith("deep/website")
    shown = _dialog()
    assert "clipMiddle(gateRequest.cwd, 240)" in shown and "title={gateRequest.cwd}" in shown


def test_the_dialog_is_never_taller_than_the_screen():
    """The title and the answers stay on the screen and the body between them scrolls; measured
    in a browser once, held here by the classes. MUTATION: drop one of them - red."""
    dialog = _dialog()
    card = dialog[dialog.index("max-w-md"):]
    assert "max-h-[calc(100dvh-2rem)] flex flex-col" in card[:card.index(">")]
    assert 'className="shrink-0 flex items-center' in dialog
    assert 'className="p-5 pb-0 space-y-3 min-h-0 overflow-y-auto"' in dialog
    assert "'shrink-0 grid grid-cols-2" in dialog
