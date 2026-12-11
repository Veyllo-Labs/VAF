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
  announcers), never the producer's when they differ;
* nothing escapes the announcers or the listener.

``VAF_FUZZ_DRAWS`` (default 400) and ``VAF_FUZZ_SEED`` (default 594) size a larger run
outside the suite. A failing draw is reported with its seed and draw number and becomes a
row of ``_REGRESSIONS``.
"""
import os
import random
import uuid
from types import SimpleNamespace

import pytest

import vaf.core.web_interface as web_interface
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


@pytest.fixture
def manager(monkeypatch):
    calls = []
    fake = SimpleNamespace(
        emit_tool_update=lambda *a, **k: calls.append(("emit_tool_update", a, k)),
        _push_session_update=lambda sid, data: calls.append(("_push_session_update", sid, data)),
        push_update_to_user=lambda uid, data: calls.append(("push_update_to_user", uid, data)),
        push_update=lambda data: calls.append(("push_update", data)),
        broadcast=lambda data: calls.append(("broadcast", data)),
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
        frame = {"type": event_type, "sessionId": sid, **data}
        out = [("record", sid, data["filePath"])] if event_type == "file_created" else []
        return out + [("_push_session_update", sid, frame)]
    if event_type in _DEFINING and _DEFINING[event_type] not in data:
        return []
    if event_type in _ACCOUNT:
        return [("push_update_to_user", uid, {"type": event_type, **data})] if uid else []
    if event_type == "session_unread":
        return [("push_update", {"type": "session_unread", "sessionId": sid})] if sid else []
    if event_type == "memory_learning":
        return [("_push_session_update", sid, {"type": event_type, **data})] if sid else []
    return [("_push_session_update", sid, {"type": event_type, **data})]  # outbound_held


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
        if call[0] == "push_update_to_user":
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
