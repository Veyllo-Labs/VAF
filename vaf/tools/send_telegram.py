# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Send a proactive message to the user via Telegram.
Only available when the user has Telegram connected; use main_messenger or user request to decide when to call this tool.
Supports optional file attachments (e.g. documents, PDFs) when the user asks for a document.
"""

import re
from contextlib import nullcontext

from vaf.core.completion import strip_think_blocks
from vaf.core.outgoing_file import UNCONFIRMED_STEP, ArrivalUnknown
from vaf.tools.base import BaseTool
from vaf.tools.filesystem import outgoing_allowed


class SendTelegramTool(BaseTool):
    """
    Send a message to the user via Telegram, optionally with a document attachment.
    Use when the user asked you to send them something (e.g. a summary, result, notification, or document)
    and they prefer Telegram or said "via Telegram".
    For documents (invoices, contracts, PDFs): pass file_path after creating/finding the file.
    """
    name = "send_telegram"
    category    = "telegram"
    identity_kwargs = ("user_role", "user_scope_id", "username")
    # "write", not "read" - the mode names the ROOT SET, not the operation: "read" would
    # make skill files shared by OTHER users attachable to an outgoing message.
    file_access = "write"
    permission_level = "write"
    side_effect_class = "irreversible"
    description = (
        "Send a message to the user via Telegram. "
        "Use when the user asked you to send them something (e.g. 'send me the result via Telegram' or when main_messenger is Telegram). "
        "For voice messages (Sprachnachricht), pass voice_lang (e.g. 'de', 'en'). "
        "For documents (invoice, contract, PDF, etc.), pass file_path with the full path to the file."
    )
    parameters = {
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "description": "The message text (caption) to send. For documents, use as caption (e.g. 'Here is your invoice'). For voice, this is the text to speak (TTS).",
            },
            "voice_lang": {
                "type": "string",
                "description": "Optional. Language code (e.g. 'de', 'en') to send as voice message (Sprachnachricht). Use when user asks for a voice message via Telegram.",
            },
            "file_path": {
                "type": "string",
                "description": "Optional. Full path to a file to send as document (PDF, DOCX, etc.). Use when user asks for a specific document or when you created one.",
            },
        },
        "required": ["message"],
    }

    def run(self, **kwargs) -> str:
        message = (kwargs.get("message") or "").strip()
        if not message:
            return "No message provided. Pass the message text to send."

        file, path, refusal = outgoing_allowed(kwargs.get("file_path"))
        if refusal:
            return refusal
        with file or nullcontext():
            return self._send(message, file, path, kwargs)

    def _send(self, message: str, file, path: str, kwargs: dict) -> str:
        username = kwargs.get("username") or "admin"
        user_scope_id = kwargs.get("user_scope_id")

        try:
            from vaf.core.messaging_connections import get_telegram_chat_id
            from vaf.core.telegram_reply import has_telegram_reply_callback, send_telegram_reply
            from vaf.core.telegram_send import send_telegram_message
        except ImportError as e:
            return f"Telegram send unavailable: {e}"

        chat_id = get_telegram_chat_id(user_scope_id, username)
        if not chat_id:
            return (
                "No Telegram contact found for this user, or their Telegram is switched off. "
                "The user must have their Telegram account paired in Settings → Connections → Telegram, with the switch on. "
                "Once they are in the whitelist, you can send them proactive messages."
            )

        if path and not file:
            return f"File not found or not a file: {path}"

        # Strip the marked reasoning and internal system phrases for clean delivery
        out = re.sub(r"\n{3,}", "\n\n", strip_think_blocks(message or "")).strip()
        try:
            from vaf.core.outbound_sanitizer import sanitize_outgoing_message
            out = sanitize_outgoing_message(out)
        except Exception:
            pass
        if not out:
            return "Message was blocked (contained internal system content). Send a clean user-facing message without any internal context markers."

        voice_lang = (kwargs.get("voice_lang") or "").strip()
        # A document goes out directly in every process: the result names what became of it, and
        # no open file waits in the bridge's queue.
        unconfirmed = False
        if file or not has_telegram_reply_callback():
            try:
                ok, error = send_telegram_message(
                    chat_id,
                    out[:4096],
                    voice_lang=voice_lang[:2].lower() if voice_lang else None,
                    file_path=file,
                    raise_unclear=True,
                )
            except ArrivalUnknown:
                ok, unconfirmed = True, True
            if not ok:
                return f"Failed to send Telegram message: {error}"
            text_to_send = out[:4096]
        else:
            try:
                text_to_send = out[:4096]
                sent = send_telegram_reply(
                    chat_id,
                    text_to_send,
                    voice_lang=voice_lang[:2].lower() if voice_lang else None,
                )
                if not sent:
                    return (
                        "Failed to send Telegram message: bridge callback did not accept the message "
                        "(callback missing or enqueue failure)."
                    )
            except Exception as e:
                return f"Failed to send Telegram message: {e}"

        # Append the sent message to the Telegram session so when the user replies (e.g. "Danke!"),
        # the agent has context (the proactive message and links) in that session. An
        # outbound-first chat is created owned by this tool's account, as the router's
        # `_record_outbound` does: a chat without an owner is the machine owner's, and a
        # claim at boot would make it so for good.
        try:
            from vaf.core.session import SessionManager
            SessionManager().append_background_message(
                f"telegram_{chat_id}", text_to_send, create=True,
                name=f"Telegram {chat_id}", user_scope_id=user_scope_id,
            )
        except Exception:
            pass  # Do not fail the tool if session append fails

        # Also record the outgoing message in the shared channel store so read_telegram_chat /
        # find_telegram_messages can see it (parallel to the WhatsApp sender path).
        try:
            from vaf.core.channel_message_store import append_message
            append_message(
                username=str(username or "admin"), chat_id=str(chat_id), body=text_to_send,
                direction="out",
                content_type=("document" if file else ("voice" if voice_lang else "text")),
                channel="telegram", user_scope_id=user_scope_id,
            )
        except Exception:
            pass

        if unconfirmed:
            return (f"Message and document sent to the user via Telegram, but they may not have "
                    f"arrived: {file.name}. {UNCONFIRMED_STEP}")

        try:
            from vaf.core.user_notifications import append_notification
            preview = (text_to_send[:100] + "…") if len(text_to_send) > 100 else text_to_send
            append_notification(
                user_scope_id,
                kind="channel_reply",
                title="Message sent via Telegram",
                status="success",
                summary=preview,
                channel="Telegram",
            )
        except Exception:
            pass

        # A document goes out as a document, also when a voice was asked for.
        if file:
            return f"Message and document {file.name} sent to the user via Telegram."
        if voice_lang:
            return "Voice message sent to the user via Telegram."
        return "Message sent to the user via Telegram."
