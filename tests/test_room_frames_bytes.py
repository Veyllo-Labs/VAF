# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The bytes of the four room frames, pinned, and the shape of every drawn room.

`room_transcript` (an agent room as a member sees it, the door of an invitee, the Veyllo App
room), `room_invite_candidates`, `room_invitation` and `room_task_history` are declared in
vaf/harness/ws_protocol.py, down to every member, line, task, vote and invitation. The page keeps
what it receives and compares a room's lines with what it sent, so a key that moves inside an
object is a change on the wire even when no field changed: the expected strings below are the
bytes the producers sent before the declaration existed, key order included, and every case
must still give them. A value that changes from run to run is written as a placeholder: a time
as `<t>`, and every handle, ticket, frame id and session id as `<id1>`, `<id2>`, ... by the
order it first appears in the frame.

The agent room's view, its door and the candidates are built through the producers the server
calls; the task record and the Veyllo App room go through the real /ws handler. The Veyllo App
room's store is replaced by the sessions, queue and device state a test hands it, so its
projection (`_build` with `_line`) runs on lines of every form. The seeded draws generate rooms
and Veyllo App sessions and check every frame against the declaration (`payload_violations` in
tests/_page_frames.py); every frame pinned or drawn here is also read against its declared value
types (`assert_conforms` in tests/_value_types.py); `_line` is drawn against the expression it
replaced. The draws carry a fixed seed and a small count; `VAF_ROOM_FRAMES_FUZZ_LINES`,
`VAF_ROOM_FRAMES_FUZZ_ROOMS` and `VAF_ROOM_FRAMES_FUZZ_SESSIONS` run larger counts outside the
suite (names of this file's own: tests/test_room_residuals.py's `VAF_ROOM_FUZZ_*` count other
draws).
"""
import asyncio
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.a2a.store as store_mod
from _value_types import assert_conforms
from vaf.core.a2a.room import Room, derive_peer_id, participant_key

HOST = "scope-host"
GUEST = "scope-guest"
THIRD = "scope-third"

# The keys whose value is a time: written `<t>` unless it is empty or zero.
_TIME_KEYS = frozenset({"ts", "createdAt", "lease", "readAt", "mintedAt", "expiresAt",
                        "decidedAt", "deadline", "started", "silentFor"})
# A handle, a ticket, a frame id or a session id: a ticket, a derived peer handle, a uuid, hex
# of 12 and more.
_ID = re.compile(r"t-[0-9a-f]{24}|p-[0-9a-f]{10}(?![0-9a-z])"
                 r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                 r"|(?<![0-9a-z])[0-9a-f]{12,}(?![0-9a-z])")


def _times(value, key=None):
    if isinstance(value, dict):
        return {k: _times(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_times(v) for v in value]
    if key in _TIME_KEYS and value not in (None, "", 0, 0.0) and not isinstance(value, bool):
        return "<t>"
    return value


def normal(frame) -> str:
    """The frame as the JSON text it was sent as, times and ids replaced (module docstring).
    Every value is read against its declared value type first (tests/_value_types.py)."""
    assert_conforms(frame)
    text = json.dumps(_times(frame))
    seen: dict = {}
    return _ID.sub(lambda m: seen.setdefault(m.group(0), f"<id{len(seen) + 1}>"), text)


class _WS:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


@pytest.fixture()
def base(tmp_path, monkeypatch):
    import vaf.harness.web_server as server
    monkeypatch.setattr(store_mod, "rooms_root",
                        lambda base=None: Path(base) if base else tmp_path)
    monkeypatch.setattr(server, "_ROOM_KEYS_TYPING", {})
    monkeypatch.setattr(server.manager, "agent_instance", None, raising=False)
    return tmp_path


def _cli(scope, room_id):
    return derive_peer_id(participant_key("cli", scope), room_id)


def _busy_room(base, room_id="room-p"):
    """Two accounts and a guest agent: a say each, a vote with a cast ballot, a reported task,
    a reaction, a file line, an account and an agent invitation."""
    room = Room.create(kind="round", owner_scope=HOST, base=base, room_id=room_id,
                       topic="Probe", mission="find bytes", multi_scope=True)
    key = participant_key("cli", HOST)
    host = room.join(display="Alice", scope_id=HOST, peer_id=_cli(HOST, room_id),
                     participant_key=key)
    room.invite_account(host, GUEST, display="bob")
    guest = room.accept_invitation(GUEST, display="bob")
    codex = room.join(display="Codex", scope_id=None, peer_id="p-codex")
    first = room.say(host, "hello room")
    room.say(guest, "hello Alice")
    room.react(guest, first.id, "+1")
    room.ingest({"kind": "say", "body": {"text": "the draft",
                                         "files": [{"path": "draft.md", "size": 12}]}},
                identity=codex)
    vote = room.open_vote(host, "Ship it?", options=["yes", "no"])
    room.cast(guest, vote.id, "yes")
    task = room.ask(host, "write the notes")
    room.report(codex, "notes written", status="completed", reply_to=task.id)
    room.invite_account(host, THIRD, display="carol")
    room.mint_ticket(host, display="Gemini")
    room.store.set_cursor(guest.peer_id, room.store.highest_lamport())
    # One read receipt: `Room.activity` folds the readers through a set, so the order of
    # two receipts follows the process's string hashing, not the room.
    room.store.set_cursor(codex.peer_id, 0)
    return room, host, guest


def _transcript(room_id, scope, ack="", base=None):
    ws = _WS()
    asyncio.run(_send(ws, Room.open(room_id, base=base), scope, ack))
    return ws.sent


async def _send(ws, room, scope, ack):
    from vaf.harness.web_server import _send_room_transcript
    if ack:
        await _send_room_transcript(ws, room, scope, ack)
    else:
        await _send_room_transcript(ws, room, scope)


def render_rooms(base, monkeypatch) -> dict:
    """The agent room's cases: the member view with and without ack, the member whose agent is
    in the room with a mode and a worker, the door three ways and the stranger."""
    import vaf.harness.web_server as server
    from vaf.core.session import _room_rows

    out = {}
    room, host, guest = _busy_room(base)
    server._ROOM_KEYS_TYPING["room-p"] = {guest.peer_id: time.time()}
    out["member"] = [normal(f) for f in _transcript("room-p", HOST, base=base)]
    server._ROOM_KEYS_TYPING["room-p"] = {guest.peer_id: time.time()}
    out["member_ack"] = [normal(f) for f in _transcript(
        "room-p", HOST, ack="0f8fad5b-d9cb-469f-a165-70867728950e", base=base)]

    # The viewer's agent in the room, with a mode, running one worker.
    agent_room = Room.create(kind="round", owner_scope=HOST, base=base, room_id="room-a",
                             topic="Agents")
    room_a_host = agent_room.join(display="Alice", scope_id=HOST,
                                  peer_id=_cli(HOST, "room-a"))
    agent = agent_room.join(display="Nobel", scope_id=HOST,
                            peer_id=derive_peer_id(participant_key("agent", HOST), "room-a"))
    agent_room.set_mode(agent, "autonomous")
    agent_room.say(room_a_host, "go")

    class _Task:
        session_id = "sess-mine"
        room_id = ""
        agent_type = "coding_agent"
        status = "running"
        task_description = "build the page"
        progress_done = 1
        progress_total = 3
        created_at = "2026-03-01T10:15:00"

    class _Ipc:
        def get_active_tasks(self, _sid):
            return [_Task()]

    import vaf.core.subagent_ipc as ipc_mod
    monkeypatch.setattr(ipc_mod, "get_ipc", lambda: _Ipc())
    monkeypatch.setattr(server.session_mgr, "load", lambda sid: SimpleNamespace(
        metadata={"user_scope_id": HOST}))
    out["agent"] = [normal(f) for f in _transcript("room-a", HOST, base=base)]

    # The door: an invitee of room-d, through the transcript (with and without ack) and the
    # door's own sender.
    door_room = Room.create(kind="round", owner_scope=HOST, base=base, room_id="room-d",
                            topic="Door", mission="keep out", multi_scope=True)
    door_host = door_room.join(display="Alice", scope_id=HOST, peer_id=_cli(HOST, "room-d"),
                               participant_key=participant_key("cli", HOST))
    door_room.join(display="Codex", scope_id=None, peer_id="p-codex")
    door_room.say(door_host, "the secret plan")
    door_room.invite_account(door_host, GUEST, display="bob")
    out["door"] = [normal(f) for f in _transcript("room-d", GUEST, base=base)]
    out["door_ack"] = [normal(f) for f in _transcript(
        "room-d", GUEST, ack="1f8fad5b-d9cb-469f-a165-70867728950e", base=base)]
    row = next(r for r in _room_rows(GUEST) if r["room_id"] == "room-d")
    ws = _WS()
    asyncio.run(server._send_room_door(ws, Room.open("room-d", base=base), row))
    out["door_sender"] = [normal(f) for f in ws.sent]
    out["stranger"] = [normal(f) for f in _transcript("room-p", "scope-nobody", base=base)]
    return out


# ── through the real /ws handler ────────────────────────────────────────────

def _world(monkeypatch, tmp_path):
    from test_live_view_server import world as _w
    return _w.__wrapped__(monkeypatch, tmp_path)


def _socket_room(base, scope, room_id="room-s"):
    """A room the socket's account is a member of, with a member, an invited and an open
    account, and a task with a report."""
    room = Room.create(kind="round", owner_scope=scope, base=base, room_id=room_id,
                       topic="Socket", multi_scope=True)
    me = room.join(display="bob", scope_id=scope, peer_id=_cli(scope, room_id),
                   participant_key=participant_key("cli", scope))
    room.invite_account(me, "scope-carol", display="carol")
    room.accept_invitation("scope-carol", display="carol")
    room.invite_account(me, "scope-dave", display="dave")
    task = room.ask(me, "count the beans")
    codex = room.join(display="Codex", scope_id=None, peer_id="p-codex")
    room.report(codex, "42 beans", status="completed", reply_to=task.id)
    room.report(codex, "still counting", status="working",
                reply_to=room.ask(me, "count again").id)
    return room


def _directory(monkeypatch, scope):
    import vaf.core.tool_dispatch as dispatch
    rows = [{"username": "bob", "user_scope_id": scope, "active": True, "role": "user"},
            {"username": "Erin", "user_scope_id": "scope-erin", "active": True, "role": "user"},
            {"username": "carol", "user_scope_id": "scope-carol", "active": True,
             "role": "user"},
            {"username": "dave", "user_scope_id": "scope-dave", "active": True, "role": "user"},
            {"username": "zed", "user_scope_id": "scope-zed", "active": False, "role": "user"}]
    monkeypatch.setattr(dispatch, "resolve_account_directory", lambda: [dict(r) for r in rows])


def _directory_switch(monkeypatch, on: bool):
    import vaf.harness.web_server as server
    real = server.Config.get.__func__

    def _get(cls, key, default=None):
        if key == "a2a_room_invite_directory":
            return on
        return real(cls, key, default)
    monkeypatch.setattr(server.Config, "get", classmethod(_get))


def render_socket(monkeypatch, tmp_path) -> dict:
    """The candidates (directory on, and off for an account that is no admin) and the task
    record (a member, a non-member, a room that cannot be opened), through the handler."""
    from test_live_view_server import BOB, _connect, _send as send, _until
    server = _world(monkeypatch, tmp_path)
    rooms = tmp_path / "rooms"
    rooms.mkdir()
    monkeypatch.setattr(store_mod, "rooms_root",
                        lambda base=None: Path(base) if base else rooms)
    _socket_room(rooms, BOB)
    Room.create(kind="round", owner_scope="scope-other", base=rooms, room_id="room-x",
                topic="Not yours")
    _directory(monkeypatch, BOB)
    out = {}
    with _connect(server, BOB, "bob") as ws:
        _until(ws, "history_update")
        _directory_switch(monkeypatch, True)
        send(ws, {"type": "room_invite_candidates", "room_id": "room-s"})
        out["candidates"] = [normal(_until(ws, "room_invite_candidates")[-1])]
        _directory_switch(monkeypatch, False)
        send(ws, {"type": "room_invite_candidates", "room_id": "room-s"})
        out["candidates_off"] = [normal(_until(ws, "room_invite_candidates")[-1])]
        send(ws, {"type": "room_task_history", "room_id": "room-s"})
        out["history"] = [normal(_until(ws, "room_task_history")[-1])]
        send(ws, {"type": "room_task_history", "room_id": "room-x"})
        out["history_stranger"] = [normal(_until(ws, "error")[-1])]

        # The record cannot be read after the membership check passed (membership itself
        # opens the rooms, so a refusing `Room.open` would answer `access_denied` instead).
        def _refuse(self):
            raise OSError("the room's files cannot be read")
        monkeypatch.setattr(Room, "tasks", _refuse)
        send(ws, {"type": "room_task_history", "room_id": "room-s"})
        out["history_failed"] = [normal(_until(ws, "room_task_history")[-1])]
    return out


# ── the Veyllo App room ─────────────────────────────────────────────────────

APP_CHAT = "veyllo_app_k3y"
APP_ASK = "veyllo_app_k3y_agent"


def _message(role, content, ts, kind=None, **meta):
    from vaf.core.session import Message
    return Message(role=role, content=content, timestamp=ts, kind=kind,
                   metadata=meta or {})


def app_sessions():
    """Lines of every form `_line` takes: out with state, reason, device and resend_of, in,
    task with device, task result with code and `seconds=0`, a user message with msg, a failed
    turn, an answer, a request of the app's agent, a wake note and a resent line."""
    from vaf.core import agent_origin as origin
    from vaf.core.session import FAILED_TURN_KEY, TURN_ID_KEY
    chat = [
        _message("user", "@VAF what is up", "2026-03-01T10:00:00",
                 **{TURN_ID_KEY: "t1", "channel_message_id": "m-1"}),
        _message("assistant", "All quiet.", "2026-03-01T10:00:05", **{TURN_ID_KEY: "t1"}),
        _message("user", "to the app", "2026-03-01T10:01:00", kind=origin.APP_ROOM_OUT_KIND,
                 app_room={"id": "l-out1", "device": "Pixel 9", "device_id": "d-gone"}),
        _message("user", "to the app again", "2026-03-01T10:01:30",
                 kind=origin.APP_ROOM_OUT_KIND,
                 app_room={"id": "l-out2", "device": "Pixel 9", "resend_of": "l-out1"}),
        _message("user", "hello from the app", "2026-03-01T10:02:00",
                 kind=origin.APP_ROOM_IN_KIND, app_room={"id": "l-in"}),
        _message("assistant", "do the thing", "2026-03-01T10:03:00", kind=origin.APP_TASK_KIND,
                 app_room={"id": "l-task", "device": "Pixel 9", "turn_id": "t1"}),
        _message("assistant", "done", "2026-03-01T10:03:10", kind=origin.APP_TASK_RESULT_KIND,
                 app_room={"id": "l-res", "code": "timeout", "seconds": 0, "turn_id": "t1"}),
        _message("assistant", "Error: no answer", "2026-03-01T10:04:00",
                 **{FAILED_TURN_KEY: True}),
        _message("user", "x", "2026-03-01T10:05:00", kind="timer"),
    ]
    ask = [
        _message("user", "Welche Termine habe ich morgen?", "2026-03-01T10:06:00"),
        _message("assistant", "Zwei.", "2026-03-01T10:06:04"),
    ]
    return {APP_CHAT: SimpleNamespace(messages=chat), APP_ASK: SimpleNamespace(messages=ask)}


def app_pending():
    """A question of the person whose turn waits, and one of the app's agent."""
    from vaf.core.app_link import CHANNEL
    return [(APP_CHAT, SimpleNamespace(turn_id="t8", input_text="still there?", created_at=1.0e9,
                                       source=CHANNEL,
                                       metadata={"channel_message_id": "m-8"})),
            (APP_ASK, SimpleNamespace(turn_id="t9", input_text="and the weather?",
                                      created_at=1.0e9 + 1, source=CHANNEL,
                                      metadata={"app_agent_ask": True}))]


def patch_app_room(monkeypatch, sessions, pending, *, busy=True, devices=1, cards=None,
                   states=None):
    """The Veyllo App room's store and state as the arguments say, for every account."""
    import vaf.core.app_link as app_link
    from vaf.core.app_link import devices as devices_mod
    from vaf.core.app_link import room as app_room
    from vaf.core.task_queue import TaskQueue
    monkeypatch.setattr(app_room, "_cache", {})
    # The persona's name comes from the machine's configuration; the room shows "Mia Lisa".
    monkeypatch.setattr(app_link, "agent_name", lambda username: "Mia Lisa")
    monkeypatch.setattr(app_room, "_sessions", lambda scope: (APP_CHAT, APP_ASK))
    monkeypatch.setattr(app_room, "_load", lambda sid: sessions.get(sid))
    monkeypatch.setattr(app_room, "_pending_turns", lambda sids: list(pending))
    monkeypatch.setattr(app_room, "_waiting_cards",
                        lambda scope: list(cards if cards is not None else [("card-1", 1.0e9 + 5)]))
    monkeypatch.setattr(app_room, "_forgotten", lambda sid: {})
    states = states if states is not None else {"l-out1": ("not_delivered", "removed"),
                                                "l-out2": ("delivered", "")}
    monkeypatch.setattr(app_room, "_delivery", lambda scope, lid, acked, room, ts, now:
                        states.get(lid, ("waiting", "")))
    monkeypatch.setattr(devices_mod, "room_acked", lambda scope: {})
    monkeypatch.setattr(devices_mod, "room_seen", lambda scope: 0.0)
    monkeypatch.setattr(devices_mod, "for_scope",
                        lambda scope: [{"username": "bob"}] if devices else [])
    monkeypatch.setattr(devices_mod, "chat_session_id", lambda scope: APP_CHAT)
    monkeypatch.setattr(devices_mod, "ask_session_id", lambda scope: APP_ASK)
    monkeypatch.setattr(app_room, "state", lambda scope: {
        "devices": devices, "connected": bool(devices), "can_write": bool(devices),
        "reason": "" if devices else "no_device"})
    monkeypatch.setattr(TaskQueue, "is_busy_for_session", lambda self, sid: busy)
    monkeypatch.setattr(app_room, "mark_seen", lambda *a, **k: False)


def render_app(monkeypatch, tmp_path) -> dict:
    from test_live_view_server import BOB, _connect, _send as send, _until
    server = _world(monkeypatch, tmp_path)
    patch_app_room(monkeypatch, app_sessions(), app_pending())
    out = {}
    with _connect(server, BOB, "bob") as ws:
        _until(ws, "history_update")
        send(ws, {"type": "open_app_room"})
        out["app"] = [normal(_until(ws, "room_transcript")[-1])]
    return out


# The bytes the producers sent before the room frames were declared (module docstring).
_EXPECTED = {
    'member': [
        (
            '{"type": "room_transcript", "room": {"id": "room:room-p", "roomId": "room-p", '
            '"title": "Probe", "roomKind": "round", "role": "peer", "closed": false, "members": 3, '
            '"createdAt": "<t>", "topic": "Probe", "me": "<id1>", "agentPeer": "", "agentMode": "", '
            '"agentWorkers": [], "typing": [{"peer": "<id2>", "label": "bob", "kind": "keys"}], '
            '"readPositions": [{"peer": "<id2>", "label": "bob", "readTo": 11, "readAt": "<t>"}], '
            '"tasks": [{"id": "<id3>", "title": "write the notes", "status": "completed", '
            '"requester": "Alice", "assignee": "Codex", "reports": 1, "ts": "<t>", "quiet": false, '
            '"silentFor": "<t>", "result": "notes written", "progress": null}], '
            '"votes": [{"id": "<id4>", "question": "Ship it?", "options": ["yes", "no"], '
            '"askedBy": "Alice", "tally": {"yes": 1}, "voted": 1, "waitingFor": ["Codex"], '
            '"closed": false, "deadline": "<t>", "everyoneVoted": false, "mine": "", '
            '"ballots": [{"label": "bob", "choice": "yes"}]}], "mission": "find bytes", '
            '"canManage": true, "canInvite": true, "shared": true, "invitations": [{"id": "<id5>", '
            '"kind": "agent", "display": "Gemini", "status": "pending", "invitedBy": "Alice", '
            '"mintedAt": "<t>", "expiresAt": "<t>", "decidedAt": null, "acceptedAs": ""}, '
            '{"id": "<id6>", "kind": "account", "display": "carol", "status": "pending", '
            '"invitedBy": "Alice", "mintedAt": "<t>", "expiresAt": "<t>", "decidedAt": null, '
            '"acceptedAs": ""}, {"id": "<id7>", "kind": "account", "display": "bob", '
            '"status": "accepted", "invitedBy": "Alice", "mintedAt": "<t>", "expiresAt": "<t>", '
            '"decidedAt": "<t>", "acceptedAs": "bob"}], "members_list": [{"peer": "<id1>", '
            '"label": "Alice", "role": "peer", "card": {}, "stale": false, "lease": "<t>", '
            '"can": ["ack", "answer", "ask", "join", "leave", "reaction", "report", "say", "vote"], '
            '"protected": true, "kind": "human", "partner": "", "partnerLabel": ""}, '
            '{"peer": "p-codex", "label": "Codex", "role": "peer", "card": {}, "stale": false, '
            '"lease": "<t>", "can": ["ack", "answer", "ask", "join", "leave", "reaction", "report", '
            '"say", "vote"], "protected": false, "kind": "unknown", "partner": "", '
            '"partnerLabel": ""}, {"peer": "<id2>", "label": "bob", "role": "peer", "card": {}, '
            '"stale": false, "lease": "<t>", "can": ["ack", "answer", "ask", "join", "leave", '
            '"reaction", "report", "say", "vote"], "protected": false, "kind": "human", "partner": "", '
            '"partnerLabel": ""}]}, "messages": [{"id": "<id8>", "peer": "<id1>", "label": "Alice", '
            '"role": "peer", "kind": "join", "text": "joined", "ts": "<t>", "files": [], '
            '"verdict": "valid", "reply_to": "", "lamport": 1, "to": {"room": true}}, {"id": "<id9>", '
            '"peer": "<id2>", "label": "bob", "role": "peer", "kind": "join", "text": "joined", '
            '"ts": "<t>", "files": [], "verdict": "valid", "reply_to": "", "lamport": 2, '
            '"to": {"room": true}}, {"id": "<id10>", "peer": "p-codex", "label": "Codex", '
            '"role": "peer", "kind": "join", "text": "joined", "ts": "<t>", "files": [], '
            '"verdict": "unsigned", "reply_to": "", "lamport": 3, "to": {"room": true}}, '
            '{"id": "<id11>", "peer": "<id1>", "label": "Alice", "role": "peer", "kind": "say", '
            '"text": "hello room", "ts": "<t>", "files": [], "verdict": "valid", "reply_to": "", '
            '"lamport": 4, "to": {"room": true}}, {"id": "<id12>", "peer": "<id2>", "label": "bob", '
            '"role": "peer", "kind": "say", "text": "hello Alice", "ts": "<t>", "files": [], '
            '"verdict": "valid", "reply_to": "", "lamport": 5, "to": {"room": true}}, {"id": "<id13>", '
            '"peer": "<id2>", "label": "bob", "role": "peer", "kind": "reaction", "text": "+1", '
            '"ts": "<t>", "files": [], "verdict": "valid", "reply_to": "<id11>", "lamport": 6, '
            '"to": {"room": true}}, {"id": "<id14>", "peer": "p-codex", "label": "Codex", '
            '"role": "peer", "kind": "say", "text": "the draft [shared: draft.md]", "ts": "<t>", '
            '"files": [{"path": "draft.md", "size": 12}], "verdict": "unsigned", "reply_to": "", '
            '"lamport": 7, "to": {"room": true}}, {"id": "<id4>", "peer": "<id1>", "label": "Alice", '
            '"role": "peer", "kind": "vote", "text": "Ship it? (yes | no)", "ts": "<t>", "files": [], '
            '"verdict": "valid", "reply_to": "", "lamport": 8, "to": {"room": true}}, {"id": "<id15>", '
            '"peer": "<id2>", "label": "bob", "role": "peer", "kind": "answer", "text": "votes: yes", '
            '"ts": "<t>", "files": [], "verdict": "valid", "reply_to": "<id4>", "lamport": 9, '
            '"to": {"room": true}}, {"id": "<id3>", "peer": "<id1>", "label": "Alice", "role": "peer", '
            '"kind": "ask", "text": "write the notes", "ts": "<t>", "files": [], "verdict": "valid", '
            '"reply_to": "", "lamport": 10, "to": {"room": true}}, {"id": "<id16>", "peer": "p-codex", '
            '"label": "Codex", "role": "peer", "kind": "report", "text": "[completed] notes written", '
            '"ts": "<t>", "files": [], "verdict": "unsigned", "reply_to": "<id3>", "lamport": 11, '
            '"to": {"room": true}}]}'
        ),
    ],
    'member_ack': [
        (
            '{"type": "room_transcript", "room": {"id": "room:room-p", "roomId": "room-p", '
            '"title": "Probe", "roomKind": "round", "role": "peer", "closed": false, "members": 3, '
            '"createdAt": "<t>", "topic": "Probe", "me": "<id1>", "agentPeer": "", "agentMode": "", '
            '"agentWorkers": [], "typing": [{"peer": "<id2>", "label": "bob", "kind": "keys"}], '
            '"readPositions": [{"peer": "<id2>", "label": "bob", "readTo": 11, "readAt": "<t>"}], '
            '"tasks": [{"id": "<id3>", "title": "write the notes", "status": "completed", '
            '"requester": "Alice", "assignee": "Codex", "reports": 1, "ts": "<t>", "quiet": false, '
            '"silentFor": "<t>", "result": "notes written", "progress": null}], '
            '"votes": [{"id": "<id4>", "question": "Ship it?", "options": ["yes", "no"], '
            '"askedBy": "Alice", "tally": {"yes": 1}, "voted": 1, "waitingFor": ["Codex"], '
            '"closed": false, "deadline": "<t>", "everyoneVoted": false, "mine": "", '
            '"ballots": [{"label": "bob", "choice": "yes"}]}], "mission": "find bytes", '
            '"canManage": true, "canInvite": true, "shared": true, "invitations": [{"id": "<id5>", '
            '"kind": "agent", "display": "Gemini", "status": "pending", "invitedBy": "Alice", '
            '"mintedAt": "<t>", "expiresAt": "<t>", "decidedAt": null, "acceptedAs": ""}, '
            '{"id": "<id6>", "kind": "account", "display": "carol", "status": "pending", '
            '"invitedBy": "Alice", "mintedAt": "<t>", "expiresAt": "<t>", "decidedAt": null, '
            '"acceptedAs": ""}, {"id": "<id7>", "kind": "account", "display": "bob", '
            '"status": "accepted", "invitedBy": "Alice", "mintedAt": "<t>", "expiresAt": "<t>", '
            '"decidedAt": "<t>", "acceptedAs": "bob"}], "members_list": [{"peer": "<id1>", '
            '"label": "Alice", "role": "peer", "card": {}, "stale": false, "lease": "<t>", '
            '"can": ["ack", "answer", "ask", "join", "leave", "reaction", "report", "say", "vote"], '
            '"protected": true, "kind": "human", "partner": "", "partnerLabel": ""}, '
            '{"peer": "p-codex", "label": "Codex", "role": "peer", "card": {}, "stale": false, '
            '"lease": "<t>", "can": ["ack", "answer", "ask", "join", "leave", "reaction", "report", '
            '"say", "vote"], "protected": false, "kind": "unknown", "partner": "", '
            '"partnerLabel": ""}, {"peer": "<id2>", "label": "bob", "role": "peer", "card": {}, '
            '"stale": false, "lease": "<t>", "can": ["ack", "answer", "ask", "join", "leave", '
            '"reaction", "report", "say", "vote"], "protected": false, "kind": "human", "partner": "", '
            '"partnerLabel": ""}]}, "messages": [{"id": "<id8>", "peer": "<id1>", "label": "Alice", '
            '"role": "peer", "kind": "join", "text": "joined", "ts": "<t>", "files": [], '
            '"verdict": "valid", "reply_to": "", "lamport": 1, "to": {"room": true}}, {"id": "<id9>", '
            '"peer": "<id2>", "label": "bob", "role": "peer", "kind": "join", "text": "joined", '
            '"ts": "<t>", "files": [], "verdict": "valid", "reply_to": "", "lamport": 2, '
            '"to": {"room": true}}, {"id": "<id10>", "peer": "p-codex", "label": "Codex", '
            '"role": "peer", "kind": "join", "text": "joined", "ts": "<t>", "files": [], '
            '"verdict": "unsigned", "reply_to": "", "lamport": 3, "to": {"room": true}}, '
            '{"id": "<id11>", "peer": "<id1>", "label": "Alice", "role": "peer", "kind": "say", '
            '"text": "hello room", "ts": "<t>", "files": [], "verdict": "valid", "reply_to": "", '
            '"lamport": 4, "to": {"room": true}}, {"id": "<id12>", "peer": "<id2>", "label": "bob", '
            '"role": "peer", "kind": "say", "text": "hello Alice", "ts": "<t>", "files": [], '
            '"verdict": "valid", "reply_to": "", "lamport": 5, "to": {"room": true}}, {"id": "<id13>", '
            '"peer": "<id2>", "label": "bob", "role": "peer", "kind": "reaction", "text": "+1", '
            '"ts": "<t>", "files": [], "verdict": "valid", "reply_to": "<id11>", "lamport": 6, '
            '"to": {"room": true}}, {"id": "<id14>", "peer": "p-codex", "label": "Codex", '
            '"role": "peer", "kind": "say", "text": "the draft [shared: draft.md]", "ts": "<t>", '
            '"files": [{"path": "draft.md", "size": 12}], "verdict": "unsigned", "reply_to": "", '
            '"lamport": 7, "to": {"room": true}}, {"id": "<id4>", "peer": "<id1>", "label": "Alice", '
            '"role": "peer", "kind": "vote", "text": "Ship it? (yes | no)", "ts": "<t>", "files": [], '
            '"verdict": "valid", "reply_to": "", "lamport": 8, "to": {"room": true}}, {"id": "<id15>", '
            '"peer": "<id2>", "label": "bob", "role": "peer", "kind": "answer", "text": "votes: yes", '
            '"ts": "<t>", "files": [], "verdict": "valid", "reply_to": "<id4>", "lamport": 9, '
            '"to": {"room": true}}, {"id": "<id3>", "peer": "<id1>", "label": "Alice", "role": "peer", '
            '"kind": "ask", "text": "write the notes", "ts": "<t>", "files": [], "verdict": "valid", '
            '"reply_to": "", "lamport": 10, "to": {"room": true}}, {"id": "<id16>", "peer": "p-codex", '
            '"label": "Codex", "role": "peer", "kind": "report", "text": "[completed] notes written", '
            '"ts": "<t>", "files": [], "verdict": "unsigned", "reply_to": "<id3>", "lamport": 11, '
            '"to": {"room": true}}], "ack": "<id17>"}'
        ),
    ],
    'agent': [
        (
            '{"type": "room_transcript", "room": {"id": "room:room-a", "roomId": "room-a", '
            '"title": "Agents", "roomKind": "round", "role": "peer", "closed": false, "members": 2, '
            '"createdAt": "<t>", "topic": "Agents", "me": "<id1>", "agentPeer": "<id2>", '
            '"agentMode": "autonomous", "agentWorkers": [{"type": "coding_agent", "status": "running", '
            '"task": "build the page", "done": 1, "total": 3, "started": "<t>"}], "typing": [], '
            '"readPositions": [], "tasks": [], "votes": [], "mission": "", "canManage": true, '
            '"canInvite": true, "shared": false, "invitations": [], "members_list": [{"peer": "<id1>", '
            '"label": "Alice", "role": "peer", "card": {}, "stale": false, "lease": "<t>", '
            '"can": ["ack", "answer", "ask", "join", "leave", "reaction", "report", "say", "vote"], '
            '"protected": true, "kind": "human", "partner": "<id2>", "partnerLabel": "Nobel"}, '
            '{"peer": "<id2>", "label": "Nobel", "role": "peer", "card": {}, "stale": false, '
            '"lease": "<t>", "can": ["ack", "answer", "ask", "join", "leave", "reaction", "report", '
            '"say", "vote"], "protected": true, "kind": "agent", "partner": "<id1>", '
            '"partnerLabel": "Alice"}]}, "messages": [{"id": "<id3>", "peer": "<id1>", '
            '"label": "Alice", "role": "peer", "kind": "join", "text": "joined", "ts": "<t>", '
            '"files": [], "verdict": "unsigned", "reply_to": "", "lamport": 1, "to": {"room": true}}, '
            '{"id": "<id4>", "peer": "<id2>", "label": "Nobel", "role": "peer", "kind": "join", '
            '"text": "joined", "ts": "<t>", "files": [], "verdict": "unsigned", "reply_to": "", '
            '"lamport": 2, "to": {"room": true}}, {"id": "<id5>", "peer": "<id1>", "label": "Alice", '
            '"role": "peer", "kind": "say", "text": "go", "ts": "<t>", "files": [], '
            '"verdict": "unsigned", "reply_to": "", "lamport": 3, "to": {"room": true}}]}'
        ),
    ],
    'door': [
        (
            '{"type": "room_transcript", "room": {"id": "room:room-d", "roomId": "room-d", '
            '"title": "Door", "roomKind": "round", "role": "", "closed": false, "members": 2, '
            '"createdAt": "<t>", "topic": "Door", "mission": "keep out", "me": "", "canManage": false, '
            '"canInvite": false, "shared": true, "invited": {"by": "Alice", "expiresAt": "<t>", '
            '"invitationId": "<id1>"}, "members_list": [{"peer": "<id2>", "label": "Alice", '
            '"role": "peer"}, {"peer": "p-codex", "label": "Codex", "role": "peer"}]}, "messages": []}'
        ),
    ],
    'door_ack': [
        (
            '{"type": "room_transcript", "room": {"id": "room:room-d", "roomId": "room-d", '
            '"title": "Door", "roomKind": "round", "role": "", "closed": false, "members": 2, '
            '"createdAt": "<t>", "topic": "Door", "mission": "keep out", "me": "", "canManage": false, '
            '"canInvite": false, "shared": true, "invited": {"by": "Alice", "expiresAt": "<t>", '
            '"invitationId": "<id1>"}, "members_list": [{"peer": "<id2>", "label": "Alice", '
            '"role": "peer"}, {"peer": "p-codex", "label": "Codex", "role": "peer"}]}, "messages": [], '
            '"ack": "<id3>"}'
        ),
    ],
    'door_sender': [
        (
            '{"type": "room_transcript", "room": {"id": "room:room-d", "roomId": "room-d", '
            '"title": "Door", "roomKind": "round", "role": "", "closed": false, "members": 2, '
            '"createdAt": "<t>", "topic": "Door", "mission": "keep out", "me": "", "canManage": false, '
            '"canInvite": false, "shared": true, "invited": {"by": "Alice", "expiresAt": "<t>", '
            '"invitationId": "<id1>"}, "members_list": [{"peer": "<id2>", "label": "Alice", '
            '"role": "peer"}, {"peer": "p-codex", "label": "Codex", "role": "peer"}]}, "messages": []}'
        ),
    ],
    'stranger': [
    ],
    'candidates': [
        (
            '{"type": "room_invite_candidates", "roomId": "room-s", "accounts": [{"username": "dave", '
            '"online": false, "state": "invited", "expiresAt": "<t>"}, {"username": "Erin", '
            '"online": false, "state": "open", "expiresAt": 0.0}, {"username": "carol", '
            '"online": false, "state": "member", "expiresAt": 0.0}], "directory": true}'
        ),
    ],
    'candidates_off': [
        (
            '{"type": "room_invite_candidates", "roomId": "room-s", "accounts": [], "directory": false}'
        ),
    ],
    'history': [
        (
            '{"type": "room_task_history", "roomId": "room-s", "tasks": [{"id": "<id1>", '
            '"title": "count again", "status": "working", "assignee": "Codex", "requester": "bob", '
            '"result": "still counting", "reports": 1, "started": "<t>", "ts": "<t>"}, {"id": "<id2>", '
            '"title": "count the beans", "status": "completed", "assignee": "Codex", '
            '"requester": "bob", "result": "42 beans", "reports": 1, "started": "<t>", "ts": "<t>"}]}'
        ),
    ],
    'history_stranger': [
        (
            '{"type": "error", "code": "access_denied", "message": "Access denied", '
            '"command": "room_task_history"}'
        ),
    ],
    'history_failed': [
        (
            '{"type": "room_task_history", "roomId": "room-s", "tasks": []}'
        ),
    ],
    'app': [
        (
            '{"type": "room_transcript", "room": {"id": "app:veyllo_app", "roomId": "app:veyllo_app", '
            '"roomKind": "veyllo_app", "title": "Veyllo App", "me": "person", '
            '"agentPeer": "vaf_agent", "closed": false, "members": 3, '
            '"members_list": [{"peer": "person", "label": "You", "role": "", "kind": "human"}, '
            '{"peer": "vaf_agent", "label": "Mia Lisa", "role": "", "kind": "agent"}, '
            '{"peer": "app_agent", "label": "Veyllo App", "role": "", "kind": "agent"}], '
            '"typing": [{"peer": "vaf_agent", "label": "Mia Lisa", "kind": "turn"}], '
            '"appRoom": {"devices": 1, "connected": true, "canWrite": true, "reason": "", '
            '"agentName": "Mia Lisa", "handle": "Mia", "sessions": ["veyllo_app_k3y", '
            '"veyllo_app_k3y_agent"]}, "canManage": false, "canInvite": false}, '
            '"messages": [{"id": "turn:t8", "peer": "person", "label": "You", "role": "", '
            '"to": {"peer": "vaf_agent"}, "toLabel": "Mia Lisa", "kind": "say", '
            '"text": "still there?", "ts": "<t>", "pending": true, "msg": "m-8"}, {"id": "turn:t9", '
            '"peer": "app_agent", "label": "Veyllo App", "role": "", "to": {"peer": "vaf_agent"}, '
            '"toLabel": "Mia Lisa", "kind": "say", "text": "and the weather?", "ts": "<t>", '
            '"pending": true}, {"id": "card:card-1", "peer": "", "label": "", "role": "", '
            '"to": {"room": true}, "toLabel": "", "kind": "note", '
            '"text": "Waiting for your confirmation in the Veyllo App.", "ts": "<t>", '
            '"code": "card_waiting"}, {"id": "chat:0", "peer": "person", "label": "You", "role": "", '
            '"to": {"peer": "vaf_agent"}, "toLabel": "Mia Lisa", "kind": "say", '
            '"text": "@VAF what is up", "ts": "<t>", "msg": "m-1"}, {"id": "l-task", '
            '"peer": "vaf_agent", "label": "Mia Lisa", "role": "", "to": {"peer": "app_agent"}, '
            '"toLabel": "Veyllo App", "kind": "say", "text": "do the thing", "ts": "<t>", '
            '"device": "Pixel 9"}, {"id": "l-res", "peer": "app_agent", "label": "Veyllo App", '
            '"role": "", "to": {"peer": "vaf_agent"}, "toLabel": "Mia Lisa", "kind": "say", '
            '"text": "done", "ts": "<t>", "code": "timeout", "seconds": 0}, {"id": "chat:1", '
            '"peer": "vaf_agent", "label": "Mia Lisa", "role": "", "to": {"peer": "person"}, '
            '"toLabel": "You", "kind": "say", "text": "All quiet.", "ts": "<t>"}, {"id": "l-out1", '
            '"peer": "person", "label": "You", "role": "", "to": {"peer": "app_agent"}, '
            '"toLabel": "Veyllo App", "kind": "say", "text": "to the app", "ts": "<t>", '
            '"state": "not_delivered", "reason": "removed", "device": "Pixel 9", "resent": true}, '
            '{"id": "l-out2", "peer": "person", "label": "You", "role": "", '
            '"to": {"peer": "app_agent"}, "toLabel": "Veyllo App", "kind": "say", '
            '"text": "to the app again", "ts": "<t>", "state": "delivered", "device": "Pixel 9", '
            '"resend_of": "l-out1"}, {"id": "l-in", "peer": "app_agent", "label": "Veyllo App", '
            '"role": "", "to": {"peer": "person"}, "toLabel": "You", "kind": "say", '
            '"text": "hello from the app", "ts": "<t>"}, {"id": "chat:7", "peer": "vaf_agent", '
            '"label": "Mia Lisa", "role": "", "to": {"peer": "person"}, "toLabel": "You", '
            '"kind": "say", "text": "", "ts": "<t>", "code": "turn_failed"}, {"id": "chat:8", '
            '"peer": "", "label": "", "role": "", "to": {"room": true}, "toLabel": "", "kind": "note", '
            '"text": "A timer fired.", "ts": "<t>", "code": "timer"}, {"id": "ask:0", '
            '"peer": "app_agent", "label": "Veyllo App", "role": "", "to": {"peer": "vaf_agent"}, '
            '"toLabel": "Mia Lisa", "kind": "say", "text": "Welche Termine habe ich morgen?", '
            '"ts": "<t>"}, {"id": "ask:1", "peer": "vaf_agent", "label": "Mia Lisa", "role": "", '
            '"to": {"peer": "app_agent"}, "toLabel": "Veyllo App", "kind": "say", "text": "Zwei.", '
            '"ts": "<t>"}]}'
        ),
    ],
}


def _same(out: dict) -> None:
    for name, frames in out.items():
        assert frames == _EXPECTED[name], (
            f"{name}: the frame's bytes changed:\n{json.dumps(frames, indent=1)}")


def test_a_closed_room_whose_handle_cannot_be_derived_names_no_viewer(base, monkeypatch) -> None:
    """The view that answers the closing of a room: the room has left the viewer's rows, so
    `role` is null, and when the viewer's handle cannot be derived either, `me` is null too. Both
    are declared `str|null` (vaf/harness/ws_protocol.py). MUTATIONS: declare `room_view.me` as
    `str` - red; `room_view.role` as `str` - red."""
    import vaf

    room = Room.create(kind="round", owner_scope=HOST, base=base, room_id="room-c", topic="Shut")
    host = room.join(display="Alice", scope_id=HOST, peer_id=_cli(HOST, "room-c"),
                     participant_key=participant_key("cli", HOST))
    room.say(host, "bye")
    room.close(host)

    def _underivable(key, room_id):
        raise ValueError("no handle")

    monkeypatch.setitem(vars(vaf), "derive_peer_id", _underivable)
    frames = _transcript("room-c", HOST, base=base)
    assert len(frames) == 1 and frames[0]["room"]["closed"] is True
    assert frames[0]["room"]["role"] is None and frames[0]["room"]["me"] is None
    assert_conforms(frames[0])


def test_the_agent_room_frames_keep_their_bytes(base, monkeypatch) -> None:
    """The member view with and without ack (`ack` last), a member whose agent is in the room
    with a mode and a worker, the door through the transcript with and without ack and through
    its own sender, and a stranger, who gets nothing. MUTATIONS: build the door's `ack` into
    its literal before `messages` - red; drop `if ack` and always send `ack` - red."""
    out = render_rooms(base, monkeypatch)
    assert set(out) == {"member", "member_ack", "agent", "door", "door_ack", "door_sender",
                        "stranger"}
    _same(out)


def test_the_socket_room_frames_keep_their_bytes(monkeypatch, tmp_path) -> None:
    """Through the /ws handler: the candidates with the directory on (the asking account left
    out, an inactive account left out, invited, open and member in that order) and off for an
    account that is no admin, and the task record of a member, of a stranger
    (`access_denied`) and of a room whose record cannot be read (no tasks). MUTATIONS: sort
    the candidates with `reverse=True` - red; build the failed record's literal with `tasks`
    before `roomId` - red."""
    out = render_socket(monkeypatch, tmp_path)
    assert set(out) == {"candidates", "candidates_off", "history", "history_stranger",
                        "history_failed"}
    _same(out)


def test_the_app_room_frame_keeps_its_bytes(monkeypatch, tmp_path) -> None:
    """The Veyllo App room through the /ws handler, with a line of every form `_line` takes,
    each optional key in the order its call names it. MUTATIONS: store `msg` before `pending`
    in `_line` - red; `if seconds:` instead of `not in (None, "")` - red (the task result's
    `seconds: 0` is gone)."""
    out = render_app(monkeypatch, tmp_path)
    assert set(out) == {"app"}
    _same(out)


# ── the draws ───────────────────────────────────────────────────────────────

def _old_line(labels, lid, peer, to, text, ts, kind="say", **extra):
    """The line as `_build` made it before `_line` stored each optional key on its own: the
    reference the draw compares with, kept here as it was."""
    out = {"id": lid, "peer": peer, "label": labels.get(peer, ""), "role": "",
           "to": {"peer": to} if to else {"room": True},
           "toLabel": labels.get(to, "") if to else "", "kind": kind,
           "text": text, "ts": ts}
    out.update({k: v for k, v in extra.items() if v not in (None, "")})
    return out


# The optional keys in the order `_line` stores them; every call of `_build` names a subset
# in this order.
_OPTIONAL = ("state", "reason", "device", "resend_of", "code", "seconds", "pending", "msg")
_VALUES = (None, "", 0, 0.0, False, "x", 1.5, [], {})


def test_the_line_builder_equals_the_old_expression() -> None:
    """2000 seeded draws (seed 756; `VAF_ROOM_FRAMES_FUZZ_LINES` runs more): `_line` gives the
    JSON of the expression it replaced, key order included, for every party, kind and text and
    each optional key absent or drawn from None, "", 0, 0.0, False, a text, a number, [] and {}.
    MUTATIONS: `if seconds:` in `_line` - red; store `msg` before `pending` - red."""
    import os
    import random

    from vaf.core.app_link.room import APP_AGENT, PERSON, VAF_AGENT, _line
    labels = {PERSON: "You", VAF_AGENT: "Mia Lisa", APP_AGENT: "Veyllo App"}
    parties = (PERSON, VAF_AGENT, APP_AGENT, "")
    rng = random.Random(756)
    for index in range(int(os.environ.get("VAF_ROOM_FRAMES_FUZZ_LINES", "2000"))):
        args = (rng.choice(("chat:1", "l-x", "")), rng.choice(parties), rng.choice(parties),
                rng.choice(("", "hello", "Grüße")), rng.choice((0.0, 1.0e9, 1.5)))
        kind = rng.choice((None, "say", "note"))
        extra = {key: rng.choice(_VALUES) for key in _OPTIONAL if rng.random() < 0.5}
        kw = {} if kind is None else {"kind": kind}
        new = _line(labels, *args, **kw, **extra)
        old = _old_line(labels, *args, **kw, **extra)
        assert json.dumps(new) == json.dumps(old), f"draw {index}: {args} {kw} {extra}"


def _draw_room(rng, base, index):
    """One generated room: a round or a chain, 1 to 5 members, 0 to 10 lines of say, report,
    reaction, vote, ballot, ping and file, votes open and concluded, invitations of both kinds,
    a typing key, read receipts, and sometimes closed."""
    import vaf.harness.web_server as server
    room_id = f"room-f{index}"
    kind = rng.choice(("round", "chain"))
    room = Room.create(kind=kind, owner_scope=HOST, base=base, room_id=room_id,
                       topic=rng.choice(("", "Fuzz")), multi_scope=True)
    host = room.join(display="Alice", scope_id=HOST, peer_id=_cli(HOST, room_id),
                     participant_key=participant_key("cli", HOST))
    members = [host]
    for n in range(rng.randint(0, 4)):
        members.append(room.join(display=rng.choice(("Codex", "Bob", "Gem")),
                                 scope_id=None, peer_id=f"p-fz{n}"))
    frames, votes = [], []
    for _ in range(rng.randint(0, 10)):
        who = rng.choice(members)
        action = rng.choice(("say", "report", "react", "vote", "ballot", "ping", "files"))
        try:
            if action == "say" or not frames:
                frames.append(room.say(who, rng.choice(("hi", "a b", "@Alice look"))))
            elif action == "report":
                room.report(who, "done", status=rng.choice(("working", "completed", "failed")),
                            reply_to=rng.choice(frames).id)
            elif action == "react":
                room.react(who, rng.choice(frames).id, "+1")
            elif action == "vote":
                votes.append(room.open_vote(who, "ok?", options=["yes", "no"]))
                if len(members) > 1:
                    room.cast(rng.choice(members), votes[-1].id, rng.choice(("yes", "no")))
            elif action == "ballot" and votes:
                room.cast(who, rng.choice(votes).id, rng.choice(("yes", "no")))
            elif action == "ping" and len(members) > 1:
                room.ping(host, members[-1].peer_id)
            else:
                room.ingest({"kind": "say", "body": {"text": "file",
                                                     "files": [{"path": "f.txt", "size": 3}]}},
                            identity=who)
        except Exception:
            continue
    if votes and rng.random() < 0.5:
        try:
            room.conclude_votes(host, now=time.time() + 10 ** 6)
        except Exception:
            pass
    if rng.random() < 0.5:
        room.invite_account(host, GUEST, display="bob")
    if rng.random() < 0.5:
        room.mint_ticket(host, display="Gemini")
    if len(members) > 1:
        room.store.set_cursor(members[1].peer_id, max(1, room.store.highest_lamport()))
        server._ROOM_KEYS_TYPING[room_id] = {members[1].peer_id: time.time()}
    if rng.random() < 0.2:
        room.close(host)
    return room_id


# The value a Veyllo App line passes on as its session stores it (vaf/harness/ws_protocol.py,
# PAYLOAD_SHAPE_TYPES), which the app room's draw fills with a float on purpose: the task
# result's `seconds`, an int wherever VAF writes it.
_DRAWN_STORED = frozenset({("room_line", "seconds")})


def _check(kind, frame, seen, where, stored=frozenset()):
    import _page_frames as pf
    from vaf.harness.ws_protocol import PAYLOAD_NESTED, SHAPE_NESTED
    from test_frame_payload_fields import _ALWAYS

    violations = pf.payload_violations(kind, frame, seen)
    assert not violations, f"{where}: {violations}"
    assert_conforms(frame, kind, stored)

    def _always(obj, nested):
        for field, ref in (nested or {}).items():
            shape = ref.removesuffix("[]")
            value = obj.get(field)
            items = value if isinstance(value, list) else [value] if value else []
            for item in items:
                assert _ALWAYS[shape] <= set(item), f"{where}: {shape} {item}"
                _always(item, SHAPE_NESTED.get(shape))
    _always(frame, PAYLOAD_NESTED.get(kind))


def test_every_drawn_room_frame_has_its_shape(base, monkeypatch) -> None:
    """12 seeded rooms (seed 756; `VAF_ROOM_FRAMES_FUZZ_ROOMS` runs more), seen by their host
    (the transcript) and by an invitee (the door): every frame lies within the declaration
    (`payload_violations`) and every object carries the keys its shape always has. MUTATION:
    `"x": 1` in the member view's task literal - red (the AST guard names the same line)."""
    import os
    import random

    from vaf.core.session import _room_rows
    rng = random.Random(756)
    seen: dict = {}
    count = int(os.environ.get("VAF_ROOM_FRAMES_FUZZ_ROOMS", "12"))
    for index in range(count):
        room_id = _draw_room(rng, base, index)
        for scope in (HOST, GUEST):
            for frame in _transcript(room_id, scope, ack=rng.choice(("", "a-1")), base=base):
                _check("room_transcript", frame, seen, f"room {index} as {scope}")
        row = next((r for r in _room_rows(GUEST) if r["room_id"] == room_id), None)
        if row is not None:
            import vaf.harness.web_server as server
            ws = _WS()
            asyncio.run(server._send_room_door(ws, Room.open(room_id, base=base), row))
            for frame in ws.sent:
                _check("room_transcript", frame, seen, f"door {index}")
    assert {"room_view", "room_line", "room_member", "room_invited", "room_typing",
            "room_read_position", "room_task", "room_vote", "room_ballot",
            "room_invitation_entry"} <= set(seen), sorted(seen)


def _draw_app(rng):
    """One generated pair of Veyllo App room sessions, every line kind, and waiting turns."""
    from vaf.core import agent_origin as origin
    from vaf.core.app_link import CHANNEL
    from vaf.core.session import FAILED_TURN_KEY, TURN_ID_KEY
    chat, ask = [], []
    for n in range(rng.randint(0, 14)):
        ts = f"2026-03-01T10:{n:02d}:00"
        form = rng.choice(("question", "answer", "out", "in", "task", "result", "failed",
                           "wake", "empty"))
        turn = rng.choice(("t1", "t2", ""))
        if form == "question":
            chat.append(_message("user", "@VAF hm", ts, **{TURN_ID_KEY: turn,
                                                           "channel_message_id": f"m-{n}"}))
        elif form == "answer":
            chat.append(_message("assistant", rng.choice(("yes", "")), ts, **{TURN_ID_KEY: turn}))
        elif form == "out":
            chat.append(_message("user", "to app", ts, kind=origin.APP_ROOM_OUT_KIND, app_room={
                "id": f"l-{n}", "device": rng.choice(("", "Pixel 9")),
                "resend_of": rng.choice(("", "l-0", "l-1"))}))
        elif form == "in":
            chat.append(_message("user", "from app", ts, kind=origin.APP_ROOM_IN_KIND,
                                 app_room={"id": f"l-{n}"}))
        elif form == "task":
            chat.append(_message("assistant", "do", ts, kind=origin.APP_TASK_KIND,
                                 app_room={"id": f"l-{n}", "device": "Pixel 9", "turn_id": turn}))
        elif form == "result":
            chat.append(_message("assistant", "did", ts, kind=origin.APP_TASK_RESULT_KIND,
                                 app_room={"id": f"l-{n}", "turn_id": turn,
                                           "code": rng.choice(("", "timeout", "failed")),
                                           "seconds": rng.choice((None, 0, 12.5))}))
        elif form == "failed":
            chat.append(_message("assistant", "Error", ts, **{FAILED_TURN_KEY: True}))
        elif form == "wake":
            chat.append(_message("user", "x", ts, kind=rng.choice(("timer", "process", "draft"))))
        else:
            ask.append(_message(rng.choice(("user", "assistant")), "ask", ts))
    pending = [(rng.choice((APP_CHAT, APP_ASK)),
                SimpleNamespace(turn_id=f"t{9 + n}", input_text="waits", created_at=1.0e9 + n,
                                source=rng.choice((CHANNEL, "web")),
                                metadata=rng.choice(({"channel_message_id": "m"},
                                                     {"app_agent_ask": True}, {}))))
               for n in range(rng.randint(0, 3))]
    sessions = {APP_CHAT: SimpleNamespace(messages=chat), APP_ASK: SimpleNamespace(messages=ask)}
    cards = [("card-1", 1.0e9)] if rng.random() < 0.3 else []
    return sessions, pending, cards


def test_every_drawn_app_room_frame_has_its_shape(monkeypatch) -> None:
    """30 seeded pairs of Veyllo App room sessions (seed 756; `VAF_ROOM_FRAMES_FUZZ_SESSIONS`
    runs more), busy or not, with or without a device: the frame `open_app_room` sends lies within
    the declaration and every object carries the keys its shape always has."""
    import os
    import random

    from vaf.core.app_link import room as app_room
    rng = random.Random(756)
    seen: dict = {}
    for index in range(int(os.environ.get("VAF_ROOM_FRAMES_FUZZ_SESSIONS", "30"))):
        sessions, pending, cards = _draw_app(rng)
        states = {f"l-{n}": rng.choice((("delivered", ""), ("waiting", ""),
                                        ("not_delivered", "removed"),
                                        ("not_delivered", "expired")))
                  for n in range(15)}
        with monkeypatch.context() as patch:
            patch_app_room(patch, sessions, pending, busy=rng.random() < 0.5,
                           devices=rng.choice((0, 1, 2)), cards=cards, states=states)
            frame = {"type": "room_transcript", **app_room.view("scope-app")}
        _check("room_transcript", frame, seen, f"app session {index}", _DRAWN_STORED)
    assert {"room_view", "room_line", "room_member", "room_typing",
            "app_room_state"} <= set(seen), sorted(seen)
    # Every optional key of a line is reached.
    assert set(_OPTIONAL) | {"resent"} <= seen["room_line"], sorted(seen["room_line"])
