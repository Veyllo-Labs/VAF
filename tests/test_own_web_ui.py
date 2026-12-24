# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A web interface of one's own against a whole VAF (tests/_own_ui_world.py: the real server,
the real runner, a scripted model).

This is a chat page's connection without a page: it sends what a page sends and reads
every frame that comes back against the tables docs/BUILD_YOUR_OWN_UI.md is written from
(`CHAT_FRAME_FIELD_TYPES` and `PAYLOAD_FIELD_TYPES` in vaf/harness/ws_protocol.py). That run is
what ties the tables to the code: no field undeclared, no value of another type, no declared
field that nothing sends.
"""
import time

import pytest

from _own_ui_world import World
from _value_types import conformance_problems, frame_types, undeclared_keys
from test_ws_protocol import CHAT_PAGE_FRAMES

from vaf.harness.ws_client import ServiceSocket

CLIENT_ID = "11111111-1111-4111-8111-111111111111"
WAIT_S = 60.0


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    with World(tmp_path_factory.mktemp("own-ui-world")) as running:
        yield running


class Client:
    """A chat page's connection: what it receives is kept in `frames`, a replay's events too."""

    def __init__(self, world, username="alice"):
        self.world = world
        self.socket = ServiceSocket.connect(world.sign_in(username), base=world.base)
        self.frames = [self.socket.greeting]
        opened = self.until("live_replay")
        self.chat = next(f for f in opened if f["type"] == "history_update")["sessionId"]

    def until(self, kind, **fields):
        """The frames up to the first one of `kind` that holds `fields`, waited for."""
        seen, deadline = [], time.monotonic() + WAIT_S
        while time.monotonic() < deadline:
            try:
                frame = self.socket.recv(timeout=max(0.1, deadline - time.monotonic()))
            except TimeoutError:
                break
            assert frame is not None, "the connection ended:\n" + self.world.tail()
            self.frames.append(frame)
            seen.append(frame)
            if frame["type"] == "live_replay":
                self.frames += frame["events"]
            if frame["type"] == kind and all(frame.get(k) == v for k, v in fields.items()):
                return seen
        raise AssertionError(f"no {kind} {fields}: {[f['type'] for f in seen]}\n"
                             + self.world.tail())

    def say(self, text):
        self.socket.send("chat", content=text, sessionId=self.chat, client_id=CLIENT_ID)
        queued = self.until("chat_queued")[-1]
        assert queued["client_id"] == CLIENT_ID and queued["sessionId"] == self.chat
        return queued["turnId"]

    def turn(self, text):
        """A whole turn: every frame up to its end."""
        turn = self.say(text)
        return self.until("turn_left_queue", turnId=turn)

    def close(self):
        self.socket.close()


@pytest.fixture
def client(world):
    opened = Client(world)
    yield opened
    opened.close()


def _of(frames, kind):
    return [f for f in frames if f["type"] == kind]


def test_a_chat_pages_whole_life_holds_declared_frames_only(world, client):
    """Connect, a message, a tool, a file, a question answered and answered again, a second
    tab while the question is open, a message that waits in line, Stop, a new chat, a reload
    and a refused load, as a page does it. Every frame keeps the tables, and every field they
    declare was met, but the ones named with their reason, whose builders the next test calls.
    MUTATIONS: take `turnId` out of a table; add a key in `emit_tool_update`; send
    `subagentsKept` as text - red."""
    first = client.turn("read it")
    texts = [f for f in _of(first, "agent_message_update") if f["round"] == 2]
    assert texts[-1]["content"].strip() == "Answer to: read it" and texts[-1]["answer"] is True
    assert [f["subType"] for f in _of(first, "tool_update")] == ["start", "end"]
    assert len(_of(first, "message_complete")) == 1
    twice = _of(client.turn("twice"), "tool_update")
    assert [f["subType"] for f in twice] == ["start", "end", "start", "end"]
    assert len({f["toolId"] for f in twice}) == 1, "the anchor of two calls under one id is gone"
    made = _of(client.turn("file"), "file_created")[0]
    assert made["title"] == "tea list.txt"

    asked = client.say("ask me")
    question = client.until("gate_required")[-1]
    second = Client(world)                      # a second tab, a reload: the question comes along
    assert second.until("gate_required")[-1] == question
    answer = {"gate_id": question["gate_id"], "sessionId": client.chat}
    client.socket.send("gate_response", decision="allow_once", **answer)
    assert client.until("gate_decision")[-1]["decision"] == "allow_once"
    assert second.until("gate_decision")[-1]["gate_id"] == question["gate_id"]
    client.until("turn_left_queue", turnId=asked)
    client.socket.send("gate_response", decision="allow_always", **answer)
    assert client.until("gate_expired")[-1]["gate_id"] == question["gate_id"]

    held, waiting = client.say("hold on"), client.say("and then this")
    client.until("tool_update", subType="start")
    client.until("chat_wait")
    client.socket.send("load_session", id=client.chat)
    loaded = client.until("live_replay")
    assert _of(loaded, "history_update")[0]["chatWait"]["position"] >= 1
    assert {"tool_update"} <= {e["type"] for e in loaded[-1]["events"]}
    client.socket.send("stop_generation", sessionId=client.chat)
    client.until("generation_stopped")
    ended = client.until("message_complete", turnId=held)
    left = _of(client.frames, "turn_left_queue")
    if not [f for f in left if f["turnId"] == waiting]:
        ended += client.until("turn_left_queue", turnId=waiting)
    dropped = [f for f in _of(client.frames, "turn_left_queue") if f["turnId"] == waiting]
    assert [f["dropped"] for f in dropped] == [True]
    assert "stopped" in [f.get("aborted") for f in _of(client.frames, "tool_update")]

    before = client.chat
    client.socket.send("new_session")
    fresh = client.until("history_update")
    assert fresh[-1]["messages"] == [] and fresh[-1]["sessionId"] != before
    assert "live" not in fresh[-1] and _of(fresh, "session_list")
    client.socket.send("load_session", id=before)
    history = client.until("history_update", sessionId=before)[-1]
    assert {m["toolStatus"] for m in history["messages"] if m["role"] == "tool"} >= {
        "completed", "unknown"}

    bob = Client(world, "bob")
    client.socket.send("load_session", id=bob.chat)
    refused = client.until("error")[-1]
    assert (refused["code"], refused["command"]) == ("access_denied", "load_session")

    frames = client.frames + second.frames + bob.frames
    bob.close(), second.close()
    declared = frame_types()
    known = [f for f in frames if f["type"] in declared]
    assert sorted({p for f in known for p in undeclared_keys(f)}) == []
    assert sorted({p for f in known for p in conformance_problems(f)}) == []
    met = {(f["type"], key) for f in known for key in f}
    never = {(kind, field) for kind in CHAT_PAGE_FRAMES for field in declared[kind]} - met
    assert never == set(NOT_IN_A_PLAIN_CHAT), sorted(never ^ set(NOT_IN_A_PLAIN_CHAT))


# Declared fields the run above does not meet, with the reason.
NOT_IN_A_PLAIN_CHAT = {
    ("agent_message_append", "content"): "a message of its own: a reminder, an automation",
    ("agent_message_append", "kind"): "the same",
    ("agent_message_append", "role"): "the same",
    ("agent_message_append", "turnId"): "the same",
    ("clear_last_assistant", "round"): "an empty reply the agent takes back before it retries",
    ("file_created", "purpose"): "a screenshot the agent took to check its own work",
    ("gate_required", "command_categories"): "a shell command only",
    ("error", "client_id"): "a room write that was refused",
}


def test_the_builders_of_the_other_fields_keep_the_tables(monkeypatch, tmp_path):
    """The frames a plain chat does not bring, from the code that builds them. MUTATION: rename
    `kind` in `emit_agent_message_append` - red."""
    import vaf
    from vaf.core import agent_events
    from vaf.harness.web_interface import WebInterfaceManager
    from vaf.harness.ws_protocol import error_frame
    manager = object.__new__(WebInterfaceManager)
    sent = [error_frame("room_rate", "Too many.", client_id=CLIENT_ID, command="room_say")]
    manager._push_session_update = lambda _sid, frame: sent.append(frame)
    manager.emit_agent_message_append("Time for tea.", session_id="web-1", kind="timer")
    manager.emit_clear_last_assistant("web-1", round=1)
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"x")

    def _hear(event):
        if event.type == "file_created":
            sent.append({"type": event.type, **event.data})

    monkeypatch.setattr(agent_events, "_keep_record", lambda *_a, **_k: None)
    vaf.add_event_listener(_hear)
    try:
        vaf.announce_file("web-1", str(shot), purpose="check")
    finally:
        vaf.remove_event_listener(_hear)
    for frame in sent:
        assert undeclared_keys(frame) == [] and conformance_problems(frame) == [], frame
    met = {(frame["type"], key) for frame in sent for key in frame}
    assert set(NOT_IN_A_PLAIN_CHAT) - met == {("gate_required", "command_categories")}
