# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Fuzz: the routing of VAF's web listener, a classifier of (type, chat, account), as the
account and chat signals reach it through the port.

Each draw picks a type (the seventeen port types, unknown strings and near misses such as
``"Inbox_changed"``), a chat from {None, "", A, B}, an account from {None, "", "  ", "A",
" A ", "B", a ``uuid.UUID``}, data (empty, the type's real fields, or its defining field
missing), a producer (none, an agent serving account A, one serving B), and the way it is
published: ``announce_change``, ``announce_to_account`` or ``publish``, as the type's
producers do (and, for a type that is no signal, the wrong announcer too).

The oracle is a reference model written from the deleted web functions and the listener's
branches. It gives the exact manager call expected per draw, and whether the producing
agent's own listeners hear the event. On every draw it also checks:

* an account type never reaches ``push_update``, ``broadcast`` or ``_push_session_update``;
* a ``push_update_to_user`` target is the account the publisher named (stripped by the
  announcers), never the producer's when they differ; for ``session_unread`` it is the stored
  chat's owner instead, whatever the publisher named;
* nothing escapes the announcers or the listener.

``test_an_addressed_type_never_leaves_its_audience`` fuzzes where a frame arrives: the real
manager with sockets of two accounts, every port type and unknown strings, a chat, a room (proven
or not), an account and data, over the port, a direct ``_push_session_update`` and a post to the
two internal endpoints. Its oracle is an invariant: a type outside `_EVERY_CONNECTION` that
names neither chat, room nor account reaches nobody, and for the types of a chat, a room or an
account the accounts reached are at most the chat's viewers, the room's proven account and, for
``outbound_held`` on the port, the account the event names.

``VAF_FUZZ_DRAWS`` (default 400) and ``VAF_FUZZ_SEED`` (default 594) size a larger run
outside the suite. A failing draw is reported with its seed and draw number and becomes a
row of ``_REGRESSIONS``.
"""
import asyncio
import os
import random
import uuid
from types import SimpleNamespace

import pytest

import vaf.harness.web_interface as web_interface
import vaf.harness.web_server as web_server
from test_agent_events_web_sink import (  # noqa: F401 - web is a fixture
    _ADDRESSED, ALICE, BOB, CHAT_A, CHAT_B, ROOM_PROVEN, _add_bob_elsewhere, web)
from vaf.core import agent_events

_DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "400"))
_SEED = int(os.environ.get("VAF_FUZZ_SEED", "594"))

# (seed, draw) pairs that once failed; replayed first on every run.
_REGRESSIONS: list = []

_UUID = uuid.UUID("ab12cd34-0000-4000-8000-00000000000c")
_SESSIONS = (None, "", "chat-a", "chat-b")
_SCOPES = (None, "", "  ", "A", " A ", "B", _UUID)
_PORT_TYPES = ("tool_update", "context_status", "context_checkpoint", "real_context_payload",
               "cross_chat_hints", "file_created", "document_ready", "inbox_changed",
               "rooms_changed", "calendar_changed", "app_room_changed", "notification",
               "speaker_confirm_pending", "rag_results", "memory_learning", "session_unread",
               "outbound_held")
_OTHER_TYPES = ("Inbox_changed", "notification ", "rooms_changed\n", "tool_start", "gate_required",
                "session_list", "", "llm_end")
_REAL = {
    "tool_update": {"subType": "start", "toolId": "c1", "name": "read_file", "data": "{}"},
    "context_status": {"stats": {"tokens": 1}},
    "context_checkpoint": {"old_count": 9, "new_count": 3},
    "real_context_payload": {"system": "s", "rag_preview": "", "history": []},
    "cross_chat_hints": {"hints": []},
    "file_created": {"filePath": "/home/user/a.png", "title": "a.png", "turnId": None,
                     "toolId": None},
    "document_ready": {"filePath": "/home/user/a.md", "title": "a.md", "openMode": "editor"},
    "notification": {"notification": {"id": "n1", "title": "t"}},
    "speaker_confirm_pending": {"confirmId": "c1", "question": "q", "audioPath": "/a.wav",
                                "score": 0.5},
    "rag_results": {"sources": [{"text": "t"}]},
    "memory_learning": {"status": "started", "session_id": "chat-a", "message": "m"},
}
_DEFINING = {"tool_update": "subType", "file_created": "filePath", "document_ready": "filePath",
             "notification": "notification", "speaker_confirm_pending": "confirmId",
             "rag_results": "sources", "memory_learning": "status"}
_ACCOUNT = ("real_context_payload", "cross_chat_hints", "inbox_changed", "rooms_changed",
            "calendar_changed", "app_room_changed", "notification", "speaker_confirm_pending",
            "rag_results")
_PAYLOAD = ("notification", "speaker_confirm_pending", "rag_results")


def _owner_of(chat):
    """The stored chat's account, which is not always the event's: `chat-b`'s file is broken."""
    return "A" if chat == "chat-a" else None


@pytest.fixture
def manager(monkeypatch):
    calls = []
    fake = SimpleNamespace(
        emit_tool_update=lambda *a, **k: calls.append(("emit_tool_update", a, k)),
        _push_session_update=lambda sid, data: calls.append(("_push_session_update", sid, data)),
        push_update_to_user=lambda uid, data: calls.append(("push_update_to_user", uid, data)),
        push_update=lambda data: calls.append(("push_update", data)),
        broadcast=lambda data: calls.append(("broadcast", data)),
        _session_owner_scope=_owner_of,
        _server_loop=object(),
    )
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: fake)
    monkeypatch.setattr("vaf.core.session.record_created_file",
                        lambda sid, path, entry=None: calls.append(("record", sid, path)))
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    monkeypatch.setattr(web_interface, "append_domain_log", lambda *a, **k: None)
    return calls


def _draw(rng):
    event_type = rng.choice(_PORT_TYPES + _OTHER_TYPES)
    shape = rng.choice(("empty", "real", "missing"))
    data = dict(_REAL.get(event_type, {})) if shape != "empty" else {}
    if shape == "missing" and event_type in _DEFINING:
        data.pop(_DEFINING[event_type], None)
    if event_type in agent_events.CHANGE_SIGNALS:
        route = rng.choice(("announce_change", "announce_change", "announce_to_account",
                            "publish"))
    elif event_type in _PAYLOAD:
        route = rng.choice(("announce_to_account", "announce_to_account", "announce_change",
                            "publish"))
    else:
        route = rng.choice(("publish", "publish", "announce_change", "announce_to_account"))
    return (event_type, rng.choice(_SESSIONS), rng.choice(_SCOPES), data,
            rng.choice((None, "A", "B")), route)


def _stamp(event_type, session, scope, data, producer, route):
    """The (type, data, chat, account) the listener is handed, or None when nothing is
    published at all."""
    if route == "announce_change":
        if event_type not in agent_events.CHANGE_SIGNALS:
            return None
        data = {}
    if route in ("announce_change", "announce_to_account"):
        account = str(scope or "").strip()
        if not account:
            return None
        return event_type, dict(data), None, account
    return event_type, dict(data), session or None, scope or None


def _expected(stamp):
    """The reference model of the listener: the manager calls one event makes."""
    if stamp is None:
        return []
    event_type, data, sid, uid = stamp
    if event_type not in _PORT_TYPES:
        return []
    if event_type == "tool_update":
        if not all(k in data for k in ("subType", "name", "toolId")):
            return []
        return [("emit_tool_update", (data["subType"], data["name"], data["toolId"]),
                 {"data": data.get("data"), "session_id": sid, "aborted": data.get("aborted")})]
    if event_type == "context_status":
        return [("_push_session_update", sid, {"type": event_type, **data})] if sid else []
    if event_type == "context_checkpoint":
        return [("_push_session_update", sid, {"type": event_type, **data})]
    if event_type in ("file_created", "document_ready"):
        if not (sid and data.get("filePath")):
            return []
        # The listener shows the frame; the record is the announcer's (announce_file).
        return [("_push_session_update", sid, {"type": event_type, "sessionId": sid, **data})]
    if event_type in _DEFINING and _DEFINING[event_type] not in data:
        return []
    if event_type in _ACCOUNT:
        return [("push_update_to_user", uid, {"type": event_type, **data})] if uid else []
    if event_type == "session_unread":
        return [("push_update_to_user", _owner_of(sid),
                 {"type": "session_unread", "sessionId": sid})] if sid else []
    if event_type == "memory_learning":
        return [("_push_session_update", sid, {"type": event_type, **data})] if sid else []
    if sid:                                                                # outbound_held
        return [("_push_session_update", sid, {"type": event_type, **data})]
    return [("push_update_to_user", uid, {"type": event_type, **data})] if uid else []


def _agent_hears(stamp, producer, route):
    """Whether the producing agent's own listeners hear the event."""
    if stamp is None or producer is None:
        return False
    if route == "publish":
        return True
    return producer == stamp[3]


def _run_draw(rng, calls, label):
    event_type, session, scope, data, producer, route = _draw(rng)
    case = (label, event_type, session, scope, data, producer, route)
    agent = None
    mine = []
    if producer:
        agent = SimpleNamespace(current_session_id="chat-p", _current_user_scope_id=producer,
                                _run_kind="chat")
        agent_events.add_agent_listener(agent, mine.append)
    calls.clear()
    try:
        def go():
            if route == "announce_change":
                agent_events.announce_change(scope, event_type)
            elif route == "announce_to_account":
                agent_events.announce_to_account(scope, event_type, data)
            else:
                agent_events.publish(None, event_type, data, session_id=session,
                                     user_scope_id=scope)
        if agent is not None:
            with agent_events.producing(agent):
                go()
        else:
            go()
    except Exception as exc:          # pragma: no cover - reported as the failing draw
        pytest.fail(f"escaped {exc!r}: {case}")
    stamp = _stamp(event_type, session, scope, data, producer, route)
    assert calls == _expected(stamp), case
    assert bool(mine) == _agent_hears(stamp, producer, route), case
    if event_type in _ACCOUNT:
        assert not [c for c in calls if c[0] in ("push_update", "broadcast",
                                                  "_push_session_update")], case
    for call in calls:
        if call[0] == "push_update_to_user" and event_type != "session_unread":
            named = str(scope).strip() if route != "publish" else scope
            assert call[1] == named, case
            if producer and str(named).strip() != producer:
                assert call[1] != producer, case


def test_regressions_replay(manager):
    for seed, draw in _REGRESSIONS:
        rng = random.Random(seed)
        for i in range(draw + 1):
            _run_draw(rng, manager, f"seed={seed} draw={i}")


def test_the_routing_holds_for_every_draw(manager):
    rng = random.Random(_SEED)
    for i in range(_DRAWS):
        _run_draw(rng, manager, f"seed={_SEED} draw={i}")


# ── where a frame arrives ───────────────────────────────────────────────────────

# (seed, draw) pairs that once failed; replayed first on every run.
_AUDIENCE_REGRESSIONS: list = []
_ALL_TYPES = tuple(sorted(agent_events.UI_EVENT_TYPES)) + _OTHER_TYPES
# `web`'s sockets: two of Alice's (one shows CHAT_B, which is Bob's) and two of Bob's.
_ACCOUNT_OF = {"a": ALICE, "a2": ALICE, "b": BOB, "c": BOB}
_VIEWERS = {CHAT_A: {"a"}, CHAT_B: {"a2", "b"}}
_ROOM_GONE = "room-gone"


def _audience_draw(rng):
    # Half of the draws on the seven types the invariant is about.
    event_type = rng.choice(sorted(_ADDRESSED) if rng.random() < 0.5 else _ALL_TYPES)
    real = _ADDRESSED.get(event_type, _REAL.get(event_type, {}))
    data = dict(real) if rng.random() < 0.7 else {}
    if data and rng.random() < 0.2:
        data.pop(rng.choice(sorted(data)))
    return (event_type, rng.choice((None, "", CHAT_A, CHAT_B)),
            rng.choice((None, ROOM_PROVEN, _ROOM_GONE)), rng.choice((None, ALICE, BOB)), data,
            rng.choice(("port", "port", "port", "direct", "stream", "update")))


def _send(manager, loop_call, draw):
    event_type, chat, room, account, data, lane = draw
    if lane == "port":
        agent_events.publish(
            SimpleNamespace(current_session_id=None, _current_user_scope_id=account,
                            _room_turn={"room_id": room} if room else None),
            event_type, data, session_id=chat, user_scope_id=account)
        return
    frame = {"type": event_type, **data}
    if room:
        frame["roomId"] = room
    if lane == "direct":
        manager._push_session_update(chat, frame)
        return
    if chat is not None:
        frame["sessionId"] = chat
    if lane == "stream":
        loop_call(web_server.receive_subagent_stream(
            web_server.SubAgentStreamUpdate(**frame), _caller={}))
    else:
        loop_call(web_server.receive_workflow_update(
            web_server.WorkflowUpdate(**frame), _caller={}))


def _allowed(draw):
    """The sockets a frame of an addressed type may reach at most."""
    event_type, chat, room, account, _data, lane = draw
    allowed = set(_VIEWERS.get(chat, ()))
    # A room turn's frame goes to the account whose agent runs the turn (the event's stamp),
    # else to the room's owner. The endpoint of the created files knows no rooms.
    owner = None
    if room and lane == "port":
        owner = account or (ALICE if room == ROOM_PROVEN else None)
    elif room == ROOM_PROVEN and lane != "update":
        owner = ALICE
    allowed |= {name for name, acc in _ACCOUNT_OF.items() if owner and acc == owner}
    if event_type == "outbound_held" and lane == "port" and not (chat or room):
        allowed |= {name for name, acc in _ACCOUNT_OF.items() if acc == account}
    # A chat's end is told to its owner's other screens too, and the page checks the chat.
    if event_type == "message_complete" and chat:
        allowed |= {name for name, acc in _ACCOUNT_OF.items()
                    if acc == (ALICE if chat == CHAT_A else BOB)}
    return allowed


def _run_audience_draws(manager, monkeypatch, seed, draws):
    _add_bob_elsewhere(manager)
    monkeypatch.setattr(web_server, "manager", manager)
    monkeypatch.setattr(manager, "room_owner_scope",
                        lambda rid: ALICE if rid == ROOM_PROVEN else None)
    monkeypatch.setattr(manager, "_session_owner_scope",
                        lambda sid: ALICE if sid == CHAT_A else BOB)
    for module in (web_interface, web_server):
        monkeypatch.setattr(module, "append_domain_log", lambda *a, **k: None)
    monkeypatch.setattr(web_interface, "_diag_log", lambda *a, **k: None)
    # The endpoint opens a report in the viewer for one shape of `document_ready`.
    monkeypatch.setattr(web_server, "_open_report_in_viewer", _nothing)

    def loop_call(coro):
        return asyncio.run_coroutine_threadsafe(coro, manager._server_loop).result(10)

    rng, reached = random.Random(seed), 0
    for i in range(draws):
        draw = _audience_draw(rng)
        _send(manager, loop_call, draw)
        # Every send of this draw was scheduled before this one, and none of them waits.
        loop_call(asyncio.sleep(0))
        got = {name for name, sock in manager.socks.items() if sock.raw}
        for sock in manager.socks.values():
            sock.raw.clear()
        named = draw[1] or draw[2] or (draw[3] and draw[5] == "port")
        if draw[0] not in web_interface._EVERY_CONNECTION and not named:
            assert got == set(), (f"seed={seed} draw={i}", draw, got)
        if draw[0] in _ADDRESSED:
            reached += bool(got)
            assert got <= _allowed(draw), (f"seed={seed} draw={i}", draw, got)
    return reached


async def _nothing(*a, **k):
    return None


def test_audience_regressions_replay(web, monkeypatch):  # noqa: F811
    for seed, draw in _AUDIENCE_REGRESSIONS:
        _run_audience_draws(web, monkeypatch, seed, draw + 1)


def test_an_addressed_type_never_leaves_its_audience(web, monkeypatch):  # noqa: F811
    """MUTATION: add a type of `_ADDRESSED` to `_EVERY_CONNECTION` - red."""
    reached = _run_audience_draws(web, monkeypatch, _SEED, _DRAWS)
    assert reached > _DRAWS // 10, "almost nothing arrived: the draws prove nothing"
