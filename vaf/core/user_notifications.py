# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Per-user notification store for Web UI: thinking runs, automation results, channel replies.
Append-only list persisted to JSON; every new entry is announced to the account's screens as
a ``notification`` event on the event port (``agent_events.announce_to_account``), which VAF's
web interface sends to that account's open browsers. ``announce_room_invitation`` is the one
way an account is told it was invited into a room.
"""
import json
import logging
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from vaf.core.platform import Platform

logger = logging.getLogger("vaf.core.user_notifications")

MAX_ITEMS = 200 # Increased for better audit trail
MAX_AGE_HOURS = 48


def _notifications_dir() -> Path:
    """Directory for per-user notification JSON files."""
    d = Platform.data_dir() / "notifications"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_scope_key(user_scope_id: Optional[str]) -> str:
    """Safe filename segment from user_scope_id."""
    if not user_scope_id or not str(user_scope_id).strip():
        return "default"
    scope = str(user_scope_id).strip()
    # Keep local admin and "default" in a single shared bucket so notifications
    # created by idle/thinking mode (often using None/default) are visible in WebUI
    # sessions authenticated as local admin scope.
    try:
        from vaf.core.config import get_local_admin_scope_id

        local_admin_scope = str(get_local_admin_scope_id()).strip()
        if scope == "default" or scope == local_admin_scope:
            return "default"
    except Exception:
        if scope == "default":
            return "default"
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in scope)[:64]


def _file_path(user_scope_id: Optional[str]) -> Path:
    return _notifications_dir() / f"{_safe_scope_key(user_scope_id)}.json"


def _trim(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep at most MAX_ITEMS and drop older than MAX_AGE_HOURS."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=MAX_AGE_HOURS)).isoformat()
    out = [i for i in items if (i.get("timestamp") or "") >= cutoff]
    if len(out) > MAX_ITEMS:
        out = out[-MAX_ITEMS:]
    return out


def append_notification(
    user_scope_id: Optional[str],
    kind: str,
    title: str,
    status: str = "success",
    summary: Optional[str] = None,
    session_id: Optional[str] = None,
    channel: Optional[str] = None,
    task_name: Optional[str] = None,
    run_id: Optional[str] = None,
    **extra: Any,
) -> Dict[str, Any]:
    """
    Append a notification for the user and optionally broadcast to Web UI.
    kind: "thinking" | "automation" | "channel_reply"
    status: "success" | "skipped" | "error"
    """
    from vaf.core.secure_store import read_past_a_writer
    item = {
        "id": str(uuid.uuid4()),
        "kind": kind,
        "title": title,
        "status": status,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "sessionId": session_id,
        "channel": channel,
        "task_name": task_name,
        "run_id": run_id,
        **{k: v for k, v in extra.items() if v is not None},
    }
    path = _file_path(user_scope_id)
    items: List[Dict[str, Any]] = []
    whole = True
    try:
        if path.exists():
            items = json.loads(read_past_a_writer(path))
        if not isinstance(items, list):
            items = []
    except Exception as e:
        logger.warning("Could not read notifications file %s: %s", path, e)
        items = []
        whole = isinstance(e, FileNotFoundError) or not isinstance(e, OSError)
    items.append(item)
    items = _trim(items)
    try:
        if not whole:
            # In use by another program, not broken: this one entry is shown live and not kept,
            # where writing it alone would drop every earlier one.
            raise OSError("the stored notifications cannot be read now")
        # Encoded in full before any file is opened, then temp file + replace: a streamed
        # dump into the truncated file stopped at the first value that does not encode (a
        # lone surrogate), the cut-off file read back as an empty list, and the next append
        # replaced every earlier notification of the account. Now that one notification is
        # dropped and logged. Plain JSON: `get_notifications` reads it as such.
        from vaf.core.data_files import write_json_atomic

        write_json_atomic(path, items, encrypt=False, indent=0)
    except Exception as e:
        logger.warning("Could not write notifications file %s: %s", path, e)
    # Live: one event for the account's screens.
    try:
        from vaf.core.agent_events import announce_to_account
        push_user_scope_id = user_scope_id
        if not push_user_scope_id or not str(push_user_scope_id).strip():
            # Thinking runs often use None/default; active localhost WebUI sockets
            # are subscribed with local admin scope id, so push to that id.
            try:
                from vaf.core.config import get_local_admin_scope_id

                push_user_scope_id = str(get_local_admin_scope_id())
            except Exception:
                push_user_scope_id = None
        if push_user_scope_id:
            announce_to_account(push_user_scope_id, "notification", {"notification": item})
    except Exception as e:
        logger.debug("Could not announce the notification: %s", e)
    return item


def announce_room_invitation(room, invitation: dict, *, inviter_scope: Optional[str],
                             invitee_scope: Optional[str], inviter_name: str = "") -> None:
    """An account was invited into a room: tell the invitee, and log it.

    ONE function for the places that invite an account - the browser's room panel, the
    agent's `room_invite` tool and `vaf a2a invite` - so the invitee is told the same way
    whichever of them did it: a notification in their bell, a refetch of their
    sidebar (the row is the door they answer at), and the security event that
    records who let whom towards a room every member reads. Each half is best
    effort: an invitation that was written is not undone by a bell that failed.
    """
    room_id = str(getattr(room, "room_id", "") or "")
    title = str((getattr(room, "manifest", None) or {}).get("topic") or room_id)
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("room_account_invited", username=inviter_name or "",
                           path=room_id,
                           detail=f"invited account {invitation.get('display') or ''} "
                                  f"({invitation.get('tenant') or ''})")
    except Exception:
        pass
    if not invitee_scope:
        return
    try:
        append_notification(str(invitee_scope), "room_invite",
                            f"{inviter_name or 'Somebody'} invited you into \"{title}\"",
                            status="success",
                            summary="Open the room in your sidebar to accept or decline.",
                            room_id=room_id, invitation_id=str(invitation.get("id") or ""))
    except Exception:
        pass
    from vaf.core.agent_events import announce_change
    announce_change(str(invitee_scope), "rooms_changed")


def get_notifications(user_scope_id: Optional[str], limit: int = 50) -> List[Dict[str, Any]]:
    """Return the most recent notifications for the user (newest first)."""
    from vaf.core.secure_store import read_past_a_writer
    path = _file_path(user_scope_id)
    items: List[Dict[str, Any]] = []
    try:
        if path.exists():
            items = json.loads(read_past_a_writer(path))
        if not isinstance(items, list):
            items = []
    except Exception as e:
        logger.warning("Could not read notifications file %s: %s", path, e)
        return []
    items = _trim(items)
    # Newest first
    items = sorted(items, key=lambda i: i.get("timestamp") or "", reverse=True)
    return items[:limit]
