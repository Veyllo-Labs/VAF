# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Read messages from a Discord chat (the Discord counterpart of read_whatsapp_chat / read_telegram_chat).
"""

from vaf.tools.base import BaseTool


class ReadDiscordChatTool(BaseTool):
    """
    Read messages from a Discord chat. chat_id is optional and defaults to the user's own Discord
    DM, so 'what did we talk about on Discord' works without an id.
    """
    name = "read_discord_chat"
    category    = "discord"
    identity_kwargs = ("user_scope_id", "username")
    permission_level = "read"
    side_effect_class = "none"
    description = (
        "Read past messages from a Discord chat (in/out, with timestamps). "
        "Use when the user asks 'what did we discuss on Discord' or to recall an earlier Discord message. "
        "chat_id is optional — it defaults to the user's own Discord DM. "
        "Use inbox to list chats or find_discord_messages to search."
    )
    parameters = {
        "type": "object",
        "properties": {
            "chat_id": {
                "type": "string",
                "description": "Optional Discord user id (numeric). Defaults to the user's own Discord DM.",
            },
            "limit": {
                "type": "integer",
                "description": "Max messages to return (default 50).",
            },
        },
        "required": [],
    }

    def run(self, **kwargs) -> str:
        username = (kwargs.get("username") or "admin").strip()
        user_scope_id = kwargs.get("user_scope_id")
        chat_id = (kwargs.get("chat_id") or "").strip()
        limit = min(max(int(kwargs.get("limit") or 50), 1), 200)

        # The Discord lane is the local admin's (messaging_connections.get_discord_user_id).
        # A session file is read by id with no owner on it, so the caller is asked for before any
        # chat_id is. One without a scope is the owner only under one of the owner's names.
        from vaf.core.config import is_local_admin_lane, messenger_lane_identity
        if not is_local_admin_lane(user_scope_id) or messenger_lane_identity(user_scope_id, username) is None:
            return "Discord is not connected for this account; it belongs to the machine's admin."

        if not chat_id:
            # Default to the user's own Discord DM.
            try:
                from vaf.core.messaging_connections import get_discord_user_id
                chat_id = str(get_discord_user_id(user_scope_id, username) or "").strip()
            except Exception:
                chat_id = ""
        if not chat_id:
            return (
                "No Discord chat found. The user must have Discord connected "
                "(Settings → Connections → Discord), or pass an explicit chat_id from inbox."
            )

        # Read straight from the authoritative session JSON (always complete — includes the agent's
        # auto-replies that the live write-hooks never recorded), not the derived store index.
        try:
            from vaf.core.discord_history import read_discord_session
        except ImportError as e:
            return f"Discord history unavailable: {e}"

        messages = read_discord_session(chat_id, limit=limit)
        if not messages:
            return f"No Discord messages found for chat {chat_id}. Messages are stored as they arrive."

        lines = []
        for m in reversed(messages):
            body = m.get("body") or ""
            label = "IN" if (m.get("direction") or "in") == "in" else "OUT"
            ts = m.get("ts")
            if ts:
                from datetime import datetime
                ts_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
            else:
                ts_str = "—"
            lines.append(f"[{ts_str}] {label}: {body}")
        return f"Discord chat {chat_id} (last {len(messages)} messages):\n" + "\n".join(lines)
