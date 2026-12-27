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
- **A second question waits its turn by being refused.** While a chat has an unanswered
  question, another question for the same chat (two threads asking at once) is answered
  "cancel" at once, opens nothing and tells nobody: the person is looking at the first one,
  and replacing it would close their dialog under them. VAF's own chat lane asks one call at
  a time, so it never meets this; an application that asks from several threads per chat
  does, and its later calls are cancelled rather than queued.
- **A waiter holds its own question.** It waits on the question object it opened and never
  looks the chat up again, so a later question in the same chat can neither take its answer
  nor hand it a second one.
- **No question outlives its waiter.** However the wait ends (an answer, the deadline, a
  listener raising through the announcement, any error), a question left unanswered is
  answered "cancel" and the chat freed; a wait that is not a finite number of seconds opens
  nothing. Otherwise the second-question rule would refuse every later question of that chat.
- **Opened before anyone is told.** The question is stored BEFORE the listeners hear of it, so
  an answer faster than the agent's wait is kept, never lost.
- **First answer wins.** A click that races the deadline or a Stop is the answer; at most one
  answer per question is accepted.
- **Asked before answered, for every listener.** A surface may answer from the stored question
  (a replay), or a listener may answer the question it is being told about, while the other
  listeners are still hearing that it was asked. The answer is accepted at once, and its
  notice is held back and sent by the asking thread once every listener heard the question:
  no listener hears a question closed before it was opened, and nobody waits for anybody.
  The order holds within ONE question: an answer wakes the asker before the listeners hear
  of it, so the chat's next question may be heard before the notice of the previous answer.
  Match notices by ``gate_id``. Enforcing an order between two questions would make the
  agent wait for the slowest listener.
- **The wait ends early.** It runs in half-second slices and asks whether the chat was stopped
  or the account revoked, so neither holds a turn for the whole wait.
- **Nobody to ask, nothing opened.** ``wait_for_confirmation`` without a session answers
  "cancel" at once and tells nobody: a question that cannot be routed to the one chat it
  belongs to is never shown to anyone else.

Listeners (``add_confirmation_listener``) hear of every question opened and every answer, as
a ``ConfirmationNotice``. They run on the thread that opened or answered (the agent's thread,
the web server's loop thread, a terminal answer thread; for an answer given while the question
was still being announced, the asking thread), outside this module's lock, and an exception in
one is swallowed. They are how a surface shows the dialog and closes it again:
route a notice by its ``session_id``/``user_scope_id``, never to everyone.

Imports: the standard library and ``vaf.core`` only (never the web modules, the CLI or the
API package); the session-stop and revocation predicates are imported lazily.
"""
from __future__ import annotations

import copy
import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# How long the store responder waits for a person before the call is cancelled.
CONFIRMATION_WAIT_SECONDS = 300.0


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
# session_id -> the open question of that chat: {"gate_id", "event", "decision", "payload",
# "answered", "user_scope_id", "announced", "held"}. The payload is the gate_required frame,
# kept to show the dialog again to a surface that opens the chat later. "announced" is False
# while the listeners are being told of the question; an answer arriving meanwhile leaves
# its notice in "held" for the asking thread to send.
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
    """Tell every listener. An exception in one is swallowed; an interrupt (a
    ``BaseException``) is raised once all of them were told, because a listener left out
    here would hear this question's answer without the question."""
    with _lock:
        listeners = list(_listeners)
    interrupted: Optional[BaseException] = None
    for listener in listeners:
        try:
            # A deep copy each: a listener that changes its notice (a nested list such as
            # command_categories included) changes nothing another listener or a replay sees.
            listener(ConfirmationNotice(type=kind, session_id=session_id, gate_id=gate_id,
                                        tool=str(tool or ""), user_scope_id=user_scope_id,
                                        payload=copy.deepcopy(payload)))
        except Exception:
            pass
        except BaseException as exc:                              # noqa: BLE001
            interrupted = interrupted or exc
    if interrupted is not None:
        raise interrupted


def _new_gate(session_id: str, payload: Optional[dict], user_scope_id, *,
              announced: bool) -> Dict:
    payload = copy.deepcopy(dict(payload or {}))
    gate_id = str(payload.get("gate_id") or "") or uuid.uuid4().hex
    payload.update(gate_id=gate_id, sessionId=session_id)
    return {"gate_id": gate_id, "event": threading.Event(), "decision": [None],
            "payload": payload, "answered": False, "user_scope_id": user_scope_id,
            "announced": announced, "held": None}


def _claim(session_id: str, gate: Dict) -> bool:
    """Make ``gate`` the chat's open question, unless the chat already has an unanswered one
    (the second-question rule in the module docstring). An answered question whose waiter
    has not taken its answer yet is replaced; that waiter holds its own object."""
    with _lock:
        current = _pending.get(session_id)
        if current is not None and not current["answered"]:
            return False
        _pending[session_id] = gate
        return True


def _announce(session_id: str, gate: Dict) -> None:
    """Tell the listeners the question was asked, then send an answer that arrived meanwhile."""
    try:
        _notify("gate_required", session_id, gate["gate_id"], gate["payload"].get("tool"),
                gate["user_scope_id"], gate["payload"])
    finally:
        with _lock:
            gate["announced"] = True
            held, gate["held"] = gate["held"], None
        if held is not None:
            _notify("gate_decision", session_id, gate["gate_id"], held.get("tool"),
                    gate["user_scope_id"], held)


def _open_question(session_id: str, payload: Optional[dict], user_scope_id) -> Optional[Dict]:
    gate = _new_gate(session_id, payload, user_scope_id, announced=False)
    if not _claim(session_id, gate):
        return None
    try:
        _announce(session_id, gate)
    except BaseException:
        # Nobody will wait on it: the caller never gets its id.
        _close(session_id, gate)
        raise
    return gate


def open_gate(session_id: str, payload: Optional[dict] = None, *,
              user_scope_id: Optional[str] = None) -> str:
    """Open the confirmation a session is about to be asked, tell the listeners, and return
    its id; ``""`` when the chat already has an unanswered question (nothing is opened then).
    Stored BEFORE anyone is told: an answer that arrives before the agent starts waiting is
    kept, not lost."""
    gate = _open_question(session_id, payload, user_scope_id)
    return gate["gate_id"] if gate is not None else ""


def _answer(session_id: str, gate: Dict, decision: str) -> bool:
    """Answer THIS question object. First answer wins; the waiter is woken at once and the
    listeners hear of it now, or from the asking thread once the question is announced."""
    tool = gate["payload"].get("tool")
    notice = {"type": "gate_decision", "gate_id": gate["gate_id"], "tool": tool,
              "decision": decision}
    with _lock:
        if gate["answered"]:
            return False
        # Kept until the waiter takes it: an answer faster than the wait is still there.
        gate["answered"] = True
        gate["decision"][0] = decision
        send_now = gate["announced"]
        if not send_now:
            gate["held"] = notice
    gate["event"].set()
    if send_now:
        _notify("gate_decision", session_id, gate["gate_id"], tool, gate["user_scope_id"],
                notice)
    return True


def _close(session_id: str, gate: Dict) -> None:
    """The waiter is gone: a question it leaves unanswered is answered "cancel" (so every
    dialog closes) and the chat is freed for its next question. Never leaves a question
    open that nobody waits on: the second-question rule would refuse every later question
    of that chat until somebody clicked a dialog nobody reads."""
    try:
        _answer(session_id, gate, "cancel")
    finally:
        with _lock:
            if _pending.get(session_id) is gate:
                _pending.pop(session_id, None)


def _wait_seconds(timeout) -> Optional[float]:
    """The wait as finite seconds, at least one; None for a value that is not one."""
    try:
        seconds = float(timeout)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(1.0, seconds) if math.isfinite(seconds) else None


def _wait(session_id: str, gate: Dict, should_cancel, timeout: float) -> str:
    """Wait on THIS question; whatever ends the wait, the question is closed (`_close`)."""
    try:
        deadline = time.monotonic() + max(1.0, float(timeout))
        while not gate["event"].wait(timeout=0.5):
            try:
                cancel = bool(should_cancel()) if should_cancel is not None else False
            except Exception:
                cancel = False
            if cancel or time.monotonic() >= deadline:
                # Whoever answered first wins: a click that raced the cancel is the answer.
                _answer(session_id, gate, "cancel")
                break
    finally:
        _close(session_id, gate)
    return gate["decision"][0] or "cancel"


def wait_gate(session_id: str, gate_id: Optional[str] = None, *,
              should_cancel=None, timeout: float = CONFIRMATION_WAIT_SECONDS) -> str:
    """Wait for the answer to this session's open confirmation (opened here, silently, if the
    chat has none). An open question with another id is never replaced: the wait answers
    "cancel" at once. In half-second slices: ``should_cancel()`` (Stop, a revoked account)
    and the deadline answer "cancel" at once instead of at the end of the wait."""
    with _lock:
        gate = _pending.get(session_id)
        if gate is None or (gate_id and gate["gate_id"] != gate_id):
            gate = _new_gate(session_id, {"gate_id": gate_id} if gate_id else None, None,
                             announced=True)
            if not _claim(session_id, gate):
                return "cancel"
    return _wait(session_id, gate, should_cancel, timeout)


def resolve_gate(session_id: str, decision: str, gate_id: Optional[str] = None) -> bool:
    """Answer this session's open confirmation. True when it was open and this was the first
    answer. With ``gate_id`` only THAT question is answered."""
    with _lock:
        gate = _pending.get(session_id)
        if gate is None or (gate_id is not None and gate["gate_id"] != gate_id):
            return False
    return _answer(session_id, gate, decision)


def pending_gate(session_id: str) -> Optional[dict]:
    """The open confirmation of this session as its gate_required frame, or None."""
    with _lock:
        gate = _pending.get(session_id)
        return copy.deepcopy(gate["payload"]) if gate and not gate["answered"] else None


def cancel_gate(session_id: str) -> bool:
    """Answer a waiting confirmation of this session with "cancel" (Stop, a revoked account).
    True when one was waiting."""
    return resolve_gate(session_id, "cancel")


def answer_confirmation(session_id: str, decision: str, *, gate_id: str) -> bool:
    """Answer the open question of this chat, by its id. True when that question was open and
    this was the first answer; False otherwise, and nothing changes. Never waits: the
    listeners hear of the answer at once, or from the asking thread when the question is still
    being announced.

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
    """The question this chat is waiting on, as its ``gate_required`` frame, or None (also once
    it is answered): for a surface that opens the chat after the dialog was shown (a reload,
    a second window). A copy: changing it changes nothing."""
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
    questions on this store; ``functools.partial(vaf.wait_for_confirmation, timeout=60)``
    shortens the wait. Without a ``session_id`` there is no chat to route the question to,
    so it answers "cancel" at once and opens nothing; so does a chat that already has an
    unanswered question (the log says so, since the person sees nothing of it), and a
    ``timeout`` that is not a finite number. Stop (``vaf.stop_session``) and a revoked
    account end the wait with "cancel", and so does the deadline (``timeout`` seconds, at
    least one). Never raises: an error is a "cancel"."""
    sid = str(session_id or "").strip()
    wait_s = _wait_seconds(timeout)
    if not sid or wait_s is None:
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
        gate = _new_gate(sid, payload, user_scope_id, announced=False)
        if not _claim(sid, gate):
            logger.warning("confirmation for tool '%s' cancelled: chat %s already has an "
                           "unanswered question", tool_name, sid)
            return "cancel"
        # From the claim on, every exit closes the question: a listener that raises (even a
        # BaseException, which passes through) or a failing wait must not leave it open.
        try:
            _announce(sid, gate)
            return _wait(sid, gate, lambda: stopped() or is_revoked(user_scope_id), wait_s)
        finally:
            _close(sid, gate)
    except Exception:
        return "cancel"
