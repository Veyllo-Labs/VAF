# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
WhatsApp send half: the one send entry, its result texts, the file lane, and text chunking.

A WhatsApp message leaves through the Node process of the account (stdin to wa-bridge.js),
and only the process that runs VAF's WhatsApp bridge holds those. ``send_with_confirmation``
is the entry every sender uses (the ``send_whatsapp`` tool, delivery to the main messenger,
the dashboard's own send), and it reaches the Node on one of two lanes:

- **In the bridge's process**: the bridge registers its sender (``set_in_process_sender``)
  when it is imported. That sender picks the account's own process; with a live Node there
  it asks the reply rule, queues the message and waits for the Node's answer, and without
  one it gives None and the send takes the file lane.
- **Through files, from any other process of the same OS user** (``vaf workflow``,
  ``vaf automation start``, the terminal app): a request file under the user's data
  directory (``whatsapp_bridge_ipc/requests``, created 0600), which the running bridge's
  sender loop claims, checks against the reply rule and sends, and a result file it writes
  back. ``bridge_state.json`` says whether a bridge runs at all.

The reply rule (may the agent write to this chat without being asked to reach a contact)
needs the Node's LID map and the running processes' scopes, which only the bridge's process
has, so it is asked there on both lanes: by the in-process sender once it found the
account's live Node, and by the sender loop for a request file that carries
``allow_contact_send`` other than ``true``. A bridge of an older version never asks it for a
request file, and its state file lacks ``reply_rule`` (``STATE_REPLY_RULE``), so the file lane
refuses a send that relies on the rule (``SERVER_WITHOUT_REPLY_RULE``) instead of writing a
request that would go out unchecked.

The Node reads a document by path and is a program of its own, so it gets a private copy of the
open file, ``whatsapp_bridge_ipc/files/<random>/<name>`` (0600 in a folder of 0700), on both
lanes alike. The copy goes when the send has a result, which the Node gives only after it read
the file. After SEND_UNCONFIRMED, or when the send ended without a result, it stays, because
the bridge may still read it, and `sweep_document_copies` removes what is older than an hour,
at each start of the bridge and before each new copy, which covers a crash too. NAMED BOUNDARY:
the copy is not sealed, because the Node reads it; the original is not sealed either.

WhatsApp message limit: ~65536 bytes per message; we chunk at 4000 chars (like OpenClaw) for
readability.
"""
import json
import logging
import shutil
import time
import uuid
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from vaf.core.channels import CHANNEL_FILE_LIMITS
from vaf.core.outgoing_file import OutgoingFile
from vaf.core.path_jail import PathEscape, describe_error

logger = logging.getLogger("vaf.core.whatsapp_send")

# What a send answers, in one place for both lanes. The outward hold reads the outcome from
# these words (`SendWhatsAppTool.delivery_markers`, pinned to them by
# tests/test_outbox_send_outcome.py): SENT consumes a draft, UNCONFIRMED makes it ambiguous,
# because the message may or may not have left - a second click could deliver it twice.
SENT_TEXTS = ("Message sent via WhatsApp.", "Voice message sent via WhatsApp.",
              "Document sent via WhatsApp.")
SEND_UNCONFIRMED = (
    "No delivery confirmation from the WhatsApp bridge within the time limit. "
    "If the message appeared in WhatsApp, it was delivered; otherwise check Settings → "
    "Connections → WhatsApp (bridge running, linked)."
)
# What a send answers when it carries no scope and names somebody other than the local admin
# (`config.messenger_lane_identity`): no account can be told, so nothing is sent.
NO_ACCOUNT_FOR_REQUEST = "WhatsApp: Cannot send - a request without an account acts only for the local admin."
# What a send to a chat the reply rule refuses answers, on both lanes and word for word: the
# file lane hands it back without the "could not deliver" prefix.
REPLY_NOT_ALLOWED = (
    "WhatsApp: Cannot send - this number is neither the registered main-user number, "
    "a contact who can reach the assistant, nor an open conversation. "
    "Register the number in Settings → Connections → WhatsApp, or address a contact with to_phone."
)
# What a file-lane send that relies on the reply rule answers while the running bridge is of an
# older version, whose sender loop sends a request file without asking the rule: nothing is
# written, and the restart brings up a bridge that asks it.
SERVER_WITHOUT_REPLY_RULE = (
    "WhatsApp: Cannot send - VAF's server still runs an older version that would not check "
    "whether this chat may be written to. Restart VAF's server, then send again."
)
_DELIVERY_FAILED = "WhatsApp could not deliver the message: "


def plain_reason(result: str) -> str:
    """A failed send's answer in one sentence for the person: VAF's own sentences as they are,
    without the prefix, but none that speaks to the sender ("Cannot send") and none of the bridge's or the Node's technical reasons."""
    reason = result.removeprefix(_DELIVERY_FAILED)
    own = reason == COPIES_FULL or (reason == result and " Cannot send - " not in reason)
    return reason if reason and own else "WhatsApp did not accept it."


# The largest document that is sent (the channel's row). The Node holds the whole file in
# memory and gives one upload 30 seconds.
DOCUMENT_LIMIT = CHANNEL_FILE_LIMITS["whatsapp"]
DOCUMENT_COPY_SECONDS = 3600
# The most the private copies take together, those of unconfirmed sends included.
COPIES_LIMIT = 500 * 1024 * 1024
COPIES_FULL = ("Too many documents are still waiting for a confirmation. "
               "Try again in an hour.")

# The key in `bridge_state.json` by which a bridge says its sender loop asks the reply rule for
# a request file whose `allow_contact_send` is not exactly true. The bridge writes it as JSON
# true with every state; versions before it wrote only `running`, `usernames` and
# `updated_at`, and their sender loop sends every request file unchecked.
STATE_REPLY_RULE = "reply_rule"

# The bridge's in-process sender, registered when its module is imported; None in a process
# that never imported it.
_in_process_sender: Optional[Callable[..., Optional[str]]] = None


def set_in_process_sender(fn: Optional[Callable[..., Optional[str]]]) -> None:
    """Register the sender of the process that runs VAF's WhatsApp bridge, or None.

    It is called as ``fn(username, chat_jid, text, *, voice_path, document_path, timeout,
    allow_contact_send, origin, user_scope_id)`` with the account already resolved, and
    returns the send's result text, or None when this process has no live Node for that
    account (the send then takes the file lane)."""
    global _in_process_sender
    _in_process_sender = fn


def ipc_base_dir() -> Path:
    from vaf.core.platform import Platform
    return Platform.data_dir() / "whatsapp_bridge_ipc"


def ipc_requests_dir() -> Path:
    return ipc_base_dir() / "requests"


def ipc_results_dir() -> Path:
    return ipc_base_dir() / "results"


def ipc_files_dir() -> Path:
    return ipc_base_dir() / "files"


def sweep_document_copies(now: Optional[float] = None) -> None:
    """Remove the documents' private copies that are older than an hour."""
    limit = (time.time() if now is None else now) - DOCUMENT_COPY_SECONDS
    for copy in ipc_files_dir().glob("*"):
        try:
            if copy.stat().st_mtime < limit:
                shutil.rmtree(copy, ignore_errors=True)
        except OSError:                             # gone since it was listed
            continue


def _document_copies_size() -> int:
    """What the private copies take on the disk now, in bytes."""
    total = 0
    for copy in ipc_files_dir().glob("*/*"):
        try:
            total += copy.stat().st_size
        except OSError:                             # gone since it was listed
            continue
    return total


def ipc_state_path() -> Path:
    return ipc_base_dir() / "bridge_state.json"


def ensure_ipc_dirs() -> None:
    ipc_requests_dir().mkdir(parents=True, exist_ok=True)
    ipc_results_dir().mkdir(parents=True, exist_ok=True)


def write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    """The IPC files (bridge state, requests, results) through the store writer: temp file,
    fsync, and a replace that retries a transient Windows sharing violation. A bare replace of
    `bridge_state.json` failed there whenever a process without the bridge was reading it, and
    the bridge's state writer swallows the error, so the file could keep saying `running: true`
    after the run ended. Created 0600: request files carry message text. The temp name
    (`.tmp-*.part`) matches neither `*.json` glob of a consumer."""
    from vaf.core.secure_store import atomic_write_bytes
    atomic_write_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def read_bridge_state() -> Dict[str, Any]:
    """The running bridge's state as processes without it see it. `reply_rule` is True only
    for JSON true under `STATE_REPLY_RULE`, so a malformed value counts as an older bridge."""
    from vaf.core.secure_store import read_past_a_writer
    try:
        path = ipc_state_path()
        if not path.exists():
            return {"running": False, "usernames": [], "reply_rule": False}
        data = json.loads(read_past_a_writer(path))
        if not isinstance(data, dict):
            return {"running": False, "usernames": [], "reply_rule": False}
        usernames = data.get("usernames") or []
        if not isinstance(usernames, list):
            usernames = []
        return {
            "running": bool(data.get("running")),
            "usernames": [str(u).strip() for u in usernames if str(u).strip()],
            "updated_at": float(data.get("updated_at") or 0.0),
            "reply_rule": data.get(STATE_REPLY_RULE) is True,
        }
    except Exception:
        return {"running": False, "usernames": [], "reply_rule": False}


def sent_text(voice_path: Optional[str], document_path: Optional[str]) -> str:
    if document_path:
        return SENT_TEXTS[2]
    if voice_path:
        return SENT_TEXTS[1]
    return SENT_TEXTS[0]


def failure_text(error: Any) -> str:
    """The answer for a send the bridge reports as not done, on both lanes. Two of its answers
    are whole sentences of their own; the rest is the Node's reason, which names no folder."""
    return error if error in (REPLY_NOT_ALLOWED, SEND_UNCONFIRMED) else f"{_DELIVERY_FAILED}{error}"


def wait_for_external_send_result(
    response_path: Path,
    *,
    timeout: float,
    voice_path: Optional[str] = None,
    document_path: Optional[str] = None,
) -> str:
    from vaf.core.secure_store import read_past_a_writer
    deadline = time.time() + timeout
    while time.time() < deadline:
        if response_path.exists():
            try:
                data = json.loads(read_past_a_writer(response_path))
            except Exception as e:
                try:
                    response_path.unlink(missing_ok=True)
                except Exception:
                    pass
                return failure_text(f"Invalid IPC result: {describe_error(e)}")
            try:
                response_path.unlink(missing_ok=True)
            except Exception:
                pass
            if bool(data.get("success")):
                return sent_text(voice_path, document_path)
            return failure_text(data.get("error", ""))
        time.sleep(0.1)
    return SEND_UNCONFIRMED


def send_with_confirmation(
    username: str,
    chat_jid: str,
    text: str,
    voice_path: Optional[str] = None,
    document_path: "str | OutgoingFile | None" = None,
    timeout: float = 15.0,
    allow_contact_send: bool = False,
    origin: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> str:
    """
    Send a WhatsApp message (text, voice, or document) and wait for delivery confirmation from the Node bridge.
    Returns a success message or an error string for the agent to report.
    When allow_contact_send is True, the recipient may be any phone/JID (e.g. a contact); otherwise only
    a chat the reply rule allows (REPLY_NOT_ALLOWED).
    origin="owner" marks a message the person sent from the dashboard: it is stored under
    OWNER_SENDER and opens no reply window (the agent did not write to that number).
    user_scope_id, when given, is the scope the send is made for: only that scope's process
    sends it, on both lanes. Without one the send is the local admin's under the admin's own
    scope and name, or, naming anybody else, refused with NO_ACCOUNT_FOR_REQUEST
    (`config.messenger_lane_identity`). On the file lane a send without allow_contact_send is
    refused with SERVER_WITHOUT_REPLY_RULE while the running bridge is of an older version
    (its state lacks STATE_REPLY_RULE), because its sender loop would not ask the reply rule.
    document_path is a path or an `OutgoingFile`; over DOCUMENT_LIMIT nothing is sent, nor when
    its private copy would take all of them over COPIES_LIMIT. NAMED BOUNDARIES of that total:
    the folder has no owner, so it is one for the installation, and one account's unconfirmed
    documents can make another account wait; two sends at the same moment each count the
    folder without the other's copy and may pass it by one file each.
    """
    from vaf.core.config import messenger_lane_identity
    ident = messenger_lane_identity(user_scope_id, username)
    if ident is None:
        logger.warning("WhatsApp: refused a send without an account for %r", username)
        return NO_ACCOUNT_FOR_REQUEST
    user_scope_id, username = ident
    # Voice/document need more time (TTS synthesis, file upload)
    if voice_path or document_path:
        timeout = max(timeout, 45.0)
    send = partial(_send_on_a_lane, username, chat_jid, text, voice_path=voice_path,
                   timeout=timeout, allow_contact_send=allow_contact_send, origin=origin,
                   user_scope_id=user_scope_id)
    if not document_path:
        return send()
    try:
        with OutgoingFile.of(document_path) or nullcontext() as file:
            if not file:
                return f"{_DELIVERY_FAILED}Document file not found"
            refusal = file.refusal_for("whatsapp")
            if refusal:
                return f"{_DELIVERY_FAILED}{refusal}"
            sweep_document_copies()
            if _document_copies_size() + file.size > COPIES_LIMIT:
                return f"{_DELIVERY_FAILED}{COPIES_FULL}"
            copy = file.private_copy(ipc_files_dir(), DOCUMENT_LIMIT)
    except (PathEscape, OSError, ValueError) as e:
        return f"{_DELIVERY_FAILED}{describe_error(e)}"
    result = send(document_path=str(copy))
    # The Node reads the whole file before it answers, so nobody needs the copy after a result.
    if result != SEND_UNCONFIRMED:
        shutil.rmtree(copy.parent, ignore_errors=True)
    return result


def _send_on_a_lane(username: str, chat_jid: str, text: str, *, voice_path: Optional[str],
                    document_path: Optional[str] = None, timeout: float,
                    allow_contact_send: bool, origin: Optional[str], user_scope_id: Any) -> str:
    """`send_with_confirmation` with the account resolved and the document as the bridge reads
    it: in this process, or through a request file."""
    scope = str(user_scope_id or "").strip() or None
    contact_send = bool(allow_contact_send)
    sender = _in_process_sender
    if sender is not None:
        result = sender(username, chat_jid, text, voice_path=voice_path,
                        document_path=document_path, timeout=timeout,
                        allow_contact_send=allow_contact_send, origin=origin,
                        user_scope_id=scope)
        if result is not None:
            return result
    # No live Node in this process for the account: the file lane, whose state says at once
    # when no bridge runs at all.
    state = read_bridge_state()
    if not state.get("running"):
        return (
            "WhatsApp bridge is not running. Start it in Settings → Connections → WhatsApp (click Start)."
        )
    usernames = [str(u).strip() for u in (state.get("usernames") or []) if str(u).strip()]
    uname = (username or "").strip() or "admin"
    if usernames and uname not in usernames and len(usernames) != 1:
        return (
            "WhatsApp process for this user is not running. "
            "Try: Settings → Connections → WhatsApp → Stop, then Start. "
            "Ensure WhatsApp is linked (QR scanned) and your number is in the whitelist."
        )
    if not contact_send and not state.get("reply_rule"):
        # The sender loop of this bridge would send the request without asking the reply
        # rule, and this process cannot ask it (the rule needs the bridge's LID map).
        logger.warning("WhatsApp: refused a send that needs the reply rule; the running bridge "
                       "is of an older version")
        return SERVER_WITHOUT_REPLY_RULE
    req_id = str(uuid.uuid4())
    response_path = ipc_results_dir() / f"{req_id}.json"
    request_path = ipc_requests_dir() / f"{time.time_ns()}_{req_id}.json"
    try:
        write_json_atomic(
            request_path,
            {
                "req_id": req_id,
                "username": uname,
                "chat_jid": chat_jid,
                "text": text or "",
                "voice_path": str(voice_path or ""),
                "document_path": str(document_path or ""),
                "response_path": str(response_path),
                "origin": str(origin or ""),
                "user_scope_id": str(scope or ""),
                # The consumer asks the reply rule unless this is exactly true (an explicit
                # recipient); a file from an older producer has no key and was checked there.
                "allow_contact_send": contact_send,
            },
        )
    except Exception as e:
        return failure_text(f"Failed to enqueue the message: {describe_error(e)}")
    return wait_for_external_send_result(
        response_path,
        timeout=timeout,
        voice_path=voice_path,
        document_path=document_path,
    )

WHATSAPP_CHUNK_LIMIT = 4000
#: The most characters WhatsApp shows under a file.
WHATSAPP_CAPTION_LIMIT = 1024


def chunk_whatsapp_text(text: str, max_chars: int = WHATSAPP_CHUNK_LIMIT) -> List[str]:
    """
    Split text into WhatsApp-safe chunks. Tries to break at newlines when possible.
    """
    if not text or not text.strip():
        return []
    if len(text) <= max_chars:
        return [text]

    chunks: List[str] = []
    lines = text.split("\n")
    current = ""
    current_len = 0

    for line in lines:
        line_with_nl = line + "\n"
        next_len = current_len + len(line_with_nl)

        if next_len <= max_chars:
            current += line_with_nl
            current_len = next_len
            continue

        # Would exceed - flush current
        if current:
            chunks.append(current.rstrip("\n"))
            current = ""
            current_len = 0

        # If single line is too long, split by size
        if len(line) > max_chars:
            rest = line
            while len(rest) > max_chars:
                chunk = rest[:max_chars]
                break_at = chunk.rfind(" ")
                if break_at > max_chars // 2:
                    chunk = rest[: break_at + 1]
                    rest = rest[break_at + 1 :]
                else:
                    rest = rest[max_chars:]
                chunks.append(chunk)
            if rest:
                current = rest + "\n"
                current_len = len(current)
        else:
            current = line_with_nl
            current_len = len(current)

    if current:
        chunks.append(current.rstrip("\n"))

    # No messenger takes a part of blank lines alone, and it would end the send there.
    return [chunk for chunk in chunks if chunk.strip()]
