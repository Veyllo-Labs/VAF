# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A send the agent prepares on the person's own chat turn waits for that person.

Live incident: the person asked for a mail to be written in the web chat, the agent called
`send_mail`, and the mail left to a real external address in the same breath. Nothing
stopped it, by design of the pieces involved: `send_mail` declares `permission_level="write"`,
so the confirmation gate (which fires on "dangerous") never sees it, it is not in
`trust.RISKY_TOOLS` either, and the tool queues with `undo_seconds=0`, so there was not even
an undo window. The tool's own `confirm_high_risk` parameter is not a second opinion at all:
its refusal text tells the MODEL to call again with the flag set, so the model clears its own
gate.

WHAT THIS MODULE DECIDES, and nothing else: whether a given outward call is parked for the
person instead of dispatched. The parking itself, the approval and the discard live where the
send lane already lives, because the two lanes are genuinely different artifacts:

- MAIL freezes the message. `MailService.queue_send(hold=True)` builds the complete RFC822
  bytes, mints the Message-ID, writes the ledger row and parks the op as `held`. What the
  person approves is byte-for-byte what leaves, and `approve_draft` only flips the state. So
  the mail half is one argument, not a new store.
- A MESSENGER call cannot be frozen that way: there is no artifact until the bridge sends, a
  voice message is synthesized into a temporary file that is unlinked after the send, and the
  recipient is resolved at send time. So the CALL is parked (tool plus arguments) and
  re-dispatched through the same tool on approval, which keeps one send path per channel and
  keeps the tool's own file jail and identity handling. What CAN be frozen is the call's file:
  it is judged, opened and copied when the call is parked, with the caller's identity
  (`_file_to_keep`), and the approval sends that copy, whatever became of the original
  (vaf/core/channel_message_store.py keeps it, sealed, as long as the call may still be sent).
  A call whose file cannot be kept is neither parked nor sent (`HoldRefused`).

WHO IS HELD, measured rather than assumed. Only a call that can reach somebody other than the
person themselves is worth a click:

- `send_mail`, `reply_mail`, `forward_mail`: always. Every one of them takes a free recipient.
- `send_whatsapp` WITH `to_phone`: it is the only messenger tool with a free recipient, and
  with that argument it also bypasses the reply-window check, so it can reach any number.
- `send_whatsapp` without `to_phone`, `send_telegram`, `send_discord`: never. Their parameter
  schemas carry no recipient at all; the target is resolved inside the tool as the account
  owner's own endpoint. Parking one would hold a message addressed to the very person who
  would have to click Approve.
- `send_slack`: never, it has no send path (its `run` answers that Slack sending is not
  supported yet).
- `send_to_user` and the automation delivery lane: never. They do not go through these tools
  at all; `send_to_main_messenger` dispatches to the low-level senders.

WHEN, and this is a POSITIVE test on purpose. The hold applies when the turn's chat source is
the web UI, which is the one surface that has a card to decide on. A negative test ("hold
unless this looks like a background run") would park what the workflow engine sends, because
the engine dispatches through the same tool funnel with no chat source and nobody watching -
its send steps would wait for a click that never comes. Voice calls are a named boundary for
the same reason: `voice_call` is a person, but not a person looking at the card.

AND WHEN ANOTHER AGENT ASKED. A turn the agent of the user's Veyllo App wrote (the turn
binding's `asked_by_agent`, vaf/core/agent_origin.py) holds every call that can reach a third
party too, whatever its chat source, and whatever `outward_send_hold` says: that switch is the
person's trust in their own word, and such a request may carry text its agent read elsewhere.
The card waits in the web UI's chat of that request, and the same draft goes to the phone
that asked as a confirmation card (vaf/core/app_link/confirmations.py, kind ``send``) showing
every recipient, the subject, the attachment names and the whole text. Two places decide one
draft, and one decision wins through the store's own claim: a Send or Discard in the web UI
settles the card, a Yes on the phone goes through `send_draft` like a click. The phone never
sends a draft that changed after its card went out (`draft_digest`): an edit in the web UI
settles the card instead. No answer on the phone in ten minutes leaves the draft waiting in
the web UI; a No discards it.

HOW A RECIPIENT IS SHOWN on every surface that decides a draft (the web UI's card through
the rows' ``to_shown``, ``cc_shown``, ``bcc_shown`` and ``name_shown``, the phone's card,
`vaf outbox list`; vaf/core/shown_text.py): the address or number first and whole, the name
after it and cut at 40 characters with its ``@`` marked, because the name is free text that
whoever wrote the To line chose (``"boss@firma.de (Boss)" <x@evil.test>`` is a mail to
x@evil.test). Every character of an address outside plain ASCII is marked as
``\u27e8U+XXXX\u27e9``, with the per-label punycode of a domain outside ASCII beside it in
square brackets, never through the ``idna`` codec (its nameprep folds a full-width letter to
ASCII, which is the silent normalisation a look-alike needs). Two such sends never become a
draft at all. A mail to an address no mail server can take is refused in
`MailService.queue_send` (a domain strict IDNA2008 refuses, or a local part outside ASCII
while the account's server has said it lacks SMTPUTF8), so it never waits for a click that
could only fail; every other address outside ASCII is delivered and marked. A WhatsApp
number holding anything but digits, a leading ``+`` and the separators is refused before it
is parked (`park_refusal`) and in the tool: measured, the bridge keeps every character whose
``isdigit()`` is true, so an Arabic-Indic digit lands in the JID, and ``... ext 99`` dials
another number than the one read.

Front Office answers need no exclusion here: a Front Office turn is restricted to its own
allow-list, its mail answer goes through `queue_send` in the runner rather than a tool, and
`send_whatsapp` refuses any recipient but the owner in that mode.

THE TURN ENDS AT THE DRAFT. Once a round of tool calls parked a draft, the chat turn stops
right there (`Agent.chat_step`, after every result of that round is in the history): no
further model call and no "your draft is ready" sentence, because the card IS the answer. What
happens next is the person's word, and each word is ONE function here, so the card's route and
the terminal cannot disagree about what a click does:

- SEND (`send_draft`) delivers through the lane's own path and, once no draft of that chat is
  still waiting, queues a wake turn for the chat (`task_queue.enqueue_wake_turn`, kind
  `draft`), so the agent carries on where it stopped. The turn is deliberately NOT held open
  for the click: one chat worker serves every chat by default (`parallel_main_workers=1`), so
  a turn waiting on a person would hold up every other chat, every channel message and every
  automation for as long as the person reads - the confirmation gate does exactly that and
  needs a five-minute timeout for it. Ending the turn and waking the chat blocks nothing and
  needs no timeout.
- DISCARD (`discard_draft`) ends it. Nothing is queued. Deleting the chat discards what still
  waits in it (`discard_chat_drafts`): its card is the only place in the web UI that shows a
  parked call. Archiving the chat keeps them, and the hourly cleanup of old thinking chats
  leaves a chat with an open draft alone (`open_chat_drafts`).
- EDIT (`revise_draft`) changes the words first, in the stored draft itself: a mail is edited
  inside its frozen bytes (`MailService.revise_draft`), a parked call gets new arguments.

A newer draft from the same chat to the same person on the same channel REPLACES one that is
still waiting (`replace_older_drafts`): asked to change a draft in words, the agent writes a
new one, and two cards for one message is one card too many.

The agent learns what became of a draft it wrote from its own history. Every draft its history
created and no later message reports is looked up at the start of the chat's next turn and
written in as one `[Context:` note (`decision_notes`), so a discard, a replacement and a send
made from the terminal (whose process has no queue to wake anything in) all reach it once. It
can also ASK: the `list_drafts` tool reads this ledger (`chat_drafts`, `draft_rows`,
`status_line`) and answers in the words `decision_notes` recognises.
"""
from __future__ import annotations

import io
import json
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# The states a draft can be SENT from: it is waiting, or its last attempt answered and the
# message did not leave. `sent` and `discarded` have left the person's hands.
_SENDABLE: Tuple[str, ...] = ("held", "failed")
# What the person still owns, which is one state more: a send interrupted mid-flight may or
# may not have arrived, so it is theirs to look at and drop, but never to repeat with one
# click. A messenger send carries no idempotency key, so nobody can make that call for them.
_ACTIONABLE: Tuple[str, ...] = _SENDABLE + ("ambiguous",)
# What a chat still has open: the person's to decide, or on its way right now (`sending`: a
# parked call being re-dispatched, a released mail the outbox has not delivered yet).
_OPEN: Tuple[str, ...] = _ACTIONABLE + ("sending",)
# How long a draft on its way counts as "a send in flight" for the wake: the lease after which
# a parked call stuck in `sending` becomes `ambiguous` (`reclaim_stranded_held_sends`). A mail
# the outbox has not managed to deliver for longer than that must not hold back every later
# wake of its chat.
_IN_FLIGHT_SECONDS = 300.0

# The one chat source with a place to decide. See the module docstring for why this is a
# positive test and not an exclusion list.
HOLD_SOURCES = ("web",)

# The mail tools, all of which funnel into MailService.queue_send.
MAIL_HOLD_TOOLS = ("send_mail", "reply_mail", "forward_mail")
# Every tool this module can park, and so every tool whose `agent_request = "hold"` holds.
THIRD_PARTY_SEND_TOOLS = MAIL_HOLD_TOOLS + ("send_whatsapp",)
#: The parked-call tools that send the kept copy they are handed (`_held_file`). A call of any
#: other with a ``file_path`` is refused: it would send what lies at the path by then.
KEPT_FILE_TOOLS = ("send_whatsapp",)

CONFIG_KEY = "outward_send_hold"

#: Every parked call's result starts with this. It is the contract between the tools and the
#: chat lane: a result that begins with it means a draft is waiting, which is what tells the
#: browser to show the card. A marker beats parsing an id back out of a sentence, and it works
#: for both lanes, whose ids live in different stores.
HELD_PREFIX = "NOT SENT YET."

#: The two lanes a draft lives in, and so the first half of its ref: `mail:12` is op 12 of the
#: mail outbox, `call:7` row 7 of the parked calls. The two number independently, which is why
#: a bare id is never enough.
DRAFT_KINDS = ("mail", "call")

#: The assistant message a turn ends with when it stopped at a draft. It is what the history
#: and the session file hold for that turn, and the browser shows nothing for it: the card is
#: the answer. A fixed sentence on purpose - the browser hides exactly this text, never a
#: prefix, so a real answer can never be mistaken for it - and plain words, because the
#: sentence is matched whole and must not look like any of the engine's markers.
TURN_ENDS_AT_DRAFT = "Draft waiting for the user's decision; the turn ended here."

#: The first line of the wake turn a sent draft queues. The browser draws that turn as a wake
#: row by this prefix after a reload, when the kind is gone (as for the timer and process
#: lanes).
DRAFT_WAKE_PREFIX = "✉ Draft sent:"

# Where the history says a draft was created, and where it says what became of it. The second
# shape is written by this module only (`decision_notes`, the wake text), so a draft is
# reported to the agent once. NAMED BOUNDARY: a draft parked before results named their ref
# ("... waiting as a draft ... (draft 348)") is not matched, so no note reports it. Measured
# when the lookup was added: 2 such drafts, both in 1 of 31 stored chats. The agent reads
# their fate with `list_drafts` (a bare number looks in both lanes) instead of a second
# parser for a format nothing writes any more.
_CREATED_RE = re.compile(r"NOT SENT YET\. Draft (mail|call):(\d+)")
_DECIDED_RE = re.compile(r"Draft (mail|call):(\d+) was (?:SENT|DISCARDED|REPLACED)")


def draft_ref(kind: str, entry_id: Any) -> str:
    """`mail:12` / `call:7`: one draft, whichever lane it lives in."""
    return f"{kind}:{int(entry_id)}"


def parse_ref(ref: str) -> Optional[Tuple[str, int]]:
    """(kind, id) of a ref, or None for anything that is not one."""
    kind, _, num = str(ref or "").partition(":")
    if kind not in DRAFT_KINDS or not num.isdigit():
        return None
    return kind, int(num)


def lane_of(tool_name: str) -> str:
    """Which lane a holdable tool parks in: the mail tools build a draft in the mail outbox,
    everything else is a parked call."""
    return "mail" if (tool_name or "").strip() in MAIL_HOLD_TOOLS else "call"


def created_refs(text: str) -> List[str]:
    """The drafts a tool result says it parked, in order."""
    return [f"{k}:{i}" for k, i in _CREATED_RE.findall(str(text or ""))]


def _config_get(config_get: Optional[Callable[[str, Any], Any]], key: str, default: Any) -> Any:
    if callable(config_get):
        try:
            return config_get(key, default)
        except Exception:
            return default
    try:
        from vaf.core.config import Config
        return Config.get(key, default)
    except Exception:
        return default


def whatsapp_recipient(args: Optional[Dict[str, Any]] = None) -> str:
    """The number a `send_whatsapp` call is addressed to, "" for the account owner's own.

    The ONE reading of it: the tool takes `to_phone` and its older name `phone_number`, and
    the dispatcher does not strip arguments outside the schema, so a hold that read only
    `to_phone` let the same message to a stranger leave under the other name."""
    a = args or {}
    return str(a.get("to_phone") or a.get("phone_number") or "").strip()


def reaches_a_third_party(tool_name: str, args: Optional[Dict[str, Any]] = None) -> bool:
    """True when this call can put a message in front of somebody other than the person.

    The measurement behind the messenger half: `send_telegram` and `send_discord` have no
    recipient parameter, so they can only reach the account owner's own endpoint, and holding
    one would park a message addressed to the person clicking Approve.
    """
    name = (tool_name or "").strip()
    if name in MAIL_HOLD_TOOLS:
        return True
    if name == "send_whatsapp":
        return bool(whatsapp_recipient(args))
    return False


def holds_outward_send(tool_name: str, args: Optional[Dict[str, Any]] = None, *,
                       source: Optional[str] = None, unattended: bool = False,
                       asked_by_agent: bool = False,
                       config_get: Optional[Callable[[str, Any], Any]] = None) -> bool:
    """Should this call be parked for the person instead of sent?

    A turn another agent asked for (``asked_by_agent``) holds every call that can reach a third
    party, on any source and whatever the switch says (module docstring).

    Four conditions, all of them necessary: the turn belongs to a surface that can show the
    decision, somebody is actually there for it, the call can reach a third party, and the
    person has not switched the hold off.

    `unattended` is the second one, and it exists because the web source alone is not enough:
    a timer the person set in the web UI fires later, on a clock, with that same source and
    nobody at the screen. The person asked for that message to go out at that time, so it goes
    out - the hold is for what the agent prepares while they are sitting there, not for the
    work they scheduled. The runner marks such a turn; automations and workflows carry no chat
    source, except a run a room message started, which is bound as a room turn and marked
    unattended the same way.
    """
    if asked_by_agent:
        return reaches_a_third_party(tool_name, args)
    if unattended:
        return False
    if str(source or "").strip().lower() not in HOLD_SOURCES:
        return False
    if not reaches_a_third_party(tool_name, args):
        return False
    return bool(_config_get(config_get, CONFIG_KEY, True))


def preview_of(tool_name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """What the person reads before deciding: recipient, subject and body, per tool."""
    a = args or {}
    name = (tool_name or "").strip()
    if name == "send_whatsapp":
        extra = []
        if str(a.get("voice_lang") or "").strip():
            extra.append("voice message")
        if str(a.get("file_path") or "").strip():
            extra.append("attachment")
        return {
            "recipient": whatsapp_recipient(a),
            "subject": ", ".join(extra),
            "body": str(a.get("message") or ""),
        }
    return {
        "recipient": str(a.get("to") or a.get("to_phone") or ""),
        "subject": str(a.get("subject") or ""),
        "body": str(a.get("body") or a.get("message") or ""),
    }


def held_result(tool_name: str, args: Optional[Dict[str, Any]] = None, *,
                entry_id: Optional[int] = None) -> str:
    """The tool result a parked call returns to the model.

    Deliberately says NOTHING that reads as a delivery. The automation lane counts a delivery
    by looking for the literal phrase "sent to the user via" in a send tool's result, and the
    Front Office lane records "the agent asked the owner" for any send result that is not an
    error, so a parked call must not be phrased like a send. It is also not an error: the
    model did its work, the person simply decides.

    It opens with the draft's ref (`Draft mail:12`), which is how the chat finds the card's
    place under the turn that wrote it and how `decision_notes` finds the draft again.
    """
    p = preview_of(tool_name, args)
    who = p["recipient"] or "the recipient"
    head = (f"{HELD_PREFIX} Draft {draft_ref(lane_of(tool_name), entry_id)} holds the message "
            f"to {who}." if entry_id is not None
            else f"{HELD_PREFIX} The message to {who} is a draft.")
    return (
        f"{head} It waits for the user to send, edit or discard it. Your turn ends here and "
        "you will be told what they decided; do NOT claim it was sent, and do not call the "
        "tool again for the same message."
    )


def storable_args(args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The part of a call that can be written down and replayed.

    The dispatcher injects live objects into a chat call: `_agent` rides along on every send
    tool so `send_whatsapp` can see whether the turn is a Front Office one. Storing that is
    impossible (it is not JSON) and wrong (the approval is the person's own act, not a Front
    Office turn), so underscore keys and anything unserializable are dropped here rather than
    at the caller. Measured: without this, parking raised, the guard failed open, and the
    message went out - a hold that silently does not hold.
    """
    out: Dict[str, Any] = {}
    for key, value in (args or {}).items():
        if str(key).startswith("_"):
            continue
        try:
            json.dumps(value)
        except Exception:
            continue
        out[str(key)] = value
    return out


def park_refusal(tool_name: str, args: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Why a messenger call must not even be parked, or None. A `send_whatsapp` number that
    is not plain digits (`shown_text.phone_digits`) would be carded as one number and dialled
    as another, so the call is answered at once with the number as shown and nothing is
    parked; the tool refuses it the same way in every other lane."""
    if str(tool_name or "").strip() != "send_whatsapp":
        return None
    raw = whatsapp_recipient(args)
    from vaf.core.shown_text import phone_digits, phone_number
    if not raw or phone_digits(raw) is not None:
        return None
    return (f"'send_whatsapp' did NOT run: the number {phone_number(raw)} has characters other "
            "than the digits 0-9, a leading '+' and the separators space - . / ( ) (digits of "
            "other scripts, letters and extensions count as other characters). Nothing was sent "
            "or parked. Call it again with the number in E.164 form, for example +491761234567.")


class HoldRefused(Exception):
    """A call that is neither parked nor sent; the text is the tool's answer."""

    def __init__(self, tool_name: str, reason: str):
        super().__init__(f"'{tool_name}' did NOT run: {reason.rstrip(' .')}. "
                         "Nothing was sent or parked.")


#: What a Send answers when the draft names a file and VAF holds no copy of it.
FILE_NOT_AVAILABLE = ("The file of this draft is no longer available. "
                      "Ask the agent for the draft again.")


def file_named_by(args: Any) -> str:
    """The path of the file a parkable call would send, "" for none (`send_whatsapp`)."""
    return str((args or {}).get("file_path") or "").strip() if isinstance(args, dict) else ""


def _file_to_keep(tool_name: str, path: str, user_scope_id: Optional[str],
                  user_role: Optional[str]) -> Tuple[str, bytes]:
    """Name and bytes of a call's file, judged and opened as the tool would for this caller."""
    from vaf.core.office_package import read_at_most
    from vaf.core.outgoing_file import OutgoingFile
    from vaf.core.whatsapp_send import DOCUMENT_LIMIT
    from vaf.tools.filesystem import outgoing_allowed, user_jail
    with user_jail(user_scope_id, user_role, mode="write"):      # the tool's `file_access`
        file, _path, refusal = outgoing_allowed(path)
    if refusal:
        raise HoldRefused(tool_name, refusal)
    if not file:
        raise HoldRefused(tool_name, f"File not found or not a file: {path}")
    with file:
        data = read_at_most(file.from_start(), DOCUMENT_LIMIT)
    refusal = OutgoingFile(io.BytesIO(data), file.name).refusal_for("whatsapp")
    if refusal:
        raise HoldRefused(tool_name, refusal)
    return file.name, data


def park_messenger_call(tool_name: str, args: Dict[str, Any], *,
                        username: str, user_scope_id: Optional[str],
                        session_id: str = "", user_role: Optional[str] = None) -> int:
    """Park a messenger call and return its id. Identity is the caller's own.

    The NAME is resolved here, once, the way the dispatcher resolves it for every tool call
    (`resolve_caller_username`), because the row is found again by it: the store keys a parked
    call on the name, and the surfaces that list it ask under the name the person is signed in
    as. A turn's `_current_username` is None on the normal path for a session that stores no
    username, and parking such a row under "" would put it where nothing looks for it - not
    sent, not listed, not discardable, which is the one outcome this module exists to prevent.
    `allow_lookup` is on because a park happens once per held message, not once per dispatch,
    so the round trip that resolves a tenant's real account name is affordable exactly here.

    A call that names a file is parked together with a copy of it, read with the caller's
    ``user_scope_id`` and ``user_role``. Whatever goes wrong with such a call raises
    `HoldRefused`: the caller answers with its text and sends nothing."""
    path = file_named_by(args)
    try:
        return _park(tool_name, args, path, username, user_scope_id, session_id, user_role)
    except HoldRefused:
        raise
    except Exception as exc:
        if not path:
            raise
        from vaf.core.path_jail import describe_error
        raise HoldRefused(tool_name, f"the draft could not be saved: {describe_error(exc)}") from exc


def _park(tool_name: str, args: Dict[str, Any], path: str, username: str,
          user_scope_id: Optional[str], session_id: str, user_role: Optional[str]) -> int:
    from vaf.core import channel_message_store as store
    from vaf.core.config import resolve_caller_username

    username = resolve_caller_username(username, user_scope_id, allow_lookup=True)
    name, data = "", None
    if path:
        if (tool_name or "").strip() not in KEPT_FILE_TOOLS:
            raise HoldRefused(tool_name, "a draft of this tool cannot keep a file")
        name, data = _file_to_keep(tool_name, path, user_scope_id, user_role)
    p = preview_of(tool_name, args)
    channel = "whatsapp" if (tool_name or "").strip() == "send_whatsapp" else (tool_name or "")
    try:
        return store.park_held_send(
            username, channel, tool_name,
            json.dumps(storable_args(args), ensure_ascii=False),
            user_scope_id=user_scope_id, chat_id="", recipient=p["recipient"],
            preview=p["body"], session_id=session_id or "", file_name=name, file_data=data,
        )
    except store.HeldFilesFull:
        raise HoldRefused(tool_name, (
            f"the files of the drafts waiting for the user would take more than "
            f"{store.HELD_FILES_LIMIT // 1024 // 1024} MiB together. The user can send or discard "
            "one of them")) from None


def _epoch(value: Any) -> float:
    """Seconds since the epoch from either clock in play. The parked calls stamp a float; the
    mail outbox stamps an ISO string (`vaf/mail/store._now`). One listing sorts both, so the
    conversion happens here rather than in a caller that would get it right only for its own
    half."""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        from datetime import datetime
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        try:
            return float(text)
        except Exception:
            return 0.0


def _call_attachments(row: Dict[str, Any]) -> List[str]:
    """The file a parked messenger call would send, by name, for the row: the name of the kept
    copy, or of the path in a call without one. Never the path, which is the caller's own
    directory and not the reader's business."""
    if row.get("file_name"):
        return [str(row["file_name"])]
    try:
        path = file_named_by(json.loads(str(row.get("args") or "{}")))
    except Exception:
        return []
    if not path:
        return []
    import os
    return [os.path.basename(path.rstrip("/\\")) or path]


def _call_row(r: Dict[str, Any]) -> Dict[str, Any]:
    """One parked call in the listing's row shape."""
    kind, eid = "call", int(r["id"])
    return {
        "kind": kind, "id": eid, "ref": draft_ref(kind, eid), "channel": r.get("channel") or "",
        "tool": r.get("tool") or "", "recipient": r.get("recipient") or "",
        "cc": "", "bcc": "", "attachments": _call_attachments(r),
        "subject": "", "preview": r.get("preview") or "",
        "created_ts": float(r.get("created_ts") or 0.0),
        "decided_ts": float(r.get("decided_ts") or 0.0),
        "session_id": r.get("session_id") or "",
        "state": str(r.get("state") or "held"), "error": str(r.get("error") or ""),
        "edited": bool(r.get("edited")), "replaced_by": str(r.get("replaced_by") or ""),
    }


def _mail_row(d: Dict[str, Any]) -> Dict[str, Any]:
    """One mail draft in the listing's row shape.

    Every address and every file, because what the person approves is what leaves: a card
    that showed the To line alone let a Bcc or a document go out unseen. The state is the
    draft's own (`MailService.draft_state`): a send that did not leave comes back to the card
    with its reason, one that may have left comes back without a Send button."""
    kind, eid = "mail", int(d.get("op_id") or 0)
    return {
        "kind": kind, "id": eid, "ref": draft_ref(kind, eid), "channel": "mail",
        "tool": "send_mail", "recipient": str(d.get("to") or ""),
        "cc": str(d.get("cc") or ""), "bcc": str(d.get("bcc") or ""),
        "attachments": [str(a) for a in (d.get("attachments") or []) if str(a)],
        "subject": str(d.get("subject") or ""), "preview": str(d.get("body") or ""),
        "created_ts": _epoch(d.get("created_at")),
        "decided_ts": _epoch(d.get("decided_at")),
        "session_id": str(d.get("chat_session_id") or ""),
        "state": str(d.get("state") or "held"), "error": str(d.get("error") or ""),
        "edited": bool(d.get("edited")), "replaced_by": str(d.get("replaced_by") or ""),
    }


def _mail_service(user_scope_id: Optional[str]):
    """The caller's own mail service, or None when this identity has no mail lane at all.

    None rather than an exception for the two cases that MEAN "no mail here": a scope the
    fail-closed constructor refuses, and an install whose mail module is not importable. Not
    for anything else. `MailStore` creates its file on construction, so a missing store is not
    an error at all - it answers with an empty outbox - and a broad `except` could only ever
    turn a real failure (a permission error, a corrupt database) into "no mail account", which
    is the one answer that sends the person looking in the wrong place. Those propagate.
    """
    scope = str(user_scope_id or "").strip()
    if not scope:
        return None
    try:
        from vaf.mail.service import MailService
    except ImportError:
        return None
    try:
        return MailService(scope)
    except ValueError:
        return None


def _close_quietly(svc: Any) -> None:
    """Close the mail store's thread-local connection. The verbs run on whatever thread the
    route or the CLI hands them, and that thread must not keep a handle to somebody's mail.db.
    Housekeeping, so it never replaces the verb's answer."""
    try:
        svc.store.close()
    except Exception:
        pass


def recipient_name(channel: str, recipient: str, username: str,
                   user_scope_id: Optional[str] = None) -> str:
    """The name the person knows the recipient by, or "" when nobody is on record.

    The contact book first (`contacts_store`, the person's own book), then the display name a
    mail address carries ("Anna Berg <anna@example.com>"). Only the FIRST address of a mail is
    named: the card says who it goes to, and the full list is right under the name. Fail-open
    to "": a name is a convenience, the address is always shown."""
    raw = str(recipient or "").strip()
    if not raw:
        return ""
    try:
        from vaf.core import contacts_store
        if channel == "whatsapp":
            return (contacts_store.get_contact_name_by_phone(raw, username, user_scope_id) or "").strip()
        if channel == "mail":
            # The parse the envelope is built from (`recipient_pairs`): an entry the send
            # drops ("Boss <boss@localhost>") must not lend its name, or its contact, to the
            # first address the mail really reaches.
            from vaf.mail.addressing import recipient_pairs
            pairs = recipient_pairs(raw)
            if not pairs:
                return ""
            display, addr = pairs[0]
            hit = contacts_store.find_contact_by_channel("email", addr, username, user_scope_id)
            name = str((hit or {}).get("name") or "").strip()
            return name or str(display or "").strip()
    except Exception:
        return ""
    return ""


def shown_recipient_fields(row: Dict[str, Any]) -> Dict[str, str]:
    """How a decision surface shows a row's recipients (vaf/core/shown_text.py, "HOW A
    RECIPIENT IS SHOWN"): ``to_shown`` the addresses or the number, marked and whole;
    ``cc_shown``/``bcc_shown`` every address first with its name; ``name_shown`` the name the
    person knows the recipient by, cut and with its ``@`` marked, "" when there is none or it
    only repeats the address. The raw fields stay as they are, and `draft_digest` reads only
    those."""
    from vaf.core import shown_text
    channel = str(row.get("channel") or "")
    recipient = str(row.get("recipient") or "").strip()
    name = str(row.get("recipient_name") or "").strip()
    out = {"to_shown": "", "cc_shown": "", "bcc_shown": "", "name_shown": ""}
    if channel == "mail":
        pairs = shown_text.mail_recipients(recipient)
        out["to_shown"] = ", ".join(addr for addr, _ in pairs)
        for key in ("cc", "bcc"):
            out[f"{key}_shown"] = shown_text.recipients_line(
                shown_text.mail_recipients(row.get(key)))
        from vaf.mail.addressing import recipient_pairs
        first = recipient_pairs(recipient)
        repeats = name == recipient or bool(first and name == first[0][1])
    else:
        out["to_shown"] = (shown_text.phone_number(recipient) if channel == "whatsapp"
                           else "".join(shown_text.shown_tokens(recipient)))
        repeats = name == recipient
    if name and not repeats:
        out["name_shown"] = shown_text.person_name(name)
    return {key: str(value) for key, value in out.items()}


def _with_names(rows: List[Dict[str, Any]], username: str,
                user_scope_id: Optional[str]) -> List[Dict[str, Any]]:
    seen: Dict[Tuple[str, str], str] = {}
    for r in rows:
        key = (str(r.get("channel") or ""), str(r.get("recipient") or ""))
        if key not in seen:
            seen[key] = recipient_name(key[0], key[1], username, user_scope_id)
        r["recipient_name"] = seen[key]
        r.update(shown_recipient_fields(r))
    return rows


def pending(username: str, user_scope_id: Optional[str] = None, *,
            limit: int = 50, session_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Everything waiting for this person's word, newest first, in one row shape.

    Two sources, one shape, the way `vaf.core.inbox` unifies its five: the mail outbox's held
    drafts and the parked messenger calls. `kind` says which lane an id belongs to, because
    approving is a different act in each: a mail draft is already an artifact and only has to
    be released, a parked call has to be dispatched. `ref` is the two together.

    `session_id` narrows the list to ONE conversation: a message being written in one chat
    must never appear in another, and the person switching chats mid-draft is the ordinary
    case, not the exception. A draft that belongs to no chat (a Front Office answer, a draft
    from before this existed) is then left out on purpose: its home is the inbox and the mail
    window, not somebody's conversation.

    A call whose last attempt FAILED is listed too, with the reason on it: it is still the
    person's to send or drop, and a draft that is only reachable while everything works is not
    a guard. So is one left AMBIGUOUS by a worker that died mid-send, which can only be
    dropped. Reading the list is also where such a row is parked
    (`reclaim_stranded_held_sends`), because this is the one call every surface makes first.
    """
    want = str(session_id or "").strip()
    rows: List[Dict[str, Any]] = []
    try:
        from vaf.core import channel_message_store as store
        store.reclaim_stranded_held_sends(username, user_scope_id)
        for state in _ACTIONABLE:
            for r in store.held_sends(username, user_scope_id, state=state, limit=limit,
                                      session_id=want or None):
                rows.append(_call_row(r))
    except Exception:
        pass
    try:
        # NAMED BOUNDARY: no scope, no mail half, and no fallback to the admin scope here. The
        # mail lane is fail-closed by contract (`MailService` refuses an empty scope, EMAIL_CLIENT
        # "Scoping rule"), so a held mail exists only under a real scope, and every caller of
        # this listing carries one: the route binds the signed-in user's scope or the local
        # admin's (`caller.request_account`), the CLI binds the configured admin scope
        # (`resolve_owner_identity`) and is scopeless only when the config names none, in which
        # case no MailService could have parked a draft for anybody. The parked-call half
        # answers a None scope with the admin's store because that store keys on it that way.
        if user_scope_id:
            from vaf.mail.service import MailService
            svc = MailService(user_scope_id)
            try:
                drafts = svc.list_drafts()
            finally:
                # Guarded on its own: this whole half is fail-open, so a close that raised
                # would take the drafts down with it, which is the silence the listing exists
                # to remove.
                _close_quietly(svc)
            for d in drafts:
                if want and str(d.get("chat_session_id") or "") != want:
                    continue
                rows.append(_mail_row(d))
    except Exception:
        pass
    rows.sort(key=lambda r: r.get("created_ts") or 0.0, reverse=True)
    return _with_names(rows[: max(1, int(limit))], username, user_scope_id)


def chat_drafts(username: str, user_scope_id: Optional[str], session_id: str, *,
                limit: int = 50, strict: bool = False) -> List[Dict[str, Any]]:
    """The drafts ONE chat produced, newest first, in `pending`'s row shape: EVERY one that
    still waits or is on its way, plus the newest `limit` decided ones.

    What the card in the conversation reads. A draft stays on screen after the decision, as
    the record of what became of it (sent, discarded, replaced), in the turn that wrote it,
    and that record is bounded; what still waits is not, or a long chat's oldest open draft
    would wait where nothing lists it (and `wake_after_send` would not see it waiting).
    `pending` answers only what still waits, which is what the terminal and the inbox want.
    A chat with no id has no drafts. A store that cannot be read adds none; ``strict`` raises
    its error instead, for a caller that acts on "there is none"."""
    sid = str(session_id or "").strip()
    if not sid:
        return []
    rows: List[Dict[str, Any]] = []
    try:
        from vaf.core import channel_message_store as store
        store.reclaim_stranded_held_sends(username, user_scope_id)
        rows.extend(_call_row(r) for r in store.held_sends(
            username, user_scope_id, state="", limit=limit, session_id=sid))
        for state in _OPEN:
            rows.extend(_call_row(r) for r in store.held_sends(
                username, user_scope_id, state=state, limit=None, session_id=sid))
    except Exception:
        if strict:
            raise
    try:
        if user_scope_id:
            from vaf.mail.service import MailService
            svc = MailService(user_scope_id)
            try:
                drafts = svc.list_chat_drafts(sid, limit=limit)
            finally:
                _close_quietly(svc)
            rows.extend(_mail_row(d) for d in drafts)
    except Exception:
        if strict:
            raise
    unique: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        unique.setdefault(str(r.get("ref") or ""), r)
    ordered = sorted(unique.values(), key=lambda r: r.get("created_ts") or 0.0, reverse=True)
    open_rows = [r for r in ordered if r.get("state") in _OPEN]
    decided = [r for r in ordered if r.get("state") not in _OPEN][: max(1, int(limit))]
    kept = {id(r) for r in open_rows + decided}
    return _with_names([r for r in ordered if id(r) in kept], username, user_scope_id)


def resolve_tool(tool_name: str) -> Optional[Any]:
    """One instance of a parkable send tool, for a caller that has no Agent.

    The approval surfaces (an HTTP route, the CLI) must not build an Agent to send one
    message: that loads every tool, the MCP servers and the prompt manager. Only the tools
    this module can park are resolvable, so the lookup cannot become a general back door into
    tool dispatch from a route.
    """
    name = (tool_name or "").strip()
    if name != "send_whatsapp":
        return None
    try:
        import importlib
        import inspect

        from vaf.tools.base import BaseTool
        mod = importlib.import_module(f"vaf.tools.{name}")
        for _, obj in inspect.getmembers(mod, inspect.isclass):
            if issubclass(obj, BaseTool) and obj is not BaseTool and getattr(obj, "name", "") == name:
                return obj()
    except Exception:
        return None
    return None


# What a delivered message looks like is the TOOL's declaration (`delivery_markers`, on
# `SendWhatsAppTool`), read the SAFE way round: a draft is used up only by a result the tool
# says is a delivery, and anything else keeps it waiting with the text on it. The two
# mistakes are not equal - a draft kept costs one more click, a draft consumed loses the
# message - and the first shape of this test made the expensive one: it looked for failure
# prose ("failed", "error", ...) and `send_whatsapp` has six returns that match none of it
# ("WhatsApp bridge is not running.", "WhatsApp could not deliver the message: ...", "No
# delivery confirmation ...", "Message was blocked ...", "Access denied: outside your own
# data", "[TOOL BLOCKED] ..."), so a bridge that was down reported success and ate the draft.
# The third outcome is the one between: the bridge did not confirm in time, or the send was
# stopped or ran out of time here. The message may have left, so the draft is `ambiguous` -
# a second click could deliver it twice, and nobody may make that call for the person.
def delivery_outcome(tool, result) -> str:
    """"sent", "unconfirmed" or "failed": what a re-sent call's result says became of the
    message. A tool without `delivery_markers`, or words it did not declare: "failed"."""
    from vaf.core.bounded_run import is_abort_sentinel
    if is_abort_sentinel(result):
        return "unconfirmed"
    markers = getattr(tool, "delivery_markers", None) or {}
    head = str(result or "").strip().lower()
    for outcome in ("sent", "unconfirmed"):
        prefixes = tuple(str(m).lower() for m in (markers.get(outcome) or ()))
        if prefixes and head.startswith(prefixes):
            return outcome
    return "failed"


def approve_call(entry_id: int, *, username: str, user_scope_id: Optional[str],
                 user_role: str, tools: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Send a parked call now: {"ok": bool, "result": str}.

    The call is re-dispatched through its own tool, with the identity of whoever approves
    resolved here and never read back from the parked row. Two reasons, both security: a tool
    declaring `file_access` installs its jail from `user_scope_id` and `user_role`, so a stale
    pair would either open the wrong jail or none at all, and an approval must not carry a
    privilege the approving session does not have.

    The row is CLAIMED (held -> sending) before the call runs, the way the mail outbox claims
    an op, so two clicks cannot send the same draft twice. A send that fails puts the draft
    back with the error on it: a bridge that is down must not consume the draft. A draft whose
    last attempt FAILED is claimable again, because the tool answered and the message did not
    leave. One left AMBIGUOUS is not: the bridge did not confirm in time, the send was stopped
    or ran out of time, or the worker died between the bridge and the bookkeeping - so a
    second attempt could be a second delivery, and nobody may make that choice on the
    person's behalf. They see it with the reason and drop it, or ask the agent again.

    The call runs BOUNDED (`run_tool_bounded`, the tool's own budget), so an approval cannot
    hang the request that made it. A call with a file sends the copy that was kept when it was
    parked, never what lies at the path now; without that copy nothing is sent and the draft
    says so (`FILE_NOT_AVAILABLE`). What fails between the claim and the tool leaves the draft
    as it was before the Send. What the tool answered is kept with the row: a second
    Send of a draft that already left - another tab, a retried request - answers that, and
    sends nothing.
    """
    from vaf.core import channel_message_store as store

    row = store.held_send(entry_id, username, user_scope_id)
    was = str((row or {}).get("state") or "")
    if was == "sent":
        # `repeat`: a racing second click that got here after the first one settled must not
        # queue a second wake (send_draft passes it on).
        return {"ok": True, "result": str(row.get("result") or "") or "Already sent.",
                "state": "sent", "repeat": True}
    if was == "ambiguous":
        return {"ok": False, "result": (
            "The last attempt was interrupted and this message may already have been sent. "
            "Check the conversation: drop the draft if it arrived, and ask for it again if it "
            "did not.")}
    if not row or was not in _SENDABLE:
        return {"ok": False, "result": "This draft is not waiting any more."}
    tool_name = str(row.get("tool") or "")
    tool = (tools or {}).get(tool_name) or resolve_tool(tool_name)
    if tool is None:
        return {"ok": False, "result": f"Tool '{tool_name}' is not available."}
    # Asked now, not when the draft was written: the send runs the tool beside the funnel, and
    # an administrator may have taken it away since. The draft waits as it did.
    from vaf.core.tool_dispatch import account_refusal
    refused = account_refusal(tool_name, user_scope_id, user_role, tool=tool)
    if refused:
        return {"ok": False, "state": was, "result": f"Nothing was sent. {refused}"}
    if not store.settle_held_send(entry_id, username, "sending", user_scope_id, expect=was):
        return {"ok": False, "result": "This draft is not waiting any more."}
    waiting = row
    try:
        # Read again now that no edit can change it (`revise_held_send` refuses a claimed row): an
        # edit that was accepted since the first read is what goes out.
        row = store.held_send(entry_id, username, user_scope_id)
        if not row:
            return {"ok": False, "result": "This draft is not waiting any more."}
        try:
            args = json.loads(str(row.get("args") or "{}"))
        except Exception:
            args = {}
        if not isinstance(args, dict):
            args = {}
        args.update({"user_scope_id": user_scope_id, "username": username, "user_role": user_role})
        if file_named_by(args) or row.get("file_ref"):
            from vaf.core.outgoing_file import OutgoingFile
            data = store.held_file(row, username, user_scope_id)
            if data is None:
                store.settle_held_send(entry_id, username, "failed", user_scope_id,
                                       error=FILE_NOT_AVAILABLE, expect="sending")
                return {"ok": False, "result": FILE_NOT_AVAILABLE, "state": "failed"}
            args["_held_file"] = OutgoingFile(io.BytesIO(data), row["file_name"])
    except BaseException as exc:
        # The tool has not run, so nothing left: the draft waits as it did, with its file.
        store.settle_held_send(entry_id, username, was, user_scope_id,
                               error=str(waiting.get("error") or ""), expect="sending")
        if not isinstance(exc, Exception):
            raise
        from vaf.core.path_jail import describe_error
        return {"ok": False, "state": was, "result": (
            f"The draft could not be prepared for sending: {describe_error(exc)}. "
            "Nothing was sent, it can be sent again.")}
    try:
        from vaf.core.tool_dispatch import run_tool_bounded
        result = str(run_tool_bounded(tool, args, tool_name=tool_name))
    except Exception as exc:                                   # noqa: BLE001
        result = f"Failed to send: {exc}"
    outcome = delivery_outcome(tool, result)
    state = {"sent": "sent", "unconfirmed": "ambiguous"}.get(outcome, "failed")
    store.settle_held_send(entry_id, username, state, user_scope_id,
                           error="" if state == "sent" else result[:300], expect="sending",
                           result=result[:2000])
    return {"ok": state == "sent", "result": result, "state": state}


def discard_call(entry_id: int, *, username: str, user_scope_id: Optional[str]) -> bool:
    """Drop a parked call, waiting or failed. False when it was not the person's any more."""
    from vaf.core import channel_message_store as store
    return store.settle_held_send(entry_id, username, "discarded", user_scope_id,
                                  expect=_ACTIONABLE)


# ── the person's word: one function per verb, for every surface ─────────────────

def _chat_row(kind: str, entry_id: int, username: str,
              user_scope_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """One draft in the listing's row shape, whatever its state, or None."""
    try:
        if kind == "call":
            from vaf.core import channel_message_store as store
            row = store.held_send(int(entry_id), username, user_scope_id)
            return _call_row(row) if row else None
        svc = _mail_service(user_scope_id)
        if svc is None:
            return None
        try:
            d = svc.get_chat_draft(int(entry_id))
        finally:
            _close_quietly(svc)
        return _mail_row(d) if d else None
    except Exception:
        return None


def send_draft(kind: str, entry_id: int, *, username: str, user_scope_id: Optional[str],
               user_role: str = "user", wake: bool = True,
               tools: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Send one waiting draft now: {"ok", "state", "error"}.

    The lane's own path does the sending - `release_held_draft` for a mail (release AND drain,
    read back by state), `approve_call` for a parked call (claimed, re-dispatched through its
    own tool with the approving person's identity). A mail answers `state` "" with error
    "not waiting" for a draft that is not there to send, which every surface turns into "no
    such draft"; `no mail account` when this identity has no mail lane at all.

    `wake` queues the chat's wake turn once the send left and nothing else in that chat still
    waits (`wake_after_send`). The terminal passes False: its process holds no queue that
    anybody drains, and the next turn's decision note reports the send instead.
    """
    if kind == "call":
        from vaf.core import channel_message_store as store
        before = str((store.held_send(int(entry_id), username, user_scope_id) or {}).get("state") or "")
        if before == "sent":
            # Sent already (another tab, a retried request): the answer it got, nothing sent
            # again, and no second wake.
            return {"ok": True, "state": "sent", "error": "", "repeat": True}
        if before not in _ACTIONABLE:
            # The mail lane's word for it, so every surface reads one answer for "no such
            # draft" (another identity's id included: the lookup is keyed on the name).
            return {"ok": False, "state": "", "error": "not waiting"}
        res = approve_call(int(entry_id), username=username, user_scope_id=user_scope_id,
                           user_role=user_role, tools=tools)
        ok = bool(res.get("ok"))
        state = str(res.get("state") or "") or (
            "sent" if ok else ("ambiguous" if before == "ambiguous" else "failed"))
        out = {"ok": ok, "state": state, "error": "" if ok else str(res.get("result") or "")}
        if res.get("repeat"):
            out["repeat"] = True
    elif kind == "mail":
        svc = _mail_service(user_scope_id)
        if svc is None:
            return {"ok": False, "state": "", "error": "no mail account"}
        try:
            from vaf.mail.service import release_held_draft
            # A released mail the outbox run could not deliver is parked `failed`, and the card
            # shows it with its reason and a Send button. That button is the person asking
            # again, so the op goes back to `held` first - only for a confirmed failure
            # (`chat_draft` says `failed`); one that may have arrived stays refused.
            op = svc.store.get_op(int(entry_id))
            if op and op.get("state") == "failed" and svc.chat_draft(op).get("state") == "failed":
                svc.store.mark_op(int(entry_id), "held", expect_state="failed")
            out = dict(release_held_draft(str(user_scope_id or ""), str(username or ""),
                                          int(entry_id), service=svc))
        finally:
            _close_quietly(svc)
    else:
        raise ValueError(f"unknown draft kind {kind!r}")
    if out.get("ok") and wake and not out.get("repeat"):
        try:
            wake_after_send(kind, int(entry_id), username=username,
                            user_scope_id=user_scope_id, user_role=user_role)
        except Exception:
            # The message left; a chat that is not woken learns it at its next turn
            # (`decision_notes`). A failed wake must not turn a delivery into an error.
            pass
    return out


def discard_draft(kind: str, entry_id: int, *, username: str,
                  user_scope_id: Optional[str]) -> Optional[bool]:
    """Drop one waiting draft. True when dropped, False when it was not waiting, None when this
    identity has no mail lane at all (a mail id then names nothing). Nothing was on the wire,
    so nothing is recalled, and nothing is woken: a discard is the end of that turn."""
    if kind == "call":
        return discard_call(int(entry_id), username=username, user_scope_id=user_scope_id)
    if kind == "mail":
        svc = _mail_service(user_scope_id)
        if svc is None:
            return None
        try:
            return bool(svc.discard_draft(int(entry_id)))
        finally:
            _close_quietly(svc)
    raise ValueError(f"unknown draft kind {kind!r}")


def open_chat_drafts(username: str, user_scope_id: Optional[str],
                     session_id: str) -> List[Dict[str, Any]]:
    """The drafts of one chat that still wait for the person or are on their way. Raises when a
    store cannot be read."""
    return [r for r in chat_drafts(username, user_scope_id, session_id, strict=True) if r.get("state") in _OPEN]


def discard_chat_drafts(session_id: str, *, username: str, user_scope_id: Optional[str],
                        until: Optional[float] = None) -> int:
    """Drop every draft of one chat that still waits for this person's word, and return how many.

    For a chat that was deleted. A draft on its way (`sending`) is left alone, it left the
    person's hands, and one that cannot be dropped does not keep the next one. The copy of a
    file a parked call waits with goes with it. ``until`` (seconds since the epoch) spares what
    was written after it: a new chat can have the same id by the time this runs.

    NAMED BOUNDARY: a turn still running in the deleted chat can park a draft afterwards. It
    is listed where every waiting draft is (`pending`: `vaf outbox list`, a mail also in the
    mail window)."""
    dropped = 0
    for row in chat_drafts(username, user_scope_id, session_id):
        if row.get("state") not in _ACTIONABLE or (until and row["created_ts"] > until):
            continue
        try:
            if discard_draft(str(row["kind"]), int(row["id"]), username=username,
                             user_scope_id=user_scope_id):
                dropped += 1
        except Exception:
            import logging
            logging.getLogger(__name__).warning(
                "Could not discard draft %s of a deleted chat", row.get("ref"), exc_info=True)
    return dropped


def revise_draft(kind: str, entry_id: int, *, username: str, user_scope_id: Optional[str],
                 body: Optional[str] = None, subject: Optional[str] = None) -> Dict[str, Any]:
    """New words for a waiting draft: {"ok", "error"}.

    `body` is the text (the mail body, the WhatsApp message), `subject` a mail's subject line
    and ignored for a call. A text that is only whitespace is refused ("empty"): a card cannot
    send nothing, and a mail with an empty body is a slip, not a decision. A draft that is not
    waiting, or whose last attempt may already have gone out, keeps its words ("not waiting").
    """
    if body is not None and not str(body).strip():
        return {"ok": False, "error": "empty"}
    if kind == "call":
        from vaf.core import channel_message_store as store
        row = store.held_send(int(entry_id), username, user_scope_id)
        if not row or str(row.get("state") or "") not in _SENDABLE:
            return {"ok": False, "error": "not waiting"}
        if body is None:
            return {"ok": True, "error": ""}
        try:
            args = json.loads(str(row.get("args") or "{}"))
        except Exception:
            args = {}
        if not isinstance(args, dict):
            args = {}
        args["message"] = str(body)
        preview = preview_of(str(row.get("tool") or ""), args)["body"]
        ok = store.revise_held_send(int(entry_id), username, json.dumps(args, ensure_ascii=False),
                                    preview, user_scope_id, expect=_SENDABLE)
        return {"ok": ok, "error": "" if ok else "not waiting"}
    if kind == "mail":
        svc = _mail_service(user_scope_id)
        if svc is None:
            return {"ok": False, "error": "no mail account"}
        try:
            ok = svc.revise_draft(int(entry_id), subject=subject, body=body)
        finally:
            _close_quietly(svc)
        return {"ok": bool(ok), "error": "" if ok else "not waiting"}
    raise ValueError(f"unknown draft kind {kind!r}")


def _recipient_key(channel: str, recipient: str) -> Tuple[str, ...]:
    """Who a draft goes to, spelled so two drafts to the same person compare equal: the
    digits of a number, the lowercased addresses of a mail (display names left out)."""
    raw = str(recipient or "")
    if channel == "mail":
        from vaf.mail.addressing import getaddresses
        return tuple(sorted({a.strip().lower() for _, a in getaddresses([raw]) if a.strip()}))
    return (re.sub(r"\D", "", raw),)


def replace_older_drafts(new_ref: str, *, session_id: str, username: Optional[str],
                         user_scope_id: Optional[str], keep: Iterable[str] = ()) -> List[str]:
    """Retire the drafts a new one replaces, and return their refs.

    A draft still waiting in the SAME chat, on the SAME channel, to the SAME recipient is
    replaced by the newer one: asked in words to change a draft, the agent writes it again,
    and the person would otherwise face two cards for one message and could send both.
    `keep` is the round that just parked `new_ref` - two drafts parked in ONE round are two
    messages the model meant, not a revision. A draft whose last attempt may already have gone
    out (`ambiguous`) is never retired here: it is a fact the person has to look at.
    """
    parsed = parse_ref(new_ref)
    sid = str(session_id or "").strip()
    if parsed is None or not sid:
        return []
    from vaf.core.config import resolve_caller_username
    who = resolve_caller_username(username, user_scope_id, allow_lookup=True)
    rows = chat_drafts(who, user_scope_id, sid)
    new = next((r for r in rows if r.get("ref") == new_ref), None)
    if new is None:
        return []
    target = (new["channel"], _recipient_key(new["channel"], new["recipient"]))
    skip = set(keep or ()) | {new_ref}
    replaced: List[str] = []
    for r in rows:
        if r.get("ref") in skip or r.get("state") not in _SENDABLE:
            continue
        if (r["channel"], _recipient_key(r["channel"], r["recipient"])) != target:
            continue
        if r["kind"] == "call":
            from vaf.core import channel_message_store as store
            ok = store.settle_held_send(int(r["id"]), who, "replaced", user_scope_id,
                                        expect=_SENDABLE, replaced_by=new_ref)
        else:
            svc = _mail_service(user_scope_id)
            if svc is None:
                continue
            try:
                ok = bool(svc.discard_draft(int(r["id"]), replaced_by=new_ref))
            finally:
                _close_quietly(svc)
        if ok:
            replaced.append(str(r["ref"]))
    return replaced


def _channel_word(channel: str) -> str:
    """The channel as the agent reads it: the registry's label, "mail" for the mail lane
    (which is no bridge channel)."""
    if channel == "mail":
        return "mail"
    from vaf.core.channels import channel_label
    return channel_label(channel, default=channel or "message")


def _addressee(row: Dict[str, Any]) -> str:
    name = str(row.get("recipient_name") or "").strip()
    addr = str(row.get("recipient") or "").strip()
    if name and addr and name != addr:
        return f"{name} ({addr})"
    return name or addr or "the recipient"


def decision_line(row: Dict[str, Any]) -> str:
    """What became of one draft, in the words the agent reads and `_DECIDED_RE` recognises;
    "" while it still waits."""
    ref, state = str(row.get("ref") or ""), str(row.get("state") or "")
    what = f"{_channel_word(str(row.get('channel') or ''))} to {_addressee(row)}"
    if state in ("sent", "sending"):
        edited = " after changing its text" if row.get("edited") else ""
        underway = " It is on its way: the outbox delivers it shortly." if state == "sending" else ""
        return f"Draft {ref} was SENT by the user{edited} ({what}).{underway}"
    if state == "discarded":
        return f"Draft {ref} was DISCARDED by the user ({what}). Nothing was sent."
    if state == "replaced":
        return (f"Draft {ref} was REPLACED by your newer draft {row.get('replaced_by') or ''} "
                f"before anybody sent it ({what}).").replace("  ", " ")
    return ""


def status_line(row: Dict[str, Any]) -> str:
    """Where one draft stands, whatever its state: what became of it (`decision_line`, so a
    lookup reports a decision in the words `decision_notes` recognises and the next turn does
    not hear it twice), or why it is still the person's to decide."""
    line = decision_line(row)
    if line:
        return line
    ref, state = str(row.get("ref") or ""), str(row.get("state") or "")
    what = f"{_channel_word(str(row.get('channel') or ''))} to {_addressee(row)}"
    if state == "failed":
        reason = str(row.get("error") or "").strip() or "no reason given"
        return (f"Draft {ref} was NOT sent: its last attempt failed ({reason}). It waits for the "
                f"user to send it again, edit or discard it ({what}).")
    if state == "ambiguous":
        return (f"Draft {ref} MAY already have been sent: its send was interrupted, and only the "
                f"user can tell whether it arrived ({what}).")
    return f"Draft {ref} WAITS for the user to send, edit or discard it ({what})."


def draft_digest(row: Dict[str, Any]) -> str:
    """The fingerprint of what a draft would send: channel, tool, every recipient, subject,
    attachment names and the full text. A second place to decide the same draft (the Veyllo
    App's confirmation card) sends it only while this is what the person read there; an edit
    in the web UI makes it another message."""
    import hashlib
    canon = json.dumps({key: row.get(key) for key in (
        "channel", "tool", "recipient", "cc", "bcc", "subject", "attachments", "preview")},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def draft_rows(ref: str, *, username: Optional[str],
               user_scope_id: Optional[str]) -> List[Dict[str, Any]]:
    """The draft `ref` names, whatever became of it: `mail:12` or `call:7`, or a bare number,
    which both lanes number independently and so may name one draft in each. Only the caller's
    own drafts are found, because each lane is read with the caller's identity."""
    text = str(ref or "").strip().lower().replace(" ", "")
    parsed = parse_ref(text)
    wanted = [parsed] if parsed else (
        [(kind, int(text)) for kind in DRAFT_KINDS] if text.isdigit() else [])
    if not wanted:
        return []
    from vaf.core.config import resolve_caller_username
    who = resolve_caller_username(username, user_scope_id, allow_lookup=True)
    rows = [r for r in (_chat_row(kind, num, who, user_scope_id) for kind, num in wanted) if r]
    return _with_names(rows, who, user_scope_id)


def decision_notes(texts: Iterable[str], *, username: Optional[str],
                   user_scope_id: Optional[str], session_id: str) -> str:
    """The `[Context:` note that tells the agent what became of its drafts, or "".

    `texts` is what the agent has read so far in this chat (its history, plus the turn's own
    input): a draft it created there (`_CREATED_RE`) that no later text reports
    (`_DECIDED_RE`) and that has been decided since is reported, once, because the note itself
    carries the reporting shape. A draft still waiting is not news. The history is the ledger,
    so nothing extra is stored: a discard, a replacement and a send from the terminal all
    arrive the same way, and a chat whose history no longer holds the draft asks about nothing.
    A draft of another chat than `session_id` is not reported: a number in an old text can name
    another send since (`channel_message_store.rename_owner` gives new ones), and its recipient
    is none of this chat's business.
    """
    created: List[str] = []
    reported = set()
    for text in texts or ():
        t = str(text or "")
        if "Draft " not in t:
            continue
        for ref in created_refs(t):
            if ref not in created:
                created.append(ref)
        reported.update(f"{k}:{i}" for k, i in _DECIDED_RE.findall(t))
    open_refs = [r for r in created if r not in reported]
    if not open_refs:
        return ""
    from vaf.core.config import resolve_caller_username
    who = resolve_caller_username(username, user_scope_id, allow_lookup=True)
    lines = []
    for ref in open_refs:
        parsed = parse_ref(ref)
        row = _chat_row(parsed[0], parsed[1], who, user_scope_id) if parsed else None
        if row is None or str(row.get("session_id") or "") != str(session_id or ""):
            continue
        _with_names([row], who, user_scope_id)
        line = decision_line(row)
        if line:
            lines.append(f"- {line}")
    if not lines:
        return ""
    return "[Context: what became of your drafts since you wrote them]\n" + "\n".join(lines)


def wake_text(row: Dict[str, Any]) -> str:
    """What the chat's wake turn says after a draft was sent. Line one is what the browser
    shows on the wake row (the addressee); the rest is for the agent."""
    label = str(row.get("recipient_name") or "").strip() or str(row.get("recipient") or "").strip()
    lines = [f"{DRAFT_WAKE_PREFIX} {label}", decision_line(row)]
    if row.get("edited"):
        text = str(row.get("preview") or "")
        if len(text) > 1500:
            text = text[:1500] + " [...]"
        lines += ["The user changed the text before sending. This is what left:", text]
    lines += ["", "Continue with what the message was for. If nothing is left to do, say in one "
                  "short sentence that it went out."]
    return "\n".join(lines)


def wake_after_send(kind: str, entry_id: int, *, username: str,
                    user_scope_id: Optional[str], user_role: str = "user") -> bool:
    """Queue the wake turn for the chat a sent draft came from, and say whether it did.

    Only once NOTHING in that chat still waits to be sent: two drafts from one turn wake the
    chat once, after the second decision, and whatever the person decided about the first is
    reported by the decision note of that same turn. Another draft of the chat that is being
    sent at this very moment counts as waiting too, so two Send clicks racing each other wake
    the chat once, from whichever answers last; "this very moment" is `_IN_FLIGHT_SECONDS`,
    so a mail the outbox cannot deliver does not hold back the chat for good. A draft that
    belongs to no chat wakes nothing. The draft itself counts as sent once it left the
    person's hands (`sending` included: a released mail the outbox delivers shortly). The turn
    is a person's (they just clicked), so it is attended: a message the agent sends in it is
    held again."""
    import time as _time
    row = _chat_row(kind, int(entry_id), username, user_scope_id)
    sid = str((row or {}).get("session_id") or "").strip()
    if not row or not sid or row.get("state") not in ("sent", "sending"):
        return False
    now = _time.time()

    def _in_flight(r: Dict[str, Any]) -> bool:
        return r.get("state") == "sending" and now - float(r.get("decided_ts") or 0.0) < _IN_FLIGHT_SECONDS

    others = [r for r in chat_drafts(username, user_scope_id, sid) if r.get("ref") != row.get("ref")]
    if any(r.get("state") in _SENDABLE or _in_flight(r) for r in others):
        return False
    _with_names([row], username, user_scope_id)
    from vaf.core.task_queue import enqueue_wake_turn
    enqueue_wake_turn(kind="draft", session_id=sid, text=wake_text(row), source="web",
                      user_scope_id=user_scope_id, username=username, role=user_role,
                      extra={"draft": row["ref"]})
    return True
