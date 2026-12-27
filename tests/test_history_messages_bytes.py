# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The bytes of a `history_update`'s messages, pinned, and the shape of every element drawn.

The elements of `history_update.messages` are declared (`history_message`, with its
`history_image` and `history_file` lists, vaf/harness/ws_protocol.py) and built by one builder
per element in vaf/harness/web_server.py. The page keeps its own copy of a chat's transcript
and compares it with what the server sends, so a key moved inside an element is a change on
the wire even when no field changed: the expected strings below are the bytes the projection
sent before the builders existed, key order included, and every case must still give them.

The seeded draw generates sessions the store could hold, malformed rounds and files
included, and checks the declared shapes on every element the projection returns.
"""
import json
import random
from types import SimpleNamespace
from unittest import mock

import pytest

from _value_types import assert_conforms
from vaf.core.session import CREATED_FILES_KEY, TURN_ID_KEY, TURN_ROUNDS_KEY, Message, Session

SID = "web-chat-0001"
SCOPE = "ab12cd34"


def _session(sid: str = SID) -> Session:
    """One chat that reaches every writer of an element: images of every stored form, a turn
    laid out per round (the second round without text), a proactive bubble, an app agent's
    request (a user message with a kind and an image), tool cards by top-level and by metadata
    name, a bounded run's abort, a context row, and created files on a named turn, an unnamed
    turn (twice, the dedup), no turn, an unknown turn and junk."""
    s = Session(id=sid, name="Chat")
    s.metadata["user_scope_id"] = SCOPE
    s.messages = [
        Message(role="user", content="look", timestamp="2026-03-01T10:00:00",
                metadata={TURN_ID_KEY: "t1", "images": [
                    {"path": "/home/user/a b.png", "name": "a b.png"},
                    {"data": "QUJD", "mime_type": "image/png", "name": "c.png"},
                    {"data": "REVG"},
                    "junk"]}),
        Message(role="assistant", content="", timestamp="2026-03-01T10:00:01",
                tool_calls=[{"id": "c1", "type": "function",
                             "function": {"name": "read_file", "arguments": "{}"}},
                            {"id": "c2", "type": "function",
                             "function": {"name": "bash", "arguments": "{}"}}]),
        Message(role="tool", content="file text", timestamp="2026-03-01T10:00:02",
                tool_call_id="c1", name="read_file"),
        Message(role="tool", content="", timestamp="2026-03-01T10:00:03",
                tool_call_id="c2", name="bash", metadata={"toolStatus": "error"}),
        Message(role="assistant", content="Reading. All done.", timestamp="2026-03-01T10:00:09",
                metadata={TURN_ID_KEY: "t1", TURN_ROUNDS_KEY: [
                    {"round": 1, "text": "Reading.", "tool_call_ids": ["c1"], "answer": False},
                    {"round": 2, "text": "", "tool_call_ids": ["c2"]},
                    {"round": 3, "text": "All done.", "tool_call_ids": [], "answer": True}]}),
        Message(role="assistant", content="I had a thought.", timestamp="2026-03-01T11:00:00",
                kind="thinking"),
        Message(role="user", content="and now?", timestamp="2026-03-01T12:00:00"),
        # A request the agent of the person's app wrote: a user message with a kind and an
        # image, the one element that carries both.
        Message(role="user", content="from the app", timestamp="2026-03-01T12:00:01",
                kind="app_agent",
                metadata={"images": [{"path": "/home/user/app shot.png",
                                      "name": "app shot.png"}]}),
        Message(role="assistant", content="Now this.", timestamp="2026-03-01T12:00:05",
                metadata={TURN_ID_KEY: "t2"}),
        Message(role="tool", content="[VAF_TOOL_STOPPED] stopped", timestamp="2026-03-01T12:00:06",
                metadata={"toolName": "web_fetch", "toolId": "c3"}),
        Message(role="system", content="context row", timestamp="2026-03-01T12:00:07"),
    ]
    s.runtime_state = {CREATED_FILES_KEY: [
        {"path": "/home/user/out/report.md", "name": "report.md", "turnId": "t1"},
        {"path": "/home/user/out/chart.png", "purpose": "chart", "toolId": "c9", "turnId": "t2"},
        {"path": "/home/user/out/chart.png", "purpose": "chart", "toolId": "c9", "turnId": "t2"},
        {"path": "/home/user/out/late.txt", "ts": "2026-03-01T12:30:00", "toolId": "c3"},
        {"path": "/home/user/out/gone.txt", "name": "gone.txt", "turnId": "t404"},
        "junk",
    ]}
    return s


_FULL_FILE = {"path": "/home/user/out/x.csv", "name": "x.csv", "purpose": "data", "toolId": "c4",
              "ts": "2026-03-01T09:00:00"}
_PLAIN_FILE = {"path": "/home/user/out/plain.txt"}
_QUEUED_IMAGES = [{"path": "/w/p.png", "name": "p.png"}]


def _elements(entries: list) -> list:
    """Transcript elements, read against their declared value types as the `messages` of a
    `history_update` (tests/_value_types.py), and handed back."""
    assert_conforms({"messages": entries}, "history_update")
    return entries


def render(server, prompt_entry) -> dict:
    """Every pinned case, as the JSON text it sends, each read against its declared value types
    first. `prompt_entry(content, timestamp, images=None)` builds the typed prompt the live
    record keeps."""
    from vaf.harness.live_view import LiveViewLedger

    out = {"projection": json.dumps(_elements(server._history_projection(_session(), SID)))}
    with mock.patch("vaf.core.thinking_mode.pop_user_reply_for_session",
                    lambda sid: {"reply": "  yes please ", "at": "2026-03-01T13:00:00"}):
        out["thinking"] = json.dumps(_elements(server._history_projection(
            _session("thinking_abc"), "thinking_abc")))
    for auto_load in (False, True):
        ledger = LiveViewLedger(owner_of=lambda sid: SCOPE)
        ledger.set_prompt(SID, "t1", prompt_entry("look", "2026-03-01T10:00:00"), owner=SCOPE)
        ledger.set_prompt(SID, "t9", prompt_entry("queued q", "2026-03-01T14:00:00",
                                                  _QUEUED_IMAGES), owner=SCOPE)
        activity = {"isActive": True, "currentStatus": "working", "chatWait": None}
        with mock.patch.object(server.manager, "live_view", ledger), \
                mock.patch.object(server, "_session_is_active", lambda sid, besides=(): True), \
                mock.patch.object(server, "_session_activity",
                                  lambda sid, besides=(): dict(activity)):
            frame = server._live_history_update(_session(), SID, auto_load=auto_load)
        assert_conforms(frame)
        out[f"live{'_auto' if auto_load else ''}"] = json.dumps(frame)
    # A thinking chat opened while a turn is queued: its reply goes before the prompts.
    ledger = LiveViewLedger(owner_of=lambda sid: SCOPE)
    ledger.set_prompt("thinking_abc", "t9", prompt_entry("queued q", "2026-03-01T14:00:00"),
                      owner=SCOPE)
    with mock.patch.object(server.manager, "live_view", ledger), \
            mock.patch.object(server, "_session_is_active", lambda sid, besides=(): True), \
            mock.patch.object(server, "_session_activity", lambda sid, besides=(): {
                "isActive": True, "currentStatus": "working", "chatWait": None}), \
            mock.patch("vaf.core.thinking_mode.pop_user_reply_for_session",
                       lambda sid: {"reply": "yes", "at": "2026-03-01T13:00:00"}):
        frame = server._live_history_update(_session("thinking_abc"), "thinking_abc")
        assert_conforms(frame)
        out["thinking_live"] = json.dumps(frame)
    out["prompt"] = json.dumps(_elements([prompt_entry("plain", "2026-03-01T15:00:00")])[0])
    out["prompt_images"] = json.dumps(_elements([prompt_entry(
        "with pictures", "2026-03-01T15:00:01", _QUEUED_IMAGES + [{"data": "QUJD"}, 7])])[0])
    for name, f in (("chip_full", _FULL_FILE), ("chip_plain", _PLAIN_FILE)):
        entry = [{"role": "assistant", "content": "a", "timestamp": "2026-03-01T09:00:00"}]
        out[name] = json.dumps(_elements(server._attach_created_files(entry, [f]))[0]["files"])
    return out


# The bytes the projection sent before its elements had builders, captured case by case
# from `render` on the code of that time: key order is part of them. Since then a stored
# question names its turn, as the same question did while it waited (`"turnId": "t1"`).
EXPECTED = {
    'projection': (
        '[{"role": "user", "content": "look", "timestamp": "2026-03-01T10:00:00", '
        '"images": [{"url": "/api/file?path=/home/user/a%20b.png", "name": "a b.png"}, '
        '{"url": "data:image/png;base64,QUJD", "name": "c.png"}, '
        '{"url": "data:image/jpeg;base64,REVG", "name": "image"}], "turnId": "t1"}, '
        '{"role": "assistant", '
        '"content": "Reading.", "timestamp": "2026-03-01T10:00:09", "round": 1, '
        '"roundAnswer": false, "turnId": "t1"}, {"role": "tool", "content": "file text", '
        '"timestamp": "2026-03-01T10:00:02", "toolName": "read_file", "toolId": "c1", '
        '"toolStatus": "completed"}, {"role": "tool", "content": "", '
        '"timestamp": "2026-03-01T10:00:03", "toolName": "bash", "toolId": "c2", '
        '"toolStatus": "error"}, {"role": "assistant", "content": "All done.", '
        '"timestamp": "2026-03-01T10:00:09.002000", "round": 3, "roundAnswer": true, '
        '"turnId": "t1", "files": [{"path": "/home/user/out/report.md", "name": "report.md"}]}, '
        '{"role": "assistant", "content": "I had a thought.", '
        '"timestamp": "2026-03-01T11:00:00", "kind": "thinking"}, {"role": "user", '
        '"content": "and now?", "timestamp": "2026-03-01T12:00:00"}, {"role": "user", '
        '"content": "from the app", "timestamp": "2026-03-01T12:00:01", "kind": "app_agent", '
        '"images": [{"url": "/api/file?path=/home/user/app%20shot.png", '
        '"name": "app shot.png"}]}, {"role": "assistant", "content": "Now this.", '
        '"timestamp": "2026-03-01T12:00:05", "turnId": "t2", '
        '"files": [{"path": "/home/user/out/chart.png", "name": "chart.png", "purpose": "chart", '
        '"toolId": "c9"}, {"path": "/home/user/out/late.txt", "name": "late.txt", '
        '"toolId": "c3"}]}, {"role": "tool", "content": "[VAF_TOOL_STOPPED] stopped", '
        '"timestamp": "2026-03-01T12:00:06", "toolName": "web_fetch", "toolId": "c3", '
        '"toolStatus": "unknown"}, {"role": "system", "content": "context row", '
        '"timestamp": "2026-03-01T12:00:07"}]'
    ),
    'thinking': (
        '[{"role": "user", "content": "look", "timestamp": "2026-03-01T10:00:00", '
        '"images": [{"url": "/api/file?path=/home/user/a%20b.png", "name": "a b.png"}, '
        '{"url": "data:image/png;base64,QUJD", "name": "c.png"}, '
        '{"url": "data:image/jpeg;base64,REVG", "name": "image"}], "turnId": "t1"}, '
        '{"role": "assistant", '
        '"content": "Reading.", "timestamp": "2026-03-01T10:00:09", "round": 1, '
        '"roundAnswer": false, "turnId": "t1"}, {"role": "tool", "content": "file text", '
        '"timestamp": "2026-03-01T10:00:02", "toolName": "read_file", "toolId": "c1", '
        '"toolStatus": "completed"}, {"role": "tool", "content": "", '
        '"timestamp": "2026-03-01T10:00:03", "toolName": "bash", "toolId": "c2", '
        '"toolStatus": "error"}, {"role": "assistant", "content": "All done.", '
        '"timestamp": "2026-03-01T10:00:09.002000", "round": 3, "roundAnswer": true, '
        '"turnId": "t1", "files": [{"path": "/home/user/out/report.md", "name": "report.md"}]}, '
        '{"role": "assistant", "content": "I had a thought.", '
        '"timestamp": "2026-03-01T11:00:00", "kind": "thinking"}, {"role": "user", '
        '"content": "and now?", "timestamp": "2026-03-01T12:00:00"}, {"role": "user", '
        '"content": "from the app", "timestamp": "2026-03-01T12:00:01", "kind": "app_agent", '
        '"images": [{"url": "/api/file?path=/home/user/app%20shot.png", '
        '"name": "app shot.png"}]}, {"role": "assistant", "content": "Now this.", '
        '"timestamp": "2026-03-01T12:00:05", "turnId": "t2", '
        '"files": [{"path": "/home/user/out/chart.png", "name": "chart.png", "purpose": "chart", '
        '"toolId": "c9"}, {"path": "/home/user/out/late.txt", "name": "late.txt", '
        '"toolId": "c3"}]}, {"role": "tool", "content": "[VAF_TOOL_STOPPED] stopped", '
        '"timestamp": "2026-03-01T12:00:06", "toolName": "web_fetch", "toolId": "c3", '
        '"toolStatus": "unknown"}, {"role": "system", "content": "context row", '
        '"timestamp": "2026-03-01T12:00:07"}, {"role": "user", '
        '"content": "User replied: yes please", "timestamp": "2026-03-01T13:00:00"}]'
    ),
    'live': (
        '{"type": "history_update", "messages": [{"role": "user", "content": "look", '
        '"timestamp": "2026-03-01T10:00:00", '
        '"images": [{"url": "/api/file?path=/home/user/a%20b.png", "name": "a b.png"}, '
        '{"url": "data:image/png;base64,QUJD", "name": "c.png"}, '
        '{"url": "data:image/jpeg;base64,REVG", "name": "image"}], "turnId": "t1"}, '
        '{"role": "assistant", '
        '"content": "Reading.", "timestamp": "2026-03-01T10:00:09", "round": 1, '
        '"roundAnswer": false, "turnId": "t1"}, {"role": "tool", "content": "file text", '
        '"timestamp": "2026-03-01T10:00:02", "toolName": "read_file", "toolId": "c1", '
        '"toolStatus": "completed"}, {"role": "tool", "content": "", '
        '"timestamp": "2026-03-01T10:00:03", "toolName": "bash", "toolId": "c2", '
        '"toolStatus": "error"}, {"role": "assistant", "content": "All done.", '
        '"timestamp": "2026-03-01T10:00:09.002000", "round": 3, "roundAnswer": true, '
        '"turnId": "t1", "files": [{"path": "/home/user/out/report.md", "name": "report.md"}]}, '
        '{"role": "assistant", "content": "I had a thought.", '
        '"timestamp": "2026-03-01T11:00:00", "kind": "thinking"}, {"role": "user", '
        '"content": "and now?", "timestamp": "2026-03-01T12:00:00"}, {"role": "user", '
        '"content": "from the app", "timestamp": "2026-03-01T12:00:01", "kind": "app_agent", '
        '"images": [{"url": "/api/file?path=/home/user/app%20shot.png", '
        '"name": "app shot.png"}]}, {"role": "assistant", "content": "Now this.", '
        '"timestamp": "2026-03-01T12:00:05", "turnId": "t2", '
        '"files": [{"path": "/home/user/out/chart.png", "name": "chart.png", "purpose": "chart", '
        '"toolId": "c9"}, {"path": "/home/user/out/late.txt", "name": "late.txt", '
        '"toolId": "c3"}]}, {"role": "tool", "content": "[VAF_TOOL_STOPPED] stopped", '
        '"timestamp": "2026-03-01T12:00:06", "toolName": "web_fetch", "toolId": "c3", '
        '"toolStatus": "unknown"}, {"role": "system", "content": "context row", '
        '"timestamp": "2026-03-01T12:00:07"}, {"role": "user", "content": "queued q", '
        '"timestamp": "2026-03-01T14:00:00", "images": [{"url": "/api/file?path=/w/p.png", '
        '"name": "p.png"}], "turnId": "t9"}], "sessionId": "web-chat-0001", "isActive": true, '
        '"currentStatus": "working", "chatWait": null, "live": true}'
    ),
    'live_auto': (
        '{"type": "history_update", "messages": [{"role": "user", "content": "look", '
        '"timestamp": "2026-03-01T10:00:00", '
        '"images": [{"url": "/api/file?path=/home/user/a%20b.png", "name": "a b.png"}, '
        '{"url": "data:image/png;base64,QUJD", "name": "c.png"}, '
        '{"url": "data:image/jpeg;base64,REVG", "name": "image"}], "turnId": "t1"}, '
        '{"role": "assistant", '
        '"content": "Reading.", "timestamp": "2026-03-01T10:00:09", "round": 1, '
        '"roundAnswer": false, "turnId": "t1"}, {"role": "tool", "content": "file text", '
        '"timestamp": "2026-03-01T10:00:02", "toolName": "read_file", "toolId": "c1", '
        '"toolStatus": "completed"}, {"role": "tool", "content": "", '
        '"timestamp": "2026-03-01T10:00:03", "toolName": "bash", "toolId": "c2", '
        '"toolStatus": "error"}, {"role": "assistant", "content": "All done.", '
        '"timestamp": "2026-03-01T10:00:09.002000", "round": 3, "roundAnswer": true, '
        '"turnId": "t1", "files": [{"path": "/home/user/out/report.md", "name": "report.md"}]}, '
        '{"role": "assistant", "content": "I had a thought.", '
        '"timestamp": "2026-03-01T11:00:00", "kind": "thinking"}, {"role": "user", '
        '"content": "and now?", "timestamp": "2026-03-01T12:00:00"}, {"role": "user", '
        '"content": "from the app", "timestamp": "2026-03-01T12:00:01", "kind": "app_agent", '
        '"images": [{"url": "/api/file?path=/home/user/app%20shot.png", '
        '"name": "app shot.png"}]}, {"role": "assistant", "content": "Now this.", '
        '"timestamp": "2026-03-01T12:00:05", "turnId": "t2", '
        '"files": [{"path": "/home/user/out/chart.png", "name": "chart.png", "purpose": "chart", '
        '"toolId": "c9"}, {"path": "/home/user/out/late.txt", "name": "late.txt", '
        '"toolId": "c3"}]}, {"role": "tool", "content": "[VAF_TOOL_STOPPED] stopped", '
        '"timestamp": "2026-03-01T12:00:06", "toolName": "web_fetch", "toolId": "c3", '
        '"toolStatus": "unknown"}, {"role": "system", "content": "context row", '
        '"timestamp": "2026-03-01T12:00:07"}, {"role": "user", "content": "queued q", '
        '"timestamp": "2026-03-01T14:00:00", "images": [{"url": "/api/file?path=/w/p.png", '
        '"name": "p.png"}], "turnId": "t9"}], "sessionId": "web-chat-0001", "isActive": true, '
        '"currentStatus": "working", "chatWait": null, "live": true, "autoLoad": true}'
    ),
    'thinking_live': (
        '{"type": "history_update", "messages": [{"role": "user", "content": "look", '
        '"timestamp": "2026-03-01T10:00:00", '
        '"images": [{"url": "/api/file?path=/home/user/a%20b.png", "name": "a b.png"}, '
        '{"url": "data:image/png;base64,QUJD", "name": "c.png"}, '
        '{"url": "data:image/jpeg;base64,REVG", "name": "image"}], "turnId": "t1"}, '
        '{"role": "assistant", '
        '"content": "Reading.", "timestamp": "2026-03-01T10:00:09", "round": 1, '
        '"roundAnswer": false, "turnId": "t1"}, {"role": "tool", "content": "file text", '
        '"timestamp": "2026-03-01T10:00:02", "toolName": "read_file", "toolId": "c1", '
        '"toolStatus": "completed"}, {"role": "tool", "content": "", '
        '"timestamp": "2026-03-01T10:00:03", "toolName": "bash", "toolId": "c2", '
        '"toolStatus": "error"}, {"role": "assistant", "content": "All done.", '
        '"timestamp": "2026-03-01T10:00:09.002000", "round": 3, "roundAnswer": true, '
        '"turnId": "t1", "files": [{"path": "/home/user/out/report.md", "name": "report.md"}]}, '
        '{"role": "assistant", "content": "I had a thought.", '
        '"timestamp": "2026-03-01T11:00:00", "kind": "thinking"}, {"role": "user", '
        '"content": "and now?", "timestamp": "2026-03-01T12:00:00"}, {"role": "user", '
        '"content": "from the app", "timestamp": "2026-03-01T12:00:01", "kind": "app_agent", '
        '"images": [{"url": "/api/file?path=/home/user/app%20shot.png", '
        '"name": "app shot.png"}]}, {"role": "assistant", "content": "Now this.", '
        '"timestamp": "2026-03-01T12:00:05", "turnId": "t2", '
        '"files": [{"path": "/home/user/out/chart.png", "name": "chart.png", "purpose": "chart", '
        '"toolId": "c9"}, {"path": "/home/user/out/late.txt", "name": "late.txt", '
        '"toolId": "c3"}]}, {"role": "tool", "content": "[VAF_TOOL_STOPPED] stopped", '
        '"timestamp": "2026-03-01T12:00:06", "toolName": "web_fetch", "toolId": "c3", '
        '"toolStatus": "unknown"}, {"role": "system", "content": "context row", '
        '"timestamp": "2026-03-01T12:00:07"}, {"role": "user", "content": "User replied: yes", '
        '"timestamp": "2026-03-01T13:00:00"}, {"role": "user", "content": "queued q", '
        '"timestamp": "2026-03-01T14:00:00", "turnId": "t9"}], "sessionId": "thinking_abc", '
        '"isActive": true, "currentStatus": "working", "chatWait": null, "live": true}'
    ),
    'prompt': (
        '{"role": "user", "content": "plain", "timestamp": "2026-03-01T15:00:00"}'
    ),
    'prompt_images': (
        '{"role": "user", "content": "with pictures", "timestamp": "2026-03-01T15:00:01", '
        '"images": [{"url": "/api/file?path=/w/p.png", "name": "p.png"}, '
        '{"url": "data:image/jpeg;base64,QUJD", "name": "image"}]}'
    ),
    'chip_full': (
        '[{"path": "/home/user/out/x.csv", "name": "x.csv", "purpose": "data", "toolId": "c4"}]'
    ),
    'chip_plain': (
        '[{"path": "/home/user/out/plain.txt", "name": "plain.txt"}]'
    ),
}


@pytest.fixture(scope="module")
def server():
    import vaf.harness.web_server as server
    return server


@pytest.fixture(scope="module")
def rendered(server) -> dict:
    return render(server, server._prompt_entry)


@pytest.mark.parametrize("case", sorted(EXPECTED))
def test_the_history_messages_keep_their_bytes(rendered, case: str) -> None:
    """MUTATIONS: store `toolId` before `purpose` in `_file_chip` - chip_full, projection,
    thinking and both live cases red; `out.extend(prompts)` before the thinking block -
    thinking_live red; put `images` before `timestamp` in `_prompt_entry` - prompt_images and
    both live cases red; store `images` before `kind` in `_stored_entry` - projection,
    thinking, both live cases and thinking_live red."""
    assert rendered[case] == EXPECTED[case]


def test_the_file_chip_builder_keeps_its_bytes(server) -> None:
    """The chip on its own, beside the chip `_attach_created_files` places: the same bytes."""
    assert json.dumps([server._file_chip(_FULL_FILE)]) == EXPECTED["chip_full"]
    assert json.dumps([server._file_chip(_PLAIN_FILE)]) == EXPECTED["chip_plain"]


def test_a_stored_chat_keeps_the_value_types_when_read_back(server) -> None:
    """The fields the projection passes on as the stored message holds them (`content`,
    `timestamp`, `kind`, `toolName`, `toolId`, `toolStatus`) are text wherever VAF writes them:
    `Message.to_dict` writes no null, a message stored without a `timestamp` (an older file) is
    read back with the time of reading, and a tool card without a stored name or id leaves the
    key out. A chat written by VAF, saved and read back, projects within the declared value
    types with nothing left out of the check. MUTATIONS: `entry["kind"] = _kind` without its
    `if` in `_stored_entry` - red; `Message.to_dict` returning `asdict(self)` whole - red."""
    s = _session()
    s.add_message("tool", "no name, no id")
    s.add_message("assistant", "plain", metadata={TURN_ID_KEY: "t7"})
    stored = json.loads(json.dumps(s.to_dict()))
    assert all(value is not None for message in stored["messages"] for value in message.values())
    stored["messages"].append({"role": "user", "content": "an older line"})
    loaded = Session.from_dict(stored)
    entries = server._history_projection(loaded, SID)
    assert len(entries) >= len(stored["messages"]) - 2
    for entry in entries:
        assert not [key for key, value in entry.items() if value is None], entry
    assert_conforms({"messages": entries}, "history_update")


# ── the seeded draw ─────────────────────────────────────────────────────────────────────

_IDS = ("c1", "c2", "c3", "", None, 5)
_TURNS = ("t1", "t2", "t3", "", None, 7)
_TEXTS = ("", "hi", "Reading.", "  ", "[VAF_TOOL_TIMEOUT] late", "[VAF_TOOL_STOPPED] gone",
          "[ASYNC_ACK] ok", "a [dim]x[/dim] b", None)


def _timestamp(rng: random.Random):
    return rng.choice((None, "", "junk", "2025-01-01T00:00:00",
                       f"2026-03-01T1{rng.randint(0, 9)}:00:0{rng.randint(0, 9)}"))


def _image(rng: random.Random):
    return rng.choice(({"path": "/home/user/x y.png", "name": "x y.png"}, {"path": "/w/a.png"},
                       {"data": "QUJD", "mime_type": "image/png"}, {"data": "REVG"},
                       {"data": ""}, {"name": "n"}, "junk", 3))


def _round(rng: random.Random):
    if rng.random() < 0.15:
        return rng.choice(("junk", 5, None, ["r"]))
    r = {"round": rng.choice((1, 2, 3, "2", 0, -1, 10 ** 9, None, "x")),
         "text": rng.choice(_TEXTS),
         "tool_call_ids": rng.choice((["c1"], ["c2", "c3"], [], "c1", None, [None, "c2"]))}
    if rng.random() < 0.6:
        r["answer"] = rng.choice((True, False, "yes", None))
    return r


def _message(rng: random.Random):
    role = rng.choice(("user", "assistant", "tool", "system", "assistant", "user", "other"))
    meta = None
    if rng.random() < 0.7:
        meta = {}
        if rng.random() < 0.4:
            meta["images"] = rng.choice(([_image(rng) for _ in range(rng.randint(0, 4))], "junk"))
        if rng.random() < 0.5:
            meta[TURN_ID_KEY] = rng.choice(_TURNS)
        if rng.random() < 0.3:
            meta[TURN_ROUNDS_KEY] = rng.choice(
                ([_round(rng) for _ in range(rng.randint(0, 4))], "junk", None))
        for key in ("toolName", "toolId", "toolStatus"):
            if rng.random() < 0.2:
                meta[key] = rng.choice(("web_fetch", "c2", "error", "", None))
    fields = {"role": role, "content": rng.choice(_TEXTS), "timestamp": _timestamp(rng),
              "metadata": meta,
              "tool_calls": rng.choice((None, [], [{"id": rng.choice(_IDS)} for _ in range(2)],
                                        ["junk"])),
              "tool_call_id": rng.choice(_IDS), "name": rng.choice(("read_file", None, "")),
              "kind": rng.choice((None, None, None, "thinking", "nudge", ""))}
    if rng.random() < 0.5:
        return Message(**fields)
    return {key: value for key, value in fields.items() if value is not None or rng.random() < 0.5}


def _file(rng: random.Random):
    if rng.random() < 0.1:
        return rng.choice(("junk", None, 4))
    f = {"path": rng.choice(("/home/user/out/a.txt", "/home/user/out/b c.md", "", None))}
    for key, values in (("name", ("a.txt", "", None)), ("purpose", ("chart", "", None)),
                        ("toolId", ("c1", "", None)), ("turnId", _TURNS),
                        ("ts", ("2026-03-01T12:00:00", "", None))):
        if rng.random() < 0.5:
            f[key] = rng.choice(values)
    return f


def draw(rng: random.Random) -> tuple:
    """One generated chat as `(loaded, sid, reply)`: 0 to 30 messages and 0 to 20 created
    files, and for a thinking chat the stored reply its projection pops."""
    loaded = SimpleNamespace(
        messages=[_message(rng) for _ in range(rng.randint(0, 30))],
        runtime_state={CREATED_FILES_KEY: [_file(rng) for _ in range(rng.randint(0, 20))]},
        metadata={})
    sid = rng.choice((SID, "thinking_abc"))
    reply = rng.choice((None, {"reply": rng.choice(_TEXTS), "at": _timestamp(rng)},
                        {"reply": "  yes  "}))
    return loaded, sid, reply


def project(server, loaded, sid: str, reply) -> list:
    with mock.patch("vaf.core.thinking_mode.pop_user_reply_for_session", lambda _sid: reply):
        return server._history_projection(loaded, sid)


# The fields the projection passes on as the stored message holds them (vaf/harness/ws_protocol.py,
# PAYLOAD_SHAPE_TYPES), which the draw fills with other types on purpose: a stored message's
# `content` and `timestamp` (None) and its `tool_call_id` (an int).
_DRAWN_STORED = frozenset({("history_message", "content"), ("history_message", "timestamp"),
                           ("history_message", "toolId")})


def test_every_drawn_element_has_its_shape(server) -> None:
    """200 seeded draws: every element's keys lie within `history_message`, every image's
    within `history_image`, every file's within `history_file`, and every element carries
    `role`, `content` and `timestamp`, and every value keeps its declared value type
    (tests/_value_types.py), but for the stored values the draw makes of other types
    (`_DRAWN_STORED`). MUTATIONS: `entry["x"] = 1` in `_stored_entry` - red (the AST
    guard reports the same mutation by its line); declare `history_message.round` as `str` -
    red."""
    from vaf.harness.ws_protocol import PAYLOAD_SHAPES

    message, image, chip = (PAYLOAD_SHAPES[name] for name in
                            ("history_message", "history_image", "history_file"))
    rng = random.Random(755)
    elements = 0
    for index in range(200):
        for entry in project(server, *draw(rng)):
            elements += 1
            where = f"draw {index}: {entry}"
            assert set(entry) <= message, where
            assert {"role", "content", "timestamp"} <= set(entry), where
            assert all(set(i) <= image for i in entry.get("images", [])), where
            assert all(set(f) <= chip for f in entry.get("files", [])), where
            assert_conforms({"messages": [entry]}, "history_update", stored=_DRAWN_STORED)
    assert elements > 1000, f"the draw made only {elements} elements"
