# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The open confirmations of this process: one question per chat, answered from anywhere.

A gated tool call that a person must confirm ("allow this tool?") is a question that outlives
the thread that asks it: the agent's thread waits, and the answer arrives later from another
thread - a browser tab through the web server, the terminal app's gate screen, or an
application's own UI. This module is where such a question waits. It is the framework's, not
the web UI's: it needs the standard library only, so it works on an install without the
``[server]`` extra, and every surface answers through the same public functions
(``vaf.answer_confirmation``, ``vaf.pending_confirmation``), VAF's own web UI and terminal app
included.

The rules, each one a defect it closes:

- **One question per chat, with its own id.** An answer names the question it answers
  (``gate_id``); an answer from a dialog that is no longer open - another tab answered, Stop,
  a later question - changes nothing, so a stale "always" cannot approve a different command.
- **Opened before anyone is told.** The question is stored BEFORE the listeners hear of it, so
  an answer faster than the agent's wait is kept, never lost.
- **First answer wins.** A click that races the deadline or a Stop is the answer; at most one
  answer per question is accepted.
- **Asked before answered, for every listener.** A surface may answer from the stored question
  (a replay) while the listeners are still hearing that it was asked; the answer's notice
  waits for that, so no listener hears a question closed before it was opened.
- **The wait ends early.** It runs in half-second slices and asks whether the chat was stopped
  or the account revoked, so neither holds a turn for the whole wait.
- **Nobody to ask, nothing opened.** ``wait_for_confirmation`` without a session answers
  "cancel" at once and tells nobody: a question that cannot be routed to the one chat it
  belongs to is never shown to anyone else.

Listeners (``add_confirmation_listener``) hear of every question opened and every answer, as
a ``ConfirmationNotice``. They run on the thread that opened or answered (the agent's thread,
the web server's loop thread, a terminal answer thread), outside this module's lock, and an
exception in one is swallowed. They are how a surface shows the dialog and closes it again:
route a notice by its ``session_id``/``user_scope_id``, never to everyone.

Imports: the standard library and ``vaf.core`` only (never the web modules, the CLI or the
API package); the session-stop and revocation predicates are imported lazily.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

# How long the store responder waits for a person before the call is cancelled.
CONFIRMATION_WAIT_SECONDS = 300.0
# How long an answer's notice waits for the question's own notice to finish: a bound, so a
# listener that blocks cannot hold an answering thread for longer.
_ANNOUNCE_WAIT_SECONDS = 2.0


@dataclass(frozen=True)
class ConfirmationNotice:
    """One event of an open confirmation, as a listener receives it.

    ``type`` is ``"gate_required"`` (a question was opened) or ``"gate_decision"`` (it was
    answered). ``payload`` is a copy of the frame a dialog shows: for ``gate_required`` the
    gate's event with ``gate_id`` and ``sessionId``, for ``gate_decision``
    ``{"type", "gate_id", "tool", "decision"}``. Each listener gets its own copy."""
    type: str
    session_id: str
    gate_id: str
    tool: str
    user_scope_id: Optional[str]
    payload: dict = field(default_factory=dict)


_lock = threading.RLock()
# session_id -> {"gate_id", "event", "decision", "payload", "answered", "user_scope_id"}.
# The payload is the gate_required event, kept to show the dialog again to a surface that
# opens the chat later.
_pending: Dict[str, Dict] = {}
_listeners: List[Callable[[ConfirmationNotice], None]] = []


def add_confirmation_listener(listener: Callable[[ConfirmationNotice], None]) -> None:
    """``listener(notice)`` hears of every question opened and every answer. Registered once:
    adding the same listener again changes nothing. It must not raise (an exception is
    swallowed) and must not block: it runs on the thread that opened or answered."""
    with _lock:
        if listener not in _listeners:
            _listeners.append(listener)


def remove_confirmation_listener(listener: Callable[[ConfirmationNotice], None]) -> None:
    with _lock:
        if listener in _listeners:
            _listeners.remove(listener)


def _notify(kind: str, session_id: str, gate_id: str, tool, user_scope_id,
            payload: dict) -> None:
    with _lock:
        listeners = list(_listeners)
    for listener in listeners:
        try:
            listener(ConfirmationNotice(type=kind, session_id=session_id, gate_id=gate_id,
                                        tool=str(tool or ""), user_scope_id=user_scope_id,
                                        payload=dict(payload)))
        except Exception:
            pass


def _open(session_id: str, payload: Optional[dict], user_scope_id) -> Dict:
    payload = dict(payload or {})
    gate_id = str(payload.get("gate_id") or "") or uuid.uuid4().hex
    payload.update(gate_id=gate_id, sessionId=session_id)
    gate = {"gate_id": gate_id, "event": threading.Event(), "decision": [None],
            "payload": payload, "answered": False, "user_scope_id": user_scope_id,
            # Set once every listener heard the question (at once for a silent open).
            "announced": threading.Event(), "opener": threading.get_ident()}
    with _lock:
        _pending[session_id] = gate
    return gate


def open_gate(session_id: str, payload: Optional[dict] = None, *,
              user_scope_id: Optional[str] = None) -> str:
    """Open the confirmation a session is about to be asked, tell the listeners, and return
    its id. Stored BEFORE anyone is told: an answer that arrives before the agent starts
    waiting is kept, not lost."""
    gate = _open(session_id, payload, user_scope_id)
    try:
        _notify("gate_required", session_id, gate["gate_id"], gate["payload"].get("tool"),
                user_scope_id, gate["payload"])
    finally:
        gate["announced"].set()
    return gate["gate_id"]


def wait_gate(session_id: str, gate_id: Optional[str] = None, *,
              should_cancel=None, timeout: float = CONFIRMATION_WAIT_SECONDS) -> str:
    """Wait for the answer to this session's open confirmation (opened here, silently, if
    nobody opened it). In half-second slices: ``should_cancel()`` (Stop, a revoked account)
    and the deadline answer "cancel" at once instead of at the end of the wait."""
    with _lock:
        gate = _pending.get(session_id)
        if gate is None or (gate_id and gate["gate_id"] != gate_id):
            gate = _open(session_id, {"gate_id": gate_id} if gate_id else None, None)
            gate["announced"].set()
    deadline = time.monotonic() + max(1.0, float(timeout))
    while not gate["event"].wait(timeout=0.5):
        try:
            cancel = bool(should_cancel()) if should_cancel is not None else False
        except Exception:
            cancel = False
        if cancel or time.monotonic() >= deadline:
            # Whoever answered first wins: a click that raced the cancel is the answer.
            resolve_gate(session_id, "cancel", gate_id=gate["gate_id"])
            break
    with _lock:
        if _pending.get(session_id) is gate:
            _pending.pop(session_id, None)
    return gate["decision"][0] or "cancel"


def resolve_gate(session_id: str, decision: str, gate_id: Optional[str] = None) -> bool:
    """Answer this session's open confirmation. True when it was open. With ``gate_id`` only
    THAT question is answered. The listeners hear of the answer after the waiter was woken."""
    with _lock:
        gate = _pending.get(session_id)
        if (gate is None or gate["answered"]
                or (gate_id is not None and gate["gate_id"] != gate_id)):
            return False
        # Kept until the waiter takes it: an answer faster than the wait is still there.
        gate["answered"] = True
        gate["decision"][0] = decision
    gate["event"].set()
    # The opener's own thread never waits here: a listener that answers the question it is
    # being told about would wait on itself.
    if gate["opener"] != threading.get_ident():
        gate["announced"].wait(_ANNOUNCE_WAIT_SECONDS)
    tool = gate["payload"].get("tool")
    _notify("gate_decision", session_id, gate["gate_id"], tool, gate.get("user_scope_id"),
            {"type": "gate_decision", "gate_id": gate["gate_id"], "tool": tool,
             "decision": decision})
    return True


def pending_gate(session_id: str) -> Optional[dict]:
    """The open confirmation of this session as its gate_required frame, or None."""
    with _lock:
        gate = _pending.get(session_id)
        return dict(gate["payload"]) if gate and not gate["answered"] else None


def cancel_gate(session_id: str) -> bool:
    """Answer a waiting confirmation of this session with "cancel" (Stop, a revoked account).
    True when one was waiting."""
    return resolve_gate(session_id, "cancel")


def answer_confirmation(session_id: str, decision: str, *, gate_id: str) -> bool:
    """Answer the open question of this chat, by its id. True when that question was open and
    this was the first answer; False otherwise, and nothing changes.

    ``decision`` is one of ``"allow_once"``, ``"allow_chat"``, ``"allow_always"``,
    ``"cancel"`` (``vaf.core.trust.Decision``); anything else is refused. ``gate_id`` is
    REQUIRED: the id the question's ``gate_required`` carried. An answer without it could
    answer whatever is asked next, a different command. The caller checks that the person
    answering owns the chat: the store keys on the session alone."""
    from typing import get_args

    from vaf.core.trust import Decision
    sid = str(session_id or "").strip()
    gid = str(gate_id or "").strip() if isinstance(gate_id, str) else ""
    if not sid or not gid or decision not in get_args(Decision):
        return False
    return resolve_gate(sid, decision, gate_id=gid)


def pending_confirmation(session_id: str) -> Optional[dict]:
    """The question this chat is waiting on, as its ``gate_required`` frame, or None: for a
    surface that opens the chat after the dialog was shown (a reload, a second window)."""
    sid = str(session_id or "").strip()
    return pending_gate(sid) if sid else None


def wait_for_confirmation(tool_name: str, reason: str, *, gate_id: Optional[str] = None,
                          session_id: Optional[str] = None,
                          user_scope_id: Optional[str] = None,
                          event: Optional[dict] = None,
                          timeout: float = CONFIRMATION_WAIT_SECONDS) -> str:
    """The store as a confirmation responder: open the question for the chat it belongs to,
    tell the listeners, and wait for ``answer_confirmation``.

    It is a decider on the published contract (``decide(tool_name, reason, **keywords)``),
    so ``CoreAgent.set_confirmation_responder(vaf.wait_for_confirmation)`` puts an agent's
    questions on this store. Without a ``session_id`` there is no chat to route the question
    to, so it answers "cancel" at once and opens nothing. Stop (``vaf.stop_session``) and a
    revoked account end the wait with "cancel", and so does the deadline (``timeout``
    seconds, at least one). Never raises: an error is a "cancel"."""
    sid = str(session_id or "").strip()
    if not sid:
        return "cancel"
    try:
        from vaf.core.revocation import is_revoked
        from vaf.core.tool_dispatch import session_stop_check

        gid = str(gate_id or "") or uuid.uuid4().hex
        if isinstance(event, dict):
            payload = dict(event)
            payload["gate_id"] = gid
        else:
            payload = {"type": "gate_required", "gate_id": gid, "tool": tool_name,
                       "reason": reason}
        stopped = session_stop_check(sid)
        open_gate(sid, payload, user_scope_id=user_scope_id)
        return wait_gate(sid, gid,
                         should_cancel=lambda: stopped() or is_revoked(user_scope_id),
                         timeout=timeout)
    except Exception:
        return "cancel"
