# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Last user interaction store for system prompt context.
Persists timestamp, channel (web/telegram/cli), and short preview per user_scope_id.
Used to inject "Last user interaction: X min ago via Telegram; currently in WebUI" into the system prompt.
"""
from pathlib import Path
from typing import Any, Dict, Optional
import functools
import json
import threading
import time
import re

from vaf.core.platform import Platform

# The files in the data folder that hold one entry per account (this one and the thinking_*.json of
# vaf/core/thinking_mode.py) are read, changed and written back whole. Whoever does that holds this
# lock from the read to the write, the deletion of an account included (vaf/core/account_data.py),
# or one account's older copy is written over what another just stored.
# NAMED BOUNDARY: in this process only. A second VAF process, `vaf run` in a terminal beside the
# server, writes them as well (who is waiting for a reply, for one). When both write in the same
# moment one small entry can be lost, or one that was just removed can come back.
SCOPE_FILES = threading.RLock()


def writes_scope_files(fn):
    """The function holds `SCOPE_FILES` from its first line to its last."""
    @functools.wraps(fn)
    def held(*args, **kwargs):
        with SCOPE_FILES:
            return fn(*args, **kwargs)
    return held


PREVIEW_MAX_CHARS = 80
FILENAME = "last_interaction.json"


def _store_path() -> Path:
    """OS-independent path for last_interaction.json (data dir)."""
    return Platform.data_dir() / FILENAME


def _key(user_scope_id: Any) -> str:
    """The account's key (`thinking_mode.scope_storage_key`): the machine owner has one,
    ``default``, however the caller names them."""
    from vaf.core.thinking_mode import scope_storage_key
    return scope_storage_key(user_scope_id)


def _sanitize_preview(text: str, max_len: int = PREVIEW_MAX_CHARS) -> str:
    """Single line, no leading/trailing whitespace, truncated."""
    if not text:
        return ""
    one_line = re.sub(r"\s+", " ", str(text).strip())
    return (one_line[:max_len] + "…") if len(one_line) > max_len else one_line


@writes_scope_files
def update_last_interaction(
    user_scope_id: Optional[Any] = None,
    source: str = "web",
    preview: str = "",
    voice: bool = False,
    session_id: Optional[str] = None,
) -> None:
    """
    Record the last user interaction for the given user (or default).
    Call after a user message has been fully processed (e.g. in headless after chat_step returns),
    so the next turn's system prompt can show "last interaction" and optional "(About: preview)".
    When source is Telegram and the message was a voice message, set voice=True so the prompt
    can show "via Telegram (Sprachnachricht)" and the agent can prefer text for names/emails.

    Args:
        user_scope_id: User scope (UUID or None for single-user).
        source: Channel: "web", "telegram", or "cli".
        preview: The user message, whole: credentials are hidden in it first, then it is
            sanitized and truncated to PREVIEW_MAX_CHARS.
        voice: True if the message was a voice message (e.g. Telegram Sprachnachricht).
        session_id: The chat the interaction happened in. The prompt names the preview as an
            earlier conversation only when it was a DIFFERENT chat: the record is per person,
            so without the chat it labelled a chat's own previous message "previous chat",
            and an agent woken in that chat took its own request for somebody else's.
    """
    try:
        # A credential the person handed over in this chat is not kept as the preview either:
        # one the agent stored as its name, one typed in a credential phrase as [redacted]. The
        # preview is shown in the person's OTHER chats' prompts and their context gauge, and
        # the web chat writes it when the message arrives, before the turn starts: so the
        # message is held here (forget_secrets.hold_typed) and hidden WHOLE, and only then cut,
        # which also keeps a value standing across the cut from being shown in part.
        from vaf.core.forget_secrets import hide, hold_typed
        hold_typed(session_id, preview)
        preview = hide(preview, session_id)
        path = _store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # A corrupt or truncated store must be treated as empty here, NOT abort the
        # update: the overwrite below is the only thing that ever heals the file.
        # With the parse inside the outer try, one truncated write permanently
        # silenced both interaction recording and thinking-mode idle detection.
        data: Dict[str, Dict[str, Any]] = {}
        if path.exists():
            try:
                raw = path.read_text(encoding="utf-8")
                if raw.strip():
                    loaded = json.loads(raw)
                    if isinstance(loaded, dict):
                        data = loaded
            except (json.JSONDecodeError, OSError):
                data = {}
        key = _key(user_scope_id)
        data[key] = {
            "ts": time.time(),
            "source": str(source).strip().lower() or "web",
            "preview": _sanitize_preview(preview),
            "voice": bool(voice),
            "session_id": str(session_id or "").strip(),
        }
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _when(entry: Any) -> Optional[float]:
    """The time of a stored record, or None for one that has none."""
    import math
    try:
        ts = float(entry["ts"])
    except (TypeError, KeyError, ValueError, OverflowError):
        return None
    return ts if math.isfinite(ts) else None


def get_last_interaction(
    user_scope_id: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """
    Return the last recorded interaction for the given user, or None.

    Returns:
        Dict with "ts" (float), "source" (str), "preview" (str), "voice" (bool) and
        "session_id" (str, "" for a record written before chats were recorded), or None.
    """
    try:
        path = _store_path()
        if not path.exists():
            return None
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return None
        data = json.loads(raw)
        key = _key(user_scope_id)
        entries = [data.get(key)]
        if key == "default":
            # The owner's record from before they had one key lies under their scope.
            from vaf.core.config import get_local_admin_scope_id
            entries.append(data.get(str(get_local_admin_scope_id()).strip()))
        entry = max((e for e in entries if _when(e) is not None), key=_when, default=None)
        if not entry:
            return None
        return {
            "ts": float(entry["ts"]),
            "source": str(entry.get("source", "web")),
            "preview": str(entry.get("preview", "")),
            "voice": bool(entry.get("voice", False)),
            "session_id": str(entry.get("session_id") or ""),
        }
    except Exception:
        return None
