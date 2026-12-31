# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The messenger send halves live in the engine, and the bridges send through them.

`vaf.core.telegram_send` posts to the Bot API, `vaf.core.whatsapp_send` is the WhatsApp send
entry with its file lane, and `vaf.core.channel_reply` holds the one pending-voice-reply
table; the engine imports nothing from `vaf.api` (tests/test_engine_upward_calls_ratchet.py).
These tests pin the lanes a send takes:

- the Telegram bridge's sender loop posts only through `telegram_send`, and still falls back
  to text when a voice reply fails, while `send_telegram_message` returns the
  failure;
- the WhatsApp bridge registers its in-process sender when it is imported; with a live Node
  a send stays in the process, without one it becomes a request file;
- a request file is checked against the reply rule by the bridge's sender loop unless it
  carries `allow_contact_send: true` or no key at all (a file from an older producer);
- a bridge of an older version, whose state lacks `reply_rule`, is never handed a request
  that relies on the rule: the file lane refuses it with the restart sentence;
- the send tools and the main-messenger delivery work in a process that cannot import
  `vaf.api` at all;
- the WhatsApp ingress hands the runner the chat's store key.

No test reaches a real Bot API, Node process or network: every send is faked."""
import ast
import io
import json
import os
import queue
import random
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.api import telegram_bridge as tg
from vaf.api import whatsapp_bridge as wa
from vaf.core import channel_reply, telegram_send, whatsapp_send
from vaf.core.config import Config
from vaf.core.platform import Platform

ROOT = Path(__file__).resolve().parents[1]
ADMIN_SCOPE = "ab12cd34-0000-4000-8000-0000000000aa"
JID = "491700000042@s.whatsapp.net"


def _no_network(*args, **kwargs):
    raise AssertionError(f"a test reached the network: {args[:1]}")


# -- Telegram -------------------------------------------------------------------------------

@pytest.fixture
def tg_posts(monkeypatch):
    """The engine's three Telegram posts, recorded; a real post anywhere fails the test."""
    calls = []
    outcome = {"text": (True, ""), "document": (True, ""), "voice": True}
    monkeypatch.setattr(telegram_send.requests, "post", _no_network)
    monkeypatch.setattr(telegram_send, "post_text",
                        lambda token, chat, text, **_k: calls.append(("text", chat, text)) or outcome["text"])
    monkeypatch.setattr(telegram_send, "post_document",
                        lambda token, chat, caption, path: calls.append(("document", chat, caption, os.path.basename(str(path))))
                        or outcome["document"])

    async def fake_voice(token, chat, text, lang, *, user_key=None):
        calls.append(("voice", chat, lang, user_key))
        return outcome["voice"]

    monkeypatch.setattr(telegram_send, "send_voice", fake_voice)
    return SimpleNamespace(calls=calls, outcome=outcome)


def _run_telegram_loop(monkeypatch, *items):
    q = queue.Queue()
    for item in items:
        q.put(item)
    q.put(None)
    monkeypatch.setattr(tg, "_outgoing_queue", q)
    tg._sender_loop("token")


def test_telegram_bridge_posts_through_the_engine(monkeypatch, tg_posts):
    """MUTATION: inline a `requests.post(url_message, ...)` back into the loop - red (the
    recorder misses the text, and the source check finds the post)."""
    _run_telegram_loop(monkeypatch, ("77", "hello"), ("77", "spoken", "de"))
    assert tg_posts.calls == [("text", "77", "hello"), ("voice", "77", "de", None)]

    tree = ast.parse((ROOT / "vaf" / "api" / "telegram_bridge.py").read_bytes())
    loop = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_sender_loop")
    posts = [ast.unparse(n) for n in ast.walk(loop) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "post"
             and ast.unparse(n.func.value) == "requests"]
    assert posts == [], "the sender loop posts to Telegram by itself"
    texts = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert not [t for t in texts if "/sendMessage" in t or "/sendDocument" in t], \
        "the bridge builds a sendMessage or sendDocument URL of its own"


def test_the_bridge_falls_back_to_text_and_the_direct_send_does_not(monkeypatch, tmp_path, tg_posts):
    """The sender loop answers a person who asked something, so a failed voice reply still goes
    out as text; `send_telegram_message` is a tool's send and returns the
    failure. MUTATION: drop the loop's fallback, or add one to `send_telegram_message` - red."""
    doc = tmp_path / "invoice.pdf"
    doc.write_bytes(b"%PDF-1.4")
    tg_posts.outcome.update(document=(False, "x"), voice=False)
    _run_telegram_loop(monkeypatch, ("78", "spoken", "de"))
    assert tg_posts.calls == [("voice", "78", "de", None), ("text", "78", "spoken")]

    tg_posts.calls.clear()
    monkeypatch.setattr("vaf.core.channel_secrets.channel_secret", lambda name: "token")
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: {} if key == "telegram_config"
                                                   else default))
    ok, error = telegram_send.send_telegram_message("77", "caption", file_path=str(doc))
    assert ok is False and error == "Telegram sendDocument failed: x"
    ok, error = telegram_send.send_telegram_message("78", "spoken", voice_lang="de")
    assert ok is False and error == "Telegram sendVoice failed"
    assert [c[0] for c in tg_posts.calls] == ["document", "voice"], "the direct send fell back to text"


def test_a_missing_document_is_a_failure_not_a_text(monkeypatch, tmp_path):
    """A file named for the direct send that is gone by then fails the send; the caption does
    not go out alone as if the document had. MUTATION: take the document lane only for an
    existing file - red."""
    posts = []
    monkeypatch.setattr(telegram_send.requests, "post", lambda url, **kw: posts.append(url) or
                        SimpleNamespace(ok=True, status_code=200, text="OK"))
    monkeypatch.setattr("vaf.core.channel_secrets.channel_secret", lambda name: "token")
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: {} if key == "telegram_config"
                                                   else default))
    ok, error = telegram_send.send_telegram_message("77", "here it is", file_path=str(tmp_path / "gone.pdf"))
    assert ok is False and error.startswith("Telegram sendDocument failed:") and "gone.pdf" in error
    assert posts == []


def test_a_pending_voice_reply_is_read_aloud_with_the_senders_scope(monkeypatch, tg_posts):
    """A voice note sets the shared table, the bridge's next reply to that chat consumes it and
    waits in the TTS queue as the sender's scope. MUTATION: take the entry under another key,
    or stop passing the bridge's scope as `user_key` - red."""
    monkeypatch.setitem(tg._voice_reply_scope, "77", "tenant-scope-1")
    channel_reply.expect_voice_reply("telegram", "77", "de")
    try:
        _run_telegram_loop(monkeypatch, ("77", "answer"))
    finally:
        channel_reply.drop_voice_reply("telegram", "77")
    assert tg_posts.calls == [("voice", "77", "de", "tenant-scope-1")]
    assert ("telegram", "77") not in channel_reply._voice_reply_pending


def test_post_text_retries_refused_markup_as_plain_text(monkeypatch):
    """The parse-entities retry moved with the post: one copy for both senders."""
    sent = []

    def fake_post(url, json=None, data=None, files=None, timeout=None):
        sent.append(json)
        if len(sent) == 1:
            return SimpleNamespace(ok=False, status_code=400, text="Bad Request: can't parse entities")
        return SimpleNamespace(ok=True, status_code=200, text="OK")

    monkeypatch.setattr(telegram_send.requests, "post", fake_post)
    assert telegram_send.post_text("token", "77", "**bold") == (True, "")
    assert sent == [{"chat_id": "77", "text": "**bold", "parse_mode": "HTML"},
                    {"chat_id": "77", "text": "**bold"}]
    monkeypatch.setattr(telegram_send.requests, "post",
                        lambda url, **kw: SimpleNamespace(ok=False, status_code=403, text="Forbidden" * 40))
    ok, error = telegram_send.post_text("token", "77", "plain")
    assert ok is False and error == "403 " + ("Forbidden" * 40)[:200]


def test_post_document_retries_refused_markup_as_plain_caption(monkeypatch, tmp_path):
    """The twin of the text retry: a caption Telegram cannot parse goes out once more plain,
    with the whole file again. MUTATION: skip the retry in `post_document` - red; leave out the
    way back to the start - red."""
    doc = tmp_path / "invoice.pdf"
    doc.write_bytes(b"%PDF-1.4")
    sent = []

    def fake_post(url, json=None, data=None, files=None, timeout=None):
        sent.append((url.rsplit("/", 1)[-1], data, files["document"][1].read()))
        if len(sent) == 1:
            return SimpleNamespace(ok=False, status_code=400, text="Bad Request: can't parse entities")
        return SimpleNamespace(ok=True, status_code=200, text="OK")

    monkeypatch.setattr(telegram_send.requests, "post", fake_post)
    assert telegram_send.post_document("token", "77", "**bold", str(doc)) == (True, "")
    assert sent == [("sendDocument", {"chat_id": "77", "caption": "**bold", "parse_mode": "HTML"}, b"%PDF-1.4"),
                    ("sendDocument", {"chat_id": "77", "caption": "**bold"}, b"%PDF-1.4")]


# A synthetic token of the Bot API's shape; the colon is what percent-encoding changes.
_TOKEN = "123456789:AAH-synthetic_bot_token_value_0123456789"


@pytest.mark.parametrize("mib,seconds", [(0, 30), (20, 50), (50, 75)])
def test_a_large_document_gets_more_time_to_upload(monkeypatch, tmp_path, mib, seconds):
    """`requests` uploads a body under the connect timeout. MUTATION: a fixed 30 s in
    `post_document` - red; drop the cap - red."""
    given = []
    monkeypatch.setattr(telegram_send.requests, "post",
                        lambda url, timeout=None, **k: given.append(timeout) or SimpleNamespace(
                            ok=True, status_code=200, text=""))
    path = tmp_path / "f.bin"
    with open(path, "wb") as f:
        f.truncate(mib * 1024 * 1024)
    monkeypatch.setattr("vaf.core.outgoing_file.OutgoingFile.refusal_for", lambda self, channel: "")
    assert telegram_send.post_document("token", "77", "", str(path)) == (True, "")
    assert given == [(seconds, 30)]


@pytest.fixture
def failing_network(monkeypatch):
    """Every Bot API post fails the way requests fails offline: the exception quotes the URL,
    token included, once as sent and once percent-encoded. The lane log is recorded."""
    import requests
    from urllib.parse import quote

    def fake_post(url, **kwargs):
        path = url.split("api.telegram.org", 1)[-1]
        raise requests.exceptions.ConnectionError(
            f"HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries exceeded with "
            f"url: {path} (Caused by NameResolutionError); quoted {quote(path, safe='/')}")

    monkeypatch.setattr(telegram_send.requests, "post", fake_post)
    monkeypatch.setattr("vaf.core.channel_secrets.channel_secret", lambda name: _TOKEN)
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: {} if key == "telegram_config"
                                                   else default))
    lane = []
    monkeypatch.setattr("vaf.core.log_helper.log_telegram_reply", lane.append)
    return lane


def test_a_network_failure_never_carries_the_bot_token(failing_network, monkeypatch, tmp_path, caplog):
    """The token is in the Bot API's URL path, and a requests exception quotes the URL. Neither
    the result the agent reads nor the lane log nor the logger may carry it, on every send.
    MUTATION: return `str(e)` from `post_text` or `post_document`, or log the raw exception
    in `send_voice` or `_send_audio_as_document` - red."""
    from urllib.parse import quote
    doc = tmp_path / "invoice.pdf"
    doc.write_bytes(b"%PDF-1.4")
    forms = (_TOKEN, quote(_TOKEN, safe=""), _TOKEN.split(":", 1)[1])

    results = [telegram_send.send_telegram_message("77", "hello"),
               telegram_send.send_telegram_message("77", "caption", file_path=str(doc)),
               telegram_send.post_text(_TOKEN, "77", "hello"),
               telegram_send.post_document(_TOKEN, "77", "caption", str(doc))]
    assert [ok for ok, _ in results] == [False] * 4
    assert all("[TELEGRAM_BOT_TOKEN]" in error and "Max retries" in error for _, error in results), \
        "the reason itself is gone, not only the token"

    from vaf.core import speech_client
    for audio in (b"OggS-voice", b"RIFF-wave"):   # sendVoice, and the WAV sent as a document
        monkeypatch.setattr(speech_client, "synthesize", lambda *a, audio=audio, **k: audio)
        with caplog.at_level("DEBUG", logger="vaf.core.telegram_send"):
            assert telegram_send.send_voice_blocking(_TOKEN, "77", "spoken", "de") is False

    seen = " ".join([error for _, error in results] + failing_network + [caplog.text])
    assert "sendVoice" in caplog.text and "sendDocument" in caplog.text, "both voice failures were logged"
    assert [f for f in forms if f in seen] == []


@pytest.mark.parametrize("secret", ["ab cdEFGHIJKLMNOPQRSTUVW", "ab%cdEFGHIJKLMNOPQRSTUVW",
                                    "ab%zzEFGHIJKLMNOPQRSTUVW", "ab\u00e4cdEFGHIJKLMNOPQRSTUVW",
                                    "ab\tcdEFGHIJKLMNOPQRSTUVW", "ab\x7fcdEFGHIJKLMNOPQRSTUVW",
                                    "ab/cdEFGHIJKLMNOPQRSTUVW", "ab?cdEFGHIJKLMNOPQRSTUVW"])
def test_a_stored_token_outside_the_bot_api_alphabet_is_scrubbed_as_requests_writes_it(secret):
    """The settings route stores a token with a space, an umlaut, a tab, DEL or a `%` in it,
    and requests writes such a token into the URL in its own form (`requote_uri`), which
    urllib3 then normalises (`%cd` becomes `%CD`). The failure text quotes that form, so the
    scrub must know it. The oracle is the path the two libraries really build, without a
    network. MUTATION: drop the `requote_uri` forms from `without_token` - red for the space,
    umlaut, tab and DEL rows; drop only the upper-casing - red for the `%cd` row."""
    import requests
    import urllib3

    token = f"123456:{secret}"
    url = f"{telegram_send.TELEGRAM_API}/bot{token}/sendMessage"
    path = urllib3.util.parse_url(requests.Request("POST", url).prepare().url).request_uri
    error = f"Max retries exceeded with url: {path} (Caused by NewConnectionError)"
    scrubbed = telegram_send.without_token(error, token)
    assert "/bot[TELEGRAM_BOT_TOKEN]/sendMessage" in scrubbed
    assert "EFGHIJKLMNOPQRSTUVW" not in scrubbed


def test_a_failed_download_logs_no_bot_token(monkeypatch, caplog):
    """The bridge's two downloads (a voice note, a file) fail the same way, and their log line
    carries neither the token nor a traceback that repeats it. MUTATION: log the raw
    exception, or go back to `logger.exception`, in either - red."""
    import asyncio
    import requests

    def fake_get(url, **kwargs):
        raise requests.exceptions.ConnectionError(f"Max retries exceeded with url: {url}")

    monkeypatch.setattr(tg.requests, "get", fake_get)
    with caplog.at_level("DEBUG", logger=tg.logger.name):
        assert asyncio.run(tg._download_telegram_file(_TOKEN, "file-1")) is None
        assert asyncio.run(tg._transcribe_voice(_TOKEN, "voice-1", user_scope_id=ADMIN_SCOPE)) == (None, None)
    assert "getFile" in caplog.text and caplog.text.count("[TELEGRAM_BOT_TOKEN]") == 2
    assert _TOKEN.split(":", 1)[1] not in caplog.text
    assert [r for r in caplog.records if r.exc_info] == [], "a traceback repeats the URL"


# -- the pending voice reply ----------------------------------------------------------------

_REMOVED_TELEGRAM = ("send_telegram_message_direct", "_to_telegram_html", "_telegram_text_payload",
                     "_telegram_caption_data", "_send_voice_reply", "_send_audio_as_document",
                     "_voice_reply_pending", "_voice_reply_lock")
_REMOVED_WHATSAPP = ("send_whatsapp_with_confirmation", "_ipc_base_dir", "_ipc_requests_dir",
                     "_ipc_results_dir", "_ipc_state_path", "_ensure_ipc_dirs", "_write_json_atomic",
                     "_read_bridge_state", "_wait_for_external_send_result", "_sent_text", "SENT_TEXTS",
                     "SEND_UNCONFIRMED", "NO_ACCOUNT_FOR_REQUEST", "_voice_reply_pending",
                     "_voice_reply_lock")


def test_the_whatsapp_ingress_flush_sets_the_shared_table(monkeypatch):
    """MUTATION: leave a dict of its own in the bridge and write there - red."""
    added = []
    monkeypatch.setattr(wa, "TaskQueue", lambda: SimpleNamespace(add=lambda **kw: added.append(kw)))
    key = f"alice|{JID}"
    monkeypatch.setitem(wa._wa_pending, key, {
        "session_id": "s", "username": "alice", "from_jid": JID, "body": "hallo", "parts": 1,
        "voice_lang": "tr", "metadata": {}, "timer": None})
    try:
        wa._wa_flush(key)
        assert channel_reply._voice_reply_pending.get(("whatsapp", key)) == "tr"
    finally:
        channel_reply.drop_voice_reply("whatsapp", key)
    assert len(added) == 1


# -- the WhatsApp entry and its two lanes ---------------------------------------------------

def test_bridge_registers_its_sender():
    """Importing the bridge registers its in-process sender, and none of the moved names is
    left in either bridge (no alias). MUTATION: delete the registration line; leave an alias
    `send_whatsapp_with_confirmation = ...` - red."""
    assert whatsapp_send._in_process_sender is wa._send_in_process
    assert [n for n in _REMOVED_WHATSAPP if hasattr(wa, n)] == []
    assert [n for n in _REMOVED_TELEGRAM if hasattr(tg, n)] == []


@pytest.fixture
def admin_node(monkeypatch, tmp_path):
    """The admin's Node runs in this process (its stdin recorded), a bridge runs, and every
    chat may be answered unless a test says otherwise."""
    state = {"local_admin_scope_id": ADMIN_SCOPE, "local_admin_username": "admin",
             "whatsapp_config": {"enabled": True}}
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "app")
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: state.get(key, default)))
    monkeypatch.setattr("vaf.core.config.scope_id_for_username",
                        lambda name: ADMIN_SCOPE if str(name or "") == "admin" else None)
    written = io.StringIO()
    monkeypatch.setattr(wa, "_processes", {"admin": SimpleNamespace(stdin=written, poll=lambda: None)})
    monkeypatch.setattr(wa, "_scope_by_user", {"admin": ADMIN_SCOPE})
    monkeypatch.setattr(wa, "_bridge_thread", SimpleNamespace(is_alive=lambda: True))
    monkeypatch.setattr(wa, "_outgoing_queue", queue.Queue())
    monkeypatch.setattr(wa, "_pending_sends", {})
    monkeypatch.setattr(wa, "_taken_sends", set())
    monkeypatch.setattr(wa, "_withdrawn_sends", set())
    monkeypatch.setattr(wa, "_external_pending_results", {})
    monkeypatch.setattr(wa, "_lid_mappings", {})
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *a, **k: None)
    asked = []

    def reply_rule(username, chat_jid, user_scope_id=None):
        asked.append((username, chat_jid, user_scope_id))
        return rule["allowed"]

    rule = {"allowed": True}
    monkeypatch.setattr(wa, "_is_reply_allowed", reply_rule)
    # The bridge's own writer, so the file lane reads what a current bridge writes.
    wa._write_bridge_state(True)
    return SimpleNamespace(written=written, asked=asked, rule=rule)


def _requests():
    whatsapp_send.ensure_ipc_dirs()
    return sorted(whatsapp_send.ipc_requests_dir().glob("*.json"))


def _sent_to_node(node):
    return [json.loads(line) for line in node.written.getvalue().splitlines()]


def test_a_live_node_in_this_process_takes_the_send_without_a_file(admin_node):
    """MUTATION: return None from `_send_in_process` unconditionally - a file appears - red."""
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=0.05, user_scope_id=ADMIN_SCOPE)
    assert out == whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN), "nobody drains the queue here"
    item = wa._outgoing_queue.get_nowait()
    assert item[:3] == ("admin", JID, "hi") and item[8] == ADMIN_SCOPE
    assert _requests() == []


@pytest.mark.parametrize("taken", [False, True], ids=["nobody-took-it", "the-loop-has-it"])
def test_a_send_given_up_in_this_process_is_not_sent_later(admin_node, monkeypatch, taken):
    """The sender stops waiting while its message lies on the queue: it says "not sent", and the
    sender loop, whenever it gets there, writes nothing. Once the loop has it, the answer is "no
    confirmation". MUTATION: leave the message on the queue without marking it withdrawn - the
    first row goes red. MUTATION: answer "not sent" although the loop had it - the second."""
    if taken:
        from whatsapp_node_double import SendingQueue
        monkeypatch.setattr(wa, "_outgoing_queue", SendingQueue())
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=0.05, user_scope_id=ADMIN_SCOPE)
    if taken:
        assert out == whatsapp_send.SEND_UNCONFIRMED and len(_sent_to_node(admin_node)) == 1
        # The delivery hears it from this sender too, not only from a constant.
        from vaf.core.messaging_connections import _via_whatsapp
        from vaf.core.outgoing_file import ArrivalUnknown
        monkeypatch.setattr(whatsapp_send, "LONGEST_WAIT", 0.05)
        with pytest.raises(ArrivalUnknown):
            _via_whatsapp("admin", JID, ADMIN_SCOPE)[0]("hi")
    else:
        assert out == whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN)
        wa._outgoing_queue.put(None)
        wa._sender_loop(wa._outgoing_queue, threading.Event())
        assert _sent_to_node(admin_node) == []
    assert not wa._withdrawn_sends and not wa._taken_sends


def _consume_one(seen, success=True, error=""):
    """Play the bridge's consumer once: take the request file, answer it."""
    deadline = time.time() + 5
    while time.time() < deadline:
        found = _requests()
        if found:
            data = json.loads(found[0].read_bytes())
            found[0].unlink()
            seen.append(data)
            whatsapp_send.write_json_atomic(Path(data["response_path"]),
                                            {"success": success, "error": error, "updated_at": time.time()})
            return
        time.sleep(0.02)


@pytest.mark.parametrize("allow_contact_send", [False, True])
def test_without_a_registered_sender_the_send_becomes_a_request_file(admin_node, monkeypatch,
                                                                     allow_contact_send):
    """A process without the bridge (no sender registered) writes the request the running
    bridge consumes, with the scope, the name and whether the reply rule applies. MUTATION:
    drop `user_scope_id` or `allow_contact_send` from the request - red."""
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    seen = []
    consumer = threading.Thread(target=_consume_one, args=(seen,), daemon=True)
    consumer.start()
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=5.0, user_scope_id=ADMIN_SCOPE,
                                               allow_contact_send=allow_contact_send)
    consumer.join(5)
    assert out == "Message sent via WhatsApp."
    assert [(d["username"], d["user_scope_id"], d["allow_contact_send"]) for d in seen] == [
        ("admin", ADMIN_SCOPE, allow_contact_send)]
    assert wa._outgoing_queue.empty() and admin_node.asked == [], "the producer asked the rule itself"


def test_the_in_process_sender_refuses_a_chat_the_reply_rule_refuses(admin_node):
    """With the account's Node in this process, the sender asks the reply rule (under the
    send's scope) before anything is queued or written; `allow_contact_send` skips it.
    MUTATION: drop the rule check in `_send_in_process` - red."""
    admin_node.rule["allowed"] = False
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=0.05, user_scope_id=ADMIN_SCOPE)
    assert out == whatsapp_send.REPLY_NOT_ALLOWED
    assert admin_node.asked == [("admin", JID, ADMIN_SCOPE)]
    assert wa._outgoing_queue.empty() and _requests() == []

    admin_node.asked.clear()
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=0.05, user_scope_id=ADMIN_SCOPE,
                                               allow_contact_send=True)
    assert out == whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN) and admin_node.asked == []
    assert wa._outgoing_queue.get_nowait()[:3] == ("admin", JID, "hi")
    assert _requests() == []


def test_without_a_live_node_here_the_bridge_that_has_one_decides(admin_node, monkeypatch):
    """The reply rule resolves an @lid also through the mappings the Nodes report to the
    bridge that runs them, so a process whose Node for the account is not alive leaves the
    decision to the bridge that consumes the request file: no local refusal, the request
    carries `allow_contact_send: false`.
    MUTATION: ask the rule before looking for the live Node - red."""
    monkeypatch.setattr(wa, "_processes", {"admin": SimpleNamespace(stdin=io.StringIO(), poll=lambda: 1)})
    admin_node.rule["allowed"] = False
    seen = []
    consumer = threading.Thread(target=_consume_one, args=(seen,), daemon=True)
    consumer.start()
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=5.0, user_scope_id=ADMIN_SCOPE)
    consumer.join(5)
    assert out == "Message sent via WhatsApp." and admin_node.asked == []
    assert [d["allow_contact_send"] for d in seen] == [False]


# -- the reply rule on a request file -------------------------------------------------------

_ABSENT = object()


def _file_request_pass(node, value, req_id):
    """Write one request file carrying `allow_contact_send` = `value` (or no key), run one
    sender-loop pass over it, and return (whom the rule was asked about, under which scope;
    the result file; what the Node was told)."""
    response = whatsapp_send.ipc_results_dir() / f"{req_id}.json"
    request = {"req_id": req_id, "username": "admin", "chat_jid": JID, "text": "hi",
               "voice_path": "", "document_path": "", "response_path": str(response),
               "origin": "", "user_scope_id": ADMIN_SCOPE}
    if value is not _ABSENT:
        request["allow_contact_send"] = value
    whatsapp_send.ensure_ipc_dirs()
    (whatsapp_send.ipc_requests_dir() / f"{time.time_ns()}_{req_id}.json").write_text(
        json.dumps(request), encoding="utf-8")
    item = wa._dequeue_external_send_request()
    assert item is not None
    q = queue.Queue()
    q.put(item)
    q.put(None)
    node.asked.clear()
    node.written.seek(0)
    node.written.truncate()
    wa._sender_loop(q, threading.Event())
    result = json.loads(response.read_bytes()) if response.exists() else None
    return list(node.asked), result, _sent_to_node(node)


@pytest.mark.parametrize("value", [_ABSENT, True, False, "no", 0, None, 1, "true"],
                         ids=["absent", "true", "false", "no", "zero", "null", "one", "string-true"])
def test_file_request_reply_gate(admin_node, value):
    """The bridge asks the reply rule for a request file unless it says exactly `true` or has
    no key (an older producer checked); a refusal reaches the caller word for word, and nothing
    reaches the Node. The rule is asked under the request's scope, not one resolved from the
    name. MUTATION: treat any truthy value as allowed ("no" passes); check legacy files;
    prefix the refusal; ask without `user_scope_id` - red."""
    admin_node.rule["allowed"] = False
    asked, result, to_node = _file_request_pass(admin_node, value, "rq")
    if value is _ABSENT or value is True:
        assert asked == [] and result is None
        assert [c["text"] for c in to_node] == ["hi"]
        return
    assert asked == [("admin", JID, ADMIN_SCOPE)] and to_node == []
    assert result["success"] is False and result["error"] == whatsapp_send.REPLY_NOT_ALLOWED
    # The caller's wait hands the refusal back as it is, without the delivery-failure prefix.
    whatsapp_send.write_json_atomic(whatsapp_send.ipc_results_dir() / "again.json", result)
    assert whatsapp_send.wait_for_external_send_result(
        whatsapp_send.ipc_results_dir() / "again.json", timeout=1.0) == whatsapp_send.REPLY_NOT_ALLOWED


@pytest.mark.parametrize("answer,told", [
    ({"unconfirmed": True, "error": "Document send timeout after 30s"}, whatsapp_send.SEND_UNCONFIRMED),
    ({"unconfirmed": False, "error": "stream closed"},
     "WhatsApp could not deliver the message: stream closed")])
@pytest.mark.parametrize("lane", ["in process", "request file"])
def test_the_nodes_own_timeout_is_no_failure(admin_node, monkeypatch, lane, answer, told):
    """The Node's answer through the real dispatcher, on both lanes. MUTATION: leave `unconfirmed`
    out in `_dispatch_bridge_event` - red; put the prefix before `SEND_UNCONFIRMED` in
    `failure_text` - red."""
    if lane == "request file":
        monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    out = []
    caller = threading.Thread(target=lambda: out.append(whatsapp_send.send_with_confirmation(
        "admin", JID, "hi", timeout=5.0, user_scope_id=ADMIN_SCOPE)), daemon=True)
    caller.start()
    item, deadline = None, time.time() + 5
    while item is None and time.time() < deadline:
        if lane == "request file":
            item = wa._dequeue_external_send_request()
        else:
            item = None if wa._outgoing_queue.empty() else wa._outgoing_queue.get_nowait()
        time.sleep(0.01)
    q = queue.Queue()
    q.put(item)
    q.put(None)
    wa._sender_loop(q, threading.Event())
    [command] = _sent_to_node(admin_node)
    wa._dispatch_bridge_event("admin", ADMIN_SCOPE, "send_result",
                              {"req_id": command["req_id"], "success": False, **answer})
    caller.join(5)
    assert out == [told]


def test_an_allowed_file_request_is_checked_and_sent(admin_node):
    admin_node.rule["allowed"] = True
    asked, result, to_node = _file_request_pass(admin_node, False, "ok")
    assert asked == [("admin", JID, ADMIN_SCOPE)] and result is None
    assert [c["text"] for c in to_node] == ["hi"]


def _draw(rng):
    kind = rng.randrange(8)
    if kind == 0:
        return _ABSENT
    if kind == 1:
        return rng.choice([True, False])
    if kind == 2:
        return rng.randint(-3, 3)
    if kind == 3:
        return rng.choice([0.0, 1.0, -1.5, 2.5])
    if kind == 4:
        return rng.choice(["", "true", "True", "false", "yes", "1", " true", "no"])
    if kind == 5:
        return None
    if kind == 6:
        return rng.choice([[], [True], [1, 2]])
    return rng.choice([{}, {"a": True}, {"allow": 1}])


def test_the_reply_gate_fuzzed(admin_node):
    """Seeded draw over JSON values (and a missing key), one sender-loop pass each. Oracle:
    the rule is asked unless the key is absent or the value is exactly `true`."""
    rng = random.Random(635)
    admin_node.rule["allowed"] = False
    mismatches = []
    for n in range(300):
        value = _draw(rng)
        asked, result, to_node = _file_request_pass(admin_node, value, f"f{n}")
        expected = not (value is _ABSENT or value is True)
        refused = bool(result) and result.get("error") == whatsapp_send.REPLY_NOT_ALLOWED
        if bool(asked) != expected or refused != expected or bool(to_node) == expected:
            mismatches.append((n, value, asked, result, to_node))
    assert mismatches == []


# -- a bridge of an older version -----------------------------------------------------------

# What every released bridge up to the marker wrote: no `reply_rule`, and a sender loop that
# sends a request file without asking the rule.
def _older_bridge_state(running=True):
    whatsapp_send.write_json_atomic(whatsapp_send.ipc_state_path(),
                                    {"running": running, "usernames": ["admin"] if running else [],
                                     "updated_at": time.time()})


def test_the_bridge_state_says_its_sender_loop_asks_the_reply_rule(admin_node):
    """The bridge writes the marker with every state, a stopped run included: it is a property
    of the writer's version. MUTATION: drop the key from `_write_bridge_state` - red."""
    for running in (True, False):
        wa._write_bridge_state(running)
        raw = json.loads(whatsapp_send.ipc_state_path().read_bytes())
        assert raw["running"] is running
        assert raw[whatsapp_send.STATE_REPLY_RULE] is True
        assert whatsapp_send.read_bridge_state()["reply_rule"] is True


@pytest.mark.parametrize("value", [_ABSENT, True, False, "true", 1, None, {}],
                         ids=["absent", "true", "false", "string-true", "one", "null", "dict"])
def test_only_json_true_marks_a_bridge_that_asks_the_rule(admin_node, value):
    """MUTATION: `bool(data.get(...))` ("true" and 1 pass); `data.get(...) is not False` (a
    missing key passes) - red."""
    state = {"running": True, "usernames": ["admin"], "updated_at": time.time()}
    if value is not _ABSENT:
        state[whatsapp_send.STATE_REPLY_RULE] = value
    whatsapp_send.write_json_atomic(whatsapp_send.ipc_state_path(), state)
    assert whatsapp_send.read_bridge_state()["reply_rule"] is (value is True)


@pytest.mark.parametrize("raw", [b"[1, 2]", b"{not json", None], ids=["list", "broken", "no-file"])
def test_a_state_file_that_is_no_dict_marks_no_bridge(admin_node, raw):
    path = whatsapp_send.ipc_state_path()
    if raw is None:
        path.unlink()
    else:
        path.write_bytes(raw)
    state = whatsapp_send.read_bridge_state()
    assert state["running"] is False and state["reply_rule"] is False


def test_an_older_server_is_not_handed_a_send_that_needs_the_reply_rule(admin_node, monkeypatch):
    """A process without the bridge, next to a server that still runs the older version:
    the request would be sent unchecked, so none is written and the rule is not asked here.
    MUTATION: remove the gate in `send_with_confirmation` (a request file appears) - red."""
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    _older_bridge_state()
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=0.2, user_scope_id=ADMIN_SCOPE)
    assert out == whatsapp_send.SERVER_WITHOUT_REPLY_RULE
    assert _requests() == [] and admin_node.asked == []


def test_an_older_server_still_takes_a_send_to_a_named_number(admin_node, monkeypatch):
    """A send to a named number skips the rule on every lane, so an older server sends it as
    before. MUTATION: gate on the marker alone - red."""
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    _older_bridge_state()
    seen = []
    consumer = threading.Thread(target=_consume_one, args=(seen,), daemon=True)
    consumer.start()
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=5.0, user_scope_id=ADMIN_SCOPE,
                                               allow_contact_send=True)
    consumer.join(5)
    assert out == "Message sent via WhatsApp."
    assert [d["allow_contact_send"] for d in seen] == [True]


def test_the_in_process_lane_ignores_the_marker(admin_node):
    """In the bridge's own process the sender asks the rule itself, whatever the state file
    says. MUTATION: move the gate above the in-process sender - red."""
    _older_bridge_state()
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=0.05, user_scope_id=ADMIN_SCOPE)
    assert out == whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN)
    assert wa._outgoing_queue.get_nowait()[:3] == ("admin", JID, "hi")
    assert wa._outgoing_queue.empty()
    assert admin_node.asked == [("admin", JID, ADMIN_SCOPE)] and _requests() == []

    admin_node.asked.clear()
    admin_node.rule["allowed"] = False
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=0.05, user_scope_id=ADMIN_SCOPE)
    assert out == whatsapp_send.REPLY_NOT_ALLOWED
    assert admin_node.asked == [("admin", JID, ADMIN_SCOPE)]
    assert wa._outgoing_queue.empty() and _requests() == []


def test_a_stopped_bridge_is_reported_before_the_restart_refusal(admin_node, monkeypatch):
    """MUTATION: move the gate before the running check - red."""
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    _older_bridge_state(running=False)
    out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=1.0, user_scope_id=ADMIN_SCOPE)
    assert out.startswith("WhatsApp bridge is not running.")
    assert _requests() == []


def test_the_tool_reports_the_restart_refusal_as_not_sent(admin_node, monkeypatch):
    """`send_whatsapp` without `to_phone` against an older server: the refusal reaches the
    agent as it is, and the outward hold keeps the draft. MUTATION: a refusal text that starts
    with "Message sent"; remove the gate - red."""
    from vaf.core.outbound_hold import delivery_outcome
    from vaf.tools.send_whatsapp import SendWhatsAppTool
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    monkeypatch.setattr("vaf.core.messaging_connections.get_whatsapp_chat_jid", lambda scope, user: JID)
    monkeypatch.setattr(whatsapp_send, "wait_for_external_send_result",
                        lambda *a, **k: "Message sent via WhatsApp.")
    _older_bridge_state()
    tool = SendWhatsAppTool()
    out = tool.run(message="hello", username="admin", user_scope_id=ADMIN_SCOPE)
    assert out == whatsapp_send.SERVER_WITHOUT_REPLY_RULE
    assert delivery_outcome(tool, out) == "failed"
    assert _requests() == [] and admin_node.asked == []


_RUNNING_DRAWS = (True, False, 1, 0, "x", None, _ABSENT)
_MARKER_DRAWS = (True, False, "true", 1, 1.0, 0, None, [], {}, "", _ABSENT)


def test_the_marker_gate_fuzzed(admin_node, monkeypatch):
    """Seeded draw over the state file (`running`, `reply_rule`, its shape) and
    `allow_contact_send`. Oracle: a request is written exactly when the file is a dict,
    `running` is truthy and either `allow_contact_send` is true or the marker is JSON true; it
    carries `bool(allow_contact_send)`; with a truthy `running`, the answer is the restart
    sentence exactly when nothing was written. `VAF_FUZZ_DRAWS` raises the draw count outside
    the suite, `VAF_FUZZ_SEED` changes the seed."""
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "200"))
    rng = random.Random(int(os.environ.get("VAF_FUZZ_SEED", "641")))
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    monkeypatch.setattr(whatsapp_send, "wait_for_external_send_result", lambda *a, **k: "consumer answered")
    path = whatsapp_send.ipc_state_path()
    mismatches = []
    for n in range(draws):
        shape = rng.randrange(10)
        running = rng.choice(_RUNNING_DRAWS)
        marker = rng.choice(_MARKER_DRAWS)
        contact = rng.choice([False, True])
        state = {"usernames": ["admin"], "updated_at": 1.0}
        if running is not _ABSENT:
            state["running"] = running
        if marker is not _ABSENT:
            state[whatsapp_send.STATE_REPLY_RULE] = marker
        if shape == 0:
            path.write_bytes(json.dumps([state]).encode())
        elif shape == 1:
            path.write_bytes(b'{"running": true, "reply_rule": tr')
        else:
            path.write_bytes(json.dumps(state).encode())
        is_dict = shape >= 2
        live = is_dict and running is not _ABSENT and bool(running)
        expected = live and (contact or marker is True)
        out = whatsapp_send.send_with_confirmation("admin", JID, "hi", timeout=0.01,
                                                   user_scope_id=ADMIN_SCOPE, allow_contact_send=contact)
        found = _requests()
        written = [json.loads(f.read_bytes()) for f in found]
        for f in found:
            f.unlink()
        ok = bool(written) == expected
        if written:
            ok = ok and [w["allow_contact_send"] for w in written] == [contact]
        if live:
            ok = ok and (out == whatsapp_send.SERVER_WITHOUT_REPLY_RULE) == (not expected)
            ok = ok and out in (whatsapp_send.SERVER_WITHOUT_REPLY_RULE, "consumer answered")
        else:
            ok = ok and out.startswith("WhatsApp bridge is not running.")
        if not ok:
            mismatches.append((n, shape, running, marker, contact, out, written))
    assert mismatches == [], mismatches[:5]


# -- a process that cannot import vaf.api ---------------------------------------------------

_CHILD = textwrap.dedent('''
    import importlib.abc, json, sys
    from pathlib import Path

    class _NoProduct(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "vaf.api" or name.startswith("vaf.api."):
                raise ImportError("vaf.api is not importable in this process")
            return None

    sys.meta_path.insert(0, _NoProduct())
    data_dir = Path(sys.argv[1])

    import requests
    posted = []

    def fake_post(url, json=None, data=None, files=None, timeout=None):
        posted.append(url.split("/")[-1])
        return type("R", (), {"ok": True, "status_code": 200, "text": "OK"})()

    requests.post = fake_post
    from vaf.core.platform import Platform
    Platform.data_dir = staticmethod(lambda: data_dir)
    import vaf.core.channel_secrets as secrets
    secrets.channel_secret = lambda name: "token"
    import vaf.core.messaging_connections as mc
    mc.get_telegram_chat_id = lambda scope, user: "12345"
    mc.get_whatsapp_chat_jid = lambda scope, user: "491700000042@s.whatsapp.net"
    mc.get_messaging_connections = lambda **kw: {"main_messenger": "whatsapp"}

    from vaf.tools.send_telegram import SendTelegramTool
    from vaf.tools.send_whatsapp import SendWhatsAppTool
    scope = "ab12cd34-0000-4000-8000-000000000001"
    out = {
        "telegram": SendTelegramTool().run(message="hello", username="alice", user_scope_id=scope),
        "whatsapp": SendWhatsAppTool().run(message="hello", username="alice", user_scope_id=scope),
    }
    attachment = data_dir / "report.txt"
    attachment.write_text("x")
    out["main"] = list(mc.send_to_main_messenger(scope, "alice", "", file_path=str(attachment), record=False))
    out["posted"] = posted
    out["api_loaded"] = sorted(m for m in sys.modules if m == "vaf.api" or m.startswith("vaf.api."))
    print("RESULT " + json.dumps(out))
''')


def test_engine_sends_without_vaf_api(tmp_path):
    """The send tools and the main-messenger delivery run in a process where `vaf.api` cannot
    be imported: Telegram reaches the (faked) Bot API, WhatsApp writes request files that this
    test answers as the bridge would. The child's home and XDG directories are scratch ones.
    MUTATION: a function-local `from vaf.api.whatsapp_bridge import ...` in
    `SendWhatsAppTool.run` (the child answers "WhatsApp send unavailable") - red."""
    home = tmp_path / "home"
    data = tmp_path / "data"
    for d in (home, data):
        d.mkdir()
    env = dict(os.environ)
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_DATA_HOME=str(home / ".local" / "share"), XDG_CACHE_HOME=str(home / ".cache"),
               LOCALAPPDATA=str(home / ".local" / "share"), APPDATA=str(home / ".config"),
               PYTHONPATH=str(ROOT), PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    ipc = data / "whatsapp_bridge_ipc"
    (ipc / "requests").mkdir(parents=True)
    (ipc / "results").mkdir()
    (ipc / "bridge_state.json").write_text(json.dumps({"running": True, "usernames": ["alice"],
                                                       "updated_at": time.time(),
                                                       whatsapp_send.STATE_REPLY_RULE: True}),
                                           encoding="utf-8")
    child = subprocess.Popen([sys.executable, "-c", _CHILD, str(data)], env=env, cwd=str(tmp_path),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    seen = []
    deadline = time.time() + 120
    try:
        while child.poll() is None and time.time() < deadline:
            for found in sorted((ipc / "requests").glob("*.json")):
                request = json.loads(found.read_bytes())
                found.unlink()
                seen.append(request)
                (Path(request["response_path"])).write_text(
                    json.dumps({"success": True, "error": ""}), encoding="utf-8")
            time.sleep(0.05)
    finally:
        if child.poll() is None:
            child.kill()
        stdout, stderr = child.communicate(timeout=10)
    line = next((ln for ln in stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line is not None, stderr[-2000:]
    out = json.loads(line[len("RESULT "):])
    assert out["api_loaded"] == []
    assert out["telegram"] == "Message sent to the user via Telegram."
    assert out["posted"] == ["sendMessage"]
    assert out["whatsapp"] == "Message sent via WhatsApp."
    assert out["main"] == [True, "whatsapp"]
    assert [(r["username"], r["document_path"] != "") for r in seen] == [("alice", False), ("alice", True)]


# -- the Front Office chat key --------------------------------------------------------------

FO_SCOPE = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def open_inbound(monkeypatch, tmp_path):
    from vaf.core import channel_message_store as store
    from vaf.core.channel_ingress_policy import set_front_office
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    cfg = {"whatsapp_config": {"enabled": True}, "local_admin_scope_id": FO_SCOPE,
           "local_admin_username": "alice",
           "channel_ingress_policy": set_front_office(None, True, "whatsapp", now=1)}
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: cfg.get(key, default)))
    monkeypatch.setattr(Config, "load", classmethod(
        lambda cls: {k: (dict(v) if isinstance(v, dict) else v) for k, v in cfg.items()}))
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, c: cfg.update(c)))
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *a, **k: None)
    monkeypatch.setattr(wa, "_wa_flush", lambda key: None)
    import vaf.core.security_events as sec
    monkeypatch.setattr(sec, "log_security_event", lambda kind, **f: None)
    monkeypatch.setattr("vaf.core.agent_events.announce_change", lambda scope, signal: None)
    store._reset_announce_state()
    yield
    with wa._wa_pending_lock:
        for key in [k for k in wa._wa_pending if k.startswith("alice|")]:
            rec = wa._wa_pending.pop(key)
            if rec.get("timer") is not None:
                rec["timer"].cancel()


def test_the_ingress_hands_the_runner_the_chats_store_key(open_inbound):
    """MUTATION: drop the metadata line in the ingress; read `whatsapp_chat_jid` in the runner
    instead of the key - red."""
    from vaf.core.headless_runner import _front_office_chat_ref
    wa._dispatch_bridge_event("alice", FO_SCOPE, "message", {"from": JID, "body": "hallo",
                                                             "ts": int(time.time()),
                                                             "message_id": "P1", "content_type": "text"})
    meta = wa._wa_pending[f"alice|{JID}"]["metadata"]
    assert meta["whatsapp_chat_id"] == "+491700000042" and meta["whatsapp_chat_jid"] == JID
    assert _front_office_chat_ref(meta, "alice") == {"channel": "whatsapp", "chat_id": "+491700000042"}
    # An unresolved @lid has no store key, and the runner records nothing.
    assert _front_office_chat_ref({"whatsapp_chat_jid": "123456789012345@lid"}, "alice") is None
