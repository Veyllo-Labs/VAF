# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Thinking mode – per-user storage for suggestions produced during thinking runs.
Stored under thinking_suggestions / user_scope_id so data is isolated per user.
"""
import json
import uuid
from pathlib import Path
from datetime import datetime
from typing import List, Optional, Any

from vaf.core.path_jail import safe_entry_name
from vaf.core.platform import Platform
from vaf.core.secure_store import store_lock


def _suggestions_dir(user_scope_id: Optional[str]) -> Path:
    """The account's folder, named by `thinking_mode.scope_data_id`; ``_default`` without one. A
    scope is one plain entry name (`safe_entry_name`, `PathEscape` otherwise), so no caller can
    move the store with a path for a scope."""
    from vaf.core.thinking_mode import scope_data_id
    base = Platform.vaf_dir() / "thinking_suggestions"
    scope = scope_data_id(str(user_scope_id or "").strip() or None)
    return base / (safe_entry_name(scope) if scope else "_default")


def _suggestions_path(user_scope_id: Optional[str]) -> Path:
    return _suggestions_dir(user_scope_id) / "suggestions.json"


def _paths_read(user_scope_id: Optional[str]) -> List[Path]:
    """The account's file, and for the machine owner those under ``_default`` and ``default`` as
    well: entries written without a scope, or under that word for it, before the owner had one
    folder. They stay where they are."""
    from vaf.core.thinking_mode import scope_storage_key
    mine = _suggestions_path(user_scope_id)
    base = Platform.vaf_dir() / "thinking_suggestions"
    owner = scope_storage_key(str(user_scope_id or "").strip() or None) == "default"
    old = [base / name / "suggestions.json" for name in ("_default", "default")] if owner else []
    return [mine] + [path for path in old if path != mine and path.exists()]


@store_lock("thinking_suggestions")
def _change(user_scope_id: Optional[str], suggestion_id: str, field: str, value: Any) -> bool:
    for path in _paths_read(user_scope_id):
        items = _load_suggestions(path)
        for i in items:
            if isinstance(i, dict) and i.get("id") == suggestion_id:
                i[field] = value
                _save_suggestions(path, items)
                return True
    return False


def _load_suggestions(path: Path) -> List[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save_suggestions(path: Path, data: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


@store_lock("thinking_suggestions")
def add_suggestion(
    user_scope_id: Optional[str],
    category: str,
    suggestion: str,
    priority: int = 0,
    action_taken: bool = False,
    status: str = "pending",
    thinking_run_id: Optional[str] = None,
    action_type: Optional[str] = None,
) -> dict:
    """
    Add a thinking suggestion. Returns the created entry with id and timestamp.
    category: automation | user_knowledge | proactive_help | system_health | todo_note
    status: pending | approved | rejected
    action_type: e.g. create_automation | ask_user
    """
    path = _suggestions_path(user_scope_id)
    items = _load_suggestions(path)
    entry = {
        "id": str(uuid.uuid4())[:8],
        "timestamp": datetime.now().isoformat(),
        "category": (category or "proactive_help").strip().lower(),
        "suggestion": (suggestion or "").strip(),
        "priority": int(priority) if priority is not None else 0,
        "action_taken": bool(action_taken),
        "status": (status or "pending").strip().lower(),
        "thinking_run_id": (thinking_run_id or "").strip() or None,
        "action_type": (action_type or "").strip() or None,
    }
    if entry["status"] not in ("pending", "approved", "rejected"):
        entry["status"] = "pending"
    items.append(entry)
    _save_suggestions(path, items)
    return entry


def list_suggestions(
    user_scope_id: Optional[str] = None,
    status: Optional[str] = None,
) -> List[dict]:
    """Return suggestions for the user, optionally filtered by status."""
    items = [i for path in _paths_read(user_scope_id) for i in _load_suggestions(path)]
    items = [i for i in items if isinstance(i, dict) and i.get("id")]
    if status:
        status_lower = str(status).strip().lower()
        items = [i for i in items if (i.get("status") or "pending") == status_lower]
    return sorted(items, key=lambda x: (x.get("timestamp") or ""), reverse=True)


def mark_action_taken(user_scope_id: Optional[str], suggestion_id: str) -> bool:
    """Set action_taken=True for a suggestion by id. Returns True if found."""
    return _change(user_scope_id, suggestion_id, "action_taken", True)


def update_status(user_scope_id: Optional[str], suggestion_id: str, status: str) -> bool:
    """Update status (pending | approved | rejected) for a suggestion by id. Returns True if found."""
    status_lower = (status or "pending").strip().lower()
    if status_lower not in ("pending", "approved", "rejected"):
        return False
    return _change(user_scope_id, suggestion_id, "status", status_lower)
