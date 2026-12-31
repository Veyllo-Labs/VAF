# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Search Discord messages by query (the Discord counterpart of find_telegram_messages).
"""

from vaf.tools.base import BaseTool


class FindDiscordMessagesTool(BaseTool):
    """
    Search Discord messages by query (matches message body and chat name).
    Use when the user asks 'find the Discord message about X' or 'what did I send on Discord'.
    """
    name = "find_discord_messages"
    category    = "discord"
    identity_kwargs = ("user_scope_id", "username")
    permission_level = "read"
    side_effect_class = "none"
    description = (
        "Search past Discord messages by query. Matches message body and chat name. "
        "Use when the user asks 'find the Discord message about the invoice', 'what did I say on Discord about X', etc. "
        "Optional chat_id to limit to one chat. Returns matches with chat_id; use read_discord_chat for the full thread."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search term (e.g. 'invoice', 'meeting', 'tomorrow').",
            },
            "chat_id": {
                "type": "string",
                "description": "Optional. Limit search to this Discord chat id.",
            },
            "limit": {
                "type": "integer",
                "description": "Max matches to return (default 20).",
            },
        },
        "required": ["query"],
    }

    def run(self, **kwargs) -> str:
        username = (kwargs.get("username") or "admin").strip()
        user_scope_id = kwargs.get("user_scope_id")
        query = (kwargs.get("query") or "").strip()
        chat_id = (kwargs.get("chat_id") or "").strip() or None
        limit = min(max(int(kwargs.get("limit") or 20), 1), 100)

        if not query:
            return "query is required (e.g. 'invoice' or 'meeting')."

        # The Discord account is the machine owner's, and so are its messages. A caller without a
        # scope is the owner only under one of the owner's names.
        from vaf.core.config import is_local_admin_lane, messenger_lane_identity
        if not is_local_admin_lane(user_scope_id) or messenger_lane_identity(user_scope_id, username) is None:
            return "Discord is not connected for this account; it belongs to the machine's admin."

        try:
            from vaf.core.channel_message_store import search_messages
        except ImportError as e:
            return f"Message store unavailable: {e}"

        # Re-sync the derived index from the session JSONs so the search sees the full, current
        # history (including auto-replies) before querying.
        try:
            from vaf.core.discord_history import sync_discord_history
            sync_discord_history()
        except Exception:
            pass

        from vaf.core.contacts_store import message_channel_username
        matches = search_messages(message_channel_username("discord", username), query, chat_id=chat_id, limit=limit,
                                  user_scope_id=user_scope_id, channel="discord")
        if not matches:
            scope = f" in chat {chat_id}" if chat_id else ""
            return f"No Discord messages matching '{query}'{scope}. Messages are stored as they arrive."

        lines = []
        for i, m in enumerate(matches, 1):
            chat = m.get("chat_id") or ""
            name = m.get("chat_name") or chat
            body = (m.get("body") or "")[:100]
            if len((m.get("body") or "")) > 100:
                body += "..."
            direction = m.get("direction") or "in"
            arrow = "←" if direction == "in" else "→"
            ts = m.get("ts")
            if ts:
                from datetime import datetime
                ts_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
            else:
                ts_str = "—"
            lines.append(f"{i}. [{arrow}] {name} | {ts_str} | {body}")
        out = f"Found {len(matches)} Discord match(es) for '{query}':\n" + "\n".join(lines)
        out += "\n\nTo read the full chat, use read_discord_chat(chat_id='...') with the chat_id from the list."
        return out
