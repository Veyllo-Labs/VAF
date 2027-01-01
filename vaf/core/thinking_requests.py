# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Per-user log of questions/proposals the background thinking run raised with the user, with a status
lifecycle so (a) the next run does not re-ask, and (b) the main agent can pick up a confirmed proposal.

Status lifecycle:
    asked      -> the background run asked the user (waiting for a reply)
    replied    -> the user answered; the main agent captured the reply (+ its own reply); the NEXT
                  thinking run classifies the outcome from that triple (replaces a keyword guess)
    confirmed  -> (legacy) the user agreed; kept valid for backward-compat with old entries
    done       -> the proposed action was carried out / the user accepted it
    declined   -> the user refused

A 'replied' request that the classifier finds ambiguous is re-opened to 'asked' with
needs_reconfirm=True, so the follow-up node asks ONE soft retrospective check-back.

Stored per user under thinking_requests / <user_scope_id>. Keyed by the scope id, with the machine
owner's aliases resolved here (`thinking_mode.scope_data_id`: no scope, "default" and the configured
local-admin scope are the owner, filed under the configured scope id): the thinking run writes under the
user's real scope, and a reader with no scope (the Discord bridge's owner lane, an agent embedded
without `user_scope`) finds the owner's records the way it finds the owner's waiting record.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from vaf.core.platform import Platform
from vaf.core.secure_store import store_lock

STATUSES = ("asked", "replied", "confirmed", "done", "declined")
_MAX_ENTRIES = 50  # keep the newest N per user
_MAX_REPORTED = 20  # tokens per request; a rung hands over at most a handful

# --- What kind of message a request records ----------------------------------------------------
# This module is the ONE place that names the kinds; every other module asks the helpers below or
# compares against these constants. Kind literals used to be compared in five places across three
# modules, and a new kind then had to be taught to each of them by hand: the first notice kind
# missed one and was chased like a question (`tests/test_thinking_request_kinds.py` refuses a new
# literal comparison anywhere else).
#
#   ""            a question awaiting a decision: a grounded suggestion, an automation review, a
#                 follow-up, and every legacy entry (written before kinds existed)
#   "getto"       the fact-free get-to-know question
#   "relevance"   a notice: something current that changes a plan of the user's
#   "inbox"       a notice: conversations that have been waiting for an answer
#   "memory_tidy" an offer to merge duplicate memories or unify tag spellings
KIND_QUESTION = ""
KIND_GETTO = "getto"
KIND_RELEVANCE = "relevance"
KIND_INBOX = "inbox"
KIND_MEMORY_TIDY = "memory_tidy"

# Notices: recorded (a reply to one must still be understood), never chased, never followed up.
FYI_KINDS = frozenset({KIND_RELEVANCE, KIND_INBOX})
# Never nudged, never escalated, never followed up. An offer is answered or it is not; chasing it
# turns one offer into several.
UNCHASED_KINDS = FYI_KINDS | {KIND_MEMORY_TIDY}
# What the ask back-off counts: the messages that ask the user to decide something.
ASK_KINDS = frozenset({KIND_QUESTION, KIND_GETTO})


def request_kind(kind: Any) -> str:
    """A stored kind, normalised: a missing or blank kind is a question (legacy entries)."""
    return str(kind or "").strip()


def is_fyi(kind: Any) -> bool:
    return request_kind(kind) in FYI_KINDS


def is_unchased(kind: Any) -> bool:
    return request_kind(kind) in UNCHASED_KINDS


def is_ask(kind: Any) -> bool:
    return request_kind(kind) in ASK_KINDS


def reported_tokens(requests: List[dict], kind: str) -> set:
    """Every token the requests of one kind already reported (the union of their `reported`)."""
    out: set = set()
    want = request_kind(kind)
    for r in requests or []:
        if isinstance(r, dict) and request_kind(r.get("kind")) == want:
            out.update(str(t) for t in (r.get("reported") or []) if t)
    return out


def _dir(user_scope_id: Optional[str]) -> Path:
    from vaf.core.thinking_mode import scope_data_id
    base = Platform.vaf_dir() / "thinking_requests"
    sid = scope_data_id(user_scope_id)
    return base / sid if sid else base / "_default"


def _path(user_scope_id: Optional[str]) -> Path:
    return _dir(user_scope_id) / "requests.json"


def _load(path: Path) -> List[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save(path: Path, data: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _now() -> str:
    return datetime.now().isoformat()


@store_lock("thinking_requests")
def add_request(
    user_scope_id: Optional[str],
    question: str,
    run_seq: int,
    proposed_action: Optional[str] = None,
    thinking_run_id: Optional[str] = None,
    source_note_id: Optional[str] = None,
    source_todo_id: Optional[str] = None,
    details: Optional[str] = None,
    session_id: Optional[str] = None,
    bundle_id: Optional[str] = None,
    kind: Optional[str] = None,
    reported: Optional[List[str]] = None,
) -> dict:
    """Record a new 'asked' request. source_note_id / source_todo_id link the request to the
    automation note/todo it came from, so that note/todo can be marked handled once the user
    confirms (and stops re-surfacing). `details` carries the concrete information behind a teaser
    message (e.g. the actual list of tips the run found) so the main agent can answer a follow-up with
    the REAL facts instead of re-deriving them. `session_id` is the web session the question was
    delivered to (the anchor), so a follow-up on a later run re-uses it instead of re-picking 'latest'.
    `bundle_id` links the request to a handoff bundle (a background automation's full working context),
    so the main agent loads that context when the user replies (None for thinking-mode requests).
    `kind` says what the message is (the KIND_* constants above): a question, a get-to-know
    question, a notice or an offer. Everything downstream that chases an unanswered question (the
    nudge, the follow-up re-asks) keys on a question being open, and a notice that never gets a
    reply would otherwise be nudged and re-asked up to three times: one warning, up to eight touches.
    `reported` lists the tokens of what a notice or an offer named (an inbox conversation at its
    newest message, a duplicate pair, a tag fold). The run writes them in code, never the model, and
    reads them back so the same thing is not raised twice.
    Returns the created entry (with id)."""
    path = _path(user_scope_id)
    items = _load(path)
    entry = {
        "id": str(uuid.uuid4())[:8],
        "question": (question or "").strip()[:1000],
        "proposed_action": (proposed_action or "").strip()[:500] or None,
        "details": (details or "").strip()[:4000] or None,
        "status": "asked",
        "followups": 0,
        "run_seq": int(run_seq) if run_seq is not None else 0,
        "thinking_run_id": (thinking_run_id or "").strip() or None,
        "source_note_id": (source_note_id or "").strip() or None,
        "source_todo_id": (source_todo_id or "").strip() or None,
        "session_id": (session_id or "").strip() or None,
        "bundle_id": (bundle_id or "").strip() or None,
        "kind": (kind or "").strip() or None,
        "reported": [str(t)[:300] for t in (reported or []) if str(t or "").strip()][:_MAX_REPORTED] or None,
        # Set by bump_followup on the first follow-up; None while a request has never been chased.
        "original_question": None,
        "user_reply": None,
        "main_reply": None,
        "needs_reconfirm": False,
        "reconfirmed": False,   # a soft reconfirm fires at most ONCE; a later UNCLEAR then resolves declined
        "created_at": _now(),
        "updated_at": _now(),
    }
    items.append(entry)
    items = items[-_MAX_ENTRIES:]
    _save(path, items)
    return entry


def get_request(user_scope_id: Optional[str], request_id: str) -> Optional[dict]:
    if not request_id:
        return None
    for e in _load(_path(user_scope_id)):
        if isinstance(e, dict) and e.get("id") == request_id:
            return e
    return None


@store_lock("thinking_requests")
def update_request_status(user_scope_id: Optional[str], request_id: str, status: str) -> Optional[dict]:
    """Move a request to a new status. Returns the updated entry, or None if not found."""
    status = (status or "").strip().lower()
    if status not in STATUSES:
        return None
    path = _path(user_scope_id)
    items = _load(path)
    updated = None
    for e in items:
        if isinstance(e, dict) and e.get("id") == request_id:
            e["status"] = status
            e["updated_at"] = _now()
            updated = e
            break
    if updated is not None:
        _save(path, items)
    return updated


@store_lock("thinking_requests")
def record_reply(
    user_scope_id: Optional[str],
    request_id: str,
    user_reply: Optional[str] = None,
    main_reply: Optional[str] = None,
) -> Optional[dict]:
    """Capture the user's reply (and/or the main agent's own reply) on a request and move it to
    'replied' (awaiting classification by the next thinking run). Called twice per exchange: once at
    reply pickup with `user_reply`, once at end-of-turn with `main_reply`. Only the provided field(s)
    are written, so the second call never clobbers the first. Returns the updated entry or None."""
    path = _path(user_scope_id)
    items = _load(path)
    updated = None
    for e in items:
        if isinstance(e, dict) and e.get("id") == request_id:
            if user_reply is not None:
                e["user_reply"] = str(user_reply).strip()[:1000]
            if main_reply is not None:
                e["main_reply"] = str(main_reply).strip()[:1000]
            e["status"] = "replied"
            e["updated_at"] = _now()
            updated = e
            break
    if updated is not None:
        _save(path, items)
    return updated


@store_lock("thinking_requests")
def reopen_for_reconfirm(user_scope_id: Optional[str], request_id: str) -> Optional[dict]:
    """Re-open a 'replied' request whose outcome the classifier could not determine: back to 'asked'
    with needs_reconfirm=True, so the follow-up node asks ONE soft retrospective check-back. Marks
    `reconfirmed=True` so this happens at most once — if the reconfirm's answer is ALSO undecidable, the
    classifier resolves it (declined) instead of looping. `followups` is left untouched, so the existing
    follow-up cap still bounds it. Returns the updated entry or None."""
    path = _path(user_scope_id)
    items = _load(path)
    updated = None
    for e in items:
        if isinstance(e, dict) and e.get("id") == request_id:
            e["status"] = "asked"
            e["needs_reconfirm"] = True
            e["reconfirmed"] = True
            e["updated_at"] = _now()
            updated = e
            break
    if updated is not None:
        _save(path, items)
    return updated


@store_lock("thinking_requests")
def set_request_session(user_scope_id: Optional[str], request_id: str, session_id: Optional[str]) -> Optional[dict]:
    """Pin a request to the web session its question was delivered to (the anchor), so the nudge and a
    later follow-up re-use it instead of re-picking the 'latest' session. Returns the updated entry or None."""
    path = _path(user_scope_id)
    items = _load(path)
    updated = None
    for e in items:
        if isinstance(e, dict) and e.get("id") == request_id:
            e["session_id"] = (session_id or "").strip() or None
            e["updated_at"] = _now()
            updated = e
            break
    if updated is not None:
        _save(path, items)
    return updated


def list_requests(
    user_scope_id: Optional[str],
    status: Optional[str] = None,
    within_runs: Optional[int] = None,
    current_run_seq: Optional[int] = None,
) -> List[dict]:
    """List requests, newest first. Optionally filter by status, and by recency
    (within `within_runs` thinking runs of `current_run_seq`)."""
    items = [e for e in _load(_path(user_scope_id)) if isinstance(e, dict) and e.get("id")]
    if status:
        s = str(status).strip().lower()
        items = [e for e in items if (e.get("status") or "asked") == s]
    if within_runs is not None and current_run_seq is not None:
        items = [
            e for e in items
            if (int(current_run_seq) - int(e.get("run_seq") or 0)) < int(within_runs)
        ]
    return sorted(items, key=lambda e: (e.get("created_at") or ""), reverse=True)


@store_lock("thinking_requests")
def bump_followup(
    user_scope_id: Optional[str],
    request_id: str,
    new_question: Optional[str] = None,
    run_seq: Optional[int] = None,
    details: Optional[str] = None,
    proposed_action: Optional[str] = None,
) -> Optional[dict]:
    """Increment a request's follow-up counter and refresh its recency/text. Used when the run re-asks the
    SAME open (unanswered) question instead of creating a duplicate entry. Returns the updated entry or None.

    The ORIGINAL question is preserved on the first follow-up and never overwritten again. A follow-up is
    deliberately terse ("Soll ich das einrichten - ja oder nein?"), and it used to REPLACE the substantive
    question it was chasing, so after one round nothing in the record said what the topic had been. The
    main agent then picked up a reply to that terse line with nothing to talk about: live 2026-08-30, a
    user answered "Hey sry was ?" and got back a question about which message they meant, because the
    record held the reminder and not the subject.

    `details` and `proposed_action` only ever ENRICH: a follow-up that carries substance fills a gap the
    original left, and one that carries none must not blank what the original knew."""
    path = _path(user_scope_id)
    items = _load(path)
    updated = None
    for e in items:
        if isinstance(e, dict) and e.get("id") == request_id:
            e["followups"] = int(e.get("followups") or 0) + 1
            if new_question:
                # Keep the subject before the reminder replaces it - once, on the first follow-up.
                if not (e.get("original_question") or "").strip():
                    e["original_question"] = str(e.get("question") or "").strip()[:1000] or None
                e["question"] = str(new_question).strip()[:1000]
            if (details or "").strip():
                e["details"] = str(details).strip()[:4000]
            if (proposed_action or "").strip():
                e["proposed_action"] = str(proposed_action).strip()[:500]
            if run_seq is not None:
                e["run_seq"] = int(run_seq)
            e["status"] = "asked"
            # A re-ask delivery satisfies any pending soft reconfirm.
            e["needs_reconfirm"] = False
            e["updated_at"] = _now()
            updated = e
            break
    if updated is not None:
        _save(path, items)
    return updated


def get_open_proactive_request(
    user_scope_id: Optional[str],
    current_run_seq: int,
    within_runs: int = 6,
) -> Optional[dict]:
    """Most recent UNANSWERED, FREE proposal (status 'asked', kind question, a non-empty
    `proposed_action`, not linked to an automation note/todo), within the recent window. This is the
    open question the next run should FOLLOW UP on instead of proposing a new topic. Returns the entry
    or None.

    Only a PROPOSAL is followed up. A notice or an offer is never chased, and a get-to-know question
    is small talk: re-sending it is exactly the pestering a user stops answering. Measured before
    this rule: in one account all twelve newest questions sat at three unanswered follow-ups each,
    forty-eight messages that nobody had asked for."""
    recent = list_requests(user_scope_id, status="asked", within_runs=within_runs, current_run_seq=current_run_seq)
    for e in recent:  # newest first
        if request_kind(e.get("kind")) != KIND_QUESTION:
            continue
        if not (e.get("proposed_action") or "").strip():
            continue
        if not (e.get("source_note_id") or "").strip() and not (e.get("source_todo_id") or "").strip():
            return e
    return None


def recent_requests_prompt(
    user_scope_id: Optional[str],
    current_run_seq: int,
    within_runs: int = 6,
) -> str:
    """Prompt block listing the requests raised in the last `within_runs` runs and their status, so the
    agent does NOT re-ask, can follow up on confirmed ones, and treats declined ones like the declined
    list. Returns '' when there is nothing recent."""
    recent = list_requests(user_scope_id, within_runs=within_runs, current_run_seq=current_run_seq)
    if not recent:
        return ""
    lines = [
        "**Requests you already raised with the user recently — do NOT ask these again:**",
    ]
    for e in recent:
        st = e.get("status") or "asked"
        q = (e.get("question") or "").strip().replace("\n", " ")[:160]
        act = e.get("proposed_action")
        suffix = f" (action: {act})" if act else ""
        lines.append(f"- [{st}] \"{q}\"{suffix}")
    lines.append(
        "Rules: 'asked'/'confirmed' are still in flight — do not repeat them. 'replied' means the user "
        "already answered and it is awaiting classification — do not re-ask it. 'done' is finished — do "
        "not mention it again. 'declined' was refused — never re-propose it."
    )
    return "\n".join(lines)
