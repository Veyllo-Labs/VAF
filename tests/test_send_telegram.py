# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import sys
from types import ModuleType, SimpleNamespace

from vaf.core import telegram_send
from vaf.core.config import Config
from vaf.tools.send_telegram import SendTelegramTool


def _install_fake_module(monkeypatch, name: str, **attrs):
    module = ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)


def test_send_telegram_uses_direct_fallback_without_bridge_callback(monkeypatch):
    calls = {}

    def fake_direct(chat_id, text, *, voice_lang=None, file_path=None, raise_unclear=False):
        calls["chat_id"] = chat_id
        calls["text"] = text
        calls["voice_lang"] = voice_lang
        calls["file_path"] = file_path
        return True, ""

    monkeypatch.setattr(
        "vaf.core.messaging_connections.get_telegram_chat_id",
        lambda user_scope_id, username: "12345",
    )
    monkeypatch.setattr("vaf.core.telegram_reply.has_telegram_reply_callback", lambda: False)
    monkeypatch.setattr("vaf.core.telegram_send.send_telegram_message", fake_direct)

    _install_fake_module(
        monkeypatch,
        "vaf.core.outbound_sanitizer",
        sanitize_outgoing_message=lambda text: text,
    )

    appended = []

    class FakeSessionManager:
        def append_background_message(self, session_id, content, **kwargs):
            appended.append((session_id, content, kwargs))

    _install_fake_module(
        monkeypatch,
        "vaf.core.session",
        SessionManager=FakeSessionManager,
    )
    _install_fake_module(
        monkeypatch,
        "vaf.core.user_notifications",
        append_notification=lambda *args, **kwargs: None,
    )

    tool = SendTelegramTool()
    result = tool.run(
        message="Hallo aus der Automation",
        user_scope_id="scope-1",
        username="admin",
    )

    assert result == "Message sent to the user via Telegram."
    assert calls == {
        "chat_id": "12345",
        "text": "Hallo aus der Automation",
        "voice_lang": None,
        "file_path": None,
    }
    # The sent message goes into the chat, which an outbound-first send creates owned by the
    # tool's account. MUTATION: pass user_scope_id=None in the tool's append - red.
    assert appended == [("telegram_12345", "Hallo aus der Automation",
                         {"create": True, "name": "Telegram 12345", "user_scope_id": "scope-1"})]


def test_a_document_with_a_voice_asked_for_is_a_document(monkeypatch, tmp_path):
    """The file goes out and no voice does, and the history and the answer say so. MUTATION: ask
    for the voice first in either place of `SendTelegramTool.run` - red."""
    from vaf.core.outgoing_file import OutgoingFile
    rows, path = [], tmp_path / "f.txt"
    path.write_text("x", encoding="utf-8")
    monkeypatch.setattr("vaf.core.messaging_connections.get_telegram_chat_id", lambda *a: "77")
    monkeypatch.setattr("vaf.tools.send_telegram.outgoing_allowed", lambda p: (OutgoingFile.of(p), p, ""))
    monkeypatch.setattr(telegram_send, "send_telegram_message", lambda *a, **k: (True, ""))
    monkeypatch.setattr("vaf.core.channel_message_store.append_message", lambda **row: rows.append(row))
    monkeypatch.setattr("vaf.core.session.SessionManager.append_background_message", lambda *a, **k: None)
    monkeypatch.setattr("vaf.core.user_notifications.append_notification", lambda *a, **k: None)
    answer = SendTelegramTool().run(message="hi", file_path=str(path), voice_lang="de", username="admin",
                                    user_scope_id="scope-1")
    assert answer == "Message and document f.txt sent to the user via Telegram."
    assert [row["content_type"] for row in rows] == ["document"]


def test_send_telegram_message_posts_to_bot_api(monkeypatch):
    monkeypatch.setattr(
        Config,
        "get",
        staticmethod(
            lambda key, default=None: {
                "enabled": True,
                "verified": True,
                "bot_token": "bot-token",
            }
            if key == "telegram_config"
            else default
        ),
    )

    requests_calls = []

    def fake_post(url, json=None, data=None, files=None, timeout=None):
        requests_calls.append(
            {
                "url": url,
                "json": json,
                "data": data,
                "has_files": files is not None,
                "timeout": timeout,
            }
        )
        return SimpleNamespace(ok=True, status_code=200, text="OK")

    monkeypatch.setattr(telegram_send.requests, "post", fake_post)
    _install_fake_module(monkeypatch, "vaf.core.log_helper", log_telegram_reply=lambda message: None)

    ok, error = telegram_send.send_telegram_message("999", "Testnachricht")

    assert ok is True
    assert error == ""
    assert requests_calls == [
        {
            "url": "https://api.telegram.org/botbot-token/sendMessage",
            "json": {"chat_id": "999", "text": "Testnachricht"},
            "data": None,
            "has_files": False,
            "timeout": 10,
        }
    ]


def test_send_telegram_uses_the_bridge_callback_when_one_is_registered(monkeypatch):
    """In the bridge's process the reply goes through its queue (`send_telegram_reply`), never
    the direct Bot API post. MUTATION: swap the callback branch - red."""
    replies = []

    def no_direct(*args, **kwargs):
        raise AssertionError("posted to the Bot API although the bridge runs here")

    monkeypatch.setattr(
        "vaf.core.messaging_connections.get_telegram_chat_id",
        lambda user_scope_id, username: "12345",
    )
    monkeypatch.setattr("vaf.core.telegram_reply.has_telegram_reply_callback", lambda: True)
    monkeypatch.setattr(
        "vaf.core.telegram_reply.send_telegram_reply",
        lambda chat_id, text, **kwargs: replies.append((chat_id, text, kwargs)) or True,
    )
    monkeypatch.setattr("vaf.core.telegram_send.send_telegram_message", no_direct)
    _install_fake_module(monkeypatch, "vaf.core.outbound_sanitizer", sanitize_outgoing_message=lambda text: text)
    _install_fake_module(monkeypatch, "vaf.core.session", SessionManager=None, Session=None)
    _install_fake_module(monkeypatch, "vaf.core.user_notifications", append_notification=lambda *a, **k: None)

    result = SendTelegramTool().run(message="Hallo", user_scope_id="scope-1", username="admin")

    assert result == "Message sent to the user via Telegram."
    assert replies == [("12345", "Hallo", {"voice_lang": None})]
