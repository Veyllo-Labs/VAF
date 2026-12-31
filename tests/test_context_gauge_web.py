# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a `stats` frame changes on the gauge of the open chat: `web/lib/contextGauge.ts` in node,
and the one frame of the server whose `used` is 0 and still a chat's."""
import json
from pathlib import Path

import pytest

from test_live_view_web import _run

ROOT = Path(__file__).resolve().parents[1]
GAUGE = ROOT / "web" / "lib" / "contextGauge.ts"
PAGE = ROOT / "web" / "app" / "page.tsx"

OPEN = {"tokens": 8000, "max_tokens": 32000, "percent": 25, "message_count": 7,
        "history_tokens": 6000, "input_tokens": 5}


def _after(prev, frame):
    return _run(GAUGE, f"m.gaugeAfterStats({json.dumps(prev)}, {json.dumps(frame)})")


@pytest.mark.parametrize("frame, changed", [
    # After a settings save: the window alone, whose size may be another model's.
    ({"stats": {"used": 0, "total": 128000, "percent": 0.0, "api": True}},
     {"max_tokens": 128000, "percent": 6.3}),
    ({"stats": {"used": 0, "total": 4000, "percent": 0.0}}, {"max_tokens": 4000, "percent": 100}),
    ({"stats": {"used": 0, "total": 0, "percent": 0.0}}, {"max_tokens": 0, "percent": 0}),
    # An empty chat that was opened, a room's turn, and figures of the machine: as sent.
    ({"sessionId": "web-1", "stats": {"used": 0, "total": 128000, "percent": 0.0}},
     {"tokens": 0, "max_tokens": 128000, "percent": 0}),
    ({"roomId": "room-1", "stats": {"used": 0, "total": 9, "percent": 0.0}},
     {"tokens": 0, "max_tokens": 9, "percent": 0}),
    ({"stats": {"used": 500, "total": 1000, "percent": 50.0, "input_tokens": 9}},
     {"tokens": 500, "max_tokens": 1000, "percent": 50, "input_tokens": 9}),
    ({"stats": {"used": 1, "total": 8}}, {"tokens": 1, "max_tokens": 8, "percent": 12.5}),
    ({"stats": {"used": "x", "total": 8}}, {}),
    ({}, {}),
])
def test_a_frame_without_a_chat_and_nothing_used_keeps_the_chats_figures(frame, changed):
    """MUTATIONS in contextGauge.ts: `windowOnly` false; without the question for `sessionId`,
    or for `roomId`; without `Math.min` - red."""
    assert _after(OPEN, frame) == {**OPEN, **changed}


def test_the_first_frame_fills_an_empty_gauge():
    """MUTATION: read `prev.tokens` without asking for `prev` - red."""
    frame = {"stats": {"used": 0, "total": 1000, "percent": 0.0}}
    first = {"tokens": 0, "max_tokens": 1000, "percent": 0, "message_count": 0}
    assert _after(None, frame) == first
    assert _after({**first, "max_tokens": 8192}, frame) == first


def test_the_page_uses_it():
    """MUTATION: build the gauge in the `stats` branch by hand again - red."""
    source = PAGE.read_text(encoding="utf-8")
    branch = source.split("data.type === 'stats'", 1)[1].split("else if (data.type ===", 1)[0]
    assert "setContextStats((prev: any) => gaugeAfterStats(prev, data))" in branch
    assert branch.count("setContextStats(") == 1


def test_an_opened_chats_estimate_names_the_chat(monkeypatch, tmp_path):
    """An empty chat is 0 full. Without its id the page would read the frame as "the window
    alone" and keep the figures of the chat before. MUTATION: drop `sessionId` from the
    `stats` answer of `load_session` - red."""
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    from server_app import shared_app
    from vaf.harness import web_server
    account = "ab12cd34-0000-4000-8000-00000000000b"
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "7", "user_scope_id": account, "username": "bob", "role": "user"},
                       "s" * 32, algorithm="HS256")
    chat = web_server.session_mgr.new(name="Empty", user_scope_id=account)
    web_server.session_mgr.save(chat)
    try:
        with TestClient(shared_app(), client=("127.0.0.1", 40000)).websocket_connect(
                f"/ws?token={token}") as ws:
            ws.send_text(json.dumps({"type": "load_session", "id": chat.id}))
            for _ in range(200):
                frame = ws.receive_json()
                if frame["type"] == "stats" and "sessionId" in frame:
                    break
                assert frame["type"] != "context_status", "the estimate came without the chat"
            else:
                pytest.fail("no estimate")
    finally:
        web_server.session_mgr.delete(chat.id)
    assert frame["sessionId"] == chat.id and frame["stats"]["used"] == 0
