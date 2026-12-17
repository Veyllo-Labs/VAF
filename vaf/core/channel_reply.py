# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Answer on the chat a turn came from, in plain text: one function instead of a chain per
call site.

The runner answered a chat turn by hand in several places (the turn-error reply, the
speaker-confirm ack, the sub-agent drain summary), each an if/elif over the messengers, so
every new chat channel meant another branch at every site. ``reply_to_chat`` is that chain
once: a channel is answered by the address the bridge put into the turn's metadata
(``telegram_chat_id``, ``discord_channel_id``, ``whatsapp_chat_jid``; the Veyllo App by the
account the device row named). The text is sent as given: callers clean it first
(``headless_runner._prepare_channel_outbound``).

Framework, not harness: the per-channel senders are callbacks the bridges register
(``telegram_reply``, ``discord_reply``, ``whatsapp_reply``); without one, nothing is sent.

NAMED BOUNDARY: one per-channel chain is left, the final reply of a turn
(``headless_runner._deliver_channel_reply``): it logs per channel, falls back to the stored
session's WhatsApp jid, and hands the Veyllo App its streamed reply's end, none of which a
plain-text answer does. ``CHAT_ADDRESS_KEYS`` is a per-channel table on purpose (each bridge
sets its own key); a channel added later needs a row there or its own branch, and becomes a
registry field (the address key) once a sixth channel comes.

The pending voice reply: a chat whose person sent a voice note is answered aloud next time,
in the language the note was in. ONE table for both messengers that read replies aloud
(``expect_voice_reply``, ``take_voice_reply``, ``drop_voice_reply``), keyed by channel and the
bridge's own chat key: Telegram's ``chat_id``, WhatsApp's ``"<username>|<jid>"``. The bridges
set and take an entry; the runner drops it when a failed turn answers in text, without
importing a bridge.
"""
from __future__ import annotations

import threading
from typing import Any, Dict, Optional, Tuple

# The metadata key that addresses each channel's chat, in the order a turn without a known
# source is matched (the order the drain has always tried them in).
CHAT_ADDRESS_KEYS = (("telegram", "telegram_chat_id"), ("discord", "discord_channel_id"),
                     ("whatsapp", "whatsapp_chat_jid"))


def chat_source(source: Optional[str], meta: Optional[Dict[str, Any]], *,
                infer: bool = False) -> Optional[str]:
    """The channel to answer on: ``source`` when its address is in ``meta``. With ``infer``
    (a stored session that may predate its ``source`` field) the first channel whose address
    is present answers otherwise."""
    meta = meta or {}
    keys = dict(CHAT_ADDRESS_KEYS)
    if source == "veyllo_app" and meta.get("user_scope_id"):
        # The account's own chat: the device row named the account, the link manager knows
        # its devices.
        return source
    if source in keys and meta.get(keys[source]):
        return source
    if not infer:
        return None
    for name, key in CHAT_ADDRESS_KEYS:
        if meta.get(key):
            return name
    return None


def reply_to_chat(source: Optional[str], meta: Optional[Dict[str, Any]], text: str, *,
                  infer: bool = False) -> bool:
    """Send ``text`` to the chat the turn came from. Whether a sender took it."""
    meta = meta or {}
    text = str(text or "")
    if not text:
        return False
    channel = chat_source(source, meta, infer=infer)
    scope = meta.get("user_scope_id")
    scope = str(scope) if scope else None
    if channel == "telegram":
        from vaf.core.telegram_reply import send_telegram_reply
        return send_telegram_reply(str(meta["telegram_chat_id"]), text) is not False
    if channel == "discord":
        from vaf.core.discord_reply import send_discord_reply
        send_discord_reply(str(meta["discord_channel_id"]), text)
        return True
    if channel == "whatsapp":
        from vaf.core.whatsapp_reply import send_whatsapp_reply
        return bool(send_whatsapp_reply(meta.get("username") or "admin",
                                        str(meta["whatsapp_chat_jid"]), text,
                                        user_scope_id=scope))
    if channel == "veyllo_app":
        from vaf.core.app_link import bridge
        return bridge.send_text(meta, text)
    return False


# (channel, chat key) -> the language of the voice note the next reply answers. An entry per
# chat that sent a voice note and has not been answered yet: bounded by the chats that may
# write in at all.
_voice_reply_pending: Dict[Tuple[str, str], str] = {}
_voice_reply_lock = threading.Lock()


def expect_voice_reply(channel: str, key: str, lang: str) -> None:
    """The next reply on ``channel`` to the chat ``key`` goes out as a voice message in
    ``lang`` (the last voice note wins)."""
    with _voice_reply_lock:
        _voice_reply_pending[(str(channel), str(key))] = str(lang)


def take_voice_reply(channel: str, key: str) -> Optional[str]:
    """The pending voice reply's language for this chat, consumed, or None."""
    with _voice_reply_lock:
        return _voice_reply_pending.pop((str(channel), str(key)), None)


def drop_voice_reply(channel: str, key: str) -> None:
    """Make the next reply to this chat a text again."""
    take_voice_reply(channel, key)
