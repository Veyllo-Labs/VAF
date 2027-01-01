# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One-shot, persistent reminders - the narrow mechanism system automations use.

Design (deliberate, see docs/platform/AUTOMATIONS.md): a reminder is DATA, not
an executable automation. Firing means "deliver this stored message verbatim on
the user's main channel at the stored time" - no agent run, no tools, no prompt.
That is why the calendar check may schedule reminders although create_automation
is stripped from automation runs (runaway guard): a reminder cannot spawn
anything. Previously the calendar agent fell back to set_timer, which is
in-memory only and anchored to a session - reminders from background runs were
lost on restart or landed in the wrong chat.

Store: one JSON file per user scope under Platform.vaf_dir()/reminders/.
Firing: the automation scheduler loop calls fire_due_reminders() every tick.
Bounded: per-user pending cap, scheduling horizon, and a delivery grace window
(a reminder whose time passed while the backend was down is delivered late
within the grace, otherwise honestly marked missed with a Web UI notification).

A reminder is sent once: it is marked "sending" in the store before it goes out, and "delivered"
after. The store's lock is held for the marking, never for the send, which can wait 15 seconds
for WhatsApp. One left at "sending" (VAF ended in the middle) may have arrived, so it is not sent
again but shown as a notification.
"""
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from vaf.core.platform import Platform
from vaf.core.secure_store import store_lock

MAX_PENDING_PER_USER = 20
MAX_HORIZON_DAYS = 14
GRACE_HOURS = 6
# After this long a reminder still marked "sending" belongs to a process that ended.
SENDING_MINUTES = 10
_MAX_MESSAGE_CHARS = 1000


def _dir() -> Path:
    return Platform.vaf_dir() / "reminders"


def _scope_key(user_scope_id: Optional[Any]) -> str:
    s = str(user_scope_id or "").strip()
    return s if s else "local"


def _path(user_scope_id: Optional[Any]) -> Path:
    return _dir() / f"{_scope_key(user_scope_id)}.json"


def _load(user_scope_id: Optional[Any], *, to_write: bool = False) -> List[Dict[str, Any]]:
    """The account's reminders. `to_write`: whoever changes and writes them gets the error of a
    file that is there but cannot be read now, because the empty list would replace them."""
    from vaf.core.secure_store import read_past_a_writer
    p = _path(user_scope_id)
    if not p.exists():
        return []
    try:
        data = json.loads(read_past_a_writer(p))
        items = data.get("reminders") if isinstance(data, dict) else None
        return items if isinstance(items, list) else []
    except FileNotFoundError:
        return []
    except OSError:
        if to_write:
            raise
        return []
    except Exception:
        return []


def _save(user_scope_id: Optional[Any], items: List[Dict[str, Any]]) -> None:
    p = _path(user_scope_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".{p.name}.tmp"
    tmp.write_text(json.dumps({"reminders": items}, indent=2, ensure_ascii=False,
                              default=str), encoding="utf-8")
    tmp.replace(p)


def take_over(former: str, user_scope_id: str) -> None:
    """The reminders kept under an earlier scope of the same person, as `user_scope_id`'s. One
    whose time has passed is not sent late, also not within the grace: it is marked missed and
    shown as a notification. A reminder both have (the id and the moment it was made) was taken
    over already. A file that cannot be read raises, and both stay as they are."""
    from vaf.core.config import resolve_caller_username
    from vaf.core.data_files import merge_entries
    from vaf.core.secure_store import read_past_a_writer

    def _entries(scope: str) -> List[Any]:
        try:
            items = json.loads(read_past_a_writer(_path(scope)))["reminders"]
        except FileNotFoundError:
            return []
        except (KeyError, TypeError):
            items = None
        if not isinstance(items, list):
            raise ValueError("no list of reminders")
        return items

    def _which(entry: Any) -> Any:
        return (entry.get("id"), entry.get("created_at")) if isinstance(entry, dict) else None

    def _passed(entry: Dict[str, Any]) -> bool:
        try:
            when = datetime.fromisoformat(str(entry.get("fire_at")))
        except ValueError:
            return True
        return when <= _now_like(when)

    if not _path(former).exists():
        return
    name = resolve_caller_username(None, user_scope_id, allow_lookup=True)
    missed = []
    with store_lock("reminders", must=True):
        own, came = _entries(user_scope_id), []
        have = {_which(r) for r in own} - {None}
        for r in _entries(former):
            if _which(r) in have:
                continue
            if isinstance(r, dict):
                r = {**r, "user_scope_id": str(user_scope_id), "username": name}
                if r.get("status") == "pending" and _passed(r):
                    r["status"] = "missed"
                    missed.append(r)
            came.append(r)
        if came:
            _save(user_scope_id, merge_entries(own, came))
        _path(former).unlink()
    for entry in missed:
        _notify(entry, "Reminder missed")


def _user_now(username: Optional[str]) -> datetime:
    try:
        from vaf.core.user_time import user_now
        return user_now(username)
    except Exception:
        return datetime.now()


def _parse_fire_at(fire_at: str, username: Optional[str]) -> Optional[datetime]:
    """Parse 'YYYY-MM-DD HH:MM' (or 'HH:MM' = today) in the OWNER's timezone through the
    shared grammar (vaf.core.user_time.parse_user_datetime). A bare date is not a reminder
    time (there is no minute to fire at), so it stays rejected. Returns an aware datetime
    when the user has a timezone configured, else naive server-local (both compare
    correctly against _now_like below)."""
    try:
        from vaf.core.user_time import parse_user_datetime
        parsed = parse_user_datetime(fire_at, username, now=_user_now(username))
    except Exception:
        return None
    if parsed is None or parsed[1]:
        return None
    return parsed[0]


def _now_like(dt: datetime) -> datetime:
    return datetime.now(timezone.utc).astimezone(dt.tzinfo) if dt.tzinfo else datetime.now()


def create_reminder(
    user_scope_id: Optional[Any],
    username: Optional[str],
    message: str,
    fire_at: str,
) -> Dict[str, Any]:
    """Store a one-shot reminder. Returns {'ok': bool, 'error'|'reminder': ...}."""
    message = (message or "").strip()[:_MAX_MESSAGE_CHARS]
    if not message:
        return {"ok": False, "error": "message must not be empty"}
    when = _parse_fire_at(fire_at, username)
    if when is None:
        return {"ok": False, "error": f"could not parse fire_at {fire_at!r} - use 'YYYY-MM-DD HH:MM'"}
    now = _now_like(when)
    if when <= now:
        return {"ok": False, "error": f"fire_at {when.strftime('%Y-%m-%d %H:%M')} is in the past"}
    if when > now + timedelta(days=MAX_HORIZON_DAYS):
        return {"ok": False, "error": f"fire_at is beyond the {MAX_HORIZON_DAYS}-day horizon"}
    with store_lock("reminders"):
        items = _load(user_scope_id, to_write=True)
        pending = [r for r in items if r.get("status") == "pending"]
        if len(pending) >= MAX_PENDING_PER_USER:
            return {"ok": False, "error": f"pending-reminder cap reached ({MAX_PENDING_PER_USER})"}
        entry = {
            "id": str(uuid.uuid4())[:8],
            "message": message,
            "fire_at": when.isoformat(),
            "created_at": datetime.now().isoformat(),
            "status": "pending",
            "username": (username or "admin").strip() or "admin",
            "user_scope_id": str(user_scope_id) if user_scope_id is not None else None,
        }
        items.append(entry)
        _save(user_scope_id, items)
    return {"ok": True, "reminder": entry}


def list_reminders(user_scope_id: Optional[Any], pending_only: bool = True) -> List[Dict[str, Any]]:
    items = _load(user_scope_id)
    if pending_only:
        items = [r for r in items if r.get("status") == "pending"]
    return sorted(items, key=lambda r: str(r.get("fire_at") or ""))


def cancel_reminder(user_scope_id: Optional[Any], reminder_id: str) -> bool:
    with store_lock("reminders"):
        items = _load(user_scope_id, to_write=True)
        for r in items:
            if r.get("id") == (reminder_id or "").strip() and r.get("status") == "pending":
                r["status"] = "cancelled"
                _save(user_scope_id, items)
                return True
    return False


def _deliver(entry: Dict[str, Any]) -> str:
    """Deliver one due reminder VERBATIM. Returns the resulting status.
    Messenger first (canonical router), Web UI notification as fallback -
    never silently dropped (same contract as automation results)."""
    scope = entry.get("user_scope_id")
    # An entry stored without a name is its scope's, not the local admin's: the delivery
    # picks the messenger and the WhatsApp process by this name.
    from vaf.core.config import resolve_caller_username
    username = resolve_caller_username(entry.get("username"), scope, allow_lookup=True)
    message = str(entry.get("message") or "")
    try:
        from vaf.core.messaging_connections import send_to_main_messenger
        sent, _ch = send_to_main_messenger(scope, username, message)
    except Exception:
        sent = False
    if not sent:
        try:
            from vaf.core.user_notifications import append_notification
            append_notification(scope, kind="automation", title="Reminder",
                                status="success", summary=message[:500])
        except Exception:
            pass
    return "delivered"


def _notify(entry: Dict[str, Any], title: str) -> None:
    try:
        from vaf.core.user_notifications import append_notification
        append_notification(entry.get("user_scope_id"), kind="automation", title=title,
                            status="error", summary=str(entry.get("message") or "")[:500])
    except Exception:
        pass


def _kept(entry: Dict[str, Any]) -> bool:
    """Whether the file keeps this entry: finished ones go after 7 days."""
    if entry.get("status") in ("pending", "sending"):
        return True
    try:
        return datetime.fromisoformat(str(entry.get("created_at"))) > datetime.now() - timedelta(days=7)
    except Exception:
        return False


def _claim_due(scope: Optional[str], tick: datetime) -> "tuple[Optional[Dict[str, Any]], int]":
    """(the account's next reminder due at `tick`, now marked "sending", or None; how many others were
    settled on the way: missed, or left at "sending" by a process that ended)."""
    due, settled, overdue = None, 0, []
    with store_lock("reminders"):
        items = _load(scope)
        for r in items:
            status = r.get("status")
            if status == "sending":
                try:
                    since = datetime.now(timezone.utc) - datetime.fromisoformat(str(r.get("sending_at")))
                    ended = abs(since) > timedelta(minutes=SENDING_MINUTES)
                except Exception:
                    ended = True
                if ended:
                    r["status"] = "missed"
                    overdue.append((r, "Reminder (it may not have reached your messenger)"))
                continue
            if status != "pending":
                continue
            try:
                when = datetime.fromisoformat(str(r.get("fire_at")))
            except Exception:
                r["status"] = "missed"
                settled += 1
                continue
            now = tick.astimezone(when.tzinfo) if when.tzinfo else tick.astimezone().replace(tzinfo=None)
            if when > now:
                continue
            if now - when > timedelta(hours=GRACE_HOURS):
                r["status"] = "missed"
                overdue.append((r, "Reminder missed (backend was offline)"))
                continue
            r["status"] = "sending"
            r["sending_at"] = datetime.now(timezone.utc).isoformat()
            due = dict(r)
            break
        settled += len(overdue)
        if due or settled:
            _save(scope, [x for x in items if _kept(x)])
    for entry, title in overdue:
        _notify(entry, title)
    return due, settled


def _record_outcome(scope: Optional[str], reminder_id: Any, status: str) -> None:
    with store_lock("reminders"):
        items = _load(scope, to_write=True)
        for r in items:
            if r.get("id") == reminder_id and r.get("status") == "sending":
                r["status"] = status
                r["delivered_at"] = datetime.now().isoformat()
                r.pop("sending_at", None)
                _save(scope, items)
                return


def fire_due_reminders() -> int:
    """Scheduler-tick hook: deliver every due pending reminder across all scopes.
    Within GRACE_HOURS after fire_at the reminder is still delivered (backend may
    have been down); older ones are marked missed with an honest notification.
    Never raises. Returns the number of state changes.

    One reminder of each account in turn, so an account with many behind a WhatsApp that does
    not answer delays another account's by one of its sends, not by all. Only what was due when
    the tick began, so reminders that come due while it sends cannot keep it from returning.
    Named boundary: the sends run on the caller's thread, the scheduler's, one after another."""
    changed = 0
    d = _dir()
    if not d.exists():
        return 0
    tick = datetime.now(timezone.utc)
    scopes = [None if p.stem == "local" else p.stem for p in d.glob("*.json")]
    while scopes:
        for scope in list(scopes):
            try:
                due, settled = _claim_due(scope, tick)
                changed += settled
                if due is None:
                    scopes.remove(scope)
                    continue
                changed += 1
                _record_outcome(scope, due.get("id"), _deliver(due))
            except Exception:
                # A file that cannot be written now: nothing of it was sent without its mark.
                if scope in scopes:
                    scopes.remove(scope)
    return changed
