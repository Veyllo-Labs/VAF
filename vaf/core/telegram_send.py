# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Telegram send half: the Bot API calls that put a text, a document or a voice reply into a
chat, and the one entry a process without the bridge sends through.

The sibling of ``discord_send``. It needs only the bot token, so it works in every process:
the Telegram bridge's sender thread posts through ``post_text`` and ``send_voice``; every
document, in every process, and the workflow and automation runs outside VAF's server send
through ``send_telegram_message``. Nothing here imports the bridge.

Two senders, two answers to a failure, both deliberate: the bridge's sender loop sends the
text when a voice reply fails (the person asked something and gets the answer either way);
``send_telegram_message`` returns the failure, because its caller is a tool whose result tells
the agent what happened, and a text in place of the asked-for document would be reported as
the document. A document never waits in the bridge's queue, so a failed one is always returned
to the caller and never replaced by its caption.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import tempfile
import time
from contextlib import nullcontext
from typing import Any, Dict, Optional, Tuple

import requests
from urllib3.exceptions import NewConnectionError

from vaf.core.outgoing_file import ArrivalUnknown, OutgoingFile, PartlySent
from vaf.core.whatsapp_send import chunk_whatsapp_text

logger = logging.getLogger("vaf.core.telegram_send")

TELEGRAM_API = "https://api.telegram.org"
# Telegram's limits for one message and for one caption.
TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024
_MARKUP_MARKERS = ("**", "`", "[", "```")


def _log(line: str) -> None:
    try:
        from vaf.core.log_helper import log_telegram_reply
        log_telegram_reply(line)
    except Exception:
        pass


def to_telegram_html(text: str) -> str:
    """
    Convert a small Markdown-like subset to Telegram HTML.
    Supported: **bold**, `inline code`, [label](https://url), and fenced code blocks.
    """
    if not text:
        return ""
    escaped = html.escape(text, quote=False)

    # Fenced code blocks first so inner markers are not transformed.
    escaped = re.sub(
        r"```([\s\S]*?)```",
        lambda m: f"<pre>{m.group(1).strip()}</pre>",
        escaped,
    )
    # Inline links (http/https only).
    escaped = re.sub(
        r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
        lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>',
        escaped,
    )
    # Inline code.
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    # Bold with double-asterisk.
    escaped = re.sub(r"\*\*([^\n*][^*]*?)\*\*", r"<b>\1</b>", escaped)
    return escaped


def text_payload(chat_id: str, text: str) -> Dict[str, Any]:
    """Build sendMessage payload; prefer formatted HTML when markdown markers are present."""
    raw = str(text or "")[:TEXT_LIMIT]
    if any(marker in raw for marker in _MARKUP_MARKERS):
        return {"chat_id": chat_id, "text": to_telegram_html(raw), "parse_mode": "HTML"}
    return {"chat_id": chat_id, "text": raw}


def caption_data(chat_id: str, caption: str) -> Dict[str, Any]:
    """Build sendDocument data with optional HTML parse mode."""
    raw = str(caption or "")[:CAPTION_LIMIT]
    if any(marker in raw for marker in _MARKUP_MARKERS):
        return {"chat_id": chat_id, "caption": to_telegram_html(raw), "parse_mode": "HTML"}
    return {"chat_id": chat_id, "caption": raw}


def _markup_refused(resp: Any) -> bool:
    """Telegram refused the HTML the payload builders made: the retry goes out plain."""
    body = (resp.text or "").lower()
    return (not resp.ok) and ("parse entities" in body or "can't parse" in body)


def _failure(resp: Any) -> str:
    return f"{resp.status_code} {(resp.text or '')[:200]}"


def without_token(text: Any, bot_token: str) -> str:
    """``text`` with the bot token replaced by its name. The Bot API carries the token in the
    URL path, and a requests/urllib3 exception quotes that URL ("Max retries exceeded with
    url: /bot<token>/sendMessage"); the text becomes a tool result the model reads and a log
    line, so the token goes before either sees it, also in its encoded forms: fully
    percent-encoded, and the form requests writes into the URL (``requote_uri``: a space,
    a tab, an umlaut or DEL encoded, ``:`` kept), once more with the hex of each escape in
    upper case as urllib3 normalises it (a stored ``%cd`` reaches the error as ``%CD``)."""
    from urllib.parse import quote

    from requests.utils import requote_uri

    from vaf.core.user_secrets import scrub
    token = bot_token or ""
    requoted = requote_uri(token)
    forms = {token, quote(token, safe=""), requoted,
             re.sub(r"%[0-9a-fA-F]{2}", lambda m: m.group(0).upper(), requoted)}
    out = str(text or "")
    # Longest first, so a form that contains another is replaced whole.
    for form in sorted(forms, key=len, reverse=True):
        out = scrub(out, {"TELEGRAM_BOT_TOKEN": form})
    return out


#: The most one text waits in all when Telegram asks for a pause.
_WAIT_LIMIT = 10.0
#: The seconds after which no further part of a text starts that a file waits behind. The part
#: that runs then may take two tries of 20 s and the pause; with two uploads of the largest file
#: (105 s each, the second when its caption's markup is refused) and a note of 20 s about the text
#: and about the file, a `send_to_user` call takes about 345 s (`SendToUserTool.budget_seconds`).
TEXT_BEFORE_FILE_S = 45.0
#: The seconds one sendMessage has to connect, and again for the answer.
_PART_TIMEOUT = 10


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _asked_wait(resp) -> float:
    """The seconds Telegram asks to wait before this chat takes another message; 0 for none."""
    try:
        return float(resp.json()["parameters"]["retry_after"]) if resp.status_code == 429 else 0.0
    except Exception:
        return 0.0


def _post_part(url: str, chat_id: str, part: str):
    resp = requests.post(url, json=text_payload(chat_id, part), timeout=_PART_TIMEOUT)
    if _markup_refused(resp):
        resp = requests.post(url, json={"chat_id": chat_id, "text": part}, timeout=_PART_TIMEOUT)
    return resp


def _may_have_arrived(error: Exception) -> bool:
    """Whether a request that raised ``error`` may have reached Telegram: it was sent, and the
    answer did not come or broke off. False when no connection was made."""
    if isinstance(error, requests.exceptions.ChunkedEncodingError):
        return True
    if isinstance(error, (requests.ConnectTimeout, requests.exceptions.ProxyError)):
        return False
    reason = getattr(error.args[0] if error.args else None, "reason", None)
    return (isinstance(error, (requests.ConnectionError, requests.ReadTimeout))
            and not isinstance(reason, NewConnectionError))


def post_text(bot_token: str, chat_id: str, text: str, *,
              stop_after_s: Optional[float] = None) -> Tuple[bool, str]:
    """sendMessage, formatted when the text carries markup, and once more as plain text when
    Telegram cannot parse the markup. A text over TEXT_LIMIT goes out in parts, in order; the
    first part that fails ends it. A part Telegram puts off (429) is sent once more after the
    pause it names, when that is at most _WAIT_LIMIT, and no further part starts after
    ``stop_after_s`` when that is given. ``(True, "")`` on success, else
    ``(False, reason)``: ``"<status> <body>"`` (the body cut at 200 characters) or the
    exception's text, with the bot token taken out of it. Raises `PartlySent` with that reason
    when parts before the failed one arrived; it is ``unclear`` when the failed one was sent and
    its answer never came (`_may_have_arrived`).
    NAMED BOUNDARY: a first part without an answer is a plain failure, as every short text is.
    The caller then reports or repeats it, and a second copy is better than a lost message."""
    url = f"{TELEGRAM_API}/bot{bot_token}/sendMessage"
    text = str(text or "")
    # `end`: how much of the text arrived. The parts are pieces of it in order, with nothing but
    # white space left out between them.
    end, spare, unclear, started = 0, _WAIT_LIMIT, False, time.monotonic()
    try:
        for part in chunk_whatsapp_text(text, TEXT_LIMIT) or [""]:
            if end and stop_after_s is not None and time.monotonic() - started > stop_after_s:
                error = "it took too long"
                break
            resp = _post_part(url, chat_id, part)
            wait = _asked_wait(resp)
            if 0 < wait <= spare:
                spare -= wait
                _pause(wait)
                resp = _post_part(url, chat_id, part)
            if not resp.ok:
                error = _failure(resp)
                break
            end = text.find(part, end) + len(part)
        else:
            return True, ""
    except Exception as e:
        error, unclear = without_token(e, bot_token), _may_have_arrived(e)
    if end:
        raise PartlySent(text[:end], error, unclear)
    return False, error


def _upload_timeout(size: int) -> Tuple[float, float]:
    """The seconds for a document of ``size`` bytes: to connect and upload it, and then for the
    answer (urllib3 uploads under the connect timeout). 30 s and one more per MiB, at most 75:
    105 s together with the answer, inside the 120 s a tool call has by default.
    `TEXT_BEFORE_FILE_S` adds up the call that sends a text before it. At the 50 MB limit that asks for about
    5.5 Mbit/s of upload."""
    return min(75.0, 30.0 + size / (1024 * 1024)), 30.0


def post_document(bot_token: str, chat_id: str, caption: str, file_path) -> Tuple[bool, str]:
    """sendDocument with ``caption``, with the same plain retry as ``post_text``. ``file_path``
    is a path or an `OutgoingFile`; each attempt reads the one open file from its start. Same
    result shape as ``post_text``. A file over Telegram's limit is refused before any request:
    building the upload takes twice the file's size in memory. Raises `ArrivalUnknown` when the
    file was uploaded and no answer came; a connection or an upload that fails is a failure."""
    url = f"{TELEGRAM_API}/bot{bot_token}/sendDocument"
    try:
        with OutgoingFile.of(file_path) or nullcontext() as file:
            if not file:
                return False, f"there is no file {os.path.basename(str(file_path))}"
            refusal = file.refusal_for("telegram")
            if refusal:
                return False, refusal
            timeout = _upload_timeout(file.size)
            resp = requests.post(url, data=caption_data(chat_id, caption),
                                 files={"document": (file.name, file.from_start())}, timeout=timeout)
            if _markup_refused(resp):
                resp = requests.post(
                    url, data={"chat_id": chat_id, "caption": str(caption or "")[:CAPTION_LIMIT]},
                    files={"document": (file.name, file.from_start())}, timeout=timeout)
        if resp.ok:
            return True, ""
        return False, _failure(resp)
    except requests.ReadTimeout:
        raise ArrivalUnknown() from None
    except Exception as e:
        return False, without_token(e, bot_token)


async def _send_audio_as_document(bot_token: str, chat_id: str, audio_path: str) -> bool:
    """Fallback: send audio as document if voice conversion fails."""
    try:
        send_url = f"{TELEGRAM_API}/bot{bot_token}/sendDocument"
        with open(audio_path, "rb") as audio_file:
            resp = await asyncio.to_thread(
                requests.post,
                send_url,
                data={"chat_id": chat_id},
                files={"document": ("response.wav", audio_file, "audio/wav")},
                timeout=30,
            )
        return resp.ok
    except Exception as e:
        logger.warning("Voice reply as document failed: %s", without_token(e, bot_token))
        return False


async def send_voice(bot_token: str, chat_id: str, text: str, language: str, *,
                     user_key: Optional[str] = None) -> bool:
    """
    Synthesize TTS audio and send as voice message to Telegram.
    Returns True on success. ``user_key`` is the person the reply waits for in the TTS queue
    (the scope of the chat's sender, which the bridge knows); None waits as nobody in
    particular.
    """
    try:
        # 1. Synthesize via the shared speech client (OGG preferred; the client
        #    already tries container-side and local ffmpeg conversion).
        # Busy or failed audio is None and the caller decides what to send instead.
        from vaf.core import speech_client
        # One sender thread serves every chat: a short wait, then the caller sends the text.
        audio_data = speech_client.synthesize(text, language, want_format="ogg",
                                              user_key=user_key,
                                              deadline_s=speech_client.WAIT_LIVE_S)

        if not audio_data:
            logger.warning("TTS returned no audio")
            return False

        if audio_data[:4] == b"OggS":
            ogg_data = audio_data
        elif audio_data[:4] == b"RIFF":
            # Client could not convert (no ffmpeg): send the WAV as a document.
            with tempfile.NamedTemporaryFile(prefix="vaf_", suffix=".wav", delete=False) as wav_file:
                wav_file.write(audio_data)
                wav_path = wav_file.name
            try:
                return await _send_audio_as_document(bot_token, chat_id, wav_path)
            finally:
                try:
                    os.unlink(wav_path)
                except Exception:
                    pass
        else:
            logger.warning(f"TTS returned unknown format: {audio_data[:10]}")
            return False

        # 2. Send voice message to Telegram
        send_url = f"{TELEGRAM_API}/bot{bot_token}/sendVoice"

        # Create temp file for upload
        with tempfile.NamedTemporaryFile(prefix="vaf_", suffix=".ogg", delete=False) as ogg_file:
            ogg_file.write(ogg_data)
            ogg_path = ogg_file.name

        try:
            with open(ogg_path, "rb") as f:
                resp = await asyncio.to_thread(
                    requests.post,
                    send_url,
                    data={"chat_id": chat_id},
                    files={"voice": ("response.ogg", f, "audio/ogg")},
                    timeout=30,
                )

            if not resp.ok:
                logger.warning(f"Failed to send voice: {resp.status_code} - {resp.text[:200]}")
                return False

            logger.info(f"Voice reply sent to chat {chat_id}")
            return True

        finally:
            try:
                os.unlink(ogg_path)
            except Exception:
                pass

    except Exception as e:
        # No traceback: the exception's own text, which the traceback repeats, can carry the
        # token in the request URL.
        logger.warning("Voice reply error: %s: %s", type(e).__name__, without_token(e, bot_token))
        return False


def send_voice_blocking(bot_token: str, chat_id: str, text: str, language: str, *,
                        user_key: Optional[str] = None) -> bool:
    """``send_voice`` from a thread without an event loop (the bridge's sender thread, a
    tool call): a fresh loop for the one call, closed afterwards."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(send_voice(bot_token, chat_id, text, language,
                                                  user_key=user_key))
    finally:
        loop.close()


def send_telegram_message(
    chat_id: str,
    text: str,
    *,
    voice_lang: Optional[str] = None,
    file_path: "str | OutgoingFile | None" = None,
    raise_unclear: bool = False,
    stop_after_s: Optional[float] = None,
) -> Tuple[bool, str]:
    """
    Send a Telegram message directly via Bot API without relying on the in-process
    bridge callback. This is used by background/subprocess tools that do not share
    the main process callback registry.

    A document or a voice reply that fails is returned as the failure, never replaced by a
    text (see the module docstring). ``file_path`` is a path or an `OutgoingFile`.

    Two outcomes are neither sent nor failed: a document that was uploaded without an answer
    may have arrived, and a long text can break off after its first parts. Both answer
    ``(False, reason)``; with ``raise_unclear=True`` they raise `ArrivalUnknown` and
    `PartlySent` (`vaf.core.outgoing_file`) instead, for a caller that must not repeat them.
    ``stop_after_s``: a long text starts no further part after that many seconds and counts as
    broken off, for a caller with a deadline.
    """
    from vaf.core.channel_secrets import channel_secret
    from vaf.core.config import Config

    telegram_config = Config.get("telegram_config") or {}
    if not isinstance(telegram_config, dict):
        return False, "telegram_config missing or invalid"

    bot_token = channel_secret("telegram")
    if not bot_token:
        return False, "telegram bot token missing"

    if not chat_id or not text:
        return False, "chat_id and text are required"

    try:
        # Any file_path takes the document lane: a file that is gone fails there (the open's
        # error) instead of the text going out alone and reporting success.
        if file_path:
            ok, error = post_document(bot_token, chat_id, text, file_path)
            if ok:
                _log(f"DIRECT document ok chat_id={chat_id} file={os.path.basename(str(file_path))}")
                return True, ""
            _log(f"DIRECT failed chat_id={chat_id} {error}")
            return False, f"Telegram sendDocument failed: {error}"

        if voice_lang:
            # No user_key: the chat's sender scope is known only to the bridge that received
            # its message, and that bridge sends through its own loop, not through here.
            if send_voice_blocking(bot_token, chat_id, text, voice_lang):
                _log(f"DIRECT voice ok chat_id={chat_id} lang={voice_lang}")
                return True, ""
            return False, "Telegram sendVoice failed"

        ok, error = post_text(bot_token, chat_id, text, stop_after_s=stop_after_s)
        if ok:
            _log(f"DIRECT ok chat_id={chat_id}")
            return True, ""
        _log(f"DIRECT failed chat_id={chat_id} {error}")
        return False, f"Telegram sendMessage failed: {error}"
    except (ArrivalUnknown, PartlySent) as e:
        cut = isinstance(e, PartlySent)
        _log(f"DIRECT {'text broke off' if cut else 'document unconfirmed'} chat_id={chat_id}: {e}")
        if raise_unclear:
            raise
        return False, ("Telegram sendMessage failed after the first parts had arrived: " if cut
                       else "Telegram sendDocument failed: ") + str(e)
    except Exception as e:
        error = without_token(e, bot_token)
        _log(f"DIRECT error {type(e).__name__}: {error}")
        return False, error
