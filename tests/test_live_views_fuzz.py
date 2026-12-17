# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Fuzz: the live-view routing of VAF's web listener, a classifier of (type, chat, room,
process lane, data), as the views reach it through the port.

Each draw picks a type (the ten live views, the seventeen other port types, unknown strings
and near misses such as ``"coder_state "`` and ``"Browser_state"``), a chat from {None, "",
" ", A, B}, the producer's room from {None, R1, R2} (``room_audience`` proves R1 only), the child
flag ``VAF_IN_SUBAGENT_TERMINAL`` from {unset, "1", "true", "TRUE", "0"}, the child's room
``VAF_ROOM_ID`` from {unset, "", " ", R1, R3}, and data (empty, the view's real fields, the
view's required field missing, a ``type`` key of its own, a ``roomId`` of its own: "",
" ", a room, a room with spaces around it). It is
published through ``agent_events.publish`` to the real listener, with a fake manager; what
the listener relays goes through the server's real endpoint (``receive_subagent_stream``)
with a fake manager of its own that records who it delivers to.

The oracle is a reference model written from the deleted ``_bridge_or_push`` (the child's
stamps and its relay), the listener's branches, and the closing rule: a view with neither a
chat nor a room goes nowhere. It gives the exact manager or relay call per draw for the live
views and the unknown types (nothing). The seventeen other port types have their own oracle
(tests/test_user_signals_fuzz.py); here they must never be relayed. The child predicate is
the case-insensitive ``processes.in_subagent_process``, which the oracle uses too. On every
draw it also checks:

* ``push_update`` and ``broadcast`` are never called for a live view;
* a relayed payload always carries ``sessionId`` or ``roomId``;
* a local view without a chat is sent only for the proven room R1;
* the accounts a relayed view reaches at the server are a subset of the owner of its chat
  and the tenant of its proven room: never every connection, also not for a room that
  cannot be proven (dead, forged);
* nothing escapes the publish, the listener or the endpoint.

``VAF_FUZZ_DRAWS`` (default 400) and ``VAF_FUZZ_SEED`` (default 561) size a larger run
outside the suite. A failing draw is reported with its seed and draw number and becomes a
row of ``_REGRESSIONS``.
"""
import os
import random
from types import SimpleNamespace

import pytest

import vaf.harness.web_interface as web_interface
from vaf.core import agent_events
from vaf.core.processes import in_subagent_process
from vaf.core.progress import VAF_LIVE_VIEW_TYPES

_DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "400"))
_SEED = int(os.environ.get("VAF_FUZZ_SEED", "561"))

# (seed, draw) pairs that once failed; replayed first on every run.
_REGRESSIONS: list = []

_LIVE = tuple(sorted(VAF_LIVE_VIEW_TYPES))
_PORT = ("tool_update", "context_status", "context_checkpoint", "real_context_payload",
         "cross_chat_hints", "file_created", "document_ready", "inbox_changed",
         "rooms_changed", "calendar_changed", "app_room_changed", "notification",
         "speaker_confirm_pending", "rag_results", "memory_learning", "session_unread",
         "outbound_held")
_OTHER = ("coder_state ", "Browser_state", "browser_frame", "subagent_updates", "", "llm_end",
          "tool_start", "learn-state")
_SESSIONS = (None, "", " ", "chat-a", "chat-b")
_ROOMS = (None, "room-r1", "room-r2")
_PROVEN = "room-r1"
_CHILD = (None, "1", "true", "TRUE", "0")
_ENV_ROOM = (None, "", " ", _PROVEN, "room-r3")
_REAL = {
    "coder_state": {"fileTree": [{"name": "a.py", "status": "W"}], "taskProgress": "Task 1/3"},
    "subagent_update": {"file": "a.py", "code": "x = 1"},
    "research_state": {"topic": "t", "stage": "writing"},
    "document_state": {"title": "Kaufvertrag", "sections": []},
    "librarian_state": {"stage": "scanning"},
    "learn_state": {"docName": "a.pdf", "batch": 1, "batchesTotal": 2, "phase": "learning"},
    "browser_state": {"task": "t", "step": 1},
    "browser_frame_update": {"frame": "aGk=", "url": "https://example.org", "timestamp": "x"},
    "browser_step_update": {"line": "Step 1"},
    "browser_interactive_state": {"status": "active", "streamPath": "/s/"},
}
_REQUIRED = {"browser_frame_update": "frame", "browser_step_update": "line"}


# Who owns which chat, as the server's session lane proves it.
_OWNER = {"chat-a": "scope-a", "chat-b": "scope-b"}
_EVERYONE = frozenset({"scope-a", "scope-b", "scope-u", "scope-x"})


class _Endpoint:
    """The server's manager as receive_subagent_stream uses it, reduced to whom it reaches."""

    def __init__(self, reached):
        self.reached = reached

    def room_audience(self, room):
        return "scope-u" if room == _PROVEN else None

    def room_route_for_session(self, _sid):
        return None

    def record_live(self, _sid, _data):
        pass

    async def broadcast_to_user(self, scope, _data):
        self.reached.append({scope})

    async def session_event_coroutine(self, sid, _data):
        self.reached.append({_OWNER.get(sid, "scope-x")})

    async def broadcast(self, _data):
        self.reached.append(set(_EVERYONE))


@pytest.fixture
def lane(monkeypatch):
    import asyncio

    import vaf.harness.web_server as ws_mod
    calls, reached = [], []
    monkeypatch.setattr(ws_mod, "manager", _Endpoint(reached))
    monkeypatch.setattr(ws_mod, "append_domain_log", lambda *a, **k: None)

    def relay(payload, **kw):
        calls.append(("relay", payload, kw))
        update = ws_mod.SubAgentStreamUpdate(**dict(payload))
        asyncio.run(ws_mod.receive_subagent_stream(update, _caller={}))

    fake = SimpleNamespace(
        emit_tool_update=lambda *a, **k: calls.append(("emit_tool_update", a, k)),
        _push_session_update=lambda sid, data: calls.append(("_push_session_update", sid, data)),
        push_update_to_user=lambda uid, data: calls.append(("push_update_to_user", uid, data)),
        push_update=lambda data: calls.append(("push_update", data)),
        broadcast=lambda data: calls.append(("broadcast", data)),
        room_audience=lambda room: "scope-u" if room == _PROVEN else None,
        _server_loop=object(),
    )
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: fake)
    monkeypatch.setattr(web_interface, "relay", relay)
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    monkeypatch.setattr(web_interface, "append_domain_log", lambda *a, **k: None)
    return SimpleNamespace(calls=calls, reached=reached, monkeypatch=monkeypatch)


def _draw(rng):
    event_type = rng.choice(_LIVE + _LIVE + _PORT + _OTHER)
    shape = rng.choice(("empty", "real", "missing", "own_type", "own_room"))
    data = dict(_REAL.get(event_type, {"x": 1})) if shape != "empty" else {}
    if shape == "missing":
        data.pop(_REQUIRED.get(event_type, next(iter(data), None)), None)
    elif shape == "own_type":
        data["type"] = "own-type"
    elif shape == "own_room":
        data["roomId"] = rng.choice(("", " ", "room-own", " room-own "))
    return (event_type, rng.choice(_SESSIONS), rng.choice(_ROOMS), rng.choice(_CHILD),
            rng.choice(_ENV_ROOM), data)


def _expected(event_type, session, room, data):
    """The reference model: the one call a draw makes, in the lane the environment names."""
    if event_type not in VAF_LIVE_VIEW_TYPES:
        return None          # not this oracle's (the port types) or nobody's (the rest)
    if event_type in _REQUIRED and _REQUIRED[event_type] not in data:
        return []
    payload = {"type": event_type, **data}
    session = (session or "").strip()
    if in_subagent_process():
        # Written from the rule, not from parent_relay.address: a stamp is its stripped
        # string, and a blank one is none.
        own_room = data.get("roomId").strip() if isinstance(data.get("roomId"), str) else ""
        room = own_room or os.environ.get("VAF_ROOM_ID", "").strip() or (room or "")
        for key, value in (("sessionId", session), ("roomId", room)):
            if value:
                payload[key] = value
            else:
                payload.pop(key, None)
        if session or room:
            return [("relay", payload, {})]
        return []
    if session:
        return [("_push_session_update", session, payload)]
    if room == _PROVEN:
        return [("push_update_to_user", "scope-u", dict(payload, roomId=room))]
    return []


def _set_env(monkeypatch, name, value):
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


def _run_draw(rng, lane, label):
    event_type, session, room, child, env_room, data = _draw(rng)
    case = (label, event_type, session, room, child, env_room, data)
    _set_env(lane.monkeypatch, "VAF_IN_SUBAGENT_TERMINAL", child)
    _set_env(lane.monkeypatch, "VAF_ROOM_ID", env_room)
    producer = SimpleNamespace(current_session_id=None, _current_user_scope_id="scope-u",
                               _room_turn={"room_id": room} if room else None)
    lane.calls.clear()
    lane.reached.clear()
    try:
        with agent_events.producing(producer):
            agent_events.publish(None, event_type, dict(data), session_id=session)
    except Exception as exc:          # pragma: no cover - reported as the failing draw
        pytest.fail(f"escaped {exc!r}: {case}")
    calls = lane.calls
    expected = _expected(event_type, session, room, data)
    if expected is not None:
        assert calls == expected, case
    elif event_type in _OTHER:
        assert calls == [], case
    assert not [c for c in calls if c[0] == "relay" and event_type not in VAF_LIVE_VIEW_TYPES], \
        case
    if event_type in VAF_LIVE_VIEW_TYPES:
        assert not [c for c in calls if c[0] in ("push_update", "broadcast")], case
        for call in calls:
            if call[0] == "relay":
                assert call[1].get("sessionId") or call[1].get("roomId"), case
            elif call[0] == "_push_session_update":
                assert call[1], case
            elif call[0] == "push_update_to_user":
                assert call[2].get("roomId") == _PROVEN and call[1] == "scope-u", case
        relayed = [c[1] for c in calls if c[0] == "relay"]
        allowed = set()
        for payload in relayed:
            if payload.get("sessionId"):
                allowed.add(_OWNER.get(payload["sessionId"], "scope-x"))
            if str(payload.get("roomId") or "").strip() == _PROVEN:
                allowed.add("scope-u")
        for accounts in lane.reached:
            assert accounts <= allowed, (case, accounts, allowed)


def test_regressions_replay(lane):
    for seed, draw in _REGRESSIONS:
        rng = random.Random(seed)
        for i in range(draw + 1):
            _run_draw(rng, lane, f"seed={seed} draw={i}")


def test_the_routing_holds_for_every_draw(lane):
    rng = random.Random(_SEED)
    for i in range(_DRAWS):
        _run_draw(rng, lane, f"seed={_SEED} draw={i}")
