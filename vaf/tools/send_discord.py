# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Send a proactive message to the user via Discord.
Only available when the user has Discord connected; use main_messenger or user request to decide when to call this tool.
"""
import re
from contextlib import nullcontext

from vaf.core.completion import strip_think_blocks
from vaf.tools.base import BaseTool
from vaf.core.channel_secrets import channel_secret
from vaf.core.outgoing_file import UNCONFIRMED_STEP, ArrivalUnknown
from vaf.tools.filesystem import outgoing_allowed


class SendDiscordTool(BaseTool):
    """
    Send a message to the user via Discord, optionally with a document attachment.
    Use when the user asked you to send them something and they prefer Discord or said "via Discord".
    """
    name = "send_discord"
    category    = "discord"
    identity_kwargs = ("user_role", "user_scope_id", "username")
    # "write", not "read" - the mode names the ROOT SET, not the operation: "read" would
    # make skill files shared by OTHER users attachable to an outgoing message.
    file_access = "write"
    permission_level = "write"
    side_effect_class = "irreversible"
    description = (
        "Send a message to the user via Discord. "
        "Use when the user asked you to send them something (e.g. 'send me the result via Discord' or when main_messenger is Discord). "
        "For documents (invoice, contract, PDF, etc.), pass file_path with the full path to the file."
    )
    parameters = {
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "description": "The message text to send to the user on Discord.",
            },
            "file_path": {
                "type": "string",
                "description": "Optional. Full path to a file to send as document (PDF, DOCX, etc.). Use when user asks for a specific document or when you created one.",
            },
        },
        "required": ["message"]
    }

    def run(self, **kwargs) -> str:
        message = (kwargs.get("message") or "").strip()
        if not message:
            return "No message provided. Pass the message text to send."

        file, path, refusal = outgoing_allowed(kwargs.get("file_path"))
        if refusal:
            return refusal
        if path and not file:
            return f"File not found or not a file: {path}"
        with file or nullcontext():
            return self._send(message, file, kwargs)

    def _send(self, message: str, file, kwargs: dict) -> str:
        refusal = file.refusal_for("discord") if file else ""
        if refusal:
            return f"Failed to send Discord message: {refusal}"
        username = kwargs.get("username") or "admin"
        user_scope_id = kwargs.get("user_scope_id")

        try:
            from vaf.core.messaging_connections import get_discord_user_id
            from vaf.core.discord_send import send_discord_dm
        except ImportError as e:
            return f"Discord send unavailable: {e}"

        user_id = get_discord_user_id(user_scope_id, username)
        if not user_id:
            return (
                "No Discord contact found. "
                "The user must complete Discord setup in Settings → Connections → Discord. "
                "Once verified, you can send proactive messages via Discord."
            )

        bot_token = channel_secret("discord")
        if not bot_token:
            return "Discord bot token missing. Please complete Discord setup in Settings → Connections."

        # Strip the marked reasoning and internal system phrases for clean delivery
        out = re.sub(r"\n{3,}", "\n\n", strip_think_blocks(message or "")).strip()
        try:
            from vaf.core.outbound_sanitizer import sanitize_outgoing_message
            out = sanitize_outgoing_message(out)
        except Exception:
            pass
        if not out:
            return "Message was blocked (contained internal system content). Send a clean user-facing message without any internal context markers."

        unconfirmed = False
        try:
            ok = send_discord_dm(bot_token, user_id, out, chunk=True, file_path=file, raise_unclear=True)
            if not ok:
                return "Failed to send Discord message. Check bot token and user permissions."
        except ArrivalUnknown:
            unconfirmed = True
        except Exception as e:
            return f"Failed to send Discord message: {e}"

        # Append the sent message to the Discord session so the agent has context when the user
        # replies later (mirror of send_telegram). Session key = discord_<user_id> (== author.id).
        # An outbound-first session is created stamped with the owner scope, as
        # _record_outbound in messaging_connections.py does: a scopeless session is
        # admin-only under the ownership gates.
        try:
            from vaf.core.session import SessionManager
            SessionManager().append_background_message(
                f"discord_{user_id}", out, create=True,
                name=f"Discord {user_id}", user_scope_id=user_scope_id,
            )
        except Exception:
            pass

        # Record the outgoing message in the shared channel store so read_discord_chat /
        # find_discord_messages can see it (parallel to the send_telegram out-hook).
        try:
            from vaf.core.channel_message_store import append_message
            from vaf.core.contacts_store import message_channel_username
            append_message(
                username=message_channel_username("discord", username), chat_id=str(user_id), body=out,
                direction="out", content_type=("document" if file else "text"),
                channel="discord", user_scope_id=user_scope_id,
            )
        except Exception:
            pass

        if unconfirmed:
            return (f"Message and document sent to the user via Discord, but they may not have "
                    f"arrived: {file.name}. {UNCONFIRMED_STEP}")

        try:
            from vaf.core.user_notifications import append_notification
            preview = (out[:100] + "…") if len(out) > 100 else out
            append_notification(
                user_scope_id,
                kind="channel_reply",
                title="Message sent via Discord",
                status="success",
                summary=preview,
                channel="Discord",
            )
        except Exception:
            pass

        if file:
            return f"Message and document {file.name} sent to the user via Discord."
        return "Message sent to the user via Discord."
