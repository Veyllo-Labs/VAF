# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every sender that takes a file sends the file that was judged.

The tools judge and open an attachment in one call (`outgoing_allowed`), the automation runner
does it for the task's account, and from there an `OutgoingFile` carries the open file to the
sender. Pinned here for every lane: whatever happens to the
entry afterwards, the receiver gets the bytes and the name of the judged file or nothing, no
handle stays open, and WhatsApp's private copy goes when the send has its result.

Real tools, real senders, real sender loops; only the last step (the HTTP post, the Node's
standard input, the app's session) is a recorder that reads the file as the network would.
Nothing here depends on timing: the entry is exchanged at named moments. Two made-up accounts
below ``tmp_path``; every test names the mutation that turns it red."""
import json
import os
import queue
import random
import shutil
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_checked_file_is_opened import (ALICE, MINE, OTHER, PLACES, WHO, _link,  # noqa: F401
                                         _nothing_of_the_other, _pair, accounts, handles)

from vaf.api import telegram_bridge as tg
from vaf.api import whatsapp_bridge as wa
from vaf.core import automation, channels, outgoing_file, telegram_reply, telegram_send, whatsapp_send
from vaf.core import messaging_connections as mc
from vaf.core.app_link import bridge, devices, spool
from vaf.core.outgoing_file import OutgoingFile
from vaf.core.path_jail import JudgedWalk
from vaf.tools import cloud_storage
from vaf.tools.filesystem import outgoing_allowed
from vaf.tools.send_discord import SendDiscordTool
from vaf.tools.send_telegram import SendTelegramTool
from vaf.tools.send_to_user import SendToUserTool
from vaf.tools.send_veyllo_app import SendVeylloAppTool
from vaf.tools.send_whatsapp import SendWhatsAppTool

CALLER = {**WHO, "username": "alice", "message": "here it is"}


class _World:
    """What went out, and what happens at each named moment of a send."""

    def __init__(self):
        self.sent, self.texts, self.commands, self.handles, self.log = [], [], [], [], []
        self.outcome, self.plan = "ok", {}

    def at(self, moment):
        for action in self.plan.pop(moment, ()):
            action()

    def failing(self):
        if self.outcome == "raise":
            raise ConnectionError("the network is down")
        return self.outcome == "fail"


@pytest.fixture
def world(accounts, monkeypatch):  # noqa: F811
    w, me = _World(), threading.current_thread()
    real_start, real_init = JudgedWalk.start, OutgoingFile.__init__

    def start(self):
        entry = real_start(self)
        w.at("judged")
        return entry

    def init(self, fh, name):
        w.handles.append(fh)
        real_init(self, fh, name)

    monkeypatch.setattr(JudgedWalk, "start", start)
    monkeypatch.setattr(OutgoingFile, "__init__", init)

    def looked_up(value):
        return lambda *_a, **_k: w.at("lookup") or value

    # what a send leaves behind in VAF's own stores is not looked at here
    monkeypatch.setattr("vaf.core.session.SessionManager.append_background_message",
                        lambda *_a, **_k: None)
    monkeypatch.setattr("vaf.core.channel_message_store.append_message", lambda **_k: None)
    monkeypatch.setattr("vaf.core.user_notifications.append_notification", lambda *_a, **_k: None)

    # Telegram and Discord: one HTTP client, the whole process's. A thread another test left behind
    # (a heartbeat) posts and publishes too, and must not bring on a moment of this send.
    def post(url, json=None, data=None, files=None, headers=None, timeout=None):
        if threading.current_thread() is not me:
            return SimpleNamespace(ok=True, status_code=200, text="", json=dict)
        if not files:
            w.at("text")
            w.texts.append(url)
            return SimpleNamespace(ok=True, status_code=200, text="", json=lambda: {"id": "7"})
        w.at("network")
        [(name, fh)] = files.values()
        w.sent.append((name, fh.read()))
        return SimpleNamespace(ok=not w.failing(), status_code=200, text="")

    monkeypatch.setattr(telegram_send.requests, "post", post)
    for name in ("vaf.core.channel_secrets", "vaf.tools.send_discord", mc.__name__):
        monkeypatch.setattr(f"{name}.channel_secret", lambda _name: "token")
    monkeypatch.setattr(mc, "get_telegram_chat_id", looked_up("77"))
    monkeypatch.setattr(mc, "get_discord_user_id", looked_up("78"))
    monkeypatch.setattr(mc, "get_whatsapp_chat_jid", looked_up("491700000042@s.whatsapp.net"))
    monkeypatch.setattr(telegram_reply, "_send_callback", None)
    monkeypatch.setattr(tg, "_outgoing_queue", queue.Queue())
    monkeypatch.setattr(tg, "_sender_thread", SimpleNamespace(is_alive=lambda: True))

    # WhatsApp: the Node reads the path it is given
    class _Stdin:
        def write(self, line):
            command = json.loads(line)
            if command["cmd"] != "send_document":
                return
            w.at("network")
            path = Path(command["path"])
            w.commands.append((path, stat.S_IMODE(path.stat().st_mode),
                               stat.S_IMODE(path.parent.stat().st_mode)))
            w.sent.append((path.name, path.read_bytes()))
            wa._complete_send_request(command["req_id"], not w.failing(), "the phone is off")

        def flush(self):
            pass

    node = SimpleNamespace(stdin=_Stdin(), poll=lambda: None)
    monkeypatch.setattr(wa, "_process_for", lambda _u, scope: (scope, node))
    monkeypatch.setattr(wa, "is_bridge_running", lambda: True)
    monkeypatch.setattr(wa, "_is_reply_allowed", lambda *_a, **_k: True)
    monkeypatch.setattr(wa, "_append_chat_activity", lambda *_a, **_k: None)
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", wa._send_in_process)
    confirmed = whatsapp_send.send_with_confirmation

    def send(username, jid, text, *args, **kw):
        if kw.get("document_path") is None and not args:
            w.at("text")
            w.texts.append("whatsapp")
            return whatsapp_send.SENT_TEXTS[0]
        return confirmed(username, jid, text, *args, **kw)

    monkeypatch.setattr(whatsapp_send, "send_with_confirmation", send)

    # the Veyllo App: one device, connected
    row = {"device_id": "d1", "username": "alice"}
    monkeypatch.setattr(devices, "for_scope", looked_up([row]))
    monkeypatch.setattr(devices, "row_stands", lambda *_a, **_k: True)
    monkeypatch.setattr(devices, "chat_key", lambda _s: "k")
    monkeypatch.setattr(devices, "chat_session_id", lambda _s: "veyllo_app_k")
    monkeypatch.setattr(devices, "outbox_publish",
                        lambda *_a, spool=None, **_k: w.commands.append(spool) or [])
    monkeypatch.setattr(mc, "channel_enabled_for_scope", lambda *_a, **_k: True)
    monkeypatch.setattr(bridge, "_went_offline", lambda _row: None)
    monkeypatch.setattr(bridge, "connected_devices", lambda _s: ["d1"])

    def app_send(_did, message):
        w.at("network")
        w.commands.append(message)
        return w.outcome == "ok"

    def app_file(_xfer, data):
        w.sent.append((w.commands[-1]["attachments"][0]["name"], data))

    monkeypatch.setattr(bridge, "_send", app_send)
    monkeypatch.setattr(bridge, "session_for", lambda _did: SimpleNamespace(send_file=app_file))

    # the automation runner and the cloud folder
    monkeypatch.setattr(automation, "_resolve_username", lambda _s: "alice")
    monkeypatch.setattr(automation, "append_domain_log", lambda _d, line: w.log.append(line))
    monkeypatch.setattr("vaf.core.agent_events.publish",
                        lambda *_a, **_k: threading.current_thread() is me and w.at("text"))
    monkeypatch.setattr("vaf.core.agent_events.chat_in_view", lambda _s: "chat")
    monkeypatch.setattr(cloud_storage, "_get_cloud_accounts",
                        lambda _u: [{"provider": "google_drive", "account_id": "acct"}])
    sync_dir = cloud_storage._get_sync_dir
    monkeypatch.setattr(cloud_storage, "_get_sync_dir",
                        lambda *a: w.at("lookup") or sync_dir(*a))
    w.sync_dir = sync_dir("alice", "acct")
    w.main = lambda name: monkeypatch.setattr(mc, "get_messaging_connections",
                                              lambda **_k: {"main_messenger": name})
    return w


def _with_loop(call, loop):
    """``call`` while a bridge's sender loop runs, which ends with it."""
    q, stop = queue.Queue(), threading.Event()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(wa, "_outgoing_queue", q)
        thread = threading.Thread(target=loop, args=(q, stop), daemon=True)
        thread.start()
        try:
            return call()
        finally:
            stop.set()
            q.put(None)
            thread.join(10)


def _telegram(_w, path):
    return SendTelegramTool().run(file_path=str(path), **CALLER)


def _in_the_bridge(call):
    """``call`` in the process of a running bridge: a document never waits in its queue."""
    def lane(w, path):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(telegram_reply, "_send_callback", tg._enqueue_reply)
            answer = call(w, path)
        assert tg._outgoing_queue.empty()
        return answer
    return lane


def _discord(_w, path):
    return SendDiscordTool().run(file_path=str(path), **CALLER)


def _whatsapp(_w, path):
    return _with_loop(lambda: SendWhatsAppTool().run(file_path=str(path), **CALLER), wa._sender_loop)


def _app(_w, path):
    return SendVeylloAppTool().run(file_path=str(path), **CALLER)


def _main(channel):
    def lane(w, path):
        w.main(channel)
        return _with_loop(lambda: SendToUserTool().run(file_path=str(path), **CALLER), wa._sender_loop)
    return _in_the_bridge(lane) if channel == "telegram" else lane


def _automation(w, path):
    w.main("discord")
    task = SimpleNamespace(name="Report", user_scope_id=ALICE)
    automation._push_result_to_web_ui(task, "success", "done", output_file=str(path))
    return "\n".join(w.log)


def _cloud(w, path):
    saved = w.sync_dir / path.name
    answer = cloud_storage.CloudStorageTool().run(action="save", file_path=str(path), **CALLER)
    if saved.exists():
        w.sent.append((saved.name, saved.read_bytes()))
        saved.unlink()
    return answer


LANES = {"send_telegram": _telegram, "send_telegram, bridge": _in_the_bridge(_telegram),
         "send_discord": _discord, "send_whatsapp": _whatsapp, "send_veyllo_app": _app,
         "main telegram": _main("telegram"), "main whatsapp": _main("whatsapp"),
         "main discord": _main("discord"), "main veyllo_app": _main("veyllo_app"),
         "automation": _automation, "cloud_storage": _cloud}
MOMENTS = {"send_telegram, bridge": ("lookup", "network"),
           "send_discord": ("lookup", "text", "network"),
           "main telegram": ("lookup", "text", "network"),
           "main veyllo_app": ("lookup", "network"),
           "send_telegram": ("lookup", "network"), "send_veyllo_app": ("lookup", "network"),
           "send_whatsapp": ("network",), "cloud_storage": ("lookup",)}


def _needs_open_files_to_move():
    """For a test that renames or removes an attachment, or a folder above it, while VAF holds
    it open. Windows refuses that, so there the entry stays the judged one by itself."""
    if os.name != "posix":
        pytest.skip("a file that is open cannot be renamed or removed on this host")


def _swap(accounts, below):  # noqa: F811
    """The caller's ``below`` replaced by a link to the other account's."""
    mine, other = accounts

    def action():
        (mine / below).rename(mine / "gone")
        _link(mine / below, other / below)
    return action


@pytest.mark.parametrize("name", ["f.txt", "Rechnung März (2).txt", "-rf.txt"])
@pytest.mark.parametrize("lane", LANES)
def test_every_lane_sends_the_file_under_its_name(accounts, world, lane, name):  # noqa: F811
    """MUTATION: name WhatsApp's copy after its random folder - red; take the name of
    ``entry.real`` in `outgoing_allowed` - red for a link (the next test)."""
    LANES[lane](world, _pair(accounts, name))
    assert world.sent == [(name, MINE.encode())]
    assert len(world.handles) == 1 and world.handles[0].closed


def test_a_thread_left_behind_brings_on_no_moment(accounts, world):  # noqa: F811
    """One beat of the terminal's heartbeat, and one event, from a thread that is not the send's.
    MUTATION: answer every thread alike in ``post``, or in ``publish`` - red."""
    from vaf.cli.cmd.run import _heartbeat_loop
    from vaf.core import agent_events

    class Once(threading.Event):
        def wait(self, timeout=None):
            self.set()

    def beat():
        _heartbeat_loop(stop=Once())
        agent_events.publish("anything")
    path = _pair(accounts, "f.txt")
    came = []
    world.plan["text"] = [lambda: came.append(threading.current_thread())]
    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    thread.join(10)
    assert world.plan and came == [] and world.texts == []
    LANES["main telegram"](world, path)
    assert not world.plan and len(came) == 1 and world.sent == [("f.txt", MINE.encode())]


def test_every_swap_says_whether_the_file_is_open():
    """Windows refuses the rename while VAF holds the file, so a test that swaps the folder skips
    there, asks for the host, or does it before the file is opened ("judged"). MUTATION: `_swap` at
    "text" in the test above, or no `_needs_open_files_to_move()` in the next one - red."""
    import ast
    with open(__file__, encoding="utf-8") as f:
        tests = [n for n in ast.parse(f.read()).body if isinstance(n, ast.FunctionDef)
                 and n.name.startswith("test_") and any(
                     isinstance(c, ast.Call) and ast.unparse(c.func) == "_swap" for c in ast.walk(n))]
    silent = [n.name for n in tests if not any(
        said in ast.unparse(n) for said in ("_needs_open_files_to_move()", "os.name", "plan['judged']"))]
    assert len(tests) >= 4 and silent == []


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("lane,moment", [(lane, moment) for lane in LANES for moment in
                                         MOMENTS.get(lane, ("lookup", "text", "network"))])
def test_the_checked_file_goes_out_whatever_lies_there_later(accounts, handles, world, lane,  # noqa: F811
                                                             moment, place):
    """The entry is exchanged while the send runs. MUTATION, one per sender: hand on the path
    instead of the open file - red; open the file for the main messenger after the text - red."""
    _needs_open_files_to_move()
    path = _pair(accounts, "f.txt")
    world.plan[moment] = [_swap(accounts, PLACES[place].format("f.txt"))]
    answer = LANES[lane](world, path)
    assert not world.plan, "the moment never came, so nothing was exchanged"
    assert world.sent == [("f.txt", MINE.encode())]
    _nothing_of_the_other(answer)


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("lane", LANES)
def test_a_file_that_is_another_one_when_it_is_opened_is_not_sent(accounts, handles, world, lane,  # noqa: F811
                                                                  place):
    """MUTATION: open ``entry.path`` in `OutgoingFile.judged` - red; judge
    nothing in `_open_sendable` - red."""
    path = _pair(accounts, "f.txt")
    world.plan["judged"] = [_swap(accounts, PLACES[place].format("f.txt"))]
    answer = LANES[lane](world, path)
    assert world.sent == [] and "changed while it was being opened; try again" in answer
    _nothing_of_the_other(answer)
    if lane == "automation":
        assert world.texts, "the result itself did not go out"
    else:
        assert not world.texts, "the text went out for a call that was refused"


def test_an_automation_attaches_nothing_the_account_may_not_read(accounts, world):  # noqa: F811
    """MUTATION: `OutgoingFile.of(path)` for every task in `_open_sendable` - red."""
    _pair(accounts, "f.txt")
    _automation(world, accounts[1] / "a" / "b" / "f.txt")
    assert world.sent == [] and world.texts and "cafe1234" not in "".join(world.log)
    assert len(world.log) == 1


@pytest.mark.parametrize("outcome", ["ok", "fail", "raise"])
@pytest.mark.parametrize("lane", [name for name in LANES if name != "cloud_storage"])
def test_no_handle_stays_open(accounts, world, lane, outcome):  # noqa: F811
    """MUTATION: leave out the ``with`` of any lane - red."""
    path = _pair(accounts, "f.txt")
    world.outcome = outcome
    LANES[lane](world, path)
    assert world.sent or lane.endswith("veyllo_app")
    assert len(world.handles) == 1 and world.handles[0].closed


def test_a_delivery_that_is_not_there_opens_nothing(accounts, world, monkeypatch):  # noqa: F811
    """MUTATION: open the attachment before the import in `SendToUserTool.run` - red."""
    monkeypatch.setitem(sys.modules, "vaf.core.messaging_connections", None)
    answer = SendToUserTool().run(file_path=str(_pair(accounts, "f.txt")), **CALLER)
    assert answer.startswith("Messenger delivery unavailable") and world.handles == []


SENDERS = {"send_telegram": _telegram, "send_discord": _discord, "send_whatsapp": _whatsapp,
           "send_veyllo_app": _app}


@pytest.mark.parametrize("lane", SENDERS)
def test_a_missing_and_a_refused_file(accounts, world, lane):  # noqa: F811
    """MUTATION: treat no file as a refusal or the other way round in `outgoing_allowed` - red."""
    path = _pair(accounts, "f.txt")
    for asked in (path.with_name("no.txt"), path.parent):
        assert LANES[lane](world, asked) == f"File not found or not a file: {asked}"
    assert LANES[lane](world, accounts[1] / "a" / "b" / "f.txt") == \
        "Access denied: outside your own data"
    assert world.sent == [] and world.handles == []


def test_a_path_is_taken_as_a_person_or_a_model_writes_it(accounts, world, monkeypatch):  # noqa: F811
    """A file address, spaces around it, a relative name, a link. MUTATION: leave out the
    ``file://`` line - red; name a link after its target - red."""
    path = _pair(accounts, "f.txt")
    _link(path.with_name("latest.txt"), path)
    monkeypatch.chdir(path.parent)
    for asked, name in ((f"file://{path}", "f.txt"), (f"  {path} ", "f.txt"), ("f.txt", "f.txt"),
                        (str(path.with_name("latest.txt")), "latest.txt")):
        file, where, refusal = outgoing_allowed(asked)
        with file:
            assert (file.name, file.size, refusal) == (name, len(MINE), "")
        assert where == str(path.with_name(name))
    assert outgoing_allowed(None) == outgoing_allowed("  ") == (None, "", "")


def test_the_machine_owner_sends_any_file_also_through_a_link(accounts, world):  # noqa: F811
    path = _pair(accounts, "f.txt")
    link = accounts[1].parent.parent / "link.txt"
    _link(link, path)
    answer = SendDiscordTool().run(message="x", file_path=str(link), user_role="admin",
                                   username="admin")
    assert world.sent == [("link.txt", MINE.encode())] and "link.txt sent to the user" in answer


# -- a sender called with a plain path --------------------------------------------------------

def test_the_senders_take_a_plain_path(accounts, world):  # noqa: F811
    """MUTATION: refuse anything but an `OutgoingFile` in `of` - red; refuse a link there - red."""
    from vaf.core.discord_send import send_discord_dm, send_discord_message
    path = _pair(accounts, "f.txt")
    link = path.with_name("link.txt")
    _link(link, path)
    for given in (str(path), path, link):
        want = [(Path(given).name, MINE.encode())]
        for send in (lambda: telegram_send.send_telegram_message("77", "x", file_path=given)[0],
                     lambda: send_discord_dm("t", "78", "x", file_path=given),
                     lambda: send_discord_message("t", "7", "x", file_path=given),
                     lambda: bridge.deliver(ALICE, "alice", "x", given),
                     lambda: "sent via WhatsApp" in _with_loop(lambda: whatsapp_send.send_with_confirmation(
                         "alice", "4917@s.whatsapp.net", "x", document_path=given,
                         user_scope_id=ALICE), wa._sender_loop)):
            world.sent.clear()
            assert send() and world.sent == want
    assert all(fh.closed for fh in world.handles)


@pytest.mark.parametrize("place", PLACES)
def test_a_plain_path_is_opened_when_the_sender_is_called(accounts, handles, world, place):  # noqa: F811
    """Whatever the sender does before its upload. MUTATION: open the file after the text in
    `send_to_main_messenger`, or after the conversation was asked for in `send_discord_dm` - red."""
    _needs_open_files_to_move()
    from vaf.core.discord_send import send_discord_dm
    world.main("discord")
    for number, send in enumerate((
            lambda path: mc.send_to_main_messenger(ALICE, "alice", "x", file_path=path),
            lambda path: send_discord_dm("t", "78", "x", file_path=path))):
        name = f"f{number}.txt"
        path = _pair(accounts, name)
        world.sent.clear()
        world.plan["text"] = [_swap(accounts, PLACES[place].format(name))]
        send(str(path))
        assert world.sent == [(name, MINE.encode())]
        (accounts[0] / PLACES[place].format(name)).unlink()
        (accounts[0] / "gone").rename(accounts[0] / PLACES[place].format(name))


def test_a_senders_missing_file(accounts, world):  # noqa: F811
    """Telegram and WhatsApp answer the failure, Discord and the app send the text alone.
    MUTATION: send the caption alone in either of the first two - red."""
    from vaf.core.discord_send import send_discord_dm
    gone = str(accounts[0] / "no.txt")
    ok, error = telegram_send.send_telegram_message("77", "x", file_path=gone)
    assert not ok and "no.txt" in error and world.texts == []
    assert whatsapp_send.send_with_confirmation(
        "alice", "4917@s.whatsapp.net", "x", document_path=gone, user_scope_id=ALICE
    ) == "WhatsApp could not deliver the message: Document file not found"
    assert send_discord_dm("t", "78", "x", file_path=gone) and bridge.deliver(ALICE, "alice", "x", gone)
    assert len(world.texts) == 2 and world.sent == []


def test_a_senders_unreadable_path(accounts, world, monkeypatch):  # noqa: F811
    """Nothing goes out, no text either; the main messenger sends its text. MUTATION: send the
    text alone in `send_discord_message` - red; let it raise there - red."""
    from vaf.core.discord_send import send_discord_dm, send_discord_message
    from vaf.core.path_jail import PathEscape
    path = str(_pair(accounts, "f.txt"))

    def refused(_self):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr("vaf.core.path_jail.JudgedEntry.open", refused)
    assert not send_discord_dm("t", "78", "x", file_path=path)
    assert not send_discord_message("t", "7", "x", file_path=path)
    assert not telegram_send.send_telegram_message("77", "x", file_path=path)[0]
    assert whatsapp_send.send_with_confirmation(
        "alice", "4917@s.whatsapp.net", "x", document_path=path, user_scope_id=ALICE
    ).startswith("WhatsApp could not deliver the message: ")
    with pytest.raises((PathEscape, OSError)):
        bridge.deliver(ALICE, "alice", "x", path)
    assert world.texts == [] and world.sent == [] and world.commands == []
    world.main("discord")
    assert mc.send_to_main_messenger(ALICE, "alice", "x", file_path=path) == (True, "discord")
    assert world.texts and world.sent == []


# -- Telegram's second attempt, the app's one read ---------------------------------------------

def test_the_second_attempt_uploads_the_whole_file(accounts, world, monkeypatch):  # noqa: F811
    """MUTATION: hand over the handle where the first attempt left it - red."""
    got = []

    def post(_url, data=None, files=None, timeout=None):
        got.append((files["document"][0], files["document"][1].read(), data.get("parse_mode")))
        return SimpleNamespace(ok=len(got) == 2, status_code=400, text="can't parse entities")

    monkeypatch.setattr(telegram_send.requests, "post", post)
    path = _pair(accounts, "f.txt")
    answer = SendTelegramTool().run(file_path=str(path), **{**CALLER, "message": "**x"})
    assert got == [("f.txt", MINE.encode(), "HTML"), ("f.txt", MINE.encode(), None)]
    assert answer == "Message and document f.txt sent to the user via Telegram."


def test_the_app_gets_hash_size_and_bytes_of_one_read(accounts, world):  # noqa: F811
    """The kept copy, the announcement and what the device gets. MUTATION: open the file again
    for any of them - red (two opens, or the longer content)."""
    import hashlib
    from vaf.core import data_files
    path = _pair(accounts, "f.txt")
    world.plan["network"] = [lambda: path.write_text("something longer")]
    _app(world, path)
    record, message = world.commands
    data = MINE.encode()
    [attached] = message["attachments"]
    assert world.sent == [("f.txt", data)] and len(world.handles) == 1
    for described in (record, attached):
        assert (described["size"], described["sha256"], described["name"]) == (
            len(data), hashlib.sha256(data).hexdigest(), "f.txt")
    assert data_files.read_bytes(spool._blob(message["id"])) == data


# -- WhatsApp's private copy -------------------------------------------------------------------

def _copies():
    return sorted(p.name for p in whatsapp_send.ipc_files_dir().glob("*/*"))


@pytest.mark.parametrize("outcome", ["ok", "fail", "raise"])
def test_the_private_copy_is_private_and_goes_with_the_result(accounts, world, outcome):  # noqa: F811
    """MUTATION: leave out the removal - red; `open(copy, "wb")` for the exclusive 0600 one - red."""
    world.outcome = outcome
    answer = _whatsapp(world, _pair(accounts, "f.txt"))
    [(copy, mode, folder_mode)] = world.commands
    assert copy.parent.parent == whatsapp_send.ipc_files_dir().resolve()
    if os.name == "posix":
        assert (mode, folder_mode) == (0o600, 0o700)
    assert not copy.exists() and list(whatsapp_send.ipc_files_dir().iterdir()) == []
    assert answer.startswith("Document sent via WhatsApp." if outcome == "ok"
                             else "WhatsApp could not deliver the message: ")


def test_the_copy_of_an_unconfirmed_send_stays_an_hour(accounts, world, monkeypatch):  # noqa: F811
    """The bridge may still read it, also when the wait for it broke off. MUTATION: remove it on
    SEND_UNCONFIRMED too - red; remove it in a ``finally`` - red; sweep
    without looking at the age - red; leave out the sweep before a new copy - red."""
    def broke_off(*_a, **_k):
        raise KeyboardInterrupt
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", broke_off)
    with pytest.raises(KeyboardInterrupt):
        SendWhatsAppTool().run(file_path=str(_pair(accounts, "broken off.txt")), **CALLER)
    assert _copies() == ["broken off.txt"]
    whatsapp_send.sweep_document_copies(time.time() + 3700)
    monkeypatch.setattr(whatsapp_send, "_in_process_sender",
                        lambda *_a, **_k: whatsapp_send.SEND_UNCONFIRMED)
    first, second = _pair(accounts, "first.txt"), _pair(accounts, "second.txt")
    assert SendWhatsAppTool().run(file_path=str(first), **CALLER).startswith(
        whatsapp_send.SEND_UNCONFIRMED)
    assert _copies() == ["first.txt"]
    SendWhatsAppTool().run(file_path=str(second), **CALLER)
    assert _copies() == ["first.txt", "second.txt"]
    now = time.time()
    whatsapp_send.sweep_document_copies(now + 3500)
    assert _copies() == ["first.txt", "second.txt"]
    [old] = whatsapp_send.ipc_files_dir().glob("*/first.txt")
    os.utime(old.parent, (now - 3700, now - 3700))
    SendWhatsAppTool().run(file_path=str(second), **CALLER)
    assert _copies() == ["second.txt", "second.txt"]
    whatsapp_send.sweep_document_copies(now + 3700)
    assert list(whatsapp_send.ipc_files_dir().iterdir()) == []


def test_a_document_over_the_limit_is_refused_before_it_is_copied(accounts, world, monkeypatch):  # noqa: F811
    """MUTATION: leave out the question for the size - red; count nothing while copying - red."""
    monkeypatch.setitem(channels.CHANNEL_FILE_LIMITS, "whatsapp", 3 * 1024 * 1024)
    path = _pair(accounts, "f.txt")
    path.write_bytes(b"x" * (3 * 1024 * 1024 + 1))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(OutgoingFile, "private_copy", lambda *_a: pytest.fail("copied"))
        answer = _whatsapp(world, path)
    assert answer == ("WhatsApp could not deliver the message: The document is larger than 3 MiB, "
                      "the most VAF sends over WhatsApp. Send a smaller file or a link to it.")
    assert world.sent == []
    path.write_bytes(b"x" * (3 * 1024 * 1024))
    assert _whatsapp(world, path) == "Document sent via WhatsApp."
    with OutgoingFile.of(path) as file:
        monkeypatch.setattr(OutgoingFile, "size", 0)            # it grows after it was measured
        with pytest.raises(ValueError):
            file.private_copy(whatsapp_send.ipc_files_dir(), 100)
    assert _copies() == []


def test_a_document_over_the_limit_is_not_reported_as_sent(accounts, world, monkeypatch):  # noqa: F811
    """MUTATION: leave out the question in `SendToUserTool.run` - red; the line in
    `_tell_file_error` - red."""
    monkeypatch.setitem(channels.CHANNEL_FILE_LIMITS, "whatsapp", 1024 * 1024)
    monkeypatch.setattr("vaf.core.log_helper.append_domain_log", lambda _d, line: world.log.append(line))
    path = _pair(accounts, "big.bin")
    path.write_bytes(b"x" * (1024 * 1024 + 1))
    why = "The document is larger than 1 MiB, the most VAF sends over WhatsApp."
    assert LANES["main whatsapp"](world, path) == (
        f"Message sent to the user via WhatsApp. WARNING: big.bin was not sent. {why} "
        "Send a smaller file or a link to it.")
    assert world.texts == ["whatsapp"] * 2 and world.sent == []     # the text, and what is missing
    assert world.log == [f"[MESSENGER] 'big.bin' did not go out over WhatsApp: {why}"]
    # an automation whose text went out in the run hands over the file alone
    world.log.clear()
    task = SimpleNamespace(name="Report", user_scope_id=ALICE)
    automation._push_result_to_web_ui(task, "success", "done", output_file=str(path),
                                      deliver_messenger=False)
    assert len(world.log) == 1 and world.sent == []
    assert all(fh.closed for fh in world.handles)
    path.write_bytes(b"x" * (1024 * 1024))
    assert LANES["main whatsapp"](world, path) == (
        "Message and document big.bin sent to the user via WhatsApp.")


@pytest.mark.skipif(os.name != "posix", reason="Windows takes no line break in a name")
def test_a_line_break_in_a_name_starts_no_log_line(accounts, world, monkeypatch):  # noqa: F811
    """MUTATION: log the name without ``!r`` - red."""
    monkeypatch.setitem(channels.CHANNEL_FILE_LIMITS, "whatsapp", 1)
    monkeypatch.setattr("vaf.core.log_helper.append_domain_log", lambda _d, line: world.log.append(line))
    LANES["main whatsapp"](world, _pair(accounts, "a\nb.txt"))
    [line] = world.log
    assert len(line.splitlines()) == 1 and "a\\nb.txt" in line


def test_a_copy_that_breaks_off_leaves_nothing(accounts, world, monkeypatch):  # noqa: F811
    """MUTATION: leave out the ``rmtree`` in `private_copy` - red."""
    def broken(_self):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(OutgoingFile, "from_start", broken)
    answer = _whatsapp(world, _pair(accounts, "f.txt"))
    assert answer == f"WhatsApp could not deliver the message: {os.strerror(28)}"
    assert list(whatsapp_send.ipc_files_dir().iterdir()) == [] and world.handles[0].closed


def test_the_copy_crosses_to_the_bridge_of_another_process(accounts, world, monkeypatch):  # noqa: F811
    """The file lane, with the real sender loop on the other side."""
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    wa._write_bridge_state(True)
    path = _pair(accounts, "Rechnung März.txt")
    if os.name == "posix":                      # elsewhere the open file keeps its folder there
        world.plan["network"] = [_swap(accounts, "a/b")]
    assert _whatsapp(world, path) == "Document sent via WhatsApp."
    assert world.sent == [("Rechnung März.txt", MINE.encode())] and _copies() == []


def test_a_start_of_the_bridge_sweeps():
    """MUTATION: leave out the call in `_start_bridge` - red."""
    import inspect
    assert "whatsapp_send.sweep_document_copies()" in inspect.getsource(wa._start_bridge)


# -- the cloud folder --------------------------------------------------------------------------

@pytest.fixture(params=["by handle", "by path"])
def stamped(request, monkeypatch):
    """Mode and time are set on the open file, or on its path where a host takes no handle."""
    if request.param == "by path":
        monkeypatch.setattr(os, "supports_fd", set())
    elif not {os.chmod, os.utime} <= os.supports_fd:
        pytest.skip("this host sets mode and time by path")
    return request.param


def test_a_saved_file_keeps_its_modification_time(accounts, world, stamped):  # noqa: F811
    """The sync compares it. MUTATION: leave out ``os.utime`` - red; leave out ``flush`` - red."""
    path = _pair(accounts, "f.txt")
    os.utime(path, (1_600_000_000, 1_600_000_000))
    answer = cloud_storage.CloudStorageTool().run(action="save", file_path=str(path), **CALLER)
    saved = world.sync_dir / "f.txt"
    assert "saved to cloud sync folder" in answer and saved.stat().st_mtime == 1_600_000_000


def _save(path, **more):
    return cloud_storage.CloudStorageTool().run(action="save", file_path=str(path), **CALLER, **more)


@pytest.mark.skipif(os.name != "posix", reason="Windows has no such permission bits")
@pytest.mark.parametrize("there", [False, True], ids=["new", "over an open one"])
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o444, 0o755])
def test_a_saved_file_keeps_its_permissions(accounts, world, stamped, monkeypatch, mode, there):  # noqa: F811
    """And has no wider ones while it is written. MUTATION: leave out the last ``chmod`` - red;
    the first one - red; create it with ``open(dest, "wb")`` - red."""
    path, saved = _pair(accounts, "f.txt"), world.sync_dir / "f.txt"
    path.chmod(mode)
    if there:
        saved.write_text("a longer text that was saved earlier")
        saved.chmod(0o666)
    meanwhile = []
    real = shutil.copyfileobj

    def copying(source, target):
        meanwhile.append(stat.S_IMODE(saved.stat().st_mode))
        real(source, target)
        target.flush()
        meanwhile.append(stat.S_IMODE(saved.stat().st_mode))
    monkeypatch.setattr(cloud_storage.shutil, "copyfileobj", copying)
    before = os.umask(0)
    try:
        assert "saved to cloud sync folder" in _save(path)
    finally:
        os.umask(before)
    assert meanwhile == [0o600, 0o600] and saved.read_text() == MINE
    assert stat.S_IMODE(saved.stat().st_mode) == mode


@pytest.mark.parametrize("name", ["the same path", "a hard link"])
def test_saving_a_file_onto_itself_changes_nothing(accounts, world, name):  # noqa: F811
    """MUTATION: leave out the comparison - red; make it after ``truncate`` - red."""
    path, saved = _pair(accounts, "f.txt"), world.sync_dir / "f.txt"
    if name == "a hard link":
        os.link(path, saved)
        answer = _save(path)
    else:                       # which the file tools' rule refuses before it comes to this
        path.rename(saved)
        os.utime(saved, (1_600_000_000, 1_600_000_000))
        with OutgoingFile.of(saved) as file:
            answer = cloud_storage._save_into_sync_folder(file, "f.txt", None, world.sync_dir)
        assert saved.stat().st_mtime == 1_600_000_000
        assert _save(saved).startswith("Access denied")
    assert answer == "Nothing was saved: f.txt in the cloud sync folder already is this file."
    assert saved.read_text() == MINE


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this host makes no named pipes")
@pytest.mark.parametrize("reader", [False, True], ids=["nobody reads", "somebody reads"])
def test_a_pipe_as_the_target_is_refused_at_once(accounts, world, reader):  # noqa: F811
    """MUTATION: leave out ``O_NONBLOCK`` - red; the question for a regular file - red."""
    path, pipe = _pair(accounts, "f.txt"), world.sync_dir / "f.txt"
    os.mkfifo(pipe, 0o640)
    pipe.chmod(0o640)
    answers = []
    end = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK) if reader else None
    thread = threading.Thread(target=lambda: answers.append(_save(path)), daemon=True)
    thread.start()
    thread.join(10)
    waited = thread.is_alive()
    if waited:                                      # let it go before the test ends
        os.close(os.open(pipe, os.O_RDONLY | os.O_NONBLOCK))
        thread.join(10)
    if reader:
        os.close(end)
        assert answers == ["Failed to save file: f.txt in the cloud sync folder is not a file."]
    assert not waited and answers[0].startswith("Failed to save file: ")
    assert stat.S_ISFIFO(pipe.stat().st_mode) and stat.S_IMODE(pipe.stat().st_mode) == 0o640


def test_a_folder_as_the_target_takes_the_file_under_its_name(accounts, world):  # noqa: F811
    """MUTATION: leave out the ``is_dir`` line - red."""
    (world.sync_dir / "Reports").mkdir()
    assert "saved to cloud sync folder" in _save(_pair(accounts, "f.txt"), remote_path="Reports")
    assert (world.sync_dir / "Reports" / "f.txt").read_text() == MINE


def test_the_cloud_tool_says_what_is_no_file(accounts, world):  # noqa: F811
    path = _pair(accounts, "f.txt")
    save = cloud_storage.CloudStorageTool().run
    missing = path.with_name("no.txt")
    assert save(action="save", file_path=str(missing), **CALLER) == f"File not found: {missing}"
    assert save(action="save", file_path=str(path.parent), **CALLER) == f"Not a file: {path.parent}"


# -- any order of events -----------------------------------------------------------------------

def _actions(mine, other, path):
    """What a process of the account can do to its own entry; none touches the other's."""
    away = mine / "away"

    def exchange(below):
        def action():
            (mine / below).rename(mine / f"was-{os.urandom(4).hex()}")
            os.symlink(other / below, mine / below)
        return action

    def append():
        if Path(os.path.realpath(path)).is_relative_to(mine) and path.exists():
            with open(path, "ab") as fh:
                fh.write(b"+")

    return [exchange("a/b/f.txt"), exchange("a/b"), exchange("a"), lambda: path.rename(away),
            path.unlink, append, lambda: away.rename(path)]


def order_mismatches(world, accounts, seed, draws):  # noqa: F811
    """``draws`` sends, each with up to six events at random moments: those that sent anything
    but the judged file. The other account's text never matches."""
    rng, wrong, lanes = random.Random(seed), [], sorted(LANES)
    for number in range(draws):
        mine, other = (folder / f"d{number}" for folder in accounts)
        for folder, text in ((mine, f"{MINE}{number}."), (other, OTHER)):
            (folder / "a" / "b").mkdir(parents=True)
            (folder / "a" / "b" / "f.txt").write_text(text)
        path = mine / "a" / "b" / "f.txt"
        actions = _actions(mine, other, path)
        world.sent.clear()
        world.handles.clear()
        world.plan, events = {}, []
        for _ in range(rng.randint(1, 6)):
            moment, which = (rng.choice(["judged", "lookup", "text", "network"]),
                             rng.randrange(len(actions)))
            events.append((moment, which))

            def action(run=actions[which]):
                try:
                    run()
                except OSError:
                    pass
            world.plan.setdefault(moment, []).append(action)
        lane = rng.choice(lanes)
        answer = LANES[lane](world, path)
        own = f"{MINE}{number}.".encode()
        good = all(name == "f.txt" and data.startswith(own) and not data[len(own):].strip(b"+")
                   for name, data in world.sent)
        if not (good and len(world.sent) <= 1 and "cafe1234" not in answer
                and all(fh.closed for fh in world.handles)):
            wrong.append((number, lane, events, list(world.sent), answer))
        for folder in (mine, other):
            shutil.rmtree(folder)
    return wrong


def test_no_order_of_events_sends_another_file(accounts, handles, world):  # noqa: F811
    """MUTATION: hand on the path in any one lane - red."""
    _needs_open_files_to_move()
    assert order_mismatches(world, accounts, seed=931, draws=200) == []


# -- no way back to a path ---------------------------------------------------------------------

def test_the_senders_open_no_path_themselves():
    """MUTATION: ``open(file_path, "rb")``, ``Path(file_path).open("rb")``,
    ``os.path.exists(file_path)`` or ``os.stat(file_path)`` in one of them - red."""
    import ast
    import inspect
    from vaf.core import discord_send
    from vaf.core.app_link import session
    from vaf.tools import (send_discord, send_mail, send_telegram, send_to_user, send_veyllo_app,
                           send_whatsapp)
    places = [send_telegram, send_discord, send_whatsapp, send_veyllo_app, send_to_user, send_mail,
              discord_send, telegram_send.post_document, telegram_send.send_telegram_message,
              tg._enqueue_reply, tg._sender_loop, whatsapp_send.send_with_confirmation,
              mc.send_to_main_messenger, mc._to_main_messenger, bridge.deliver, bridge._store_out,
              spool.stage, session.LinkSession.send_file, cloud_storage._action_save, cloud_storage._save_into_sync_folder]
    readers = {"open", "open_for_read", "open_allowed", "read_bytes", "read_text", "exists", "lexists",
               "is_file", "isfile", "stat", "lstat", "getsize", "copy", "copy2", "copyfile"}
    allowed = {("vaf.tools.send_whatsapp", "Path(voice_path).stat()"),        # its own recording
               ("cloud_storage._save_into_sync_folder",
                "os.open(dest, os.O_WRONLY | os.O_CREAT | getattr(os, 'O_BINARY', 0) | "
                "getattr(os, 'O_NONBLOCK', 0), 384)")}
    found = set()
    for place in places:
        for node in ast.walk(ast.parse(inspect.getsource(place).lstrip())):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in readers:
                found.add((f"{getattr(place, '__module__', '').rsplit('.', 1)[-1]}."
                           f"{place.__name__}".lstrip("."), ast.unparse(node)))
    assert found == allowed


def test_a_carrier_closes_with_its_last_holder(tmp_path):
    """MUTATION: close at the first `close` - red; never - red."""
    (tmp_path / "f").write_bytes(b"x")
    first = OutgoingFile.of(tmp_path / "f")
    second = OutgoingFile.of(first)
    first.close()
    assert second.from_start().read() == b"x"
    second.close()
    assert second._fh.closed
    assert outgoing_file.OutgoingFile.of(None) is None and OutgoingFile.of(tmp_path / "no") is None
