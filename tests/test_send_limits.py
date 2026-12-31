# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A file that is too large is refused before it is read, with the limit in the answer.

Each messenger's limit is a number in `vaf.core.channels`, asked through
`OutgoingFile.refusal_for`; a mail's attachments, the cloud folder and WhatsApp's private copies
have a limit of their own. The limits are made small here: no test writes a large file, and the
senders' last step is the recorder of `test_sent_file_is_the_checked_file.world`."""
import os
import time

import pytest
from test_checked_file_is_opened import ALICE, WHO, _pair, accounts  # noqa: F401
from test_sent_file_is_the_checked_file import (CALLER, LANES, _copies, _discord, _telegram,  # noqa: F401
                                                _whatsapp, tg, world)

from vaf.core import channels, telegram_reply, telegram_send, whatsapp_send
from vaf.core import messaging_connections as mc
from vaf.core.outgoing_file import OutgoingFile
from vaf.mail import service as mail_service
from vaf.tools import cloud_storage, send_mail


def _file(accounts, size, name="f.bin"):  # noqa: F811
    path = _pair(accounts, name)
    path.write_bytes(b"x" * size)
    return path


@pytest.mark.parametrize("channel,shown", [("telegram", "50 MB"), ("discord", "20 MiB"),
                                           ("whatsapp", "100 MiB"), ("veyllo_app", "25 MiB")])
def test_the_refusal_names_the_channels_own_limit(monkeypatch, channel, shown):
    """At the limit "", one byte over it the sentence. MUTATION: ``<`` for ``<=`` - red; count
    Telegram's 50,000,000 bytes in MiB - red ("47 MiB")."""
    limit = channels.CHANNEL_FILE_LIMITS[channel]
    file = OutgoingFile(None, "f.bin")
    monkeypatch.setattr(OutgoingFile, "size", limit)
    assert file.refusal_for(channel) == ""
    monkeypatch.setattr(OutgoingFile, "size", limit + 1)
    assert file.refusal_for(channel) == (
        f"The document is larger than {shown}, the most VAF sends over "
        f"{'the ' if channel == 'veyllo_app' else ''}{channels.channel_label(channel)}. Send a smaller file or a link to it.")


def test_a_channel_without_files_refuses_every_file(monkeypatch):
    """MUTATION: treat 0 as no limit - red."""
    monkeypatch.setattr(OutgoingFile, "size", 1)
    assert OutgoingFile(None, "f").refusal_for("slack") == "VAF sends no files over Slack. Send a link to it."


@pytest.mark.parametrize("lane,channel", [("send_telegram", "telegram"),
                                          ("send_telegram, bridge", "telegram"),
                                          ("send_discord", "discord")])
def test_a_file_over_the_limit_makes_no_request(accounts, world, monkeypatch, lane, channel):  # noqa: F811
    """MUTATION: leave out the question in `post_document`, or in `SendDiscordTool._send` - red."""
    monkeypatch.setitem(channels.CHANNEL_FILE_LIMITS, channel, 1024 * 1024)
    label = channels.channel_label(channel)
    answer = LANES[lane](world, _file(accounts, 1024 * 1024 + 1))
    assert f"larger than 1 MiB, the most VAF sends over {label}" in answer
    assert answer.startswith("Failed to send") and world.sent == [] and world.texts == []
    assert all(fh.closed for fh in world.handles)
    answer = LANES[lane](world, _file(accounts, 1024 * 1024, "g.bin"))
    assert answer == f"Message and document g.bin sent to the user via {label}."
    assert [(name, len(data)) for name, data in world.sent] == [("g.bin", 1024 * 1024)]


def test_the_discord_sender_refuses_by_itself(accounts, world, monkeypatch):  # noqa: F811
    """For a caller that did not ask. MUTATION: leave out the question in
    `send_discord_message` - red."""
    from vaf.core.discord_send import send_discord_message
    monkeypatch.setitem(channels.CHANNEL_FILE_LIMITS, "discord", 3)
    assert send_discord_message("t", "7", "x", file_path=str(_file(accounts, 4))) is False
    assert world.sent == [] and world.texts == []
    assert send_discord_message("t", "7", "x", file_path=str(_file(accounts, 3, "g.bin"))) is True


# -- Telegram: a document never waits in the bridge's queue ------------------------------------

def test_a_failed_telegram_document_is_in_the_answer(accounts, world, monkeypatch):  # noqa: F811
    """With a running bridge as well. MUTATION: hand the file to `send_telegram_reply` while a
    callback is registered - red."""
    queued = []
    monkeypatch.setattr(telegram_reply, "_send_callback", lambda *a, **k: queued.append(a))
    world.outcome = "fail"
    answer = _telegram(world, _file(accounts, 3))
    assert answer.startswith("Failed to send Telegram message: Telegram sendDocument failed:")
    assert queued == [] and len(world.sent) == 1


def test_the_main_messenger_sends_text_and_document_in_order(accounts, world, monkeypatch):  # noqa: F811
    """Both directly. A bridge that was switched off (no callback) sends neither.
    MUTATION: document before text - red; leave out the question for the callback - red;
    the text through the queue - red."""
    order = []
    monkeypatch.setattr(telegram_send, "post_text",
                        lambda _t, _c, text, **_k: order.append(("text", text)) or (True, ""))
    monkeypatch.setattr(telegram_send, "post_document",
                        lambda _t, _c, _cap, file: order.append(("document", file.name)) or (True, ""))
    world.main("telegram")
    path = str(_file(accounts, 3))
    assert mc.send_to_main_messenger(ALICE, "alice", "hello", file_path=path) == (False, None)
    assert mc.send_to_main_messenger(ALICE, "alice", "", file_path=path) == (False, None)
    assert order == []
    monkeypatch.setattr(telegram_reply, "_send_callback", tg._enqueue_reply)
    assert mc.send_to_main_messenger(ALICE, "alice", "hello", file_path=path) == (True, "telegram")
    assert order == [("text", "hello"), ("document", "f.bin")] and tg._outgoing_queue.empty()
    assert mc.send_to_main_messenger(ALICE, "alice", "only text") == (True, "telegram")
    assert len(order) == 2 and tg._outgoing_queue.get_nowait() == ("77", "only text")


# -- mail --------------------------------------------------------------------------------------

TOO_LARGE = ("Email not sent: the attachments are larger than 1 MiB together, the most VAF sends "
             "in one mail. Send smaller files or a link.")


def test_the_attachments_of_a_mail_have_a_limit_together(accounts, monkeypatch):  # noqa: F811
    """MUTATION: give each file the whole limit (`left` never lowered) - red; ``left <= 0`` - red."""
    queued = []

    class Service:
        def __init__(self, _scope):
            pass

        def queue_send(self, *_a, attachments=None, **_k):
            queued.append([len(a["payload"]) for a in attachments])
            return {"op_id": 1}

        def send_outcome(self, _op):
            return {"state": "done", "error": "", "delivery": ""}

    monkeypatch.setattr(mail_service, "ATTACHMENTS_LIMIT", 1024 * 1024)
    monkeypatch.setattr(send_mail, "MailService", Service)
    monkeypatch.setattr(send_mail, "deliver_queued_sends", lambda *_a, **_k: None)
    monkeypatch.setattr(send_mail, "get_account", lambda *_a, **_k: {"provider": "imap"})
    half = 512 * 1024
    first, second = _file(accounts, half, "a.bin"), _file(accounts, half + 1, "b.bin")

    def send():
        return send_mail.SendMailTool().run(account_id="me@example.com", to="anna@example.org",
                                            subject="Files", body="here",
                                            attachment_paths=[str(first), str(second)],
                                            username="alice", **WHO)
    assert send() == TOO_LARGE and queued == []
    second.write_bytes(b"x" * half)
    assert send().startswith("Email with 2 attachment(s) sent") and queued == [[half, half]]


def test_a_caller_with_its_own_bytes_gets_the_same_limit(tmp_path, monkeypatch):
    """Before anything is built or stored. MUTATION: leave out the question in
    `MailService.queue_send` - red."""
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(mail_service, "ATTACHMENTS_LIMIT", 1024 * 1024)
    svc = mail_service.MailService(ALICE)

    def attach(*sizes):
        return [{"filename": "a.bin", "content_type": "application/octet-stream",
                 "payload": b"x" * size} for size in sizes]
    half = 512 * 1024
    with pytest.raises(ValueError) as refused:
        svc.queue_send("me@example.com", "anna@example.org", "s", "b", hold=True,
                       attachments=attach(half, half + 1))
    assert str(refused.value) == TOO_LARGE and svc.store.list_accounts() == []
    assert svc.queue_send("me@example.com", "anna@example.org", "s", "b", hold=True,
                          attachments=attach(half, half))["op_id"]


# -- the cloud folder --------------------------------------------------------------------------

def test_a_file_the_sync_would_skip_is_not_saved(accounts, world, monkeypatch):  # noqa: F811
    """MUTATION: leave out the question in `_action_save` - red; ``>=`` - red."""
    monkeypatch.setattr("vaf.cloud.sync_engine.sync_settings", lambda: (1024 * 1024, "keep_both"))
    path = _file(accounts, 1024 * 1024 + 1)

    def save():
        return cloud_storage.CloudStorageTool().run(action="save", file_path=str(path), **CALLER)
    assert save() == ("Nothing was saved: f.bin is larger than 1 MB, the most the cloud sync uploads. "
                      "Send a link instead, or an admin can raise cloud_sync_max_file_size_mb.")
    assert not (world.sync_dir / "f.bin").exists()
    path.write_bytes(b"x" * 1024 * 1024)
    assert save().startswith("File saved to cloud sync folder: f.bin.")
    assert (world.sync_dir / "f.bin").stat().st_size == 1024 * 1024


# -- WhatsApp's private copies -----------------------------------------------------------------

def test_the_private_copies_have_a_limit_together(accounts, world, monkeypatch):  # noqa: F811
    """MUTATION: measure the new file alone - red; count before the sweep - red (the last send)."""
    monkeypatch.setattr(whatsapp_send, "COPIES_LIMIT", 10)
    monkeypatch.setattr(whatsapp_send, "_in_process_sender",
                        lambda *_a, **_k: world.sent.append(1) or whatsapp_send.SEND_UNCONFIRMED)
    unconfirmed = whatsapp_send.SEND_UNCONFIRMED
    assert _whatsapp(world, _file(accounts, 6, "first.bin")).startswith(unconfirmed)
    second = _file(accounts, 5, "second.bin")
    assert _whatsapp(world, second) == ("WhatsApp could not deliver the message: Too many documents "
                                        "are still waiting for a confirmation. Try again in an hour.")
    assert _copies() == ["first.bin"] and len(world.sent) == 1
    assert _whatsapp(world, _file(accounts, 4, "third.bin")).startswith(unconfirmed)
    for copy in whatsapp_send.ipc_files_dir().iterdir():
        os.utime(copy, (time.time() - 3700,) * 2)
    assert _whatsapp(world, second).startswith(unconfirmed)
    assert _copies() == ["second.bin"]
